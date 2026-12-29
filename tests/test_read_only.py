"""只读校验（validate_read_only）的单元测试。

覆盖 sqlglot 白名单的边界：SELECT 放行，DDL/DML 拦截，
多语句含写操作拦截。
"""

from app.tools.db import validate_read_only


def test_select_is_allowed():
    assert validate_read_only("SELECT * FROM orders") is True


def test_select_with_join_is_allowed():
    sql = (
        "SELECT a.id, b.name FROM orders a "
        "JOIN items b ON a.id = b.order_id"
    )
    assert validate_read_only(sql) is True


def test_cte_select_is_allowed():
    sql = (
        "WITH t AS (SELECT * FROM orders) "
        "SELECT * FROM t"
    )
    assert validate_read_only(sql) is True


def test_insert_is_blocked():
    assert validate_read_only("INSERT INTO orders VALUES (1)") is False


def test_update_is_blocked():
    assert validate_read_only("UPDATE orders SET x = 1") is False


def test_delete_is_blocked():
    assert validate_read_only("DELETE FROM orders") is False


def test_drop_table_is_blocked():
    assert validate_read_only("DROP TABLE orders") is False


def test_create_table_is_blocked():
    assert validate_read_only("CREATE TABLE t (a INT)") is False


def test_multi_statement_with_write_is_blocked():
    sql = "SELECT * FROM orders; DROP TABLE orders;"
    assert validate_read_only(sql) is False


# ============================================================
# 单语句限制
# ============================================================


def test_multiple_selects_are_blocked():
    # 两条纯 SELECT 也要拦（多语句拼接本身就不允许）
    assert validate_read_only("SELECT 1; SELECT 2") is False


def test_trailing_semicolon_single_statement_is_allowed():
    # 单条语句末尾带分号，仍应只解析成一条
    assert validate_read_only("SELECT * FROM orders;") is True


# ============================================================
# 表函数黑名单
# ============================================================


def test_read_csv_auto_is_blocked():
    assert (
        validate_read_only(
            'SELECT * FROM read_csv_auto("/etc/passwd")'
        )
        is False
    )


def test_read_parquet_is_blocked():
    assert (
        validate_read_only(
            "SELECT * FROM read_parquet('/data/x.parquet')"
        )
        is False
    )


def test_read_json_auto_is_blocked():
    assert (
        validate_read_only(
            "SELECT * FROM read_json_auto('/data/x.json')"
        )
        is False
    )


def test_glob_is_blocked():
    # glob 会被 sqlglot 解析成 ParseError，也应判为拒绝
    assert validate_read_only('SELECT * FROM glob("/tmp/*")') is False


# ============================================================
# 字符串表名 / 路径表名（读文件）
# ============================================================


def test_string_literal_table_is_blocked():
    assert validate_read_only("SELECT * FROM '/etc/passwd'") is False


def test_path_table_name_is_blocked():
    assert validate_read_only('SELECT * FROM "/etc/passwd"') is False


def test_file_extension_table_name_is_blocked():
    assert validate_read_only('SELECT * FROM "data.csv"') is False


def test_normal_table_is_still_allowed():
    assert validate_read_only("SELECT * FROM orders") is True


def test_schema_qualified_table_is_allowed():
    # schema.table 含点但不是文件扩展名，应放行
    assert validate_read_only("SELECT * FROM public.orders") is True
