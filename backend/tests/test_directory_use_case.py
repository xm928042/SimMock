"""directory_service 的 T2/作者侧测试：两入口委托、锁内重读、校验与事务边界。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.errors import AppError
from app.main import app
from app.models.audit_log import AuditLog
from app.models.directory import Directory
from app.services import directory_service
from app.services.ai_assistant.v2.tools import (
    DirectoryCreateInput, DirectoryUpdateInput, build_registry,
)
from tests.test_directories import _bearer, _seed_project, _seed_user


async def _post(project_id: int, username: str, body: dict):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.post(
            f"/api/v1/projects/{project_id}/directories",
            headers=_bearer(username), json=body,
        )


async def _put(directory_id: int, username: str, body: dict):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.put(
            f"/api/v1/directories/{directory_id}",
            headers=_bearer(username), json=body,
        )


async def _audit_count(session, directory_id: int) -> int:
    return (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.resource_type == "directory",
            AuditLog.resource_id == directory_id,
        )
    )).scalar_one()


@pytest.mark.asyncio
async def test_both_entries_delegate_to_the_service(session, monkeypatch):
    user = await _seed_user(session, "dir-delegate")
    project = await _seed_project(session, user)
    calls = []
    real_create = directory_service.apply_create
    real_update = directory_service.apply_update

    async def spy_create(*args, **kwargs):
        calls.append(("create", kwargs["project_id"], kwargs["name"]))
        return await real_create(*args, **kwargs)

    async def spy_update(*args, **kwargs):
        calls.append(("update", kwargs["directory"].id, kwargs["name"]))
        return await real_update(*args, **kwargs)

    monkeypatch.setattr(directory_service, "apply_create", spy_create)
    monkeypatch.setattr(directory_service, "apply_update", spy_update)

    human = await _post(project.id, user.username, {"name": "human"})
    assert human.status_code == 201, human.text[:500]
    ai = await build_registry(session, user).get("directory.create").executor(
        DirectoryCreateInput(project_id=project.id, parent_id=0, name="ai"),
    )
    human_row = await session.get(Directory, human.json()["id"])
    ai_row = await session.get(Directory, ai["id"])

    response = await _put(human_row.id, user.username, {"name": "human2"})
    assert response.status_code == 200, response.text[:500]
    await build_registry(session, user).get("directory.update").executor(
        DirectoryUpdateInput(directory_id=ai_row.id, name="ai2"),
    )

    assert calls == [
        ("create", project.id, "human"),
        ("create", project.id, "ai"),
        ("update", human_row.id, "human2"),
        ("update", ai_row.id, "ai2"),
    ]


@pytest.mark.asyncio
async def test_update_uses_locked_row_not_pre_read(session):
    user = await _seed_user(session, "dir-lock")
    project = await _seed_project(session, user)
    row = Directory(project_id=project.id, parent_id=0, name="old")
    session.add(row)
    await session.commit()
    await session.refresh(row)

    stale = Directory(id=row.id, project_id=project.id, parent_id=0, name="stale")
    returned, before, after = await directory_service.apply_update(
        session, directory=stale, project_id=project.id,
        name=None, parent_id=None,
    )
    assert before["name"] == "old" and after["name"] == "old"
    assert returned.name == "old"
    await session.refresh(row)
    assert row.name == "old"


@pytest.mark.asyncio
async def test_service_does_not_commit_or_write_audit(session):
    user = await _seed_user(session, "dir-tx")
    project = await _seed_project(session, user)
    row = Directory(project_id=project.id, parent_id=0, name="old")
    session.add(row)
    await session.commit()
    await session.refresh(row)

    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as tx:
            current = await tx.get(Directory, row.id)
            await directory_service.apply_update(
                tx, directory=current, project_id=project.id,
                name="TX name", parent_id=None,
            )
            async with maker() as other:
                other_row = await other.get(Directory, row.id)
                assert other_row.name == "old"
                assert (await other.execute(
                    select(func.count()).select_from(AuditLog).where(
                        AuditLog.resource_type == "directory",
                        AuditLog.resource_id == row.id,
                    )
                )).scalar_one() == 0
            await tx.rollback()

        async with maker() as fresh:
            assert (await fresh.get(Directory, row.id)).name == "old"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_lock_order_and_validation_are_preserved(session, monkeypatch):
    user = await _seed_user(session, "dir-valid")
    project = await _seed_project(session, user)
    root = Directory(project_id=project.id, parent_id=0, name="root")
    session.add(root)
    await session.commit()
    await session.refresh(root)
    child = Directory(project_id=project.id, parent_id=root.id, name="child")
    sibling = Directory(project_id=project.id, parent_id=0, name="sibling")
    taken = Directory(project_id=project.id, parent_id=root.id, name="taken")
    session.add_all([child, sibling, taken])
    await session.commit()
    for row in (child, sibling, taken):
        await session.refresh(row)

    locks = []
    real_lock = directory_service.lock_directories_for_write

    async def spy_lock(tx, ids):
        locks.append(list(ids))
        return await real_lock(tx, ids)

    monkeypatch.setattr(directory_service, "lock_directories_for_write", spy_lock)
    with pytest.raises(AppError) as excinfo:
        await directory_service.apply_update(
            session, directory=root, project_id=project.id,
            name=None, parent_id=child.id,
        )
    assert excinfo.value.key == "errors.directory.moveIntoDescendant"
    assert locks == [[root.id, child.id]]

    with pytest.raises(AppError) as excinfo:
        await directory_service.apply_update(
            session, directory=sibling, project_id=project.id,
            name="taken", parent_id=root.id,
        )
    assert excinfo.value.key == "errors.directory.nameTaken"
    assert locks[-1] == [sibling.id, root.id]


@pytest.mark.asyncio
async def test_human_explicit_null_is_no_change_and_ai_rejects_it(session):
    user = await _seed_user(session, "dir-null")
    project = await _seed_project(session, user)
    row = Directory(project_id=project.id, parent_id=0, name="old")
    session.add(row)
    await session.commit()
    await session.refresh(row)

    response = await _put(row.id, user.username, {"name": None, "parent_id": None})
    assert response.status_code == 200, response.text[:500]
    await session.refresh(row)
    assert (row.name, row.parent_id) == ("old", 0)
    assert await _audit_count(session, row.id) == 0

    with pytest.raises(ValidationError):
        DirectoryUpdateInput(directory_id=row.id, name=None)
