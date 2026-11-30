import os
import json
import sqlite3
import logging
import threading
import time
from collections import OrderedDict
from contextlib import closing

import requests
from fastapi import FastAPI, Header
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from starlette.datastructures import Headers, MutableHeaders

from logging_config import (
    TRACE_ID_HEADER,
    get_trace_id,
    new_trace_id,
    reset_trace_id,
    set_trace_id,
    setup_logging,
)
from sql_guard import (
    LLMServiceError,
    SQLGuardError,
    strip_code_fence,
    validate_sql,
)

# 必须在创建任何 logger 之前调用：把 root handler 换成 JSON 输出
setup_logging()
log = logging.getLogger("nl2sql")


def elapsed_ms(started_at: float) -> float:
    """统一耗时口径：毫秒、保留 1 位小数，方便和 Java 端的 duration_ms 对比"""
    return round((time.perf_counter() - started_at) * 1000, 1)


# ==================== 配置全部从环境变量读取 ====================
API_KEY = os.getenv("ZHIPU_API_KEY", "")
URL = os.getenv("LLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4/chat/completions")
MODEL_NAME = os.getenv("MODEL_NAME", "glm-4-flash")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "30"))          # 流式下=两个 chunk 之间的最长间隔
# 连接超时别给太小：机器上开着 HTTP(S)_PROXY 时，requests 要先和代理做 CONNECT + TLS 握手，
# 5s 在弱网/代理链路上会偶发握手超时（表现为 ReadTimeout: read timeout=5），直接把首字搞挂
LLM_CONNECT_TIMEOUT = float(os.getenv("LLM_CONNECT_TIMEOUT", "10"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "test.db"))
MAX_ROWS = int(os.getenv("MAX_ROWS", "200"))

# 会话隔离相关：这些常量在启动日志里就会用到，所以放在配置区
SESSION_HEADER = "X-Session-Id"
MAX_HISTORY = 6                                        # 最近 3 轮问答
MAX_SESSIONS = int(os.getenv("MAX_SESSIONS", "1000"))  # 最多缓存多少个活跃会话
MAX_SESSION_ID_LEN = 64                                # 外部输入，必须限长，否则可被用来撑内存

# 表结构是唯一真相：提示词和白名单都从它派生，避免"提示词说能查、校验却拦住"这种漂移
TABLE_SCHEMA = {
    "users": ("id", "name", "age", "city"),
    "orders": ("id", "user_id", "product_name", "amount"),
}
ALLOWED_TABLES = frozenset(TABLE_SCHEMA)

SCHEMA = "\n".join(
    [f"    表名: {t}, 字段: {', '.join(cols)}" for t, cols in TABLE_SCHEMA.items()]
    + ["    关联关系: users.id = orders.user_id"]
)

SYSTEM_PROMPT = (
    f"你是一个专业的 SQL 翻译器，目标数据库是 SQLite。当前表结构如下：\n{SCHEMA}\n"
    "只输出 SQL，不要解释，不要输出 Markdown 代码块标记。\n"
    "只能使用上面列出的表和字段，禁止脑补不存在的表或字段。\n"
    "如果问题无法用这些表回答，只输出 `INVALID_QUERY: 一句话原因`，不要输出任何 SQL。"
)

log.info("服务配置加载完成", extra={
    "step": "startup", "db_path": DB_PATH, "model": MODEL_NAME,
    "allowed_tables": sorted(ALLOWED_TABLES), "max_rows": MAX_ROWS,
    "max_sessions": MAX_SESSIONS, "max_history": MAX_HISTORY,
})
if not API_KEY:
    log.warning("未设置 ZHIPU_API_KEY，调用大模型会失败", extra={"step": "startup", "status": "CONFIG_MISSING"})

app = FastAPI(title="NL2SQL AI Service")


# ==================== 0. traceId 中间件 ====================
# /health 由 docker-compose 每 10s 探一次，打日志只会刷屏，单独静音
_QUIET_PATHS = frozenset({"/health", "/docs", "/redoc", "/openapi.json"})


