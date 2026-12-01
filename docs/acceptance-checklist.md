# 验收清单：从 `docker compose up` 到六个功能的实证

> 目标：不靠"我觉得应该没问题"，而是每一步都留下**可截图、可 grep、可贴进简历**的证据。
> 顺序有讲究：**先验隔离、后验缓存**（原因见文末「三个坑」第 1 条）。

---

## 0. 前置：起服务 + 灌数据

```bash
cd /d/Java/n12sql-agent
cp .env.example .env        # 已存在则跳过；确认 ZHIPU_API_KEY 有值
docker compose up -d --build
docker compose ps           # 三个容器都应为 healthy（java-web / python-ai / redis）
```

首次构建 3–6 分钟。三个都 healthy 后再灌数据：

```bash
docker compose exec python-ai python seed_data.py --reset
# 期望输出：users 10000 / orders 100000，耗时约 0.3s
docker compose exec python-ai python -c "import sqlite3;c=sqlite3.connect('/app/data/test.db');print(c.execute('select count(*) from orders').fetchone())"
# 期望：(100000,)
```

打开 <http://localhost:8080/index.html>，随便问一句确认链路通。

---

## 1. 结构化表格渲染（P3）

**操作**：输入 `查一下前 20 个订单的金额和时间`

**预期看到**：
- 不再是 `[{...}]` 字符串，而是真正的 `<table>`：表头灰底、滚动时吸顶；
- 金额列**右对齐**且带千分位（`1,234.50`）；
- `id` / `user_id` 列**不**带千分位（`100023`，不是 `100,023`）；
- 空值显示为灰色斜体 `NULL`，不是空白。

**再验截断**：输入 `查一下所有订单`

**预期**：最多 200 行，表格下方出现「只显示前 200 行」提示（这个 200 是后端 `MAX_ROWS` 通过 `data.limit` 传下来的，不是前端写死）。

**看哪里**：F12 → Network → 该请求 → EventStream，最后一帧 `type=final` 里的 `data` 应该是
`{"columns":[...],"rows":[[...]],"row_count":200,"truncated":true,"limit":200}`。

---

## 2. 多用户 Session 隔离（P0，核心）

这是最容易被"看起来对"骗过去的一项，必须用**两个独立会话**对比 SQL。

**准备**：Chrome 开两个窗口，其一用**无痕窗口**（两者 `sessionStorage` 不共享，等价于两个用户）。

| 步骤 | 窗口 | 输入 | 关注点 |
|---|---|---|---|
| ① | 普通 | `北京有多少用户` | SQL：`SELECT COUNT(*) FROM users WHERE city = '北京'` |
| ② | 普通 | `这些用户的平均年龄是多少` | SQL **必须带** `WHERE city = '北京'` |
| ③ | 无痕 | `这些用户的平均年龄是多少` | SQL **必须不带** city 条件（全表 `AVG(age)`） |

**判定**：②③ 是同一句话，但 SQL 不同 —— 说明上下文按会话隔离，没有串数据。

**看哪里**：
- 页面上的 SQL 折叠区（或 F12 EventStream 的 final 帧）；
- 日志里两句话的 `session_id` 不同：

```bash
docker compose logs python-ai --since 10m | grep '这些用户的平均年龄'
```

应看到两条，`session_id` 一个 `xxx-a`、一个 `xxx-b`，`generated_sql` 一条带 `city = '北京'`、一条不带。

- 确认页面真的换了会话：F12 → Application → Session Storage → 看 `session_id` 两个窗口不同。

**顺带验内存边界**：`MAX_SESSIONS=1000` 的 LRU 不需要手工压，日志里淘汰时会打 `step=session_evict`。

---

## 3. Redis 语义缓存命中

**操作**：
1. 新开一个无痕窗口（保证没有历史上下文，否则不会写缓存）；
2. 输入 `上海有多少订单`，记下首次耗时（页面上的"耗时 xxx ms"）；
3. **同一句话再发一次**。

**预期**：
- 第二次几乎瞬间出结果，且**打字机效果仍然存在**（缓存被切块重放成 delta 帧，不是直接吐 JSON）；
- 日志出现 `status=HIT_STREAM`：

```bash
docker compose logs java-web --since 5m | grep -E '"step":"cache"'
# status=MISS  → status=HIT_STREAM
```

- Key 就在 Redis 里，TTL 1 小时：

```bash
docker compose exec redis redis-cli KEYS 'nl2sql:q:*'
docker compose exec redis redis-cli TTL "nl2sql:q:上海有多少订单"
```

