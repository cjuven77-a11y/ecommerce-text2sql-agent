"""会话隔离（DuckDBRegistry）的单元测试。

验证不同 api_key_id 维护独立 DuckDB 内存连接，同名表互不可见。
"""

from app.connectors.duckdb_registry import DuckDBRegistry


def test_same_key_returns_same_connection():
    registry = DuckDBRegistry()
    a1 = registry.get("key-a")
    a2 = registry.get("key-a")
    assert a1 is a2


def test_different_keys_return_different_connections():
    registry = DuckDBRegistry()
    a = registry.get("key-a")
    b = registry.get("key-b")
    assert a is not b


def test_tables_are_isolated_between_sessions():
    registry = DuckDBRegistry()
    a = registry.get("session-a")
    b = registry.get("session-b")

    a.execute("CREATE TABLE orders AS SELECT 1 AS id")

    # session-a 能看到自己的表
    a_tables = a.execute("SHOW TABLES").fetchall()
    assert any(row[0] == "orders" for row in a_tables)

    # session-b 看不到 session-a 的表
    b_tables = b.execute("SHOW TABLES").fetchall()
    assert not any(row[0] == "orders" for row in b_tables)


def test_same_table_name_can_coexist_in_different_sessions():
    registry = DuckDBRegistry()
    a = registry.get("session-a")
    b = registry.get("session-b")

    # 两个会话各自建同名表，互不冲突
    a.execute("CREATE TABLE t AS SELECT 1 AS val")
    b.execute("CREATE TABLE t AS SELECT 999 AS val")

    a_val = a.execute("SELECT val FROM t").fetchall()[0][0]
    b_val = b.execute("SELECT val FROM t").fetchall()[0][0]

    assert a_val == 1
    assert b_val == 999


def test_close_all_closes_connections():
    registry = DuckDBRegistry()
    a = registry.get("key-a")
    registry.close_all()
    # 关闭后连接不可用
    try:
        a.execute("SELECT 1")
        closed = False
    except Exception:
        closed = True
    assert closed is True
