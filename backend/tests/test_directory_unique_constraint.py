"""directory 同父同名并发：DB 唯一约束 + 入口 IntegrityError 映射（TDD）。"""
from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.main import app
from app.models.directory import Directory
from app.services import directory_service
from app.services.ai_assistant.v2.tools import DirectoryCreateInput, build_registry
from app.services.ai_assistant.v2.workflow import WorkflowError
from tests.test_directories import _bearer, _seed_project, _seed_user


async def _slow_duplicate_check(monkeypatch):
    real = directory_service._ensure_no_duplicate_name

    async def slow(*args, **kwargs):
        await real(*args, **kwargs)
        await asyncio.sleep(0.2)

    monkeypatch.setattr(
        directory_service, "_ensure_no_duplicate_name", slow,
    )


async def _post(project_id: int, username: str, name: str):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.post(
            f"/api/v1/projects/{project_id}/directories",
            headers=_bearer(username), json={"name": name},
        )


async def _count(session, project_id: int, name: str) -> int:
    return (await session.execute(
        select(func.count()).select_from(Directory).where(
            Directory.project_id == project_id, Directory.name == name,
        )
    )).scalar_one()


@pytest.mark.asyncio
async def test_human_concurrent_same_name_controlled_conflict(
    session, monkeypatch,
):
    user = await _seed_user(session, "uniq-human")
    project = await _seed_project(session, user)
    await _slow_duplicate_check(monkeypatch)

    r1, r2 = await asyncio.gather(
        _post(project.id, user.username, "race"),
        _post(project.id, user.username, "race"),
    )
    assert sorted([r1.status_code, r2.status_code]) == [201, 409], (
        r1.status_code, r2.status_code, r1.text[:300], r2.text[:300],
    )
    conflict = r1 if r1.status_code == 409 else r2
    assert conflict.json()["message_key"] == "errors.directory.nameTaken"
    assert await _count(session, project.id, "race") == 1


@pytest.mark.asyncio
async def test_ai_concurrent_same_name_controlled_workflow_error(session, monkeypatch):
    user = await _seed_user(session, "uniq-ai")
    project = await _seed_project(session, user)
    await _slow_duplicate_check(monkeypatch)
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    tx1 = maker()
    tx2 = maker()
    try:
        actor1 = await tx1.get(type(user), user.id)
        first = await build_registry(tx1, actor1).get(
            "directory.create",
        ).executor(DirectoryCreateInput(
            project_id=project.id, parent_id=0, name="race-ai",
        ))
        assert first["name"] == "race-ai"

        actor2 = await tx2.get(type(user), user.id)

        async def second():
            try:
                return await build_registry(tx2, actor2).get(
                    "directory.create",
                ).executor(DirectoryCreateInput(
                    project_id=project.id, parent_id=0, name="race-ai",
                ))
            except Exception as exc:  # noqa: BLE001 - 断言异常类型
                return exc

        task = asyncio.create_task(second())
        await asyncio.sleep(0.3)
        assert not task.done(), "第二个 AI 事务未等待唯一索引锁"
        await tx1.commit()
        outcome = await asyncio.wait_for(task, timeout=10)
        assert isinstance(outcome, WorkflowError), outcome
        assert outcome.code == "directory_name_taken", outcome.code
        await tx2.rollback()
    finally:
        if tx1.in_transaction():
            await tx1.rollback()
        if tx2.in_transaction():
            await tx2.rollback()
        await tx1.close()
        await tx2.close()
        await engine.dispose()
    assert await _count(session, project.id, "race-ai") == 1


def test_directory_unique_constraint_is_declared():
    constraints = [
        c for c in Directory.__table__.constraints
        if c.__class__.__name__ == "UniqueConstraint"
        and c.name == "uq_simmock_directories_project_parent_name"
    ]
    assert len(constraints) == 1, constraints
    columns = [c.name for c in constraints[0].columns]
    assert columns == ["project_id", "parent_id", "name"], columns

@pytest.mark.asyncio
async def test_port_import_conflict_is_controlled(session, monkeypatch):
    """导入竞态撞唯一索引：返回导入错误，不 500。"""
    from sqlalchemy.exc import IntegrityError
    from app.errors import AppError
    from app.routers import port as port_module

    user = await _seed_user(session, "uniq-port")
    project = await _seed_project(session, user)

    async def boom():
        raise IntegrityError(
            "INSERT ...", None,
            Exception(
                1062,
                "Duplicate entry 'x-0-a' for key "
                "'simmock_directories.uq_simmock_directories_project_parent_name'",
            ),
        )

    monkeypatch.setattr(session, "flush", boom)
    with pytest.raises(AppError) as excinfo:
        await port_module._ensure_directory(session, project.id, "a", {}, [0])
    assert excinfo.value.key == "errors.directory.nameTaken"


