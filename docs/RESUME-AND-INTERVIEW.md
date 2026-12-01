# 简历描述 & 面试答辩素材

> 基于 `n12sql-agent` 真实实现整理。数字请按自己实测结果替换，**方法能讲清楚比数字漂亮更重要**。

---

## 一、简历（STAR 法则，可直接粘贴）

**项目名称：基于大模型的高可用 NL2SQL 智能数据查询平台**
`Java 17 / Spring Boot 3.2 / WebClient / Redis / FastAPI / sqlglot / SQLite / Docker Compose`

**S｜背景**
传统取数依赖开发写 SQL，业务方提需求到拿到数据通常要半天。目标是做一个「输入中文直接出结果」的平台，同时解决三个工程难题：大模型响应慢、重复提问烧 token、模型幻觉可能生成破坏性 SQL。

**T｜任务**
独立完成从网关到 AI 服务的全链路设计与实现，要求：首屏有反馈、结果可缓存、多用户上下文不串、SQL 必须安全、线上可排障。

**A｜行动**
采用 Java + Python 异构架构：Java 网关负责缓存、流式转发与追踪，Python 负责 Prompt 工程、AST 校验与执行；用 SSE 替代一次性返回，用 WebClient 替代 RestTemplate 承载长连接；引入 Redis 做语义缓存并全程降级；按会话隔离上下文（LRU 1000）；用 sqlglot 解析 AST 做结构化安全校验；用覆盖索引把 join 聚合降到 10 ms 级；基于 MDC + contextvars 打通跨语言 traceId。

**R｜结果**
首字延迟 P50 1.42 s / P95 2.68 s（20 次采样，经本机代理出网）；缓存命中中位 9.5 ms，冷启 1147 ms（约 120 倍）；10 万订单 join 聚合 48.6 ms → 10.3 ms；恶意 / 越权 SQL 全部拦截（28 个安全用例 + 5 类恶意输入），接口回归 6 用例 / 26 断言 100% 通过。

### 七条可直接用的简历条目

技术栈：Java 17 · Spring Boot 3.2 · WebClient(Reactor Netty) · Redis · Python FastAPI · sqlglot · SQLite · Docker Compose

- **项目描述**：面向「输入中文直接取数」的智能查询平台，解决三件事——大模型响应慢、重复提问烧 Token、幻觉生成破坏性 SQL；独立完成网关 → AI 服务 → 数据层的全链路设计与实现，涵盖会话隔离、安全闸门、语义缓存与可观测性。
- **异构服务与容器化交付**：Java 网关负责缓存、SSE 转发与链路追踪，Python（FastAPI）负责 Prompt 工程、AST 校验与执行，二者经 HTTP/SSE 解耦；Docker Compose 编排三服务（含 Redis），healthcheck 保证启动顺序，`docker compose up -d` 一键拉起全栈。
- **全链路流式交互（SSE）**：将「整段返回」改造为 SSE 流式，Java 侧以 **WebClient 替代 RestTemplate**，规避 `readTimeout` 掐断长连接与线程阻塞；前端 `ReadableStream` 逐帧渲染打字机效果，首字延迟 P50 **1.42 s** / P95 2.68 s（20 次采样），相较等整段生成（P50 1.93 s）提前可见。
- **语义缓存与高可用降级**：网关层缓存高频 Query（TTL 1h + `allkeys-lru`），只缓存「无多轮上下文且执行成功」的结果，避免错误固化与跨会话污染；命中时把缓存 SQL 切块重放为 delta 帧，前端零改动；缓存链路全程 `try-catch` 降级，Redis 故障不影响主流程。5 并发压测下命中中位 **9.5 ms**，冷启 1147 ms。
- **会话隔离（P0）**：废除全局历史，按 `X-Session-Id` 维护 **1000 会话 LRU** 上下文（无 sessionId 时完全无状态），Java 侧流式 / 非流式 / 缓存重放三条链路统一透传；同一句追问「他们的平均年龄」，A 会话生成带 `city='北京'` 的聚合，B 会话生成全表聚合，跨会话串数据问题消除，并落为回归断言。
- **查询性能与索引优化**：为 1 万用户 / 10 万订单造数并开启 WAL；按执行计划把单列索引改为**覆盖索引** `orders(user_id, amount)`，join 聚合 48.6 ms → **10.3 ms**；排查中发现单列索引因回表反而升至 155 ms，按 `user_id` 查单用户订单 3.74 ms → 0.005 ms。
- **AST 深度防御与全链路追踪**：摒弃正则，用 `sqlglot` 解析 AST 校验根节点类型、表白名单、危险函数，配合 SQLite 只读连接纵深防御，28 个安全用例 + 5 类恶意输入全部拦截；基于 **MDC + contextvars** 实现跨 Java/Python 的 TraceId 透传（解决 Reactor 异步线程上下文丢失），traceId 同时回写响应体；Apifox 自动化回归 6 用例 / 26 断言 100% 通过，端到端验收 17 项全绿。

