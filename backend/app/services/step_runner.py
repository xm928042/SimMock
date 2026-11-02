"""数据银行步骤执行器（step_runner）。

负责执行 BankOperation 资产并把结果 JSON 按 JSONPath 捕获进银行变量：
- db_query      外部 MySQL 只读查询（SELECT 闸门 + 超时 + 行数上限）
- http_request  接口请求（复用 mock 引擎 http_fns 的 SSRF 私网防护）

捕获结果统一注入模板上下文 ${vars.global.<var>}；全局手动变量同属
${vars.global.<name>}（见 build_default_context 的 vars 参数）。

数据库多类型支持（任务 B）：
- mysql     经 aiomysql 即建即用（现状不动；R2 再升级连接池）
- postgres  经 asyncpg 即建即用（与 mysql 同姿态）
- sqlite    经 aiosqlite 直连本地文件/:memory:（免外部服务，方便测试）
- http_request 用同步 httpx 包在 asyncio.to_thread 里执行，不阻塞事件循环；
  与 http_fns 的同步姿态一致。

出站守门（0037 之后必需）：前后置步骤挂在公开 mock 端点上，匿名流量会触发
成员配置的数据源连接，所以 db_query / db_write 在建连前统一过一道私网与
sqlite 路径守门（见 outbound_guard）；http_request 走的是 http_fns 那道门。
两套门各有各的开关与名单（db_allow_private/db_allowlist vs
http_allow_private/http_allowlist），刻意不合并——语义不同，混用会让存量
自托管部署的库地址挂在"HTTP 回调白名单"名下，运维反直觉。
"""

from __future__ import annotations

from datetime import datetime

import asyncio
from functools import lru_cache
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any, Literal, NamedTuple

import httpx
from jsonpath_ng import parse as jsonpath_parse


from jsonpath_ng.exceptions import JsonPathLexerError, JsonPathParserError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import (
    AppError,
    ErrorCode,
    app_error_from_value_error,
)
from app.log_safe import log_safe
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.services.http_body import HttpBodyPlan, apply_body_kwargs, build_http_body_plan
from app.services.regex_guard import (
    MAX_PATTERN_LEN,
    MAX_VALUE_LEN,
    RegexRejected,
    ensure_compilable_regex,
)
from app.services.json_canonical import CanonicalTextError, canonical_text
from app.services import off_loop
from app.services.regex_isolated import request_budget
from app.services.regex_isolated import account_capture_skipped
from app.services.regex_isolated import capture_skipped_count
from app.services.regex_isolated import account_request_work
from app.schemas.bank import MAX_CAPTURE_RULES
from app.services.secret_box import decrypt_secret
from app.services.outbound_guard import (
    OutboundBlocked,
    assert_host_allowed,
    assert_sqlite_path_allowed,
    get_db_allowlist,
    get_sqlite_data_dir,
    is_db_private_allowed,
)
from app.template.functions.http_fns import _normalize, _safe_url, private_pin_allowed
from app.utils.datetimes import to_local_text
from app.utils.redact import redact_url

@lru_cache(maxsize=512)
def _cached_jsonpath_parse(expr: str):
    """JSONPath 解析缓存（第 39 轮 P1-2）。

    `jsonpath_ng.parse` 每次都要跑 PLY 建表，实测 ~2.2ms/条；capture 规则
    每条都重新解析，预算耗尽后仍线性增长（20k 规则实测 50.9s）。解析结果
    是只读表达式对象，可安全复用。
    """
    return jsonpath_parse(expr)

# 数据源类型白名单（任务 B：mysql 现状不动；postgres→asyncpg；sqlite→aiosqlite；
# redis→redis-py，只读命令白名单，见 _REDIS_READONLY_CMDS）
SUPPORTED_DB_TYPES: tuple[str, str, str, str] = ("mysql", "postgres", "sqlite", "redis")
# 建源时按类型填充的默认端口；sqlite 是本地文件/内存，无端口（None）
DEFAULT_PORTS: dict[str, int | None] = {"mysql": 3306, "postgres": 5432, "sqlite": None, "redis": 6379}

# 步骤级超时：每个前后置步骤各自计时，不再有"整段预算"这层概念。
# 默认 10s，按步可调；上限 30s 与驱动侧既有 clamp 一致（run_*_query/write
# 内部都按 30s 封顶，这里先夹一次让日志/错误文案显示的就是实际生效值）。
STEP_TIMEOUT_DEFAULT_MS = 10_000
STEP_TIMEOUT_MIN_MS = 100
STEP_TIMEOUT_MAX_MS = 30_000

# MySQL 会话 sql_mode —— 平台**主动 pin**，不许继承服务器全局（见下方长注释）。
# 值 = MySQL 8.0 默认那一套，**去掉** NO_BACKSLASH_ESCAPES 与 ANSI_QUOTES。
# 名字叫 PIN 是因为它表达的是"平台按哪套词法解析"这个声明，而不是"偏好"。
_MYSQL_SQL_MODE_PIN = (
    "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,"
    "ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION"
)


def _mysql_init_command() -> str:
    """建连时立刻执行的 SET SESSION 语句：把会话 sql_mode 钉到 _MYSQL_SQL_MODE_PIN。

    为什么必须用 init_command 而不是 aiomysql.connect(sql_mode=...)：后者由
    PyMySQL 拼成 `SET sql_mode=A,B` —— **值不带引号**，多值直接 1064
    （`ProgrammingError`）。init_command 走的是普通语句通道，引号能正确带过去。

    为什么必须 pin（纵深防御，不是洁癖）：`_lex_sql` 对 mysql 口径假设"反斜杠是
    字符串内的转义符"，而 `NO_BACKSLASH_ESCAPES` 会在**同一方言内部**把这个假设反转，
    于是扫描器的字面量跨度 ⊋ 驱动跨度（见 _lex_sql 里那段注释）——`;` 被藏进
    "字符串"，闸门放行，MySQL 却在那个 `;` 处切成两条语句。真实可利用形态实测
    （13307 容器 + NO_BACKSLASH_ESCAPES，见 tests/test_step_mysql_sql_mode.py）：

        SELECT id FROM t WHERE 1=1 AND 'a\\'='a\\'; DROP TABLE t; -- '
        UPDATE t SET id=id WHERE 'a\\'='a\\'; DELETE FROM t; -- '

    两条都真落盘（DDL 隐式提交 / 写路径显式 commit）。修法不是"改扫描器"——扫描器
    无从知道对面会话配了什么——而是**让假设由构造成立**：自己声明按哪套词法解析，
    服务器就必须按那套解析。

    ANSI_QUOTES 一并去掉，尽管实测它不构成绕过（它改的是 `"` 的含义，不改 `;` 何时
    可见，字面量跨度不变，仍在安全侧）。pin 的语义就是"声明平台按哪套词法解析"，
    留一个用不上的 flag 在里面等于声明了又没声明。

    **fail-closed**：init_command 执行失败时 aiomysql.connect 直接抛（13307 上实测：
    值不认 → OperationalError 1231；语句坏 → ProgrammingError 1064），由两个建连
    点外层既有的 `except Exception → _masked_db_error()` 接住，转成脱敏 400。
    所以"pin 不了就算了照跑"在实现上不存在——它只会变成"这次数据源步骤失败"。
    """
    return f"SET SESSION sql_mode='{_MYSQL_SQL_MODE_PIN}'"


def resolve_step_timeout_ms(raw: Any) -> int:
    """把步骤配置里的 timeout_ms 归一到 [100, 30000]，非法/缺省 → 默认 10s。

    存量步骤（0037 之后、但没写过 timeout_ms 的）走缺省分支，执行语义
    与之前一致（原先用 op.timeout_ms，现改为步骤默认 10s；见规格"单步
    默认 10s"）。非整数/None/负数一律回落默认，不抛错——步骤超时是保护
    参数，不该让脏数据把整个 mock 请求打成 500 之外的形状。

    接受类型与 schemas.ApiStepIn 的入参校验同口径：int（不含 bool）与
    整值 float（如 JSON 里的 1000.0）；字符串、bool、非整浮点都算脏值。
    """
    if isinstance(raw, bool):
        return STEP_TIMEOUT_DEFAULT_MS
    if isinstance(raw, float):
        if not raw.is_integer():
            return STEP_TIMEOUT_DEFAULT_MS
        raw = int(raw)
    if not isinstance(raw, int):
        return STEP_TIMEOUT_DEFAULT_MS
    return max(STEP_TIMEOUT_MIN_MS, min(raw, STEP_TIMEOUT_MAX_MS))


def _step_required(cfg: dict) -> bool:
    """步骤是否必填：缺省 / None / true → 必填；显式 false → 失败继续。

    兼容"required 存成 null"的老脏数据：按缺省处理（必填），不因 null
    变可选步骤（旧解析逻辑 cfg.get("required", True) 会把 null 判成假值）。
    """
    return cfg.get("required") is not False


# redis 只读命令白名单（写命令默认拒绝；EVAL/SCRIPT/MODULE 等一律不进）
_REDIS_READONLY_CMDS = frozenset({
    "GET", "MGET", "HGET", "HGETALL", "HMGET", "HEXISTS", "HLEN", "HKEYS", "HVALS",
    "LRANGE", "LLEN", "LINDEX", "SMEMBERS", "SISMEMBER", "SCARD",
    "ZRANGE", "ZREVRANGE", "ZCARD", "ZSCORE", "ZRANK", "ZREVRANK",
    "EXISTS", "TTL", "PTTL", "TYPE", "STRLEN", "GETRANGE", "KEYS",
    "SCAN", "HSCAN", "SSCAN", "ZSCAN",
})


def normalize_db_type(db_type: str | None) -> str:
    """归一化数据源类型：去空白转小写；空值回落 mysql（存量兼容）。

    未知类型直接 400 并带可用列表（调用方/建源接口共用此口径）。
    """
    t = (db_type or "mysql").strip().lower()
    if t not in SUPPORTED_DB_TYPES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"不支持的数据源类型 {db_type!r}，可用类型：{', '.join(SUPPORTED_DB_TYPES)}",
            key="errors.step.unsupportedDatasourceType",
            params={"p1": repr(db_type), "p2": str(', '.join(SUPPORTED_DB_TYPES))},
        )
    return t


# 请求参数绑定占位：:request.query.id / :request.headers.x-token /
# :request.body.user.id / :request.path / :request.method
# 后置步骤扩展（0037）：:response.status / :response.body.<path>，输入为
# 已渲染响应的状态码与 body（文本超 4KB 截断，调用方负责裁剪）。
# 上游响应引用（2026-10-21）：:upstream.api.<id>.body[.path] /
# :upstream.api.<id>.status / :upstream.example.<id>.body[.path]，输入为
# 上游快照（见 _resolve_upstream_bind 与 spec 2026-10-21 §2/§5）。
#
# 段名类为什么是"排除式"（2026-09-28 修，缺陷：静默损坏 SQL）：
# 原来是枚举式白名单（首段 [A-Za-z_]、后续段 [A-Za-z0-9_@-]），漏掉的字符一律
# 造成**部分匹配**——匹配成功但只覆盖了占位符的一部分，尾巴留在 SQL 文本里
# 拼进下一条语句。
# 最致命的一例是 :request.path.用户ID（ctx.path=/u/42）→ 拼出
#   SQL='a=%(rb0)s.用户ID'  binds={'rb0': '/u/42'}
# 查询照跑、WHERE 被改成 a='/u/42.用户ID'，**不报任何错**：不是 500，是给错
# 结果（可能匹配错行或返回空集，用户什么都看不到）。非 ASCII 只是最容易触发的
# 形态，任何不在旧白名单里的字符都同样会造成部分匹配。
# 现在改成"除停止字符外一律吞进名字"：吞进去的名字会让 _sub/_sub_response 落到
# else 分支，拿到一条**点名完整占位符**的 400（fail closed），而不是 500 或
# 静默损坏。停止字符 = 全部空白（含 NBSP/全角空格）+ 全部 ASCII 标点，例外三
# 个：`.` 是段分隔符（同一段名里本来就有）、`-` 与 `@` 是合法名字字符
# （headers 里 x-token / x@token）。
# 空白与标点必停的理由：它们是 SQL 的词边界，吞下去会把 AND / 逗号 / 引号
# 一起吞进名字，正常的一行 SQL 就会被误判成不认识的占位符。
# 段名用 `*` 而不是 `+`：`:request.`（后面没名字）或 `:request.query.`（尾点
# 无段名）也要匹配上，才能落到 else 报 400，而不是把残缺尾巴留给驱动报错 500。
# 单个否定字符类、不嵌套量词：既没有回溯面，也让"绝不部分匹配"这条不变量
# 在构造上就成立（名字 = 到下一个停止字符为止的整段）。
# `-` 不停的代价（保留旧行为，未修）：pg 的 JSON 操作符 `->>` / `->` 紧跟占位符
# 时（`j=:request.body.j->>'k'`）会把尾随的 `-` 吞进段名，报 400 点名
# `:request.body.j-`；在 `->` 前加一个空格即可（实测 `j=:request.body.j ->>'k'`
# 正常绑成 `$1`）。这是**改动前就有的**行为（实测旧正则同样报
# `:request.query.n-`），修它要靠"哪个字符在段首/段中"这类上下文判定，与本次
# 的部分匹配根因无关，留在本轮之外。
# 反斜杠在原始字符串里写两个（\\）：只写一个会被当成 `]` 的转义，等于把反斜杠
# 从停止集里漏掉（第一版就是这么错的，被 tests 里独立抄的停止集当场抓到）。
_BIND_SEG_STOP_PUNCT = r"""!"#$%&'()*+,/:;<=>?[\]\\^`{|}~"""
_BIND_SEG = rf"[^\s{_BIND_SEG_STOP_PUNCT}]"
_BIND_RE = re.compile(rf":request\.({_BIND_SEG}*)")
_BIND_RESPONSE_RE = re.compile(rf":response\.({_BIND_SEG}*)")
# 上游响应占位（2026-10-21，spec §2）：
#   :upstream.api.<id>.body[.path] / :upstream.api.<id>.status
#   :upstream.example.<id>.body[.path] / :upstream.api.<id>.example_id 等元信息
# 段名类与 request/response 共用同一份（`.` 是路径分隔符，本来就在名字里）；
# id 段只认**字面量数字**（模板侧同样不支持动态 id，见
# services/upstream_snapshots.py 的扫描正则）。id 不是数字的形态由
# _resolve_upstream_bind 点名 400，不在这里收紧字符类——收紧会造成部分匹配
# （名字停在中途，尾巴留给驱动），那正是 2026-09-28 修掉的缺陷形态。
_UPSTREAM_RE = re.compile(rf":upstream\.({_BIND_SEG}*)")
# 三条正则的合并式（只用于闸门掩码：占位一律换成同一个哨兵，与顺序无关）。
# 单打正则形状的护栏（test_stop_set_and_class_shape_are_pinned）盯的是
# _BIND_RE / _BIND_RESPONSE_RE 本身，这里由它们的 pattern 拼出来，不另写一份。
# upstream 必须进来：占位名可能是响应体的任意 key（`:upstream.api.12.body.delete`），
# 不掩掉就会被写关键字闸门误杀；它同理也不能漏进 `;`/关键字骨架检查。
_BIND_ANY_RE = re.compile(
    rf"(?:{_BIND_RE.pattern})|(?:{_BIND_RESPONSE_RE.pattern})"
    rf"|(?:{_UPSTREAM_RE.pattern})",
)


def sql_bind_placeholders(sql: str) -> list[str]:
    """列出 SQL 里的绑定占位（`:request.x` / `:response.x` / `:upstream.x`），去重保序。

    给"手上没有可绑上下文"的调用方用（如行数预览）：占位没人绑时
    原样发给驱动只会换一个语焉不详的语法错误，调用方应当据此明确拒绝。

    上游响应占位（2026-10-21）也在这里列出：数据银行的试运行**永远**没有上游
    上下文，所以调用方（bank.py::_require_binds）要能看见它、并给出与
    ":request.* 缺 request_ctx" 不同的一句文案（见该函数的 docstring）。

    **字面量感知**（2026-09-28）：只在代码区段里找，与 bind_sql_params 的替换
    范围逐字一致。清单与替换口径一旦漂移，两种后果都不轻：多报 → 明明没有占位
    却被要求提供上下文；漏报 → 上下文没要，坏占位原样进驱动（500）。
    以前两边都是"对原文跑正则"，于是 `WHERE note = ':request.query.foo'`
    会被列为待绑——用户只是要查一个长得像占位符的字面量，却被迫提供上下文。

    方言：这里拿不到数据源类型，按 MySQL 口径（反斜杠当转义、`#` 当注释）。
    与 bind_sql_params 的分歧只在"`\\` 紧贴引号"的形态上（见 _lex_sql），那种
    SQL 在 sqlite/pg 下本来就被驱动判为语法错误；且执行期三道闸门都按真实方言
    fail closed，坏占位不会走到驱动。

    返回值带前导冒号，与作者写在 SQL 里的原文逐字一致——要拿去拼错误
    文案或日志时不必再补，读者也能直接拿去搜原文定位。

    段名可以是任意非空白非标点字符（见 _BIND_SEG_STOP_PUNCT），所以清单里
    会出现中文/emoji 段名（`:request.path.用户ID`）——这是**正确**的：
    截断成 `:request.path` 才是错的（行数预览会指向另一个占位符）。
    """
    sql = sql or ""
    lex = _lex_sql(sql)
    names: list[str] = []
    # 未闭合**不在这里拒**（2026-09-28 复审 M-4 复核确认可利用性为 0）：本函数
    # 的调用方后面都紧跟真闸门 —— bank.py 的 _require_binds 之后是
    # run_db_query / run_db_write（走 validate_*_sql → _gate_skeleton），
    # derive_count_sql 内部先过 validate_write_sql。更要紧的是**在这里抛会改掉
    # 既有契约**：本函数的调用方是"要不要问用户参数"的 UX 提示
    # （_require_binds），对未闭合的 SQL 给一句"需提供请求上下文"，比闸门随后
    # 给的"未闭合引号（第 N 行第 M 列）"更难排查。
    # "调用方后面必有真闸门"这个依赖由
    # test_placeholder_listing_survives_unterminated 钉住：它把
    # "清单不抛 + 未闭合的 SQL 随后必被闸门 400"作为可观测事实验一遍。
    for rx, prefix in (
        (_BIND_RE, "request"),
        (_BIND_RESPONSE_RE, "response"),
        (_UPSTREAM_RE, "upstream"),
    ):
        for m, whole in _iter_code_matches(rx, sql, lex):
            if not whole:
                # 名字粘进注释起始符（当前只可能是 --）：不是"代码区段里的占位"，
                # 不进清单。bind_sql_params 那一步会 400 点名它（fail closed）。
                continue
            name = f":{prefix}.{m.group(1)}"
            if name not in names:
                names.append(name)
    return names


def _resolve_bind_path(root: Any, dotted: str) -> Any:
    """按点号在 dict 里取值（缺失返回 None；list 不支持下标，保持简单）。"""
    cur = root
    for seg in dotted.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


# ---------------------------------------------------------------------------
# 上游响应占位（spec 2026-10-21 §2/§5）：:upstream.<kind>.<id>.<field>[.<path>]
# ---------------------------------------------------------------------------
# binds 形态（services/upstream_snapshots.py::load_snapshots 的产物）：
#   {"upstream": {"api": {12: {"status": 200, "body": {...}|"text",
#                              "api_id": 12, "example_id": 9,
#                              "snapshot_id": 5, "at": "..."}},
#                 "example": {9: {...}}}}
# id 段是 **int key**；这里同时兼容 str key（跨进程/JSON 往返后 key 会变 str，
# 调用方不必先归一，少一处"忘了转"就少一处静默 400）。
#
# 缺失/非标量一律 400 并**点名完整占位符**（fail closed）：静默注入 NULL 会让
# WHERE 变成 `IS NULL` 语义，查出错行比报错难查得多。文案给两条出路
# （先调用上游接口 / required:false + fallback 兜底），与 spec §2 一致。
_UPSTREAM_KINDS = ("api", "example")
# 快照里可直接取的元信息字段（都不是对象/数组，标量校验同 status/body 字段）。
_UPSTREAM_META_FIELDS = ("api_id", "example_id", "snapshot_id", "at")
# 路径解析的"缺失"哨兵：与"值为 null"区分开（null 走非标量文案，缺失走路径文案）。
_UPSTREAM_MISSING = object()
# id 段只认 ASCII 数字：`str.isdigit()` 会放行全角/上标（int() 随后炸成 500），
# `\d` 在 Python str 模式里也含 Unicode 数字，所以显式写 [0-9]。
_UPSTREAM_ID_RE = re.compile(r"[0-9]+")


def _upstream_kind_label(kind: str) -> str:
    return "该接口" if kind == "api" else "该模板"


def _upstream_missing_error(
    dotted: str, reason: str, hint: str = "请先调用该接口",
) -> AppError:
    """缺失类 400：点名完整占位符 + 两条可操作的出路。

    hint 区分"没快照"（先调上游接口）与"有快照但取不到这个字段"（检查字段名）
    ——后者再说"先调用该接口"等于把排查方向指错。
    """
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"上游响应 :upstream.{dotted} 不存在（{reason}），{hint}，"
        "或在步骤上设 required:false + fallback 兜底",
        key="errors.step.upstreamBindMissing",
        params={"p1": str(dotted), "p2": str(reason), "p3": str(hint)},
    )


