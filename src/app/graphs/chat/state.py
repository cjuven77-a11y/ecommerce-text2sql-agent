from dataclasses import dataclass, field
from typing import Annotated, Any

from app.models.graph.interrupts import InterruptPolicy


def merge_lists(
    old: list[Any], new: list[Any]
) -> list[Any]:
    return old + new


@dataclass(slots=True)   # 限制实例只能拥有声明的字段
class ChatGraphState:
    messages: Annotated[
        list[dict[Any, Any]], merge_lists
    ]
    stop_reason: str = field(default_factory=str)  # 默认空字符串
    interrupt_policy: InterruptPolicy = "always"   # 控制SQL执行前是否人工审批
    connection_id: str | None = None
    api_key_id: str | None = None  # 会话隔离键：定位该会话专属的 DuckDB 连接
