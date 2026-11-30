"""压测数据生成：批量造 users / orders。

用法：
    python seed_data.py                          # 10000 users + 100000 orders（追加）
    python seed_data.py --reset                  # 先清空再灌
    python seed_data.py --users 50000 --orders 500000 --reset
    python seed_data.py --no-analyze --reset     # 跳过 ANALYZE，用于对比统计信息的影响

设计要点：
- 固定随机种子（--seed）：同样的命令造出同样的数据，压测结果才可复现；
- 分批 executemany + 单事务提交，10 万行约 1~2 秒；
- 灌完跑 ANALYZE：不更新 sqlite_stat1 的话，查询计划器可能明明有索引也不走；
- 城市按权重分布、金额长尾分布，GROUP BY / AVG 出来的结果才像真实数据。

跑之前先执行 init_db.py（建表 + 索引 + WAL）。
"""

import argparse
import os
import random
import sqlite3
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "test.db"))

BATCH_SIZE = 5000

SURNAMES = list("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜")
GIVEN_NAMES = [
    "伟", "芳", "娜", "敏", "静", "丽", "强", "磊", "洋", "艳",
    "勇", "军", "杰", "娟", "涛", "明", "超", "秀英", "桂英", "丹",
]
CITIES = ["北京", "上海", "深圳", "杭州", "成都", "广州", "武汉", "西安", "南京", "苏州"]
# 一线城市权重更高，避免每个城市行数相同导致 GROUP BY 结果不像真的
CITY_WEIGHTS = [22, 20, 16, 10, 8, 8, 6, 4, 3, 3]
PRODUCTS = [
    "iPhone 15", "MacBook Pro", "AirPods", "机械键盘", "显示器", "降噪耳机",
    "咖啡豆", "运动鞋", "保温杯", "双肩包", "充电宝", "智能手表",
]


def _amount(rnd: random.Random) -> float:
    """金额长尾：85% 是日常小额，15% 是大额，SUM/AVG 才有区分度。"""
    if rnd.random() < 0.85:
        return round(rnd.uniform(9.9, 199.0), 2)
    return round(rnd.uniform(200.0, 8999.0), 2)


def _insert_chunked(conn: sqlite3.Connection, sql: str, rows: list) -> None:
    for start in range(0, len(rows), BATCH_SIZE):
        conn.executemany(sql, rows[start:start + BATCH_SIZE])


def seed(users_n: int, orders_n: int, reset: bool, seed_value: int, analyze: bool) -> None:
    if not os.path.exists(DB_PATH):
        sys.exit(f"数据库不存在：{DB_PATH}\n请先执行 python init_db.py")

    # isolation_level=None：事务边界由我们显式控制，避免 executemany 逐条自动提交
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        # 灌数阶段关 fsync：这是可重建的测试数据，换来 10 倍以上的写入速度
        conn.execute("PRAGMA synchronous=OFF")

        rnd = random.Random(seed_value)
        started = time.perf_counter()

        if reset:
            conn.execute("BEGIN")
            conn.execute("DELETE FROM orders")
            conn.execute("DELETE FROM users")
            conn.execute("COMMIT")
            print("[reset] 已清空 users / orders")

        user_start = conn.execute("SELECT COALESCE(MAX(id), 0) FROM users").fetchone()[0]
        order_start = conn.execute("SELECT COALESCE(MAX(id), 0) FROM orders").fetchone()[0]

        # ---------------- users ----------------
        if users_n > 0:
            t0 = time.perf_counter()
            users = [
                (
                    user_start + i,
                    rnd.choice(SURNAMES) + rnd.choice(GIVEN_NAMES),
                    rnd.randint(16, 70),
                    rnd.choices(CITIES, CITY_WEIGHTS)[0],
                )
                for i in range(1, users_n + 1)
            ]
            conn.execute("BEGIN")
            _insert_chunked(conn, "INSERT INTO users VALUES (?, ?, ?, ?)", users)
            conn.execute("COMMIT")
            print(f"[users]  +{users_n:<7} 耗时 {time.perf_counter() - t0:.2f}s")

        # ---------------- orders ----------------
        if orders_n > 0:
            user_max = user_start + users_n
            if user_max < 1:
                print("[orders] 跳过：users 表为空，订单没有可关联的用户", file=sys.stderr)
            else:
                t0 = time.perf_counter()
                orders = [
                    (
                        order_start + i,
                        rnd.randint(1, user_max),
                        rnd.choice(PRODUCTS),
                        _amount(rnd),
                    )
                    for i in range(1, orders_n + 1)
                ]
                conn.execute("BEGIN")
                _insert_chunked(conn, "INSERT INTO orders VALUES (?, ?, ?, ?)", orders)
                conn.execute("COMMIT")
                print(f"[orders] +{orders_n:<7} 耗时 {time.perf_counter() - t0:.2f}s")

        if analyze:
            conn.execute("PRAGMA synchronous=NORMAL")
            t0 = time.perf_counter()
            conn.execute("ANALYZE")
            print(f"[analyze] 统计信息已更新，耗时 {time.perf_counter() - t0:.2f}s")

        users_total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        orders_total = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    finally:
        conn.close()

    print(f"\n[ok] 总计 {time.perf_counter() - started:.2f}s")
    print(f"     users = {users_total:,} | orders = {orders_total:,}")
    print(f"     {DB_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成压测数据（users / orders）")
    parser.add_argument("--users", type=int, default=10000, help="生成多少用户，默认 10000")
    parser.add_argument("--orders", type=int, default=100000, help="生成多少订单，默认 100000")
    parser.add_argument("--reset", action="store_true", help="先清空两张表再灌")
    parser.add_argument("--seed", type=int, default=20261130, help="随机种子，固定后数据可复现")
    parser.add_argument("--no-analyze", action="store_true", help="跳过 ANALYZE")
    args = parser.parse_args()

    if args.users < 0 or args.orders < 0:
        sys.exit("--users / --orders 不能为负数")
    seed(args.users, args.orders, args.reset, args.seed, not args.no_analyze)