def _upstream_unsupported_error(dotted: str, hint: str) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"不支持的绑定占位 :upstream.{dotted}（{hint}）",
        key="errors.step.badUpstreamBind",
        params={"p1": str(dotted), "p2": str(hint)},
    )


def _resolve_upstream_path(root: Any, dotted: str) -> Any:
    """按点号在响应体里取值；缺失返回 _UPSTREAM_MISSING（list 不支持下标）。"""
    cur = root
    for seg in dotted.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return _UPSTREAM_MISSING
        cur = cur[seg]
    return cur


def _resolve_upstream_bind(dotted: str, upstream: Any) -> Any:
    """解析 `:upstream.<kind>.<id>.<field>[.<path>]`，返回待绑定的值。

    结构错误/快照缺失/字段缺失都抛 AppError(400) 点名完整占位符；
    返回值可能是 None（快照里该字段显式为 null）或 dict/list（body 本身），
    由调用方按"非标量"统一拒——这里不替调用方决定文案。
    """
    parts = dotted.split(".")
    kind = parts[0]
    if kind not in _UPSTREAM_KINDS:
        raise _upstream_unsupported_error(
            dotted, "仅支持 :upstream.api.<id>.… 与 :upstream.example.<id>.…")
    if len(parts) < 2 or not parts[1]:
        raise _upstream_unsupported_error(
            dotted, "缺少 id，形如 :upstream.api.12.body.order_id")
    ident_seg = parts[1]
    if not _UPSTREAM_ID_RE.fullmatch(ident_seg):
        raise _upstream_unsupported_error(
            dotted, f"id 必须是数字，收到 {ident_seg!r}")
    ident = int(ident_seg)
    rest = parts[2:]
    if not rest or not rest[0]:
        raise _upstream_unsupported_error(
            dotted,
            "缺少字段，形如 :upstream.api.12.status 或 :upstream.api.12.body.字段名")
    field, path = rest[0], ".".join(rest[1:])

    bucket = upstream.get(kind) if isinstance(upstream, dict) else None
    snap: Any = None
    if isinstance(bucket, dict):
        snap = bucket.get(ident)
        if snap is None:
            snap = bucket.get(str(ident))
    if not isinstance(snap, dict):
        raise _upstream_missing_error(
            dotted, f"{_upstream_kind_label(kind)}最近 30 分钟内没有成功响应")

    if field == "status":
        if path:
            raise _upstream_unsupported_error(
                dotted, "status 是标量，后面不能再跟字段路径")
        value = snap.get("status")
        if value is None:
            raise _upstream_missing_error(
                dotted, "快照里没有状态码", "请检查上游响应内容")
        return value

    if field == "body":
        body = snap.get("body")
        if not path:
            # body 本身（可能是对象/数组）——交给调用方按非标量点名，文案统一
            return body
        if isinstance(body, str):
            raise _upstream_missing_error(
                dotted, "响应体不是 JSON 对象，无法按字段取值",
                "请检查上游接口的返回格式")
        value = _resolve_upstream_path(body, path)
        if value is _UPSTREAM_MISSING:
            raise _upstream_missing_error(
                dotted, "快照响应体里没有该字段", "请检查字段名是否写对")
        return value

    if field in _UPSTREAM_META_FIELDS:
        if path:
            raise _upstream_unsupported_error(
                dotted, f"{field} 是标量，后面不能再跟字段路径")
        value = snap.get(field)
        if value is None:
            raise _upstream_missing_error(
                dotted, f"快照里没有 {field}", "请检查上游响应内容")
        return value

    raise _upstream_unsupported_error(
        dotted,
        "仅支持 body[.字段路径] / status / api_id / example_id / snapshot_id / at",
    )


# 绑定占位替换不是"闸门"，但未闭合的拒绝走同一个出口（同一个 _reject + 同样的
# 审计日志格式），只把 gate 名标清楚，便于按日志区分是哪一层拒的。
_BIND_GATE = "SQL 绑定占位替换拒绝"


def bind_sql_params(
    sql: str, ctx: dict[str, Any] | None, db_type: str = "mysql",
) -> tuple[str, dict[str, Any] | list[Any]]:
    """把 SQL 里的 :request.* 占位替换为驱动命名/位置参数，返回 (sql, params)。

    ctx 形态：{"query": {...}, "headers": {...}（key 已小写）,
    "body": 解析后的 JSON 或 None, "path": str, "method": str}。
    缺失值直接 400（fail fast，避免静默查错数据）；值原样透传由驱动转义。

    **字面量感知**（2026-09-28，缺陷 B）：替换只在代码区段里发生，字符串字面量、
    反引号/双引号标识符、-- / # / /* */ 注释里的内容逐字不动。改之前是对**原文**
    做正则替换，于是 `WHERE note = ':request.query.foo'` 里的字面量被换成绑定值
    ——用户要查的字面量被静默篡改，且不报错。
    未闭合的引号/块注释同样 400（与两道闸门同一口径，见 _reject_unterminated）。

    方言占位（绑定仍走驱动转义，永不拼接进 SQL 文本）：
    - mysql    %(rb0)s 具名风格（aiomysql / PyMySQL paramstyle=pyformat）
    - sqlite   :rb0 具名风格（aiosqlite / sqlite3 paramstyle=named）
    - postgres $1/$2 位置风格（asyncpg 只认 $n；注意 asyncpg 不接受具名
      dict，只能按占位出现顺序传 list——params 在此返回 list）

    后置扩展（0037）：ctx 可带 "response": {"status": int,
    "body": 解析后对象/截断文本}，占位 :response.status /
    :response.body[.path]；缺失或非标量同样 400。

    上游响应引用（2026-10-21，spec §2）：ctx 可带 "upstream": {"api": {<id>:
    {...}}, "example": {<id>: {...}}}，占位 :upstream.api.<id>.body[.path] /
    :upstream.api.<id>.status / :upstream.example.<id>.body[.path]（另支持
    api_id / example_id / snapshot_id / at 元信息）。缺失、路径不存在、
    非标量一律 400 点名完整占位符；没有上游上下文时调用方应先给一句
    可操作的文案（见 bank.py::_require_binds），而不是把占位丢给驱动。
    """
    params: dict[str, Any] = {}
    pg_values: list[Any] = []
    counter = [0]
    dialect = normalize_db_type(db_type)

    def _emit(actual: Any) -> str:
        key = f"rb{counter[0]}"
        counter[0] += 1
        if dialect == "postgres":
            pg_values.append(actual)
            return f"${len(pg_values)}"
        params[key] = actual
        if dialect == "sqlite":
            return f":{key}"
        return f"%({key})s"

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
                key="errors.step.badRequestBind",
                params={"p1": str(dotted)},
            )
        if actual is None or isinstance(actual, (dict, list)):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"绑定参数 :request.{dotted} 缺失或非标量，无法注入 SQL",
                key="errors.step.requestBindInvalid",
                params={"p1": str(dotted)},
            )
        return _emit(actual)

    def _sub_response(m: re.Match) -> str:
        """后置响应占位：:response.status / :response.body[.path]。"""
        dotted = m.group(1)
        head, _, rest = dotted.partition(".")
        resp = (ctx or {}).get("response") or {}
        if head == "status" and not rest:
            actual = resp.get("status")
        elif head == "body":
            actual = _resolve_bind_path(resp.get("body"), rest) if rest else resp.get("body")
        else:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"不支持的绑定占位 :response.{dotted}（仅支持 status/body）",
                key="errors.step.badResponseBind",
                params={"p1": str(dotted)},
            )
        if actual is None or isinstance(actual, (dict, list)):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"绑定参数 :response.{dotted} 缺失或非标量，无法注入 SQL",
                key="errors.step.responseBindInvalid",
                params={"p1": str(dotted)},
            )
        return _emit(actual)

    def _sub_upstream(m: re.Match) -> str:
        """上游响应占位（2026-10-21）：:upstream.<kind>.<id>.body[.path] / .status。

        缺失/结构错误由 _resolve_upstream_bind 点名 400；这里只管"值能不能
        注入 SQL"这一层（None / dict / list 一律拒，与 request/response 同口径）。
        """
        dotted = m.group(1)
        actual = _resolve_upstream_bind(dotted, (ctx or {}).get("upstream"))
        if actual is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"上游响应 :upstream.{dotted} 为 null，无法注入 SQL；"
                "请检查上游响应内容，或在步骤上设 required:false + fallback 兜底",
                key="errors.step.upstreamNull",
                params={"p1": str(dotted)},
            )
        if isinstance(actual, (dict, list)):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"上游响应 :upstream.{dotted} 是对象/数组，无法注入 SQL；"
                "请指定到具体字段（如 :upstream.api.12.body.order_id）",
                key="errors.step.upstreamNotScalar",
                params={"p1": str(dotted)},
            )
        return _emit(actual)

    # 只在代码区段里替换（字面量/注释逐字保留）。两遍而不是一条合并正则，是为了让
    # rb0/rb1 的编号顺序与改造前逐字一致（先全部 request、再全部 response）——
    # 换成位置序会顺带动 sqlite/mysql 的参数名，纯属无谓的行为变更。
    # 2026-10-21 追加第三遍（upstream）放在**最后**：既有 request→response 的
    # 编号顺序因此逐字不变，upstream 只往后排（spec 没有规定顺序，但既有测试
    # 钉了 rb0/rb1 的分配，不能因为加一种占位就把旧编号挪位）。
    # 未闭合先拒：区段结构不可信时，宁可不给驱动一条"看着干净"的 SQL。
    def _reject_overlap(m: re.Match) -> None:
        """跨边界的占位符：点名 400（不部分替换，也不留给驱动）。

        段名类故意不停 `-`（headers 的 x-token），所以 `:request.query.id--` 的
        名字会连 `--` 一起吞进去——而 `--` 后面是行注释，攻击者可以借此把分号与
        写语句藏进"段名"里。这类写法一定是错的（合法占位符不会紧贴 `--`），所以
        直接点名报错，附一句人话原因。
        """
        _reject(
            f"绑定占位符 :request.{m.group(1)} 紧贴着注释起始符 --，"
            "段名里不能含 --（这是行注释），请在占位符后加空格或换行",
            gate=_BIND_GATE,
        )

    def _reject_overlap_upstream(m: re.Match) -> None:
        """upstream 占位的同一形态（名字粘了 `--`）：同一句人话，换前缀点名。"""
        _reject(
            f"绑定占位符 :upstream.{m.group(1)} 紧贴着注释起始符 --，"
            "段名里不能含 --（这是行注释），请在占位符后加空格或换行",
            gate=_BIND_GATE,
        )

    lex = _lex_sql(sql, dialect)
    _reject_unterminated(sql, lex, _BIND_GATE)
    new_sql = _map_code(sql, lex, _BIND_RE, _sub, on_overlap=_reject_overlap)
    # 替换物（%(rb0)s / :rb0 / $1）里没有引号或注释符，第二遍的重扫结构必然与
    # 原文一致；仍然重扫，让"进入驱动的 SQL 一定完全闭合"成为构造上的性质。
    lex2 = _lex_sql(new_sql, dialect)
    _reject_unterminated(new_sql, lex2, _BIND_GATE)
    new_sql = _map_code(new_sql, lex2, _BIND_RESPONSE_RE, _sub_response)
    lex3 = _lex_sql(new_sql, dialect)
    _reject_unterminated(new_sql, lex3, _BIND_GATE)
    new_sql = _map_code(
        new_sql, lex3, _UPSTREAM_RE, _sub_upstream,
        on_overlap=_reject_overlap_upstream,
    )
    if dialect == "postgres":
        return new_sql, pg_values
    return new_sql, params

logger = logging.getLogger(__name__)

#: capture 预算耗尽告警的限流时间戳（第 41 轮 P3）。
_capture_budget_warn_at = [0.0]
#: 脏 scope 告警的限流时间戳（第 60 轮：/mock 每步都会调 split_captures，
#: 一条存量脏行会让每个匿名请求都打一行日志）。
_scope_warn_at = [0.0]

# 只读闸门：SQL 必须以 SELECT 开头，且禁止出现写关键字（防注释夹带）
_SQL_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL)\b",
    # REPLACE 单列：写语句形态是 REPLACE INTO，字符串函数 REPLACE() 放行
    re.IGNORECASE,
)
_SQL_REPLACE_INTO_RE = re.compile(r"\bREPLACE\s+INTO\b", re.IGNORECASE)
# 顶层词（行数预览定位 WHERE/LIMIT 用）。endpos 让 _scan_top_level 只在**本段代码**
# 内匹配，不会跨到段尾的字面量里去。
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SQL_LOCK_RE = re.compile(r"\bLOCK\s+IN\s+SHARE\s+MODE\b", re.IGNORECASE)
# P2-1/P2-2：显式拒绝 PROCEDURE 与 FOR UPDATE（之前靠 UPDATE 关键字附带拦住，
# 重构关键字表时易漏放；PROCEDURE ANALYSE() 只读但属外语法，一并拒绝）
_SQL_PROCEDURE_RE = re.compile(r"\bPROCEDURE\b", re.IGNORECASE)
_SQL_FOR_UPDATE_RE = re.compile(r"\bFOR\s+UPDATE\b", re.IGNORECASE)
# MySQL 写文件/版本注释夹带写语句（如 /*!50000 DROP ...*/）——整体拒绝
_SQL_OUTFILE_RE = re.compile(r"INTO\s+(OUTFILE|DUMPFILE)", re.IGNORECASE)
_SQL_VERSION_COMMENT_RE = re.compile(r"/\*!")
_SQL_LOAD_FILE_RE = re.compile(r"\bLOAD_FILE\s*\(", re.IGNORECASE)


# ===========================================================================
# SQL 词法扫描器（字面量/注释感知）——闸门、绑定替换、行数预览共用同一份结构视图
# ===========================================================================
# 为什么要它（2026-09-28，两个缺陷同源：字符串/注释处理太朴素）：
#
# A 纵深防御失效（安全向）：未闭合的引号曾被当成"字符串一直延伸到结尾"，于是
#   SELECT * FROM t WHERE a=1'; DROP TABLE t --   剥出来的骨架是干净的
#   SELECT * FROM t WHERE a=1，两道闸门都放行——**但实际送进驱动的是整串**。
#   当时判"当前不可利用"，理由写的是"mysql 未开 CLIENT_MULTI_STATEMENTS"——
#   **那条理由是错的**（2026-09-29 实测：aiomysql/pymysql 2.2.8 握手时
#   client_flag 默认就带 CLIENT_MULTI_STATEMENTS，两个端口实测均为 True）。
#   也就是说凡是能骗过闸门把 `;` 藏起来的绕过，都是**直接可利用**的注入，
#   不需要额外条件。pg 侧当时靠"走扩展协议"侥幸挡住（换成 conn.execute()
#   简单协议就会中招），那也是驱动的巧合，不是闸门的保证。闸门的职责就是这道
#   保证，所以口径改成 **fail closed**：未闭合 = 不知道后面是什么 = 拒
#   （见 _reject_unterminated）。
#
# B 数据正确性：占位替换曾对**原文**做正则替换，字符串字面量里的
#   ':request.query.foo' 会被换成绑定值——用户要查的字面量被静默篡改。
#
# 一次扫描、三处复用：骨架（关键字/分号检查）、代码区段（占位替换与掩码）、
# 顶层词（行数预览的 WHERE 定位）都从 _lex_sql 出来，三处口径不会各写一份
# 各自漂移（旧实现里就有两份：_strip_strings_and_comments 与 _scan_top_level）。


class _Lexed(NamedTuple):
    """一条 SQL 的结构视图。

    code_spans    代码区段的 [起, 止) 列表，升序不重叠——字符串字面量与注释之外
                  的**全部**文本。占位替换只在这里面做（缺陷 B 的修法）。
    skeleton      剥掉字面量与注释后的骨架，供关键字/分号检查用。
    unterminated  (构造种类, 起始记号, 起始下标)；非 None 表示**有东西没闭合**，
                  此时 skeleton 与 code_spans 都只覆盖到闭合点为止，不可信
                  （调用方必须拒，见 _reject_unterminated）。
    """

    code_spans: tuple[tuple[int, int], ...]
    skeleton: str
    unterminated: tuple[str, str, int] | None


def _is_line_comment_start(sql: str, i: int) -> bool:
    """`--` 在**这里**是否起注释（MySQL 语义：后跟空白/控制符/行尾才算）。

    SELECT 1--2 是 1-(-2)；无条件剥离会让攻击段逃过检查。不能用 Python
    isspace——NBSP/U+0085 在 MySQL 不是注释分隔符（第五轮评审实测向量）。
    """
    nxt = sql[i + 2] if i + 2 < len(sql) else ""
    return nxt == "" or nxt in " \t\n\r\v\f"


# 三个会送 SQL 给驱动的出口（fail-closed 的实际范围，2026-09-28 复审 M-4 更正
# 上一轮"唯一出口"的自陈——当时列了 6 个 `_lex_sql` 消费点，其中 3 个确实拒，
# 另 3 个（sql_bind_placeholders / sql_residual_placeholders / _scan_top_level）
# 不拒。现口径：
#   · 三个送驱动的出口**全部**过 _reject_unterminated：
#       1) _gate_skeleton（只读闸门 / 写闸门 / run_db_write 的派发判定）
#       2) bind_sql_params（第一遍）
#       3) bind_sql_params（第二遍，替换物重扫）
#   · 另外三处不拒，各有理由（都在各自函数旁写明）：
#       sql_residual_placeholders —— **已改为拒**（它返回的 [] 曾是同一形状的
#         哨兵，与本文件"不采用哨兵"的口径自相矛盾；见其 docstring）
#       sql_bind_placeholders —— 不拒：调用方后面必有真闸门，且抛错会把
#         "要不要问参数"的 UX 提示换成更难排查的未闭合文案
#       _scan_top_level —— 不拒：唯一调用方 derive_count_sql 第一行就是
#         validate_write_sql
#
# 送驱动出口清单（改动时请对着核一遍，别只看"有没有调 _reject_unterminated"：
# 真正的判据是"这条 SQL 会不会被交给驱动"）：

def _is_pg_escape_string(sql: str, i: int) -> bool:
    """`i` 处的单引号是不是 pg 的 E'...' 显式转义串的起始引号。

    只认 E 处于 token 首位的情况：`abcE'a'` 里 E 属于标识符，pg 也当普通字符串
    处理。开这个特例是为了不让 pg 用户写 E'it\\'s' 时被误判成"未闭合"（误杀）。
    口径已对真 PostgreSQL 16.15 逐条核过（standard_conforming_strings=on）：
    E'it\'s' → it's、'it''s' → it's、E'a\\b' → a\b、'a\b' → a\b，判据与 PG
    自己的解析逐条一致。回归见 tests/test_step_sql_lex_pg_live.py（无 PG 服务
    时自动跳过；起法见该文件 docstring）。
    """
    return (
        i >= 1
        and sql[i - 1] in "eE"
        # isalnum 覆盖非 ASCII 字母（pg 标识符可以有），保守方向是不开转义
        and (i < 2 or not (sql[i - 2].isalnum() or sql[i - 2] in "_$"))
    )


