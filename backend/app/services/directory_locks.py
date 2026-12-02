"""目录行锁协议：零外键下「目录归属写」的唯一加锁入口。

生产库零外键（``simmock_schema.sql``）：``Directory.parent_id`` 与
``Api.directory_id`` 都没有 FK，数据库层不会替我们挡住「往正在删除的目录里
插行」。删除方与写入方只能靠**行锁**串行化：

删除整棵目录树：先锁根行，再逐层 BFS —— 每层用锁定读（``FOR UPDATE``，
  当前值）收集并锁住该层，再查下一层；锁内重新采集。见
  ``resource_delete.delete_directory_tree``。
所有写入/移动目录归属的路径：写前锁**父目录**行并复核存在。
  ``routers/apis.py::_validate_directory``（建/改/批量移动接口）、
  ``services/directory_service.py::_ensure_same_project_parent``（建目录）与
  ``directory_service.apply_update``（锁目录行 + 新父）、
  ``routers/tree.py::reorder``、
  ``routers/port.py::_ensure_directory``（导入）、还原分支。

锁序（当前事实，含已知缺口）：
1. 单点写入按 **id 升序**（``lock_directories_for_write``：主键 IN + ORDER BY id）；
2. 删除按 **父→子 BFS**（``delete_directory_tree``：先锁根行，再逐层锁定读）；
3. 目录锁一律在 Api 锁之前（``delete_directory_tree`` 全部目录层锁完才锁
   Api；``routers/tree.py::batch_delete`` 同理）。

已知缺口：上面 1 与 2 在「子目录 id 小于父目录 id」时
顺序相反（先建 A、后建 B、再把 A 移进 B 即会出现）。此时「改名/移动 A
（升序先拿 A）」与「删除 B 树（BFS 先拿 B）」并发会形成行锁环，InnoDB
抛 1213：一方 500，无脏数据，可重试。彻底修法是引入项目行作为所有目录
结构写/删的第一把锁——但这会新增一条全局锁序，必须同时改项目删除票据
verify与全部还原分支，
超出本轮范围，故登记为 defer。在此之前**不要
声称「锁序全局唯一」**，新增锁路径请按上面的事实顺序推理。

``project_id`` 参数是**可选的作用域复核**，不是加锁的前提：需要区分「不存在」
与「跨项目」文案的调用方（``_validate_directory``）不传项目过滤，锁到行后
自己判定；删除/导入等以项目为作用域的调用方直接带上过滤。

``populate_existing=True`` 是必要的：锁前同一 session 可能已加载过该行
（identity map），不刷新的话拿到的仍是旧值，锁内的「复核存在/父归属」会
基于过期状态。
"""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.directory import Directory


async def lock_directory_for_write(
    session: AsyncSession,
    directory_id: int,
    *,
    project_id: int | None = None,
) -> Directory | None:
    """按主键锁定读单行（``SELECT ... FOR UPDATE``，当前值）。

    返回锁到的行；行不存在（或传了 ``project_id`` 且不匹配）返回 ``None``，
    由调用方按各自的错误语义处理。``directory_id == 0`` 是「根」的哨兵值，
    永远返回 ``None``——调用方应在传 0 前自行短路。
    """
    directory_id = int(directory_id)
    if directory_id <= 0:
        return None
    stmt = select(Directory).where(Directory.id == directory_id)
    if project_id is not None:
        stmt = stmt.where(Directory.project_id == project_id)
    stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_directories_for_write(
    session: AsyncSession,
    directory_ids: Iterable[int],
) -> dict[int, Directory]:
    """按 **id 升序** 批量锁定读（主键 IN + ORDER BY id + ``FOR UPDATE``）。

    返回 ``{id: 行}``：只含实际锁到的行（已被并发删除的 id 自然缺失），
    调用方据此复核存在性。``0`` 与重复 id 会被剔除。
    """
    ids = sorted({int(i) for i in directory_ids if int(i) > 0})
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(Directory)
            .where(Directory.id.in_(ids))
            .order_by(Directory.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    return {row.id: row for row in rows}
