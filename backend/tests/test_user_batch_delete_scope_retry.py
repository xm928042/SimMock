"""用户删除的作用域变化重试（审计 P2 H4）。

``ROLLBACK TO SAVEPOINT`` 不会刷新外层 REPEATABLE READ 快照：逐用户
savepoint 重试的下一轮仍用旧快照选锁范围，而锁后的当前读永远看到新并集
→ 三次必然 ``deleteScopeChanged``。修复口径：并集变化时整批回滚、从新
快照重跑；锁序（Project 升序 X → User X）与整批原子性不变。

用例在独立写连接里提交一次项目归属变化，模拟审计复现的「变化一次后
写者停止」场景。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.routers.users as users_module
from app.config import get_settings
from app.errors import AppError
from app.models.project import Project
from app.models.user import User
from app.routers.users import UserBatchRequest, batch_operate_users, delete_user


async def _seed(session, *, users: int = 1):
    suffix = uuid.uuid4().hex[:8]
    actor = User(username=f"h4-admin-{suffix}", password_hash="x", is_admin=True)
    session.add(actor)
    await session.commit()
    await session.refresh(actor)
    targets = []
    for index in range(users):
        target = User(username=f"h4-target-{index}-{suffix}", password_hash="x")
        session.add(target)
        await session.commit()
        await session.refresh(target)
        targets.append(target)
    return actor, targets


def _install_scope_change_once(monkeypatch, target_id: int):
    """在 target 的第一次快照读之后，插入一次已提交的项目归属变化。"""
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    original = users_module._user_delete_project_scope
    state = {"changed": False, "reads": []}

    async def change_once(session_, user_id, *, current=False):
        ids = await original(session_, user_id, current=current)
        state["reads"].append((user_id, current, tuple(ids)))
        if user_id == target_id and not current and not state["changed"]:
            state["changed"] = True
            async with maker() as writer:
                writer.add(Project(
                    code=f"h4-new-{uuid.uuid4().hex[:8]}",
                    name="new", owner_id=target_id,
                ))
                await writer.commit()
        return ids

    monkeypatch.setattr(
        users_module, "_user_delete_project_scope", change_once,
    )
    return engine, state


@pytest.mark.parametrize("batch", [False, True])
async def test_retry_after_one_scope_change_succeeds(session, monkeypatch, batch):
    """单删既有 rollback 重试；批删必须同样在变化一次后成功。"""
    actor, (target,) = await _seed(session)
    target_id = target.id
    engine, state = _install_scope_change_once(monkeypatch, target_id)
    failure_key = None
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as deleter:
            try:
                if batch:
                    result = await batch_operate_users(
                        body=UserBatchRequest(
                            action="delete", user_ids=[target_id]),
                        session=deleter, current_user=actor,
                    )
                    assert result.success == 1, result
                    assert result.failed == [], result.failed
                else:
                    await delete_user(
                        user_id=target_id, session=deleter,
                        current_user=actor,
                    )
            except AppError as exc:
                failure_key = exc.key
    finally:
        await engine.dispose()

    assert failure_key is None, failure_key
    assert state["changed"] is True
    remains = (await session.execute(
        select(User.id).where(User.id == target_id),
    )).scalar()
    assert remains is None
    # 修复点：重试时用新快照选锁，第二次非当前读看到了新增项目。
    snapshots = [
        ids for user_id, current, ids in state["reads"]
        if not current and user_id == target_id
    ]
    assert len(snapshots) >= 2, state["reads"]
    assert len(snapshots[0]) < len(snapshots[1]), snapshots


async def test_batch_retry_keeps_all_users_deleted(session, monkeypatch):
    """整批回滚重跑不能漏删：第一轮已处理的用户也要在新一轮里删除。"""
    actor, (first, second) = await _seed(session, users=2)
    first_id, second_id = first.id, second.id
    engine, state = _install_scope_change_once(monkeypatch, first_id)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as deleter:
            result = await batch_operate_users(
                body=UserBatchRequest(
                    action="delete", user_ids=[first_id, second_id]),
                session=deleter, current_user=actor,
            )
    finally:
        await engine.dispose()

    assert state["changed"] is True
    assert result.success == 2, result
    assert result.failed == [], result.failed
    remains = (await session.execute(
        select(User.id).where(User.id.in_([first_id, second_id])),
    )).scalars().all()
    assert remains == []


async def test_batch_delete_still_reports_missing_and_admin(session):
    """重构后逐条失败语义不变：不存在 / 管理员跳过，普通用户照删。"""
    actor, (target,) = await _seed(session)
    target_id = target.id
    admin = User(
        username=f"h4-admin2-{uuid.uuid4().hex[:8]}", password_hash="x",
        is_admin=True,
    )
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    admin_id = admin.id
    missing_id = 987654

    result = await batch_operate_users(
        body=UserBatchRequest(
            action="delete", user_ids=[missing_id, admin_id, target_id]),
        session=session, current_user=actor,
    )

    assert result.success == 1, result
    messages = {item.user_id: item.message for item in result.failed}
    assert messages[missing_id] == "用户不存在"
    assert "不能直接删除管理员" in messages[admin_id]
    assert target_id not in messages
    remains = (await session.execute(
        select(User.id).where(User.id.in_([admin_id, target_id])),
    )).scalars().all()
    assert remains == [admin_id]