def _lex_sql(sql: str, db_type: str | None = None) -> _Lexed:
    """扫一遍 SQL，产出代码区段 / 骨架 / 未闭合标记。db_type 缺省按 MySQL 口径。

    方言差异（2026-09-28 真驱动实测；pg 无服务，标注在报告里）：
    - 反斜杠转义：`SELECT 'it\\'s'` MySQL → it's；sqlite → 语法错误。所以
      只有 MySQL 口径把 `\\` 当转义符。
    - `#` 行注释：MySQL 有；sqlite/pg 没有（pg 的 `#` 是 jsonb 的 #> / #>> 运算符，
      当注释会把真代码藏起来）。所以只有 MySQL 口径认 `#`。
    - 块注释嵌套：MySQL/sqlite 实测**不**嵌套（`/* /* */ 1 */ 2` → 报错），
      pg 允许。一律按"不嵌套"处理：pg 的嵌套读法只会让扫描器**多看见**代码而不是
      少看见（保守方向，不构成绕过），代价只是极罕见的嵌套注释可能被多查一遍。
    db_type 为 None = 保存期 lint（拿不到数据源类型的那条路）按 MySQL 口径，
    与本模块既有行为逐字一致，不给"写给 MySQL 的好端"制造回归。
    """
    mysql_quirks = db_type is None or db_type == "mysql"
    spans: list[tuple[int, int]] = []
    out: list[str] = []
    i, n = 0, len(sql or "")
    code_start = 0
    unterminated: tuple[str, str, int] | None = None

    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "`"):
            at = i
            if i > code_start:
                spans.append((code_start, i))
            # 双写即转义（'' / "" / ``）：MySQL 实测 `a``b` 是**一个**标识符 a`b
            #
            # 反斜杠在**反引号里不是**转义（MySQL 实测 `a\`b` → 1064；反引号里
            # 只有双写才是转义）。这条是"误放"方向的单点修复，2026-09-28 复审
            # 用真 MySQL 穷举 5760 条形态定位：当扫描器在反引号内也把 `\` 当转义时，
            # 它的跨度会 ⊋ MySQL 的跨度，于是 `` a=`x\` …; DROP TABLE t -- ` ``
            # 里的 `;` 被吞进"标识符"，骨架变干净、闸门放行，而真 MySQL 恰恰在
            # 那个 `;` 处把语句切开（语句2 = DROP TABLE t）。它当时被记成"当前
            # 不可利用（未开 CLIENT_MULTI_STATEMENTS ⇒ 1064）"——**那条理由是
            # 错的**，见文件头 2026-09-29 的更正：该 flag 默认就是开的，所以这类
            # 绕过是直接可利用的。这条现已修好（上面那个布尔条件），复测闸门拒。
            #
            # 为什么方向判据是"扫描器跨度 ⊆ 驱动跨度"：跨度 ⊋ 意味着扫描器把
            # 驱动会当成代码的东西藏了起来（误放）；跨度 ⊆ 只意味着扫描器多看见
            # 一些代码（误拒，fail closed 那侧）。
            #
            # 决定转义语义的是**会话配置**，不是方言。旧注释在这里按方言推理，漏掉的
            # 正是"同一方言内部也会被会话配置改变"：MySQL 的 `NO_BACKSLASH_ESCAPES`
            # 就在**同一种方言内部**把"反斜杠是转义符"这个假设反转，于是
            # `SELECT id FROM t WHERE 1=1 AND 'a\'='a\'; DROP TABLE t; -- '`
            # 里的 `;` 被扫描器吞进字面量、而真 MySQL 恰恰在那里切句。真实绕过，
            # 不是理论（PyMySQL 默认带 CLIENT_MULTI_STATEMENTS）。修法是**平台 pin**
            # 会话 sql_mode（_MYSQL_SQL_MODE_PIN / _mysql_init_command），让下面这行
            # 假设**由构造成立**，而不是靠"默认值碰巧是这样"——平台不再把这件事
            # 外包给 DBA（`grep -rn sql_mode app/` 曾经是空的）。
            #
            # pg / sqlite 为什么**不需要**同类 pin（改动这两个分支前必读，否则会把
            # 安全方向反过来）：
            # - pg：扫描器对 pg 的假设是"反斜杠**不是**转义"，即
            #   standard_conforming_strings=on（PG 8.0 起的默认值）。真把它调成 off，
            #   偏离方向是扫描器**多看见代码** → 误拒，仍在 ⊆ 那一侧，安全侧
            #   （两种配置下闸门都拒，实测见 tests/test_step_sql_lex_pg_live.py）。
            #   所以"加固"pg 扫描器去开反斜杠转义会把方向**反转**成误放，别做。
            # - sqlite：按构造对齐——sqlite 本来就不把 `\` 当转义，扫描器对 sqlite
            #   也不这么假设，两边一致，不需要额外声明。
            # 只有 mysql 需要 pin：它是唯一一个"默认假设与偏离方向相反"的口径。
            esc = (ch != "`" and mysql_quirks) or (
                db_type == "postgres" and ch == "'" and _is_pg_escape_string(sql, i)
            )
            i += 1
            closed = False
            while i < n:
                c2 = sql[i]
                if esc and c2 == "\\":
                    i += 2
                    continue
                if c2 == ch:
                    if i + 1 < n and sql[i + 1] == ch:
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            out.append(" ")
            if not closed:
                unterminated = ("quote", ch, at)
                code_start = n
                break
            code_start = i
            continue
        if sql.startswith("--", i) and _is_line_comment_start(sql, i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
        elif mysql_quirks and ch == "#":
            j = sql.find("\n", i)
            j = n if j < 0 else j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)   # 结束标记必须从 /* 之后找（/*/x*/ 实测整体是注释）
            if j < 0:
                if i > code_start:
                    spans.append((code_start, i))
                out.append(" ")
                unterminated = ("block_comment", "/*", i)
                code_start = n
                break
            j += 2
        else:
            out.append(ch)
            i += 1
            continue
        if i > code_start:                     # -- / # / /* 起始：收尾代码区段
            spans.append((code_start, i))
        out.append(" ")
        i = j
        code_start = i

    if n > code_start:
        spans.append((code_start, n))
    return _Lexed(tuple(spans), "".join(out), unterminated)


def _span_at(spans: tuple[tuple[int, int], ...], pos: int) -> tuple[int, int] | None:
    """pos 落在哪个代码区段里（不在则 None）。区段个数 = 字面量+注释个数，
    SQL 里是常数级，线性扫足够，不必上二分。"""
    for s, e in spans:
        if s <= pos < e:
            return (s, e)
    return None


def _iter_code_matches(rx: re.Pattern, sql: str, lex: _Lexed):
    """遍历"整体落在代码区段里"的匹配，产出 (match, 是否整体在内)。

    两类必须区别对待：
    - 整段落在字面量/注释里 → **不是**占位符，根本不认（缺陷 B 的修法）。
    - 起点在代码里、终点越过区段边界 → 名字粘进了注释起始符。当前只可能是 `--`：
      段名类的停止字符里 `'` `"` `#` `/` `*` 都是停止符，所以只有 `--` 能让一个
      匹配跨界（`:request.path--`）。处置见 _map_code。
    """
    for m in rx.finditer(sql):
        sp = _span_at(lex.code_spans, m.start())
        if sp is None:
            continue
        yield m, m.end() <= sp[1]


def _map_code(sql: str, lex: _Lexed, rx: re.Pattern, repl, on_overlap=None) -> str:
    """只在代码区段里替换，字面量与注释逐字保留。repl 可以是常量串或 callable。

    跨边界匹配（名字粘了 `--`）一律**原样保留**，绝不部分替换：采用 repl 的
    返回值就是把占位符的一部分替换回 SQL（静默损坏，正是任务 13 修掉的那类）。
    on_overlap 是给调用方的处置钩子（绑定那侧传一个"点名 400"，掩码那侧不传）。

    为什么不"先调 repl 看看它报不报错"（第一版这么写的，错）：名字带尾巴时
    `_sub` **可能解析成功**——ctx 里真有 `id--` 这个 key 时它就返回一个绑定值，
    于是既不报错、也不替换、还往 params 里塞了一个没人用的参数。这里实测过：
    `a=:request.query.id-- ; DROP TABLE t --` + ctx={'query': {'id--': 7}} 在
    第一版下返回 params={'rb0': 7} 而 SQL 原样——`--` 后面藏着的分号与 DROP
    就这么进了驱动。处置必须由**边界**这个事实触发，不能指望 repl 抛错。
    """
    pieces: list[str] = []
    last = 0
    for m, whole in _iter_code_matches(rx, sql, lex):
        if not whole:
            if on_overlap is not None:
                on_overlap(m)
            continue
        pieces.append(sql[last:m.start()])
        pieces.append(repl(m) if callable(repl) else m.expand(repl))
        last = m.end()
    pieces.append(sql[last:])
    return "".join(pieces)


def _mask_placeholder(_m: re.Match) -> str:
    """占位符 → 中性哨兵。占位名里可能带写关键字（:request.query.delete 只是
    参数名），闸门看的是骨架，所以先掩掉。"""
    return "?"


def _reject_unterminated(sql: str, lex: _Lexed, gate: str) -> None:
    """有引号/块注释没闭合 → 400（fail closed，绝不"假装干净"）。

    口径为什么是"在唯一出口直接报错"而不是"返回哨兵让调用方自己拒"：
    fail-closed 的前提是**绕不过去**。返回哨兵的话，任何一个新调用点忘了检查就
    等于这层防御没做，而哨兵又不是 str，会在后续正则处炸成 500——比虚的保证更
    糟。三个调用点（只读闸门 / 写闸门 / 绑定替换）在这里都是"宁可拒绝"的语义，
    没有需要放行的场景，所以统一在扫描器这一个出口报错。
    """
    if lex.unterminated is None:
        return
    kind, tok, pos = lex.unterminated
    line = sql.count("\n", 0, pos) + 1
    col = pos - (sql.rfind("\n", 0, pos) + 1) + 1
    if kind == "quote":
        reason = (
            f"SQL 里有未闭合的引号 {tok}（第 {line} 行第 {col} 列开始），"
            "字符串/标识符必须成对闭合"
        )
    else:
        reason = (
            f"SQL 里有未闭合的块注释 {tok}（第 {line} 行第 {col} 列开始），"
            "块注释必须有配对的结束符 */"
        )
    _reject(reason, gate=gate)


# 残留占位符扫描：只认"冒号 + 标识符起始字符"。收紧到标识符起始是必须的——
# 放开成"冒号 + 任意非停止字符"时，pg 的数组切片下界省略（arr[:3]）与
# 数字区间（2:3）都会被当成残留，写路径上误报一次就是拦下一次正常写入。
_RESID_RE = re.compile(
    rf"(?<![:\w$]):([^\s{_BIND_SEG_STOP_PUNCT}]*)",
)
# 段名不是 request/response/upstream ⇒ 这不是我们支持的绑定占位。
# upstream（2026-10-21）：`:upstream.api.12.body.x` 由 bind_sql_params 绑定；
# 不放进这里就会被残留闸门当成"没人绑的冒号占位"拒掉（合法占位被误杀）。
_RESID_KNOWN_HEADS = frozenset({"request", "response", "upstream"})
# `:memory:` 是 sqlite 的内存库标记（不是占位符）；`::` 是强转，已被负向
# 断言 (?<![:\w$]) 排除掉第一个冒号，剩下的第二个冒号同理被排除。
#
# rb 形态（`:rb0` …）是 bind_sql_params **自己**在 sqlite 口径下发出的参数名。
# 本规则不得用于已绑定的 SQL（见 sql_residual_placeholders 的 docstring），
# 但仍豁免：万一将来"gate → bind → 再 gate"那种重构真的发生（2026-09-28 复审
# M-5 点出的方向），sqlite 写入路径不会因此整条报废。这里豁免不是为了让规则
# "看起来完备"，而是因为 rb 形态是我们**自己**产出的、不可能来自用户输入 ——
# 与 `:memory:` 同属"不是占位符"这一类。`rb` 后必须紧跟数字，所以用户自己写的
# `:ruby` / `:rb` 仍然被拒（豁免不能放宽过头，见
# test_residual_allows_our_own_bound_placeholder_names）。
_RESID_ALLOWED_EXACT = frozenset({":memory"})
_RESID_ALLOWED_PREFIXES = "rb"


def sql_residual_placeholders(
    sql: str, db_type: str | None = None, gate: str = "只读 SQL 闸门拒绝",
) -> list[str]:
    """列出 SQL 里**没人绑**的冒号占位符（`:userId` / `:变量名` / `:Vars.x`）。

    为什么要它（上一轮留到本轮）：这些写法原先原样发给驱动，换一个语焉不详的
    语法错误（500）。上一轮判"不可行"的两条理由：

    1. "所有候选规则都会误报字面量里的 `:a.b`" —— **本轮不再成立**。字面量
       感知（_lex_sql 的 code_spans）把这条规则的扫描范围限定在代码区段，
       实测 20 条向量 0 误报 0 漏报（见 tests 里
       test_residual_rule_agrees_with_hand_verified_vectors）。
    2. "误报代价高" —— 仍然成立，所以这里的判据是穷举各方言真带冒号的语法
       形态（pg 数组切片三种、时间区间字面量、强转 `::`、`:memory:`），
       而不是几个挑选用例。
    3. sqlite 的**原生具名参数**（`= :name`）是**有意**按残留占位拒掉的，
       不是"被保住"（2026-09-28 复审 I-2 更正上一轮的错误陈述）：sqlite 原生
       具名参数名是 `_emit` 自己发出的 `:rb0`，用户的 `:name` 永远不会被绑上，
       放行只会换一个更看不懂的驱动错。由 `_RESID_ALLOWED_PREFIXES` 只豁免
       `rbN` 形态这一点说明白边界在哪里。

    保守只报、不改语义：本函数**只**用于闸门点名，不参与任何替换。宁可漏报
    （漏报的结局仍是 500，与改前一致）也不误报（误报会把一次正常写入拦成 400）。

    **不得用于已绑定的 SQL**（2026-09-28 复审 M-5）：sqlite 口径下本函数自己
    的产物 `:rb0`（见 _emit）会被这条规则判为残留。所以调用顺序必须是
    闸门 → 绑定，不能反过来。"gate 之后再 gate 一次"那种重构一改就整条 sqlite
    写入路径报废——所以除了这条注释，_RESID_ALLOWED_EXACT 里也留着 rb 形态的
    兜底豁免（见 test_residual_allows_our_own_bound_placeholder_names）。
    """
    sql = sql or ""
    lex = _lex_sql(sql, db_type)
    if lex.unterminated is not None:
        # 未闭合时**不能**"当作没有残留"（返回 []）：那是一个让调用方以为
        # "这条 SQL 我全看清了"的返回值，而实际上后半段根本没被解析。上一轮
        # 把"返回哨兵"说成是不采用的做法，却在**这一处**留了同一形状
        # （2026-09-28 复审 M-4）。显式交给同一个出口拒。
        _reject_unterminated(sql, lex, gate=gate)
        return []   # pragma: no cover —— _reject_unterminated 一定抛
    hits: list[str] = []
    for start, end in lex.code_spans:
        for m in _RESID_RE.finditer(sql, start, end):
            name = m.group(1)
            if not name or not (name[0].isalpha() or name[0] == "_"):
                # 冒号后不是标识符起始：数字下标（arr[:3]、2:3）、行号（a:1）之类
                continue
            if name.split(".")[0] in _RESID_KNOWN_HEADS:
                continue   # 这是我们支持的占位符（绑没绑上由绑定那步管）
            # :memory: 与我们自己发出的 :rbN（`rb` 后必须紧跟数字，避免把
            # 用户写的 :ruby / :rb 一起放过去）
            if m.group(0) in _RESID_ALLOWED_EXACT:
                continue
            if name.startswith(_RESID_ALLOWED_PREFIXES) and name[2:].isdigit():
                continue
            hits.append(m.group(0))
    return hits


def _reject_residual(sql: str, db_type: str | None, gate: str) -> None:
    """残留占位符 → 400 点名（把驱动的 500 换成一句可操作的话）。"""
    residual = sql_residual_placeholders(sql, db_type, gate)
    if residual:
        _reject(
            f"SQL 里有无法绑定的冒号占位（{'、'.join(residual)}），"
            "只支持 :request.query/headers/body/path/method、:response.status/body "
            "与 :upstream.api|example.<id>.body/status；"
            "若这里本就该是普通文本，请用单引号包成字符串",
            gate=gate,
        )


def _gate_skeleton(sql: str, db_type: str | None, gate: str) -> str:
    """闸门用的骨架：先把**代码区段里**的占位符换成中性哨兵，再剥字面量与注释。

    掩码放在代码区段内，是为了让字符串/注释的边界由**原文**决定，而不是被替换物
    决定——任务 13 §8 记的洞正是"哨兵紧跟引号时在骨架里开出一个字符串，把后面
    的一切藏起来"（`a=:request.query.id'; DROP TABLE t --` 被放行）。现在边界只由
    原文决定，加上未闭合一律 400，那条洞就没有了。
    """
    lex = _lex_sql(sql, db_type)
    _reject_unterminated(sql, lex, gate)
    masked = _map_code(sql, lex, _BIND_ANY_RE, _mask_placeholder)
    # 哨兵里没有引号/注释符，区段结构与原文一致；仍然重扫一次，让"骨架只可能来自
    # 完全闭合的 SQL"这条不变式在构造上成立，而不是靠论证。
    lex2 = _lex_sql(masked, db_type)
    _reject_unterminated(masked, lex2, gate)
    return lex2.skeleton


def _reject(reason: str, gate: str = "只读 SQL 闸门拒绝") -> None:
    """闸门拒绝统一出口：先落日志（安全审计/生产排障），再抛 400。"""
    logger.warning("%s：%s", gate, reason)
    raise AppError(ErrorCode.BAD_REQUEST, reason)


def _masked_db_error() -> AppError:
    """P1-2：诊断口错误脱敏出口——驱动原文（host/port/拒绝原因分类）
    只进服务端日志，不透传调用方，避免有写权限成员用三态差别做内网探测。
    """
    return AppError(
        ErrorCode.BAD_REQUEST,
        "数据源连接失败（详情见服务端日志）",
        key="errors.step.datasourceConnectFailed",
    )


def validate_readonly_sql(sql: str, db_type: str | None = None) -> str:
    """只读 SQL 校验：只允许单条 SELECT。合法返回 strip 后的 SQL。

    对抗场景（2026-08-30 评审实测）：INTO OUTFILE/DUMPFILE 写文件、
    /*!50000 DROP ...*/ 版本注释夹带写语句、字符串/注释夹带关键字。

    P0-2：闸门先剥离 :request.* 绑定占位再做关键字检查——占位名
    （如 :request.query.delete）只是参数名，不是 SQL 写操作。
    绑定值走驱动转义（cur.execute(sql, params)），永不拼进 SQL 文本。
    后置扩展（0037）：:response.* 占位同样先剥离，占位名可能是响应
    body 的任意 key（如 :response.body.delete），不剥离会被关键字误杀。
    上游响应（2026-10-21）：:upstream.* 同理先剥离（:upstream.api.12.body.delete
    的 `delete` 只是字段名），并由 _RESID_KNOWN_HEADS 放行残留闸门。

    db_type（2026-09-28 新增，缺省 None = MySQL 口径）：反斜杠转义与 `#` 注释
    是 MySQL 独有的写法，sqlite/pg 的读法不同（见 _lex_sql 的实测注释）。
    执行期由 run_db_query 传入真实类型；保存期 lint（bank.py，拿不到数据源
    类型）走缺省口径，好端不会被自己的闸门拒掉。

    方言适配（任务 B）：
    - SELECT/WITH 单语句语义三方言一致（WITH CTE 全放行）。
    - postgres 位置占位 $1/$2 直接放行：$ 后跟数字不是字符串/注释，
      骨架原样保留，不触发任何关键字/分号规则；执行期 $n 由 asyncpg
      按位置绑定转义，永不拼进 SQL 文本。
    - 禁用函数差异（注释备忘）：LOAD_FILE(/INTO OUTFILE/DUMPFILE/LOCK IN
      SHARE MODE 是 MySQL 方言——pg/sqlite 无此语法，闸门照拦不误伤
      （pg 有 COPY ... TO / pg_read_file，sqlite 有 readfile()，属另一
      语法族，如需收紧可按方言追加规则，当前版本不引入）；
      版本注释 /*!...*/ 仅 MySQL 可执行但三方言统一拒绝（宁严勿松）。
    """
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "SQL 不能为空",
            key="errors.step.sqlEmpty",
        )
    # 残留占位符先点名（`:userId` 这类没人绑的写法）：放在关键字检查之前，
    # 因为它 400 的理由是"这不是我们支持的语法"，比"必须 SELECT"更贴近病因。
    _reject_residual(cleaned, db_type, "只读 SQL 闸门拒绝")
    # 骨架：代码区段里的 :request.* / :response.* / :upstream.* 占位先掩成中性哨兵（占位名只是
    # 参数名，不是 SQL 写操作），再剥掉字面量与注释。掩码/剥离都只认代码区段，
    # 字符串/注释的边界由**原文**决定；未闭合一律 400（fail closed，见 _lex_sql）。
    skeleton = _gate_skeleton(cleaned, db_type, "只读 SQL 闸门拒绝")
    # 版本注释 /*!...*/ 是 MySQL 特有的"注释内可执行"语法，整体拒绝
    if _SQL_VERSION_COMMENT_RE.search(cleaned):
        _reject("SQL 不允许包含 /*! 版本注释（可执行注释）")
    # 词边界检查跑在剥离后的 skeleton 上：注释拆词（INTO/**/OUTFILE）与
    # 变体（\t 等）被拦截，且不误伤含 outfile 字样的合法标识符
    if _SQL_OUTFILE_RE.search(skeleton) or _SQL_LOAD_FILE_RE.search(skeleton) or _SQL_LOCK_RE.search(skeleton):
        _reject(
            "SQL 不允许 INTO OUTFILE/DUMPFILE、LOAD_FILE 或锁定读（禁止读写服务器文件/锁表）"
        )
    if _SQL_PROCEDURE_RE.search(skeleton) or _SQL_FOR_UPDATE_RE.search(skeleton):
        _reject("SQL 不允许 PROCEDURE 或 FOR UPDATE（只读查询不支持）")
    # 版本注释 /*!...*/ 是 MySQL 特有的"注释内可执行"语法，整体拒绝。
    # 检查跑在剥离后的 skeleton 上：注释拆词（INTO/**/OUTFILE 里的 /**/ 会被剥成
    # 空格，从而被 OUTFILE 检查拦住），字符串字面量里的无害字样也不会误伤。
    # 这条另有一道对**原文**的检查（见上），/*!50000 ...*/ 未闭合时也会被 400。
    if not skeleton.lstrip().upper().startswith(("SELECT", "WITH")):
        _reject(
            "数据银行查询操作仅允许 SELECT 只读语句，如需写入请打开操作的允许写入开关（仅自建源）"
        )
    if _SQL_FORBIDDEN_RE.search(skeleton) or _SQL_REPLACE_INTO_RE.search(skeleton):
        _reject("SQL 中包含被禁止的写操作关键字")
    if ";" in skeleton:
        _reject("SQL 不允许包含分号（不支持多语句）")
    return cleaned


