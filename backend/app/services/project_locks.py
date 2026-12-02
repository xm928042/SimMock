"""项目行锁协议：项目域写入与项目删除的共同串行化边界。

背景：生产库（``simmock_schema.sql``）不建外键，根级目录
（``directory_id=0``）的接口创建、port 导入等路径在写子行时**不会**触碰
``Project`` 行。项目删除方先采集子项 id、再逐表删除；采集之后新提交的
根级行不在采集集合里，最终成为永久孤儿。

这里的协议把 ``Project`` 行变成所有项目域写入与项目删除的**同一把栅栏**：

写入方（HTTP 写守卫、token 导入、V2 平台写工具）先取共享锁
  （``FOR SHARE`` / ``LOCK IN SHARE MODE``），持有到事务提交；
项目删除方先取排他锁（``FOR UPDATE``），**早于任何子项采集/快照**，
  再锁 Api / Directory 等子行。

锁序固定为 ``Project → Directory → Api``。删除方拿到 X 时，所有已取 S 的
写入方都已提交，新的写入方被挡在 S 上；因此删除方随后采集到的子项集合
与删除时的集合一致（零外键库也成立）。读路径不取锁。

注意：MySQL 同一事务内 S→X 升级是允许的，但两个事务同时持 S 再升级会
成环；删除路径因此不得先取 S（V2 删除步在 ``authorize`` 里跳过共享锁，
由 ``confirm_and_delete_targets`` 直接取 X）。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.project import Project


def project_gone_error(project_id: int) -> AppError:
    """行锁复核失败（等待期间项目被删）时统一的 404。"""
    return AppError(
        ErrorCode.NOT_FOUND,
        f"项目 {project_id} 不存在",
        key="errors.project.notFound",
        params={"p1": str(project_id)},
    )


def _valid_project_id(project_id: object) -> bool:
    return (
        isinstance(project_id, int)
        and not isinstance(project_id, bool)
        and project_id > 0
    )


async def lock_project_shared(
    session: AsyncSession, project_id: int | None,
) -> bool:
    """取项目行共享锁，返回行是否仍存在。

    ``populate_existing`` 让等待前已加载的 ``Project`` 实例在拿到锁后刷新，
    调用方随后读到的 project 字段与锁生效时的库内值一致。
    """
    if not _valid_project_id(project_id):
        return False
    row = (
        await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    return row is not None


async def lock_project_exclusive(
    session: AsyncSession, project_id: int | None,
) -> bool:
    """取项目行排他锁，返回行是否仍存在（项目删除方专用）。"""
    if not _valid_project_id(project_id):
        return False
    row = (
        await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    return row is not None
