import json
from typing import Annotated, Any, Literal

import duckdb
import sqlglot
from langgraph.types import interrupt
from loguru import logger
from pydantic import BaseModel, Field

from app.connectors.service import ConnectionService
from app.graphs.chat.state import ChatGraphState
from app.models.graph.interrupts import (
    QueryExecutorHumanFeedback,
)
from app.tools.base import BaseTool
from app.tools.pii import mask_pii


_BLOCKED_TABLE_FUNCTIONS = frozenset(
    {
        # DuckDB 文件读取类表函数：包在 SELECT 里可读服务器任意文件
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_ndjson_auto",
        "read_text",
        "read_blob",
        "parquet_scan",
        "parquet_metadata",
        "glob",
    }
)

# 常见数据文件扩展名：表名以这些后缀结尾，多半是在读文件而非查表
_FILE_EXTENSIONS = frozenset(
    {
        ".csv",
        ".tsv",
        ".parquet",
        ".json",
        ".jsonl",
        ".ndjson",
        ".txt",
        ".db",
        ".sqlite",
        ".duckdb",
    }
)


def _table_reads_file(table: "sqlglot.exp.Table") -> bool:
    """判断一个表引用是否是 DuckDB 的「字符串表名 = 读文件」攻击。"""
    this = table.this
    # 单引号字符串字面量作为表名（如 FROM '/etc/passwd'）
    if isinstance(this, sqlglot.exp.Literal):
        return True
    name = str(getattr(table, "name", "") or "").lower()
    if not name:
        return False
    # 含路径分隔符，或以内置数据文件扩展名结尾 → 判定为读文件
    if "/" in name or "\\" in name:
        return True
    return any(name.endswith(ext) for ext in _FILE_EXTENSIONS)


def validate_read_only(sql: str) -> bool:
    try:
        statements = sqlglot.parse(sql)
    except sqlglot.errors.ParseError:
        return False

    # 过滤掉解析器可能返回的 None 占位符
    statements = [s for s in statements if s is not None]

    # 单语句限制：只允许恰好一条语句，防多语句拼接绕过
    if len(statements) != 1:
        return False

    stmt = statements[0]
    if not isinstance(stmt, sqlglot.exp.Select):
        return False

    # 表函数黑名单：拦截 DuckDB 文件读取类表函数
    # 注意：read_csv_auto 等会被 sqlglot 解析成 Anonymous，
    # 其真实函数名在 .name（sql_name() 只会返回 "ANONYMOUS"）
    for node in stmt.find_all(sqlglot.exp.Func):
        names = {node.sql_name().lower()}
        raw_name = getattr(node, "name", None)
        if raw_name:
            names.add(str(raw_name).lower())
        if names & _BLOCKED_TABLE_FUNCTIONS:
            return False

    # 字符串表名 / 路径表名：拦截「FROM '文件'」读文件
    for table in stmt.find_all(sqlglot.exp.Table):
        if _table_reads_file(table):
            return False

    return True


class QueryExecutorInput(BaseModel):
    purpose: Annotated[
        Literal["intermediate", "final"],
        Field(
            description=(
                "Indicates the query's role. "
                "'final' queries directly answer "
                "the user's question, "
                "'intermediate' queries are for "
                "data exploration."
            )
        ),
    ]
    query: Annotated[
        str,
        Field(
            description=(
                "SQL query to execute "
                "against the database"
            ),
        ),
    ]
    explanation: Annotated[
        str,
        Field(
            description=(
                "A concise natural-language explanation of "
                "what data this SQL retrieves (tables, filters, "
                "aggregations) and why it is needed to answer "
                "the user's question. This is shown to the user "
                "for approval before execution."
            )
        ),
    ]


