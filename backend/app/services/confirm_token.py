"""写操作的确认票据：让「用户确认的行数」与「实际执行的语句」绑定。

为什么需要（TOCTOU）：只做「返回计数 → 弹框 → 重发同一请求」时，用户在红框上
看到「将影响 3 行」，点确认前的 100ms 里 SQL 草稿可能被改掉（或另一个成员改了
这条操作），实际执行的是另一条语句。红框的全部价值就是「你确认的那个数字，
就是会执行的那个数字」—— 没有 token 绑定，这个价值在并发 / 多标签 / 自动化
场景下归零。

票据绑四样东西，缺一样就等于红框形同虚设：
  ``sql_digest``：草稿 SQL 的摘要 —— 防「确认后改 SQL」
  ``context_digest``：**数据源 + request_ctx + is_write** 的摘要
    防「切错数据源」与「换一批绑定值」
  过期时间 —— 防「拿旧红框确认新语句」
  一次性消费 —— 防「快速点两下 ▶」= 两次写入

================================================================================
为什么 context 也要绑（只绑 SQL 是不够的）
================================================================================
实测：红框在**库A**数出 ``affected_rows=3``，把 ``datasource_id``
换成**库B**再带同一张票确认 → **票据通过，execute_operation 真的对库B 写了**。
只绑 SQL 的话，**计数对象与写入对象可以不是同一个库** —— 这正是最常见的误操作
形态（切错数据源）。调用方不可信：前端能改、脚本能改、任何人能直接打 API。

票据格式（4 段，用 ``.`` 分隔）::

    <sql_digest>.<context_digest>.<expiry>.<nonce>.<sig>

``nonce`` 是 32 位随机十六进制。**没有 nonce 会怎样**（实测）：
``expiry`` 是秒级的，同一秒内为**同一条 SQL**签的两张票**字节完全相同**，
于是第二张被当成第一张的重放 —— ``test_bank_preview.py`` 跑 6 次红 3 次。
调用方不可信不等于可以省随机性：这是签发侧的缺陷，不是调用方的问题。

================================================================================
多 worker / 多副本：密钥与消费态都必须跨进程
================================================================================
出厂是单进程（Dockerfile CMD 无 ``--workers``），但 ``--workers 4`` 或
第二个容器挂 nginx 后面是这类自托管产品最常见的下一步。**双进程实测**：

场景1（不设 ``SIMMOCK_CONFIRM_SECRET``，各进程 ``os.urandom(32)``）：
  worker A 签发 → worker B 校验 = ``(False, '确认票据无效或已失效')``
  → **功能 100% 不可用**。
场景2（所有副本配同一个 ``SIMMOCK_CONFIRM_SECRET``，但消费态在进程内 dict）：
  worker B 校验 #1 = ``(True,'')`` → 校验 #2 = ``(True,'')``
  → **同一票据被重复接受 = 两次写入**。**这条比场景1 更糟**（静默双写）。

所以两件事都必须落到进程外，本模块两条都做了：
  1. **密钥**：``docker-entrypoint.sh`` 照抄 ``jwt_secret`` 的做法，把
     ``SIMMOCK_CONFIRM_SECRET`` 落到 ``/app/data/confirm_secret``
     （**同 volume，多副本天然共享**）。
  2. **消费态**：``simmock_confirm_token_uses`` 表，唯一索引
     ``uq_simmock_confirm_token_uses_token``。插入冲突 = 已用过 = 409，
     由**数据库**保证跨进程一次性，不是靠进程内 dict。

残留假设（明写，不假装没有）：**没有设置 ``SIMMOCK_CONFIRM_SECRET`` 时，
多 worker 部署仍然不可用**（每进程一份随机密钥）。``app.main.lifespan``
对此做 fail-fast：宁可启动失败，也不要静默半坏。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.confirm_token_binding import ConfirmTokenBinding
from app.models.confirm_token_use import ConfirmTokenUse

TTL_SECONDS = 600

# 已消费 token 的保留时长（略大于 TTL，够覆盖过期后的重放尝试）
_CONSUMED_TTL = TTL_SECONDS + 60

# 消费表 GC 的节流：每 N 次消费扫一次过期行。写操作确认本来就是低频事件，
# 不需要每张票都发一条 DELETE；这里只是不让表无限增长。
_GC_EVERY = 50
_gc_ticks = 0
_binding_ticks = 0

_secret_cache: str | None = None


def _secret() -> str:
    global _secret_cache
    if _secret_cache is None:
        _secret_cache = (
            os.environ.get("SIMMOCK_CONFIRM_SECRET") or os.urandom(32).hex()
        )
    return _secret_cache


def secret_is_shared() -> bool:
    """密钥是否来自部署配置（而非进程内随机生成）。

    多 worker / 多副本下这是可用性的前提：进程内随机密钥 = 别的进程
    一张票都验不过。``app.main.lifespan`` 用它做 fail-fast。
    """
    return bool(os.environ.get("SIMMOCK_CONFIRM_SECRET"))


def detected_worker_count(default: int = 1) -> int:
    """尽力探测 worker 数；探测不到就返回 ``default``（1 = 安全的单进程假设）。

    只认两种显式声明（``WEB_CONCURRENCY`` / ``--workers N``），不做启发式猜测
    —— 宁可漏判（退化成不 fail-fast，行为与今天一致），也不误判（把正常的
    单进程部署卡在启动上）。
    """
    raw = os.environ.get("WEB_CONCURRENCY", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    argv = sys.argv
    for i, arg in enumerate(argv):
        if arg in ("-w", "--workers") and i + 1 < len(argv):
            if argv[i + 1].isdigit() and int(argv[i + 1]) > 0:
                return int(argv[i + 1])
        elif arg.startswith("--workers="):
            val = arg.split("=", 1)[1]
            if val.isdigit() and int(val) > 0:
                return int(val)
    return default


def sql_digest(sql: str) -> str:
    """SQL 摘要。只用于比对「是否被改过」，不需要抗碰撞的秘密性。"""
    return hashlib.sha256((sql or "").encode("utf-8")).hexdigest()[:32]


def context_digest(
    datasource_id: int | None,
    request_ctx: dict[str, Any] | None,
    is_write: bool,
    extra: str = "",
) -> str:
    """「写到哪里、带什么绑定值、是不是写」的摘要。

    用 ``\\x00`` 分隔拼一个字符串再 digest：**分隔符不可能出现在任何一个分量里**
    （数据源 id 是 int、request_ctx 走 JSON 序列化、is_write 是单个字符），
    所以 ``(1, "23")`` 与 ``(12, "3")`` 这类**拼接歧义**不存在。
    （直接拼字符串而不加分隔符就会歧义 —— 这类错误一旦犯就是静默的。）

    request_ctx 必须 ``sort_keys``：同一个绑定集合 ``{"a":1,"b":2}`` 与
    ``{"b":2,"a":1}`` 语义相同，字典序不同会让红框在无意义的地方失效。
    """
    try:
        ctx_blob = json.dumps(
            request_ctx or {}, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), default=str,
        )
    except (TypeError, ValueError):  # pragma: no cover —— default=str 已兜底
        ctx_blob = repr(sorted((request_ctx or {}).items(), key=repr))
    parts = [
        "" if datasource_id is None else str(datasource_id),
        ctx_blob,
        "1" if is_write else "0",
    ]
    if extra:
        # 调用方追加的绑定维度（如「红框上的影响行数」）。空串时不拼，
        # 默认语义与旧票据逐字节一致。
        parts.append(str(extra))
    payload = "\x00".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _sign(payload: str) -> str:
    return hmac.new(
        _secret().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]


def issue(
    sql: str,
    datasource_id: int | None = None,
    request_ctx: dict[str, Any] | None = None,
    is_write: bool = False,
    *,
    extra: str = "",
) -> str:
    """签发票据：``<sql摘要>.<上下文摘要>.<过期秒>.<nonce>.<sig>``。

    nonce 是 32 位 ``secrets.token_hex(16)``：同一秒内为同一条 SQL 签的两张票
    必须是**不同的字节**，否则第二张会被第一张的消费态误判为重放。
    """
    d = sql_digest(sql)
    c = context_digest(datasource_id, request_ctx, is_write, extra)
    exp = str(int(time.time()) + TTL_SECONDS)
    nonce = secrets.token_hex(16)
    return f"{d}.{c}.{exp}.{nonce}.{_sign(f'{d}.{c}.{exp}.{nonce}')}"


def check_shape(
    token: str | None, sql: str,
    datasource_id: int | None = None,
    request_ctx: dict[str, Any] | None = None,
    is_write: bool = False,
    *,
    extra: str = "",
    mismatch_message: str = "内容已变更，请重新确认",
    context_mismatch_message: str = "数据源或绑定参数已变更，请重新确认",
    retry_hint: str = "请重新确认",
) -> tuple[bool, str]:
    """只做**无副作用**的校验：格式 / 签名 / 过期 / SQL 摘要 / 上下文摘要。

        通过返回 ``(True, "")``，否则返回 ``(False, 中文短语)``。短语是纯短语，
        由调用方拼进 AppError 文案 —— 不含任何英文异常类名（规格 §8 硬性条款）。

        消费态**不在这里**（它要写库）：见 :func:`verify`。

        文案按能力参数化：原先三处都写死 C8 的口径——「SQL 已变更」
        「请重新试运行」——于是模板用户被告知 SQL 变了（他没写过 SQL），建项目的
        用户被叫去「重新试运行」（没有这个动作）。现在每个调用点显式给出
        「变的是什么」和「下一步做什么」；不传时用中性措辞。默认值只是兜底，
        ``write_actions`` 里的调用点由测试的 AST 守卫强制全部显式传。
    """
    if not token:
        return False, "缺少确认票据"
    parts = token.split(".")
    if len(parts) != 5:
        # 3 段是老格式（无 context / 无 nonce），5 段是当前格式。
        # 本来也没有需要跨版本存活的票据（过期 10 分钟 + 进程重启即失效），
        # 所以不做兼容，直接判格式错。
        return False, "确认票据格式不正确"
    d, c, exp, nonce, sig = parts
    if not hmac.compare_digest(sig, _sign(f"{d}.{c}.{exp}.{nonce}")):
        return False, "确认票据无效或已失效"
    try:
        exp_i = int(exp)
    except ValueError:
        return False, "确认票据格式不正确"
    if time.time() > exp_i:
        return False, f"确认已过期，{retry_hint}"
    # 先比 SQL 摘要再比上下文摘要：反过来的话「确认过之后改了 SQL」会报
    # 「数据源已变更」，掩盖了「SQL 已变更」这个更有信息量、也更可操作的原因
    if d != sql_digest(sql):
        return False, mismatch_message
    if c != context_digest(datasource_id, request_ctx, is_write, extra):
        # extra 必须参与比对：只把它拼进 issue 而不在 check 这侧比较，
        # 带 extra 的票会**永远**以上下文文案被拒——预览→确认在正常路径上
        # 就断了，而「预览后行数变了也 409」的测试会因此假绿（拒绝原因
        # 根本不是行数变化）。票据里的 extra 不可反解，无法把「行数变了」
        # 与「数据源变了」分开报；调用方用 context_mismatch_message 写
        # 组合文案。
        return False, context_mismatch_message
    return True, ""


async def _consume_row(
    session: AsyncSession, token: str, retry_hint: str = "请重新确认",
) -> tuple[bool, str]:
    """插入消费记录。唯一索引冲突 = 已用过。

    消费与业务写**分开提交**是承重的：若与业务写同事务，业务失败回滚会把
    消费记录一起撤掉，这张票就能再用一次 —— 而它对应的红框用户已经看过了。
    （反过来「消费成功但业务失败」只是让用户多点一次，可接受。）
    """
    global _gc_ticks
    # token[:200] 只是列宽兜底。真实票据恒为 142 字符，且 verify() 先过
    # check_shape（签名必须由本进程密钥算出），所以**截断分支不可达** ——
    # 不会因为截断把两张不同的票撞成同一张。
    row = ConfirmTokenUse(token=token[:200])
    try:
        session.add(row)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return False, f"该确认已用过，{retry_hint}"
    _gc_ticks += 1
    if _gc_ticks % _GC_EVERY == 0:
        await _gc(session)
    return True, ""


async def _gc(session: AsyncSession) -> None:
    """清掉过期很久的消费记录，避免表无限增长。"""
    try:
        await session.execute(
            delete(ConfirmTokenUse).where(
                ConfirmTokenUse.consumed_at < time.time() - _CONSUMED_TTL
            )
        )
        await session.commit()
    except Exception:  # pragma: no cover —— GC 失败绝不能影响主流程
        await session.rollback()


# ---------------------------------------------------------------------------
# 0095：票据 → 签发时版本列表（跨请求 typed 漂移分类）
# ---------------------------------------------------------------------------


def token_digest(token: str) -> str:
    """票据的稳定身份（0095）：sha256 十六进制。分类表只认这个值。"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


