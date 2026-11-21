<div align="center">

# n12sql-agent

**说人话，查数据。**
一个把「自然语言 → SQL → 结果」做成生产级链路的 NL2SQL 平台：
SSE 流式输出 · Redis 语义缓存 · AST 安全闸门 · 跨语言全链路追踪

[![Java](https://img.shields.io/badge/Java-17-orange?logo=openjdk&logoColor=white)](https://openjdk.org/projects/jdk/17/)
[![Spring Boot](https://img.shields.io/badge/Spring%20Boot-3.2-6DB33F?logo=springboot&logoColor=white)](https://spring.io/projects/spring-boot)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/Docker%20Compose-2.x-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](#license)

</div>

---

## 这是什么

在网页里输入「北京的用户都买过什么」，系统自己生成 SQL、自己校验安全、自己查库、自己纠错，然后把结果以打字机效果流式吐给你。

它不是 demo 级别的 `prompt + execute`，而是一条考虑过**延迟、并发、注入、线上排障**的完整链路：

```
用户提问 → Java 网关（缓存 / 限流 / 追踪）→ Python AI 服务（Prompt / 校验 / 执行）→ 大模型 + SQLite
                                              ↑ 出错自动反思重写一次
```

### 终端里长这样

```bash
$ curl -N "http://localhost:8080/api/ask/stream?query=北京的用户都买过什么"
data:{"type":"start"}
data:{"type":"delta","content":"SELECT "}
data:{"type":"delta","content":"u.name, o.amount ..."}
data:{"type":"final","status":"ok","sql":"SELECT u.name, o.amount FROM users u JOIN orders o ON u.id = o.user_id WHERE u.city = '北京'","data":"[('张三', 199.0), ...]","corrected":false}
data:{"type":"done"}
```

---

## 四大核心亮点

### 1. SSE 流式：把 3 秒的等待切成 300 毫秒的反馈

大模型最伤体验的不是慢，是**没有反馈**。所以整条链路改成了流式：

- Java 侧用 `SseEmitter` 对外推流，用 **WebClient（Reactor Netty）** 消费 Python 的 `/chat/stream`；
- 没用 `RestTemplate`，因为它的 `readTimeout` 是「整个响应必须在 N 秒内读完」，模型一慢流就被掐断；Netty 的 `responseTimeout` 只约束**响应头**到达时间，长连接不会被误杀；
- 前端用 `fetch` + `ReadableStream` 逐帧解析，不依赖 `EventSource`（后者只能 GET、不能带 Header）。

> 首字延迟（TTFT）从「等整个 SQL 生成完」降到模型吐出第一个 token 的时间，本机采样约 **0.6s**。

### 2. Redis 语义缓存：命中即省一次 token

- Key：`nl2sql:q:{原始 query}`，TTL 1 小时；
- Redis 配置 `maxmemory 256mb` + `allkeys-lru`，内存满了自动淘汰冷数据；
- **只缓存 `status=ok` 的结果**——被安全拦截、执行失败的绝不入缓存，避免把错误固化成「标准答案」；
- 流式命中缓存时不会直接返回 JSON，而是把缓存的 SQL **切块重放成 delta 帧**，前端渲染逻辑完全不用改，打字机效果照样有；
- Redis 全程 `try-catch` 降级：挂了就直接打 Python，缓存是加速手段，不是单点。

### 3. sqlglot AST 安全闸门：正则拦不住的东西，语法树能

大模型会幻觉出 `DELETE`、多语句、`sqlite_master` 越权查询。正则匹配既拦不全也容易误杀，所以这里解析成 **AST** 再做结构判断：

| 关卡 | 拦截内容 |
|---|---|
| 语句类型 | 根节点必须是 `SELECT`，DDL / DML / 多语句一律拒绝 |
| 表白名单 | `FROM` / `JOIN` 里出现非白名单表直接抛错 |
| 危险函数 | `load_extension`、`writefile` 等直接拒绝 |
| 执行层 | SQLite 以 `mode=ro` **只读**打开，SQL 被绕过也写不进去 |
| 结果层 | `fetchmany(MAX_ROWS + 1)`，超量截断，防止一次查询打爆内存 |
| 错误层 | 技术细节只进日志，前端只看人话；自纠错结果必须**重新过闸门** |

### 4. 全链路追踪：一个 traceId 串起 Java 和 Python

跨语言微服务最难的是排障。这里做了真正的端到端透传：

- Java 入口 `TraceIdFilter` 生成（或继承上游）32 位 traceId，写入 **MDC**；
- 出站请求头带 `X-Trace-Id`（`RestTemplate` 拦截器 + `WebClient` 显式设置）；
- Python 用纯 ASGI 中间件接收，存进 **contextvars**，并通过响应头回写；
- 两端都输出**同构 JSON 日志**，字段名逐字对齐（`timestamp` / `level` / `service` / `traceId` / `step` / `duration_ms`）；
- 最脏的坑：SSE 的回调跑在 `reactor-http-epoll-*` 线程上，**MDC 是空的**。解法是 `TraceContext.runWith(traceId, ...)` 手动搬运上下文，否则日志会断在网关。

```bash
docker compose logs java-web python-ai | grep 49321231bac847919340502a7373a2c9
```

一条命令，两个服务的完整时间线：

```json
{"timestamp":"2026-11-21T19:18:14.628+08:00","level":"INFO","service":"java-web","traceId":"sse-check-0001","step":"stream_in","user_query":"查一下人均订单金额"}
{"timestamp":"2026-11-21T19:18:15.201+08:00","level":"INFO","service":"python-ai","traceId":"sse-check-0001","step":"llm_first_token","ttfb_ms":645.0}
{"timestamp":"2026-11-21T19:18:16.283+08:00","level":"INFO","service":"java-web","traceId":"sse-check-0001","step":"cache","status":"SET","thread":"reactor-http-epoll-2"}
{"timestamp":"2026-11-21T19:18:16.296+08:00","level":"INFO","service":"java-web","traceId":"sse-check-0001","step":"async_out","outcome":"COMPLETED","duration_ms":1679}
```

---

## 架构

```mermaid
flowchart LR
    U["浏览器<br/>HTML + Fetch Stream"]:::client

    subgraph JAVA["Java 网关 · Spring Boot 3.2"]
        F["TraceIdFilter<br/>MDC 入口"]
        C["ChatController<br/>SSE / 缓存 / 转发"]
        WC["WebClient<br/>Reactor Netty"]
    end

    subgraph PY["Python AI · FastAPI"]
        M["TraceIdMiddleware<br/>contextvars"]
        L["LLM 客户端<br/>滑动窗口记忆"]
        G{"sqlglot<br/>AST 闸门"}
        X["SQLite 只读执行<br/>失败反射纠错"]
    end

    R[("Redis 7<br/>语义缓存 LRU")]
    DB[("SQLite<br/>users / orders")]
    LLM["GLM-4-Flash<br/>OpenAI 兼容接口"]

    U -->|"GET /api/ask/stream"| F --> C
    C -->|"1 · GET cache"| R
    R -->|"命中：切块重放"| C
    C -->|"2 · 未命中 · POST /chat/stream<br/>X-Trace-Id"| WC --> M
    M --> L --> LLM
    L -->|"生成 SQL"| G
    G -->|"通过"| X --> DB
    X -->|"结果 / 报错"| L
    G -->|"拦截"| M
    M -->|"SSE delta 帧"| WC --> C
    C -->|"3 · 写缓存"| R
    C -->|"text/event-stream"| U

    classDef client fill:#e8f0fe,stroke:#4285f4,color:#111;
```

**为什么是两个服务？**
Java 扛业务（鉴权、缓存、限流、静态资源）生态成熟；Python 做大模型交互（Prompt、流式解析、AST）生态成熟。两者只通过 HTTP + SSE 通信，换模型、换库、换向量检索都只动 Python，Java 主干不用改。

```mermaid
sequenceDiagram
    autonumber
    participant B as 浏览器
    participant J as Java 网关
    participant R as Redis
    participant P as Python AI
    participant L as LLM

    B->>J: GET /api/ask/stream?query=...
    J->>J: 生成 traceId → MDC
    J->>R: GET nl2sql:q:{query}
    alt 缓存命中
        R-->>J: 缓存 JSON
        J-->>B: delta 帧 ×N + final(cached=true)
    else 缓存未命中
        J->>P: POST /chat/stream (X-Trace-Id)
        P->>L: 流式请求（Schema + 历史 + 问题）
        L-->>P: token 流
        P-->>J: delta 帧（边生成边转发）
        P->>P: AST 校验 → 只读执行 → 必要时自纠错
        P-->>J: final(status/sql/data)
        J->>R: SET 结果（仅 status=ok，TTL 1h）
        J-->>B: 转发 + 关闭流
    end
```

---

## 技术栈

| 层 | 选型 | 为什么是它 |
|---|---|---|
| 前端 | 原生 HTML + JS `ReadableStream` | 无构建、无框架，流式解析逻辑一目了然 |
| 业务网关 | Java 17 · Spring Boot 3.2 · `SseEmitter` | 线程模型可控，SSE + Redis + 过滤器链开箱即用 |
| 上游调用 | WebClient（Reactor Netty） | 非阻塞、长连接友好，`responseTimeout` 语义正确 |
| 缓存 | Redis 7 · `allkeys-lru` | 单机 256MB 足够撑语义缓存，`SET NX`/TTL 语义简单可靠 |
| AI 服务 | Python 3.11 · FastAPI · Uvicorn | 异步流式转发天然契合 LLM，生态最全 |
| 模型 | GLM-4-Flash（OpenAI 兼容协议） | 支持 SSE、便宜、可一键换 `LLM_BASE_URL` |
| SQL 安全 | `sqlglot` AST | 结构化校验，比正则可靠，可扩展方言 |
| 数据库 | SQLite（只读连接） | 零运维，演示多表 JOIN 足够；生产可换 MySQL/PG |
| 日志 | logback + logstash-encoder / python-json-logger | 两端 JSON 同构，`docker logs` 直接可读可 grep |
| 编排 | Docker Compose + healthcheck | 三条命令拉起全栈，健康探针保证启动顺序 |

---

## 快速开始

### 前置

- Docker Desktop（Compose v2）
- 一个智谱 API Key：<https://open.bigmodel.cn>

### 三步起飞

```bash
git clone https://github.com/tianlajiang66/n12sql-agent.git
cd n12sql-agent

cp .env.example .env
# 编辑 .env，填入 ZHIPU_API_KEY=xxxx

docker compose up -d --build
```

首次构建约 3–6 分钟（Maven 拉依赖 + pip 装包，均已配置国内镜像）。启动顺序由 healthcheck 保证：`redis` + `python-ai` 健康后才拉起 `java-web`。

打开 <http://localhost:8080/index.html> 即可提问。

```bash
docker compose ps          # 三个容器都应为 healthy
docker compose logs -f     # 实时看 JSON 日志
```

> 端口冲突？`JAVA_PORT=9090 docker compose up -d`，然后访问 `http://localhost:9090/index.html`。

### 验证部署

```bash
# 健康检查（Java 网关）
curl -sI http://localhost:8080/index.html | head -1
# Python 服务（未映射到宿主机，进容器查）
docker compose exec python-ai python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"

# 非流式（返回体自带 trace_id）
curl -s -H "Content-Type: application/json" \
     -d '{"query":"北京的用户都买过什么"}' \
     http://localhost:8080/api/ask | python -m json.tool

# 流式
curl -N "http://localhost:8080/api/ask/stream?query=人均订单金额"

# 用 trace_id 串两个服务
docker compose logs java-web python-ai | grep <上一步返回的 trace_id>
```

---

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/ask/stream?query=` | **主链路**，SSE 流式返回 |
| `POST` | `/api/ask` | 非流式，`{"query": "..."}`，排障 / 老调用方 |
| `GET` | `/health` | Python 服务健康检查（含 DB 与模型名） |
| `GET` | `/index.html` | 内置前端页面 |

### SSE 帧协议

| `type` | 含义 | 关键字段 |
|---|---|---|
| `start` | 流开始 | — |
| `delta` | 增量文本 | `content` |
| `final` | 最终结果 | `status` · `sql` · `data` · `corrected` · `cached` · `trace_id` |
| `done` | 流结束 | — |

`status` 取值：`ok` / `failed`（执行没跑通）/ `error`（服务异常），前端据此决定渲染表格还是提示。

---

## 日志与排障

两端统一 JSON，字段对齐，`docker logs` 里直接肉眼可读：

```json
{"timestamp":"2026-11-21T19:18:16.283+08:00","level":"INFO","service":"java-web",
 "thread":"reactor-http-epoll-2","logger":"org.example.ChatController",
 "traceId":"sse-check-0001","message":"写缓存成功","step":"cache",
 "status":"SET","cacheKey":"nl2sql:q:人均订单金额","ttl":"1h"}
```

排查套路：

```bash
# 1. 前端报错时先拿 trace_id（响应体 / 响应头 X-Trace-Id 都有）
# 2. 一次 grep 看全链路
docker compose logs --since 30m java-web python-ai | grep <trace_id>

# 3. 只想看某类事件
docker compose logs java-web | grep '"step":"cache"' | tail -20
docker compose logs python-ai | grep '"status":"REJECTED"'

# 4. 临时调级别（无需改代码）
LOG_LEVEL=DEBUG docker compose up -d
```

已做的降噪：`/health` 探活不落业务日志、关掉 `uvicorn.access` 重复访问日志、Spring Boot banner 关闭（Java 容器 stdout **每一行都是 JSON**）、容器日志 `max-size=20m × 5` 防止写满磁盘。

---

## 项目结构

```
n12sql-agent/
├── docker-compose.yml          # 三服务编排：redis / python-ai / java-web
├── .env.example                # 配置模板（真实 .env 不入库）
│
├── main_api.py                 # FastAPI 入口：流式接口、AST 校验、执行、纠错
├── sql_guard.py                # 安全闸门：sqlglot AST 白名单校验
├── logging_config.py           # JSON 日志 + contextvars traceId
├── init_db.py                  # 建表 + 灌演示数据（users / orders）
├── docker-entrypoint.sh        # 首次启动自动初始化 SQLite
├── Dockerfile                  # Python 服务镜像（非 root、国内源）
├── requirements.txt
│
└── java-web/                   # Java 网关（独立可构建）
    ├── Dockerfile              # 多阶段构建：maven → jre-alpine
    ├── pom.xml
    └── src/main/
        ├── java/org/example/
        │   ├── Main.java
        │   ├── ChatController.java          # SSE / 缓存 / 转发
        │   └── trace/
        │       ├── TraceContext.java        # MDC 读写 + 跨线程搬运
        │       ├── TraceIdFilter.java       # 入口/出口/异步收尾日志
        │       └── TraceRestTemplateInterceptor.java
        └── resources/
            ├── application.properties
            ├── logback-spring.xml           # JSON encoder
            └── static/index.html            # 前端页面
```

---

## 本地开发（不用 Docker）

```bash
# Python
pip install -r requirements.txt
export ZHIPU_API_KEY=xxx
python init_db.py
uvicorn main_api:app --reload --port 8000

# Java（另开终端）
cd java-web && mvn spring-boot:run
# 访问 http://localhost:8080/index.html
```

Java 默认连 `127.0.0.1:8000` 和 `127.0.0.1:6379`，可用 `PYTHON_BASE_URL` / `REDIS_HOST` 覆盖。

---

## 测试

```bash
# 安全闸门回归测试：20+ 用例，覆盖放行 / 非 SELECT / 多语句 / 越权表 / 危险函数 / 拒答
python test_sql_guard.py

# 接口冒烟（需服务已启动）
python test_api.py
```

---

## 已知边界 & Roadmap

- [ ] SQL 方言目前锁 SQLite，切 MySQL 需补方言映射与函数白名单
- [ ] 缓存 Key 是 query 原文，语义等价问法（「北京用户」/「用户里北京的」）无法复用，后续可接向量检索做语义命中
- [ ] 生成任务仍同步占线程，下一步可丢进 MQ 做异步任务 + 结果回调
- [ ] 单实例 Redis，生产需哨兵 / Cluster，并补缓存击穿（空值缓存 + 互斥重建）

---

## License

MIT
