"""同一 API 最多一个默认 Stub 的共享约束。

为什么独立成 service：默认 Stub 有 4 条写入路径（examples 新建/更新、
fallback 录制、日志一键录制、OpenAPI 导入），只在一处清默认会让其余路径
产生多默认；命中排序是 `is_default desc, sort_order, created_at, id`，
多条默认时**旧的赢**，新录制的 Stub 永远不生效。
"""

from __future__ import annotations

from sqlalchemy import case, false, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.example import ApiExample


async def clear_other_defaults(
    session: AsyncSession, api_id: int, keep_id: int | None
) -> None:
    """把同 API 下除 keep_id 之外的 example 全部 is_default=False。

    实现要点（R3 并发实测 12 并发 9×500）：
    - 先锁父 API 行，所有默认变更按同一顺序串行化，避免各自先锁自己
      的 example 行再互等形成 1213 死锁；
    - 单条 `UPDATE ... SET is_default = (id = :keep)` 而不是「先查再逐行改」，
      同一语句按索引顺序加锁，进一步缩小死锁窗口。
    """
    await session.execute(
        select(Api.id).where(Api.id == api_id).with_for_update()
    )
    value = (
        false()
        if keep_id is None
        else case((ApiExample.id == keep_id, true()), else_=false())
    )
    await session.execute(
        update(ApiExample)
        .where(ApiExample.api_id == api_id)
        .values(is_default=value)
    )