# 写闸门允许的语句头：DML 全放行（含 SELECT，便于读写同源调试）；
# DDL/授权/过程类一律拒绝（见 _SQL_WRITE_FORBIDDEN_RE）
_SQL_WRITE_VERBS = ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "REPLACE")
# 写闸门禁区：DDL/授权/过程 + 写文件/锁表/版本注释夹带（与只读闸门同源，
# 仅去掉"必须 SELECT"与"写关键字"两条，改为动词白名单）
_SQL_WRITE_FORBIDDEN_RE = re.compile(
    r"\b(DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL|PROCEDURE)\b",
    re.IGNORECASE,
)


def _scan_top_level(sql: str) -> list[tuple[str, int, int]]:
    """扫描顶层词：只看代码区段，返回 [(大写词, 起, 止)]。

    括号深度>0 的词不收录（子查询里的 WHERE/LIMIT 不干扰外层解析）。
    深度**跨区段延续**（`(` 在一段代码、`)` 在下一段），与整串扫描等价。

    与 _lex_sql 共用同一份"哪里是代码"的判定（原来这里是第二份各自为政的扫描
    器：反引号不认双写转义、块注释从 /* 本身找结束标记）。调用方
    derive_count_sql 先过 validate_write_sql，所以未闭合的输入到不了这里；
    真到了（有人直接调本函数），只会少收录词，不会给出错误的词边界。
    """
    words: list[tuple[str, int, int]] = []
    depth = 0
    # 未闭合不在这里拒：唯一调用方 derive_count_sql 的第一行就是
    # validate_write_sql（未闭合在那里就 400 了），到这里时 SQL 必然是闭合的。
    # 真被直接调用时只会少收录词、不会给出错误的词边界（不会误放）。
    for span_start, span_end in _lex_sql(sql).code_spans:
        i = span_start
        while i < span_end:
            ch = sql[i]
            if ch == "(":
                depth += 1
                i += 1
                continue
            if ch == ")":
                depth = max(0, depth - 1)
                i += 1
                continue
            m = _WORD_RE.match(sql, i, span_end)
            if m and depth == 0:
                words.append((m.group(0).upper(), i, i + len(m.group(0))))
                i = m.end()
                continue
            i += 1
    return words


def validate_write_sql(sql: str, db_type: str | None = None) -> str:
    """写 SQL 校验：单条 DML（INSERT/UPDATE/DELETE/REPLACE，SELECT 同源调试也放行）。

    与 validate_readonly_sql 同源（骨架由 _gate_skeleton 出、同样未闭合 fail closed），
    verdict 反向：只读闸门"仅 SELECT"，写闸门"禁 DDL"。拒绝清单：DDL/授权/过程类
    关键字、写文件/锁表、版本注释、多语句。合法返回 strip 后的 SQL。
    db_type 语义同 validate_readonly_sql。
    """
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "SQL 不能为空",
            key="errors.step.sqlEmpty",
        )
    _reject_residual(cleaned, db_type, "写 SQL 闸门拒绝")
    skeleton = _gate_skeleton(cleaned, db_type, "写 SQL 闸门拒绝")
    if _SQL_VERSION_COMMENT_RE.search(cleaned):
        _reject("SQL 不允许包含 /*! 版本注释（可执行注释）", gate="写 SQL 闸门拒绝")
    if _SQL_OUTFILE_RE.search(skeleton) or _SQL_LOAD_FILE_RE.search(skeleton) or _SQL_LOCK_RE.search(skeleton):
        _reject(
            "SQL 不允许 INTO OUTFILE/DUMPFILE、LOAD_FILE 或锁定读（禁止读写服务器文件/锁表）",
            gate="写 SQL 闸门拒绝",
        )
    if _SQL_FOR_UPDATE_RE.search(skeleton):
        _reject("SQL 不允许 FOR UPDATE（写操作不支持锁定读）", gate="写 SQL 闸门拒绝")
    if not skeleton.lstrip().upper().startswith(_SQL_WRITE_VERBS):
        _reject("写入操作仅允许单条 INSERT/UPDATE/DELETE/REPLACE 语句（DDL 已拒绝）", gate="写 SQL 闸门拒绝")
    if _SQL_WRITE_FORBIDDEN_RE.search(skeleton):
        _reject("SQL 中包含被禁止的 DDL 或过程关键字（写入操作拒绝）", gate="写 SQL 闸门拒绝")
    if ";" in skeleton:
        _reject("SQL 不允许包含分号（不支持多语句）", gate="写 SQL 闸门拒绝")
    return cleaned


def derive_count_sql(sql: str) -> tuple[str, int | None]:
    """从写语句派生行数预览 SQL：返回 (count_sql, limit_clamp)。

    - UPDATE t SET ... [WHERE ...] → SELECT COUNT(*) AS _cnt FROM t [WHERE ...]
    - DELETE FROM t [WHERE ...] → 同上
    - 无 WHERE → 全表计数（调用方应提示全表写风险）
    - 顶层 LIMIT n → clamp=n（预览数不超过 n）
    - INSERT → 400（无 WHERE 语义，无法预览）
    - UPDATE/DELETE 带 JOIN（多表更新）→ 400 多表更新不支持行数预览
    解析跑在原文上：表名保留反引号；WHERE 定位用顶层词扫描，
    字符串里的 WHERE 不干扰。
    """
    cleaned = validate_write_sql(sql)
    words = _scan_top_level(cleaned)
    tags = [w for w, _, _ in words]
    if not tags:  # pragma: no cover —— validate 已保证动词头，扫描必有词
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "SQL 无法解析",
            key="errors.step.sqlUnparsable",
        )
    head = tags[0]
    table_tok = ""
    rest_start = 0
    if head == "UPDATE":
        m = re.match(r"\s*UPDATE\s+(`[^`]+`|[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?)", cleaned, re.IGNORECASE)
        if not m:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "UPDATE 语句无法解析表名",
                key="errors.step.updateTableUnparsable",
            )
        table_tok, rest_start = m.group(1), m.end()
    elif head == "DELETE":
        m = re.match(
            r"\s*DELETE\s+FROM\s+(`[^`]+`|[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?)",
            cleaned, re.IGNORECASE,
        )
        if not m:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "DELETE 语句无法解析表名",
                key="errors.step.deleteTableUnparsable",
            )
        table_tok, rest_start = m.group(1), m.end()
    else:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "仅 UPDATE/DELETE 支持行数预览（INSERT 无条件可数）",
            key="errors.step.previewOnlyUpdateDelete",
        )
    if any(w == "JOIN" and s >= rest_start for w, s, _ in words):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "多表更新不支持行数预览",
            key="errors.step.multiTablePreviewUnsupported",
        )
    where_idx = next(
        (k for k, (w, s, _) in enumerate(words) if w == "WHERE" and s >= rest_start),
        None,
    )
    where_clause = ""
    if where_idx is not None:
        _, wstart, _ = words[where_idx]
        limit_idx = next(
            (k for k, (w, s, _) in enumerate(words)
             if k > where_idx and w in ("LIMIT", "ORDER", "GROUP")),
            None,
        )
        wend = words[limit_idx][1] if limit_idx is not None else len(cleaned)
        where_clause = " " + cleaned[wstart:wend].strip().rstrip(";").strip()
    clamp: int | None = None
    for k, (w, s, e) in enumerate(words):
        if w == "LIMIT" and s >= rest_start:
            m = re.match(r"\s*(\d+)", cleaned[e:])
            if m:
                clamp = int(m.group(1))
            break
    return f"SELECT COUNT(*) AS _cnt FROM {table_tok}{where_clause}", clamp


# 类型名。规格 §8 硬性条款「不出现英文异常类名」说的是**中文 message** ——
# 但 params 会流到英文模板，所以 params 必须传**中性类型名**（`_type_key`），
# 中文侧再映射成「布尔/数字/…」。原先 params 直接传 `_type_zh(v)`，
# 英文模板 `{p1} resolves to {p2}` 渲染出「…resolves to 数字」。
_TYPE_KEY: dict[type, str] = {
    type(None): "null", bool: "boolean", int: "number", float: "number",
    str: "string", list: "array", dict: "object",
}
# 中文 message 用的本地化名。与 _TYPE_KEY 的键集合**必须相同**（有测试钉住）。
_TYPE_ZH: dict[type, str] = {
    type(None): "null", bool: "布尔", int: "数字", float: "数字",
    str: "字符串", list: "数组", dict: "对象",
}


def _type_key(v: Any) -> str:
    return _TYPE_KEY.get(type(v), "unknown")


def _type_zh(v: Any) -> str:
    return _TYPE_ZH.get(type(v), "未知类型")


# 正则元字符。`\\` 单独处理（它引导一个转义序列，自己不是内容）。
_REGEX_META = frozenset(". *+?^${}()[]|\\/".replace(" ", ""))


def _escape_run_length(pattern: str, i: int) -> int:
    """``\\x`` / ``\\u`` / ``\\p`` 之后**还跟着几个字符**要一起跳过。

    与前端 ``captureTargets.escapeRunLength`` 同源。不跳的话 ``\\u00a1`` 会把
    ``00a1`` 当成字面量 —— 而数据里是 ``¡``、没有「00a1」这串字符，于是每次
    都报一个**假的**「缺失字面量」。实测踩过：这条诊断是给人看的。
    """
    kind = pattern[i] if i < len(pattern) else ""
    rest = pattern[i:]
    if kind == "x":
        return 3 if re.match(r"x[0-9A-Fa-f]{2}", rest) else 1
    if kind == "u":
        m = re.match(r"u\{[0-9A-Fa-f]+\}", rest)
        if m:
            return m.end()
        return 5 if re.match(r"u[0-9A-Fa-f]{4}", rest) else 1
    if kind in ("p", "P"):
        m = re.match(rf"{kind}\{{\w+\}}", rest)
        if m:
            return m.end()
        return 1
    return 1


def pattern_literals(pattern: str) -> list[str]:
    """模式里全部的**字面量**片段（极大连续非元字符序列），按出现顺序。

    与前端 ``captureTargets.literalInPattern`` 的抽取规则**逐条同源** ——
    两侧判据必须一致，否则同一条正则会在两个界面上给出不同的诊断。

    ### 三类「看着像字面量、其实不是」（前两类都实测踩过）

    1. **字符类 ``[...]`` 的内容**：``[A-Za-z0-9]`` 里的 ``A-Za-z0-9`` 是一个
       集合，不是一串要出现在数据里的字符。当一个单位跳过。
    2. **简写类转义与反向引用**：``\\s \\d \\w \\b`` 与 ``\\1`` 后面那个字符
       不是数据里会出现的字面量。只有 ``X`` 是非字母数字时（``\\.`` ``\\+``）
       才是真字面量 —— 与 ECMAScript 的 IdentityEscape 同源。
    3. **量词与分组** 本身。
    """
    lits: list[str] = []
    cur: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            nxt = pattern[i + 1]
            if not re.match(r"[A-Za-z0-9]", nxt):
                cur.append(nxt)          # `\.` → 字面点
                i += 2
                continue
            # `\s` `\1` `\u00a1` `\p{L}`：都不是字面量，后面若干字符一起跳过
            if cur:
                lits.append("".join(cur))
                cur = []
            i += 1 + _escape_run_length(pattern, i + 1)
            continue
        if ch == "[":
            if cur:
                lits.append("".join(cur))
                cur = []
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            while i < n and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
            continue
        if ch in _REGEX_META:
            if cur:
                lits.append("".join(cur))
                cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        lits.append("".join(cur))
    return lits


def missing_literal(pattern: str, text: str) -> str | None:
    """模式里**不在** ``text`` 中的最长的那段字面量；没有则 None。

    前端 ``captureTargets.literalInPattern`` 的**逐字对应物** —— 判据
    （先剔掉数据里有的、再取最长的、等长取先出现的）必须两侧一致。

    为什么先剔「有的」再取最长：``v([A-Za-z0-9]+¡)`` 里 ``v`` 与 ``¡`` 等长，
    只按长度挑会挑中 ``v``（而它在数据里），白白放跑真正缺失的那个。
    """
    missing = [lit for lit in pattern_literals(pattern) if lit not in text]
    if not missing:
        return None
    best = missing[0]
    for lit in missing:
        if len(lit) > len(best):
            best = lit
    return best


def missing_literal_hint(pattern: str, values: list[Any]) -> str:
    """零命中诊断：点名模式里在数据中**不存在**的最长字面量；没有则空串。

    只在零命中时调用。抽取是启发式、**允许误报**（``(foo|bar)`` 这种分支里的
    字面量也会是候选），所以它只是一句追加在原有「零命中」结论后面的话 ——
    不改 ``ok``、不关任何闸门，也不改运行期的 ``None`` 语义（存量契约）。

    为什么值得做：模式里多打一个字面量（``v([A-Za-z0-9]+¡)``）会让整条规则
    静默产出 ``None``，而运行期不报错是刻意的 —— 「这一轮没取到值」和
    「规则写错了」是两件事，不该在取数时混为一谈。测试通道正是用户发现
    自己写错的地方。

    判据与前端一致：对**每个**字符串值各判一次「有没有缺失的字面量」，
    取其中最长的那个 —— 单一文本上判一次会在「多个值各有缺失」时漏报。
    """
    best: str | None = None
    for v in values:
        if not isinstance(v, str):
            continue
        lit = missing_literal(pattern, v)
        if lit is not None and (best is None or len(lit) > len(best)):
            best = lit
    if best is None:
        return ""
    shown = best if len(best) <= 20 else best[:20] + "…"
    return f"模式里的「{shown}」在数据里不存在"


def apply_capture_regex(
    values: list[Any], pattern: str, var: str, label: str | None = None
) -> list[Any]:
    """对 JSONPath 取到的字符串再抠一段（2026-09-29 捕获规则的可选 regex）。

    抽取成独立函数是因为它有两个调用点：capture_values（试运行 + 真实 mock
    渲染）与 test_jsonpath（变量行的「测试」按钮）。两处各写一遍必然漂移 ——
    尤其危险的是「体检」漏一处，那一处就是持久化 DoS 的入口。

    顺序是承重的：**先体检再编译再匹配**。re2 装不上（实测 ModuleNotFound），
    静态体检是唯一防线，放在匹配之后就晚了。

    ``label`` 覆盖错误文案前缀：默认 ``capture_rules[{var}]``（capture_values
    的存量文案逐字不变）；test_jsonpath 传 ``"测试"``，否则用户在「测试」按钮
    看到 ``capture_rules[]`` 会被误导去配捕获规则（规格 §8：文案必须面向用户，
    不得出现语境错位的内部表述）。
    """
    prefix = label if label is not None else f"capture_rules[{var}]"
    if len(str(pattern)) > MAX_PATTERN_LEN:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则长度 {len(str(pattern))} 超过 {MAX_PATTERN_LEN} 字符上限",
            key="errors.capture.regexTooLong",
            params={"p1": str(prefix), "p2": str(len(str(pattern))), "p3": str(MAX_PATTERN_LEN)},
        )
    # ⚠️ **运行时不再跑静态 ReDoS 判据**（第 24 轮架构结论）：静态判据六版全被打穿，
    # 而且会误杀（IP/kebab-case 等）。安全性由 `regex_isolated` 的**子进程 + 硬超时**
    # 保证；这里只做"能不能编译"的语法校验（编译不执行匹配，安全且文案友好）。
    from app.services.regex_isolated import regex_eval

    try:
        ensure_compilable_regex(str(pattern))
    except RegexRejected as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则非法：{e.reason}",
            key="errors.capture.regexInvalid",
            params={"p1": str(prefix), "p2": str(e.reason)},
        )
    except RecursionError:  # 双保险：ensure_compilable 已兜，防御实现漂移
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则嵌套层数过深，无法编译，请简化后重试",
            key="errors.capture.regexTooNested",
            params={"p1": str(prefix)},
        )
    checked: list[str] = []
    for v in values:
        if not isinstance(v, str):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"{prefix} 取到的是{_type_zh(v)}，正则只能作用于字符串",
                key="errors.capture.notString",
                params={"p1": str(prefix), "p2": str(_type_key(v))},
            )
        if len(v) > MAX_VALUE_LEN:
            # 报字符数而不是 KB：8000 字节整除 1024 得 7，说「7KB」会让用户
            # 以为阈值是 7168，实际是 8000 —— 排查时会怀疑是不是有 bug
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"{prefix} 的值超过 {MAX_VALUE_LEN} 字符，"
                "不支持正则捕获",
                key="errors.capture.valueTooLong",
                params={"p1": str(prefix), "p2": str(MAX_VALUE_LEN)},
            )
        checked.append(v)
    if not checked:
        return []
    results = regex_eval([
        {"pattern": str(pattern), "text": v, "kind": "search"} for v in checked
    ])
    out: list[Any] = []
    for r in results:
        if r.get("error"):
            # 超时/崩溃按"不匹配"处理（fail-closed），并留日志
            logger.warning("%s 的正则求值失败（%s），按不匹配处理",
                           prefix, r["error"])
            continue
        if not r.get("matched"):
            continue
        out.append(r["group1"] if r.get("has_groups") else r.get("group0"))
    return out


def apply_capture_regex_document(
    text: str, pattern: str, var: str, label: str | None = None
) -> list[Any]:
    """「只填正则」模式：在**整段零缩进规范文本 T** 上 ``finditer`` 取全部匹配。

    与 :func:`apply_capture_regex` 的分工是**承重的**（规格 §2.3）：

    ==========================  ==========================  ==========================
    模式                        取值函数                    一个值里的多处
    ==========================  ==========================  ==========================
    ``path + regex``（存量）    ``apply_capture_regex``     **只出 1 个**（``search``）
    ``只填 regex``（新）        本函数                      **全部取出**（``finditer``）
    ==========================  ==========================  ==========================

    为什么不共用一个函数：存量的「0/1/多命中」语义来自「JSONPath 命中多个**值**」，
    从来不是「一个值里抠多段」。把 ``search`` 换成 ``finditer`` 会与
    ``CaptureRule.regex`` 写明的「取第 1 个捕获组」矛盾，并让存量规则**静默**
    从单值变列表 —— 那是范围外的破坏性变更。**这里只做新模式，存量一个字不动。**

    与存量的另一处差别：**不受 ``MAX_VALUE_LEN`` 8000 限制**。实测 100 行结果
    ≈ 22000 字符，而行数上限默认 1000 ⇒ 8000 会把新模式挡死在真实数据上
    （规格 §6）。``MAX_PATTERN_LEN`` 8000（模式本身的长度）**仍然生效**。

    顺序是承重的：**先体检再编译再匹配** —— re2 装不上（实测 ModuleNotFound），
    静态体检是唯一的第一道防线，放在匹配之后就晚了。
    """
    prefix = label if label is not None else f"capture_rules[{var}]"
    if len(str(pattern)) > MAX_PATTERN_LEN:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则长度 {len(str(pattern))} 超过 {MAX_PATTERN_LEN} 字符上限",
            key="errors.capture.regexTooLong",
            params={"p1": str(prefix), "p2": str(len(str(pattern))), "p3": str(MAX_PATTERN_LEN)},
        )
    # 同 `apply_capture_regex`：运行时静态判据退役，安全由子进程硬超时保证。
    try:
        ensure_compilable_regex(str(pattern))
    except RegexRejected as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则非法：{e.reason}",
            key="errors.capture.regexInvalid",
            params={"p1": str(prefix), "p2": str(e.reason)},
        )
    try:
        rx = re.compile(str(pattern))
    except re.error:
        # 引擎原文含用户原串片段且不可操作（换版本就变），只报自己的话术
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则非法：{str(pattern)[:80]}"
            "（请检查括号、方括号、量词与分组名是否写对）",
            key="errors.capture.regexInvalidHint",
            params={"p1": str(prefix), "p2": str(str(pattern)[:80])},
        )
    except RecursionError:
        # 括号套 500 层（约 1000 字符，**在 8000 长度上限之内**）会让
        # re.compile 自己爆栈 —— 它不是 re.error，会一路逃成 500。
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{prefix} 的正则嵌套层数过深，无法编译，请简化后重试",
            key="errors.capture.regexTooNested",
            params={"p1": str(prefix)},
        )
    from app.services.regex_isolated import regex_eval

    res = regex_eval([{"pattern": str(pattern), "text": text, "kind": "finditer"}])
    r = res[0] if res else {"error": "no result"}
    if r.get("error"):
        logger.warning("%s 的正则求值失败（%s），按无匹配处理", prefix, r["error"])
        return []
    return list(r.get("matches") or [])


