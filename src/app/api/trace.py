"""可观测基础：trace_id 中间件 + 失败分类。

- TraceMiddleware：为每个 HTTP 请求生成/透传 trace_id，写入
  request.state 并回写到响应头 X-Trace-Id，使一次对话可被端到端追踪。
- classify_error：把异常归类为可观测的 error_type，供指标与看板统计。
"""

import uuid
from typing import Any

from fastapi.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

HEADER_NAME = "X-Trace-Id"


def classify_error(exc: BaseException) -> str:
    """把异常归类为 error_type，便于失败分布统计。"""
    msg = str(exc).lower()
    cls = exc.__class__.__name__.lower()

    if isinstance(exc, TimeoutError):
        return "timeout"
    if "timeout" in msg or "timed out" in msg or "timedout" in cls:
        return "timeout"

    if "parseerror" in cls or "syntax" in msg:
        return "syntax_error"

    # 模型 / API 调用失败
    if (
        "openai" in cls
        or "authentication" in msg
        or "api key" in msg
        or "invalid api key" in msg
        or "model" in msg and "not found" in msg
    ):
        return "llm_error"
    if "rate limit" in msg or "429" in msg:
        return "rate_limited"

    # SQL 执行错误（DuckDB / 数据库）
    if (
        "duckdb" in cls
        or "catalog error" in msg
        or "no such table" in msg
        or "binder error" in msg
        or "parser error" in msg
    ):
        return "execution_error"

    if "validation" in cls or "validationerror" in cls:
        return "validation_error"

    if "permission" in msg or "forbidden" in msg or "denied" in msg:
        return "permission_denied"
    if "401" in msg or "unauthorized" in msg or "unauthenticated" in msg:
        return "auth_error"

    return "unknown"


class TraceMiddleware:
    """为每个请求生成/透传 trace_id，并回写响应头。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        incoming = headers.get(HEADER_NAME.lower().encode(), b"")
        trace_id = incoming.decode() or str(uuid.uuid4())

        # 写入 scope state，供下游 request.state.trace_id 读取
        state = scope.setdefault("state", {})
        state["trace_id"] = trace_id

        async def send_with_trace(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                msg_headers = list(message.get("headers", []))
                msg_headers.append(
                    (HEADER_NAME.lower().encode(), trace_id.encode())
                )
                message["headers"] = msg_headers
            await send(message)

        await self.app(scope, receive, send_with_trace)  # type: ignore[arg-type]


def get_trace_id(request: Request) -> str:
    """依赖：返回当前请求的 trace_id。"""
    trace_id = getattr(request.state, "trace_id", None)
    if not trace_id:
        trace_id = str(uuid.uuid4())
        request.state.trace_id = trace_id
    return trace_id
