"""数据银行步骤执行器（step_runner）。

负责执行 BankOperation 资产并把结果 JSON 按 JSONPath 捕获进银行变量：
- db_query      外部 MySQL 只读查询（SELECT 闸门 + 超时 + 行数上限）
- http_request  接口请求（复用 mock 引擎 http_fns 的 SSRF 私网防护）

捕获结果统一注入模板上下文 ${vars.bank.<var>}；项目级手动变量在
${vars.project.<name>}（见 build_default_context 的 vars 参数）。

MVP 说明：
- 外部 MySQL 连接每次即建即用（aiomysql.connect），不做长驻连接池；
  连接池注册表（每数据源独立池、总量上限）按规划 R2 数据源主体交付时升级。
- http_request 用同步 httpx 包在 asyncio.to_thread 里执行，不阻塞事件循环；
  与 http_fns 的同步姿态一致。
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx
from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathLexerError, JsonPathParserError

from app.errors import AppError, ErrorCode
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.services.secret_box import decrypt_secret
from app.template.functions.http_fns import _normalize, _safe_url

# 请求参数绑定占位：:request.query.id / :request.headers.x-token /
# :request.body.user.id / :request.path / :request.method
_BIND_RE = re.compile(r":request\.([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_@-]+)*)")


def _resolve_bind_path(root: Any, dotted: str) -> Any:
    """按点号在 dict 里取值（缺失返回 None；list 不支持下标，保持简单）。"""
    cur = root
    for seg in dotted.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


def bind_sql_params(sql: str, ctx: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    """把 SQL 里的 :request.* 占位替换为 aiomysql 命名参数，返回 (sql, params)。

    ctx 形态：{"query": {...}, "headers": {...}（key 已小写）,
    "body": 解析后的 JSON 或 None, "path": str, "method": str}。
    缺失值直接 400（fail fast，避免静默查错数据）；值原样透传由驱动转义。
    """
    params: dict[str, Any] = {}
    counter = [0]

    def _sub(m: re.Match) -> str:
        dotted = m.group(1)
        head, _, rest = dotted.partition(".")
        if head == "query":
            actual = _resolve_bind_path((ctx or {}).get("query") or {}, rest)
        elif head == "headers":
            actual = _resolve_bind_path((ctx or {}).get("headers") or {}, rest.lower())
        elif head == "body":
            actual = _resolve_bind_path((ctx or {}).get("body"), rest) if rest else (ctx or {}).get("body")
        elif head in ("path", "method") and not rest:
            actual = (ctx or {}).get(head)
        else:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"不支持的绑定占位 :request.{dotted}（仅支持 query/headers/body/path/method）",
            )
        if actual is None or isinstance(actual, (dict, list)):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"绑定参数 :request.{dotted} 缺失或非标量，无法注入 SQL",
            )
        key = f"rb{counter[0]}"
        counter[0] += 1
        params[key] = actual
        return f"%({key})s"

    try:
        return _BIND_RE.sub(_sub, sql), params
    except AppError:
        raise

logger = logging.getLogger(__name__)

# 只读闸门：SQL 必须以 SELECT 开头，且禁止出现写关键字（防注释夹带）
_SQL_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL)\b",
    # REPLACE 单列：写语句形态是 REPLACE INTO，字符串函数 REPLACE() 放行
    re.IGNORECASE,
)
_SQL_REPLACE_INTO_RE = re.compile(r"\bREPLACE\s+INTO\b", re.IGNORECASE)
_SQL_LOCK_RE = re.compile(r"\bLOCK\s+IN\s+SHARE\s+MODE\b", re.IGNORECASE)
# MySQL 写文件/版本注释夹带写语句（如 /*!50000 DROP ...*/）——整体拒绝
_SQL_OUTFILE_RE = re.compile(r"INTO\s+(OUTFILE|DUMPFILE)", re.IGNORECASE)
_SQL_VERSION_COMMENT_RE = re.compile(r"/\*!")
_SQL_LOAD_FILE_RE = re.compile(r"\bLOAD_FILE\s*\(", re.IGNORECASE)


def _strip_strings_and_comments(sql: str) -> str:
    """剔除字符串字面量与注释，返回用于关键字检查的骨架。

    目的：
    - 字符串里的分号/关键字不再误伤（如 WHERE name = 'a;b'、SELECT `drop`）
    - 注释内容整体从骨架移除（MySQL 语义下注释不执行），仅当注释伪装失败
      （如 -- 后无空白被当作减负号）时攻击段才暴露在骨架被后续检查拦截
    """
    out: list[str] = []
    i, n = 0, len(sql)
    in_str: str | None = None
    while i < n:
        ch = sql[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            out.append(" ")
            i += 1
            continue
        if sql.startswith("--", i):
            # MySQL 语义：-- 必须后跟 ASCII 空白/控制符/行尾才是注释；
            # SELECT 1--2 是 1-(-2)，无条件剥离会让攻击段逃过检查。
            # 注意不能用 Python isspace（NBSP/U+0085 等在 MySQL 不是注释分隔）
            nxt = sql[i + 2] if i + 2 < n else ""
            if nxt == "" or nxt in " \t\n\r\v\f":
                j = sql.find("\n", i)
                i = n if j < 0 else j
                out.append(" ")
                continue
        if sql.startswith("#", i):
            # # 行注释（MySQL 方言）
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _reject(reason: str) -> None:
    """闸门拒绝统一出口：先落日志（安全审计/生产排障），再抛 400。"""
    logger.warning("只读 SQL 闸门拒绝：%s", reason)
    raise AppError(ErrorCode.BAD_REQUEST, reason)


def validate_readonly_sql(sql: str) -> str:
    """只读 SQL 校验：只允许单条 SELECT。合法返回 strip 后的 SQL。

    对抗场景（2026-08-30 评审实测）：INTO OUTFILE/DUMPFILE 写文件、
    /*!50000 DROP ...*/ 版本注释夹带写语句、字符串/注释夹带关键字。

    P0-2：闸门先剥离 :request.* 绑定占位再做关键字检查——占位名
    （如 :request.query.delete）只是参数名，不是 SQL 写操作。
    绑定值走驱动转义（cur.execute(sql, params)），永不拼进 SQL 文本。
    """
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise AppError(ErrorCode.BAD_REQUEST, "SQL 不能为空")
    # 先把 :request.* 占位替换成中性哨兵再检查，避免占位名含写关键字被误杀
    gate_sql = _BIND_RE.sub("?", cleaned)
    # 版本注释 /*!...*/ 是 MySQL 特有的"注释内可执行"语法，整体拒绝
    # （检查跑在剥离后的 skeleton 上：注释拆词如 INTO/**/OUTFILE 中的 /**/
    #   会被剥离为空格，skeleton 中 OUTFILE 前的注释消失，从而被 OUTFILE
    #   检查拦住；字符串字面量里的无害字样也不会误伤）
    skeleton = _strip_strings_and_comments(gate_sql)
    # 版本注释 /*!...*/ 是 MySQL 特有的"注释内可执行"语法，整体拒绝
    if _SQL_VERSION_COMMENT_RE.search(cleaned):
        _reject("SQL 不允许包含 /*! 版本注释（可执行注释）")
    # 词边界检查跑在剥离后的 skeleton 上：注释拆词（INTO/**/OUTFILE）与
    # 变体（\t 等）被拦截，且不误伤含 outfile 字样的合法标识符
    if _SQL_OUTFILE_RE.search(skeleton) or _SQL_LOAD_FILE_RE.search(skeleton) or _SQL_LOCK_RE.search(skeleton):
        _reject(
            "SQL 不允许 INTO OUTFILE/DUMPFILE、LOAD_FILE 或锁定读（禁止读写服务器文件/锁表）"
        )
    if not skeleton.lstrip().upper().startswith(("SELECT", "WITH")):
        _reject(
            "数据银行查询操作仅允许 SELECT 只读语句（写操作将在后续版本受控开放）"
        )
    if _SQL_FORBIDDEN_RE.search(skeleton) or _SQL_REPLACE_INTO_RE.search(skeleton):
        _reject("SQL 中包含被禁止的写操作关键字")
    if ";" in skeleton:
        _reject("SQL 不允许包含分号（不支持多语句）")
    return cleaned


def capture_values(result_json: Any, capture_rules: list[dict] | None) -> dict[str, Any]:
    """按 capture_rules 用 JSONPath 从结果 JSON 提取变量值。

    规则形如 {"var": "token", "path": "$.data.token"}：
    - 命中 0 个 → 变量值为 None（不报错，模板侧可见 null 便于排查）
    - 命中 1 个 → 取该值（保持原生类型）
    - 命中多个（如 $..[*].name）→ 返回值列表
    - path 非法 → 抛 BAD_REQUEST（配置错误应尽早暴露，试运行/执行期都会走到）
    """
    bank: dict[str, Any] = {}
    if not capture_rules:
        return bank
    for rule in capture_rules:
        if not isinstance(rule, dict):
            raise AppError(ErrorCode.BAD_REQUEST, "capture_rules 元素必须是对象")
        var = rule.get("var")
        path = rule.get("path")
        if not var or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", str(var)):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"capture_rules 的 var 必须是合法变量名，收到 {var!r}",
            )
        if not path:
            raise AppError(
                ErrorCode.BAD_REQUEST, f"capture_rules[{var}] 缺少 JSONPath path"
            )
        try:
            expr = jsonpath_parse(str(path))
        except (JsonPathLexerError, JsonPathParserError) as e:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"capture_rules[{var}] 的 JSONPath 非法：{path}（{e}）",
            )
        matches = expr.find(result_json) if result_json is not None else []
        values = [m.value for m in matches]
        if not values:
            bank[str(var)] = None
        elif len(values) == 1:
            bank[str(var)] = values[0]
        else:
            bank[str(var)] = values
    return bank


async def run_db_query(
    datasource: DataSource, sql: str, timeout_ms: int, max_rows: int,
    binds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在指定数据源上执行只读查询，返回 {"rows": [...], "row_count": n}。

    binds 不为空时做 :request.* 参数绑定（驱动层转义，防注入）；
    闸门校验时占位已先剥离，占位名不影响闸门判定。
    """
    import aiomysql

    clean_sql = validate_readonly_sql(sql)
    if binds:
        clean_sql, bind_params = bind_sql_params(clean_sql, binds)
    else:
        bind_params = {}
    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    target = f"datasource={datasource.id}({datasource.host}:{datasource.port}/{datasource.database_name})"
    try:
        conn = await asyncio.wait_for(
            aiomysql.connect(
                host=datasource.host,
                port=int(datasource.port or 3306),
                user=datasource.username,
                password=decrypt_secret(datasource.password_enc),
                db=datasource.database_name,
                connect_timeout=int(timeout_s),
            ),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        logger.warning("数据源连接超时（%ss）：%s", timeout_s, target)
        raise AppError(
            ErrorCode.BAD_REQUEST, f"连接数据源超时（{timeout_s}s）"
        )
    except Exception as e:  # noqa: BLE001 —— 连接错误转 400 带原因
        # 密文无效（加密密钥变更）也在这里暴露：单列日志便于与普通连接失败区分
        logger.warning(
            "数据源连接失败：%s err=%s: %s", target, type(e).__name__, e
        )
        raise AppError(
            ErrorCode.BAD_REQUEST, f"数据源连接失败：{type(e).__name__}: {e}"
        )
    try:
        cur = await asyncio.wait_for(conn.cursor(), timeout=timeout_s)
        if bind_params:
            await asyncio.wait_for(cur.execute(clean_sql, bind_params), timeout=timeout_s)
        else:
            await asyncio.wait_for(cur.execute(clean_sql), timeout=timeout_s)
        rows_raw = await asyncio.wait_for(cur.fetchmany(max_rows or 100), timeout=timeout_s)
        columns = [c[0] for c in cur.description or []]
        rows = [dict(zip(columns, row)) for row in rows_raw]
        return {"rows": rows, "row_count": len(rows)}
    except asyncio.TimeoutError:
        logger.warning(
            "数据源查询超时（%ss）：%s sql=%.200s", timeout_s, target, clean_sql
        )
        raise AppError(
            ErrorCode.BAD_REQUEST, f"查询超时（{timeout_s}s），请优化 SQL 或调大 timeout_ms"
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源查询执行失败：%s sql=%.200s err=%s: %s",
            target, clean_sql, type(e).__name__, e,
        )
        raise AppError(ErrorCode.BAD_REQUEST, f"查询执行失败：{type(e).__name__}: {e}")
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _normalize_headers(raw: Any) -> dict[str, str] | None:
    """把 http_headers 归一成 httpx 可接受的 {str: str}。

    JSON 列里的值可能是 int/bool/嵌套结构（历史数据/手改库），直接透传
    会在 httpx 内部炸 TypeError 逃成 500；这里统一转字符串并丢弃非平铺值。
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "http_headers 必须是对象（{\"头名\": \"值\"}）",
        )
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(v, (str, int, float, bool)):
            out[str(k)] = str(v)
        # 嵌套结构/None 值直接丢弃：宁可少一个头，不能 500
    return out or None


def _http_request_sync(op: BankOperation, timeout_s: float) -> dict[str, Any]:
    """同步 HTTP 执行体（跑在 to_thread 里）。"""
    url = op.http_url or ""
    if not _safe_url(url):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "http_url 不合法或指向私网地址（复用 mock 引擎 SSRF 防护）",
        )
    method = (op.http_method or "GET").upper()
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as client:
            resp = client.request(
                method=method,
                url=url,
                headers=_normalize_headers(op.http_headers),
                content=op.http_body if method not in ("GET", "HEAD") else None,
            )
    except AppError:
        raise
    except httpx.HTTPError as e:
        logger.warning(
            "银行操作 HTTP 请求失败：op=%s(id=%s) %s %s err=%s: %s",
            op.name, op.id, method, url, type(e).__name__, e,
        )
        raise AppError(
            ErrorCode.BAD_REQUEST, f"接口请求失败：{type(e).__name__}: {e}"
        )
    except Exception as e:  # noqa: BLE001 —— 未知异常转 400 + 完整堆栈进日志
        logger.exception(
            "银行操作 HTTP 请求未预期异常：op=%s(id=%s) %s %s",
            op.name, op.id, method, url,
        )
        raise AppError(
            ErrorCode.BAD_REQUEST, f"接口请求执行异常：{type(e).__name__}: {e}"
        )
    norm = _normalize(resp)
    # body 便于 JSONPath：合法 JSON 用对象，否则放原始文本
    body_json: Any = norm.get("json")
    if body_json is None:
        body_json = norm.get("text")
    return {
        "status": norm.get("status"),
        "headers": norm.get("headers"),
        "body": body_json,
    }


async def run_http_request(op: BankOperation) -> dict[str, Any]:
    """执行数据银行的接口请求操作，返回 {status, headers, body}。"""
    timeout_s = max(0.1, min(op.timeout_ms or 5000, 30_000) / 1000)
    return await asyncio.to_thread(_http_request_sync, op, timeout_s)


async def execute_operation(
    op: BankOperation, datasource: DataSource | None,
    binds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行单个银行操作，返回可供 JSONPath 捕获的结果 JSON。"""
    if op.op_type == "db_query":
        if datasource is None:
            raise AppError(
                ErrorCode.BAD_REQUEST, f"操作 {op.name!r} 引用的数据源不存在"
            )
        return await run_db_query(
            datasource, op.sql_text or "", op.timeout_ms, op.max_rows, binds
        )
    if op.op_type == "http_request":
        return await run_http_request(op)
    raise AppError(ErrorCode.BAD_REQUEST, f"未知操作类型 {op.op_type!r}")


async def execute_pre_steps(
    ops: list[tuple[BankOperation, DataSource | None]],
    steps: list[dict] | None = None,
    binds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按序执行 example.pre_steps 引用的银行操作，返回银行变量 dict。

    ops 的顺序即执行顺序；每个操作的结果按其 capture_rules 提取并合并进
    同一个 ${vars.bank.*} 命名空间（同名变量后执行的覆盖先执行的）。

    REQ-048 降级：steps[i] 可带 {"required": false, "fallback": {var: 值}}；
    可选步骤失败时记日志、用 fallback 变量继续；默认 required=true 保持旧语义。
    """
    bank: dict[str, Any] = {}
    for i, (op, ds) in enumerate(ops):
        cfg = steps[i] if steps and i < len(steps) and isinstance(steps[i], dict) else {}
        try:
            result = await execute_operation(op, ds, binds)
        except AppError as e:
            if cfg.get("required", True):
                # REQ-020：必填步骤失败带上操作名，调用方一眼定位
                raise AppError(e.code_enum, f"前置步骤#{i + 1}「{op.name}」失败：{e.message}")
            logging.getLogger(__name__).warning(
                "前置步骤 %r 执行失败已跳过（optional）：%s: %s",
                op.name, type(e).__name__, e)
            fb = cfg.get("fallback") or {}
            if isinstance(fb, dict):
                bank.update(fb)
            continue
        except Exception as e:
            if cfg.get("required", True):
                raise
            logging.getLogger(__name__).warning(
                "前置步骤 %r 执行失败已跳过（optional）：%s: %s",
                op.name, type(e).__name__, e)
            fb = cfg.get("fallback") or {}
            if isinstance(fb, dict):
                bank.update(fb)
            continue
        bank.update(capture_values(result, op.capture_rules))
    return bank
