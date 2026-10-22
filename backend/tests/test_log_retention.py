"""WP2：日志保留期分批清理。"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.db import engine
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password
from app.services.log_retention import _lock_name, cleanup_once


async def _seed_project(session, code: str, days: int | None) -> Project:
    user = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(user)
    await session.flush()
    project = Project(code=code, name=code, owner_id=user.id, log_retention_days=days)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


def _log(project_id: int, path: str, created_at: datetime) -> RequestLog:
    return RequestLog(
        project_id=project_id,
        request_method="GET",
        request_path=path,
        response_status=200,
        created_at=created_at,
    )


@pytest.mark.asyncio
async def test_cleanup_batches_and_preserves_recent(session):
    p = await _seed_project(session, "ret-batch", 30)
    now = datetime.utcnow()
    old = now - timedelta(days=40)
    for i in range(5):
        session.add(_log(p.id, f"/old-{i}", old))
    session.add(_log(p.id, "/new", now))
    await session.commit()

    result = await cleanup_once(project_id=p.id, batch_size=2, now=now)
    assert result["locked"] is False
    assert result["deleted"] == 5
    assert result["batches"] == 3

    left = (
        await session.execute(
            select(RequestLog.request_path).where(RequestLog.project_id == p.id)
        )
    ).scalars().all()
    assert left == ["/new"]


@pytest.mark.asyncio
async def test_cleanup_skips_null_retention(session):
    p = await _seed_project(session, "ret-null", None)
    session.add(_log(p.id, "/old", datetime.utcnow() - timedelta(days=999)))
    await session.commit()
    result = await cleanup_once(project_id=p.id)
    assert result["deleted"] == 0
    assert result["projects"] == 0


@pytest.mark.asyncio
async def test_cleanup_project_scope_does_not_touch_other_project(session):
    a = await _seed_project(session, "ret-a", 1)
    b = await _seed_project(session, "ret-b", 1)
    old = datetime.utcnow() - timedelta(days=10)
    session.add(_log(a.id, "/a-old", old))
    session.add(_log(b.id, "/b-old", old))
    await session.commit()

    result = await cleanup_once(project_id=a.id, batch_size=10)
    assert result["deleted"] == 1
    b_left = (
        await session.execute(
            select(func.count()).select_from(RequestLog).where(RequestLog.project_id == b.id)
        )
    ).scalar_one()
    assert b_left == 1


@pytest.mark.asyncio
async def test_cleanup_cutoff_boundary_keeps_equal(session):
    p = await _seed_project(session, "ret-cut", 10)
    now = datetime.utcnow().replace(microsecond=0)
    cutoff = now - timedelta(days=10)
    session.add(_log(p.id, "/equal", cutoff))
    session.add(_log(p.id, "/older", cutoff - timedelta(seconds=1)))
    await session.commit()

    result = await cleanup_once(project_id=p.id, now=now)
    assert result["deleted"] == 1
    left = (
        await session.execute(
            select(RequestLog.request_path).where(RequestLog.project_id == p.id)
        )
    ).scalars().all()
    assert left == ["/equal"]


@pytest.mark.asyncio
async def test_cleanup_skips_null_created_at(session):
    p = await _seed_project(session, "ret-nullts", 1)
    await session.execute(
        text(
            "INSERT INTO mockplat_request_logs (project_id, request_path, created_at) "
            "VALUES (:pid, '/null-ts', NULL)"
        ),
        {"pid": p.id},
    )
    await session.commit()
    result = await cleanup_once(project_id=p.id, now=datetime.utcnow())
    assert result["deleted"] == 0
    left = (
        await session.execute(
            select(func.count()).select_from(RequestLog).where(RequestLog.project_id == p.id)
        )
    ).scalar_one()
    assert left == 1


@pytest.mark.asyncio
async def test_cleanup_lock_contention_returns_locked(session):
    p = await _seed_project(session, "ret-lock", 1)
    session.add(_log(p.id, "/old", datetime.utcnow() - timedelta(days=5)))
    await session.commit()

    async with engine.connect() as conn:
        got = (
            await conn.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": _lock_name()})
        ).scalar()
        assert got == 1
        try:
            result = await cleanup_once(project_id=p.id)
            assert result["locked"] is True
            assert result["deleted"] == 0
        finally:
            await conn.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": _lock_name()})
            await conn.commit()

    # 锁释放后可以正常清
    result = await cleanup_once(project_id=p.id)
    assert result["locked"] is False
    assert result["deleted"] == 1


@pytest.mark.asyncio
async def test_cleanup_rejects_bad_batch_size():
    with pytest.raises(ValueError):
        await cleanup_once(batch_size=0)


@pytest.mark.asyncio
async def test_scheduler_start_stop_is_idempotent():
    from app.services import scheduler

    await scheduler.start()
    task = scheduler._task
    assert task is not None and not task.done()
    await scheduler.start()  # 重复 start 不新建
    assert scheduler._task is task
    await scheduler.stop()
    assert task.cancelled() or task.done()
    await scheduler.stop()  # 重复 stop 不抛
