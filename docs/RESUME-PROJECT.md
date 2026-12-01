基于大模型的高可用 NL2SQL 智能数据查询平台
Java 17 / Spring Boot 3.2 / WebClient / Redis / FastAPI / sqlglot / SQLite / Docker Compose

中文直接取数的 NL2SQL 平台，Java 网关 + Python AI 服务异构架构，解决模型响应慢、重复提问烧 Token、幻觉生成危险 SQL。

· 流式与缓存：SSE + WebClient 替代 RestTemplate 承载长连接；Redis 缓存高频 Query 并切块重放。首字 P50 1.42 s，命中中位 9.5 ms。
· 会话隔离：按 X-Session-Id 维护 1000 会话 LRU（无 ID 完全无状态）；同一句追问，A 会话带 city='北京'、B 会话全表聚合，串数据消除。
· 查询性能：10 万订单造数 + WAL，单列索引改覆盖索引 orders(user_id, amount)，join 聚合 48.6 → 10.3 ms。
· 安全与追踪：sqlglot AST 校验根节点 / 表白名单 / 危险函数 + 只读连接纵深防御，28 用例全拦；MDC + contextvars 打通跨语言 traceId。
· 测试与压测：Apifox 6 用例 / 26 断言 100% 通过；JMeter 双线程组（穿透 / 命中），冷启 1147 ms vs 命中 9.5 ms；验收 17 项全绿。
