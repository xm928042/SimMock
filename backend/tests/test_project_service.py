"""项目创建业务用例的共享服务测试。"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.errors import I18nValueError
from app.models.audit_log import AuditLog
from app.models.project import Project
from app.models.user import User
from app.schemas.project import ProjectCreate
from app.services.project_service import (
    ProjectCodeExistsError,
    UnsupportedFakerLocaleError,
    create_project,
)


async def _owner(session, username: str, *, locale: str | None = None) -> User:
    user = User(username=username, password_hash="x", locale=locale)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@pytest.mark.asyncio
async def test_create_project_service_defaults_locale_and_writes_audit(session):
    owner = await _owner(session, "service-owner")

    project = await create_project(
        session, body=ProjectCreate(code="svc-default", name="Service"), owner=owner,
    )

    assert project.faker_locale == "en"
    assert project.log_retention_days == 30
    logs = (await session.execute(select(AuditLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].action == "create"
    assert logs[0].resource_type == "project"
    assert logs[0].snapshot_before is None
    assert logs[0].snapshot_after["code"] == "svc-default"


@pytest.mark.asyncio
async def test_create_project_service_follows_owner_and_accept_language(session):
    zh_owner = await _owner(session, "svc-zh-owner", locale="zh-CN")
    p_zh = await create_project(
        session,
        body=ProjectCreate(code="svc-zh-def", name="ZhProj"),
        owner=zh_owner,
        accept_language="en-US",
    )
    assert p_zh.faker_locale == "zh_CN", "账号偏好优先于 Accept-Language"

    auto_owner = await _owner(session, "svc-auto-owner", locale=None)
    p_hdr_zh = await create_project(
        session,
        body=ProjectCreate(code="svc-hdr-zh", name="HdrZh"),
        owner=auto_owner,
        accept_language="zh-TW,en;q=0.8",
    )
    assert p_hdr_zh.faker_locale == "zh_CN"

    p_hdr_ja = await create_project(
        session,
        body=ProjectCreate(code="svc-hdr-ja", name="HdrJa"),
        owner=auto_owner,
        accept_language="ja-JP",
    )
    assert p_hdr_ja.faker_locale == "en"


@pytest.mark.asyncio
async def test_create_project_service_leaves_project_and_audit_uncommitted():
    # 不用 AUTOCOMMIT 的 session fixture；写入必须能由调用方整体回滚。
    engine = create_async_engine(get_settings().db_url, isolation_level="REPEATABLE READ")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    code = "svc-rollback"
    project_query = select(Project.id).where(Project.code == code)
    try:
        async with sessions() as writer:
            owner = await _owner(writer, "service-rollback-owner")
            owner_id = owner.id
            created = await create_project(
                writer, body=ProjectCreate(code=code, name="Rollback"), owner=owner,
            )
            project_id = created.id
            audit_query = select(AuditLog.id, AuditLog.user_id).where(
                AuditLog.project_id == project_id,
            )
            # 审计可能还在待 flush 队列中；先确认两行已经写进同一事务。
            await writer.flush()
            assert await writer.scalar(project_query) == project_id
            assert (await writer.execute(audit_query)).one().user_id == owner_id

            async with sessions() as reader:
                assert await reader.scalar(project_query) is None, "项目在提交前已可见"
                assert await reader.scalar(audit_query) is None, "审计在提交前已可见"
                await writer.rollback()

        # 不复用旧 reader 的 RR 快照，以免已持久化的行仍被旧快照隐藏。
        async with sessions() as after_rollback:
            assert await after_rollback.scalar(project_query) is None
            assert await after_rollback.scalar(audit_query) is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_create_project_service_rejects_unsupported_locale(session):
    owner = await _owner(session, "service-locale-owner")

    with pytest.raises(UnsupportedFakerLocaleError) as excinfo:
        await create_project(
            session,
            body=ProjectCreate(code="svc-locale", name="Locale", faker_locale="xx_YY"),
            owner=owner,
        )

    assert isinstance(excinfo.value, I18nValueError)
    assert excinfo.value.i18n_key == "errors.project.unsupportedFakerLocale"


@pytest.mark.asyncio
async def test_create_project_service_rejects_duplicate_code(session):
    owner = await _owner(session, "service-duplicate-owner")
    session.add(Project(code="svc-duplicate", name="Existing", owner_id=owner.id))
    await session.commit()

    with pytest.raises(ProjectCodeExistsError) as excinfo:
        await create_project(
            session,
            body=ProjectCreate(code="svc-duplicate", name="Second"), owner=owner,
        )

    assert excinfo.value.i18n_key == "errors.project.codeExists"
