"""人工 PUT /examples 与 AI api_example.update 共用版本化更新核心。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.main import app
from app.models.audit_log import AuditLog
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.schemas.example import ExampleUpdate
from app.services import example_service
from app.services.ai_assistant.v2.tools import TemplateUpdateInput, build_registry
from app.security import create_access_token
from tests.test_ai_assistant_v2_compensation_tools import (
    _api, _example, _project, _user,
)


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _put(example_id: int, username: str, body: dict):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.put(
            f"/api/v1/examples/{example_id}", headers=_bearer(username), json=body,
        )


async def _fixture(session, tag: str):
    user = await _user(session, tag)
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)
    return user, api, example


@pytest.mark.asyncio
async def test_both_entries_delegate_to_the_core(session, monkeypatch):
    user, api, example = await _fixture(session, "ex-del")
    second = await _example(session, api)
    calls = []
    real = example_service.apply_example_update

    async def spy(tx, **kwargs):
        calls.append((kwargs["example"].id, kwargs["track_headers"]))
        return await real(tx, **kwargs)

    monkeypatch.setattr(example_service, "apply_example_update", spy)
    response = await _put(example.id, user.username, {"name": "Human"})
    assert response.status_code == 200, response.text[:800]
    await build_registry(session, user).get("api_example.update").executor(
        TemplateUpdateInput(api_id=api.id, example_id=second.id, name="AI"),
    )
    assert calls == [(example.id, True), (second.id, False)], calls


@pytest.mark.asyncio
async def test_same_fields_reach_same_state_and_both_entries_audit(session):
    user, api, human = await _fixture(session, "ex-eq")
    ai = await _example(session, api)
    fields = {"name": "Shared", "status_code": 201, "response_body": '{"shared": true}'}
    response = await _put(human.id, user.username, fields)
    assert response.status_code == 200, response.text[:800]
    await build_registry(session, user).get("api_example.update").executor(
        TemplateUpdateInput(
            api_id=api.id, example_id=ai.id, name="Shared",
            status_code=201, response_body='{"shared": true}',
        ),
    )
    for row in (human, ai):
        await session.refresh(row)
    for field in ("name", "status_code", "response_body", "response_headers",
                  "response_format", "is_default"):
        assert getattr(human, field) == getattr(ai, field), field
    audits = (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.resource_type == "example",
            AuditLog.resource_id.in_([human.id, ai.id]),
        )
    )).scalar_one()
    assert audits == 2
    sources = (await session.execute(
        select(ExampleVersion.source).where(
            ExampleVersion.example_id.in_([human.id, ai.id]),
            ExampleVersion.source.in_(["manual", "ai_apply"]),
        )
    )).scalars().all()
    assert sorted(sources) == ["ai_apply", "manual"]


@pytest.mark.asyncio
async def test_oversized_body_is_tolerated_only_when_unchanged(session):
    user, api, example = await _fixture(session, "ex-size")
    huge = "x" * (1_000_001)
    example.response_body = huge
    await session.commit()
    requested = await _put(example.id, user.username, {"name": "Keep", "response_body": huge})
    assert requested.status_code == 200, requested.text[:500]
    rejected = await _put(example.id, user.username, {"response_body": huge + "y"})
    assert rejected.status_code == 400
    assert rejected.json()["message_key"] == "errors.example.bodyTooLarge"
    from app.services.ai_assistant.v2.workflow import WorkflowError

    with pytest.raises(WorkflowError) as excinfo:
        await build_registry(session, user).get("api_example.update").executor(
            TemplateUpdateInput(
                api_id=api.id, example_id=example.id, response_body=huge + "z",
            ),
        )
    assert excinfo.value.code == "response_body_too_large"


@pytest.mark.asyncio
async def test_refs_scan_stays_before_default_clearing(session, monkeypatch):
    user, api, example = await _fixture(session, "ex-order")
    other = await _example(session, api)
    other.is_default = True
    await session.commit()
    events = []
    real_refs = example_service.refs_for_save_template

    def refs(*args, **kwargs):
        events.append("refs")
        return real_refs(*args, **kwargs)

    import app.routers.examples as examples_router
    real_clear = examples_router.clear_other_defaults

    async def clear(*args, **kwargs):
        events.append("clear")
        return await real_clear(*args, **kwargs)

    monkeypatch.setattr(example_service, "refs_for_save_template", refs)
    monkeypatch.setattr(examples_router, "clear_other_defaults", clear)
    response = await _put(
        example.id, user.username,
        {"is_default": True, "response_body": '{"changed": 1}'},
    )
    assert response.status_code == 200, response.text[:800]
    assert events == ["refs", "clear"], events
    await session.refresh(other)
    assert other.is_default is False


@pytest.mark.asyncio
async def test_ai_track_headers_false_does_not_widen_change_detection(
    session, monkeypatch,
):
    actor, _api_row, example = await _fixture(session, "ex-track")
    called = []
    monkeypatch.setattr(
        example_service, "refs_for_save_template",
        lambda *a, **k: called.append("refs") or [],
    )
    await example_service.apply_example_update(
        session, example=example,
        update=ExampleUpdate(response_headers={"X": "1"}),
        user=actor, track_headers=False,
    )
    assert called == []
    await session.refresh(example)
    assert example.response_headers == {"X": "1"}


@pytest.mark.asyncio
async def test_core_does_not_commit(session):
    user, api, example = await _fixture(session, "ex-tx")
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as tx:
            row = await tx.get(ApiExample, example.id)
            actor = await tx.get(type(user), user.id)
            await example_service.apply_example_update(
                tx, example=row, update=ExampleUpdate(name="TX"),
                user=actor, track_headers=True,
            )
            async with maker() as other:
                assert (await other.execute(
                    select(ApiExample.name).where(ApiExample.id == example.id)
                )).scalar_one() == "默认响应"
            await tx.rollback()
        async with maker() as fresh:
            assert (await fresh.execute(
                select(ApiExample.name).where(ApiExample.id == example.id)
            )).scalar_one() == "默认响应"
    finally:
        await engine.dispose()
