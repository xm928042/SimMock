"""目录创建/更新的公共业务核心。

人工 ``POST/PUT /directories`` 与 AI ``directory.create/update`` 共用：
parent 归属、自环/环、同级重名校验，更新时的目录行 + 新父锁定读与锁内重读，
字段赋值、flush 与前后快照。

刻意留在入口的边界：权限（``require_member_strict`` / ``can_write_project``）、
写入、commit、返回结构、错误映射（AppError / WorkflowError）与输入模型。
本模块不含、不 commit、不新增权限/版本/锁规则。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.directory import Directory
from app.schemas.directory import DirectoryRead
from app.services.directory_conflicts import (
    is_duplicate_directory_name, name_taken_error,
)
from app.services.directory_locks import (
    lock_directory_for_write,
    lock_directories_for_write,
)


class DirectoryNotFound(ValueError):
    """锁内重读发现目录已被删除；由两入口各自映射错误。"""

    def __init__(self, directory_id: int):
        self.directory_id = directory_id
        super().__init__(f"directory {directory_id} not found")


async def _ensure_same_project_parent(
    session: AsyncSession,
    project_id: int,
    parent_id: int,
    *,
    self_id: int | None = None,
) -> None:
    """校验 parent_id 合法：

    - parent_id == 0 直接通过（根目录直属）
    - 必须存在且属于同一项目
    - 不能把自己作为自己的 parent（self_id 防自环；环检测见 _ensure_no_cycle）

    **锁定读（P1-3）**：这是「建目录锁父目录」的唯一入口。父行锁住后，
    并发的目录树删除必须等本事务提交才能删父；删除先提交时这里返回空 →
    父不存在，不会插入一个挂到已删父下的孤儿（零外键，见
    ``services.directory_locks``）。
    """
    if parent_id == 0:
        return
    if self_id is not None and parent_id == self_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能把目录设置为自身的父目录",
            key="errors.directory.selfParent",
        )
    parent = await lock_directory_for_write(session, parent_id)
    if parent is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"父目录 {parent_id} 不存在",
            key="errors.directory.parentMissing",
            params={"p1": str(parent_id)},
        )
    if parent.project_id != project_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "父目录与当前目录不属于同一项目",
            key="errors.directory.parentForeignProject",
        )


async def _ensure_no_cycle(
    session: AsyncSession, directory_id: int, new_parent_id: int
) -> None:
    """禁止把目录移动到自己的后代下，避免成环。

    沿 parent_id 链向上回溯，如果走到 directory_id 即为环。
    """
    if new_parent_id == 0:
        return
    current = new_parent_id
    visited: set[int] = set()
    while current and current != 0:
        if current == directory_id:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能把目录移动到自身的后代下",
                key="errors.directory.moveIntoDescendant",
            )
        if current in visited:
            # 数据已经存在环（理论上不该发生），中止防止死循环
            break
        visited.add(current)
        row = (
            await session.execute(
                select(Directory.parent_id).where(Directory.id == current)
            )
        ).scalar_one_or_none()
        if row is None:
            break
        current = row


async def _ensure_no_duplicate_name(
    session: AsyncSession,
    project_id: int,
    parent_id: int,
    name: str,
    *,
    exclude_id: int | None = None,
) -> None:
    stmt = select(Directory).where(
        Directory.project_id == project_id,
        Directory.parent_id == parent_id,
        Directory.name == name,
    )
    if exclude_id is not None:
        stmt = stmt.where(Directory.id != exclude_id)
    if (await session.execute(stmt)).scalar_one_or_none() is not None:
        raise name_taken_error(name)


def _snapshot(directory: Directory) -> dict:
    return DirectoryRead.model_validate(directory).model_dump(mode="json")


async def apply_create(
    session: AsyncSession, *, project_id: int, parent_id: int, name: str,
) -> tuple[Directory, dict]:
    """校验、创建目录、flush 并返回 (row, snapshot)；不/不 commit。"""
    await _ensure_same_project_parent(session, project_id, parent_id)
    await _ensure_no_duplicate_name(session, project_id, parent_id, name)
    directory = Directory(
        project_id=project_id, parent_id=parent_id, name=name,
    )
    session.add(directory)
    try:
        await session.flush()
    except IntegrityError as exc:
        if not is_duplicate_directory_name(exc):
            raise
        # 并发同名在业务预检之后才发生：由 0096 唯一索引兜底，映射既有 409。
        await session.rollback()
        raise name_taken_error(name) from exc
    return directory, _snapshot(directory)


async def apply_update(
    session: AsyncSession,
    *,
    directory: Directory,
    project_id: int,
    name: str | None,
    parent_id: int | None,
) -> tuple[Directory, dict, dict]:
    """锁内重读、校验、赋值、flush，返回 (row, before, after)。

        ``name`` / ``parent_id`` 为 None 表示该字段未传（人工入口的显式 null 也走
        这里，按现合同视作“不改”）。不/不 commit。
    """
    requested_parent = (
        parent_id if parent_id is not None else directory.parent_id
    )
    locked = await lock_directories_for_write(
        session, [directory.id, requested_parent],
    )
    current = locked.get(directory.id)
    if current is None:
        raise DirectoryNotFound(directory.id)
    new_parent = parent_id if parent_id is not None else current.parent_id
    new_name = name if name is not None else current.name

    if new_parent != current.parent_id:
        await _ensure_same_project_parent(
            session, project_id, new_parent, self_id=current.id,
        )
        await _ensure_no_cycle(session, current.id, new_parent)

    if new_name != current.name or new_parent != current.parent_id:
        await _ensure_no_duplicate_name(
            session, project_id, new_parent, new_name, exclude_id=current.id,
        )

    snapshot_before = _snapshot(current)
    current.name = new_name
    current.parent_id = new_parent
    try:
        await session.flush()
    except IntegrityError as exc:
        if not is_duplicate_directory_name(exc):
            raise
        # 并发改名/移动撞唯一索引：映射既有 409，不能 500。
        await session.rollback()
        raise name_taken_error(new_name) from exc
    await session.refresh(current)
    return current, snapshot_before, _snapshot(current)
