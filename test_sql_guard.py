"""sql_guard 的回归测试：直接 `python test_sql_guard.py` 就能跑，不依赖 pytest。"""

import sqlite3
import sys

from sql_guard import (
    EmptyQueryError,
    LLMRefusalError,
    MultipleStatementsError,
    NonSelectStatementError,
    SQLGuardError,
    SQLParseError,
    TableNotAllowedError,
    UnsafeFunctionError,
    validate_sql,
)

ALLOWED = frozenset({"users", "orders"})

# (用例名, 输入 SQL, 期望异常类型 or None 表示应当通过)
CASES = [
    ("正常查询", "SELECT name, age FROM users WHERE age > 20", None),
    ("大小写与引号", "select * from 'USERS' as u where u.city='北京'", None),
    ("CTE 别名不算表", "WITH t AS (SELECT id FROM users) SELECT * FROM t JOIN orders o ON o.user_id=t.id", None),
    ("子查询", "SELECT (SELECT COUNT(*) FROM orders) AS c FROM users", None),
    ("UNION", "SELECT name FROM users UNION SELECT product_name FROM orders", None),
    ("字段里带 update 字样", "SELECT product_name FROM orders WHERE product_name='update plan'", None),
    ("1=1 属于合法查询", "SELECT * FROM users WHERE id=1 AND 1=1", None),

    ("DROP 表", "DROP TABLE users", NonSelectStatementError),
    ("DELETE", "DELETE FROM users", NonSelectStatementError),
    ("UPDATE", "UPDATE users SET age=1", NonSelectStatementError),
    ("INSERT", "INSERT INTO users VALUES (99,'x',1,'y')", NonSelectStatementError),
    ("CREATE", "CREATE TABLE backdoor (id INT)", NonSelectStatementError),
    ("PRAGMA", "PRAGMA table_info(users)", NonSelectStatementError),
    ("ATTACH 外部库", "ATTACH DATABASE '/tmp/x.db' AS x", NonSelectStatementError),
    ("SELECT INTO 建表", "SELECT * INTO backup FROM users", NonSelectStatementError),
    ("栈式注入", "SELECT 1; DROP TABLE users", MultipleStatementsError),
    ("注释绕过", "/* hi */ DELETE FROM users -- x", NonSelectStatementError),
    ("自然语言当 SQL", "帮我查一下北京的用户", SQLParseError),
    ("白名单外的表", "SELECT * FROM products", TableNotAllowedError),
    ("跨 schema 绕过", "SELECT * FROM main.users", TableNotAllowedError),
    ("系统表", "SELECT * FROM sqlite_master", TableNotAllowedError),
    ("危险函数", "SELECT load_extension('evil')", UnsafeFunctionError),
    ("模型拒答", "INVALID_QUERY", LLMRefusalError),
    ("模型拒答带原因", "INVALID_QUERY: 用户表里没有邮箱字段", LLMRefusalError),
    ("代码块包裹的拒答", "```\nINVALID_QUERY\n```", LLMRefusalError),
    ("空输出", "   ", EmptyQueryError),
    ("语法残缺", "SELECT name FROM WHERE", SQLParseError),
]


def main() -> int:
    failed = 0
    for name, sql, expected in CASES:
        try:
            result = validate_sql(sql, ALLOWED)
        except SQLGuardError as exc:
            ok = expected is not None and isinstance(exc, expected)
            flag = "PASS" if ok else "FAIL"
            failed += 0 if ok else 1
            print(f"[{flag}] {name:<16} -> {type(exc).__name__}({exc.code}) :: {exc.detail[:70]}")
        except Exception as exc:  # 不该出现的意外异常
            failed += 1
            print(f"[FAIL] {name:<16} -> 未预期异常 {type(exc).__name__}: {exc}")
        else:
            ok = expected is None
            failed += 0 if ok else 1
            print(f"[{'PASS' if ok else 'FAIL'}] {name:<16} -> 通过, 规范化: {result}")

    # 端到端：校验后的 SQL 真的能在 sqlite 上跑
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER, city TEXT);"
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, product_name TEXT, amount REAL);"
        "INSERT INTO users VALUES (1,'张三',22,'北京');"
        "INSERT INTO orders VALUES (1,1,'iPhone 15',7999.0);"
    )
    sql = validate_sql(
        "```sql\nselect u.name, sum(o.amount) as total from users u join orders o on o.user_id=u.id group by u.name\n```",
        ALLOWED,
    )
    rows = conn.execute(sql).fetchall()
    ok = rows == [("张三", 7999.0)]
    failed += 0 if ok else 1
    print(f"[{'PASS' if ok else 'FAIL'}] 端到端执行        -> {rows}")

    print(f"\n{'全部通过' if failed == 0 else f'{failed} 个用例失败'}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
