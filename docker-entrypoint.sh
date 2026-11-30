#!/bin/sh
# 容器启动入口：首次启动时若数据卷里没有数据库，自动建表并灌入演示数据
set -e

DB_PATH="${DB_PATH:-/app/data/test.db}"
export DB_PATH

mkdir -p "$(dirname "$DB_PATH")"

if [ ! -f "$DB_PATH" ]; then
    echo "[entrypoint] 未发现数据库，开始初始化：$DB_PATH"
else
    echo "[entrypoint] 数据库已存在，执行结构校验（建表/索引/WAL，幂等，不动数据）"
fi

# init_db.py 是幂等的：已有数据时只补索引和 WAL，不会清空。
# 这样老数据卷升级后也能自动拿到索引，不需要手动迁移。
python init_db.py

exec "$@"
