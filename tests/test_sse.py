"""SSE 事件格式（format_sse_event）的单元测试。

验证事件格式符合 SSE 规范：
event: <type>\\ndata: <json>\\n\\n，且中文不转义。
"""

import json

from app.api.routers.chat import format_sse_event


def test_event_format_matches_sse_spec():
    result = format_sse_event("token", {"text": "hello"})
    assert result == 'event: token\ndata: {"text": "hello"}\n\n'


def test_event_ends_with_double_newline():
    result = format_sse_event("complete", {"status": "success"})
    assert result.endswith("\n\n")


def test_chinese_is_not_escaped():
    result = format_sse_event("text", {"text": "你好"})
    assert "你好" in result
    assert "\\u4f60" not in result


def test_data_is_valid_json_after_prefix():
    result = format_sse_event("error", {"status": "error", "code": 1})
    lines = result.strip().split("\n")
    assert lines[0] == "event: error"
    assert lines[1].startswith("data: ")
    payload = json.loads(lines[1][len("data: "):])
    assert payload == {"status": "error", "code": 1}
