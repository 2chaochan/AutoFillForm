"""SQL 入口检查；数据库执行层另行强制只读。"""

import re

# 危险关键字列表：这些关键字如果出现在 SQL 中，说明可能不是纯 SELECT 查询
_DANGEROUS_KEYWORDS = [
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "VACUUM",
    "REINDEX",
]


def _is_safe_sql(sql: str) -> bool:
    """
    检查 SQL 语句是否安全（仅允许 SELECT 或 WITH...SELECT）。

    检查规则：
    1. 必须以 SELECT 或 WITH 开头
    2. 不能包含危险关键字（INSERT/UPDATE/DELETE/DROP 等）

    注意：这是一个基础检查，无法处理字符串字面量中包含关键字的情况
    （如 WHERE name = 'DELETE'）。这里只用于提前反馈；最终权限由 database.connect_readonly 的 authorizer 强制执行。

    Args:
        sql: 待检查的 SQL 语句

    Returns:
        True 表示安全，False 表示不安全
    """
    sql_upper = sql.strip().upper()
    if not (sql_upper.startswith("SELECT") or sql_upper.startswith("WITH")):
        return False
    for kw in _DANGEROUS_KEYWORDS:
        if re.search(r"\b" + kw + r"\b", sql_upper):
            return False
    return True
