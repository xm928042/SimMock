"""同一 API 最多一个默认 Stub 的共享约束。

为什么独立成 service：默认 Stub 有 4 条写入路径（examples 新建/更新、
fallback 录制、日志一键录制、OpenAPI 导入），只在一处清默认会让其余路径
产生多默认；命中排序是 `is_default desc, sort_order, created_at, id`，
多条默认时**旧的赢**，新录制的 Stub 永远不生效。
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.example import ApiExample


async def clear_other_defaults(
    session: AsyncSession, api_id: int, keep_id: int | None
) -> None:
    """把同 API 下除 keep_id 之外的 example 全部 is_default=False。"""
    stmt = (
        update(ApiExample)
        .where(
            ApiExample.api_id == api_id,
            ApiExample.is_default.is_(True),
        )
        .values(is_default=False)
    )
    if keep_id is not None:
        stmt = stmt.where(ApiExample.id != keep_id)
    await session.execute(stmt)
