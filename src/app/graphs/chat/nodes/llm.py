import json
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from langchain_core.runnables.config import RunnableConfig
from langgraph.types import StreamWriter
from loguru import logger
from openai import AsyncOpenAI
from pydantic.json_schema import JsonSchemaValue

from app.graphs import Node
from app.utils import PromptStore

from ..state import ChatGraphState


def _to_openai_tool(
    schema: dict[str, Any],
) -> dict[str, Any]:
    """把 Anthropic 格式的 tool schema 转成 OpenAI 格式。"""
    return {
        "type": "function",
        "function": {
            "name": schema["name"],
            "description": schema.get("description", ""),
            "parameters": schema.get(
                "input_schema",
                {"type": "object", "properties": {}},
            ),
        },
    }

def _to_openai_messages(
    anthropic_msgs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把 Anthropic 格式的消息历史转成 OpenAI 格式。"""
    result: list[dict[str, Any]] = []

    for msg in anthropic_msgs:
        role = msg["role"]
        content = msg["content"]

        # 纯字符串，直接过
        if isinstance(content, str):
            result.append({"role": role, "content": content})
            continue

        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        tool_results: list[dict[str, Any]] = []

        for block in content:
            btype = block.get("type")

            if btype == "text":
                text_parts.append(block["text"])

            elif btype == "tool_use":
                tool_calls.append({
                    "id": block["id"],
                    "type": "function",
                    "function": {
                        "name": block["name"],
                        "arguments": json.dumps(block["input"]),
                    },
                })

            elif btype == "tool_result":
                raw = block.get("content", "")
                if not isinstance(raw, str):
                    raw = json.dumps(raw)
                tool_results.append({
                    "role": "tool",
                    "tool_call_id": block["tool_use_id"],
                    "content": raw,
                })

        # tool_result 必须单独成 role=tool 的消息
        if tool_results:
            result.extend(tool_results)
            continue

        if role == "assistant":
            out: dict[str, Any] = {
                "role": "assistant",
                "content": "".join(text_parts) if text_parts else None,
            }
            if tool_calls:
                out["tool_calls"] = tool_calls
            result.append(out)
        else:
            result.append({
                "role": role,
                "content": "".join(text_parts),
            })

    return result

class LLM(Node[ChatGraphState]):
    name = "llm"

    def __init__(
        self,
        openai_client: AsyncOpenAI,
        tool_schemas: dict[str, dict[str, str | JsonSchemaValue]],
        prompt_store: PromptStore,
    ) -> None:
        self.openai_client = openai_client
        self.prompt_store = prompt_store
        self.tool_schemas = [
            _to_openai_tool(s) for s in tool_schemas.values()
        ]

    def _validate_config(
        self, config: RunnableConfig
    ) -> dict[str, Any]:
        node_config = config.get(
            "configurable", {}
        ).get(self.name)
        if not node_config:
            raise KeyError(
                f"Configuration for node "
                f"'{self.name}' is missing "
                f"in 'configurable'."
            )

        for key in ("primary_model", "secondary_model"):
            if key not in node_config:
                raise KeyError(
                    f"'{key}' is required in the "
                    f"configuration for "
                    f"node '{self.name}'."
                )

        return node_config

    # 组装 prompt和消息列表
    async def _stream_with_model(
        self,
        model_name: str,
        node_config: dict[str, Any],
        state: ChatGraphState,
    ) -> AsyncIterator[Any]:
        """Stream from a specific model (OpenAI-compatible)."""

        mode = node_config.get("mode", "generate")
        tables = node_config.get("tables", "")
        business_rules = node_config.get("business_rules", "")
        rendered_prompt = (
            self.prompt_store.get_prompt(
                "system.jinja2"
            ).render(
                tables=tables,
                mode=mode,
                business_rules=business_rules,
            )
        )

        system_content = (
            f"<current_date> "
            f"{datetime.now(timezone.utc).date()}"
            f" </current_date>\n\n"
            f"{rendered_prompt}"
        )

        messages = [
        {"role": "system", "content": system_content},
        *_to_openai_messages(state.messages),   
        ]

        stream = await self.openai_client.chat.completions.create(
            model=model_name,
            max_tokens=node_config.get("max_tokens", 16_384),
            messages=messages,  # type: ignore
            tools=self.tool_schemas,  # type: ignore
            stream=True,
        )
        return stream  # type: ignore[return-value]

    # 执行流、积累结果、返回新 state
    async def _execute_with_model(
        self,
        model_name: str,
        node_config: dict[str, Any],
        state: ChatGraphState,
        writer: StreamWriter,
    ) -> ChatGraphState:
        """Execute LLM call and parse OpenAI-style stream."""

        text_parts: list[str] = []
        # index -> {id, name, arguments}
        tool_calls: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        started_text = False
        started_tools: set[int] = set()

        stream = await self._stream_with_model(
            model_name=model_name,
            node_config=node_config,
            state=state,
        )

        async for chunk in stream:
            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta

            # 结束原因（图的流转控制条件）
            if choice.finish_reason:
                finish_reason = choice.finish_reason

            # 文本增量
            if delta.content:
                if not started_text:
                    writer({"block-start": "text"})
                    started_text = True
                text_parts.append(delta.content)
                writer({"text": delta.content})

            # 工具调用增量（按 index 累积）
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    if idx not in tool_calls:
                        tool_calls[idx] = {
                            "id": tc.id or "",
                            "name": (
                                tc.function.name
                                if tc.function and tc.function.name
                                else ""
                            ),
                            "arguments": "",
                        }
                    if tc.id:
                        tool_calls[idx]["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            tool_calls[idx]["name"] = (
                                tc.function.name
                            )
                        if tc.function.arguments:
                            if idx not in started_tools:
                                writer({"block-start": "tool-input"})
                                started_tools.add(idx)
                            tool_calls[idx]["arguments"] += (
                                tc.function.arguments
                            )
                            writer(
                                {
                                    "tool-input": (
                                        tc.function.arguments
                                    )
                                }
                            )

        # 组装最终 content（Anthropic 风格，保持下游兼容）
        content: list[dict[str, Any]] = []
        if text_parts:
            content.append(
                {"type": "text", "text": "".join(text_parts)}
            )
            writer({"block-end": "text"})

        for idx in sorted(tool_calls):
            tc = tool_calls[idx]
            try:
                parsed_input = json.loads(tc["arguments"] or "{}")
            except json.JSONDecodeError:
                parsed_input = {}
            content.append(
                {
                    "type": "tool_use",
                    "id": tc["id"],
                    "name": tc["name"],
                    "input": parsed_input,
                }
            )
            writer({"block-end": "tool-input"})

        # 映射 stop_reason（下游可能按 Anthropic 语义判断）
        stop_reason = {
            "stop": "end_turn",
            "tool_calls": "tool_use",
            "length": "max_tokens",
        }.get(finish_reason or "", finish_reason or "end_turn")

        return ChatGraphState(
            messages=[{"role": "assistant", "content": content}],
            stop_reason=str(stop_reason),
            interrupt_policy=state.interrupt_policy,
            connection_id=state.connection_id,
            api_key_id=state.api_key_id,
        )

    # langgraph调用入口
    async def __call__(
        self,
        state: ChatGraphState,
        config: RunnableConfig,
        writer: StreamWriter,
    ) -> ChatGraphState:
        node_config = self._validate_config(config=config)

        try:
            return await self._execute_with_model(
                model_name=node_config["primary_model"],
                node_config=node_config,
                state=state,
                writer=writer,
            )
        except Exception as primary_error:
            logger.opt(exception=True).warning(
                "Primary model `{model}` failed.",
                model=node_config["primary_model"],
            )
            try:
                return await self._execute_with_model(
                    model_name=node_config["secondary_model"],
                    node_config=node_config,
                    state=state,
                    writer=writer,
                )
            except Exception as fallback_error:
                logger.error(
                    "Both primary and fallback models failed. "
                    "Primary: `{primary_error}`, Fallback: `{fallback_error}`.",
                    primary_error=str(primary_error),
                    fallback_error=str(fallback_error),
                )
                raise Exception(
                    f"Both models failed - Primary "
                    f"({node_config['primary_model']}): "
                    f"{primary_error}, Fallback "
                    f"({node_config['secondary_model']}): "
                    f"{fallback_error}"
                ) from fallback_error