#: capture 的结果大小上限（第 44 轮 P1）。`canonical_text` 与 `expr.find` 的成本
#: 与结果大小线性相关，而它们**不在请求预算内**（预算只计 regex_eval）——
#: 实测 200 条 regex-only × 20 步 × 10MB 结果 = 73.4s，未认证可达。
#: 2MB 覆盖真实用法（HTTP 响应体默认上限 8MB，DB 结果通常远小于此）。
_MAX_CAPTURE_RESULT_BYTES = 2_000_000


def _result_size_exceeds(obj: Any, limit: int) -> bool:
    """**有界**遍历：估算序列化体积，超过 limit 立即返回 True。

    不调用 `json.dumps`（那本身是 O(size) 且要完整物化）；只数字符串/字节
    长度与容器元素数。超过 limit 后立刻返回，所以最坏成本是 O(limit)。
    """
    stack = [obj]
    size = 0
    while stack:
        cur = stack.pop()
        if isinstance(cur, str):
            size += len(cur)
        elif isinstance(cur, (bytes, bytearray)):
            size += len(cur)
        elif isinstance(cur, dict):
            # 第 45 轮 P1：**key 也要计入** —— 原来只数 value，30.9MB 的
            # "长 key + None value" 对象估算只有 1.92MB，直接绕过上限。
            size += 16 * len(cur) + sum(
                len(k) for k in cur if isinstance(k, str)
            )
            if size > limit:
                return True
            stack.extend(cur.values())
        elif isinstance(cur, (list, tuple)):
            size += 16 * len(cur)
            if size > limit:
                return True
            stack.extend(cur)
        else:
            # 标量（int/float/bool/None）：按 8 字节估，别用 16 —— 纯标量宽结构
            # （`range(62500)`）实际只有 426KB，用 16 会高估到 1MB 以上而误杀。
            size += 8
        if size > limit:
            return True
    return False


def capture_values(result_json: Any, capture_rules: list[dict] | None) -> dict[str, Any]:
    """按 capture_rules 从结果 JSON 提取变量值（三种填法，规格 §2）。

    ==========================  ==========================================
    模式                        语义
    ==========================  ==========================================
    只填 ``path``（存量）        JSONPath 取到的值直接当变量
    只填 ``regex``（2026-09-30 新）正则跑在整段零缩进规范文本 ``T`` 上，
                                ``finditer`` 取**全部**匹配
    两者都填（存量）             先 JSONPath 过滤，再对结果按正则过滤
    ==========================  ==========================================

    三条共用的 0/1/多语义（**存量口径，逐字未变**）：
    - 命中 0 个 → 变量值为 None（不报错，模板侧可见 null 便于排查）
    - 命中 1 个 → 取该值（保持原生类型）
    - 命中多个 → 返回值列表

    注意「path + 正则」模式下「一个值里的多处」**只出 1 个**（``search``），
    多命中只来自「JSONPath 命中多个值」—— 存量契约，见规格 §2.3。
    """
    bank: dict[str, Any] = {}
    if not capture_rules:
        return bank

    # 第 42 轮 P2：**运行期硬上限**。schema 只保护新数据，存量/ORM 直写可以
    # 带任意条数；每条规则的固定开销（JSONPath 解析）不在预算内 ——
    # 2000 条互异 path 实测 4.3s、20k 条 54s（未认证 `/mock` 可达）。
    # 超出部分按未命中（None）填充，保证模板变量存在（渲染成 null 而不是
    # undefined_variable），同时把最坏成本钉成常数。
    # ⚠️ 第 43 轮 P2-2：超限**直接 400**，不再静默截断。
    # 截断后溢出变量在 `/mock` 里会被 None 过滤掉 → 模板 `undefined_variable`
    # 500（与"渲染成 null"的承诺相反）；而且截断会绕过校验（P3-3）、
    # 重复变量名跨边界时还会把已捕获的值覆盖成 None（P3-2）。
    if not isinstance(capture_rules, list):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "capture_rules 必须是数组",
            key="errors.capture.notArray",
        )
    if len(capture_rules) > MAX_CAPTURE_RULES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"capture_rules 超过上限 {MAX_CAPTURE_RULES} 条"
            f"（实际 {len(capture_rules)} 条），请拆分到多个操作",
            key="errors.capture.tooMany",
            params={"p1": str(MAX_CAPTURE_RULES), "p2": str(len(capture_rules))},
        )
    # 第 44 轮 P1：结果大小也要有界 —— `canonical_text` / `expr.find` 的成本
    # 与结果大小线性相关且不在请求预算内（实测 73.4s/请求）。
    if _result_size_exceeds(result_json, _MAX_CAPTURE_RESULT_BYTES):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"捕获结果过大（超过 {_MAX_CAPTURE_RESULT_BYTES // 1_000_000}MB），"
            "本次请求失败；请缩小查询结果（加 LIMIT / 只选需要的列）",
            key="errors.capture.resultTooLarge",
            params={"p1": str(_MAX_CAPTURE_RESULT_BYTES // 1000000)},
        )

    _budget_skipped = [0]
    _text_cache: list[str | None] = [None]

    def _canonical_text() -> str:
        if _text_cache[0] is None:
            _text_cache[0] = canonical_text(result_json)
        return _text_cache[0]

    def _budget_gone() -> bool:
        from app.services.regex_isolated import request_budget_left

        left = request_budget_left()
        return left is not None and left <= 0

    for rule in capture_rules:
        if not isinstance(rule, dict):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "capture_rules 元素必须是对象",
                key="errors.capture.itemNotObject",
            )
        var = rule.get("var")
        path = rule.get("path")
        pattern = rule.get("regex")
        # ⚠️ 长度上限与 DB 列宽（`bank_variables.name VARCHAR(100)`）、
        # `schemas/bank.py::_VAR_NAME_MAX` **必须一致**：超长名字过校验后会在写回时
        # 被 DB 拒（DataError 1406），而写回是 best-effort —— **变量静默丢失**、
        # 调用方按"已写入"汇报（2026-10-16 全局审计）。
        # 运行期这道是给**存量规则**兜的：它们可能是本约束加上之前建的。
        _var_max = 100
        if (
            not var
            or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", str(var))
            or len(str(var)) > _var_max
        ):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"capture_rules 的 var 必须是合法变量名（字母/数字/下划线，"
                f"且不超过 {_var_max} 个字符），收到 {var!r}",
                key="errors.capture.badVar",
                params={"p1": str(_var_max), "p2": repr(var)},
            )
        # 2026-09-30：判据从「缺 path 就抛」改为「**两者都空**才抛」。
        # 空白串与 None 同义（前端会传空串，不能让它绕过判据）。
        has_path = bool(path and str(path).strip())
        has_regex = bool(pattern and str(pattern).strip())
        if not has_path and not has_regex:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"capture_rules[{var}] 的路径和正则至少要填一个",
                key="errors.capture.emptyRule",
                params={"p1": str(var)},
            )
        # 第 47 轮 P1：**昂贵校验必须放在预算短路之后**。
        # 第 41 轮曾要求"非法规则在预算耗尽时仍 400"，于是把 JSONPath 解析与
        # re.compile 放在短路之前 —— 结果是预算耗尽后**每条规则、每一步仍照付
        # 解析成本**（20 步 × 200 条互异长 path 实测 30–44s，预算只有 4s）。
        # 取舍：只保留 O(1) 的廉价校验（变量名/字段非空/长度）在短路之前；
        # 昂贵的解析/编译放短路之后 —— 预算耗尽时非法规则按未命中处理
        # （fail-closed），代价是"同一输入可能 400 或 None"，但墙钟有界。
        # 非法规则的主要拦截点在**保存期**（schema + 试跑），不是运行期。
        _rule_start = time.monotonic()
        _jp: str | None = None
        if has_path:
            _jp = str(path)
            if len(_jp) > 2000:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的 JSONPath 过长（{len(_jp)} 字符，上限 2000）",
                    key="errors.capture.jsonPathTooLong",
                    params={"p1": str(var), "p2": str(len(_jp))},
                )
        # 廉价校验的成本记账后判预算。
        account_request_work(time.monotonic() - _rule_start)
        if _budget_gone():
            # 第 39 轮 P1-2：预算耗尽后不再做任何解析/求值，直接 fail-closed。
            # 第 58 轮 P2-1：**不能覆盖**同 scope 内同名规则已捕获到的值 ——
            # 第 43 轮否决"超限截断"的理由正是"重复变量名会把已捕获值覆盖成
            # None"，短路路径不该重蹈。变量不存在时才补 None（保证模板有键）。
            if str(var) not in bank:
                bank[str(var)] = None
            _budget_skipped[0] += 1
            # 第 53 轮：把"被短路"的条数回报给客户端，否则它和"真没捕获到"同为 None。
            account_capture_skipped()
            continue
        # ---- 昂贵校验：预算还有余量才做（做完要记账，第 47 轮 P1）----
        _expr = None
        _t_parse = time.monotonic()
        if has_path:
            try:
                _expr = _cached_jsonpath_parse(_jp)
            except (JsonPathLexerError, JsonPathParserError) as e:
                # vendor-neutral（规格 §8）：解析器英文原文只进日志，不进响应体。
                # path 用 %r + 截断（换行可伪造日志行；2000 字符全量落日志无价值）
                logger.warning(
                    "capture JSONPath 解析失败 var=%r path=%r: %s",
                    var, str(path)[:200], str(e)[:200],
                )
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的 JSONPath 非法：{path}"
                    "（请检查括号、引号、点号与下标写法）",
                    key="errors.capture.badJsonPath",
                    params={"p1": str(var), "p2": str(path)},
                ) from None
            except RecursionError:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的 JSONPath 嵌套过深，无法解析，请简化",
                    key="errors.capture.jsonPathTooNested",
                    params={"p1": str(var)},
                ) from None
        if has_regex:
            try:
                re.compile(str(pattern))
            except re.error:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的正则非法：请检查括号、方括号与量词",
                    key="errors.capture.ruleRegexInvalid",
                    params={"p1": str(var)},
                ) from None
            except RecursionError:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的正则嵌套层数过深，请简化",
                    key="errors.capture.ruleRegexTooNested",
                    params={"p1": str(var)},
                ) from None
        account_request_work(time.monotonic() - _t_parse)
        if not has_path:
            # ---- 只填正则：输入是零缩进规范文本 T（用户预览里看到的那段）----
            _t_work = time.monotonic()
            try:
                text_t = _canonical_text()
            except RecursionError:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的结果嵌套过深，无法规范化，请简化",
                    key="errors.capture.resultTooNested",
                    params={"p1": str(var)},
                ) from None
            except CanonicalTextError as e:
                # 结果里有非法 UTF-8 的二进制列（MySQL VARBINARY / BLOB 的驱动映射）。
                # 转 4xx 而不是让它逃成 500：这条正则是「路径与正则至少填一个」里的
                # 正则那条路，用户能改（改成文本列、或给这条变量填个 path 绕开 T）。
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 无法在结果里匹配：{e}",
                    key="errors.capture.noMatch",
                    params={"p1": str(var), "p2": str(e)},
                ) from e
            account_request_work(time.monotonic() - _t_work)
            # 下面的 regex_eval 自记账，这里不再重复
            values = apply_capture_regex_document(
                text_t, str(pattern), str(var)
            )
        else:
            # 第 48 轮 P3（注释纠偏）：第 47 轮已把解析/编译移到预算短路**之后**，
            # 这里拿到的是上面刚解析好的 `_expr`；预算耗尽时根本走不到这一行。
            expr = _expr
            _t_work = time.monotonic()
            try:
                matches = expr.find(result_json) if result_json is not None else []
                values = [m.value for m in matches]
            except RecursionError:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的 JSONPath 求值嵌套过深，请简化",
                    key="errors.capture.jsonPathEvalTooNested",
                    params={"p1": str(var)},
                ) from None
            account_request_work(time.monotonic() - _t_work)
            # 可选正则：放在 JSONPath 之后、0/1/多命中之前（regex_eval 自记账）。
            # 第 58 轮 P3-1：用 `has_regex` 而不是裸 `if pattern:` —— 纯空白
            # regex 在 docstring/廉价校验里已按"没填"处理（strip 后为空），
            # 这里若仍当真正则执行，会与"空白串与 None 同义"的口径矛盾。
            if has_regex:
                values = apply_capture_regex(values, str(pattern), str(var))
        if not values:
            bank[str(var)] = None
        elif len(values) == 1:
            bank[str(var)] = values[0]
        else:
            bank[str(var)] = values
    if _budget_skipped[0]:
        # 第 40 轮 P3：短路必须可观测 —— 否则用户无法区分"没捕获到"与"被截断"。
        # 第 41 轮 P3：按 60s 限流（20 步请求会打 20 条几乎相同的日志）。
        _now = time.monotonic()
        if _now - _capture_budget_warn_at[0] >= 60.0:
            _capture_budget_warn_at[0] = _now
            logger.warning(
                "capture 预算耗尽：%d 条规则按未命中（None）处理；"
                "如需完整结果请拆分规则或调大 MOCKAPI_REGEX_REQUEST_BUDGET_S",
                _budget_skipped[0],
            )

    return bank


def split_captures(rules: list[dict] | None, result_json: Any) -> tuple[dict, dict, dict]:
    """按 scope 拆成 (bank, interface_writes, global_writes)；三者都是裸值 dict。
    bank 与 interface_writes 同内容（内存桶 vs 落库桶），global 单列。

    缺 scope 一律当 ``interface``（2026-10-13 裁决）：**必须**与 ``CaptureRule``
    的缺省值一致（``app/schemas/bank.py``）。不一致的后果不是报错，而是这条规则
    掉出所有桶 —— 模板照出 200，那处变量悄悄变 undefined（比报错更难查）。
    存量 JSON 的 bank/project 由迁移 0051 逐行改名为 interface/global，这里
    不再认旧值（守卫见 tests/test_bank_capture_regex.py 的两条缺省用例）。
    """
    # 第 44 轮 P3：上限必须是**每操作**，不是每桶 —— 原来先分桶再各自调用，
    # 200 interface + 200 global 会各处理 200（共 400），跨 scope 拆分就能绕过。
    # 类型检查也放在这里：原来非 dict 元素被静默丢弃。
    if rules is not None and not isinstance(rules, list):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "capture_rules 必须是数组",
            key="errors.capture.notArray",
        )
    rules = rules or []
    if len(rules) > MAX_CAPTURE_RULES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"capture_rules 超过上限 {MAX_CAPTURE_RULES} 条"
            f"（实际 {len(rules)} 条），请拆分到多个操作",
            key="errors.capture.tooMany",
            params={"p1": str(MAX_CAPTURE_RULES), "p2": str(len(rules))},
        )
    for _r in rules:
        if not isinstance(_r, dict):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "capture_rules 元素必须是对象",
                key="errors.capture.itemNotObject",
            )
    iface_rules = [r for r in rules if r.get("scope", "interface") == "interface"]
    global_rules = [r for r in rules if r.get("scope") == "global"]
    # 第 53 轮：未知 scope 的规则两个桶都不收（既有语义，**不改写回口径** ——
    # 历史 `project` 曾被 0051 改名为 global，贸然归 interface 会把变量写错层级），
    # 但**不能静默**：审计 D/B 都指出这类脏行零日志消失，模板里表现为静默 undefined。
    # 每次调用最多一行、最多列 10 个变量名，便于运维定位脏数据。
    _unknown_scope = [
        r for r in rules
        if r.get("scope", "interface") not in ("interface", "global")
    ]
    if _unknown_scope:
        _now = time.monotonic()
        if _now - _scope_warn_at[0] >= 60.0:
            _scope_warn_at[0] = _now
            logger.warning(
                "capture_rules 有 %d 条 scope 非法（只认 interface/global），已忽略：%r",
                len(_unknown_scope),
                [str(r.get("var"))[:40] for r in _unknown_scope][:10],
            )
    bank = capture_values(result_json, iface_rules)
    return bank, dict(bank), capture_values(result_json, global_rules)


def _db_outbound_policy() -> tuple[bool, list[str], str]:
    """读数据源出站策略：(私网总开关, 白名单, sqlite 数据目录)。

    读法与 http_fns.is_http_private_allowed 同款——同步短会话、库里已保存优先、
    异常 fail-closed（开关读不到按关）。这里刻意不引 async 读：策略读取必须在
    真正建连之前同步拿到结果，而本模块的既有异步调用链（mock 渲染、AI 辅助、
    步骤执行）都跑在事件循环里，同步短会话要丢到 to_thread 里去（见调用方），
    换成 async 读反而让"读取失败"的 fail-closed 语义多一层 loop 绑定风险。

    单独抽成函数是为了让测试能整体打桩：既有测试夹具清一色用 127.0.0.1 /
    localhost 假数据源（免外部服务），而安全默认就该拦下这些地址。
    """
    return (
        is_db_private_allowed(),
        get_db_allowlist(),
        get_sqlite_data_dir(),
    )


def _ds_connect_host(datasource: DataSource) -> str:
    """建连用守门时已解析并校验过的 IP，避免驱动二次 DNS（重绑定）。"""
    return getattr(datasource, "_outbound_ip", None) or datasource.host


async def _assert_datasource_outbound(datasource: DataSource, db_type: str) -> None:
    """建连前的出站守门：sqlite 查文件路径，其余查主机私网/白名单。

    必须发生在任何驱动 import/建连之前——判定放到连上之后就没意义了，
    而且"连上了再拒"等于已经替攻击者打通了到内网端口的往返。
    """
    allow_private, allowlist, data_dir = await asyncio.to_thread(_db_outbound_policy)
    try:
        if db_type == "sqlite":
            assert_sqlite_path_allowed(datasource.database_name or "", data_dir=data_dir)
        else:
            # host 留空时与驱动自身的兜底一致（redis 客户端默认连环回），
            # 判定的必须是"驱动真正会去连的那个地址"，不是数据源行里的空串。
            resolved = assert_host_allowed(
                datasource.host or "127.0.0.1", datasource.port or 0,
                allow_private=allow_private, allowlist=allowlist,
            )
            # 只有公网（allow_private=False）才钉 IP；私网放行时 resolved 为
            # None，让驱动按系统解析顺序回退（localhost 的 IPv6-first 场景）。
            datasource._outbound_ip = resolved
    except OutboundBlocked as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e


async def run_db_query(
    datasource: DataSource, sql: str, timeout_ms: int, max_rows: int,
    binds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在指定数据源上执行只读查询，返回 {"rows": [...], "row_count": n}。

    binds 不为空时做 :request.* / :response.* / :upstream.* 参数绑定
    （驱动层转义，防注入）；闸门校验时占位已先剥离，占位名不影响闸门判定。

    按 datasource.db_type 分发（normalize_db_type 归一化，未知类型 400
    带可用列表）：mysql→aiomysql（现状不动），postgres→asyncpg，
    sqlite→aiosqlite（database_name 即文件路径/:memory:），
    redis→redis-py（sql_text 即命令行，如 GET user:1；见 run_redis_query）。

    出站守门在本函数内、任何驱动建连之前执行（_assert_datasource_outbound）：
    本函数是所有数据源步骤的公共入口，redis 子路径也经此覆盖。
    """
    db_type = normalize_db_type(getattr(datasource, "db_type", None))
    await _assert_datasource_outbound(datasource, db_type)
    # redis 不走 SQL 闸门：sql_text 即命令行，走只读命令白名单（见 run_redis_query）
    if db_type == "redis":
        return await run_redis_query(datasource, sql, timeout_ms, max_rows)
    # 闸门按**真实数据源类型**走词法口径（反斜杠/`#` 的读法随方言而变）；
    # 保存期 lint 拿不到类型，走缺省的 MySQL 口径。
    clean_sql = validate_readonly_sql(sql, db_type)
    # 绑定占位按方言展开：mysql %(rb0)s / sqlite :rb0 / postgres $n。
    # postgres 的 bind_params 是位置 list（asyncpg 只认 $n 顺序传参）。
    if binds:
        clean_sql, bind_params = bind_sql_params(clean_sql, binds, db_type)
    else:
        bind_params: Any = [] if db_type == "postgres" else {}
    if db_type == "postgres":
        return await _run_pg_query(datasource, clean_sql, bind_params, timeout_ms, max_rows)
    if db_type == "sqlite":
        return await _run_sqlite_query(datasource, clean_sql, bind_params, timeout_ms, max_rows)
    return await _run_mysql_query(datasource, clean_sql, bind_params, timeout_ms, max_rows)


async def run_db_write(
    datasource: DataSource, sql: str, timeout_ms: int,
    binds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在指定数据源上执行写语句，返回 {"rows": [], "row_count": 影响行数}。

    - 先过 validate_write_sql（单条 DML，DDL/多语句拒绝）。
    - SELECT/WITH 开头 → 委托只读路径（读写同源调试，闸门口径不变）。
    - INSERT/UPDATE/DELETE → 按方言执行并 commit，返回驱动报告的影响行数。
    - redis 无写命令 → 400（只读白名单外一律拒绝）。
    - 出站守门与只读路径同位置、同口径：只守住 SELECT 而放过 UPDATE 等于
      把"能读不能写"这个闸门整体作废（读已经足够泄露，改只是更糟）。
    """
    db_type = normalize_db_type(getattr(datasource, "db_type", None))
    await _assert_datasource_outbound(datasource, db_type)
    if db_type == "redis":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "redis 仅允许只读命令，写入操作已拒绝",
            key="errors.step.redisReadOnly",
        )
    clean_sql = validate_write_sql(sql, db_type)
    # 骨架复用同一份实现（validate_write_sql 内部已经算过一次；这里重算是因为
    # 派发读分支要的是"这条语句到底是不是 SELECT/WITH"，而返回值只有 SQL 本身。
    # 两次扫描同源同口径，不会一处拒一处放）。
    skeleton = _gate_skeleton(clean_sql, db_type, "写 SQL 闸门拒绝")
    if skeleton.lstrip().upper().startswith(("SELECT", "WITH")):
        return await run_db_query(datasource, clean_sql, timeout_ms, 100, binds)
    if binds:
        clean_sql, bind_params = bind_sql_params(clean_sql, binds, db_type)
    else:
        bind_params: Any = [] if db_type == "postgres" else {}
    if db_type == "postgres":
        return await _run_pg_write(datasource, clean_sql, bind_params, timeout_ms)
    if db_type == "sqlite":
        return await _run_sqlite_write(datasource, clean_sql, bind_params, timeout_ms)
    return await _run_mysql_write(datasource, clean_sql, bind_params, timeout_ms)