### 数字口径对照（旧稿 → 实测 → 建议写法）

| 旧稿表述 | 实测情况 | 建议 |
|---|---|---|
| 「TTFT 降至约 0.6 s」 | 20 次采样 P50 **1.42 s**、P95 2.68 s；早期 5 次小样本曾到 0.83 s | 写 **1.42 s（P50，20 次采样）**。面试官问「0.6 怎么来的」比问「1.4 够不够快」难回答得多 |
| 「命中耗时 2.0 s → 0.17 s（12 倍）」 | JMeter 5 并发：冷启 1147 ms、命中中位 **9.5 ms** | 写「命中中位 9.5 ms，冷启 1147 ms」，并注明 5 并发 |
| 「拦截率 100%」 | 28/28 安全用例 + 回归里 5 类恶意输入全拦 | 保留，但补上「28 个用例」这个可核对的分母 |
| 「QPS 提升 X 倍」 | 缓存只优化延迟；吞吐 0.48 → 5.09 req/s（5 线程） | 不写倍数，写吞吐并注明线程数 |

### 四条最容易被追问的数字（背下来）

1. **9.5 ms 怎么来的**：JMeter 固定 Query 组，5 线程 × 2 循环，第一条 1147 ms（冷），后九条取中位数。
2. **10.3 ms 怎么来的**：10 万订单 join 聚合，`EXPLAIN QUERY PLAN` 确认走覆盖索引不回表；同样 SQL 删掉索引是 48.6 ms。
3. **为什么单列索引更慢**：二级索引拿到主键必须回表取 `amount`，随机 IO 抵消了顺序扫描的优势，155 ms。
4. **1.42 s 是端到端**：含出网代理到智谱 API 的时延，模型本身首 token 更快；换个网络环境数字会变，所以一并给了 P95。

---

## 二、六个高频深度问题（高分回答）

### Q1｜为什么用 WebClient 替代 RestTemplate？

**一句话**：不是「新的比旧的好」，而是 `RestTemplate` 的超时语义和线程模型，天生不适合流式。

展开三点：

1. **超时语义错位**。`RestTemplate` 配的 `readTimeout` 约束的是「整个响应读完」的总时长。大模型流式生成 30 秒，第 30 秒流就被掐断——但流本身是健康的。Netty 的 `responseTimeout` 只约束**响应头到达**的时间，之后每个 chunk 之间靠读空闲检测，长连接不会被误杀。
2. **线程模型错位**。`RestTemplate` 是阻塞 IO，一个请求占一个 Tomcat 线程直到流结束。20 个并发长连接就吃掉 20 个线程，线程池很快见底。WebClient 基于 Reactor，`bodyToFlux` 是事件驱动，连接挂着不占工作线程，天然适配「少量线程扛大量长连接」。
3. **可组合性**。`Flux` 能做 `timeout` / `retry` / `onErrorResume` / `dispose`，客户端断开时我可以直接 `subscription.dispose()` 掐断上游，避免 Python 继续白烧 token。

**补充（面试官爱追问）**：非流式接口我**仍然保留 RestTemplate**，因为它简单、同步、易调试。技术选型按链路特点分，不是一刀切——这句话很加分。

---

### Q2｜Redis 缓存的击穿、穿透、雪崩你怎么防？

先坦白现状再讲方案，比背八股更可信：

**当前已做**：
- TTL 1 小时，避免数据永久陈旧；
- `maxmemory 256mb` + `allkeys-lru`，内存打满自动淘汰，不会 OOM；
- **只缓存 `status=ok`**，被拦截/失败的结果不入缓存（否则错误会被固化成标准答案）；
- 全链路 `try-catch` 降级：Redis 挂了直接打 Python，缓存是加速器不是单点；
- 命中缓存时 `trace_id` 会覆盖成当前请求的值，避免排查时被上一次的 ID 误导。

