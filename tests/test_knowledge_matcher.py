"""知识库 schema 指纹匹配（KnowledgeMatcher）的单元测试。

覆盖：命中、不命中、口径注入。
"""

from pathlib import Path

from app.knowledge.matcher import KnowledgeMatcher

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge_base"

_OLIST_XML = (
    "<tables_schema><table name=\"t1\">"
    "<column name=\"order_id\"/>"
    "<column name=\"product_id\"/>"
    "<column name=\"price\"/>"
    "<column name=\"product_category_name\"/>"
    "<column name=\"customer_id\"/>"
    "</table></tables_schema>"
)

_UNRELATED_XML = (
    "<tables_schema><table name=\"t1\">"
    "<column name=\"name\"/>"
    "<column name=\"age\"/>"
    "<column name=\"salary\"/>"
    "</table></tables_schema>"
)


def test_olist_schema_hits_dataset():
    matcher = KnowledgeMatcher(_KNOWLEDGE_DIR)
    match = matcher.match(_OLIST_XML)
    assert match is not None
    assert match.manifest.key == "olist_ecommerce"
    assert match.coverage == 1.0


def test_unrelated_schema_is_not_matched():
    matcher = KnowledgeMatcher(_KNOWLEDGE_DIR)
    assert matcher.match(_UNRELATED_XML) is None


def test_business_rules_inject_global_and_l1():
    matcher = KnowledgeMatcher(_KNOWLEDGE_DIR)
    rules = matcher.build_business_rules(_OLIST_XML)
    # 全局层始终注入
    assert "sql_dialect" in rules
    # 命中后注入电商指标口径
    assert "GMV" in rules or "客单价" in rules


def test_unrelated_schema_injects_global_only():
    matcher = KnowledgeMatcher(_KNOWLEDGE_DIR)
    rules = matcher.build_business_rules(_UNRELATED_XML)
    assert "sql_dialect" in rules
    # 无关数据不注入电商口径
    assert "GMV" not in rules
    assert "客单价" not in rules
