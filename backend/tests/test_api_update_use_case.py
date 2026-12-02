"""人工 PUT 与 AI api.update 共用同一更新用例的合同。

只测本单元抽取的共同业务：委托、字段语义、组合路径校验、不提交。
授权/目录锁/审计归属/错误码各自入口原有的既有测试继续负责。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.main import app
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.user import User
from app.schemas.api import ApiUpdate
from app.services import api_service
from app.services.ai_assistant.v2.tools import ApiUpdateInput, build_registry
from app.services.ai_assistant.v2.workflow import WorkflowError
from tests.test_apis import _bearer, _seed


async def _two_apis(session):
    user, project = await _seed(session)
    human = Api(project_id=project.id, method="GET", path="/human", name="Old")
    ai = Api(project_id=project.id, method="GET", path="/ai", name="Old")
    session.add_all([human, ai])
    await session.commit()
    await session.refresh(human)
    await session.refresh(ai)
    return user, human, ai


async def _put(api_id: int, body: dict):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.put(
            f"/api/v1/apis/{api_id}", headers=_bearer("alice"), json=body,
        )


@pytest.mark.asyncio
async def test_both_entries_delegate_to_the_shared_use_case(session, monkeypatch):
    user, human, ai = await _two_apis(session)
    calls = []
    real = api_service.apply_api_update

    async def spy(tx, *, api, update):
        calls.append((api.path, set(update.model_fields_set)))
        return await real(tx, api=api, update=update)

    monkeypatch.setattr(api_service, "apply_api_update", spy)

    response = await _put(human.id, {"priority": 3})
    assert response.status_code == 200, response.text
    await build_registry(session, user).get("api.update").executor(
        ApiUpdateInput(api_id=ai.id, name="AI name"),
    )

    assert len(calls) == 2, calls
    assert calls[0][0] == "/human" and calls[0][1] == {"priority"}
    assert calls[1][0] == "/ai" and calls[1][1] == {"name"}


@pytest.mark.asyncio
async def test_same_fields_reach_the_same_business_state(session):
    user, human, ai = await _two_apis(session)
    fields = {"name": "Shared", "description": None, "match_type": "contains"}

    response = await _put(human.id, fields)
    assert response.status_code == 200, response.text
    await build_registry(session, user).get("api.update").executor(
        ApiUpdateInput(api_id=ai.id, name="Shared", description=None,
                       match_type="contains"),
    )
    for row in (human, ai):
        await session.refresh(row)
    for field in ("name", "description", "match_type", "method", "priority",
                  "pre_steps", "post_steps", "directory_id"):
        assert getattr(human, field) == getattr(ai, field), field
    assert human.name == "Shared" and human.description is None
    assert human.match_type == "contains"
    assert human.path == "/human" and ai.path == "/ai"
    audits = (await session.execute(
        select(AuditLog.resource_id, AuditLog.resource_name).where(
            AuditLog.action == "update", AuditLog.resource_type == "api",
            AuditLog.resource_id.in_([human.id, ai.id]),
        )
    )).all()
    assert sorted(row[1] for row in audits) == ["GET /ai", "GET /human"]


@pytest.mark.asyncio
async def test_unset_fields_stay_and_explicit_null_clears(session):
    user, human, ai = await _two_apis(session)
    response = await _put(human.id, {"name": None})
    assert response.status_code == 200, response.text
    await build_registry(session, user).get("api.update").executor(
        ApiUpdateInput(api_id=ai.id, description=None),
    )
    await session.refresh(human)
    await session.refresh(ai)
    assert human.name is None and human.path == "/human"
    assert ai.name == "Old" and ai.description is None


@pytest.mark.asyncio
async def test_combined_path_validation_keeps_each_entry_error_mapping(session):
    user, human, ai = await _two_apis(session)
    response = await _put(human.id, {"match_type": "regex", "path": "/a("})
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "bad_request"

    with pytest.raises(WorkflowError) as excinfo:
        await build_registry(session, user).get("api.update").executor(
            ApiUpdateInput(api_id=ai.id, match_type="regex", path="/a("),
        )
    assert excinfo.value.code == "invalid_match_path"
    await session.refresh(human)
    await session.refresh(ai)
    assert (human.match_type, human.path) == ("exact", "/human")
    assert (ai.match_type, ai.path) == ("exact", "/ai")


@pytest.mark.asyncio
async def test_shared_use_case_and_ai_executor_do_not_commit(session):
    user, human, _ai = await _two_apis(session)
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as tx:
            row = await tx.get(Api, human.id)
            await api_service.apply_api_update(
                tx, api=row, update=ApiUpdate(name="TX name"),
            )
            async with maker() as other:
                assert (await other.execute(
                    select(Api.name).where(Api.id == human.id)
                )).scalar_one() == "Old"
            await tx.rollback()

        async with maker() as tx:
            row = await tx.get(Api, human.id)
            actor = await tx.get(User, user.id)
            await build_registry(tx, actor).get("api.update").executor(
                ApiUpdateInput(api_id=row.id, name="AI TX name"),
            )
            async with maker() as other:
                assert (await other.execute(
                    select(Api.name).where(Api.id == human.id)
                )).scalar_one() == "Old"
                assert (await other.execute(
                    select(func.count()).select_from(AuditLog).where(
                        AuditLog.resource_type == "api",
                        AuditLog.resource_id == human.id,
                    )
                )).scalar_one() == 0
            await tx.rollback()

        async with maker() as fresh:
            assert (await fresh.execute(
                select(Api.name).where(Api.id == human.id)
            )).scalar_one() == "Old"
            assert (await fresh.execute(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.resource_type == "api",
                    AuditLog.resource_id == human.id,
                )
            )).scalar_one() == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_each_single_side_change_still_triggers_combined_validation(session):
    """只改 match_type 或只改 path 也必须按组合结果校验（防 or→and 退化）。"""
    user, project = await _seed(session)
    pending = Api(project_id=project.id, method="GET", path="/a(", name="Pending")
    switched = Api(project_id=project.id, method="GET", path="/ok", name="Switch",
                   match_type="regex")
    session.add_all([pending, switched])
    await session.commit()
    await session.refresh(pending)
    await session.refresh(switched)

    only_type = await _put(pending.id, {"match_type": "regex"})
    assert only_type.status_code == 400, only_type.text
    assert only_type.json()["error"] == "bad_request"

    only_path = await _put(switched.id, {"path": "/a("})
    assert only_path.status_code == 400, only_path.text
    assert only_path.json()["error"] == "bad_request"

    await session.refresh(pending)
    await session.refresh(switched)
    assert (pending.match_type, pending.path) == ("exact", "/a(")
    assert (switched.match_type, switched.path) == ("regex", "/ok")


@pytest.mark.asyncio
async def test_human_error_mapping_keeps_original_bilingual_message(session):
    """人工入口必须保留原 ValueError 的中英文案，而不是包装异常文本。"""
    user, human, ai = await _two_apis(session)
    response = await _put(human.id, {"match_type": "regex", "path": "/a("})
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["error"] == "bad_request"
    assert body["message"].startswith("path 正则"), body
    assert body.get("message_en", "").startswith("Invalid path regex"), body


@pytest.mark.asyncio
async def test_template_path_is_validated_on_either_side_change(session):
    """template 分支也必须按组合结果校验（防分支删除/绕过）。

    重复参数会让 ``_template_to_regex`` 生成重复命名组并在免认证 /mock
    上变成裸 500；只改 match_type 或只改 path 都必须先被拦下。
    """
    user, project = await _seed(session)
    pending = Api(
        project_id=project.id, method="GET", path="/x/{a}/{a}", name="Pending",
    )
    switched = Api(
        project_id=project.id, method="GET", path="/ok", name="Switch",
        match_type="template",
    )
    session.add_all([pending, switched])
    await session.commit()
    await session.refresh(pending)
    await session.refresh(switched)

    only_type = await _put(pending.id, {"match_type": "template"})
    assert only_type.status_code == 400, only_type.text
    assert only_type.json()["error"] == "bad_request"

    only_path = await _put(switched.id, {"path": "/x/{a}/{a}"})
    assert only_path.status_code == 400, only_path.text
    assert only_path.json()["error"] == "bad_request"

    await session.refresh(pending)
    await session.refresh(switched)
    assert (pending.match_type, pending.path) == ("exact", "/x/{a}/{a}")
    assert (switched.match_type, switched.path) == ("template", "/ok")
