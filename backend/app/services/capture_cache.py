"""前置步骤捕获值的「上次快照」（2026-10-02，B 方案：只存结构不存真值）。

解决什么
--------
响应模板的实时预览**不执行前置步骤**（每敲一个键就真打一次库，延迟不可接受，
更要命的是会有副作用）。于是预览上下文里的 ``vars.global`` 恒空：
一个「早就被别人调用过」的前置步骤操作，在编辑器里写
``${vars.global.latest_user_id}`` 依然报「变量未定义」。

本模块把「最近一次捕获到的**形状**」落一行（一个操作一行），
让 :mod:`app.routers.template_tools` 的预览能把它喂进
``build_default_context(vars=...)``。预览**仍然不执行**前置步骤，
只是**喂**上次快照。

为什么不每次调用都存一条
------------------------
用户 2026-10-02 明确否掉了「调用一次存一次」，理由（也就是本模块的设计地基）：

1. mock 调用是**热路径**。每次请求多写一次库 = 每次 commit 刷 redo/undo log；
   InnoDB 的 redo 是顺序写，量一上来就把磁盘和 fsync 变成瓶颈。
2. 高并发下**同一行的写竞争会放大**。行级锁 + 死锁重试在热点行上是最经典的
   吞吐塌方来源。参考「确认票据」当初必须落库才能跨 worker 一次性消费 ——
   那件事本身就说明本项目确实存在**多副本**部署；多副本下同一行被 N 个进程抢，
   竞争成本乘以 N。
3. **绝大多数调用值根本没变**。同一份前置步骤、同一个数据源、同一个下游服务，
   连续调用捕获出来的值是同一个。重复写是纯浪费。

所以真实调用的写入策略是「**值变了才写 + 最小间隔节流**」，
编辑器里的「试一试」（用户主动发起、低频）才「总是写」。

进程内缓存**只是优化，正确性不依赖它**
----------------------------------------
``_MEMO`` 记住「上次**提交进库**的 captures 指纹」，让稳态（值没变）下每次调用
**零 DB 读、零 DB 写**。但判定逻辑的方向性是硬的：

    缓存只用来「**跳过**」，永远不会用来「**允许写**」。

任何一次判定不清（缓存未命中 / 值对不上）都要**回落读一次库**，
以库里的值为准。多副本、重启等场景下缓存与库不一致，
最坏后果是「多读一次」或「推迟一次写入」，绝不会写错或漏写到错误的行。

快照走**独立事务**，所以不再需要定期读来兜底
----------------------------------------------
快照写在**自己的 session、自己的事务**里（:func:`_write_snapshot`），
**不参与 mock 请求的那个事务**。此前快照与响应同处一个事务：响应在渲染 /
写日志阶段失败而回滚时，快照跟着消失，而缓存已经记下「写过了」——
于是之后每次判定都说「没变、跳过」，快照永远不出现，只能靠一个超期兜底
（``MEMO_TTL_SECONDS``，2026-10-02 删掉）定期回落读库自查。

现在这个洞**从根上不存在**，而且语义更诚实：前置步骤**已经真的打到数据库上了**，
那次执行撤不回来；值确实产生了，把它的快照一起回滚反而不符合事实。快照的成败
只由它自己的事务决定，于是再不存在「缓存说写过了而库里没有」这种不一致，
也就不必定期读去发现它（用户 2026-10-02 明确要求省掉这次索引读的开销）。

残留风险（据实记录，不假装没有）：多副本下另一个 worker 改过那一行时，
本进程的 ``_MEMO`` 不会知道，最坏结果是**界面上显示的快照比本可以的新一点**。
那是显示陈旧，不是写错行、不是泄密 —— 写入永远由本进程**刚捕获到的值**驱动，
落库的也永远是本次执行真实产生的结构。判定「配置改了」的指纹比对与
「试一试」的 force=True 都不依赖这份缓存，所以不必为它再加一条失效路径。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.models.bank_operation import BankOperation
from app.models.bank_operation_capture import BankOperationCaptureCache
from app.utils.datetimes import to_local_text


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: sample 固定长度上限。B 方案只存片段，超长加省略标记。
#: 取 64 是权衡：够看出「这是一个长文本/JWT/JSON 串」而不是短 ID，
#: 又不至于把一行 JSON 撑成整页（x-admin 那类超长字段一眼就能认出形状）。
SAMPLE_MAX_CHARS = 64

#: 省略标记（截断后追加，计入长度预算之外的展示）
ELLIPSIS = "…"

#: 掩码串：敏感变量的 sample 一律是这个，**长度也不透露**
MASK = "***"

#: 真实调用的最小写入间隔（秒）。值变了但落在窗口内也不写 ——
#: 快照的用途是"让编辑器有东西可看"，一分钟内的新鲜度对它毫无价值，
#: 而热路径上省下的每一次 commit 是实打实的。
THROTTLE_SECONDS = 60

#: 缓存条目上限，防止无界增长（操作数 × 副本数本来就有界，
#: 但项目被删后键会残留；这里给个硬上界，超了丢最旧的）。
_MEMO_MAX = 4096


# ---------------------------------------------------------------------------
# 敏感变量名判定
# ---------------------------------------------------------------------------
# 与 app/utils/redact.py 的 _SENSITIVE **刻意不同**：
# redact 判的是 URL query 的参数名，用「精确匹配」，因为那里漏掉一个参数名
# 会让日志失真、排障时被带偏。
# 这里判的是**要不要把一段真值写进数据库**，判错的代价完全不对称：
#   - 漏判（该掩没掩）→ 真凭证明文落库，且出现在每个打开编辑器的人的界面上
#   - 误判（不该掩却掩了）→ 样例变成 "***"，用户少看一眼形状而已
# 所以这里宁可多掩：整串做子串匹配（覆盖 userPassword / SESSIONID /
# USERSECRET 这类没有分隔符的写法），并且**不**因为 `keyword`、`design`
# 这类正常业务词被误伤而手软 —— 见下面 _SENSITIVE_SUBSTR 的说明。
_SENSITIVE_SUBSTR = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "authorization",
    "auth_token",
    "credential",
    "passphrase",
    "sessionid",
    "privatekey",
    "private_key",
    "cookie",
)
# `key` 单独做整词/常见复合词判定：子串匹配会吃掉 keyword / monkey /
# design 这类正常业务名，代价不值当；而 `api_key` / `access_key` /
# `secret_key` / `private_key` 这些真正的凭据名都在上面的子串表或复合词表里。
_SENSITIVE_WORDS = frozenset({
    "key", "keys", "pwd", "auth", "authz", "jwt", "otp", "totp", "pin",
    "signature", "sign", "salt", "cert", "sess", "session", "sessionid",
    "bearer", "credential", "credentials",
})
_SENSITIVE_COMPOUND = (
    "api_key", "apikey", "access_key", "secret_key", "private_key",
    "auth_key", "accesskey", "access_key_id", "accesskeyid",
    "secretaccesskey", "x-api-key", "x_api_key",
)
# camelCase 边界：userPassword → user Password
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _name_words(name: str) -> list[str]:
    """把变量名切成小写词：``userPassword`` → ``[user, password]``。"""
    parts = re.split(r"[^A-Za-z0-9]+", _CAMEL_RE.sub(" ", name or ""))
    return [p.lower() for p in parts if p]


def is_sensitive_var(name: str | None) -> bool:
    """变量名看起来像敏感信息吗（大小写不敏感）。"""
    if not name:
        return False
    low = str(name).lower()
    flat = re.sub(r"[^a-z0-9]+", "_", low)
    if any(t in low for t in _SENSITIVE_SUBSTR):
        return True
    if any(t in flat for t in _SENSITIVE_COMPOUND):
        return True
    return any(w in _SENSITIVE_WORDS for w in _name_words(str(name)))


# ---------------------------------------------------------------------------
# B 方案：值 → 结构
# ---------------------------------------------------------------------------

def _type_name(value: Any) -> str:
    """值的类型名（模板作者据此写 ``.length`` / ``[0]`` / ``| int``）。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        # bool 是 int 的子类：不特判的话 True 会被报成 "int"，
        # 用户照着写 ${x + 1} 结果是 2
        return "bool"
    if isinstance(value, (list, tuple)):
        return "list"
    if isinstance(value, dict):
        return "dict"
    if isinstance(value, str):
        return "str"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def _scalar_text(value: Any, limit: int = 4096) -> str:
    """把值渲染成一段短文本（不抛异常）。

    上限 4096 是防一手「一条捕获值是 5MB 的大字段」：截断要在**序列化之前**做，
    否则 json.dumps 会先把整个 5MB 物化成字符串再被丢掉。

    datetime 先转**本机时区**再文本化：SQL 查出的 DATETIME 是 naive UTC，
    直接 json.dumps(default=str) 会产出 UTC 字符串，快照/预览里看到的时间
    比本机少 8 小时（2026-10-12 用户实测）。
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return to_local_text(value)
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 —— 渲染是尽力而为，失败也要给个形状
        try:
            text = str(value)
        except Exception:  # noqa: BLE001 —— 连 __str__ 都炸（畸形对象）
            return "<无法显示的值>"
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def _truncate(text: str) -> str:
    """普通变量：截断到固定长度 + 省略标记。"""
    if len(text) <= SAMPLE_MAX_CHARS:
        return text
    return text[:SAMPLE_MAX_CHARS] + ELLIPSIS


def build_captures(capture: dict[str, Any] | None) -> list[dict[str, Any]]:
    """把 ``{var: 值}`` 拍成 B 方案的 ``[{var, type, sample}]``。

    - **不存真值**：``sample`` 是截断/掩码后的片段。
    - 敏感变量名 → ``sample`` 是 ``***``，**连长度都不透露**。
    - 键按变量名排序（不按捕获顺序）：这样"值没变"的判定不受
      capture_rules 顺序影响，也保证同一份数据的指纹稳定。
    """
    if not isinstance(capture, dict) or not capture:
        return []
    out: list[dict[str, Any]] = []
    for name in sorted(capture, key=str):
        value = capture[name]
        if is_sensitive_var(name):
            sample = MASK
        else:
            sample = _truncate(_scalar_text(value))
        out.append({"var": str(name), "type": _type_name(value), "sample": sample})
    return out


def captures_fingerprint(captures: list[dict[str, Any]] | None) -> str:
    """captures 的指纹：判「值变了没」的依据（sha256，截到 64 hex）。"""
    payload = json.dumps(
        captures or [], ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:64]


# ---------------------------------------------------------------------------
# 配置指纹
# ---------------------------------------------------------------------------

def operation_fingerprint(
    op_type: str | None,
    sql_text: str | None,
    http_url: str | None,
    capture_rules: Any,
    http_method: str | None = None,
    http_headers: Any = None,
    http_body: str | None = None,
    http_body_format: str | None = None,
    http_raw_type: str | None = None,
    http_urlencoded: Any = None,
    http_form_data: Any = None,
) -> str:
    """操作配置的指纹：SQL / URL / 捕获规则任一变化 → 指纹变化。

    2026-10-10（0047）补上 **http 请求形状**：此前只哈希 op_type / sql_text /
    http_url / capture_rules，于是改 Headers、改正文、切正文格式都不会让快照
    失效 —— 预览会拿**旧正文**跑出来的变量冒充当前配置的结果，正是本模块
    docstring 要防的那类「让人相信一条没测过当前配置的规则」。
    http_* 参数全部带默认值：db_query 的调用方与既有测试不用改。

    为什么它承重
    ------------
    快照的语义是「**这份值是那份配置跑出来的**」。配置改了（SQL 加了个
    WHERE、把 ``$.data.token`` 改成 ``$.data.accessToken``），旧快照就不再描述
    当前配置。此时预览仍能渲染出变量，但那份值可能根本不是现在这条规则会
    产出的 —— 不标注就等于**让人相信一条测过但没测当前这一条的规则**
    （BankOpDialog.applyPreview 里对「每行测试」结论做过同一件事，
    见其注释）。所以读侧必须比对指纹并把结论摆在界面上。

    ``sort_keys=True`` 让 dict 的键序不影响指纹；``default=str`` 防脏数据
    （capture_rules 里塞了不可序列化对象）抛异常 —— 抛了就等于「预览直接 500」。
    """
    payload = json.dumps(
        {
            "op_type": op_type or "",
            "sql_text": sql_text or "",
            "http_url": http_url or "",
            "capture_rules": capture_rules if capture_rules is not None else [],
            # 下面七个只在 http_request 下有值；db_query 全是 None/空。
            # ⚠️ 但**指纹值对每一行都变**（payload 多了 8 个键，sha 必然不同）——
            # 包括 db_query。所以升级后所有存量快照都会显示一次「配置已改」，
            # 那是诚实的：它们确实不是在当前请求形状下跑出来的。变的是绝对值，
            # 不是相对关系（两条一模一样的 db_query 仍然同指纹）。
            "http_method": http_method or "",
            "http_headers": http_headers if http_headers is not None else {},
            "http_body": http_body or "",
            "http_body_format": http_body_format or "",
            "http_raw_type": http_raw_type or "",
            "http_urlencoded": http_urlencoded if http_urlencoded is not None else [],
            "http_form_data": http_form_data if http_form_data is not None else [],
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:64]


def fingerprint_of(op: Any) -> str:
    """op-like 对象的配置指纹（getattr 防御：调用方可能传测试替身）。

    新列一律 ``getattr(op, ..., None)`` 而不是直接取值：``execute_steps_detailed``
    的 op-like 测试替身没有这些属性，直接读会 AttributeError 把整个执行路径打穿。
    """
    return operation_fingerprint(
        getattr(op, "op_type", None),
        getattr(op, "sql_text", None),
        getattr(op, "http_url", None),
        getattr(op, "capture_rules", None),
        getattr(op, "http_method", None),
        getattr(op, "http_headers", None),
        getattr(op, "http_body", None),
        getattr(op, "http_body_format", None),
        getattr(op, "http_raw_type", None),
        getattr(op, "http_urlencoded", None),
        getattr(op, "http_form_data", None),
    )


# ---------------------------------------------------------------------------
# 进程内缓存
# ---------------------------------------------------------------------------
# (project_id, operation_id) -> 已提交进库的 captures 指纹
#
# 只记指纹、**不记时刻**：MEMO_TTL 的定期回落读删掉之后，写入时刻在这里已经
# 没有任何消费者了。留着它会让人以为还有一条基于时间的判定（曾经有过，且被
# 一条并不需要它的兜底掩盖着真实语义）。

_MEMO: dict[tuple[int, int], str] = {}


def memo_stats() -> dict[str, int]:
    """测试用：缓存条目数（验「稳态零写」时顺带验缓存确实命中）。"""
    return {"entries": len(_MEMO)}


def _memo_get(key: tuple[int, int]) -> str | None:
    """取已提交进库的指纹；没有条目返回 None（调用方据此回落读库）。"""
    return _MEMO.get(key)


def _memo_put(key: tuple[int, int], fp: str) -> None:
    # 淘汰的是「最久没被用到」的一半，不是「插入最早」的一半。
    #
    # dict 对**已存在的 key** 重新赋值不会改变它的位置（3.7+ 保序插入语义）。
    # 所以不先把 key 挪到末尾的话，一个每次请求都在 _memo_put 的**热**键会永远
    # 停在最前面，触顶时反被第一批淘汰掉 —— 恰恰是最该留的那些。后果良性（淘汰
    # 只意味着下次回落读一次库，仍正确），但那正是这个缓存要省的东西，白丢。
    #
    # pop + 重新赋值 = 移到末尾 = 标记为「刚刚用过」，顺带把热键的命中留在内存里。
    if len(_MEMO) >= _MEMO_MAX:
        # 只在触顶时发生；正常项目数到不了 4096。
        for k in list(_MEMO)[: _MEMO_MAX // 2]:
            _MEMO.pop(k, None)
    _MEMO.pop(key, None)
    _MEMO[key] = fp


def reset_memo() -> None:
    """清空进程内缓存（测试夹具 / 显式重来）。"""
    _MEMO.clear()


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------

class WriteOutcome(str):
    """写入判定的结果标签（字符串枚举，便于测试直接断言）。"""


WROTE = "wrote"                        # 真的写了库
SKIPPED_UNCHANGED = "skipped_unchanged"  # 值没变，零 DB 读写
SKIPPED_THROTTLED = "skipped_throttled"  # 值变了，但落在节流窗口内
SKIPPED_NOOP = "skipped_noop"          # 没东西可记（无 id / 空捕获 / 无 session）


async def record_capture(
    session: AsyncSession | None,
    project_id: int | None,
    operation_id: int | None,
    op: Any,
    capture: dict[str, Any] | None,
    *,
    force: bool = False,
) -> str:
    """把一次捕获记进快照表。返回 :data:`WROTE` 或某个 ``SKIPPED_*`。

    - ``force=True``（编辑器「试一试」，用户发起、低频）→ **总是写**。
    - ``force=False``（真实 mock 调用，热路径）→ **值变了才写**，且加
      :data:`THROTTLE_SECONDS` 最小间隔节流。

    **绝不打断调用方**：任何异常都吞掉并记 warning。快照是增值功能，
    写不进去不该让 mock 响应变成 500（与 ``_upsert_project_writes`` 同一立场）。

    ``session`` 在这里只有两个用途，**都不用于写**：
    1. 「调用方是不是给了上下文」的判据（``None`` → 静默跳过，不写脏行）；
    2. 缓存不足为凭据时**回落读一次库**（拿的是调用方的事务，只读，不提交）。
    """
    try:
        return await _record_capture(
            session, project_id, operation_id, op, capture, force=force,
        )
    except Exception as e:  # noqa: BLE001 —— 见 docstring：绝不打断调用方
        logger.warning(
            "捕获快照写入失败（已忽略，不影响本次响应）：%s: %s", type(e).__name__, e,
        )
        return SKIPPED_NOOP


async def _record_capture(
    session: AsyncSession | None,
    project_id: int | None,
    operation_id: int | None,
    op: Any,
    capture: dict[str, Any] | None,
    *,
    force: bool,
) -> str:
    if session is None or project_id is None or operation_id is None:
        # 调用方没给上下文（单测替身 / 内部调用）——静默跳过，不要写脏行
        return SKIPPED_NOOP
    captures = build_captures(capture)
    if not captures:
        # 一个变量都没捕到：不记。否则会在库里造出一行 captures=[] 的
        # "空快照"，预览侧还得特判它到底是"没跑过"还是"跑了但没捕到"
        return SKIPPED_NOOP

    fp = captures_fingerprint(captures)
    now = int(time.time())
    key = (int(project_id), int(operation_id))

    # ---- 缓存命中且值没变 → 零 DB 读、零 DB 写（稳态的绝大多数请求） ----
    if not force and _memo_get(key) == fp:
        return SKIPPED_UNCHANGED

    # ---- 缓存不足为凭据 → 回落读库，以库里的值为准 ----
    row = (
        await session.execute(
            select(BankOperationCaptureCache).where(
                BankOperationCaptureCache.project_id == project_id,
                BankOperationCaptureCache.operation_id == operation_id,
            )
        )
    ).scalar_one_or_none()

    if row is not None:
        # **指纹比对只对 force=False 生效**。force=True（编辑器「试一试」）是
        # 「总是写」：用户此刻明确在编辑器里点出来，他看到的预览/结果就必须与
        # 库里的快照一致，不能因为"上次也是这个值"就跳过 —— 那样新鲜度标注
        # 会停在一个几分钟前的时刻，而用户刚跑完。实测过这条：
        # force 分支套上指纹短路后，界面上「刚试运行过但标注还是 3 分钟前」。
        if not force:
            if captures_fingerprint(row.captures) == fp:
                _memo_put(key, fp)
                return SKIPPED_UNCHANGED
            if now - int(row.captured_at or 0) < THROTTLE_SECONDS:
                # 值确实变了，但落在节流窗口内。缓存记的仍然是**库里那一份**的
                # 指纹 —— 记新的会让下一次调用误判成"没变"而永久跳过，
                # 那正是"节流退化成永不更新"的坑
                _memo_put(key, captures_fingerprint(row.captures))
                return SKIPPED_THROTTLED

    fp_config = fingerprint_of(op)

    # ---- 真要写才开独立事务（稳态 / 跳过路径上一条连接都不额外借） ----
    written = await _write_snapshot(
        project_id=int(project_id),
        operation_id=int(operation_id),
        captures=captures,
        captured_at=now,
        fp_config=fp_config,
    )
    if not written:
        return SKIPPED_NOOP

    # 只在**独立事务真的提交成功**之后才记缓存。这仍是承重的一步：记早了，
    # 提交失败时缓存会说"已经写过了"而库里没有，下一次调用就被永久跳过。
    # （与 TTL 无关 —— TTL 兜的就是这个不一致，但它兜的根因是"快照寄生在请求
    # 事务里"；独立事务把根因去掉了，这条顺序就再没有对应的失效场景。）
    _memo_put(key, fp)
    return WROTE


async def _write_snapshot(
    *,
    project_id: int,
    operation_id: int,
    captures: list[dict[str, Any]],
    captured_at: int,
    fp_config: str,
) -> bool:
    """在**自己的 session、自己的事务**里落一行快照。返回 True = 已提交。

    为什么必须是独立事务（2026-10-02 改）
    -----------------------------------
    之前快照是拿调用方的 session 写的，于是它的生死被 mock 请求的成败绑架：
    响应在渲染 / 写日志阶段失败 → 整个事务回滚 → 库里没有那行 → 而缓存已经
    记下「写过了」→ 之后每次判定都说「没变、跳过」，快照永远不出现，只能靠
    一个定期读库兜底去发现。

    独立事务把这件事从语义上摆正：**前置步骤已经真的打到数据库上了，那次执行
    撤不回来**；值确实产生了，把它的快照一起回滚反而不符合事实。快照的成败只
    由它自己的事务决定，「缓存说写过了而库里没有」这种不一致于是不存在，
    定期回落读也就没有存在理由了。

    为什么"只有真要写"才借这条连接
    ------------------------------
    稳态（缓存命中且值没变）与跳过路径（空捕获 / 节流窗口内）都在到达这里之前
    就 return 了，不会走到这里。也就是热路径稳态**不额外借连接**；多借的那一次
    只发生在「值真的变了、且过了节流窗口」时 —— 频率以分钟计。

    连接池被占满时会等 ``pool_timeout``（默认 30s）—— 这是**如实记下的取舍**，
    不是疏忽：那个池本来就是每个请求各借一条的那一个（pool_size=5 +
    max_overflow=10），而要走到这里必须先有 15 个并发请求把池占住，那时
    所有请求都在排队了，快照再借一条并不改变局面。为它加超时/降级只会引入
    "commit 被打断"这种更难查的状态，收益却接近零。

    仍然吞异常（由 :func:`record_capture` 的外层兜底）：快照是增值功能，
    写不进去不该让 mock 响应变 500（与 ``_upsert_project_writes`` 同一立场）。
    冲突 / 死锁时换一个**全新的** session 重试一次（不能复用刚才那个 —— 它的
    事务已经废掉），再失败就 best-effort 放弃。
    """
    for attempt in (1, 2):
        try:
            async with SessionLocal() as own:
                target = (
                    await own.execute(
                        select(BankOperationCaptureCache).where(
                            BankOperationCaptureCache.project_id == project_id,
                            BankOperationCaptureCache.operation_id == operation_id,
                        )
                    )
                ).scalar_one_or_none()
                if target is None:
                    # 行不存在 → 插入；也覆盖"并发的另一发刚好把行删了"的竞态
                    own.add(BankOperationCaptureCache(
                        project_id=project_id, operation_id=operation_id,
                        captures=captures, captured_at=captured_at,
                        config_fp=fp_config,
                    ))
                else:
                    target.captures = captures
                    target.captured_at = captured_at
                    target.config_fp = fp_config
                await own.commit()
            return True
        except Exception as e:  # noqa: BLE001 —— 并发写同一行的死锁 / 连接抖动
            logger.warning(
                "捕获快照独立事务写入失败（第 %d 次）：op=%s err=%s",
                attempt, operation_id, e,
            )
            # `async with` 退出时 session 已关闭（未提交的事务随之回滚），
            # 下一轮是新 session、新事务，干净重跑。
    return False


async def delete_capture_snapshots(
    session: AsyncSession, project_id: int, operation_ids: list[int] | None = None,
) -> None:
    """删快照（删操作 / 删项目走应用层清理；无外键所以必须显式来一趟）。"""
    stmt = delete(BankOperationCaptureCache).where(
        BankOperationCaptureCache.project_id == project_id
    )
    if operation_ids is not None:
        stmt = stmt.where(BankOperationCaptureCache.operation_id.in_(operation_ids))
    await session.execute(stmt)


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------

def sample_to_preview_value(item: dict[str, Any]) -> Any:
    """把一条快照还原成能喂模板的样例值。

    按 ``type`` 还原，让预览里的类型与真实运行一致（``${x + 1}`` 该报错就报错，
    不该因为样例是字符串而静默给出另一个答案）：
    - number → 能转 int 就 int，否则 float
    - bool → True/False
    - null → None
    - datetime → 去引号还原（2026-10-12 起 ``_scalar_text`` 对 datetime 直接
      吐**本机时区裸串**，走这支是 no-op；带引号的老格式快照才真去引号。
      两种格式都要容忍：老快照的指纹与新算法不同，会自然失效重生，但重生前
      预览仍可能读到它）
    - list / dict / str → 保持原样（list/dict 是**结构占位**，不是真数据）
    """
    typ = str(item.get("type") or "str")
    sample = item.get("sample")
    if typ == "null":
        return None
    if typ == "bool":
        return sample == "true"
    if typ == "datetime":
        # datetime 的 sample 是 json.dumps 过的（库里是 '"2026-10-12 04:26:15"'
        # 这样带字面引号的串）。原样喂模板会渲染出 "\"...\"" —— 用户在预览里
        # 看到一层转义引号，还以为是模板写错了。这里还原成裸字符串。
        if isinstance(sample, str):
            try:
                inner = json.loads(sample)
            except (ValueError, TypeError):
                return sample
            return inner if isinstance(inner, str) else sample
        return sample
    if typ == "number":
        text = str(sample)
        try:
            return int(text)
        except (TypeError, ValueError):
            try:
                return float(text)
            except (TypeError, ValueError):
                return 0
    if typ == "list":
        # 空列表会让 ${x[0]} 抛下标越界；给一个占位元素让模板能继续渲染，
        # 但它不是真数据 —— 界面上有「上次调用的值」标注兜着
        return [sample if sample not in (None, "") else "?"]
    if typ == "dict":
        return {"_sample": sample if sample not in (None, "") else "?"}
    return sample


class SnapshotView:
    """一条快照 + 它相对**当前配置**的新鲜度判定。"""

    __slots__ = ("operation_id", "op_name", "captured_at", "captures",
                 "stale", "config_fp", "row_fp")

    def __init__(
        self,
        operation_id: int,
        op_name: str,
        captured_at: int,
        captures: list[dict[str, Any]],
        config_fp: str | None,
        row_fp: str | None,
    ) -> None:
        self.operation_id = operation_id
        self.op_name = op_name
        self.captured_at = captured_at
        self.captures = captures
        self.config_fp = config_fp
        self.row_fp = row_fp
        # 配置指纹对不上 → 这份快照描述的是**改之前**的配置。
        #
        # 判据的**方向**是承重的：``config_fp is None``（操作已被删 / 查不到）
        # 也算 stale。也就是"证不出一致就当不一致"（fail-closed），而不是
        # "两边都非空才比"（fail-open）—— 后者会在操作被删后**静默宣称新鲜**，
        # 那正好是本项目吃过两次亏的那类"绿灯 + 静默死"：界面上标着
        # 「上次调用的值 · 3 分钟前」，而那条操作压根不存在了。
        self.stale = config_fp is None or row_fp != config_fp

    @property
    def var_names(self) -> list[str]:
        return [str(c.get("var")) for c in self.captures if c.get("var")]

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "op_name": self.op_name,
            "captured_at": self.captured_at,
            "vars": self.var_names,
            "stale": self.stale,
        }


def _clean_captures(raw: Any) -> list[dict[str, Any]]:
    """脏数据清洗：只保留 {var,type,sample} 三键齐全的 dict 项。

    库里这一列是 JSON，手改库 / 降级残留 / 未来换实现都可能塞进非预期形状。
    读取侧必须挡住，否则 ``item.get("var")`` 在一个 str 上抛 AttributeError，
    实时预览直接 500。
    """
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        var = item.get("var")
        if not isinstance(var, str) or not var:
            continue
        sample = item.get("sample")
        out.append({
            "var": var,
            "type": str(item.get("type") or "str"),
            "sample": sample if isinstance(sample, str) else _scalar_text(sample),
        })
    return out


async def load_snapshots(
    session: AsyncSession, project_id: int,
) -> dict[int, SnapshotView]:
    """读项目下全部快照，并逐条比对**当前**配置算出 ``stale``。

    一次 SELECT 取快照 + 一次 SELECT 取操作配置，两条语句，不逐行回查。
    """
    rows = (
        await session.execute(
            select(BankOperationCaptureCache).where(
                BankOperationCaptureCache.project_id == project_id
            )
        )
    ).scalars().all()
    if not rows:
        return {}

    ops = {
        op.id: op
        for op in (
            await session.execute(
                select(BankOperation).where(
                    BankOperation.project_id == project_id,
                    BankOperation.id.in_([r.operation_id for r in rows]),
                )
            )
        ).scalars().all()
    }
    out: dict[int, SnapshotView] = {}
    for row in rows:
        op = ops.get(row.operation_id)
        out[row.operation_id] = SnapshotView(
            operation_id=row.operation_id,
            op_name=(op.name if op is not None else f"操作 #{row.operation_id}"),
            captured_at=int(row.captured_at or 0),
            captures=_clean_captures(row.captures),
            config_fp=(fingerprint_of(op) if op is not None else None),
            row_fp=str(row.config_fp or ""),
        )
    return out


async def load_snapshot(
    session: AsyncSession, project_id: int, operation_id: int,
) -> SnapshotView | None:
    """读单个操作的快照（数据银行弹窗的新鲜度标注用）。"""
    views = await load_snapshots(session, project_id)
    return views.get(operation_id)


# ---------------------------------------------------------------------------
# 预览侧：把快照喂进 vars.global
# ---------------------------------------------------------------------------

_VARS_BANK_RE = re.compile(
    r"""vars\s*\.\s*global\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_]*)|\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*\])""",
)
_PLACEHOLDER_RE = re.compile(r"\$\{(.*?)\}", re.S)


def referenced_bank_vars(template: str | None) -> set[str]:
    """模板里引用到的 ``${vars.global.X}`` 的变量名集合。

    只取这些名字去喂快照有两个好处：
    1. 界面上「这条预览的值来自哪个操作」说得准 —— 没被引用的操作不会
       平白出现在标注里，让人以为预览用了它。
    2. 两个操作捕获同名变量时的歧义只在**真被引用**时才需要裁决；
       没引用的那个卷进来纯属添乱。
    """
    if not template:
        return set()
    names: set[str] = set()
    for block in _PLACEHOLDER_RE.findall(template):
        for m in _VARS_BANK_RE.finditer(block):
            name = m.group(1) or m.group(2)
            if name:
                names.add(name)
    return names


def bank_vars_from_snapshots(
    views: dict[int, SnapshotView], wanted: set[str],
) -> tuple[dict[str, Any], list[SnapshotView], dict[str, int]]:
    """把快照拼成 ``vars.global`` 样例值。

    返回 ``(bank, 命中的快照列表, 变量 → 操作 id)``。

    同名变量由**最近一次捕获**的那条胜出（``captured_at`` 大者），并排全部
    命中的快照给标注用 —— 界面必须告诉用户这个值"上次"是什么时候、来自
    哪条操作，不能让他对着一个来路不明的值做判断。
    """
    owners: dict[str, tuple[int, SnapshotView]] = {}
    contributors: dict[int, SnapshotView] = {}
    for view in views.values():
        for item in view.captures:
            var = str(item.get("var") or "")
            if var not in wanted:
                continue
            # 落选的那条也要进 contributors：两个操作产出同名变量是真实存在的
            # 歧义，界面只显示一条就会让人以为值一定来自它。真实运行时是按
            # 步骤顺序合并（后执行者覆盖先执行者），与"最近一次捕获胜出"
            # 未必一致 —— 这个差别必须让用户看见，不能替他决定。
            contributors.setdefault(view.operation_id, view)
            prev = owners.get(var)
            if prev is None or view.captured_at >= prev[1].captured_at:
                owners[var] = (view.operation_id, view)

    bank: dict[str, Any] = {}
    var_owner: dict[str, int] = {}
    for var, (_op_id, view) in owners.items():
        item = next(
            c for c in view.captures if str(c.get("var")) == var
        )
        # 🚨 `type == "null"` 的条目**不进 bank**（2026-10-14 二期门对抗验证 P0-1）。
        #
        # 它是**零命中**的捕获规则留下的：`capture_values` 对没匹配上的规则给的是
        # `{name: None}`，序列化后就是 `{"type": "null", "sample": "null"}`。
        # 它表达的是"这条规则上次没匹配上"，**不是**"这个变量的值是 null"。
        # 放进 bank 就等于宣称"快照有值"，于是 `_merge_global` 的
        # `if name in bank and not persisted_newer: return` 会把变量表的持久值
        # 挡在外面 —— 预览渲染 `null`，而真跑（`mock.py::_load_bank_vars` 只读表）
        # 渲染真值，**同一个模板预览与真跑分叉**。
        # 触发条件是"某条捕获规则上次零命中"，真实使用里很常见（可选字段、
        # 只在部分响应里出现的 token），不是构造出来的边角。
        #
        # 只跳 `null`：**掩码项不受影响** —— 掩码（`sample == "***"`）的 `type`
        # 是**真实类型**（str/number/…），不是 `"null"`。
        if str(item.get("type") or "") == "null":
            continue
        bank[var] = sample_to_preview_value(item)
        var_owner[var] = view.operation_id

    used = [contributors[i] for i in sorted(contributors)]
    return bank, used, var_owner