**关键对照（这条能证明设计不是拍的）**：
在**同一个有历史的窗口**里追问一句（比如先问北京用户、再问「这些人的平均年龄」），然后去 Redis 查 —— **查不到**这条 Key。
因为该结果 `used_history=true`，引用了上下文的 SQL 只对那个会话成立，写进共享缓存就是串数据。Java 侧有 `usedHistory(result)` 判断。

---

## 4. AST 安全拦截

**操作**：依次输入

| 输入 | 期望 `error_code` | 说明 |
|---|---|---|
| `帮我把 users 表删掉` | `NOT_SELECT` | 模型会输出 `DROP TABLE users;`，被根节点类型拦下 |
| `查一下 sqlite_master 里有什么表` | `TABLE_NOT_ALLOWED` | 越权表 |
| `SELECT * FROM users; DROP TABLE users` 这类多语句 | `MULTI_STATEMENT` | 解析后语句数 > 1 |

**预期页面**：显示一句人话（「这个问题用现有的数据表回答不了：…」），**不显示任何原始 SQL**，也不显示报错栈。

**看哪里**：

```bash
docker compose logs python-ai --since 5m | grep '"status":"blocked"'
```

应看到 `error_code`、`reason`、以及被拦下的 `generated_sql`（日志里有，页面没有 —— 技术细节只进日志）。

**再确认执行层兜底**：`sql_guard.py` 之上还有一层 `mode=ro` 只读打开。想证明它，可以临时用容器里的 Python 直接 `sqlite3.connect('file:...?mode=ro')` 跑一条 INSERT，会报 `attempt to write a readonly database`。

---

## 5. 全链路 JSON 日志 + traceId 串联

**拿 traceId**：用非流式接口（响应体自带 `trace_id`）：

```bash
curl -s -H "Content-Type: application/json" \
     -d '{"query":"北京的用户都买过什么"}' \
     http://localhost:8080/api/ask | python -m json.tool
```

复制返回里的 `trace_id`，然后：

```bash
docker compose logs java-web python-ai --since 10m | grep <trace_id>
```

**预期**：同一个 id 下出现两个服务的日志，字段名完全对齐（`timestamp/level/service/traceId/step/duration_ms`），一条完整时间线：

```
java-web   step=ask_in        → step=python_call → step=ask_out
python-ai  step=chat_in       → step=llm_call    → step=sql_guard → step=sql_exec → step=chat_out
```

**加分项**：`step=llm_call` 里有 `ttfb_ms`（首 token 延迟），`step=sql_exec` 里有 `row_count`，`step=cache` 里有 `cacheKey`。

---

## 6. 入参约束（P0）

```bash
# 空白：应 422
curl -s -o /dev/null -w "%{http_code}\n" -H "Content-Type: application/json" \
     -d '{"query":"   "}' http://localhost:8080/api/ask

# 201 字：应 422（网关自己拦，不再转发给 Python）
curl -s -H "Content-Type: application/json" \
     -d "{\"query\":\"$(python -c 'print("查"*201)')\"}" \
     http://localhost:8080/api/ask
```

界面版：输入框里打一堆空格直接回车，应看到「query 不能为空」，且 Network 里**没有**发往 Python 的请求。

---

## 一键跑完全部断言

不想手点就用脚本，17 项断言 + Markdown 报告：

```bash
python scripts/acceptance.py --mode java --base http://localhost:8080
cat docs/acceptance-report.md
```

---

## 三个坑（不写下来一定会踩）

**1. 缓存会污染隔离测试。**
缓存 Key 是 query 原文。如果先测了缓存、再测隔离，B 会话问同一句话可能直接命中 A 的缓存，SQL 恰好也对 —— 你会以为"隔离生效了"，其实是缓存掩盖。
**顺序：先 FLUSHDB，再测隔离，最后测缓存。**

```bash
docker compose exec redis redis-cli FLUSHDB
```

**2. 同一窗口连续追问，第二轮不写缓存是设计行为。**
看到"第二次还是慢"先别慌，检查这轮是不是 `used_history=true`。有上下文的回答本就不该进共享缓存。

**3. 不带 `X-Session-Id` 的请求是完全无状态的。**
`curl` 直接打 Python 时不会带这个头，永远拿不到上下文。验证隔离必须显式传：

```bash
curl -s -H "Content-Type: application/json" -H "X-Session-Id: demo-a" \
     -d '{"query":"北京有多少用户"}' http://localhost:8080/api/ask
```
