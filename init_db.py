import os
import sqlite3

# 与 main_api.py 保持一致：容器里通过 DB_PATH=/app/data/test.db 指定数据卷路径
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "test.db"))


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)) or ".", exist_ok=True)

    # 1. 连接数据库（如果没有 test.db 文件会自动创建）
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # ================= 建 users 表 =================
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            name TEXT,
            age INTEGER,
            city TEXT
        )
    ''')
    # 清空旧数据并插入新数据
    cursor.execute("DELETE FROM users")
    users_data = [
        (1, '张三', 22, '北京'),
        (2, '李四', 18, '上海'),
        (3, '王五', 25, '北京'),
        (4, '赵六', 30, '深圳')
    ]
    cursor.executemany('INSERT INTO users VALUES (?, ?, ?, ?)', users_data)

    # ================= 建 orders 表 =================
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY,
            user_id INTEGER,
            product_name TEXT,
            amount REAL
        )
    ''')
    # 清空旧数据并插入新数据（对应张三的id是1，王五的id是3）
    cursor.execute("DELETE FROM orders")
    orders_data = [
        (1, 1, 'iPhone 15', 7999.0),
        (2, 1, 'MacBook Pro', 14999.0),
        (3, 3, 'AirPods', 1999.0)
    ]
    cursor.executemany('INSERT INTO orders VALUES (?, ?, ?, ?)', orders_data)

    # 提交修改并关闭连接
    conn.commit()
    conn.close()
    print(f"✅ 数据库初始化成功！路径：{DB_PATH}")


if __name__ == "__main__":
    init_db()
