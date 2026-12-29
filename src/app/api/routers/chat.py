import json
import time
from typing import Annotated, Any, AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from ..dependencies import (
    ChatRouteDependencies,
    ResumeRouteDependencies,
    get_api_key_id,
    get_db_pool,
)
from ..observability import record_query_end, record_query_start
from ..trace import classify_error, get_trace_id

router = APIRouter(tags=["chat"])


def format_sse_event(
    event_type: str, data: dict[str, Any]
) -> str:
    return (
        f"event: {event_type}\n"
        f"data: {json.dumps(jsonable_encoder(data),ensure_ascii=False)}"
        "\n\n"
    )


async def _execute_stream(
    graph: CompiledStateGraph,
    input: Any,
    config: dict[str, Any],
    db_pool: Any,
    api_key_id: str,
    trace_id: str,
    question: str,
    connection_id: str | None,
) -> AsyncIterator[str]:
    query_id = await record_query_start(
        db_pool, api_key_id, connection_id, question, trace_id
    )
    started = time.time()
    tool_calls = 0
    try:
        async for mode, event in graph.astream(
            input=input,
            config=config,  # type: ignore
            stream_mode=["custom", "updates"],
        ):
            if mode == "updates":
                if "tool" in event:
                    tool_calls += 1
                if "__interrupt__" not in event:
                    continue

            # 防御：custom 模式下 writer 可能传入非 dict（如裸字符串），
            # 避免 .items() 崩溃
            if isinstance(event, str):
                yield format_sse_event(
                    event_type="text", data=event  # type: ignore[arg-type]
                )
                continue

            for event_type, event_data in event.items():  # type: ignore  # noqa: E501
                yield format_sse_event(
                    event_type=event_type,
                    data=event_data,
                )

        yield format_sse_event(
            event_type="complete",
            data={"status": "success"},
        )
        latency = int((time.time() - started) * 1000)
        await record_query_end(
            db_pool, query_id, "success", latency, None, tool_calls
        )
    except Exception as e:
        latency = int((time.time() - started) * 1000)
        await record_query_end(
            db_pool, query_id, "error", latency, classify_error(e), tool_calls
        )
        error_payload = {
            "status": "error",
            "error": str(e),
        }
        yield format_sse_event(
            event_type="error", data=error_payload
        )


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.post(
    "/stream/{user_id}/{thread_id}",
    status_code=200,
)

async def stream_chatbot_response(
    chat_dependencies: Annotated[
        ChatRouteDependencies,
        Depends(ChatRouteDependencies),
    ],
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    trace_id: Annotated[str, Depends(get_trace_id)],
    db_pool: Annotated[Any, Depends(get_db_pool)],
) -> StreamingResponse:
    req = chat_dependencies.request
    conn_id = req.connection_id

    tables_xml = req.tables_schema_xml
    if conn_id:
        svc = chat_dependencies.connection_service
        # 每次对话实时 introspect，避免 schema_catalog
        # 缓存导致外部库新增的表看不到
        tables_xml = await svc.refresh_schema(
            conn_id
        )

    input = {
        "messages": [
            {"role": "user", "content": req.content}
        ],
        "interrupt_policy": req.interrupt_policy,
        "connection_id": conn_id,
        "api_key_id": api_key_id,
    }
    # RAG：按 schema 指纹匹配知识库数据集，组装业务规则
    # （global 无条件 + 命中数据集的 L1 口径；未命中则只有通用方言）
    business_rules = (
        chat_dependencies.knowledge_matcher.build_business_rules(
            tables_xml
        )
    )
    config = {
        "configurable": {
            "llm": {
                **req.chat_model_settings.model_dump(),
                "tables": tables_xml,
                "mode": req.mode,
                "business_rules": business_rules,
            },
            "thread_id": str(
                chat_dependencies.thread_id
            ),
        },
        "metadata": {
            "user_id": str(chat_dependencies.user_id)
        },
    }

    return StreamingResponse(
        content=_execute_stream(
            graph=chat_dependencies.graph,
            input=input,
            config=config,
            db_pool=db_pool,
            api_key_id=api_key_id,
            trace_id=trace_id,
            question=req.content,
            connection_id=conn_id or None,
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post(
    "/stream/{user_id}/{thread_id}/resume",
    status_code=200,
)
async def resume_chatbot_response(
    resume_dependencies: Annotated[
        ResumeRouteDependencies,
        Depends(ResumeRouteDependencies),
    ],
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    trace_id: Annotated[str, Depends(get_trace_id)],
    db_pool: Annotated[Any, Depends(get_db_pool)],
) -> StreamingResponse:
    req = resume_dependencies.request
    input: Any = Command(
        resume={
            "query": req.query,
            "reason": req.reason,
        }
    )
    # resume 也要恢复 schema 上下文：连接模式取缓存
    # （stream 阶段刚 refresh 过），文件模式用前端回传 XML
    tables_xml = req.tables_schema_xml
    if req.connection_id:
        tables_xml = (
            await resume_dependencies.connection_service.get_cached_schema(
                req.connection_id
            )
            or ""
        )
    business_rules = (
        resume_dependencies.knowledge_matcher.build_business_rules(
            tables_xml
        )
    )
    config = {
        "configurable": {
            "llm": {
                **req.chat_model_settings.model_dump(),
                "tables": tables_xml or "",
                "business_rules": business_rules,
            },
            "thread_id": str(
                resume_dependencies.thread_id
            ),
        },
        "metadata": {
            "user_id": str(
                resume_dependencies.user_id
            )
        },
    }

    return StreamingResponse(
        content=_execute_stream(
            graph=resume_dependencies.graph,
            input=input,
            config=config,
            db_pool=db_pool,
            api_key_id=api_key_id,
            trace_id=trace_id,
            question="（中断后恢复）",
            connection_id=req.connection_id or None,
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