class QueryExecutorTool(
    BaseTool[ChatGraphState, QueryExecutorInput, str],
    arbitrary_types_allowed=True,
):
    name: str = "query_executor"
    description: str = (
        "Executes a read-only SQL query against "
        "the connected database."
    )
    input_schema: type[QueryExecutorInput] = (
        QueryExecutorInput
    )

    conn: duckdb.DuckDBPyConnection | None = None
    registry: Any = None  # DuckDBRegistry，按会话取连接
    connection_service: Any = None

    async def __call__(
        self,
        input_data: QueryExecutorInput,
        state: ChatGraphState,
    ) -> str:
        if not validate_read_only(input_data.query):
            return json.dumps(
                {
                    "error": "REJECTED",
                    "message": (
                        "Only SELECT queries are "
                        "allowed. DDL and DML "
                        "statements are blocked."
                    ),
                }
            )

        should_interrupt = (
            state.interrupt_policy == "always"
            or (
                state.interrupt_policy == "final"
                and input_data.purpose == "final"
            )
        )
        query_modified = False
        human_reason = None

        if should_interrupt:
            human_feedback = interrupt(
                value={
                    "query": input_data.query,
                    "purpose": input_data.purpose,
                    "explanation": input_data.explanation,
                }
            )
            human_feedback = (
                QueryExecutorHumanFeedback.model_validate(
                    obj=human_feedback
                )
            )   # 校验传回的原始数据并转成pydantic模型
            if human_feedback.query != input_data.query:
                logger.debug(
                    "Human modified proposed query."
                )
                query_modified = True
                human_reason = human_feedback.reason
                input_data.query = human_feedback.query

                if not validate_read_only(
                    input_data.query
                ):
                    return json.dumps(
                        {
                            "error": "REJECTED",
                            "message": (
                                "Modified query must "
                                "also be SELECT-only."
                            ),
                        }
                    )
        if (
            state.connection_id
            and self.connection_service
        ):
            return await self._execute_via_connector(
                input_data,
                state,
                query_modified,
                human_reason,
            )
        return await self._execute_via_duckdb(
            input_data,
            query_modified,
            human_reason,
            self._resolve_session_conn(state),
        )

    def _resolve_session_conn(
        self, state: ChatGraphState
    ) -> duckdb.DuckDBPyConnection:
        """按会话（api_key_id）取该会话专属的 DuckDB 连接。

        优先用注册表（会话隔离）；兼容旧注入方式（单连接）。
        """
        if self.registry is not None:
            key = state.api_key_id or "default"
            return self.registry.get(key)
        if self.conn is not None:
            return self.conn
        raise RuntimeError(
            "No DuckDB connection available: "
            "registry and conn are both unset."
        )

    async def _execute_via_connector(
        self,
        input_data: QueryExecutorInput,
        state: ChatGraphState,
        query_modified: bool,
        human_reason: str | None,
    ) -> str:
        try:
            svc: ConnectionService = (
                self.connection_service
            )
            raw = await svc.execute_query(
                state.connection_id,  # type: ignore
                input_data.query,
            )
            result = json.loads(raw)
            # PII 脱敏：外部连接结果同样遮蔽敏感列
            if (
                isinstance(result, dict)
                and isinstance(result.get("results"), list)
            ):
                result["results"] = mask_pii(
                    result["results"]
                )
            if query_modified:
                result["executed_query"] = (
                    input_data.query
                )
                result["reason"] = (
                    human_reason or "No reason provided."
                )
                result["message"] = (
                    "User modified the proposed query."
                )
            return json.dumps(result, default=str)
        except Exception as exc:
            logger.exception(
                "Connector query execution failed.",
                exc=exc,
            )
            return json.dumps(
                {
                    "error": str(exc.__class__),
                    "message": str(exc),
                },
                default=str,
            )

    async def _execute_via_duckdb(
        self,
        input_data: QueryExecutorInput,
        query_modified: bool,
        human_reason: str | None,
        conn: duckdb.DuckDBPyConnection,
    ) -> str:
        try:
            conn.execute(input_data.query)

            if conn.description is None:
                rows_affected = getattr(
                    conn, "rowcount", None
                )
                return json.dumps(
                    dict(
                        message=(
                            "Query executed successfully"
                        ),
                        rows_affected=rows_affected,
                    ),
                    default=str,
                )

            columns = [
                desc[0]
                for desc in conn.description
            ]
            rows = conn.fetchall()
            result = [
                dict(zip(columns, r)) for r in rows
            ]
            # PII 脱敏：敏感列在进入 LLM 前遮蔽
            result = mask_pii(result)
            logger.info(
                "Query returned {n} rows.",
                n=len(result),
            )

            if query_modified:
                return json.dumps(
                    obj=dict(
                        message=(
                            "User modified the "
                            "proposed query."
                        ),
                        executed_query=input_data.query,
                        reason=(
                            human_reason
                            or "No reason provided."
                        ),
                        results=result,
                    ),
                    default=str,
                )
            return json.dumps(
                obj=dict(
                    message=(
                        "Query executed successfully"
                    ),
                    results=result,
                ),
                default=str,
            )

        except Exception as exc:
            code = str(exc.__class__)
            logger.exception(
                "DuckDB query execution failed.",
                exc=exc,
            )
            return json.dumps(
                {
                    "error": code,
                    "message": str(exc),
                },
                default=str,
            )
