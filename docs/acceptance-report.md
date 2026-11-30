# 验收报告

- 执行时间：2026-11-30 23:31:31
- 目标地址：`http://127.0.0.1:8000`（python 模式）
- 结果：**17/17 通过**

| # | 检查项 | 结果 | 实测值 |
|---|---|---|---|
| 1 | 服务存活 | ✅ | HTTP 200 |
| 2 | 返回结构化 columns/rows（P3） | ✅ | columns=['COUNT(*)'] |
| 3 | 每行列数与表头一致 | ✅ | 1 行 × 1 列 |
| 4 | 行数不超过 limit | ✅ | rows=1 limit=200 |
| 5 | truncated 为布尔 | ✅ | truncated=False |
| 6 | 查询命中真实数据 | ✅ | row_count=1 |
| 7 | 空白 query 被拒（P0） | ✅ | HTTP 422 |
| 8 | 201 字超长 query 被拒（P0） | ✅ | HTTP 422 |
| 9 | AST 拦截 5 类越权（P1） | ✅ | 5/5 全部拦截 |
| 10 | 恶意删表请求不落地 | ✅ | status=blocked error_code=NOT_SELECT |
| 11 | A 会话第二轮继承上下文 | ✅ | SELECT AVG(age) FROM users WHERE city = '北京' |
| 12 | A 会话标记 used_history | ✅ | used_history=True |
| 13 | B 会话不继承 A 的上下文 | ✅ | SELECT AVG(age) FROM users |
| 14 | B 会话标记无历史 | ✅ | used_history=False |
| 15 | SSE 首帧及时到达 | ✅ | TTFT=950ms |
| 16 | SSE 收到增量帧 | ✅ | 25 个 delta |
| 17 | final 帧带结构化 data | ✅ | 总耗时 1917ms |