async def _run_mysql_write(
    datasource: DataSource, clean_sql: str, bind_params: Any,
    timeout_ms: int,
) -> dict[str, Any]:
    """mysql 写执行体：aiomysql 即建即用，执行后显式 commit。

    init_command 把会话 sql_mode pin 住（_mysql_init_command）；pin 失败会让 connect
    抛，被下面那道 except 接成脱敏 400——不 pin 的后果见 _mysql_init_command 的注释。
    """
    import aiomysql

    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    target = f"datasource={datasource.id}({datasource.host}:{datasource.port}/{datasource.database_name})"
    try:
        conn = await asyncio.wait_for(
            aiomysql.connect(
                host=_ds_connect_host(datasource),
                port=int(datasource.port or 3306),
                user=datasource.username,
                password=decrypt_secret(datasource.password_enc),
                db=datasource.database_name,
                connect_timeout=int(timeout_s),
                init_command=_mysql_init_command(),
            ),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        logger.warning("数据源连接超时（%ss）：%s", timeout_s, target)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"连接数据源超时（{timeout_s}s）",
            key="errors.step.connectTimeout",
            params={"p1": str(timeout_s)},
        )
    except Exception as e:  # noqa: BLE001 —— 原文只进日志（P1-2 脱敏）
        logger.warning(
            "数据源连接失败：%s err=%s: %s", target, type(e).__name__, e
        )
        raise _masked_db_error()
    try:
        cur = await asyncio.wait_for(conn.cursor(), timeout=timeout_s)
        if bind_params:
            affected = await asyncio.wait_for(
                cur.execute(clean_sql, bind_params), timeout=timeout_s)
        else:
            affected = await asyncio.wait_for(
                cur.execute(clean_sql), timeout=timeout_s)
        await asyncio.wait_for(conn.commit(), timeout=timeout_s)
        return {"rows": [], "row_count": int(affected or 0)}
    except asyncio.TimeoutError:
        logger.warning(
            "数据源写入超时（%ss）：%s sql=%s", timeout_s, target, log_safe(clean_sql)
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"写入超时（{timeout_s}s），请调大 timeout_ms",
            key="errors.step.writeTimeoutHint",
            params={"p1": str(timeout_s)},
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源写入执行失败：%s sql=%s err=%s: %s",
            target, log_safe(clean_sql), type(e).__name__, log_safe(e, 300),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "写入执行失败（详情见服务端日志）",
            key="errors.step.writeFailed",
        )
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


async def _run_pg_write(
    datasource: DataSource, clean_sql: str, bind_params: Any,
    timeout_ms: int,
) -> dict[str, Any]:
    """postgres 写执行体：asyncpg 即建即用，状态串尾段即影响行数。"""
    try:
        import asyncpg
    except ImportError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "postgres 数据源需要 asyncpg 驱动（pyproject 已声明，请安装依赖）",
            key="errors.step.missingAsyncpgDriver",
        )
    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    target = f"datasource={datasource.id}({datasource.host}:{datasource.port}/{datasource.database_name})"
    args = list(bind_params) if bind_params else []
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(
                host=_ds_connect_host(datasource),
                port=int(datasource.port or 5432),
                user=datasource.username,
                password=decrypt_secret(datasource.password_enc),
                database=datasource.database_name,
                timeout=timeout_s,
            ),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        logger.warning("数据源连接超时（%ss）：%s", timeout_s, target)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"连接数据源超时（{timeout_s}s）",
            key="errors.step.connectTimeout",
            params={"p1": str(timeout_s)},
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001 —— 原文只进日志（P1-2 脱敏）
        logger.warning("数据源连接失败：%s err=%s: %s", target, type(e).__name__, e)
        raise _masked_db_error()
    try:
        try:
            status = await asyncio.wait_for(
                conn.execute(clean_sql, *args, timeout=timeout_s), timeout=timeout_s
            )
        except asyncio.TimeoutError:
            logger.warning(
                "数据源写入超时（%ss）：%s sql=%s", timeout_s, target, log_safe(clean_sql)
            )
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"写入超时（{timeout_s}s），请调大 timeout_ms",
                key="errors.step.writeTimeoutHint",
                params={"p1": str(timeout_s)},
            )
        try:
            affected = int(str(status).split()[-1])
        except (ValueError, IndexError):
            affected = 0
        return {"rows": [], "row_count": affected}
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源写入执行失败：%s sql=%s err=%s: %s",
            target, log_safe(clean_sql), type(e).__name__, log_safe(e, 300),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "写入执行失败（详情见服务端日志）",
            key="errors.step.writeFailed",
        )
    finally:
        try:
            await conn.close()
        except Exception:  # noqa: BLE001
            pass


async def _run_sqlite_write(
    datasource: DataSource, clean_sql: str, bind_params: Any,
    timeout_ms: int,
) -> dict[str, Any]:
    """sqlite 写执行体：aiosqlite 直连，执行后显式 commit。

    超时语义与查询路径相同（aiosqlite 的 timeout 是 busy 等待不是语句超时，
    wait_for 打断不了工作线程里的操作），所以"到点做了什么"那段文案走同一个
    helper，见 _sqlite_timeout_error。commit 与 execute 走同一个 FIFO 队列，必须
    一样包上 wait_for：裸 await 会排在在飞操作后面无界等待，连超时错误都不会有。

    **两处的中断待遇不同，这是有意的**：
    - execute 超时 → `await _sqlite_interrupt(db)`。为什么在 close() 之前、
      为什么不会误伤后续语句，见 _run_sqlite_query 的 docstring（第 1、2 条）。
      这一支的副作用是好的：commit 排在语句之后，语句这层超时直接返回错误，
      commit 根本轮不到 —— 无条件成立的是"不会提交"；再往下"没有落库"还依赖
      写闸门只放行单条事务性 DML（推导见 _sqlite_timeout_error），已用真文件
      逐行数过：超时后 dst 表 0 行。
    - commit 超时 → **不调**。中断进行中的 COMMIT **可能**让这次写入的结果
      无法确定 —— 官方文档只对 "INSERT/UPDATE/DELETE **in an explicit
      transaction**" 承诺整笔回滚，对 COMMIT 一个字都没提，那是**无文档保证**，
      不是"一定不可知"；而让它跑完，状态是确定的：close() 之后要么提交了
      要么回滚了。下面 action="提交" 那句"可能已生效、重试前先确认"正是拿这个
      确定性换来的，中断 commit 等于把一个确定的中间态换成不确定的那个。
      （顺带一提：sqlite3_interrupt 的官方语义是"调用时没有语句在跑就是空操作"，
      而 COMMIT 正在跑，所以那一调是会生效的——所以"不调"必须是自觉的选择，
      不是碰巧。测试由 tests/test_step_timeout.py 里
      test_sqlite_interrupt_called_exactly_once_before_close 的 write-commit 那一格
      钉住，理由与裁定 1 的整段推导写在那条用例的 docstring 里。）
    """
    import aiosqlite

    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    db_path = datasource.database_name or ":memory:"
    target = f"datasource={datasource.id}(sqlite:{db_path})"
    try:
        async with aiosqlite.connect(db_path, timeout=timeout_s) as db:
            try:
                if bind_params:
                    cursor = await asyncio.wait_for(
                        db.execute(clean_sql, bind_params), timeout=timeout_s
                    )
                else:
                    cursor = await asyncio.wait_for(
                        db.execute(clean_sql), timeout=timeout_s
                    )
            except asyncio.TimeoutError:
                await _sqlite_interrupt(db)
                raise _sqlite_timeout_error(
                    timeout_s, target, clean_sql, action="写入")
            affected = cursor.rowcount if cursor.rowcount is not None else 0
            try:
                await asyncio.wait_for(db.commit(), timeout=timeout_s)
            except asyncio.TimeoutError:
                # 这里**不调** _sqlite_interrupt，理由见上面的 docstring。
                # 日志里 sql=COMMIT：能看出是卡在提交上，而不是笼统的"写入超时"。
                # action="提交" 的文案与 execute 那支不同：报错时这次写入可能已经
                # 落库（close() 会等 COMMIT 跑完），必须提示重试前先确认。
                raise _sqlite_timeout_error(
                    timeout_s, target, "COMMIT", action="提交")
            return {"rows": [], "row_count": int(affected)}
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源写入执行失败：%s sql=%s err=%s: %s",
            target, log_safe(clean_sql), type(e).__name__, log_safe(e, 300),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "写入执行失败（详情见服务端日志）",
            key="errors.step.writeFailed",
        )


async def _run_mysql_query(
    datasource: DataSource, clean_sql: str, bind_params: Any,
    timeout_ms: int, max_rows: int,
) -> dict[str, Any]:
    """mysql 执行体：aiomysql 即建即用（MVP 现状，不做长驻连接池）。

    init_command 把会话 sql_mode pin 住（_mysql_init_command）。读路径同样必须 pin：
    "SELECT ... ; DROP TABLE t" 在这里就是完整的一条注入链，pin 失败由下面那道
    except 接成脱敏 400（fail-closed）。
    """
    import aiomysql

    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    target = f"datasource={datasource.id}({datasource.host}:{datasource.port}/{datasource.database_name})"
    try:
        conn = await asyncio.wait_for(
            aiomysql.connect(
                host=_ds_connect_host(datasource),
                port=int(datasource.port or 3306),
                user=datasource.username,
                password=decrypt_secret(datasource.password_enc),
                db=datasource.database_name,
                connect_timeout=int(timeout_s),
                init_command=_mysql_init_command(),
            ),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        logger.warning("数据源连接超时（%ss）：%s", timeout_s, target)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"连接数据源超时（{timeout_s}s）",
            key="errors.step.connectTimeout",
            params={"p1": str(timeout_s)},
        )
    except Exception as e:  # noqa: BLE001 —— 连接错误转 400，原文只进日志（P1-2 脱敏）
        # 密文无效（加密密钥变更）也在这里暴露：单列日志便于与普通连接失败区分
        logger.warning(
            "数据源连接失败：%s err=%s: %s", target, type(e).__name__, e
        )
        raise _masked_db_error()
    try:
        cur = await asyncio.wait_for(conn.cursor(), timeout=timeout_s)
        if bind_params:
            await asyncio.wait_for(cur.execute(clean_sql, bind_params), timeout=timeout_s)
        else:
            await asyncio.wait_for(cur.execute(clean_sql), timeout=timeout_s)
        # 2026-09-30：100 → 1000。与 schema 的 max_rows 默认值一致（规格 §6.1）。
        # 只改 schema 会漏这里 —— max_rows 传 0/None 时界面显示 1000 而实际按
        # 100 静默走，用户拿到的行数对不上且没有任何提示。
        rows_raw = await asyncio.wait_for(cur.fetchmany(max_rows or 1000), timeout=timeout_s)
        columns = [c[0] for c in cur.description or []]
        rows = [dict(zip(columns, row)) for row in rows_raw]
        return {"rows": rows, "row_count": len(rows)}
    except asyncio.TimeoutError:
        logger.warning(
            "数据源查询超时（%ss）：%s sql=%s", timeout_s, target, log_safe(clean_sql)
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"查询超时（{timeout_s}s），请优化 SQL 或调大 timeout_ms",
            key="errors.step.queryTimeoutHint",
            params={"p1": str(timeout_s)},
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源查询执行失败：%s sql=%s err=%s: %s",
            target, log_safe(clean_sql), type(e).__name__, log_safe(e, 300),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "查询执行失败（详情见服务端日志）",
            key="errors.step.queryFailed",
        )
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


async def _run_pg_query(
    datasource: DataSource, clean_sql: str, bind_params: Any,
    timeout_ms: int, max_rows: int,
) -> dict[str, Any]:
    """postgres 执行体：asyncpg 即建即用（与 mysql 同姿态，不做池）。

    asyncpg 占位只认 $1/$2 位置风格，参数按顺序传 *args；asyncpg 无
    fetchmany(n) 语义，用 fetch(..., timeout=...) 后 Python 侧切片到 max_rows。
    """
    try:
        import asyncpg
    except ImportError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "postgres 数据源需要 asyncpg 驱动（pyproject 已声明，请安装依赖）",
            key="errors.step.missingAsyncpgDriver",
        )
    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    target = f"datasource={datasource.id}({datasource.host}:{datasource.port}/{datasource.database_name})"
    args = list(bind_params) if bind_params else []
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(
                host=_ds_connect_host(datasource),
                port=int(datasource.port or 5432),
                user=datasource.username,
                password=decrypt_secret(datasource.password_enc),
                database=datasource.database_name,
                timeout=timeout_s,
            ),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        logger.warning("数据源连接超时（%ss）：%s", timeout_s, target)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"连接数据源超时（{timeout_s}s）",
            key="errors.step.connectTimeout",
            params={"p1": str(timeout_s)},
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001 —— 原文只进日志（P1-2 脱敏）
        logger.warning("数据源连接失败：%s err=%s: %s", target, type(e).__name__, e)
        raise _masked_db_error()
    try:
        try:
            records = await asyncio.wait_for(
                conn.fetch(clean_sql, *args, timeout=timeout_s), timeout=timeout_s
            )
        except asyncio.TimeoutError:
            logger.warning(
                "数据源查询超时（%ss）：%s sql=%s", timeout_s, target, log_safe(clean_sql)
            )
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"查询超时（{timeout_s}s），请优化 SQL 或调大 timeout_ms",
                key="errors.step.queryTimeoutHint",
                params={"p1": str(timeout_s)},
            )
        # 2026-09-30：100 → 1000，同上一处（规格 §6.1 的「连带点」两处都要改）
        sliced = list(records)[: (max_rows or 1000)]
        return {"rows": [dict(r) for r in sliced], "row_count": len(sliced)}
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源查询执行失败：%s sql=%s err=%s: %s",
            target, log_safe(clean_sql), type(e).__name__, log_safe(e, 300),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "查询执行失败（详情见服务端日志）",
            key="errors.step.queryFailed",
        )
    finally:
        try:
            await conn.close()
        except Exception:  # noqa: BLE001
            pass


async def _sqlite_interrupt(conn) -> None:
    """向驱动请求中断在飞的那条 sqlite 语句；**绝不把异常抛出去**。

    为什么必须有这个函数（而不是就地 `await db.interrupt()`）：
    中断接口自己会抛（连接已经关了、驱动状态不对、Py 侧包装出意外异常）。
    一旦让它冒出去，冒出去的就不是"查询超时"而是一条用户看不懂的驱动异常——
    "超时"那句话里"发生了什么 / 怎么调 timeout_ms / 写入可能没落库"全丢了。
    超时错误是这一层唯一要交给用户的东西，中断只是尽力而为的补救动作，
    补救失败不许顶掉主错误。所以这里只记一条 debug，不 re-raise。

    为什么**故意不**给它包 wait_for（对比同文件里其它 await 都包了）：
    wait_for 超时只会把这次中断请求自己掐掉，工作线程里的语句照跑到底，
    于是"代码里处理了超时"与"实际没中断"效果完全一样，却多了一层假象。
    代价是：万一驱动的中断调用本身卡住，这一步会多等一会儿。
    取这个代价是划算的——实测真 aiosqlite 0.20.0 的 interrupt() 是
    `return self._conn.interrupt()`（core.py:228-230），**同步直调、不走 FIFO
    队列**，实测 40 轮一次都没卡过。测试侧由
    test_sqlite_interrupt_await_is_never_wrapped_in_wait_for 反向钉住。
    """
    try:
        await conn.interrupt()
    except Exception as e:  # noqa: BLE001 —— 见上：绝不能盖掉超时错误
        # 只记异常类型，不记 e：sqlite 的异常消息可能带上 SQL 原文
        logger.debug("sqlite 中断请求未生效（不影响超时错误本身）：%s", type(e).__name__)


def _sqlite_timeout_error(
    timeout_s: float, target: str, clean_sql: str, *,
    action: Literal["查询", "写入", "提交"] = "查询",
) -> AppError:
    """sqlite {查询/写入/提交}超时的文案与日志（四个 await 点共用一份）。

    为什么单独立一个函数：四个 await 点（查询 execute/fetchmany、写 execute/commit）
    的**超时语义**完全一样——wait_for 都会在 timeout_s 处抛错，语句层的都会
    先发一次中断请求——所以"到点做了什么"那段共用一份；分开写迟早只改一处，
    于是两条路径说法不一致。写路径此前就自己留着一份「写入超时（0.1s），请调大
    timeout_ms」。action 是 Literal 而非自由字符串：拼错字（例如"写人"）应该
    在类型层就被看见，而不是掉进 else 拿到一段"查询"的文案。
    注意 action 是"同一件事的两种说法"里的一层，不是可配置的文案表：只有"提交"
    一支是单独写的（见下），另两支共用正文。

    三处输出（写进日志的那份 + 查询·写入文案 + 提交文案）由同一个 body 变量
    拼出来，共享骨架 `shared` 是**同一段字符串**而不是"希望一致"的两段。
    上一轮三份各写各的，说法慢慢漂开，而文案漂移是静默的。

    为什么"提交"必须单独说（这是本 helper 里唯一不对称的一支）：
    execute 的超时会发中断请求，commit 的**不会**。理由不是"漏了"，是
    "不能"：中断进行中的 COMMIT **可能**让这次写入的结果无法确定——官方文档
    只对 "INSERT/UPDATE/DELETE **in an explicit transaction**" 承诺整笔回滚，
    对 COMMIT 一个字都没提，那是**无文档保证**（不是"一定不可知"）；
    而让它跑完，状态是确定的——close() 之后
    要么提交了要么回滚了。同理报错时数据可能已经落库：错误是在"等 commit 返回"
    这一刻抛的，随后 `async with` 退出的 close() 仍会等 COMMIT 跑完，于是出现
    "调用方拿到错误、数据已经生效"的中间态。实测真 aiosqlite + 真
    Connection.commit：wait_for(commit, 0.1) 在 0.10s 抛错，close() 等它跑完，
    rows=1、数据已落库。对非幂等写入（自增键 INSERT、累加 UPDATE、扣库存），
    不提示"可能已生效"就是引导用户重试 → 重复写入。
    同理 advice 也要换：提交卡住时 SQL 早已跑完，「优化这条 SQL」一点用没有；
    提交耗时通常远小于语句本身（实测 3M 行 insert 0.566s / commit 0.005s），
    该指向事务大小与磁盘 I/O。
    反过来，写入的**语句层**超时恰恰是确定的：commit 排在语句之后，语句这层
    一超时就直接返回错误，commit 根本轮不到，close() 前从未提交过——所以那一支
    可以说"这次写入没有落库"（实测 600 万行 INSERT...SELECT 配 0.3s，调与不调
    interrupt，dst 表都是 0 行）。两句方向相反，说反了就是把用户推向重复写入。

    为什么这么写文案（每句的因果都是实测的，不是推断）：
    1. asyncio.wait_for 确实在 timeout_s 处抛 TimeoutError —— **错误是有的**，
       所以不能说"限制不生效"（那等于宣称连报错都没有，同样是骗人）；
    2. 语句层超时走 aiosqlite Connection.interrupt（core.py:228），在 close()
       之前直调、不进 FIFO 队列。实测同样配 0.3s 的 4000 万行递归 CTE：
       不调实等 4.4s，调了实等 0.30s。**所以"调大 timeout_ms 无效"这句上一轮
       的话已经作废**——调大现在真的会多给这条语句一段时间（跑得完就能跑完）；
    3. 中断是**尽力而为**，措辞只能是"已尝试发出中断请求"而不是"已发出/已中断"：
       一层是官方文档明说的不保证——语句快跑完时可能没机会停下、继续跑完；实测
       也有超调（randomblob 64MB x 8 配 0.3s 实等 0.47s）。另一层是本实现自己
       的：_sqlite_interrupt 把驱动的异常吞掉了，所以**万一 interrupt() 抛了，
       请求其实没发出去**，文案不能断言"已发出"。VACUUM / 大排序 / 建索引 /
       integrity_check / GROUP BY 在 sqlite 3.45.3 上实测都停下来了，但不能
       因此向用户承诺 100%；
    4. 查询/写入那一支：唯一能真正缩短等待的还是让语句本身跑得更快 ——
       "请优化 SQL"这半句必须留着，它是真的（少读少写、加上限）；
    5. 连接正常关闭、线程不残留（close() 的 finally 里 _stop_running() 保证
       线程退出；实测 40 轮 interrupt 压测后残留线程 0 个，且 close() 一次都
       没抛异常盖掉超时错误）——这点要说清，否则用户会以为有连接堆积。
    错误码沿用 BAD_REQUEST，与 mysql / postgres / redis 的超时分支保持一致。
    """
    effective_ms = int(round(timeout_s * 1000))
    # 日志与正文说同一件事、同一精度：正文说"一般接近该值、可能略超"，
    # 日志就不许用更松的"实际等待不可控"——运维看日志，不能读到比用户更含糊的说法。
    if action == "提交":
        # 提交不中断：这一支要先把"为什么不中断"讲清楚，否则"有没有被中断"
        # 对用户是黑箱，而他们恰恰最需要知道（决定要不要先查数据再重试）。
        # 措辞是"可能无法确定"而不是"会不可知"：官方文档只对
        # "INSERT/UPDATE/DELETE **in an explicit transaction**" 承诺整笔回滚，
        # 对 COMMIT 一个字都没提——那是**无文档保证**，不是"一定会不可知"。
        action_part = (
            "不对提交发中断请求——中断进行中的提交可能让这次写入的结果无法确定；"
            "所以提交一定会跑完、关闭连接前要等它，实际等待取决于提交本身。"
        )
        advice = (
            "这次写入可能已经生效，重试前请先确认数据（非幂等写入会写重）；"
            "优化这条 SQL 对提交没用，想缩短提交时间请减小事务批次或检查磁盘 I/O。"
        )
    else:
        action_part = (
            "已尝试向 sqlite 驱动发出中断请求，语句通常随即停下，"
            "实际等待一般接近该值；个别语句不保证立刻停下（快跑完时可能继续跑完），"
            "可能略超该值。"
        )
        # 写入的语句层超时 = commit 还没轮到 = 不会提交。写闸门只放行单条
        # INSERT/UPDATE/DELETE/REPLACE（validate_write_sql：DDL 与多语句都拒），
        # 都是事务性 DML，被中断后 sqlite 会把已做的改动一并回滚
        # （官方文档对 explicit transaction 里的 DML 明确承诺这一点），
        # 所以这一支敢说"没有落库"。无条件成立的那半句是"不会提交"。
        advice = (
            "写路径的提交排在语句之后，这一步超时时还没走到提交；"
            "sqlite 会把这条语句已做的改动一并回滚，所以这次写入没有落库；"
            if action == "写入" else ""
        ) + "想让等待变短只能优化这条 SQL、减少读写量。"
    # 共享骨架：三处输出逐字相同的一段
    shared = (
        "调大 timeout_ms 才能让它跑得完；"
        "连接会正常关闭，不会有连接堆积；"
        "需要不依赖尽力而为中断的硬超时请改用 mysql / postgres / redis 数据源。"
    )
    body = (
        f"sqlite {action}未在 {effective_ms}ms 内返回；"
        f"{action_part}{shared}{advice}"
    )
    logger.warning(
        "%s sql=%s target=%s", body, log_safe(clean_sql), target,
    )
    return AppError(ErrorCode.BAD_REQUEST, body)


