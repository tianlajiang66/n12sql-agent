# syntax=docker/dockerfile:1
FROM python:3.11-slim

# 国内网络默认走清华源，构建慢可换回官方：--build-arg PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai \
    DB_PATH=/app/data/test.db \
    SERVICE_NAME=python-ai \
    LOG_LEVEL=INFO

WORKDIR /app

# 先装依赖再拷代码，改业务代码时不会重复下载依赖（利用 layer 缓存）
COPY requirements.txt .
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} -r requirements.txt

COPY main_api.py init_db.py sql_guard.py logging_config.py seed_data.py ./
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# 非 root 运行；数据目录必须先建好并授权，命名卷首次挂载会继承这个属主
RUN chmod +x /usr/local/bin/docker-entrypoint.sh \
    && groupadd -g 10001 appuser \
    && useradd -u 10001 -g appuser -s /sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

# 必须监听 0.0.0.0，否则容器外（包括 Java 容器）连不上
# --no-access-log：访问日志由 TraceIdMiddleware 统一输出（带 traceId 和耗时），
# 关掉 uvicorn 自带的那份，避免同一次请求出现两行重复日志
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "main_api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
