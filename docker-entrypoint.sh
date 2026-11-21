#!/bin/sh
# 容器启动入口：首次启动时若数据卷里没有数据库，自动建表并灌入演示数据
set -e

DB_PATH="${DB_PATH:-/app/data/test.db}"
export DB_PATH

mkdir -p "$(dirname "$DB_PATH")"

if [ ! -f "$DB_PATH" ]; then
    echo "[entrypoint] 未发现数据库，开始初始化：$DB_PATH"
    python init_db.py
else
    echo "[entrypoint] 已存在数据库，跳过初始化：$DB_PATH"
fi

exec "$@"
