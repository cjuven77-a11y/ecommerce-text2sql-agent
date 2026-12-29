"""PII 脱敏（mask_pii）的单元测试。"""

from app.tools.pii import mask_pii


def test_phone_column_is_masked():
    rows = [
        {"phone": "13812345678", "amount": 100},
        {"phone": "13900001111", "amount": 200},
    ]
    out = mask_pii(rows)
    # 保留首尾字符，中间遮蔽
    assert out[0]["phone"] == "1" + "*" * 9 + "8"
    assert out[0]["amount"] == 100  # 非敏感列不受影响


def test_email_column_is_masked():
    rows = [{"email": "zhangsan@example.com"}]
    out = mask_pii(rows)
    # 保留 @ 前首字符 + 域名
    assert out[0]["email"] == "z" + "*" * 6 + "n@example.com"


def test_id_card_column_is_masked():
    rows = [{"id_card": "110101199001011234"}]
    out = mask_pii(rows)
    assert out[0]["id_card"] == "1****************4"


def test_non_sensitive_columns_untouched():
    rows = [{"order_id": "A-1", "price": 99.9, "category": "books"}]
    out = mask_pii(rows)
    assert out == rows


def test_empty_results_returned_as_is():
    assert mask_pii([]) == []


def test_original_input_not_mutated():
    rows = [{"phone": "13812345678"}]
    mask_pii(rows)
    # 入参不被原地修改
    assert rows[0]["phone"] == "13812345678"
