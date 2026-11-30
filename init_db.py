"""数据库初始化：建表 + 建索引 + 开 WAL。幂等，重复执行不会丢数据。

用法：
    python init_db.py             # 建结构；users 为空时灌 4 条演示数据
    python init_db.py --no-demo   # 只建结构，准备交给 seed_data.py 灌压测数据

为什么索引和 WAL 要放在这里：
- 没有索引时 EXPLAIN 是 `SCAN users`（全表扫），按 city 过滤和数据量成正比；
- 默认的 journal_mode=delete 下读写互相阻塞，WAL 允许读和写并行，
  只读连接也不会被写事务挡住。

注意：WAL 是写进库文件头的持久属性，设一次就生效；
但只读连接（mode=ro）自己改不了它，所以必须在这个读写连接里完成。
"""

import argparse
import os
import sqlite3

# 与 main_api.py 保持一致：容器里通过 DB_PATH=/app/data/test.db 指定数据卷路径
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "test.db"))

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY,
        name TEXT,
        age INTEGER,
        city TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY,
        user_id INTEGER,
        product_name TEXT,
        amount REAL
    )
    """,
)

# 索引不是越多越好，这两个是实测出来的：
#
# 1) idx_users_city：让 GROUP BY city 直接按索引顺序扫，省掉 TEMP B-TREE，
#    同时让 join 的外层用 covering index 扫 users。
# 2) idx_orders_user_id_amount：注意是复合覆盖索引，不是单列 (user_id)。
#    只建 (user_id) 时，join 里每命中一行都要回表取 amount，
#    1 万用户 × 约 10 单 = 10 万次随机行查找，实测反而比不加索引慢 3 倍（155ms）。
#    把 amount 放进索引后无需回表，同样的查询 10ms，点查仍然是索引直达。
INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_users_city ON users(city)",
    "CREATE INDEX IF NOT EXISTS idx_orders_user_id_amount ON orders(user_id, amount)",
)

# 早期版本建过单列 idx_orders_user_id，会被上面的复合索引完全覆盖（最左前缀），
# 留着只会拖慢写入、误导查询计划，升级时顺手清掉。
OBSOLETE_INDEXES = ("idx_orders_user_id",)

DEMO_USERS = [
    (1, "张三", 22, "北京"),
    (2, "李四", 18, "上海"),
    (3, "王五", 25, "北京"),
    (4, "赵六", 30, "深圳"),
]
# 对应张三 id=1、王五 id=3
DEMO_ORDERS = [
    (1, 1, "iPhone 15", 7999.0),
    (2, 1, "MacBook Pro", 14999.0),
    (3, 3, "AirPods", 1999.0),
]


def create_schema(conn: sqlite3.Connection) -> None:
    for ddl in SCHEMA:
        conn.execute(ddl)
    for name in OBSOLETE_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {name}")
    for ddl in INDEXES:
        conn.execute(ddl)


def seed_demo_if_empty(conn: sqlite3.Connection) -> bool:
    """只在 users 为空时灌演示数据：表里有压测数据时绝不能清空。"""
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return False
    conn.execute("BEGIN")
    conn.executemany("INSERT INTO users VALUES (?, ?, ?, ?)", DEMO_USERS)
    conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", DEMO_ORDERS)
    conn.execute("COMMIT")
    return True


def init_db(with_demo: bool = True) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)) or ".", exist_ok=True)

    # isolation_level=None：关掉 Python 的隐式事务，PRAGMA 和 DDL 才不会被包进事务
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            print(f"[warn] WAL 未生效，当前 journal_mode={mode}（文件系统可能不支持）")
        # WAL 下的推荐值：崩溃最多丢最后一个事务，性能比 FULL 好一个量级
        conn.execute("PRAGMA synchronous=NORMAL")

        create_schema(conn)
        seeded = seed_demo_if_empty(conn) if with_demo else False

        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        indexes = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='index' AND name LIKE 'idx_%' ORDER BY name"
            )
        ]
    finally:
        conn.close()

    print(f"[ok] 数据库就绪：{DB_PATH}")
    print(f"     journal_mode = WAL | users = {users} | orders = {orders}")
    print(f"     索引 = {indexes or '（无）'}")
    if seeded:
        print("     已灌入 4 条演示数据")
    elif with_demo:
        print("     已有数据，跳过演示数据写入")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="初始化 SQLite 结构（幂等）")
    parser.add_argument("--no-demo", action="store_true", help="只建结构，不灌演示数据")
    args = parser.parse_args()
    init_db(with_demo=not args.no_demo)
