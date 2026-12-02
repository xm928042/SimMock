"""删除用户与删除评论的锁序回归（审计 A：User ↔ ProjectMember 死锁）。

``delete_comment``：Project S → User S → Comment X → ProjectMember S。
``delete_user`` 旧实现：purge 先取 ProjectMember X / Comment X，最后才取
User X —— purge 的 Project 更新还可能隐式扫描锁行，形成环。现约定：
先按 id 升序锁「本用户会触及的项目并集」X，再取 User X，随后 purge/删除。
本文件用双连接 + performance_schema 锁等待视图钉住顺序，另跑完整并发路径。
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.errors import AppError
from app.models.comment import Comment
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.routers.comments import delete_comment
from app.routers.users import (
    batch_operate_users as users_batch_delete,
    delete_user,
)
from app.security import hash_password
from app.services.project_locks import lock_project_shared
from tests.lock_wait import conn_id, wait_lock_wait


@pytest_asyncio.fixture
async def poll_session():
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT")
    try:
        async with async_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def tx_maker():
    engine = create_async_engine(get_settings().db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _seed(session, tag: str):
    admin = User(
        username=f"lock-admin-{tag}", password_hash=hash_password("p"),
        is_admin=True,
    )
    target = User(
        username=f"lock-target-{tag}", password_hash=hash_password("p"))
    session.add_all([admin, target])
    await session.commit()
    await session.refresh(admin)
    await session.refresh(target)
    project = Project(
        code=f"lock-{tag}", name=tag, owner_id=admin.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    session.add(ProjectMember(
        project_id=project.id, user_id=target.id, role="member"))
    comment = Comment(
        project_id=project.id, user_id=target.id, body="target 的评论")
    session.add(comment)
    await session.commit()
    await session.refresh(comment)
    return admin, target, project, comment


async def test_delete_user_locks_project_before_user(
    session, tx_maker, poll_session,
):
    """T2 必须先停在受影响 Project 的 X 锁上，而不是先取 User/purge 行。"""
    admin, target, project, comment = await _seed(
        session, f"project-{uuid.uuid4().hex[:5]}")
    target_id, project_id, comment_id = target.id, project.id, comment.id

    async with tx_maker() as holder, tx_maker() as deleter:
        assert await lock_project_shared(holder, project.id) is True
        waiter = await conn_id(deleter)
        blocker = await conn_id(holder)
        task = asyncio.create_task(delete_user(
            user_id=target_id, session=deleter, current_user=admin))
        await wait_lock_wait(
            poll_session, blocker_tid=blocker, waiter_tid=waiter,
            object_name="simmock_projects", index_name="PRIMARY",
        )
        assert not task.done(), "delete_user 应停在 Project X 锁上"
        await holder.commit()
        await asyncio.wait_for(task, timeout=5)

    user_row = (await session.execute(
        select(User.id).where(User.id == target_id))).scalar_one_or_none()
    assert user_row is None
    comment_row = (await session.execute(
        select(Comment.user_id).where(Comment.id == comment_id))).first()
    assert comment_row is not None and comment_row[0] is None, "评论应保留但作者置空"


async def test_delete_user_locks_user_before_purge_rows(
    session, tx_maker, poll_session,
):
    """M1 判据：User X 必须早于 purge（否则会先撞 Comment X）。

    持锁方只持 User S + Comment X；修复后 delete_user 先取 Project X（空闲）
    再停到 User X。若把 User 锁挪回 purge 之后，它会先撞 Comment X，
    本断言的 ``simmock_users`` 等待就等不到。
    """
    admin, target, project, comment = await _seed(
        session, f"user-{uuid.uuid4().hex[:5]}")
    target_id, comment_id = target.id, comment.id

    async with tx_maker() as holder, tx_maker() as deleter:
        await holder.execute(
            select(User).where(User.id == target_id).with_for_update(read=True))
        await holder.execute(
            select(Comment).where(Comment.id == comment_id).with_for_update())
        waiter = await conn_id(deleter)
        blocker = await conn_id(holder)
        task = asyncio.create_task(delete_user(
            user_id=target_id, session=deleter, current_user=admin))
        await wait_lock_wait(
            poll_session, blocker_tid=blocker, waiter_tid=waiter,
            object_name="simmock_users", index_name="PRIMARY",
        )
        assert not task.done(), "delete_user 应停在 User X 锁上（早于 purge）"
        await holder.commit()
        await asyncio.wait_for(task, timeout=5)

    user_row = (await session.execute(
        select(User.id).where(User.id == target_id))).scalar_one_or_none()
    assert user_row is None


async def test_concurrent_comment_and_user_delete_no_deadlock(
    session, tx_maker,
):
    """完整并发路径：删自己的评论 + 删用户，不得 1213/500，终态一致。"""
    for index in range(3):
        admin, target, project, comment = await _seed(
            session, f"race{index}-{uuid.uuid4().hex[:5]}")
        target_id, project_id, comment_id = target.id, project.id, comment.id
        async with tx_maker() as commenter, tx_maker() as deleter:
            try:
                results = await asyncio.wait_for(
                    asyncio.gather(
                        delete_comment(
                            comment_id=comment_id, user=target,
                            session=commenter),
                        delete_user(
                            user_id=target_id, session=deleter,
                            current_user=admin),
                        return_exceptions=True,
                    ),
                    timeout=10,
                )
            except asyncio.TimeoutError:  # pragma: no cover - 失效路径
                pytest.fail("并发删评论/删用户超过 10s：疑似死锁")
        for result in results:
            if isinstance(result, Exception):
                assert not isinstance(result, OperationalError), (
                    f"出现数据库死锁/错误: {result}")
                assert isinstance(result, AppError), result
                assert result.key in (
                    "errors.comment.notFound",
                    "errors.auth.userGone",
                ), result.key
        user_row = (await session.execute(
            select(User.id).where(User.id == target_id))).scalar_one_or_none()
        assert user_row is None
        left = (await session.execute(
            select(Comment.user_id).where(Comment.id == comment_id))).first()
        if left is not None:
            assert left[0] is None
        members = (await session.execute(
            select(ProjectMember.id).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == target_id,
            )
        )).scalars().all()
        assert members == []


# ---------------------------------------------------------------------------
# H4：锁后当前读复核、重试上限与并集上限
# ---------------------------------------------------------------------------


async def test_delete_user_retries_when_union_changes_after_user_lock(
    session, tx_maker, poll_session, monkeypatch,
):
    """锁 User X 期间新增项目：当前读发现并集变化 → rollback 重试并最终删净。"""
    import app.routers.users as users_module

    admin, target, project, comment = await _seed(
        session, f"retry-{uuid.uuid4().hex[:5]}")
    admin_id, target_id = admin.id, target.id

    calls: list[tuple[bool, tuple[int, ...]]] = []
    original = users_module._user_delete_project_scope

    async def _counting(session_, user_id, *, current=False):
        ids = await original(session_, user_id, current=current)
        calls.append((current, tuple(ids)))
        return ids

    monkeypatch.setattr(
        users_module, "_user_delete_project_scope", _counting)

    async with tx_maker() as holder, tx_maker() as deleter:
        # 请求方在 snapshot 之后、User X 之前被挡住；holder 期间新建项目。
        await holder.execute(
            select(User).where(User.id == target_id).with_for_update(read=True))
        waiter = await conn_id(deleter)
        blocker = await conn_id(holder)
        task = asyncio.create_task(delete_user(
            user_id=target_id, session=deleter, current_user=admin))
        await wait_lock_wait(
            poll_session, blocker_tid=blocker, waiter_tid=waiter,
            object_name="simmock_users", index_name="PRIMARY",
        )
        new_project = Project(
            code=f"retry-new-{uuid.uuid4().hex[:6]}",
            name="new", owner_id=target_id,
        )
        holder.add(new_project)
        await holder.commit()
        new_project_id = new_project.id

        await asyncio.wait_for(task, timeout=10)

    snapshots = [ids for current, ids in calls if current is False]
    current_reads = [ids for current, ids in calls if current is True]
    assert len(snapshots) >= 2, f"应发生重试，实际 snapshot 次数: {len(snapshots)}"
    assert len(current_reads) >= 2, "每次尝试都必须做当前读复核"
    assert snapshots[0] != snapshots[1], "第一次并集不应包含锁后新增项目"
    assert new_project_id in snapshots[1] and new_project_id in current_reads[0]

    user_row = (await session.execute(
        select(User.id).where(User.id == target_id))).scalar_one_or_none()
    assert user_row is None
    session.expire_all()
    transferred = await session.get(Project, new_project_id)
    assert transferred.owner_id == admin_id


async def test_delete_user_rejects_union_over_limit(session):
    admin, target, project, comment = await _seed(
        session, f"limit-{uuid.uuid4().hex[:5]}")
    target_id = target.id
    session.add_all([
        Project(
            code=f"over-{uuid.uuid4().hex[:6]}-{index}",
            name=f"p{index}", owner_id=target_id,
        )
        for index in range(201)
    ])
    await session.commit()

    with pytest.raises(AppError) as excinfo:
        await delete_user(
            user_id=target_id, session=session, current_user=admin)
    assert excinfo.value.code == "conflict"
    assert excinfo.value.key == "errors.user.deleteTooManyProjects"
    assert "分批" in excinfo.value.message

    user_row = (await session.execute(
        select(User.id).where(User.id == target_id))).scalar_one_or_none()
    assert user_row is not None, "超限时不得删除用户"
    owners = (await session.execute(
        select(Project.owner_id).where(Project.owner_id == target_id)
    )).scalars().all()
    assert len(owners) >= 201, "超限时不得改动项目归属"


async def test_batch_delete_rejects_union_over_limit(session, tx_maker):
    from app.routers.users import UserBatchRequest

    admin, target, project, comment = await _seed(
        session, f"blimit-{uuid.uuid4().hex[:5]}")
    target_id = target.id
    session.add_all([
        Project(
            code=f"bover-{uuid.uuid4().hex[:6]}-{index}",
            name=f"p{index}", owner_id=target_id,
        )
        for index in range(201)
    ])
    await session.commit()

    # 批删内部用 SAVEPOINT，必须用真实事务会话（conftest 的 session 是
    # AUTOCOMMIT，语句即提交会让 SAVEPOINT 立刻消失）。
    async with tx_maker() as batch_session:
        with pytest.raises(AppError) as excinfo:
            await users_batch_delete(
                body=UserBatchRequest(action="delete", user_ids=[target_id]),
                session=batch_session, current_user=admin,
            )
    assert excinfo.value.key == "errors.user.deleteTooManyProjects"
    user_row = (await session.execute(
        select(User.id).where(User.id == target_id))).scalar_one_or_none()
    assert user_row is not None
