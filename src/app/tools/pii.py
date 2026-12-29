"""查询结果 PII 脱敏。

对命中敏感关键词的列（手机号、身份证、邮箱、姓名、地址、薪资、密码等）
在返回给大模型与日志之前做遮蔽，避免敏感数据外泄。
"""

from typing import Any

# 敏感列关键词（列名小写后做包含匹配，中英文都覆盖）
_PII_COLUMN_KEYWORDS = frozenset(
    {
        "phone", "mobile", "cell", "tel", "telephone",
        "id_card", "idcard", "id_number", "id_number", "identity",
        "email", "mail",
        "password", "passwd", "secret",
        "salary", "income", "wage",
        "bank", "card_no", "cardno",
        "ssn", "social_security",
        "电话", "手机", "邮箱", "邮件",
        "身份证", "证件", "姓名", "名字",
        "地址", "密码", "工资", "薪资", "银行卡",
    }
)


def _is_pii_column(column: str) -> bool:
    c = column.lower()
    return any(kw in c for kw in _PII_COLUMN_KEYWORDS)


def _mask_part(s: str) -> str:
    if len(s) <= 2:
        return "*" * len(s)
    return s[0] + "*" * (len(s) - 2) + s[-1]


def _mask_value(value: Any) -> Any:
    if value is None:
        return None
    s = str(value)
    if len(s) <= 2:
        return "*" * len(s)
    # 邮箱：保留 @ 前首字符和域名
    if "@" in s:
        local, _, domain = s.partition("@")
        return _mask_part(local) + "@" + domain
    return _mask_part(s)


def mask_pii(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """对查询结果做 PII 脱敏（原地返回新列表，不修改入参）。"""
    if not results:
        return results

    pii_cols = [
        c for c in results[0].keys() if _is_pii_column(c)
    ]
    if not pii_cols:
        return results

    masked: list[dict[str, Any]] = []
    for row in results:
        new_row = dict(row)
        for col in pii_cols:
            new_row[col] = _mask_value(new_row[col])
        masked.append(new_row)
    return masked
