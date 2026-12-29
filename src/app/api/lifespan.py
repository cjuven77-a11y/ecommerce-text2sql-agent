import os
from contextlib import asynccontextmanager
from typing import AsyncIterator, TypedDict

import psycopg_pool
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import (
    AsyncPostgresSaver,
)
from langgraph.graph.state import CompiledStateGraph
from loguru import logger
from openai import AsyncOpenAI

from app.config import get_settings
from app.connectors import ConnectionService
from app.connectors.duckdb_registry import DuckDBRegistry
from app.db import (
    QueryStore,
    create_db_connection_pool,
)
from app.graphs import create_chat_graph
from app.knowledge import KnowledgeMatcher
from app.tools import get_tool_handler
from app.utils import PromptStore

load_dotenv()

from psycopg import AsyncConnection  # noqa: E402  (需在 load_dotenv 之后)


class AppState(TypedDict):
    db_pool: psycopg_pool.AsyncConnectionPool
    duckdb_registry: DuckDBRegistry
    graph: CompiledStateGraph
    prompt_store: PromptStore
    query_store: QueryStore
    connection_service: ConnectionService
    knowledge_matcher: KnowledgeMatcher


_TABLE_DDL_KEYS = [
    "ddl.create_api_keys",
    "ddl.create_connections",
    "ddl.create_schema_catalog",
    "ddl.create_query_history",
    "ddl.create_usage_events",
    "ddl.create_indexes",
]


async def _initialize_tables(
    db_pool: psycopg_pool.AsyncConnectionPool,
    query_store: QueryStore,
) -> None:
    async with db_pool.connection() as conn:
        async with conn.transaction():
            for key in _TABLE_DDL_KEYS:
                try:
                    ddl = query_store.get_query(key)
                    await conn.execute(ddl)  # type: ignore
                except KeyError:
                    logger.warning(
                        "DDL query {key} not found, "
                        "skipping.",
                        key=key,
                    )
    logger.info("Application tables initialized")


@asynccontextmanager
async def lifespan(
    app: FastAPI,
) -> AsyncIterator[AppState]:
    settings = get_settings()

    if settings.is_production and not settings.fernet_key:
        raise RuntimeError(
            "FERNET_KEY must be set in production. "
            "Generate one with: python -c "
            "\"from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())\""
        )

    db_pool = create_db_connection_pool(
        settings=settings
        
    )
    await db_pool.open()
    logger.info("Database pool ready")

    duckdb_registry = DuckDBRegistry()
    openai_client = AsyncOpenAI(
        api_key=os.getenv("OPENAI_API_KEY"),
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.deepseek.com/v1"),
    )
    logger.info("Services initialized")

    if settings.fernet_key:
        cipher = Fernet(settings.fernet_key.encode())
    else:
        cipher = Fernet(Fernet.generate_key())
        logger.warning(
            "No FERNET_KEY set. Using ephemeral key. "
            "Encrypted data will not survive restarts."
        )

    connection_service = ConnectionService(
        db_pool=db_pool, cipher=cipher
    )

    tool_handler = get_tool_handler(
        dependencies={
            "registry": duckdb_registry,
            "connection_service": connection_service,
        }
    )
    prompt_store = PromptStore(
        prompts_dir=settings.paths.prompts_dir
    )
    query_store = QueryStore(
        base_query_path=settings.paths.queries_dir
    )
    knowledge_matcher = KnowledgeMatcher(
        settings.paths.knowledge_dir
    )

    await _initialize_tables(db_pool, query_store)

    # 用独立的 autocommit 连接跑 LangGraph 的建表
    # （CREATE INDEX CONCURRENTLY 不能在事务块里执行）
    setup_conn = await AsyncConnection.connect(
        settings.db.connection_string,
        autocommit=True,
    )
    try:
        setup_checkpointer = AsyncPostgresSaver(
            conn=setup_conn,  # type: ignore
        )
        await setup_checkpointer.setup()
    finally:
        await setup_conn.close()
    logger.info("Checkpointer tables initialized")

        
    # graph 用的 checkpointer 仍走连接池
    checkpointer = AsyncPostgresSaver(
        conn=db_pool,       # type: ignore
    )  

    graph = create_chat_graph(
        openai_client=openai_client,
        tool_handler=tool_handler,
        prompt_store=prompt_store,
        checkpointer=checkpointer,
    )

    yield {
        "db_pool": db_pool,
        "duckdb_registry": duckdb_registry,
        "graph": graph,
        "prompt_store": prompt_store,
        "query_store": query_store,
        "connection_service": connection_service,
        "knowledge_matcher": knowledge_matcher,
    }

    logger.info("Shutting down services")
    await db_pool.close()
    duckdb_registry.close_all()
    await openai_client.close()
    logger.info("Shutdown complete")
