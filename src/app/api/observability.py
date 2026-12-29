"""可观测记录：把一次对话的查询历史写入 query_history。

记录是旁路逻辑：失败只记日志，绝不阻断主流程。
"""

from typing import Any

import psycopg_pool
from loguru import logger


async def record_query_start(
    db_pool: psycopg_pool.AsyncConnectionPool,
    api_key_id: str,
    connection_id: str | None,
    question: str,
    trace_id: str,
) -> str | None:
    """开始一条查询，返回 query_history 记录 id（供结束更新）。"""
    try:
        async with db_pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO query_history "
                "(api_key_id, connection_id, natural_language_query, "
                "trace_id, status, tool_calls) "
                "VALUES (%s, %s, %s, %s, 'started', 0) "
                "RETURNING id",
                (api_key_id, connection_id, question, trace_id),
            )
            row = await cur.fetchone()
            return str(row[0])
    except Exception as exc:  # noqa: BLE001
        logger.warning("record_query_start failed: {exc}", exc=exc)
        return None


async def record_query_end(
    db_pool: psycopg_pool.AsyncConnectionPool,
    query_id: str | None,
    status: str,
    latency_ms: int,
    error_type: str | None,
    tool_calls: int,
) -> None:
    """更新一条查询的最终状态与指标。"""
    if not query_id:
        return
    try:
        async with db_pool.connection() as conn:
            await conn.execute(
                "UPDATE query_history "
                "SET status = %s, latency_ms = %s, "
                "error_type = %s, tool_calls = %s "
                "WHERE id = %s",
                (status, latency_ms, error_type, tool_calls, query_id),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("record_query_end failed: {exc}", exc=exc)


async def record_usage_event(
    db_pool: psycopg_pool.AsyncConnectionPool,
    api_key_id: str,
    model: str,
    trace_id: str,
    latency_ms: int,
    error_type: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """记录一次模型调用事件（token 消耗、延迟、错误）。"""
    try:
        async with db_pool.connection() as conn:
            await conn.execute(
                "INSERT INTO usage_events "
                "(api_key_id, model, input_tokens, output_tokens, "
                "trace_id, latency_ms, error_type) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    api_key_id,
                    model,
                    input_tokens,
                    output_tokens,
                    trace_id,
                    latency_ms,
                    error_type,
                ),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("record_usage_event failed: {exc}", exc=exc)
