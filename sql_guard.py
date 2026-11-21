"""SQL 安全校验层（基于 sqlglot AST）。

替代旧版 `sql.upper().startswith("SELECT")` + 关键字黑名单的做法：
旧方案有两个致命缺陷——
1. 绕过太容易：`WITH t AS (DELETE ...)`、`/*x*/DELETE`、`SELECT ... ; DROP ...` 全能过；
2. 误杀太蠢：字段里带 "update_time" 就会被 "UPDATE" 关键字命中。

新方案把 SQL 解析成 AST，只做两件确定性的事：
- 节点层面：根节点必须是查询类，且全树不允许出现 DDL/DML 节点；
- 数据层面：所有 Table 节点必须在白名单内。

校验通过后返回**重新渲染的规范化 SQL**给数据库执行，而不是模型原文，
这样注释、大小写、引号、多余分号之类的花招在执行前就被抹平了。
"""

from __future__ import annotations

import logging
from typing import Iterable

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

log = logging.getLogger("nl2sql.guard")

DEFAULT_DIALECT = "sqlite"

# 大模型拒答哨兵值：模型无法用现有表回答时，应当只输出这个标记
INVALID_QUERY = "INVALID_QUERY"

# 允许作为整条语句根节点的类型（查询类）
_ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Subquery, exp.Paren)


def _collect_nodes(*names: str) -> tuple[type[exp.Expression], ...]:
    """按类名收集节点类型，缺类自动跳过，避免 sqlglot 版本升级时 import 崩掉。"""
    found = []
    for name in names:
        node = getattr(exp, name, None)
        if isinstance(node, type) and issubclass(node, exp.Expression):
            found.append(node)
        else:
            log.debug("当前 sqlglot 版本不存在节点类型 exp.%s，已跳过", name)
    return tuple(found)


# 全树任意位置出现即拒绝：写操作、DDL、事务/会话控制、外部文件与库操作
_FORBIDDEN_NODES = _collect_nodes(
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter",
    "TruncateTable", "Into", "Command", "Pragma", "Attach", "Detach",
    "Grant", "Use", "Transaction", "Commit", "Rollback", "Set",
    "Copy", "LoadData", "Export", "Lock",
)

# 危险函数（SQLite 的文件读写 / 扩展加载，MySQL-PG 的落盘与大文件读取）
_FORBIDDEN_FUNCTIONS = frozenset({
    "load_extension", "readfile", "writefile", "edit", "fts3_tokenizer",
    "system", "shell", "lo_import", "lo_export", "pg_read_file",
    "pg_read_binary_file", "openrowset", "xp_cmdshell",
})


# ==================== 异常体系：区分"用户该看什么"和"日志该记什么" ====================
class SQLGuardError(Exception):
    """校验失败基类。

    - `detail`：只进日志，给运维/开发定位问题；
    - `user_message`：直接回给前端，人话、不含原始 SQL；
    - `code`：给前端做分支判断的稳定错误码。
    """

    code = "SQL_REJECTED"
    user_message = "抱歉，这个问题暂时无法转换成安全的查询，请换个问法或补充更具体的条件。"

    def __init__(self, detail: str = ""):
        super().__init__(detail or self.user_message)
        self.detail = detail

    def __str__(self) -> str:
        return f"[{self.code}] {self.detail or self.user_message}"


class EmptyQueryError(SQLGuardError):
    code = "EMPTY_QUERY"
    user_message = "抱歉，这次没能理解你的问题，可以先说说想看哪张表里的什么数据。"


class LLMRefusalError(SQLGuardError):
    code = "LLM_REFUSED"
    user_message = "这个问题用现有的数据表回答不了，换个问法试试？"

    def __init__(self, detail: str = "", reason: str = ""):
        super().__init__(detail)
        self.reason = reason
        if reason:
            self.user_message = f"这个问题用现有的数据表回答不了：{reason}"


class LLMServiceError(SQLGuardError):
    code = "LLM_UNAVAILABLE"
    user_message = "查询服务暂时不可用，请稍后重试。"


class SQLParseError(SQLGuardError):
    code = "SQL_UNPARSEABLE"
    user_message = "抱歉，我没能把这个问题的查询条件解析成合法查询，麻烦换个说法或补充更多条件。"


class MultipleStatementsError(SQLGuardError):
    code = "MULTI_STATEMENT"
    user_message = "抱歉，一次只能回答一个查询，请把问题拆开再问。"


class NonSelectStatementError(SQLGuardError):
    code = "NOT_SELECT"
    user_message = "只能执行数据查询操作，这个问题涉及的是其他类型的数据库动作。"


class TableNotAllowedError(SQLGuardError):
    code = "TABLE_NOT_ALLOWED"
    user_message = "这个问题涉及的数据表不在可查询范围内，可以先确认一下相关数据是否存在。"


class UnsafeFunctionError(SQLGuardError):
    code = "UNSAFE_FUNCTION"
    user_message = "抱歉，这个查询里包含不被允许的函数调用。"


# ==================== 文本清洗（纯字符串处理，不再用正则） ====================
_FENCE_LANGS = ("sql", "sqlite", "mysql", "postgresql", "postgres", "text")


