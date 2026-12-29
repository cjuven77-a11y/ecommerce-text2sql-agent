"""可观测看板：/metrics 端点。

输出 P50/P95 延迟、成功/失败分布、按错误类型分类、按天趋势。
"""

from typing import Annotated, Any

import psycopg_pool
from fastapi import APIRouter, Depends, Query
from fastapi.requests import HTTPConnection

from ..dependencies import get_api_key_id

router = APIRouter(tags=["metrics"])


async def _get_db_pool(
    request: HTTPConnection,
) -> psycopg_pool.AsyncConnectionPool:
    return request.state.db_pool


@router.get("/metrics")
async def get_metrics(
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    db_pool: Annotated[
        psycopg_pool.AsyncConnectionPool,
        Depends(_get_db_pool),
    ],
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        # 总览：总数 / 成功 / 失败
        cur = await conn.execute(
            "SELECT "
            "COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE status = 'success') AS success, "
            "COUNT(*) FILTER (WHERE status = 'error') AS error "
            "FROM query_history "
            "WHERE api_key_id = %s "
            "AND created_at >= now() - make_interval(days => %s)",
            (api_key_id, days),
        )
        row = await cur.fetchone()

        # 延迟分位数
        cur = await conn.execute(
            "SELECT "
            "percentile_cont(0.5) WITHIN GROUP "
            "(ORDER BY latency_ms) AS p50, "
            "percentile_cont(0.95) WITHIN GROUP "
            "(ORDER BY latency_ms) AS p95 "
            "FROM query_history "
            "WHERE api_key_id = %s AND latency_ms IS NOT NULL "
            "AND created_at >= now() - make_interval(days => %s)",
            (api_key_id, days),
        )
        lat = await cur.fetchone()

        # 失败分布（按 error_type）
        cur = await conn.execute(
            "SELECT error_type, COUNT(*) AS cnt "
            "FROM query_history "
            "WHERE api_key_id = %s AND error_type IS NOT NULL "
            "AND created_at >= now() - make_interval(days => %s) "
            "GROUP BY error_type ORDER BY cnt DESC",
            (api_key_id, days),
        )
        err_rows = await cur.fetchall()

        # 按天趋势
        cur = await conn.execute(
            "SELECT date_trunc('day', created_at)::date AS day, "
            "COUNT(*) AS requests, "
            "COUNT(*) FILTER (WHERE status = 'error') AS errors "
            "FROM query_history "
            "WHERE api_key_id = %s "
            "AND created_at >= now() - make_interval(days => %s) "
            "GROUP BY day ORDER BY day DESC",
            (api_key_id, days),
        )
        day_rows = await cur.fetchall()

    total = int(row[0] or 0)  # type: ignore[index]
    success = int(row[1] or 0)  # type: ignore[index]
    error = int(row[2] or 0)  # type: ignore[index]

    def _ms(v: Any) -> int | None:
        return int(round(v)) if v is not None else None

    return {
        "period_days": days,
        "overview": {
            "total_requests": total,
            "success_requests": success,
            "error_requests": error,
            "success_rate": round(success / total, 4) if total else 0,
            "p50_latency_ms": _ms(lat[0]) if lat else None,
            "p95_latency_ms": _ms(lat[1]) if lat else None,
        },
        "error_distribution": [
            {"error_type": r[0], "count": int(r[1])}
            for r in err_rows
        ],
        "daily": [
            {
                "day": str(r[0]),
                "requests": int(r[1]),
                "errors": int(r[2]),
            }
            for r in day_rows
        ],
    }