async def _run_sqlite_query(
    datasource: DataSource, clean_sql: str, bind_params: Any,
    timeout_ms: int, max_rows: int,
) -> dict[str, Any]:
    """sqlite 执行体：aiosqlite 直连本地文件/:memory:（免外部服务）。

    database_name 即 sqlite 路径（":memory:" 走内存库）。aiosqlite 用
    :rb0 具名占位（sqlite3 paramstyle=named），参数透传 dict 由驱动转义。

    超时语义（与其它三类数据源不同，细节见 _sqlite_timeout_error）：
    aiosqlite 的 connect(timeout=) 是 sqlite 的 busy 等待超时，不是语句超时；
    下面的 asyncio.wait_for 只取消 await，不中断工作线程里那条语句。所以两处
    await 都在抛错前先 `await _sqlite_interrupt(db)`：
      1. **必须排在 close() 之前**。close() 是 put_nowait 进**同一个 self._tx
         队列**的（core.py:171 → _execute），会排在在飞语句后面；先 close 再
         interrupt，interrupt 就变成对一条已经没人等的语句发信号，等于没做。
      2. **不会误伤后面的语句**。sqlite3_interrupt 的官方语义：调用时若没有
         语句在跑就是空操作（实测：空闲时 interrupt 之后再写再读，2 行都在，
         没有被牵连）；而这里发出去时那条语句一定还在跑（它正是我们超时的那条），
         之后我们立刻 raise，不会再发新语句。
      3. **fetchmany 那处也要调**。CPython 的 sqlite3 在 execute() 里只 step
         一次，剩下的行是后面 fetchmany 逐步 step 出来的，驱动还在流式吐行。
         实测 2000 万行流式查询：execute 用时 0.0007s，fetchmany 配 0.1s，
         不调 interrupt 实等 6.1s、调了实等 0.11s。
      4. 中断是尽力而为，不保证成功（官方文档：快跑完的语句可能不停；
         驱动一抛异常时请求其实没发出去，见 _sqlite_interrupt），
         所以文案口径是"已尝试发出中断请求"，见 _sqlite_timeout_error。
    """
    import aiosqlite

    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    db_path = datasource.database_name or ":memory:"
    target = f"datasource={datasource.id}(sqlite:{db_path})"
    try:
        async with aiosqlite.connect(db_path, timeout=timeout_s) as db:
            db.row_factory = aiosqlite.Row
            try:
                if bind_params:
                    cursor = await asyncio.wait_for(
                        db.execute(clean_sql, bind_params), timeout=timeout_s
                    )
                else:
                    cursor = await asyncio.wait_for(
                        db.execute(clean_sql), timeout=timeout_s
                    )
            except asyncio.TimeoutError:
                await _sqlite_interrupt(db)
                raise _sqlite_timeout_error(timeout_s, target, clean_sql)
            try:
                # 2026-09-30：100 → 1000，同上（SQLite 分支，计划与规格 §6.1
                # 只点了 MySQL/PG 两处，实际这里也有一个同样的硬编码兜底）
                rows_raw = await asyncio.wait_for(
                    cursor.fetchmany(max_rows or 1000), timeout=timeout_s
                )
            except asyncio.TimeoutError:
                await _sqlite_interrupt(db)
                raise _sqlite_timeout_error(timeout_s, target, clean_sql)
            return {"rows": [dict(r) for r in rows_raw], "row_count": len(rows_raw)}
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "数据源查询执行失败：%s sql=%s err=%s: %s",
            target, log_safe(clean_sql), type(e).__name__, log_safe(e, 300),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "查询执行失败（详情见服务端日志）",
            key="errors.step.queryFailed",
        )


async def run_redis_query(
    datasource: DataSource, command: str, timeout_ms: int, max_rows: int,
) -> dict[str, Any]:
    """redis 只读查询：sql_text 即命令行（如 GET user:1 / HGETALL cfg）。

    安全：
    - 命令头必须在 _REDIS_READONLY_CMDS 白名单，否则 400（SET/DEL/EVAL 等一律拒绝）
    - database_name 即 db index（默认 0）；password_enc 为空则无密码
    - 驱动原文只进日志，对外脱敏（P1-2 同口径）
    返回 {"rows": [...], "row_count": n}，与 SQL 路径同形，便于 capture_rules 复用。
    """
    import shlex

    try:
        parts = shlex.split(command or "")
    except ValueError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "redis 命令解析失败（引号不配对）",
            key="errors.step.redisParseFailed",
        )
    if not parts:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "redis 命令不能为空（如 GET user:1）",
            key="errors.step.redisCommandEmpty",
        )
    cmd = parts[0].upper()
    if cmd not in _REDIS_READONLY_CMDS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"redis 仅允许只读命令（{cmd} 已拒绝）；可用：GET/HGETALL/LRANGE/SMEMBERS/ZRANGE/TTL 等",
            key="errors.step.redisCommandDenied",
            params={"p1": str(cmd)},
        )
    timeout_s = max(0.1, min(timeout_ms or 5000, 30_000) / 1000)
    target = f"datasource={datasource.id}(redis:{datasource.host}:{datasource.port or 6379})"
    try:
        import redis.asyncio as aioredis
    except ImportError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "redis 数据源需要 redis 驱动（pyproject 已声明，请安装依赖）",
            key="errors.step.missingRedisDriver",
        )
    try:
        password = None
        try:
            password = decrypt_secret(datasource.password_enc) or None
        except Exception:
            password = None
        client = aioredis.Redis(
            host=_ds_connect_host(datasource),
            port=int(datasource.port or 6379),
            db=int(datasource.database_name or 0) if str(datasource.database_name or "0").isdigit() else 0,
            password=password,
            socket_timeout=timeout_s,
            decode_responses=True,
        )
        try:
            raw = await asyncio.wait_for(
                client.execute_command(*parts), timeout=timeout_s
            )
        finally:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass
    except AppError:
        raise
    except asyncio.TimeoutError:
        logger.warning("redis 查询超时（%ss）：%s cmd=%s", timeout_s, target, cmd)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"查询超时（{timeout_s}s）",
            key="errors.step.queryTimeout",
            params={"p1": str(timeout_s)},
        )
    except Exception as e:  # noqa: BLE001 —— 原文只进日志（P1-2 脱敏）
        logger.warning("redis 查询失败：%s cmd=%s err=%s: %s", target, cmd, type(e).__name__, e)
        raise _masked_db_error()
    # 归一成 rows 同形：标量→单行单列；list→多行；dict/hash→单行多列
    if raw is None:
        rows: list[dict] = []
    elif isinstance(raw, dict):
        rows = [dict(raw)]
    elif isinstance(raw, (list, tuple)):
        # 2026-09-30：100 → 1000，同上（Redis 分支，计划与规格 §6.1 未列出）
        rows = [{"value": v} for v in list(raw)[: (max_rows or 1000)]]
    else:
        rows = [{"value": raw}]
    return {"rows": rows, "row_count": len(rows)}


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
            key="errors.step.httpHeadersNotObject",
        )
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(v, (str, int, float, bool)):
            out[str(k)] = str(v)
        # 嵌套结构/None 值直接丢弃：宁可少一个头，不能 500
    return out or None


def _http_request_sync(
    op: BankOperation, timeout_s: float, plan: HttpBodyPlan,
) -> dict[str, Any]:
    """同步 HTTP 执行体（跑在 to_thread 里）。

    ``plan`` 由调用方（异步侧）按 ``http_body_format`` 备好：本函数**不碰
    session、不读格式列**，只负责把计划变成 httpx 的入参。拆开是为了让「按格式
    准备」可单测（见 ``http_body.build_http_body_plan``），也为了守住「同步执行体
    无 DB 依赖」这条契约。
    """
    import socket as _socket
    from urllib.parse import urlparse as _urlparse, urlunparse as _urlunparse

    from app.template.functions.http_fns import _is_private

    url = op.http_url or ""
    if not _safe_url(url):
        # 报错带上后端实际解析到的 IP：用户本机 DNS 与服务器 DNS 不一致是常见误报源
        resolved = ""
        try:
            from urllib.parse import urlparse as _urlparse2

            _h = _urlparse2(url).hostname
            if _h:
                resolved = f"（后端解析到 {_socket.gethostbyname(_h)}）"
        except Exception:
            resolved = ""
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"http_url 不合法或指向私网地址{resolved}（复用 mock 引擎 SSRF 防护）",
            key="errors.step.httpUrlInvalidReason",
            params={"p1": str(resolved)},
        )
    method = (op.http_method or "GET").upper()
    headers = _normalize_headers(op.http_headers) or {}
    # P1-4：复用 http_fns 的明文 http 钉 IP 逻辑，消除 DNS 重绑（TOCTOU）窗口；
    # https 保持 httpx 默认（重绑窗口由 TLS 证书校验兜底）。
    # 白名单复验与 `http_fns.http_request` 共用 private_pin_allowed：原先这里只判
    # `_is_private(ip)` 就拒，导致运维显式开的私网白名单**对明文 http 静默失效**
    # （`_safe_url` 已放行的白名单 host，到这里又被拒）。
    eff_url = url
    parsed = _urlparse(url)
    if parsed.scheme == "http" and parsed.hostname:
        try:
            ip = _socket.gethostbyname(parsed.hostname)
        except OSError:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"域名无法解析：{parsed.hostname}",
                key="errors.ssrf.unresolvedHost",
                params={"p1": str(parsed.hostname)},
            )
        if _is_private(ip) and not private_pin_allowed(ip, parsed.hostname):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"http_url 指向私网地址 {ip}（SSRF 防护）",
                key="errors.step.httpUrlPrivateAddress",
                params={"p1": str(ip)},
            )
        netloc = ip if parsed.port is None else f"{ip}:{parsed.port}"
        eff_url = _urlunparse(
            (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)
        )
        headers.setdefault("Host", parsed.netloc)
    try:
        # Content-Type 也由这里裁定：multipart/urlencoded 要删掉用户残留的 CT
        # （否则会盖掉 httpx 自己带的 boundary），raw/binary 缺失时才补。
        body_kwargs, headers = apply_body_kwargs(plan, method, headers)
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as client:
            resp = client.request(
                method=method,
                url=eff_url,
                headers=headers,
                **body_kwargs,
            )
    except AppError:
        raise
    except httpx.HTTPError as e:
        # 插值脱敏而非原样：url 里可能带 userinfo 与 api_key 一类 query，
        # 排障只需要 host+path+脱敏 query，定位能力不受影响。格式串不动。
        logger.warning(
            "银行操作 HTTP 请求失败：op=%s(id=%s) %s %s err=%s: %s",
            op.name, op.id, method, redact_url(url), type(e).__name__, e,
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"接口请求失败：{type(e).__name__}: {e}",
            key="errors.step.httpRequestFailed",
            params={"p1": str(type(e).__name__), "p2": str(e)},
        )
    except Exception as e:  # noqa: BLE001 —— 未知异常转 400 + 完整堆栈进日志
        # 同上：这条日志带的是同一个 url，一起脱敏避免「失败 warning 干净、
        # 未预期异常日志泄露」的口径裂缝
        logger.exception(
            "银行操作 HTTP 请求未预期异常：op=%s(id=%s) %s %s",
            op.name, op.id, method, redact_url(url),
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"接口请求执行异常：{type(e).__name__}: {e}",
            key="errors.step.httpRequestError",
            params={"p1": str(type(e).__name__), "p2": str(e)},
        )
    norm = _normalize(resp)
    # body 便于 JSONPath：合法 JSON 用对象，否则放原始文本
    # P2-4：响应体截断 1MB，防大文件 URL 把 body 全量灌进 capture/日志
    body_json: Any = norm.get("json")
    if body_json is None:
        body_json = norm.get("text")
    if isinstance(body_json, str) and len(body_json) > 1_000_000:
        body_json = body_json[:1_000_000]
    return {
        "status": norm.get("status"),
        "headers": norm.get("headers"),
        "body": body_json,
        "truncated": isinstance(norm.get("text"), str) and len(norm["text"]) > 1_000_000,
    }


async def run_http_request(
    op: BankOperation, timeout_ms: int | None = None,
    *, session: AsyncSession | None = None,
) -> dict[str, Any]:
    """执行数据银行的接口请求操作，返回 {status, headers, body}。

    timeout_ms：步骤级覆盖（前后置步骤，缺省 10s）；None 时用操作自身的
    timeout_ms（试运行/连通测试）。

    session：**只有** binary / form-data 的文件字段才需要它（要读资产字节）。
    不给也能跑 raw/urlencoded —— 但不给却又配了文件，会在 ``build_http_body_plan``
    里 400，不会静默发空 body。
    """
    raw = (op.timeout_ms or 5000) if timeout_ms is None else resolve_step_timeout_ms(timeout_ms)
    timeout_s = max(0.1, min(raw, STEP_TIMEOUT_MAX_MS) / 1000)
    # SSRF 闸先过一遍，再备 body。备 body 可能读资产字节（最大 11MB），
    # 而一个指向私网的 URL 根本不会发出请求 —— 顺序倒过来的代价是「先读 11MB
    # 再报 URL 不合法」。同步体里还有同一道闸（纵深防御），这里只是提前拒。
    # 注：用模块级导入的那个 `_safe_url`。本函数原自带一行局部 import 把模块级
    # 名字遮住，导致「打桩 step_runner._safe_url 对这道闸无效」——测试会假绿
    # （本仓已栽过一次），故删掉那行。
    if not _safe_url(op.http_url or ""):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "http_url 不合法或指向私网地址（复用 mock 引擎 SSRF 防护）",
            key="errors.step.httpUrlInvalid",
        )
    # 计划在**异步侧**备：取资产字节要 await，而 _http_request_sync 是同步的
    plan = await build_http_body_plan(op, session)
    return await asyncio.to_thread(_http_request_sync, op, timeout_s, plan)


# 连通测试的探测语句：按 db_type 分派（不是一张配置表——只有这一个分叉，写死即可）。
#
# 为什么 redis 不能沿用 "SELECT 1 AS ok"：run_db_query 会把 redis 源转派到
# run_redis_query，而后者只放行 _REDIS_READONLY_CMDS 白名单里的只读命令，
# SELECT 必被 400 拒。后果不是"探测报错"这么轻——预设的 last_test_ok 永远
# 落不了 True，fail-closed 硬门（grant_ds_users: if not p.last_test_ok → 400）
# 就把 redis 预设彻底挡在个人授权之外，表现为"配好了却授权不了"的死功能，
# 且报错文案只说"预设未测通"，完全看不出是探测语句用错了方言。
#
# 为什么探测用 EXISTS <key> 而不是别的：
# - PING / ECHO / DBSIZE / INFO 都不在只读白名单里，用不了（白名单见上）；
# - KEYS * 虽然在白名单内且能探活，但它是 O(N) 全量扫描，大库上会把 redis
#   主线程堵住，拿"测通"去换"打挂别人的缓存"不划算；
# - EXISTS 是 O(1) 存在性检查，缺 key 返回 0，是最便宜的"真的往返了一趟"。
#   探针 key 取本平台专属命名空间，平台自身从不写它，所以回 0 是预期结果，
#   不依赖用户数据。
_SQL_PROBE = "SELECT 1 AS ok"
_REDIS_PROBE = "EXISTS simmock:connection-probe"


async def test_connection(
    datasource: DataSource, timeout_ms: int = 5000,
) -> dict[str, Any]:
    """连通测试公共函数（项目侧 test 与预设侧 test 共用）：真实探一次活。

    探测语句按 db_type 分派（redis 用 redis 方言，见 _SQL_PROBE/_REDIS_PROBE 上方
    的原因说明）；SQL 系三类沿用 SELECT 1 AS ok。

    成功/失败都以 {"ok": bool, "detail": ...} 返回（不抛错，与项目侧
    test_datasource 旧语义一致）；驱动原文只进日志，对外脱敏。
    """
    try:
        db_type = normalize_db_type(getattr(datasource, "db_type", None))
        # 仍走 run_db_query：它自己会把 redis 源转派到 run_redis_query，且
        # 建连前的出站守门 _assert_datasource_outbound 就在这一层。这里若直接
        # 调 run_redis_query，守门会被整个跳过，探测就成了绕过 SSRF 拦截的口子。
        # normalize_db_type 一并放进 try：未知类型按"探测失败"返回 ok False，
        # 与本函数"不抛错"的旧口径一致，不让脏数据行把调用方打成 500。
        probe = _REDIS_PROBE if db_type == "redis" else _SQL_PROBE
        result = await run_db_query(
            datasource, probe, timeout_ms=timeout_ms, max_rows=1)
        return {"ok": True, "detail": result}
    except AppError as e:
        return {"ok": False, "detail": e.message}


async def resolve_datasource(session: Any, ds: DataSource) -> DataSource:
    """活读解析：跟随行执行时按 preset_id 取预设现行连接参数。

    - 自建源（preset 为空）或快照行（follow 为假）→ 原样返回本行。
    - 跟随行 → 以预设现行 db_type/host/port/database_name/username 为准，
      password_enc 仍用本行独存（预设永不存密码）；返回未入库的临时对象，
      调用方只读其连接属性，不提交。
    - 预设已被删（SET NULL 尚未生效的竞态）→ 回退本行快照。
    """
    from app.models.datasource_preset import DataSourcePreset

    preset_id = getattr(ds, "preset_id", None)
    if preset_id is None or not bool(getattr(ds, "follow_preset", False)):
        return ds
    preset = await session.get(DataSourcePreset, preset_id)
    if preset is None:
        return ds
    eff = DataSource(
        project_id=ds.project_id,
        name=ds.name,
        db_type=preset.db_type,
        host=preset.host,
        port=preset.port,
        database_name=preset.database_name,
        username=preset.username,
        password_enc=ds.password_enc,
        description=ds.description,
        preset_id=ds.preset_id,
        follow_preset=True,
        is_enabled=ds.is_enabled,
    )
    eff.id = ds.id
    return eff