def strip_code_fence(text: str) -> str:
    """去掉模型爱加的 ``` 包裹，纯字符串切片实现，不依赖正则。"""
    s = (text or "").strip()
    if not s:
        return ""

    if s.startswith("```"):
        s = s[3:]
        # ```sql\nSELECT ...  这种带语言标记的，掐掉第一行的语言名
        newline = s.find("\n")
        if newline != -1:
            head = s[:newline].strip().lower()
            if head in _FENCE_LANGS or not head:
                s = s[newline + 1:]
        else:
            head = s.strip().split(" ", 1)[0].strip().lower()
            if head in _FENCE_LANGS:
                s = s.strip()[len(head):]

    if s.rstrip().endswith("```"):
        s = s.rstrip()[:-3]

    return s.strip()


def is_refusal(text: str) -> bool:
    """判断模型是不是在拒答（输出 INVALID_QUERY）。"""
    head = (text or "").strip().upper()
    return head == INVALID_QUERY or head.startswith(INVALID_QUERY + ":") or head.startswith(INVALID_QUERY + "：")


def _refusal_reason(text: str) -> str:
    """从 `INVALID_QUERY: 用户表里没有邮箱字段` 里取出后面那句人话。"""
    raw = (text or "").strip()
    for sep in (":", "："):
        if sep in raw:
            return raw.split(sep, 1)[1].strip().strip("。 ")
    return ""


# ==================== 核心校验 ====================
def _assert_only_select_nodes(root: exp.Expression) -> None:
    """遍历整棵树：任意位置出现写操作/DDL 节点，直接拒绝。"""
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise NonSelectStatementError(f"检测到非查询节点 exp.{type(node).__name__}（keyword={node.key}）")

        if isinstance(node, exp.Anonymous):
            func_name = (node.name or "").lower()
        elif isinstance(node, exp.Func):
            func_name = (node.sql_name() or "").lower()
        else:
            continue

        if func_name in _FORBIDDEN_FUNCTIONS:
            raise UnsafeFunctionError(f"检测到危险函数调用 {func_name}")


def _assert_tables_allowed(root: exp.Expression, allowed: frozenset[str]) -> None:
    """所有真实表引用必须在白名单内；CTE 别名不算表访问。"""
    cte_names = {
        cte.alias_or_name.lower()
        for cte in root.find_all(exp.CTE)
        if cte.alias_or_name
    }

    for table in root.find_all(exp.Table):
        name = (table.name or "").lower()
        if not name:
            raise TableNotAllowedError(f"存在无法识别的表引用: {table.sql()[:120]}")

        # 禁止 main.users / other_db.users 这种跨 schema 访问，防止绕过白名单
        if table.db or table.catalog:
            raise TableNotAllowedError(f"禁止跨库访问: {table.sql()[:120]}")

        if name in cte_names:
            continue

        if name not in allowed:
            raise TableNotAllowedError(
                f"访问了白名单之外的表 [{name}]，仅允许 {sorted(allowed)}"
            )


def validate_sql(sql: str, allowed_tables: Iterable[str], dialect: str = DEFAULT_DIALECT) -> str:
    """校验 SQL，返回可安全执行的规范化 SQL；任何不合规都抛 SQLGuardError 子类。

    Args:
        sql: 大模型原始输出（可带 ``` 包裹）。
        allowed_tables: 表白名单，大小写不敏感。
        dialect: sqlglot 方言，SQLite 场景填 "sqlite"。

    Raises:
        SQLGuardError: 及其子类，调用方按 e.code / e.user_message 处理即可。
    """
    text = strip_code_fence(sql)
    if not text:
        raise EmptyQueryError("模型返回空内容")

    if is_refusal(text):
        raise LLMRefusalError(f"模型拒答: {text[:200]}", reason=_refusal_reason(text))

    allowed = frozenset(t.strip().lower() for t in allowed_tables if t and t.strip())
    if not allowed:
        raise SQLGuardError("表白名单为空，拒绝执行任何查询")

    # 1) 解析成 AST
    try:
        statements = [stmt for stmt in sqlglot.parse(text, read=dialect) if stmt is not None]
    except (ParseError, TokenError) as exc:
        raise SQLParseError(f"{type(exc).__name__}: {exc}") from exc

    if not statements:
        raise SQLParseError("解析结果为空（语法不完整）")

    # 2) 栈式攻击：`SELECT 1; DROP TABLE users` 会被解析成两条语句
    if len(statements) > 1:
        kinds = [type(s).__name__ for s in statements]
        raise MultipleStatementsError(f"解析出 {len(statements)} 条语句: {kinds}")

    root = statements[0]

    # 3) 模型把自然语言/半截语句直接吐出来时，根节点会是个裸 Column/字面量
    if isinstance(root, (exp.Column, exp.Literal, exp.Var, exp.Identifier)):
        raise SQLParseError(f"输出不像 SQL（根节点 exp.{type(root).__name__}）: {text[:120]}")

    # 4) 根节点必须是查询
    if not isinstance(root, _ALLOWED_ROOTS):
        raise NonSelectStatementError(f"根节点为 exp.{type(root).__name__}，不是 SELECT 查询")

    if isinstance(root, exp.Select) and not root.expressions:
        raise SQLParseError(f"SELECT 后没有查询字段: {text[:120]}")

    # 5) 全树不允许出现写操作 / DDL / 危险函数
    _assert_only_select_nodes(root)

    # 6) 表白名单
    _assert_tables_allowed(root, allowed)

    # 7) 用重新渲染的 SQL 去执行，模型原文一律不落地
    normalized = root.sql(dialect=dialect)
    if not normalized.strip():
        raise SQLParseError("规范化后 SQL 为空")
    return normalized
