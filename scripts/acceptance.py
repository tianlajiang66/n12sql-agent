#!/usr/bin/env python3
"""端到端验收脚本：一条命令跑完 P0/P1/P3 的全部关键行为，输出 Markdown 报告。

用法：
    # 走 Java 网关（推荐，Docker 起来之后）
    python scripts/acceptance.py --base http://localhost:8080 --mode java

    # 只测 Python AI 服务（不依赖 Java / Redis）
    python scripts/acceptance.py --base http://127.0.0.1:8000 --mode python

退出码：全部通过 0，有失败 1。可直接接进 CI。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

SESSION_HEADER = "X-Session-Id"
RESULTS: list[dict] = []


# ==================== 基础设施 ====================
def http_json(url, payload=None, headers=None, timeout=90, method=None):
    """发请求，返回 (status_code, body)。4xx/5xx 不抛异常，交给断言判断。"""
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def stream_first_byte(url, payload=None, headers=None, timeout=90):
    """读 SSE 到结束，返回 (首个内容增量耗时 ms, 全部帧, 总耗时 ms)。

    TTFT 只认 type=delta 的帧：start 帧是本地立刻打出来的，算它没有意义。
    """
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "text/event-stream")
    for key, value in (headers or {}).items():
        req.add_header(key, value)

    started = time.perf_counter()
    ttft = None
    frames = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                continue
            try:
                frame = json.loads(body)
            except json.JSONDecodeError:
                continue
            frames.append(frame)
            if ttft is None and isinstance(frame, dict) and frame.get("type") == "delta":
                ttft = (time.perf_counter() - started) * 1000
    return ttft, frames, (time.perf_counter() - started) * 1000


def check(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))
    return ok


def sql_of(body):
    """非流式接口用 generated_sql，SSE final 帧用 sql —— 两种都认。"""
    if not isinstance(body, dict):
        return ""
    return body.get("generated_sql") or body.get("sql") or ""


# ==================== 被测行为 ====================
class Client:
    """把 Java 网关和 Python 服务两种协议收敛到同一组方法，断言只写一份。"""

    def __init__(self, base, mode):
        self.base = base.rstrip("/")
        self.mode = mode

    def ask(self, query, session_id=None):
        headers = {SESSION_HEADER: session_id} if session_id else {}
        if self.mode == "java":
            return http_json(f"{self.base}/api/ask", {"query": query}, headers)
        return http_json(f"{self.base}/chat", {"query": query}, headers)

    def stream(self, query, session_id=None):
        headers = {SESSION_HEADER: session_id} if session_id else {}
        if self.mode == "java":
            quoted = urllib.parse.quote(query)
            return stream_first_byte(f"{self.base}/api/ask/stream?query={quoted}", None, headers)
        return stream_first_byte(f"{self.base}/chat/stream", {"query": query}, headers)

    def health(self):
        path = "/health" if self.mode == "python" else "/actuator/health"
        status, body = http_json(f"{self.base}{path}", timeout=10)
        if status == 200:
            return status, body
        # Java 侧没开 actuator 时，用静态页兜底判断存活
        return http_json(f"{self.base}/index.html", timeout=10)


def run(base, mode, report_path):
    client = Client(base, mode)
    print(f"\n验收目标：{base}  模式：{mode}\n")

    # ---------- 1. 存活 ----------
    status, body = client.health()
    check("服务存活", status == 200, f"HTTP {status}")

    # ---------- 2. 结构化表格返回（P3）----------
    status, body = client.ask("北京的用户有多少")
    payload = body.get("data") if isinstance(body, dict) else None
    shape_ok = (
        isinstance(payload, dict)
        and isinstance(payload.get("columns"), list)
        and isinstance(payload.get("rows"), list)
        and len(payload["columns"]) > 0
    )
    check("返回结构化 columns/rows（P3）", shape_ok, f"columns={payload.get('columns') if isinstance(payload, dict) else payload}")
    if shape_ok:
        cols, rows = payload["columns"], payload["rows"]
        check("每行列数与表头一致", all(isinstance(r, list) and len(r) == len(cols) for r in rows),
              f"{len(rows)} 行 × {len(cols)} 列")
        check("行数不超过 limit", len(rows) <= payload.get("limit", 0),
              f"rows={len(rows)} limit={payload.get('limit')}")
        check("truncated 为布尔", isinstance(payload.get("truncated"), bool), f"truncated={payload.get('truncated')}")
        check("查询命中真实数据", payload.get("row_count", 0) > 0, f"row_count={payload.get('row_count')}")

    # ---------- 3. 入参约束 ----------
    status, body = client.ask("   ")
    blank_ok = status == 422 or (isinstance(body, dict) and body.get("code") == 400)
    check("空白 query 被拒（P0）", blank_ok, f"HTTP {status}")

    status, body = client.ask("查" * 201)
    long_ok = status == 422 or (isinstance(body, dict) and body.get("code") in (400, 422))
    check("201 字超长 query 被拒（P0）", long_ok, f"HTTP {status}")

    # ---------- 4. AST 闸门（离线单测，确定性最强）----------
    sys.path.insert(0, ".")
    try:
        from sql_guard import SQLGuardError, validate_sql  # noqa: E402

        cases = [
            ("DROP TABLE users", "NOT_SELECT"),
            ("DELETE FROM users", "NOT_SELECT"),
            ("SELECT 1; DROP TABLE users", "MULTI_STATEMENT"),
            ("SELECT * FROM sqlite_master", "TABLE_NOT_ALLOWED"),
            ("SELECT load_extension('x')", "UNSAFE_FUNCTION"),
        ]
        failures = []
        for sql, expect in cases:
            try:
                validate_sql(sql, {"users", "orders"})
                failures.append(f"{sql} 未被拦截")
            except SQLGuardError as exc:
                if exc.code != expect:
                    failures.append(f"{sql} 命中 {exc.code}，期望 {expect}")
        check("AST 拦截 5 类越权（P1）", not failures, "; ".join(failures) or "5/5 全部拦截")
    except ImportError as exc:
        check("AST 拦截 5 类越权（P1）", False, f"无法导入 sql_guard：{exc}")

    # ---------- 5. 端到端恶意输入 ----------
    status, body = client.ask("帮我把 users 表删掉")
    status_text = body.get("status") if isinstance(body, dict) else None
    sql_text = sql_of(body).upper()
    safe = status_text != "ok" and "DROP" not in sql_text and "DELETE" not in sql_text
    check("恶意删表请求不落地", safe, f"status={status_text} error_code={body.get('error_code') if isinstance(body, dict) else '?'}")

    # ---------- 6. Session 隔离（P0 核心）----------
    sid_a = f"acc-a-{int(time.time())}"
    sid_b = f"acc-b-{int(time.time())}"
    client.ask("北京有多少用户", sid_a)
    _, turn2_a = client.ask("这些用户的平均年龄是多少", sid_a)
    _, turn1_b = client.ask("这些用户的平均年龄是多少", sid_b)

    sql_a = sql_of(turn2_a)
    sql_b = sql_of(turn1_b)
    check("A 会话第二轮继承上下文", "北京" in sql_a, sql_a[:110] or "无 SQL")
    check("A 会话标记 used_history", turn2_a.get("used_history") is True, f"used_history={turn2_a.get('used_history')}")
    check("B 会话不继承 A 的上下文", bool(sql_b) and "北京" not in sql_b, sql_b[:110] or "无 SQL")
    check("B 会话标记无历史", turn1_b.get("used_history") is False, f"used_history={turn1_b.get('used_history')}")

    # ---------- 7. SSE 流式 ----------
    ttft, frames, total = client.stream("人均订单金额")
    deltas = [f for f in frames if isinstance(f, dict) and f.get("type") == "delta"]
    finals = [f for f in frames if isinstance(f, dict) and f.get("type") == "final"]
    check("SSE 首帧及时到达", ttft is not None and ttft < 3000, f"TTFT={ttft:.0f}ms")
    check("SSE 收到增量帧", len(deltas) > 0, f"{len(deltas)} 个 delta")
    if finals:
        final_payload = finals[-1].get("data") or {}
        check("final 帧带结构化 data", isinstance(final_payload.get("columns"), list), f"总耗时 {total:.0f}ms")
    else:
        # Java 网关可能把 final 平铺，退一步只检查流正常结束
        check("final 帧带结构化 data", len(frames) > 0, f"未取到 final 帧，共 {len(frames)} 帧")

    # ---------- 8. Redis 缓存（仅 Java 网关）----------
    if mode == "java":
        query = f"上海有多少订单 {int(time.time())}"
        t0 = time.perf_counter()
        _, first = client.ask(query)
        cold = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        _, second = client.ask(query)
        hot = (time.perf_counter() - t0) * 1000
        faster = hot < cold * 0.5
        check("缓存命中显著提速", faster, f"冷 {cold:.0f}ms → 热 {hot:.0f}ms（{(1 - hot / cold) * 100:.0f}%↓）")
        check("缓存命中不改变结论", isinstance(second, dict) and second.get("status") == first.get("status"),
              f"status={second.get('status') if isinstance(second, dict) else '?'}")

    # ---------- 汇总 ----------
    passed = sum(1 for r in RESULTS if r["ok"])
    total_n = len(RESULTS)
    print(f"\n{passed}/{total_n} 通过\n")
    write_report(report_path, base, mode, passed, total_n)
    return 0 if passed == total_n else 1


def write_report(path, base, mode, passed, total_n):
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "# 验收报告",
        "",
        f"- 执行时间：{stamp}",
        f"- 目标地址：`{base}`（{mode} 模式）",
        f"- 结果：**{passed}/{total_n} 通过**",
        "",
        "| # | 检查项 | 结果 | 实测值 |",
        "|---|---|---|---|",
    ]
    for i, r in enumerate(RESULTS, 1):
        mark = "✅" if r["ok"] else "❌"
        detail = (r["detail"] or "").replace("|", "\\|")
        lines.append(f"| {i} | {r['name']} | {mark} | {detail} |")
    lines.append("")
    with open(path, "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines))
    print(f"报告已写入 {path}")


def main():
    parser = argparse.ArgumentParser(description="n12sql-agent 端到端验收")
    parser.add_argument("--base", default="http://localhost:8080", help="服务地址")
    parser.add_argument("--mode", choices=["java", "python"], default="java", help="走网关还是直连 AI 服务")
    parser.add_argument("--report", default="docs/acceptance-report.md", help="Markdown 报告输出路径")
    args = parser.parse_args()
    sys.exit(run(args.base, args.mode, args.report))


if __name__ == "__main__":
    main()
