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
data:{"type":"final","status":"ok","sql":"SELECT u.name, o.amount FROM users u JOIN orders o ON u.id = o.user_id WHERE u.city = '北京'","data":{"columns":["name","amount"],"rows":[["张三",199.0]],"row_count":1,"truncated":false},"corrected":false,"used_history":false}
data:{"type":"done"}
```

---

## 六大核心亮点

### 1. SSE 流式：把白屏三秒变成持续出字

大模型最伤体验的不是慢，是**没有反馈**。所以整条链路改成了流式：

- Java 侧用 `SseEmitter` 对外推流，用 **WebClient（Reactor Netty）** 消费 Python 的 `/chat/stream`；
- 没用 `RestTemplate`，因为它的 `readTimeout` 是「整个响应必须在 N 秒内读完」，模型一慢流就被掐断；Netty 的 `responseTimeout` 只约束**响应头**到达时间，长连接不会被误杀；
- 前端用 `fetch` + `ReadableStream` 逐帧解析，不依赖 `EventSource`（后者只能 GET、不能带 Header）。

> 首字延迟（TTFT）P50 **1.42 s** / P95 2.68 s，端到端 P50 1.93 s（`scripts/bench.py`，20 次采样，经本机代理出网到智谱 API）。
> SQL 本身短，首字与整段的绝对差不大，收益主要落在**体感**：从白屏等三秒，变成一路看着 SQL 长出来。
> 数字会随网络与模型配额波动，所以给的是分布而不是单次值。

### 2. Redis 语义缓存：命中即省一次 token

- Key：`nl2sql:q:{原始 query}`，TTL 1 小时；
- Redis 配置 `maxmemory 256mb` + `allkeys-lru`，内存满了自动淘汰冷数据；
- **只缓存 `status=ok` 的结果**——被安全拦截、执行失败的绝不入缓存，避免把错误固化成「标准答案」；
- **引用了会话上下文的回答不缓存**：Python 在 `final` 帧里带 `used_history`，Java 见到 `true` 就跳过写入。「那上海的呢」这种指代型 SQL 只对该 session 成立，缓存下来会串给别的用户；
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

### 5. 会话隔离：1000 个会话的 LRU，而不是一个全局 list

多轮上下文最早写成了一个全局 `history_messages`。这在多用户下是灾难：A 刚问完「北京的用户」，B 接着问「他们的平均年龄」，B 拿到的 SQL 会带上 A 的 `city='北京'`——**串数据比没有上下文更糟**。

- 按 `X-Session-Id` 隔离，`OrderedDict` 实现 LRU：`MAX_SESSIONS=1000`、`MAX_HISTORY=6`（最近 3 轮），访问即刷新顺序；
- 不传 `sessionId` 就**完全无状态**：不建会话、不占内存，适合脚本和压测；
- 只把**执行成功**的 SQL 写进上下文。报错的 SQL 留在历史里，下一轮会拿它当「正确先例」持续幻觉；
- 最容易被忽略的一条：`used_history=true` 的结果**不写 Redis**。引用了上下文的 SQL 只对它那个会话成立，一旦跨用户复用就是串数据。验收脚本里专门用两个 session 跑同一句话来验证这条。

### 6. 索引不是越多越好：单列索引让 join 慢了 3 倍

10 万订单上同一批 SQL，只改索引：

| 查询 | 无索引 | 单列 `(user_id)` | 覆盖索引 `(user_id, amount)` |
|---|---|---|---|
| 按 user_id 查订单 | 3.74 ms | — | 0.005 ms |
| 三表 join + GROUP BY | 48.6 ms | **155 ms** | 10.3 ms |

单列索引反而更慢，原因是**回表**：join 每命中一行都要回主表取 `amount`，1 万用户 × 约 10 单 ≈ 10 万次随机行查找，比全表扫还贵。把 `amount` 放进索引让它变成覆盖索引，查询在索引内闭环，才真正降到 10 ms。

`init_db.py` 是幂等的：老数据卷升级时会自动补索引、开 WAL、清掉已废弃的单列索引，不需要手工迁移。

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

### 灌压测数据（可选）

默认只有 4 条演示数据，索引也看不出差别。想验证真实性能，灌 1 万用户 + 10 万订单：

```bash
docker compose exec python-ai python seed_data.py --reset
```

10 万行约 0.3 秒。实测效果（同一批 SQL，只差索引）：

| 查询 | 无索引 | 有索引 | 提升 |
|---|---|---|---|
| 按 user_id 查订单 | 3.74 ms | 0.004 ms | ~760× |
| 三表 join + GROUP BY | 48.6 ms | 10.3 ms | 4.7× |

注意 `orders` 上建的是**复合覆盖索引** `(user_id, amount)`，不是单列 `(user_id)`：只建单列时 join 每命中一行都要回表取 `amount`，1 万用户 × 约 10 单 = 10 万次随机行查找，实测比不加索引还慢 3 倍（155 ms）。把 `amount` 放进索引后无需回表，同样的查询降到 10 ms。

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
| `final` | 最终结果 | `status` · `sql` · `data` · `corrected` · `cached` · `used_history` |
| `done` | 流结束 | — |

`status` 取值：`ok` / `failed`（执行没跑通）/ `blocked`（AST 闸门拦下）/ `error`（服务异常）。

`data` 是**结构化结果**，不是字符串，前端拿到直接渲染表格：

```json
{"columns": ["name", "amount"], "rows": [["张三", 199.0]], "row_count": 1, "truncated": false}
```

`truncated=true` 表示结果超过 `MAX_ROWS`（默认 200）被截断；`row_count=0` 仍是 `status=ok`，只是没有命中数据。

### 请求头

| 头 | 作用 |
|---|---|
| `X-Trace-Id` | 全链路追踪，缺省自动生成，响应头回写 |
| `X-Session-Id` | **多轮会话隔离**，缺省则该请求不带任何上下文（等价单轮问答） |

`X-Session-Id` 由前端生成（`sessionStorage` 存一个 UUID，同一标签页固定），Java 原样透传给 Python。Python 按它维护上下文，最多保留 1000 个活跃会话，超出按 LRU 淘汰。

> 为什么必须隔离：早期版本用模块级全局 list 存上下文，所有用户共用一份。A 问「北京的用户」，B 接着问「那上海的呢」，B 的 prompt 里会带上 A 的 SQL —— 既生成错 SQL，也泄露 A 的查询意图。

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
├── init_db.py                  # 建表 + 索引 + WAL（幂等，老库自动升级）
├── seed_data.py                # 造数：1 万用户 / 10 万订单
├── docker-entrypoint.sh        # 启动时自动初始化 / 校验 SQLite
├── Dockerfile                  # Python 服务镜像（非 root、国内源）
├── requirements.txt
│
├── scripts/
│   ├── acceptance.py           # 端到端验收 17 项，输出 Markdown 报告
│   └── bench.py                # TTFT / 缓存命中延迟压测（P50 / P95）
├── docs/
│   ├── acceptance-checklist.md # 手工验收步骤（点哪里、看什么、三个坑）
│   └── testing/
│       ├── nl2sql.postman_collection.json  # 完整集合 14 用例
│       ├── apifox-5cases.json              # 已实跑集合 6 请求 / 26 断言
│       ├── nl2sql-load.jmx                 # JMeter 冷 / 热两轮压测计划
│       └── test-report-2026-12-01.pdf      # 两页测试报告（回归 + 压测 + 口径）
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

## 测试与验收

```bash
# 端到端验收：17 项断言，覆盖结构化返回 / 入参约束 / AST 拦截 / 会话隔离 / SSE / 缓存
# 走 Java 网关（含 Redis 缓存那两项）
python scripts/acceptance.py --mode java --base http://localhost:8080
# 只测 Python AI 服务（不依赖 Java 和 Redis）
python scripts/acceptance.py --mode python --base http://127.0.0.1:8000

