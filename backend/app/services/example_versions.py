"""响应模板历史版本服务（2026-08-31）。

职责：
- 每次 example 内容变更记录快照（与上一版内容相同则跳过，避免冗余）
- 回滚：把指定版本快照写回 example，并记一条 source=rollback 的版本
  （时间线完整：错误修改仍在历史里，可以再回滚到更早）
- 每 example 只保留最近 MAX_VERSIONS 条，超出删除最旧
"""

from __future__ import annotations

import asyncio

import json
import logging
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import (
    AppError,
    ErrorCode,
    app_error_from_value_error,
)
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion

logger = logging.getLogger(__name__)

# 每 example 保留的版本数上限（防无限增长；响应体可到 MEDIUMTEXT，50 版可控）
MAX_VERSIONS = 50

# 快照覆盖的可回滚字段（与 ExampleUpdate 对齐；api_id/sort_order 由系统管理）
SNAPSHOT_FIELDS: tuple[str, ...] = (
    "name",
    "status_code",
    "response_headers",
    "response_body",
    "response_format",
    "response_delay",
    "delay_strategy",
    "delay_min",
    "delay_max",
    "match_headers",
    "match_query",
    "match_body",
    "match_mode",
    "match_path_params",
    "pre_steps",
    "is_default",
    # 展示档位是用户决策，回滚必须一起恢复（2026-10-22 P3-2）。
    "asset_delivery",
    "is_recorded",
)


def snapshot_of(example: ApiExample) -> dict[str, Any]:
    """提取 example 的可回滚字段快照。"""
    return {f: getattr(example, f) for f in SNAPSHOT_FIELDS}


def _canonical(snap: dict[str, Any]) -> str:
    """规范化 JSON 串，用于"内容相同不重复记录"判断。

    2026-10-22 P3-6：`asset_delivery` 是后加进 SNAPSHOT_FIELDS 的；旧快照
    没有这个键，新快照是显式 None。两者语义相同（都=继承），比较时把 None
    去掉，避免上线后每个模板第一次保存都多记一版。
    """
    normalized = dict(snap)
    if normalized.get("asset_delivery") is None:
        normalized.pop("asset_delivery", None)
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True, default=str)


async def _lock_example_row(session: AsyncSession, example_id: int) -> None:
    """锁 example 行：同一 example 的「读版本号 → 插入」跨事务串行。

    只锁这一行，不锁版本表。版本唯一索引 (example_id, version_no) 上的
    空范围锁定读会取 supremum gap 锁：两个不同 example 并发首版时，
    双方各持 gap 锁再各自插入，实测 1213 死锁 10/10（2026-11-01 审计）。
    """
    await session.execute(
        select(ApiExample.id).where(ApiExample.id == example_id).with_for_update()
    )


