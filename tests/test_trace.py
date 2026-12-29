"""失败分类（classify_error）的单元测试。"""

from app.api.trace import classify_error


def test_timeout():
    assert classify_error(TimeoutError()) == "timeout"


def test_syntax_error():
    err = ValueError("syntax error near 'SELECT'")
    assert classify_error(err) == "syntax_error"


def test_llm_error():
    err = Exception("OpenAI API returned: invalid api key")
    assert classify_error(err) == "llm_error"


def test_execution_error():
    err = Exception("Catalog Error: Table with name x does not exist!")
    assert classify_error(err) == "execution_error"


def test_permission_denied():
    err = Exception("permission denied for table")
    assert classify_error(err) == "permission_denied"


def test_unknown_error():
    assert classify_error(Exception("something else")) == "unknown"
