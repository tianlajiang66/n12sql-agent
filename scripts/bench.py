#!/usr/bin/env python3
"""延迟压测：把「首字延迟」和「缓存命中延迟」拆开测，输出 P50 / P95。

为什么不用 JMeter 测 TTFT：JMeter 的聚合报告统计的是整个响应完成时间，
而 SSE 的体验指标是**第一个内容 token 到达的时刻**。这里直接读流，第一帧
type=delta 就算 TTFT，量的是用户真正感知到的东西。

用法：
    # 冷启动：每次都换一个没缓存的问句（测大模型真实生成速度）
    python scripts/bench.py --mode java --base http://localhost:8080 --n 20 --cold

    # 缓存命中：反复发同一句（测 Redis 回放速度）
    python scripts/bench.py --mode java --base http://localhost:8080 --n 50 --hot

    # 只测 Python 服务（没有 Redis，--hot 无意义）
    python scripts/bench.py --mode python --base http://127.0.0.1:8000 --n 20 --cold
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CITIES = ["北京", "上海", "广州", "深圳", "杭州", "成都", "武汉", "西安", "南京", "重庆"]
SESSION_HEADER = "X-Session-Id"


def one_request(base, mode, query):
    """发一次流式请求，返回 (TTFT ms, 总耗时 ms, 是否拿到结构化结果)。"""
    if mode == "java":
        url = f"{base}/api/ask/stream?query={urllib.parse.quote(query)}"
        data, method = None, "GET"
    else:
        url = f"{base}/chat/stream"
        data = json.dumps({"query": query}, ensure_ascii=False).encode("utf-8")
        method = "POST"

    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "text/event-stream")

    started = time.perf_counter()
    ttft = None
    got_data = False
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    continue
                try:
                    frame = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if ttft is None and frame.get("type") == "delta":
                    ttft = (time.perf_counter() - started) * 1000
                if frame.get("type") == "final":
                    payload = frame.get("data")
                    got_data = isinstance(payload, dict) and isinstance(payload.get("columns"), list)
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"  请求失败：{exc}")
        return None, None, False
    return ttft, (time.perf_counter() - started) * 1000, got_data


def pct(values, p):
    if not values:
        return float("nan")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100) * (len(ordered) - 1)))))
    return ordered[idx]


def summarize(label, ttfts, totals):
    if not ttfts:
        print(f"{label}: 没有成功样本")
        return
    print(
        f"{label}  n={len(ttfts)}  "
        f"TTFT P50={pct(ttfts, 50):.0f}ms  P95={pct(ttfts, 95):.0f}ms  平均={statistics.mean(ttfts):.0f}ms  |  "
        f"总耗时 P50={pct(totals, 50):.0f}ms  P95={pct(totals, 95):.0f}ms"
    )


def main():
    parser = argparse.ArgumentParser(description="首字延迟 / 缓存命中压测")
    parser.add_argument("--base", default="http://localhost:8080")
    parser.add_argument("--mode", choices=["java", "python"], default="java")
    parser.add_argument("--n", type=int, default=20, help="请求次数")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--cold", action="store_true", help="每句都不同，必然未命中缓存")
    group.add_argument("--hot", action="store_true", help="每次都同一句，第二次起命中缓存")
    parser.add_argument("--query", default="北京有多少用户", help="--hot 模式使用的固定问句")
    args = parser.parse_args()

    base = args.base.rstrip("/")
    print(f"\n目标 {base}  模式 {args.mode}  {'冷启动' if args.cold else '缓存命中'}  n={args.n}\n")

    if args.hot and args.mode == "python":
        print("Python 服务没有 Redis，--hot 只会重复调模型，测不出缓存效果。\n")

    ttfts, totals, misses = [], [], 0
    for i in range(args.n):
        if args.cold:
            city = CITIES[i % len(CITIES)]
            query = f"{city}有多少用户" if i < len(CITIES) else f"{city}有多少用户（第{i // len(CITIES) + 1}组）"
        else:
            query = args.query

        ttft, total, ok = one_request(base, args.mode, query)
        if ttft is None:
            misses += 1
            continue
        if not ok:
            misses += 1
            print(f"  [{i + 1:>2}] {query[:24]:<24} TTFT={ttft:>6.0f}ms  但没拿到结构化结果")
            continue
        ttfts.append(ttft)
        totals.append(total)
        tag = "首请求(冷)" if (args.hot and i == 0) else ""
        print(f"  [{i + 1:>2}] {query[:24]:<24} TTFT={ttft:>6.0f}ms  总={total:>6.0f}ms  {tag}")

    print()
    summarize("汇总", ttfts, totals)
    if misses:
        print(f"失败/异常样本：{misses}/{args.n}（网络抖动或模型超时，不计入分位统计）")
    if len(ttfts) > 1:
        print(f"\n简历可用口径（请以本机实跑为准）：TTFT P95 = {pct(ttfts, 95):.0f}ms，"
              f"总耗时 P50 = {pct(totals, 50):.0f}ms")
    return 0 if ttfts else 1


if __name__ == "__main__":
    sys.exit(main())