# 安全闸门单测：20+ 用例（放行 / 非 SELECT / 多语句 / 越权表 / 危险函数 / 拒答）
python test_sql_guard.py

# 延迟压测：分别输出冷启动（未命中缓存）与缓存命中的 TTFT P50/P95
python scripts/bench.py --mode java --base http://localhost:8080 --n 20 --cold
python scripts/bench.py --mode java --base http://localhost:8080 --n 50 --hot
```

`acceptance.py` 会把结果写到 `docs/acceptance-report.md`（Markdown 表格，可直接贴进报告），全绿退出码 0，有失败退出码 1，能直接接 CI。

手工点页面的验收步骤、以及 Apifox / JMeter 的导入文件都在 [`docs/acceptance-checklist.md`](docs/acceptance-checklist.md)。

```bash
docs/testing/nl2sql.postman_collection.json   # 完整集合：14 用例（边界 / 越权 / 多语句，未全部实跑）
docs/testing/apifox-5cases.json               # 已实跑集合：6 请求 / 26 断言（正常 / 多轮 / 乱码 / 删表 / 超长）
docs/testing/nl2sql-load.jmx                  # JMeter 压测：动态 Query + 固定 Query 两组
docs/testing/test-report-2026-12-01.pdf       # 两页测试报告（回归 + 压测 + 数据口径）
docs/testing/apifox-report/                   # Apifox 官方报告原始 HTML
docs/testing/jmeter-report/index.html         # 用上面计划实跑生成的 HTML 报告
```

导入方式、参数含义、报告怎么读，都在 [`docs/testing/README.md`](docs/testing/README.md)。

**已实跑的回归结果**：Apifox 自动化测试 6 用例 / 26 条断言，**100% 通过**（总耗时 5.10s），其中 422 入参拦截 5ms、AST 拦删表 8ms；JMeter 5 并发下固定 Query 组缓存命中中位数 **9.5ms**，冷请求 1147ms。

---

## 已知边界 & Roadmap

- [ ] SQL 方言目前锁 SQLite，切 MySQL 需补方言映射与函数白名单
- [ ] 缓存 Key 是 query 原文，语义等价问法（「北京用户」/「用户里北京的」）无法复用，后续可接向量检索做语义命中
- [ ] 生成任务仍同步占线程，下一步可丢进 MQ 做异步任务 + 结果回调
- [ ] 单实例 Redis，生产需哨兵 / Cluster，并补缓存击穿（空值缓存 + 互斥重建）

---

## License

MIT