**如果继续做（这是加分项，说明我知道边界）**：
- **穿透**（查不存在的数据，每次都打到后端）：对空结果做短 TTL 的空值缓存（如 60s），或在网关加布隆过滤器 / 参数指纹黑名单。
- **击穿**（热点 Key 过期瞬间并发全打到后端）：`SETNX` 互斥重建，或「逻辑过期 + 异步刷新」—— 读到的永远不是空，只是可能稍旧；更轻的方案是 singleflight（同 Key 并发请求只放一个过去，其余等结果）。
- **雪崩**（大量 Key 同时过期）：TTL 加随机抖动（如 3600s ± 300s），并把过期时间打散。
- **一致性**：语义缓存本质是「同一问题的答案快照」，用 TTL 做最终一致即可；如果有数据更新事件，用「先更新库、再删缓存」而不是更新缓存（避免并发写导致脏数据长期驻留）。

**一句话收尾**：缓存设计的关键不是「加了 Redis」，而是「Redis 挂了系统还能不能活」——所以我的所有缓存调用都包在降级逻辑里。

---

### Q3｜SSE 和 WebSocket 有什么区别？为什么选 SSE？

| 维度 | SSE | WebSocket |
|---|---|---|
| 方向 | 服务端 → 客户端单向 | 全双工 |
| 协议 | 普通 HTTP，`text/event-stream` | HTTP Upgrade 后独立协议（`ws://`） |
| 数据格式 | 文本（UTF-8） | 二进制帧，可传文本 |
| 断线重连 | 浏览器自带 `EventSource` 重连 + `Last-Event-ID` 续传 | 需自己实现心跳与重连 |
| 基础设施 | 走 80/443，代理/网关/CDN 友好 | 需网关支持 Upgrade，部分企业代理会拦 |
| 并发瓶颈 | HTTP/1.1 下同域约 6 个连接，需 HTTP/2 | 单连接多路复用，连接数压力小 |

**为什么选 SSE**：这个场景是**纯单向推送**——用户问一句，服务端持续吐 token，没有客户端中途发消息的需求。SSE 用普通 HTTP 就够了，不需要协议升级、不需要心跳保活、断线浏览器自己会重连。反过来说，如果是协同编辑、实时聊天室、游戏，就必须 WebSocket。

**踩过的坑（真实细节，最加分）**：
- 浏览器原生 `EventSource` 只能发 GET、不能带自定义 Header，所以我前端用 `fetch` + `ReadableStream` 自己解析帧，既能带 `X-Trace-Id`，也方便做中断。
- Nginx 默认会缓冲响应，必须加 `X-Accel-Buffering: no`，否则字会攒成一大块才出来，「流式」白做。
- Java 侧用 `SseEmitter`，超时要显式设置（我设 180s），并且 `complete()` 只能调一次，我用 `AtomicBoolean.compareAndSet` 保证幂等，否则 `onCompletion` 里会重复关闭。
- 客户端断开要立刻 `dispose()` 上游订阅，不然 Python 还在生成，token 白烧。

---

### Q4｜sqlglot 的 AST 校验原理是什么？为什么不用正则？

**原理**：`sqlglot.parse_one(sql)` 把 SQL 文本解析成**抽象语法树**，每个节点是 `exp.*` 类型（`exp.Select` / `exp.Table` / `exp.Join` / `exp.Delete` / `exp.Func`）。之后我做四层结构化判断：

1. **根节点类型**：必须是 `exp.Select` / `Union` / `Subquery` / `Paren` 之一。是 `exp.Delete`、`exp.Insert`、`exp.Drop` 直接抛 `NonSelectStatementError`。
2. **全树遍历**：`root.find_all(exp.Expression)` 里一旦出现 `_FORBIDDEN_NODES`（DML/DDL 节点），即使被藏在子查询里也能抓到。
3. **表白名单**：`root.find_all(exp.Table)` 取出每张表，不在 `{users, orders}` 内就抛 `TableNotAllowedError`。这里有个细节——`WITH` 子句的 CTE 名不是真实表，要先 `find_all(exp.CTE)` 收集别名并排除，否则合法的 CTE 会被误杀。
4. **危险函数**：遍历 `exp.Func` / `exp.Anonymous`，命中 `load_extension`、`writefile` 之类直接拒绝。
5. **多语句**：`parse` 出多个语句直接拒绝（防 `SELECT 1; DROP TABLE users` 栈式注入）。

