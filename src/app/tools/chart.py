import json
from decimal import Decimal
from typing import Annotated, Any, Literal

import duckdb
from loguru import logger
from pydantic import BaseModel, Field

from app.graphs.chat.state import ChatGraphState
from app.tools.base import BaseTool
from app.tools.pii import mask_pii

from .db import validate_read_only

MAX_CHART_ROWS = 200
PIE_MAX_SLICES = 10


class ChartGeneratorInput(BaseModel):
    sql: Annotated[
        str,
        Field(
            description=(
                "The exact read-only SELECT query whose "
                "result should be visualized. The tool "
                "re-executes this SQL to fetch the data, "
                "so never copy data rows into arguments."
            )
        ),
    ]
    chart_type: Annotated[
        Literal["bar", "line", "area", "pie", "scatter"],
        Field(
            description=(
                "bar: category comparison. "
                "line/area: trend over time or order. "
                "pie: part-of-whole (few categories). "
                "scatter: correlation between two "
                "numeric columns."
            )
        ),
    ]
    title: Annotated[
        str,
        Field(description="Short chart title."),
    ]
    label_column: Annotated[
        str | None,
        Field(
            description=(
                "Column used for x-axis categories or "
                "pie slice names. Required for "
                "bar/line/area/pie. For scatter, pass "
                "the numeric x column here."
            )
        ),
    ] = None
    value_columns: Annotated[
        list[str],
        Field(
            description=(
                "One or more numeric columns to plot "
                "as series values. For scatter, the "
                "first column is the y axis."
            )
        ),
    ]


def _to_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class ChartGeneratorTool(
    BaseTool[ChatGraphState, ChartGeneratorInput, str],
    arbitrary_types_allowed=True,
):
    name: str = "chart_generator"
    description: str = (
        "Generates a chart specification from the "
        "result of a read-only SQL query. The tool "
        "executes the SQL itself, validates the chart "
        "configuration against the real result columns, "
        "and returns a declarative chart spec that is "
        "rendered for the user."
    )
    input_schema: type[ChartGeneratorInput] = (
        ChartGeneratorInput
    )

    conn: duckdb.DuckDBPyConnection | None = None
    registry: Any = None  # DuckDBRegistry，按会话取连接
    connection_service: Any = None

    def _resolve_session_conn(
        self, state: ChatGraphState
    ) -> duckdb.DuckDBPyConnection:
        """按会话取该会话专属的 DuckDB 连接。"""
        if self.registry is not None:
            key = state.api_key_id or "default"
            return self.registry.get(key)
        if self.conn is not None:
            return self.conn
        raise RuntimeError(
            "No DuckDB connection available: "
            "registry and conn are both unset."
        )

    async def __call__(
        self,
        input_data: ChartGeneratorInput,
        state: ChatGraphState,
    ) -> str:
        if not validate_read_only(input_data.sql):
            return json.dumps(
                {
                    "error": "REJECTED",
                    "message": (
                        "Only SELECT queries are "
                        "allowed for chart "
                        "generation."
                    ),
                }
            )

        payload = await self._execute(input_data.sql, state)

        if "error" in payload:
            return json.dumps(payload, default=str)

        rows = payload.get("results") or []
        return json.dumps(
            self._build_chart(input_data, rows),
            default=str,
        )

    async def _execute(
        self,
        sql: str,
        state: ChatGraphState,
    ) -> dict[str, Any]:
        try:
            if state.connection_id and self.connection_service:
                raw = (
                    await self.connection_service.execute_query(
                        state.connection_id, sql
                    )
                )
                return json.loads(raw)

            conn = self._resolve_session_conn(state)
            conn.execute(sql)
            if conn.description is None:
                return {"error": "NO_RESULT", "message": "Query returned no result set."}
            columns = [
                desc[0] for desc in conn.description
            ]
            fetched = conn.fetchall()
            rows = [
                dict(zip(columns, r)) for r in fetched
            ]
            return {
                "results": mask_pii(rows)
            }
        except Exception as exc:
            logger.exception("Chart data query failed.", exc=exc)
            return {
                "error": str(exc.__class__),
                "message": str(exc),
            }

    def _build_chart(
        self,
        input_data: ChartGeneratorInput,
        rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not rows:
            return {
                "message": "empty_dataset",
                "chart_spec": None,
                "hint": (
                    "The query returned no rows. "
                    "Explain the empty result to the "
                    "user instead of drawing a chart."
                ),
            }

        columns = list(rows[0].keys())

        label = input_data.label_column
        values = input_data.value_columns

        if not values:
            return {
                "error": "INVALID_CHART_CONFIG",
                "message": "value_columns must not be empty.",
                "available_columns": columns,
            }

        missing = [
            c
            for c in ([label] if label else []) + values
            if c not in columns
        ]
        if missing:
            return {
                "error": "INVALID_CHART_CONFIG",
                "message": (
                    f"Column(s) {missing} not found in "
                    "the query result."
                ),
                "available_columns": columns,
            }

        truncated = False
        if len(rows) > MAX_CHART_ROWS:
            rows = rows[:MAX_CHART_ROWS]
            truncated = True

        # pie: merge small slices into "Other"
        if input_data.chart_type == "pie" and len(rows) > PIE_MAX_SLICES:
            first_value = values[0]
            rows = sorted(
                rows,
                key=lambda r: _to_number(r.get(first_value)) or 0,
                reverse=True,
            )
            head = rows[: PIE_MAX_SLICES - 1]
            tail_sum = sum(
                _to_number(r.get(first_value)) or 0
                for r in rows[PIE_MAX_SLICES - 1 :]
            )
            merged = {
                k: (tail_sum if k == first_value else "Other")
                for k in columns
            }
            rows = head + [merged]

        categories = (
            [str(r.get(label)) for r in rows]
            if label
            else [str(i) for i in range(len(rows))]
        )
        series = [
            {
                "name": col,
                "data": [
                    _to_number(r.get(col)) for r in rows
                ],
            }
            for col in values
        ]

        spec = {
            "chart_type": input_data.chart_type,
            "title": input_data.title,
            "categories": categories,
            "series": series,
            "truncated": truncated,
        }
        return {
            "message": "Chart generated successfully.",
            "chart_spec": spec,
            "row_count": len(rows),
            "source_sql": input_data.sql,
        }