@pytest.mark.asyncio
async def test_recycle_restore_conflict_is_controlled(session):
    """整树还原撞唯一索引：受控冲突，不 500。"""
    from app.errors import AppError
    from app.services import recycle

    user = await _seed_user(session, "uniq-restore")
    project = await _seed_project(session, user)
    existing = Directory(project_id=project.id, parent_id=0, name="dup")
    session.add(existing)
    await session.commit()
    await session.refresh(existing)

    snapshot = {
        "directory": {"name": "dup", "parent_id": 0},
        "subdirectories": [], "apis": [],
    }
    with pytest.raises(AppError) as excinfo:
        await recycle.restore_directory_tree(session, project.id, snapshot)
    assert excinfo.value.key == "errors.directory.nameTaken"


@pytest.mark.asyncio
async def test_apply_update_duplicate_name_is_controlled(session, monkeypatch):
    """update 撞唯一索引也要映射 nameTaken；删 catch 应红。"""
    from app.errors import AppError

    user = await _seed_user(session, "uniq-update")
    project = await _seed_project(session, user)
    a = Directory(project_id=project.id, parent_id=0, name="a")
    b = Directory(project_id=project.id, parent_id=0, name="b")
    session.add_all([a, b])
    await session.commit()
    await session.refresh(a)
    await session.refresh(b)

    async def no_duplicate_check(*args, **kwargs):
        return None

    monkeypatch.setattr(
        directory_service, "_ensure_no_duplicate_name", no_duplicate_check,
    )
    with pytest.raises(AppError) as excinfo:
        await directory_service.apply_update(
            session, directory=b, project_id=project.id,
            name="a", parent_id=0,
        )
    assert excinfo.value.key == "errors.directory.nameTaken"


@pytest.mark.asyncio
async def test_audit_update_restore_duplicate_name_is_controlled(session):
    """audit update 还原撞唯一索引：受控冲突。"""
    from app.errors import AppError
    from app.models.audit_log import AuditLog
    from app.routers import audit as audit_module

    user = await _seed_user(session, "uniq-audit-up")
    project = await _seed_project(session, user)
    a = Directory(project_id=project.id, parent_id=0, name="a")
    b = Directory(project_id=project.id, parent_id=0, name="b")
    session.add_all([a, b])
    await session.commit()
    await session.refresh(a)
    await session.refresh(b)

    log = AuditLog(
        project_id=project.id, username=user.username, action="update",
        resource_type="directory", resource_id=a.id,
        snapshot_before={"name": "b", "parent_id": 0},
        snapshot_after={"name": "a", "parent_id": 0},
    )
    with pytest.raises(AppError) as excinfo:
        await audit_module._restore_directory(session, log, user)
    assert excinfo.value.key == "errors.directory.nameTaken"


@pytest.mark.asyncio
async def test_audit_delete_old_snapshot_restore_duplicate_is_controlled(session):
    """audit 老格式 delete 空壳还原撞唯一索引：受控冲突。"""
    from app.errors import AppError
    from app.models.audit_log import AuditLog
    from app.routers import audit as audit_module

    user = await _seed_user(session, "uniq-audit-del")
    project = await _seed_project(session, user)
    b = Directory(project_id=project.id, parent_id=0, name="dup")
    session.add(b)
    await session.commit()
    await session.refresh(b)

    log = AuditLog(
        project_id=project.id, username=user.username, action="delete",
        resource_type="directory", resource_id=None,
        snapshot_before={"name": "dup", "parent_id": 0},
        snapshot_after=None,
    )
    with pytest.raises(AppError) as excinfo:
        await audit_module._restore_directory(session, log, user)
    assert excinfo.value.key == "errors.directory.nameTaken"


def test_integrity_error_mapping_only_for_directory_unique_key():
    from sqlalchemy.exc import IntegrityError
    from app.services.directory_conflicts import is_duplicate_directory_name

    def err(args):
        return IntegrityError("stmt", {}, Exception(*args))

    assert is_duplicate_directory_name(err((
        1062,
        "Duplicate entry 'x-0-dup' for key "
        "'simmock_directories.uq_simmock_directories_project_parent_name'",
    )))
    assert not is_duplicate_directory_name(err((
        1062, "Duplicate entry 'x' for key 'simmock_directories.uk_other'",
    )))
    assert not is_duplicate_directory_name(err((
        1452, "Cannot add or update a child row: a foreign key constraint fails",
    )))
