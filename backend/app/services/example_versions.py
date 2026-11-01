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

from sqlalchemy import func, select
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
    await session.execute(
        select(ApiExample.id).where(ApiExample.id == example.id).with_for_update()
    )
    # 锁定读：REPEATABLE READ 下普通 SELECT 会沿用本事务早先的快照，
    # 即使行锁已等到并发写者提交，也看不到对方刚插入的 v1 → 仍会重复插入。
    exists = (
        await session.execute(
            select(ExampleVersion.id)
            .where(ExampleVersion.example_id == example.id)
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if exists is None:
        version = ExampleVersion(
            example_id=example.id,
            version_no=1,
            snapshot=snapshot_of(example),
            source="create",
            created_by=user_id,
        )
        session.add(version)
        await session.flush()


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
    await session.execute(
        select(ApiExample.id).where(ApiExample.id == example.id).with_for_update()
    )
    snap = snapshot_of(example)
    # 锁定读：同上，普通 SELECT 的旧快照会算出已存在的 version_no。
    latest = (
        await session.execute(
            select(ExampleVersion)
            .where(ExampleVersion.example_id == example.id)
            .order_by(ExampleVersion.version_no.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if latest is not None and _canonical(latest.snapshot) == _canonical(snap):
        return None
    next_no = (latest.version_no + 1) if latest is not None else 1
    version = ExampleVersion(
        example_id=example.id,
        version_no=next_no,
        snapshot=snap,
        source=source,
        created_by=user_id,
    )
    session.add(version)
    await session.flush()
    await _trim(session, example.id)
    return version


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
    latest = (
        await session.execute(
            select(ExampleVersion)
            .where(ExampleVersion.example_id == example.id)
            .order_by(ExampleVersion.version_no.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if latest is not None and _canonical(latest.snapshot) != _canonical(
        snapshot_of(example)
    ):
        await record_version(session, example, source="manual", user_id=user_id)


async def _trim(session: AsyncSession, example_id: int) -> None:
    """超出上限时删除最旧的版本（保留最近 MAX_VERSIONS 条）。"""
    keep_ids = (
        await session.execute(
            select(ExampleVersion.id)
            .where(ExampleVersion.example_id == example_id)
            .order_by(ExampleVersion.version_no.desc())
            .limit(MAX_VERSIONS)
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
) -> ApiExample:
    """回滚到指定版本：写回快照字段并记录 rollback 版本。

    is_default=True 回滚时与手动保存同语义：清掉同 API 其它 default。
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
    return example


async def count_versions(session: AsyncSession, example_id: int) -> int:
    """版本总数（调试/展示用）。"""
    return (
        await session.execute(
            select(func.count()).select_from(ExampleVersion).where(
                ExampleVersion.example_id == example_id
            )
        )
    ).scalar_one()