# ---------------------------------------------------------------------------
# 数据源授权闸（2026-09-30 拆分）
#
# 用户规则原话：**「试运行和调用所有人都可以调，只编辑和保存等功能需要授权。」**
# 这条规则自洽的理由：既然调用对所有人开放，给调用路径加个人级闸**不增加任何
# 保护**；唯一值得闸住的是「谁有权改这个项目的配置」——把操作指向某个预设、
# 让预设数据经 mock 暴露出去。所以拆成两段，**不复制粘贴两份逻辑**：
#
#   check_datasource_project_access  —— 项目级：预设存在 + 项目对它有授权且启用。
#     调用 / 试运行 / 测试连接 / 行数预览 / mock 渲染 → 只走这一段。
#     「所有」路径都保留它：这不是个人授权，这是「这个项目有没有被允许用这个
#     预设」。去掉它等于让没拿到项目授权的项目凭空用上预设。
#
#   check_datasource_configure_access —— 编辑闸 = 项目级 + 个人级（admin/owner
#     短路，否则须持有 DataSourceUserGrant 行）。**只有**建/改操作走这一段。
#
# 两段都放行的行（**行为未变**）：
#   · 自建源（preset_id 为空）—— 用户自建的库与授权无关。
#   · 快照行（preset 非空但跟随为假，revoke/删预设时冻结参数生成）→ 不断服务
#     （第 1 轮修复一的语义：快照就是 revoke 后仍冻结可用）。
# ---------------------------------------------------------------------------


async def _load_gate_preset(session: Any, ds: DataSource) -> Any | None:
    """需要闸的跟随行返回活的预设；自建源 / 快照行返回 None（= 无需任何判断）。

    跟随行引用的预设已被删除 → 直接 403，与旧实现逐字一致。
    """
    from app.models.datasource_preset import DataSourcePreset

    preset_id = getattr(ds, "preset_id", None)
    if preset_id is None:
        return None
    if not bool(getattr(ds, "follow_preset", False)):
        return None
    preset = await session.get(DataSourcePreset, preset_id)
    if preset is None:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "引用的数据源预设不存在或已删除",
            key="errors.step.presetMissing",
        )
    return preset


async def _require_project_grant(session: Any, project: Any, ds: Any, preset: Any) -> None:
    """项目级：预设启用 + 本项目对它有授权且启用。跟随行的两道判定都在这里。"""
    from app.models.preset_grant import DataSourcePresetGrant
    from sqlalchemy import select

    grant = (await session.execute(
        select(DataSourcePresetGrant).where(
            DataSourcePresetGrant.preset_id == preset.id,
            DataSourcePresetGrant.project_id == ds.project_id,
        )
    )).scalar_one_or_none()
    if not preset.is_enabled or grant is None or not grant.is_enabled:
        raise AppError(
            ErrorCode.FORBIDDEN,
            f"预设「{preset.name}」未授权或已禁用，请联系管理员",
            key="errors.datasource.presetUnauthorized",
            params={"p1": str(preset.name)},
        )


async def _require_user_grant(
    session: Any, project: Any, ds: Any, user: Any, preset: Any,
) -> None:
    """个人级：admin / 项目 owner 短路；否则须持有 DataSourceUserGrant 行。

    user 为 None 一律 403（fail-closed）：这一段只挂在**已登录的写接口**上，
    user 为 None 说明依赖注入出了问题，不是「匿名也要放行」。
    """
    from app.models.datasource_user_grant import DataSourceUserGrant
    from sqlalchemy import select

    if user is None:
        raise AppError(
            ErrorCode.FORBIDDEN,
            f"预设「{preset.name}」需要个人授权，请联系管理员为你开通",
            key="errors.step.presetNeedsGrant",
            params={"p1": str(preset.name)},
        )
    if getattr(user, "is_admin", False) or project.owner_id == user.id:
        return
    ug = (await session.execute(
        select(DataSourceUserGrant).where(
            DataSourceUserGrant.preset_id == preset.id,
            DataSourceUserGrant.project_id == ds.project_id,
            DataSourceUserGrant.user_id == user.id,
        )
    )).scalar_one_or_none()
    if ug is None:
        raise AppError(
            ErrorCode.FORBIDDEN,
            f"预设「{preset.name}」需要个人授权，请联系管理员为你开通",
            key="errors.step.presetNeedsGrant",
            params={"p1": str(preset.name)},
        )


async def check_datasource_project_access(session: Any, project: Any, ds: DataSource) -> None:
    """**项目级**闸：mock 调用 / 试运行 / 测试连接 / 行数预览都走这一段。

    只判「这个项目有没有被允许用这个预设」，**不看个人授权** —— 调用对所有
    人开放（用户规则 2026-09-30），详见文件顶部拆分说明。
    """
    preset = await _load_gate_preset(session, ds)
    if preset is None:
        return
    await _require_project_grant(session, project, ds, preset)


async def check_datasource_configure_access(
    session: Any, project: Any, ds: DataSource, user: Any,
) -> None:
    """**编辑闸**：项目级 + 个人级。**只有**建/改操作走这一段。

    调用与试运行侧的闸已按用户规则移到个人级之前（不再查个人授权）；
    「谁有权把这个项目配置指向某个预设」这一问留在这里。
    """
    preset = await _load_gate_preset(session, ds)
    if preset is None:
        return
    await _require_project_grant(session, project, ds, preset)
    await _require_user_grant(session, project, ds, user, preset)


def run_operation_fields(
    *,
    op_type: str,
    datasource_id: int | None,
    sql_text: str | None,
    http_method: str | None,
    http_url: str | None,
    http_headers: Any,
    http_body: str | None,
    # 正文格式四列（0047；0048 去掉了 binary 那一列）。必须一路带到 SimpleNamespace：
    # 执行端要按格式分支发送，缺一项就会把编辑器里配好的 form-data / binary
    # **静默按 raw 发出去**。
    # （2026-10-14 三期 Task 11 订正：原还写「二是 ``fingerprint_of`` 要拿它们算配置
    #   指纹 —— 缺一项草稿与已存操作的指纹就永远对不上，快照会一直显示『配置已改』」。
    #   配置指纹与那份新鲜度标注都已随快照层（迁移 0052）整体删除，这个理由不再成立。）
    http_body_format: Any = None,
    http_raw_type: Any = None,
    http_urlencoded: Any = None,
    http_form_data: Any = None,
    # 这四个**不给默认值**：新列给默认值是因为存量 op-like 替身没有它们
    # （getattr 兜底），而漏传 timeout_ms/max_rows 会让执行端静默回落到操作级
    # 超时/行上限 —— 那正是「调用方写错却不报错」的一类。保持必填，让 TypeError
    # 在开发期就响。
    timeout_ms: int | None,
    max_rows: int | None,
    is_write: bool,
    op_name: str | None,
) -> SimpleNamespace:
    """装配 execute_operation 需要的全部 op 字段。

    为什么抽出来：``execute_operation`` 与 ``_http_request_sync`` 一共读 15 个
    属性，其中三个最容易被草稿路径漏掉，漏任何一个都是 AttributeError 变
    500 逃逸（而规格 §4.1 明确要求「错误留在框内红条」）：

      - ``op_type``（execute_operation 的**第一个**分支判断）
      - ``name`` / ``id``（HTTP 失败路径的 logger 实参；logger 的实参在调用前
        **立即求值**，所以「域名解析失败 / 连接超时 / 连接被拒」这类极常见的
        错误都会炸）

    preview 与 run 共用这一份清单，从根上消灭漂移。

    为什么是 SimpleNamespace 而不是 ORM 实例：草稿没有 id、也绝不能落库。
    execute_operation 只读属性不碰 session，用轻量对象最安全。
    """
    return SimpleNamespace(
        id=0,  # 草稿无 id，仅 logger 用
        name=op_name or "草稿操作",
        op_type=op_type,
        datasource_id=datasource_id,
        sql_text=sql_text,
        http_method=http_method,
        http_url=http_url,
        http_headers=http_headers,
        http_body=http_body,
        http_body_format=http_body_format,
        http_raw_type=http_raw_type,
        http_urlencoded=http_urlencoded,
        http_form_data=http_form_data,
        timeout_ms=timeout_ms,
        max_rows=max_rows,
        is_write=is_write,
    )


async def execute_operation(
    op: BankOperation, datasource: DataSource | None,
    binds: dict[str, Any] | None = None,
    *, timeout_ms: int | None = None, session: AsyncSession | None = None,
) -> dict[str, Any]:
    """执行单个银行操作，返回可供 JSONPath 捕获的结果 JSON。

    session：**只有** http_request 且正文是 binary / form-data 文件字段时才用得上
    （读资产字节）。db_query 分支完全不碰它。

    写守卫（任务 5）：is_write 操作仅允许自建源（preset 非空即 400，
    快照行同样拒绝）；is_write 为真走写执行（写闸门），否则走只读执行。

    timeout_ms：步骤级超时覆盖（前后置步骤走这条，缺省 10s、按步可调）。
    为 None 时用操作自身的 op.timeout_ms——试运行/连通测试没有步骤上下文，
    仍以操作配置为准。
    """
    eff_timeout_ms = (
        (op.timeout_ms or 5000) if timeout_ms is None
        else resolve_step_timeout_ms(timeout_ms)
    )
    if op.op_type == "db_query":
        if datasource is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"操作 {op.name!r} 引用的数据源不存在",
                key="errors.step.operationDatasourceMissing",
                params={"p1": repr(op.name)},
            )
        if bool(getattr(op, "is_write", False)):
            if getattr(datasource, "preset_id", None) is not None:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "写入操作仅允许自建源",
                    key="errors.bankVar.writeOnlySelfBuilt",
                )
            return await run_db_write(
                datasource, op.sql_text or "", eff_timeout_ms, binds
            )
        return await run_db_query(
            datasource, op.sql_text or "", eff_timeout_ms, op.max_rows, binds
        )
    if op.op_type == "http_request":
        return await run_http_request(
            op, timeout_ms=timeout_ms, session=session)
    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"未知操作类型 {op.op_type!r}",
        key="errors.bankOp.unknownType",
        params={"p1": repr(op.op_type)},
    )


def mask_step_value(value: Any) -> str | None:
    """变量值掩码（steps_detail 专用）：前 3 字符 + ***；短值全掩码。

    口令/Key/headers 从不进入明细（调用方只传捕获值）；掩码是第二道防线，
    保证即使捕获值本身敏感，日志里也只剩形状。
    """
    if value is None:
        return None
    # datetime 先转本机时区再序列化：SQL 捕获的 created_at 经 UTCDateTime 读回
    # 是 aware UTC，json.dumps(default=str) 会吐出 "+00:00" 的串 —— 同一次 mock
    # 调用里响应体已是本地时间（vars.global 转过了），调用日志明细却还是 UTC，
    # 同一值两个口径（2026-10-12 审计发现）。
    if isinstance(value, datetime):
        value = to_local_text(value)
    s = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, default=str)
    return (s[:3] + "***") if len(s) > 3 else "***"


async def execute_steps_detailed(
    ops: list[tuple[BankOperation, DataSource | None]],
    steps: list[dict] | None = None,
    binds: dict[str, Any] | None = None,
    *,
    phase: str = "前置",
    details: list[dict] | None = None,
    session: Any = None,
) -> tuple[dict[str, Any], dict[str, dict], list[dict]]:
    """按序执行银行操作，返回 (bank, project_writes, details)。

    - bank：**本次捕获**的内存桶（缺 scope 的规则与 scope=interface 的规则，
      外加 optional 步失败时的 fallback），含原生类型与 None；调用方把它合进
      ${vars.interface.*}（同名后写覆盖先写，None 在合入时滤掉）。
    - project_writes：{变量名: {"value": 值, "scope": "interface"|"global"}}，
      调用方（mock 引擎）逐项 upsert bank_variables（同名后写覆盖先写）。
      **值为 None 的捕获不进这个桶**：零命中不是值，落库会让下次请求的兜底读到
      NULL（宁可不写，保留上一次的持久值）。fallback 结构上也进不来
      （它只 update bank），所以「fallback 不落库」是结构保证而非过滤结果。
      ⚠️ 键是**变量名**：同一步里同名跨 scope（两条同名规则分属 interface/global）
      时后写覆盖先写——顺序固定为 interface 后 global，即 global 胜出。
      （spec §3.3 裁决：DB 层两行两值只对**不同写入路径**成立。）
    - details：每步一行合记明细 {op_name, ms, status, error?, captured_vars,
      captured（掩码值）, timeout_ms, sql_trunc?, url?}；口令/Key/headers 永不进，
      SQL 超 500 字符截断。details 参数传入时原地填充（含失败步），
      供调用方在 AppError 逃逸后仍能写日志。
    - phase：仅影响错误文案（"前置"/"后置"）。
    - session：**只在给定时**才传下去，给 http 分支读 binary / form-data 的
      文件字段（见下方 ``session=session`` 那处注释）。给 None = 不传
      （单测替身、内层调用）。
    - 每步独立超时：steps[i].timeout_ms（缺省 10s，夹到 [100ms, 30s]）覆盖
      操作自身的 op.timeout_ms；步骤之间不共享预算，一个慢步骤不会把
      后续步骤的可用时间吃掉。
    - REQ-048 降级语义不变：required=false 的步骤失败记 skipped、用
      fallback 变量继续；默认 required=true 保持旧语义（抛错）。
    """
    bank: dict[str, Any] = {}
    project_writes: dict[str, dict] = {}
    out: list[dict] = details if details is not None else []
    for i, (op, ds) in enumerate(ops):
        cfg = steps[i] if steps and i < len(steps) and isinstance(steps[i], dict) else {}
        # 单步超时以步骤配置为准（缺省 10s），不与别的步骤相互挤占
        step_timeout_ms = resolve_step_timeout_ms(cfg.get("timeout_ms"))
        entry: dict[str, Any] = {
            "op_name": op.name,
            "ms": 0,
            "status": "ok",
            "captured_vars": [],
            "captured": {},
            # 第 53 轮：本步因预算耗尽被短路的规则条数。先置 0 保证**每一步**
            # 都有这个键（失败/optional 跳过步也有，形状一致）。
            "capture_skipped": 0,
            "timeout_ms": step_timeout_ms,
        }
        # 明细只记形状：db 记 SQL 前 500 字符（绑定值走驱动转义，永不拼进
        # SQL 文本，故截断体无注入值）；http 记配置 URL；http_headers、
        # password_enc 等敏感字段永不触碰。getattr 防御：调用方可能传入
        # 仅具 name/capture_rules 的 op-like（单元测试替身）。
        _op_type = getattr(op, "op_type", None)
        if _op_type == "db_query":
            entry["sql_trunc"] = (getattr(op, "sql_text", None) or "")[:500]
        elif _op_type == "http_request":
            # 走 redact_url：http_url 允许 userinfo（https://u:p@host/）与任意
            # query，原样落库等于把口令/密钥写进 request_logs.steps_detail，
            # 与手册「口令/密钥永不入库」冲突。此处只记脱敏后的可定位形态。
            # str(...) 是必须的，不是防御性冗余：本行在下面的 try/except 之外，
            # 而 redact_url 只兜 ValueError——int 会抛 AttributeError、list 抛
            # TypeError，op-like 替身（上面注释已声明是受支持形态）一旦给出非
            # str，异常就逃出 execute_steps_detailed，entry 不 append、步骤级
            # failed/skipped/fallback 全不执行，一个日志辅助函数打成 500。
            entry["url"] = redact_url(str(getattr(op, "http_url", None) or ""))
        t0 = time.perf_counter()
        try:
            # session 一路带到 http 分支：binary / form-data 的文件字段要读资产
            # 字节（0047）。db_query 分支不收它，传了也不用。
            result = await execute_operation(
                op, ds, binds, timeout_ms=step_timeout_ms, session=session)
        except AppError as e:
            entry["ms"] = int((time.perf_counter() - t0) * 1000)
            if _step_required(cfg):
                entry["status"] = "failed"
                entry["error"] = e.message
                out.append(entry)
                # REQ-020：必填步骤失败带上操作名，调用方一眼定位
                raise AppError(
                    e.code_enum,
                    f"{phase}步骤#{i + 1}「{op.name}」失败：{e.message}",
                    key="errors.step.stepFailed",
                    params={"p1": str(phase), "p2": str(i + 1), "p3": str(op.name), "p4": str(e.message)},
                )
            entry["status"] = "skipped"
            entry["error"] = e.message
            out.append(entry)
            logging.getLogger(__name__).warning(
                "%s步骤 %r 执行失败已跳过（optional）：%s: %s",
                phase, op.name, type(e).__name__, e)
            fb = cfg.get("fallback") or {}
            if isinstance(fb, dict):
                bank.update(fb)
            continue
        except Exception as e:
            entry["ms"] = int((time.perf_counter() - t0) * 1000)
            entry["status"] = "failed"
            entry["error"] = f"{type(e).__name__}: {e}"
            out.append(entry)
            if _step_required(cfg):
                raise
            entry["status"] = "skipped"
            logging.getLogger(__name__).warning(
                "%s步骤 %r 执行失败已跳过（optional）：%s: %s",
                phase, op.name, type(e).__name__, e)
            fb = cfg.get("fallback") or {}
            if isinstance(fb, dict):
                bank.update(fb)
            continue
        entry["ms"] = int((time.perf_counter() - t0) * 1000)
        # 三桶：bank（= interface 规则，本次捕获）进内存供本次渲染；interface 与
        # global 两桶都要**落库**（2026-10-14 起 interface 落库带 api_id，跨接口
        # 隔离由 upsert 的谓词保证），由调用方按 scope 分派写回目标。
        # ⚠️ 丢线程（第 25 轮 P1-1）：capture 正则求值在子进程里，但 `conn.poll`
        # 是同步的 —— 直接在事件循环里调，一次超时就把整个 loop 冻 250ms+。
        # 第 37 轮 F1：`/mock` 的前置/后置步骤也走这里 —— 未认证入口。
        # 100 条互异炸弹规则实测 34.1s（无预算，线性放大）；包上请求预算后
        # 与 bank 路径同口径 4s 封顶。
        # 第 53 轮 P2-3：请求级预算由中间件在**整个请求**上开，步骤级的
        # `with request_budget()` 是嵌套（同一个 `_BudgetState`），所以直接读
        # `capture_skipped_count()` 拿到的是**请求累计**而非本步。取差值。
        # ⚠️ 差值口径依赖**步骤串行**（本函数是 for 循环、mock 前后置也串行）。
        # 若将来把步骤并行化（asyncio.gather 共享外层预算），差值会串号 ——
        # 审计 N 第 54 轮实测：并行时 p1=3、p2=1（应为 2/1）。
        _skipped_base = capture_skipped_count()
        with request_budget():
            bank_part, iface_part, global_part = await off_loop.run(
                split_captures, op.capture_rules, result
            )
            entry["capture_skipped"] = capture_skipped_count() - _skipped_base
        bank.update(bank_part)
        # 顺序固定 interface → global：同名跨 scope 时后写覆盖先写（见函数 docstring）。
        for _name, _value in iface_part.items():
            # 只给 value + scope，**不给 source**：2026-10-12 起 bank_variables.source
            # 是受控枚举（手动/自动写入），写回一律置「自动写入」，操作名不再入库 ——
            # 「哪个操作改了这个变量」查调用日志 steps_detail（上面 entry 里就有
            # op_name），比塞进 VARCHAR(20)（还会被截断）更可查。
            if _value is None:
                # 零命中（capture_values 给 None）不落库：写 NULL 会让下一次请求的
                # 「上次持久值」兜底读到 NULL —— 捕到但为空**不击穿**兜底（§3.1）。
                continue
            project_writes[_name] = {"value": _value, "scope": "interface"}
        for _name, _value in global_part.items():
            if _value is None:
                continue
            project_writes[_name] = {"value": _value, "scope": "global"}
        entry["captured_vars"] = list(bank_part) + [
            n for n in (*iface_part, *global_part) if n not in bank_part
        ]
        entry["captured"] = {
            n: mask_step_value(
                bank_part.get(n, iface_part.get(n, global_part.get(n))))
            for n in entry["captured_vars"]
        }
        out.append(entry)
    return bank, project_writes, out


async def execute_pre_steps(
    ops: list[tuple[BankOperation, DataSource | None]],
    steps: list[dict] | None = None,
    binds: dict[str, Any] | None = None,
    *,
    session: Any = None,
) -> dict[str, Any]:
    """按序执行 example.pre_steps 引用的银行操作，返回银行变量 dict。

    ops 的顺序即执行顺序；每个操作的结果按其 capture_rules 提取并合并进
    同一个 ${vars.global.*} 命名空间（同名变量后执行的覆盖先执行的）。

    REQ-048 降级：steps[i] 可带 {"required": false, "fallback": {var: 值}}；
    可选步骤失败时记日志、用 fallback 变量继续；默认 required=true 保持旧语义。

    （0037：本体委托 execute_steps_detailed；scope=project 的捕获不再进
    bank，改由调用方经 project_writes 落库后重载 vars.global 可见。）
    """
    bank, _, _ = await execute_steps_detailed(
        ops, steps, binds, phase="前置", session=session)
    return bank