**为什么不用正则**：正则只能匹配字面量，绕过的花样太多——大小写混写、注释插入（`DE/**/LETE`）、子查询里藏 DML、`UNION` 拼接、同义函数。反过来正则又容易误杀（字符串字面量里出现 `delete` 就拒）。用 AST 判断的是**语义结构**，不是文本长相。

**纵深防御（面试官会很满意）**：AST 校验只是第一层。第二层是 SQLite 用 `file:xxx?mode=ro` **只读连接**打开——就算校验被绕过，也写不进数据。第三层是 `fetchmany(MAX_ROWS+1)` 限制返回行数，防止一次查询打爆内存。第四层是自纠错后的 SQL **必须重新过闸门**，不能因为「是模型修的」就免检。

**局限性（主动说，显专业）**：目前锁 SQLite 方言，换 MySQL 要换 dialect 并重做函数白名单；另外 AST 校验管不了「合法但昂贵」的查询（如笛卡尔积），这需要查询代价评估或超时熔断来兜。

---

### Q5｜跨线程 MDC 丢失怎么解决？

**根因**：MDC 底层是 `ThreadLocal`（`MDCAdapter` 内部用 `ThreadLocal<Map>`），只对**当前线程**可见。我这条链路有三次线程切换：

1. Tomcat 的 `http-nio-*` 线程 → 2. WebClient 的 `reactor-http-epoll-*` 线程（`subscribe` 回调） → 3. `SseEmitter` 的异步完成回调（容器异步线程）。

线程一换，`MDC.get("traceId")` 就是 `null`，日志直接断链。

**我的解法**：不依赖任何框架的自动传播，而是**显式搬运**。

```java
// 进入异步之前，在「还拿得到 MDC」的线程上先把 ID 抓进局部变量
final String traceId = TraceContext.currentTraceId();

webClient.post().uri("/chat/stream")
    .header(TraceContext.HEADER, traceId)   // 出站也带上，Python 继续用同一个 ID
    .retrieve().bodyToFlux(String.class)
    .subscribe(payload -> TraceContext.runWith(traceId, () -> forward(payload)));

// runWith：put → 执行 → finally 恢复/清理
public static void runWith(String traceId, Runnable action) {
    String previous = MDC.get(MDC_KEY);
    MDC.put(MDC_KEY, traceId);
    try { action.run(); }
    finally {
        if (previous == null) MDC.remove(MDC_KEY); else MDC.put(MDC_KEY, previous);
    }
}
```

三个关键点，少一个都会漏：
- **抓取时机**：必须在还在 Tomcat 线程上时取，进了 Reactor 再取就是空的。
- **出站透传**：`header()` 也要在同步阶段设置（`WebClient` 的 header 是在组装请求时求值的，不能等到回调里）。
- **finally 清理**：Tomcat 线程是复用的，不清理会把上一个请求的 traceId 带给下一个用户——这是最隐蔽的串号 bug。

**其他可行方案（知道就行，面试可对比）**：
- Spring 的 `TaskDecorator`：只对 `@Async` / `ThreadPoolTaskExecutor` 生效，管不到 Reactor。
- Reactor 的 `contextWrite` + `Hooks.onEachOperator`：优雅但侵入性强，改造成本高。
- Micrometer Tracing / Sleuth：自动传播 `Observation`，但引入额外依赖，且对 `SseEmitter` 这类容器异步回调仍需手动处理。
- 分布式追踪（SkyWalking / OpenTelemetry）：生产级方案，但本项目规模下手写 30 行更划算，也更能讲清原理。

**Python 侧**：不用 `threading.local`（`async` 下会串），用 `contextvars.ContextVar`，ASGI 中间件里 `set`、`finally` 里 `reset(token)`。注意 StreamingResponse 的同步生成器跑在**线程池**里，所以我把 traceId 作为参数显式传进生成器，而不是在生成器内部读 context。

---

### Q6｜微服务解耦的好处和代价？

**好处（结合项目说，别背概念）**：
- **技术栈匹配**：Java 做网关（过滤器链、Redis、SSE、静态资源托管）成熟；Python 做大模型交互（SDK、流式解析、sqlglot）生态最好。强行统一，总有一边别扭。
- **独立迭代**：换模型只需改 Python（`LLM_BASE_URL` 一行环境变量），Java 主干一行不动。这是真实收益——我中间从非流式升级到 SSE，只动了 Python 的接口和 Java 的转发层，业务逻辑没碰。
- **故障隔离**：Python 挂了，Java 仍能提供缓存命中的结果和静态页面，不会整站 502。
- **独立扩缩容**：AI 服务是 CPU/IO 混合且吃外部配额，网关是无状态 IO 密集，两者扩缩容策略完全不同。