async def _latest_version(
    session: AsyncSession, example_id: int, *, for_update: bool = False
) -> ExampleVersion | None:
    stmt = (
        select(ExampleVersion)
        .where(ExampleVersion.example_id == example_id)
        .order_by(ExampleVersion.version_no.desc())
        .limit(1)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def _latest_version_safe(
    session: AsyncSession, example_id: int
) -> ExampleVersion | None:
    """读最新版本，能看最新已提交、且绝不对空版本集加 gap 锁。

    先普通读探测：REPEATABLE READ 下旧快照可能看不到并发方刚提交的行，
    但「探测到有行」意味着索引范围非空，此时锁定读不会取 supremum gap
    锁，可以安全地拿到最新已提交版本。探测不到则返回 None；调用方插入
    若撞唯一键，再走强制锁定读重试（那时已知范围非空）。
    """
    if await _latest_version(session, example_id) is None:
        return None
    return await _latest_version(session, example_id, for_update=True)


async def _autocommit_session(session: AsyncSession) -> bool:
    """会话是否处于自动提交隔离（SAVEPOINT 在自动提交下会被立即释放）。

    两种来源都要认：引擎级 ``create_engine(isolation_level="AUTOCOMMIT")``
    写在 dialect 上；连接级 ``conn.execution_options(isolation_level=...)``
    只写在连接上，dialect 看不出来（三轮审计 P3-1：只认引擎级会让这种
    会话走 savepoint，RELEASE 报 1305）。
    """
    bind = session.get_bind()
    dialect = getattr(bind, "dialect", None) or getattr(
        getattr(bind, "engine", None), "dialect", None
    )
    if getattr(dialect, "_on_connect_isolation_level", None) == "AUTOCOMMIT":
        return True
    conn = await session.connection()
    # AsyncConnection 本身没有 get_execution_options()，走底层同步连接
    sync_conn = conn.sync_connection
    return sync_conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT"


def _is_duplicate_key(err: IntegrityError) -> bool:
    """只把 MySQL 1062 当「并发方先插了」；外键等其它完整性错误必须上抛。"""
    orig = getattr(err, "orig", None)
    args = getattr(orig, "args", ())
    return bool(args) and args[0] == 1062


async def _insert_version(
    session: AsyncSession,
    *,
    example_id: int,
    version_no: int,
    snapshot: dict[str, Any],
    source: str,
    user_id: int | None,
) -> ExampleVersion | None:
    """插一版；唯一键冲突（并发方先插了同号）返回 None。

    生产事务里用 savepoint 隔离失败：冲突只回滚这条 INSERT，不污染外层
    业务事务。测试夹具是 AUTOCOMMIT：SAVEPOINT 在自动提交模式下会被立即
    释放（RELEASE 报 1305），但失败语句本身不会污染事务，直接插即可。
    """
    values = {
        "example_id": example_id,
        "version_no": version_no,
        "snapshot": snapshot,
        "source": source,
        "created_by": user_id,
    }
    if await _autocommit_session(session):
        try:
            await session.execute(insert(ExampleVersion.__table__).values(**values))
        except IntegrityError as e:
            if _is_duplicate_key(e):
                return None
            raise
    else:
        try:
            async with session.begin_nested():
                await session.execute(
                    insert(ExampleVersion.__table__).values(**values)
                )
        except IntegrityError as e:
            if _is_duplicate_key(e):
                return None
            raise
    # 版本号计数器（0072）：与 example 行同锁前进，ETag / If-Match 只读它。
    # 为什么不能读版本表：REPEATABLE READ 下普通读 MAX() 会沿用旧快照，
    # 空版本集时更会返回 0；而对版本索引做锁定读在空范围上取 supremum gap
    # 锁，并发首版会 1213 死锁（2026-11-01 三轮审计 P1-1）。
    # 只前进不回退：_trim 删旧版本、或版本表被外部绕过写入导致编号回退时，
    # 倒退的 ETag 会让拿着更大号的客户端永远 409。
    # synchronize_session=False：不做 ORM 内存同步。这里本来就不需要同步——
    # 调用方只在 commit + refresh 之后读计数器（路由正是这么做的）；而 evaluate
    # 要在内存里对 WHERE 条件求值，对已 expire 属性的行为依赖 SQLAlchemy 版本
    # （2026-11-01 四轮审计在 2.0.36 上未复现 MissingGreenlet，但同步没有收益）。
    await session.execute(
        update(ApiExample)
        .where(
            ApiExample.id == example_id,
            ApiExample.latest_version_no < version_no,
        )
        .values(latest_version_no=version_no)
        .execution_options(synchronize_session=False)
    )
    return (
        await session.execute(
            select(ExampleVersion).where(
                ExampleVersion.example_id == example_id,
                ExampleVersion.version_no == version_no,
            )
        )
    ).scalar_one()


def latest_version_no(example: ApiExample) -> int:
    """example 行上的版本计数器（0 = 还没有任何版本）。

    供 If-Match 比较使用。**只读传入对象，不发 SQL**：调用方必须传入
    锁定读 + populate_existing 拿到的对象（`_get_example_or_404(...,
    for_update=True)`），那一次当前读会带回最新已提交的计数器。自己再发
    普通 SELECT 会踩 REPEATABLE READ 旧快照（2026-11-01 三轮审计 P1-1：
    空版本集被误判为 0，`If-Match: "0"` 被接受、正确的 ETag 反而 409）。
    锁定读版本表也不行：空范围的 supremum gap 锁会让并发首版死锁。
    """
    return int(example.latest_version_no or 0)


async def ensure_initial_version(
    session: AsyncSession,
    example: ApiExample,
    *,
    user_id: int | None = None,
) -> None:
    """存量 example 首次被修改前的兜底：没有 v1 就把当前（修改前）内容记为 v1。

    0015 上线前的老 example 没有 create 版本，若不补，第一次修改后
    用户将无法回滚到"改之前"的状态。
    """
    # 先锁 example 行，让「查有没有 v1 → 插入 v1」跨事务串行。否则人类
    # 无 If-Match 保存（不加行锁）与 AI apply 会同时插入 v1，后者实测
    # 1062 Duplicate entry（票据已消费 → 用户只能重新预览重试）。
    # 同一事务已持锁时这里是 no-op。
    await _lock_example_row(session, example.id)
    # 行锁只保证后续写入串行，不刷新调用方 identity map 里的旧对象。锁定读
    # 重取一次，漂移基线与 v1 才记「真正的改动前内容」而不是旧快照
    # （2026-11-01 三轮审计前的自查）。⚠️ 调用前不得有未 flush 的 example
    # 改动：`refresh` 之前的 autoflush 会先把它们写进 DB，v1 记到的就是
    # 改动后的内容（三轮审计 P3-3 实测）；当前所有调用点都在写入之前调用。
    await session.refresh(example, with_for_update=True)
    if await _latest_version(session, example.id) is not None:
        return
    # 旧快照可能看不到并发方已提交的 v1；插入撞唯一键等价于「已有 v1」，
    # 目标已达成，无需报错。
    await _insert_version(
        session,
        example_id=example.id,
        version_no=1,
        snapshot=snapshot_of(example),
        source="create",
        user_id=user_id,
    )


async def record_version(
    session: AsyncSession,
    example: ApiExample,
    *,
    source: str,
    user_id: int | None = None,
) -> ExampleVersion | None:
    """在当前事务内记录一版快照；内容与最近版本相同则返回 None。

    调用方需在 commit 前调用（与业务变更同事务，保证一致性）。
    """
    # 与 ensure_initial_version 同一把行锁：version_no = max+1 的读与插入
    # 必须跨事务串行，否则两个写者会算出同一个 version_no（唯一键冲突）。
    await _lock_example_row(session, example.id)
    snap = snapshot_of(example)
    for attempt in range(5):
        # 首次安全读（空集不锁 gap）；撞唯一键后已知范围非空，强制锁定读
        # 才能看到并发方刚提交的版本，重新计算 next_no。
        if attempt == 0:
            latest = await _latest_version_safe(session, example.id)
        else:
            latest = await _latest_version(
                session, example.id, for_update=True
            )
        if latest is not None and _canonical(latest.snapshot) == _canonical(snap):
            return None
        next_no = (latest.version_no + 1) if latest is not None else 1
        version = await _insert_version(
            session,
            example_id=example.id,
            version_no=next_no,
            snapshot=snap,
            source=source,
            user_id=user_id,
        )
        if version is not None:
            await _trim(session, example.id)
            return version
    # 持有 example 行锁时不应走到这里；真到了说明版本表被外部绕过锁写入。
    raise AppError(
        ErrorCode.CONFLICT,
        "版本号并发冲突，重试后仍失败，请刷新后重试",
        key="errors.example.versionRetryExhausted",
    )


async def ensure_current_state_versioned(
    session: AsyncSession,
    example: ApiExample,
    *,
    user_id: int | None = None,
) -> None:
    """改动前把「当前内容」变成可回滚基线。

    两层：没有版本 → 补 v1（存量示例）；有版本但最新快照与 DB 当前内容
    不一致（历史漂移）→ 补记一版当前内容。

    为什么需要第二层：record_version 在「新内容 == 最新快照」时跳过。
    若 DB 早已漂移（旧写入绕过了版本历史），AI 又把内容写回最新快照那
    一版，record 会跳过 → ETag 不前进，旧编辑器的 If-Match 仍被接受，
    AI 改动被静默覆盖。先把漂移态记一版，ETag 必然前进。
    """
    await ensure_initial_version(session, example, user_id=user_id)
    # ensure 之后本 example 至少有一版（自己刚插，或并发方已插且锁定读
    # 能看到）→ 索引范围非空，这里的锁定读不会取 supremum gap 锁。
    latest = await _latest_version(session, example.id, for_update=True)
    if latest is not None and _canonical(latest.snapshot) != _canonical(
        snapshot_of(example)
    ):
        # source=drift：这一版是「发现 DB 已漂移」时补的基线，不是用户手动保存。
        # 与 manual 分开，审计时间线才看得出是谁改的（2026-11-01 审计 P3）。
        await record_version(session, example, source="drift", user_id=user_id)


async def _trim(session: AsyncSession, example_id: int) -> None:
    """超出上限时删除最旧的版本（保留最近 MAX_VERSIONS 条）。

    锁定读：普通读的旧快照可能看不到并发方刚提交的版本，导致 keep_ids
    漏掉它们、下面的 DELETE 把最新版本删掉。调用前本事务刚插入过版本，
    范围非空，不会取 supremum gap 锁。
    """
    keep_ids = (
        await session.execute(
            select(ExampleVersion.id)
            .where(ExampleVersion.example_id == example_id)
            .order_by(ExampleVersion.version_no.desc())
            .limit(MAX_VERSIONS)
            .with_for_update()
        )
    ).scalars().all()
    if len(keep_ids) >= MAX_VERSIONS:
        await session.execute(
            ExampleVersion.__table__.delete().where(
                ExampleVersion.example_id == example_id,
                ExampleVersion.id.notin_(keep_ids),
            )
        )


async def rollback_to_version(
    session: AsyncSession,
    example: ApiExample,
    version_no: int,
    *,
    user_id: int | None = None,
) -> tuple[ApiExample, dict[str, Any]]:
    """回滚到指定版本：写回快照字段并记录 rollback 版本。

    is_default=True 回滚时与手动保存同语义：清掉同 API 其它 default。

    返回 ``(回滚后的 example, 回滚前的审计快照)``。快照**必须在服务内部
    取**：调用方在进来之前拿到的对象可能来自普通读（identity map 旧值），
    而这里 `ensure_current_state_versioned` 会用锁定读刷新它；在那之后
    再取才是真正的「改动前内容」（2026-11-01 三轮审计 P1-2：审计里的
    before 曾记成旧值，回滚把人改的内容覆盖掉时看不出丢了什么）。
    """
    version = (
        await session.execute(
            select(ExampleVersion).where(
                ExampleVersion.example_id == example.id,
                ExampleVersion.version_no == version_no,
            )
        )
    ).scalar_one_or_none()
    if version is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"版本 {version_no} 不存在",
            key="errors.example.versionMissing",
            params={"p1": str(version_no)},
        )
    snap = version.snapshot or {}
    # 先锁父 API，再改 example：否则 clear_other_defaults 的 SELECT 会 autoflush
    # 脏 example（先拿 example 行锁）再锁父 API，与 create/delete 的
    # parent→example 锁序相反，并发可 1213（R4 P2-8）。
    from app.services.example_defaults import lock_api_for_write

    await lock_api_for_write(session, example.api_id)
    # 回滚也是「改动前先保基线」：若 DB 已漂移，回滚写回的目标内容可能恰好
    # 等于最新快照，record_version 会跳过 → ETag 不前进、旧编辑器仍可覆盖。
    # 必须在拿父 API 锁之后调用（保持 api→example 锁序）。
    await ensure_current_state_versioned(session, example, user_id=user_id)
    # 刷新后、写回前取审计快照：这是真正的「回滚前的 DB 内容」。
    from app.schemas.example import ExampleRead  # 局部导入避免 services→schemas 模块级依赖

    before = ExampleRead.model_validate(example).model_dump(mode="json")
    for field in SNAPSHOT_FIELDS:
        if field in snap:
            setattr(example, field, snap[field])
    # 回滚写回正文后，引用列必须同步重算；放线程避免病态模板冻结事件循环。
    # ⚠️ 必须在 is_default 的 execute 之前：execute 会 autoflush，把脏 example
    # 交给 before_update 同步扫描（第 24 轮 P2）。
    from app.services.upstream_snapshots import (
        refs_for_save_template, refs_to_column,
    )

    try:
        _refs = await asyncio.to_thread(
            refs_for_save_template, example.response_body, example.response_headers,
            strict=True,
        )
    except ValueError as e:
        # 历史快照也可能超过当前模板上限（上限曾调小）；回滚不能绕过保存校验。
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    example.upstream_refs = refs_to_column(_refs)
    example._upstream_refs_precomputed = True
    if snap.get("is_default") is True:
        # 与手动保存同语义：先锁父 API 再清其它 default，锁序与保存/删除一致。
        from app.services.example_defaults import clear_other_defaults

        await clear_other_defaults(session, example.api_id, keep_id=example.id)
    await session.flush()
    await session.refresh(example)
    await record_version(session, example, source="rollback", user_id=user_id)
    logger.info(
        "模板回滚：example=%s api=%s -> v%s（source=rollback）",
        example.id, example.api_id, version_no,
    )
    return example, before


async def count_versions(session: AsyncSession, example_id: int) -> int:
    """版本总数（调试/展示用）。"""
    return (
        await session.execute(
            select(func.count()).select_from(ExampleVersion).where(
                ExampleVersion.example_id == example_id
            )
        )
    ).scalar_one()
