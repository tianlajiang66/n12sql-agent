"""统一日志配置：python-json-logger 输出单行 JSON + traceId 全链路贯穿。

三个设计点：
1. **输出到 stdout 的单行 JSON**：`docker logs n12sql-python` 一行一条，既能人眼直接看，
   也能被 Loki / ELK / CloudWatch 直接解析，不需要再写正则。
2. **traceId 存在 contextvars 里**：FastAPI 的同步接口、流式生成器都跑在线程池里，
   全局变量会被并发请求互相覆盖，contextvars 才是请求级隔离的正确做法。
3. **字段名和 Java 端（logstash-logback-encoder）对齐**：
   timestamp / level / service / logger / traceId / message + 业务字段
   （user_query / generated_sql / duration_ms / status），一条链路能直接按 traceId 串起来。
"""

from __future__ import annotations

import logging
import os
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime

try:  # python-json-logger >= 3.x
    from pythonjsonlogger.json import JsonFormatter as _BaseJsonFormatter
except ImportError:  # 2.x 的旧路径，保证换版本也不炸
    from pythonjsonlogger.jsonlogger import JsonFormatter as _BaseJsonFormatter

# 上下游约定的链路头，Java 的 TraceIdFilter / TraceRestTemplateInterceptor 也是这个
TRACE_ID_HEADER = "X-Trace-Id"

SERVICE_NAME = os.getenv("SERVICE_NAME", "python-ai")

# 请求级 traceId。default="-" 保证没有请求上下文时（如启动日志）也不会出现 null
_trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")


# ==================== traceId 上下文 ====================

def new_trace_id() -> str:
    """32 位 hex，和 Java 侧 UUID 去横线的格式保持一致"""
    return uuid.uuid4().hex


def set_trace_id(trace_id: str | None):
    """写入当前上下文，返回 token 供 reset_trace_id 还原"""
    return _trace_id_var.set(trace_id or "-")


def reset_trace_id(token) -> None:
    """请求结束必须还原：线程池里的线程是复用的，不还原会串到下一个请求"""
    try:
        _trace_id_var.reset(token)
    except (ValueError, LookupError):
        # token 属于别的上下文时 reset 会抛错，兜底成直接覆盖
        _trace_id_var.set("-")


def get_trace_id() -> str:
    return _trace_id_var.get()


# ==================== 时间格式 ====================

def _resolve_timezone():
    """优先用 TZ 环境变量指定的时区；容器里没有 tzdata 时降级为系统本地时区"""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(os.getenv("TZ", "Asia/Shanghai"))
    except Exception:
        return None


_TZ = _resolve_timezone()


def _iso_timestamp(created: float) -> str:
    """ISO8601 带毫秒和时区偏移，例如 2026-11-21T19:12:03.451+08:00"""
    if _TZ is not None:
        return datetime.fromtimestamp(created, tz=_TZ).isoformat(timespec="milliseconds")
    return datetime.fromtimestamp(created).astimezone().isoformat(timespec="milliseconds")


# ==================== JSON Formatter ====================

class TraceJsonFormatter(_BaseJsonFormatter):
    """在 python-json-logger 基础上补齐 traceId / service，并固定字段顺序。

    add_fields 是 v2 / v3 都提供的扩展点，所以升级库版本不用改这里的代码。
    """

    def add_fields(self, log_record, record, message_dict):
        super().add_fields(log_record, record, message_dict)

        # 显式写在日志记录上的 traceId 优先，其次取上下文（正常情况下两者一致）
        log_record["traceId"] = getattr(record, "traceId", None) or get_trace_id()
        log_record["timestamp"] = _iso_timestamp(record.created)
        log_record["level"] = record.levelname
        log_record["service"] = SERVICE_NAME
        log_record["logger"] = record.name

        # 清掉库自带的冗余字段，避免同一份信息出现两种叫法；
        # color_message 是 uvicorn 给终端上色的版本，带 ANSI 转义码，写进 JSON 只会是垃圾
        for noisy in ("levelname", "name", "taskName", "color_message"):
            log_record.pop(noisy, None)

        # 固定字段在前、业务字段（extra 传入的）在后，日志肉眼扫起来更稳定
        head = ("timestamp", "level", "service", "logger", "traceId", "message")
        ordered = {k: log_record[k] for k in head if k in log_record}
        ordered.update({k: v for k, v in log_record.items() if k not in ordered})

        log_record.clear()
        log_record.update(ordered)


def setup_logging(level: str | None = None) -> None:
    """替换 root handler。必须在 uvicorn 配置完自己的日志之后调用（模块导入时即调用）。"""
    log_level = (level or os.getenv("LOG_LEVEL", "INFO")).upper()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        TraceJsonFormatter(
            "%(message)s",
            # 中文不转义成 \u4f60，docker logs 里能直接看懂用户问了什么
            json_ensure_ascii=False,
        )
    )

    root = logging.getLogger()
    for old in root.handlers[:]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(log_level)

    # uvicorn 默认自带 handler 且不向上传播，这里清掉并改成走 root 的 JSON handler，
    # 否则启动/访问日志会以纯文本混在 JSON 里
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(log_level)

    # 第三方库降噪：这些库的 INFO 对排查业务没帮助，只会淹没关键日志
    for name in ("urllib3", "requests", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    # uvicorn.access 访问日志压掉：TraceIdMiddleware 已经打了带 traceId + 耗时的
    # "HTTP 请求完成"，再留一份只会让同一次请求出现两行重复日志
    # （和 Dockerfile 里的 --no-access-log 双保险，本地直接 uvicorn 启动时也不会重复）
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    logging.getLogger("nl2sql").info(
        "日志系统已就绪 mode=json level=%s service=%s tz=%s",
        log_level, SERVICE_NAME, os.getenv("TZ", "Asia/Shanghai"),
    )