**代价（必须主动说，否则显得没实战）**：
- **网络开销与延迟**：多一次 hop，序列化 + 连接建立都是成本。缓解：连接复用（Netty 连接池）、内网通信、只传必要字段。
- **超时与重试放大**：A 调 B 调 C，超时必须逐层收敛（我的 `connectTimeout=5s` < `readTimeout=30s` < SSE 180s），否则上游超时了下游还在跑。
- **部署复杂度**：从 1 个进程变 3 个容器。用 Compose + healthcheck 解决启动顺序，`depends_on: condition: service_healthy` 保证 Python 真就绪才拉 Java。
- **排障成本**：这就是为什么要做全链路 traceId —— 微服务省下的开发时间，很容易在排障上还回去。
- **数据一致性**：跨服务没有本地事务。当前场景是只读查询，天然规避；如果要做写入，就得上 outbox / saga。

**什么时候不该拆（体现判断力）**：如果 QPS 只有几十、团队就一两个人，单体 + 模块化是更优解。拆分的收益要大于运维成本才值得。

---

## 三、快问快答（临场补刀）

| 问题 | 回答要点 |
|---|---|
| 项目最大的难点？ | 不是接大模型，是**流式 + 异步下的上下文一致性**：traceId 跨线程、SSE 关闭幂等、客户端断开的资源回收。 |
| 大模型返回的不是 SQL 怎么办？ | 先 `strip_code_fence` 去 Markdown 包裹；再 AST 解析，根节点不像 SQL 就抛 `SQLParseError`，转成友好文案，不把原始输出给前端。 |
| SQL 执行失败怎么处理？ | Reflexion：把错误信息回传给模型让它改一次，**改完必须重新过 AST 闸门**；仍失败就返回人话，不吐堆栈。 |
| 为什么要限制返回行数？ | `fetchmany(MAX_ROWS+1)`，多取 1 行用于判断是否截断；防止 `SELECT *` 打爆内存和网络。 |
| 缓存 Key 为什么用原文？ | 简单、可预测、零额外依赖；代价是同义问法无法复用，后续用向量检索做语义命中。 |
| 怎么保证前端拿到的是增量？ | SSE 每帧 `data:{...}`，前端按 `\n\n` 切帧、`JSON.parse`，按 `type` 分发 `delta`/`final`。 |
| 日志为什么用 JSON？ | 结构化可 grep 可聚合，字段名两端对齐后能按 traceId 直接串；`docker logs` 里肉眼也可读。 |
| 如果并发上到 1000？ | 先看瓶颈：网关是无状态的可水平扩，Python 侧受模型配额限制要加队列削峰 + 结果异步回调；Redis 换哨兵/Cluster。 |
| 你怎么测的？ | 安全用例集（正常/乱码/注入/越权）跑回归；接口用 curl + 脚本冒烟；性能用 Locust 固定 10 条 Query 打并发，对比开关缓存的 P95。 |

---

## 四、面试前 30 秒自我介绍（背这段）

> 我做了一个 NL2SQL 的智能取数平台，用户输入中文就能查出多表关联的数据。架构上是 Java 网关 + Python AI 服务的异构组合，Java 负责缓存、流式转发和全链路追踪，Python 负责 Prompt、SQL 安全校验和执行。
>
> 我在这个项目里主要解决五个问题：一是用 SSE + WebClient 把大模型的等待变成流式反馈，首字延迟 P50 1.4 秒；二是用 Redis 做语义缓存，命中中位 9.5 毫秒、冷启 1.1 秒，而且 Redis 挂了能自动降级；三是给多轮上下文加会话隔离，1000 个会话各管各的，不会串话；四是用 sqlglot 解析 AST 做安全闸门，DDL、DML、越权表全部拦掉，再加只读连接做纵深防御；五是用 MDC 加 contextvars 打通 Java 和 Python 的 traceId——这里最麻烦的是 Reactor 线程切换会丢上下文，我用手动搬运解决的。
>
> 整个项目是 Docker Compose 一键部署的，接口回归 6 个用例 26 条断言全部通过，数字都能在仓库里复现。
