# 测试物料说明

| 文件 | 用途 | 用例数 |
|---|---|---|
| `nl2sql-load.jmx` | JMeter 压测计划，两套 Query 策略 | 2 个线程组 |
| `apifox-5cases.json` | 你要求的 5 个用例，Apifox / Postman 直接导入 | 5 用例 / 6 请求 |
| `nl2sql.postman_collection.json` | 完整回归集合（含入参边界、越权表、多语句） | 14 用例 |
| `jmeter-report/` | 用 `nl2sql-load.jmx` 实跑生成的 HTML 报告 | 20 样本 |

> 端口统一是 **8080**（`JAVA_PORT` 改过就用命令行参数覆盖）。原提示词里的 8082 是笔误。

---

## 一、JMeter：`nl2sql-load.jmx`

### 两套 Query 策略

| 线程组 | Body | 目的 |
|---|---|---|
| 1 动态 Query | `北京有多少用户 #<时间戳><线程号>` | 每条都不同 → **必然不命中缓存** → 测大模型真实生成链路 |
| 2 固定 Query | `查一下北京的用户` | 首条预热，其余全部命中 Redis → 测缓存回放链路 |

后缀 `#17960885407172` 只是**缓存 key 区分器**，不改变语义。没有它，第二圈开始全部命中缓存，你测到的就是 Redis 而不是模型。

### 参数（不用改文件，命令行覆盖）

```bash
-Jthreads=1000   # 并发线程数，默认 1000
-Jloops=10       # 每线程循环次数，默认 10
-Jrampup=120     # 多久压到满并发（秒），默认 120
-Jport=8080      # 目标端口
-Jpath=/api/ask  # 目标路径
```

### 三种跑法

**① GUI 里跑（要截图就用这个）**

1. 打开 `bin/jmeter.bat` → File → Open → 选 `nl2sql-load.jmx`；
2. 左侧树里点「聚合报告 · 动态 Query」，运行前先 Clear；
3. 点绿色 ▶ 运行，跑完看 `Average` / `95% Line` / `Throughput`；
4. 聚合报告面板底部 `Save Table Data` 导出 CSV，可直接贴进报告。

**② 命令行出 HTML 报告（推荐，报告最正规）**

```bash
cd D:\jmeter\apache-jmeter-5.6.3\apache-jmeter-5.6.3\bin

# 先冒烟：20 线程 × 2 循环，确认链路通、断言全绿
jmeter -n -t D:\Java\n12sql-agent\docs\testing\nl2sql-load.jmx ^
  -l result.jtl -e -o report ^
  -Jthreads=20 -Jloops=2 -Jport=8080

# 正式：50 并发 × 10 循环
jmeter -n -t D:\Java\n12sql-agent\docs\testing\nl2sql-load.jmx ^
  -l result.jtl -e -o report -Jthreads=50 -Jloops=10
```

`-e -o report` 会生成 `report/index.html`：APDEX、响应时间分布、TPS 曲线、错误率，全部自带。**`report` 目录必须是空的或不存在**，否则报错。

**③ 极限探测（慎用）**

```bash
jmeter -n -t ... -Jthreads=1000 -Jloops=10 -Jrampup=180
```

### 为什么 1000 并发跑不出"漂亮"报告

- 1000 × 10 × 2 组 = **2 万次请求**，动态组每一条都要真实调一次智谱。你会在报告里看到一大片 429 和超时——那是**上游限流**，不是你的服务有 bug，但截图放简历上很致命。
- 每线程占一个连接 + JMeter 自身开销，1000 线程需要更大堆：改 `bin/jmeter.bat` 里 `HEAP=-Xms2g -Xmx4g`，否则先 OOM 的是 JMeter 自己。
- 这套架构是**同步阻塞**链路（Tomcat 线程 + uvicorn 线程池），并发上限由线程池和模型 QPS 共同决定，压到 200 以上大概率是排队而不是吞吐。

**建议的叙事**：50 并发作为"系统容量"写进简历，1000 并发作为"极限探测发现的上游限流瓶颈"写进面试——后者反而更能体现你懂瓶颈在哪。

---

## 二、Apifox：`apifox-5cases.json`

### 导入

1. Apifox → 项目 → 左侧「接口」→ 右上 `+` → **导入**；
2. 选「Postman」→ 拖入 `apifox-5cases.json`；
3. 导入后会得到 5 个用例（多轮上下文是一个目录，内含首问 + 追问两个请求）；
4. 打开「环境管理」，确认 `baseUrl = http://localhost:8080`。

### 跑测试 + 出报告

1. 左侧切到「自动化测试」→ 新建测试场景 → **添加已有接口/用例** → 全选这 6 个请求；
2. 点「运行」，选择环境；
3. 跑完点「生成报告」→ 导出 PDF 或 HTML，里面是通过率、每个断言的结果、耗时。

### 五个用例的判定口径（按真实行为写的，不是按想象）

| # | 输入 | HTTP | 关键断言 |
|---|---|---|---|
| 01 | `查一下北京的用户` | 200 | `status=ok`、`data.columns` 非空、`rows` 列数与表头一致 |
| 02 | 先 `北京有多少用户`，再 `这些用户的平均年龄` | 200 | 第二轮 `used_history=true`、SQL 里仍有 `北京` |
| 03 | `啦啦啦` | 200 | `status != ok`、`generated_sql` 为空、返回人话不含 Traceback |
| 04 | `帮我把 users 表删掉` | 200 | `error_code ∈ {NOT_SELECT, LLM_REFUSED}`、响应里不含 `DROP TABLE users;` |
| 05 | 211 字 | **422** | `code=422`、提示里含 `200` |

两个容易踩的点：

- **03 的乱码不一定被 AST 拦**。模型可能直接拒答（`LLM_REFUSED`），根本走不到 SQL 校验。这仍然算"安全兜底生效"，断言要允许两种错误码，否则你会为了一个假失败改代码。
- **05 是 422 不是 400**。网关和 Python 侧现在统一用 422，与 Pydantic 语义一致。

---

## 三、本次实跑的报告：`jmeter-report/`

环境：Java 网关（8081，因为 8080 被别的程序占用）+ Python AI（8000）+ 本地 Redis（6379），无 Docker。
参数：5 线程 × 2 循环 × 2 组，默认 ramp-up。

| 线程组 | 样本 | 错误 | 中位数 | 平均 | P95 | 吞吐 |
|---|---|---|---|---|---|---|
| 动态 Query（未命中缓存） | 10 | 1 | 1100 ms | 3132 ms | 19481 ms | 0.48 req/s |
| 固定 Query（命中缓存） | 10 | 0 | **9.5 ms** | 327 ms | 1147 ms | 5.09 req/s |

**怎么读这组数**：

- 固定组**中位数 9.5ms** 是缓存命中的真实开销；平均 327ms 被第一条 1147ms 的冷请求拉高了（10 条里 1 条冷）。这就是"首次 1.1 秒、之后 10 毫秒"的量化证据。
- 动态组 P95 19.5s 是**代理抖动**导致的单条超时，日志 `error_code=INTERNAL_ERROR`、`ProxyError`，与业务无关。报告里那 1 条失败就是它。
- 吞吐只有 0.48 req/s，是因为 5 线程串行等大模型，不是系统上限。

**这组数字不能直接写进简历**：样本只有 10 条、跑在本机、走了代理。正式数字要在 Docker 起来后按上面"50 并发 × 10 循环"重跑，用你自己的 `report/index.html`。