async def bind_versions(
    session: AsyncSession, token: str, versions: list[str] | None,
) -> None:
    """签票时落版本绑定（best-effort，**绝不影响签票主流程**）。

    只绑定非空版本列表：旧协议上下文没有版本段，绑空列表会让分类把
    「没有版本」误当成「版本列表为空」。重复绑定以第一次为准（nonce
    保证票据字节唯一，正常路径不会重复）。

    失败只让执行期分类退化为通用拒绝——绑定是分类增强，不是安全门。
    """
    global _binding_ticks
    rows = list(versions or [])
    if not token or not rows:
        return
    try:
        async with session.begin_nested():
            session.add(ConfirmTokenBinding(
                token_digest=token_digest(token),
                versions_json=json.dumps(rows, ensure_ascii=False),
                expires_at=int(time.time()) + TTL_SECONDS,
            ))
            await session.flush()
    except IntegrityError:
        pass  # 同一张票重复绑定：首绑生效
    except Exception:  # pragma: no cover —— 分类增强不能打断签票
        pass
    _binding_ticks += 1
    if _binding_ticks % _GC_EVERY == 0:
        await gc_bindings(session)


async def stored_versions(
    session: AsyncSession, token: str, now: int | None = None,
) -> list[str] | None:
    """取签发时绑定的版本列表；无记录 / 已过期 / 形状坏一律 None。

    返回值只供服务端重建票据上下文使用，调用方**不得**把它写进响应体。
    """
    row = (await session.execute(
        select(ConfirmTokenBinding)
        .where(ConfirmTokenBinding.token_digest == token_digest(token))
        .limit(1)
    )).scalars().first()
    if row is None:
        return None
    moment = int(time.time() if now is None else now)
    if int(row.expires_at) < moment:
        return None
    try:
        versions = json.loads(row.versions_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(versions, list) or not all(
        isinstance(v, str) for v in versions
    ):
        return None
    return versions


async def gc_bindings(session: AsyncSession, now: int | None = None) -> int:
    """删过期绑定，返回删除行数；失败吞掉（GC 不能影响主流程）。

    **调用契约（P3，务必遵守）**：本函数会 ``commit`` 当前事务，只能在
    调用方没有未提交业务写时调用。当前两个调用点都满足：路由签票分支
    与 V2 ``execute_delete_step`` 都在任何业务写之前。新增调用点若在
    业务写之后，必须改为传独立 session，否则会提前提交半成品。
    票据过期后分类表再无用途，所以不额外保留窗口。
    """
    moment = int(time.time() if now is None else now)
    try:
        result = await session.execute(
            delete(ConfirmTokenBinding).where(
                ConfirmTokenBinding.expires_at < moment
            )
        )
        await session.commit()
        return int(result.rowcount or 0)
    except Exception:  # pragma: no cover —— GC 失败不能影响主流程
        await session.rollback()
        return 0


async def verify(
    session: AsyncSession, token: str | None, sql: str,
    datasource_id: int | None = None,
    request_ctx: dict[str, Any] | None = None,
    is_write: bool = False,
    *,
    extra: str = "",
    mismatch_message: str = "内容已变更，请重新确认",
    context_mismatch_message: str = "数据源或绑定参数已变更，请重新确认",
    retry_hint: str = "请重新确认",
) -> tuple[bool, str]:
    """校验并**消费**票据。通过返回 ``(True, "")``，否则 ``(False, 中文短语)``。

    次序刻意固定：形状/签名/过期 → SQL 摘要 → 上下文摘要 → 消费态。
    前三步都是无副作用的，**只有最后一步写库** —— 签名不匹配的票据
    绝不会在库里留下一行垃圾。

    文案参数（``mismatch_message`` / ``context_mismatch_message`` /
    ``retry_hint``）原样透传给 :func:`check_shape` 与 :func:`_consume_row`：
    「下一步做什么」是各能力自己的动作，见 ``check_shape`` 的说明。
    """
    ok, why = check_shape(
        token, sql, datasource_id, request_ctx, is_write,
        extra=extra,
        mismatch_message=mismatch_message,
        context_mismatch_message=context_mismatch_message,
        retry_hint=retry_hint,
    )
    if not ok:
        return False, why
    return await _consume_row(session, token or "", retry_hint)