class TraceIdMiddleware:
    """纯 ASGI 中间件：接管上游（Java）传来的 traceId，写进 contextvars，并回写到响应头。

    1. 收到请求先读 X-Trace-Id：有就复用（保证 Java/Python 同一条链路一个 ID），没有就自己生成，
       这样即使直接 curl Python 也能拿到可追踪的 ID。
    2. 用 contextvars 而不是全局变量：SSE 生成器和同步接口都跑在线程池，
       全局变量会被并发请求互相覆盖。
    3. 用纯 ASGI 而非 @app.middleware("http")：不额外起任务，
       contextvars 与业务代码同 context，杜绝 traceId 在任务切换时丢失。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(TRACE_ID_HEADER) or ""
        trace_id = incoming.strip() or new_trace_id()
        token = set_trace_id(trace_id)
        scope.setdefault("state", {})["trace_id"] = trace_id

        path = scope.get("path", "")
        method = scope.get("method", "-")
        quiet = path in _QUIET_PATHS
        started_at = time.perf_counter()
        status_code = 0

        # 响应头把 traceId 回给调用方：前端报错时贴这个 ID 就能直接定位整条链路
        async def send_with_trace_id(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[TRACE_ID_HEADER] = trace_id
            await send(message)

        if not quiet:
            log.info("HTTP 请求进入", extra={
                "step": "http_in", "method": method, "path": path,
            })

        try:
            await self.app(scope, receive, send_with_trace_id)
        except Exception:
            log.exception("HTTP 请求未捕获异常", extra={
                "step": "http_out", "status": "INTERNAL_ERROR",
                "method": method, "path": path, "duration_ms": elapsed_ms(started_at),
            })
            raise
        finally:
            if not quiet:
                log.info("HTTP 请求完成", extra={
                    "step": "http_out", "method": method, "path": path,
                    "status_code": status_code, "duration_ms": elapsed_ms(started_at),
                })
            reset_trace_id(token)


app.add_middleware(TraceIdMiddleware)

# ==================== 会话上下文（按 sessionId 隔离的 LRU）====================
# 为什么不能再用模块级全局 list：全局 list 是所有用户共用一份上下文。
# A 问「北京的用户」、B 接着问「那上海的呢」，B 的 prompt 里会带上 A 的 SQL，
# 既会生成错 SQL，也会把 A 的查询意图泄露给 B。加锁只能防并发写坏 list，防不住串话。
# 常量（SESSION_HEADER / MAX_HISTORY / MAX_SESSIONS / MAX_SESSION_ID_LEN）在配置区定义。


class SessionStore:
    """按 sessionId 隔离的多轮上下文，容量满时淘汰最久未使用的会话。

    OrderedDict 的 move_to_end(last=True) 把"刚访问过"挪到队尾，
    popitem(last=False) 从队头拿最久未用的 —— 这就是一个 O(1) 的 LRU。
    """

    def __init__(self, max_sessions: int, max_messages: int):
        self._data: OrderedDict[str, list[dict]] = OrderedDict()
        self._lock = threading.Lock()
        self._max_sessions = max_sessions
        self._max_messages = max_messages

    def snapshot(self, session_id: str | None) -> list[dict]:
        """取该会话的上下文副本。没有 sessionId 就当无状态请求处理（无上下文）。"""
        if not session_id:
            return []
        with self._lock:
            messages = self._data.get(session_id)
            if messages is None:
                return []
            self._data.move_to_end(session_id)      # 访问即刷新 LRU 顺序
            return list(messages)                   # 返回副本，调用方改不到内部状态

    def append(self, session_id: str | None, user_query: str, sql: str) -> None:
        """记一轮成功的问答，并做两重裁剪：单会话窗口 + 全局会话数。"""
        if not session_id:
            return
        with self._lock:
            messages = self._data.setdefault(session_id, [])
            messages.append({"role": "user", "content": user_query})
            messages.append({"role": "assistant", "content": sql})
            if len(messages) > self._max_messages:
                del messages[: len(messages) - self._max_messages]
            self._data.move_to_end(session_id)

            while len(self._data) > self._max_sessions:
                evicted, _ = self._data.popitem(last=False)
                log.debug("会话被 LRU 淘汰", extra={
                    "step": "session_evict", "session_id": evicted,
                    "session_count": len(self._data),
                })

    def session_count(self) -> int:
        with self._lock:
            return len(self._data)


SESSIONS = SessionStore(MAX_SESSIONS, MAX_HISTORY)


def normalize_session_id(raw: str | None) -> str | None:
    """收敛外部传入的 sessionId：去空白 + 限长；空值返回 None（按无状态处理）。"""
    sid = (raw or "").strip()
    return sid[:MAX_SESSION_ID_LEN] if sid else None


class QueryRequest(BaseModel):
    """入参约束：空白查询直接 422，超长查询不让它变成一次昂贵的模型调用。"""

    query: str = Field(min_length=1, max_length=200, description="自然语言查询")

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query 不能是空白字符")
        return value


# ==================== 1. 调智谱：流式 ====================
def stream_llm(messages):
    """调用智谱 chat/completions（stream=True），逐块 yield 文本增量。"""
    if not API_KEY:
        raise LLMServiceError("服务端未配置 ZHIPU_API_KEY")

    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": 0.1,
        "stream": True,
    }

    started_at = time.perf_counter()
    log.info("调用大模型（流式）", extra={
        "step": "llm_call", "model": MODEL_NAME, "context_messages": len(messages),
    })

    first_token_logged = False
    try:
        # (connect, read) 元组：read 是相邻两个 chunk 之间的最大等待，避免半路卡死
        with requests.post(
            URL, headers=headers, json=payload, stream=True,
            timeout=(LLM_CONNECT_TIMEOUT, LLM_TIMEOUT),
        ) as resp:
            resp.raise_for_status()
            # 必须自己按 utf-8 解码：SSE 响应头常不带 charset，requests 会退回 latin-1 把中文变乱码
            for raw in resp.iter_lines(chunk_size=1024, decode_unicode=False):
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line or line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    line = line[5:].strip()
                if line == "[DONE]":
                    break
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content")
                if delta:
                    if not first_token_logged:
                        first_token_logged = True
                        # 首字延迟：区分"模型迟迟不开口"和"开口后吐得慢"，排障时这两个结论完全不同
                        log.info("大模型首字返回", extra={
                            "step": "llm_first_token", "ttfb_ms": elapsed_ms(started_at),
                        })
                    yield delta
    except Exception:
        log.exception("大模型流式调用失败", extra={
            "step": "llm_call", "status": "LLM_ERROR", "model": MODEL_NAME,
            "duration_ms": elapsed_ms(started_at),
        })
        raise
    else:
        log.info("大模型流式输出完成", extra={
            "step": "llm_call", "status": "SUCCESS", "model": MODEL_NAME,
            "duration_ms": elapsed_ms(started_at),
        })


def build_messages(user_query, session_id=None):
    """按会话拼 prompt：system + 该 session 的历史 + 本轮问题。

    session_id 为空时不带任何历史，等价于一次独立的单轮问答。
    """
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(SESSIONS.snapshot(session_id))
    messages.append({"role": "user", "content": user_query})
    return messages


# ==================== 2. 执行（只跑已通过 AST 校验的 SQL）====================
def execute_sql(sql):
    """执行已校验的 SQL，返回 (结构化结果, 错误详情)。

    结果形如 {"columns": [...], "rows": [[...]], "row_count": n, "truncated": bool}，
    直接可 JSON 序列化，前端拿到就能渲染表格。
    不再返回 str(rows)：那是 Python 元组 repr（`[(1, '张三'), ...]`），
    既没有列名，也只能当等宽文本贴出来。

    错误详情只用于日志和反射纠错，绝不直接返回给前端。
    """
    started_at = time.perf_counter()

    if not os.path.exists(DB_PATH):
        log.error("数据库文件不存在", extra={
            "step": "sql_exec", "status": "DB_MISSING", "generated_sql": sql,
        })
        return None, f"数据库文件不存在（{DB_PATH}）"

    try:
        # 只读方式打开：即使 SQL 被绕过也写不进数据
        with closing(sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)) as conn:
            cursor = conn.cursor()
            cursor.execute(sql)
            # description 在结果为空时也有值，所以 0 行也能给出列名
            columns = [d[0] for d in cursor.description] if cursor.description else []
            rows = cursor.fetchmany(MAX_ROWS + 1)
    except Exception as e:
        log.warning("SQL 执行失败", extra={
            "step": "sql_exec", "status": "SQL_ERROR", "generated_sql": sql,
            "duration_ms": elapsed_ms(started_at), "error": str(e),
        })
        return None, str(e)

    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    payload = {
        "columns": columns,
        "rows": [list(row) for row in rows],   # 转 list：tuple 不能被 json.dumps 直接序列化
        "row_count": len(rows),
        "truncated": truncated,
        "limit": MAX_ROWS,                     # 让前端提示"只显示前 N 行"时不必写死
    }
    log.info("SQL 执行成功", extra={
        "step": "sql_exec", "status": "SUCCESS", "generated_sql": sql,
        "row_count": len(rows), "truncated": truncated,
        "duration_ms": elapsed_ms(started_at),
    })
    return payload, None


def repair_sql(bad_sql, error_msg):
    """Reflexion 自我纠错：把报错回传给模型，要它重写一版（结果仍要过校验）。"""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"下面这条 SQL 执行报错了：{error_msg}\nSQL：\n{bad_sql}\n"
            "请只输出修正后的 SQL，不要解释。"
        )},
    ]
    return strip_code_fence("".join(stream_llm(messages)))


# ==================== 3. 收尾：校验 -> 执行 -> 纠错 -> 记忆 ====================
def _rejected(exc: SQLGuardError, used_history: bool = False):
    """统一的拦截返回体：sql 置空，前端拿不到任何原始/半成品 SQL。

    used_history 必须带上：/chat 会把 final 的字段逐一取出来拼响应体，
    少了这个键就是 KeyError → 500，被拦截的请求反而变成服务端故障。
    """
    return {
        "status": "blocked",
        "sql": "",
        "data": exc.user_message,
        "message": exc.user_message,
        "corrected": False,
        "error_code": exc.code,
        "used_history": used_history,
    }


def finalize(user_query, raw_answer, session_id=None):
    started_at = time.perf_counter()
    raw_sql = strip_code_fence(raw_answer)
    # 这轮生成有没有用上历史上下文：直接决定结果能不能跨用户共享缓存
    used_history = bool(SESSIONS.snapshot(session_id))

    # ① AST 校验：非 SELECT 节点、白名单外的表、多语句、危险函数、INVALID_QUERY 全在这里拦掉
    try:
        safe_sql = validate_sql(raw_sql, ALLOWED_TABLES)
    except SQLGuardError as exc:
        log.warning("SQL 未通过安全校验", extra={
            "step": "sql_guard", "status": "blocked", "error_code": exc.code,
            "reason": str(exc), "generated_sql": raw_sql[:300],
            "duration_ms": elapsed_ms(started_at),
        })
        return _rejected(exc, used_history)

    log.info("SQL 校验通过", extra={
        "step": "sql_guard", "status": "SUCCESS", "generated_sql": safe_sql,
    })

    # ② 执行
    data, error = execute_sql(safe_sql)
    corrected = False

    # ③ 失败就纠错一次，但纠错结果必须重新过 AST 校验，不能绕开闸门
    if error:
        try:
            fixed_raw = repair_sql(safe_sql, error)
            fixed_sql = validate_sql(fixed_raw, ALLOWED_TABLES)
            retry_data, retry_error = execute_sql(fixed_sql)
            if retry_error:
                log.warning("自纠错后仍失败", extra={
                    "step": "sql_repair", "status": "FAILED",
                    "generated_sql": fixed_sql, "error": retry_error,
                })
            else:
                safe_sql, data, corrected = fixed_sql, retry_data, True
                log.info("自纠错成功", extra={
                    "step": "sql_repair", "status": "SUCCESS", "generated_sql": safe_sql,
                })
        except SQLGuardError as exc:
            log.warning("自纠错结果未通过校验", extra={
                "step": "sql_repair", "status": "blocked",
                "error_code": exc.code, "reason": str(exc),
            })
        except Exception:
            log.exception("自纠错流程异常，保留首次结果", extra={
                "step": "sql_repair", "status": "ERROR",
            })

    if data is None:
        # 走到这里说明首轮和纠错轮都没跑通：给结论，不给 SQL 报错栈
        log.warning("查询未跑通（含自纠错）", extra={
            "step": "chat", "status": "failed", "error_code": "EXECUTION_FAILED",
            "generated_sql": safe_sql, "duration_ms": elapsed_ms(started_at),
        })
        return {
            "status": "failed",
            "sql": "",
            "data": "查询没跑通，可能是问题里用到了表结构中不存在的字段。换个问法或说得更具体些试试。",
            "message": "查询没跑通，可能是问题里用到了表结构中不存在的字段。换个问法或说得更具体些试试。",
            "corrected": False,
            "error_code": "EXECUTION_FAILED",
            "used_history": used_history,
        }

    # 记忆只记成功的 SQL，避免把报错的 SQL 带进下一轮上下文反复诱发幻觉
    SESSIONS.append(session_id, user_query, safe_sql)
    log.info("查询成功", extra={
        "step": "chat", "status": "ok", "generated_sql": safe_sql,
        "corrected": corrected, "row_count": data["row_count"],
        "session_id": session_id, "duration_ms": elapsed_ms(started_at),
    })
    return {
        "status": "ok",
        "sql": safe_sql,
        "data": data,
        "message": "查询完成。" if data["row_count"] else "查询完成，但没有符合条件的数据。",
        "corrected": corrected,
        "error_code": None,
        "used_history": used_history,
    }


# ==================== 4. SSE 打包 ====================
def sse(event: dict) -> str:
    # ensure_ascii=False 保留中文可读性；json.dumps 会把 \n 转义，保证整帧是单行
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


def sse_stream(user_query, trace_id=None, session_id=None):
    """同步生成器，交给 StreamingResponse 时会跑在线程池里（requests 是阻塞的）。

    trace_id 由调用方显式传入并再次写入上下文：链路 ID 是关键排查信息，
    不依赖"线程池一定会 copy context"这种隐式保证。
    session_id 同样显式传进来，上下文只在这个会话内生效。
    """
    if trace_id:
        set_trace_id(trace_id)

    started_at = time.perf_counter()
    log.info("流式生成开始", extra={
        "step": "chat_in", "user_query": user_query, "session_id": session_id,
    })

    chunks = []
    status = "aborted"   # 正常结束会被 final 的状态覆盖；保持 aborted 说明客户端中途断开
    sql = ""
    try:
        yield sse({"type": "start"})

        for delta in stream_llm(build_messages(user_query, session_id)):
            chunks.append(delta)
            yield sse({"type": "delta", "content": delta})

        final = finalize(user_query, "".join(chunks), session_id)
        status, sql = final["status"], final["sql"]
        yield sse({"type": "final", **final})
        yield sse({"type": "done"})

    except SQLGuardError as exc:
        # 服务不可用/拒答等已知业务异常：只给友好文案
        status = "error"
        log.warning("流式查询生成失败", extra={
            "step": "chat", "status": status, "error_code": exc.code,
            "user_query": user_query,
            # 日志里记 detail（技术原因），user_message 是给前端的人话，不进日志
            "error": str(exc),
            "duration_ms": elapsed_ms(started_at),
        })
        yield sse({"type": "final", "status": "error", "sql": "",
                   "data": exc.user_message, "message": exc.user_message,
                   "corrected": False, "error_code": exc.code})
        yield sse({"type": "done"})
    except Exception:
        # 未知异常：详情进日志，前端只看到一句话
        status = "error"
        log.exception("流式生成失败", extra={
            "step": "chat", "status": status, "error_code": "INTERNAL_ERROR",
            "user_query": user_query, "duration_ms": elapsed_ms(started_at),
        })
        yield sse({"type": "final", "status": "error", "sql": "",
                   "data": "查询服务暂时不可用，请稍后重试。",
                   "message": "查询服务暂时不可用，请稍后重试。",
                   "corrected": False, "error_code": "INTERNAL_ERROR"})
        yield sse({"type": "done"})
    finally:
        # 一条汇总日志收口：traceId + user_query + generated_sql + 耗时 + 状态
        # 排查时 `docker logs n12sql-python | grep <traceId>` 一步到位
        log.info("流式查询结束", extra={
            "step": "chat_out", "status": status, "user_query": user_query,
            "generated_sql": sql, "session_id": session_id,
            "duration_ms": elapsed_ms(started_at),
        })


# ==================== 5. 接口 ====================
@app.get("/health")
def health():
    return {"status": "ok", "db_ready": os.path.exists(DB_PATH), "model": MODEL_NAME}


@app.post("/chat/stream")
def chat_stream(req: QueryRequest,
                x_session_id: str | None = Header(default=None, alias=SESSION_HEADER)):
    # 中间件已把 traceId 放进上下文，这里取出来显式传给生成器（生成器跑在别的线程上）
    trace_id = get_trace_id()
    session_id = normalize_session_id(x_session_id)
    log.info("收到流式查询请求", extra={
        "step": "chat_in", "user_query": req.query,
        "traceId": trace_id, "session_id": session_id,
    })
    return StreamingResponse(
        sse_stream(req.query, trace_id, session_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",   # 关掉 nginx 缓冲，否则字会攒成一大块才出
            TRACE_ID_HEADER: trace_id,   # 响应头也回传 traceId，前端可直接展示/上报
        },
    )


@app.post("/chat")
def chat_with_db(req: QueryRequest,
                 x_session_id: str | None = Header(default=None, alias=SESSION_HEADER)):
    """非流式接口保留，老调用方（以及排障）继续可用。"""
    started_at = time.perf_counter()
    session_id = normalize_session_id(x_session_id)
    log.info("收到查询请求", extra={
        "step": "chat_in", "user_query": req.query, "session_id": session_id,
    })

    try:
        final = finalize(
            req.query,
            "".join(stream_llm(build_messages(req.query, session_id))),
            session_id,
        )
    except SQLGuardError as exc:
        log.warning("查询生成失败", extra={
            "step": "chat_out", "status": "error", "error_code": exc.code,
            "user_query": req.query, "error": str(exc),
            "duration_ms": elapsed_ms(started_at),
        })
        return {"code": 503, "status": "error", "user_query": req.query,
                "generated_sql": "", "data": exc.user_message,
                "message": exc.user_message, "error_code": exc.code}
    except Exception:
        log.exception("调用大模型失败", extra={
            "step": "chat_out", "status": "error", "error_code": "INTERNAL_ERROR",
            "user_query": req.query, "duration_ms": elapsed_ms(started_at),
        })
        return {"code": 503, "status": "error", "user_query": req.query,
                "generated_sql": "", "data": "查询服务暂时不可用，请稍后重试。",
                "message": "查询服务暂时不可用，请稍后重试。", "error_code": "INTERNAL_ERROR"}

    log.info("查询处理完成", extra={
        "step": "chat_out", "status": final["status"], "user_query": req.query,
        "generated_sql": final["sql"], "duration_ms": elapsed_ms(started_at),
    })
    return {
        "code": 200 if final["status"] == "ok" else 422,
        "trace_id": get_trace_id(),
        "user_query": req.query,
        "generated_sql": final["sql"],
        "data": final["data"],
        "message": final["message"],
        "status": final["status"],
        "error_code": final["error_code"],
        "used_history": final.get("used_history", False),
    }
