"""人工 PUT /examples/{id} 对非空列的显式 null 必须是受控 422。

范围：ExampleUpdate 中“schema 允许 null 且 DB NOT NULL”的全部字段。
可空字段的显式 null 仍是清空；省略字段保持原值。AI 合同不改。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select

from app.main import app
from app.models.audit_log import AuditLog
from app.models.example import ApiExample
from app.schemas.example import ExampleUpdate, EXAMPLE_UPDATE_NON_NULL_FIELDS
from app.security import create_access_token
from app.services.ai_assistant.v2.tools import TemplateUpdateInput
from tests.test_ai_assistant_v2_compensation_tools import (
    _api, _example, _project, _user,
)


def _updateable_db_fields(*, nullable: bool) -> tuple[str, ...]:
    """从 ORM 列派生「在 ExampleUpdate 合同中且可空性为 nullable」的字段集。"""
    return tuple(
        column.name for column in ApiExample.__table__.columns
        if column.name in ExampleUpdate.model_fields
        and bool(column.nullable) is nullable
    )


NON_NULL_FIELDS = _updateable_db_fields(nullable=False)
NULLABLE_FIELDS = _updateable_db_fields(nullable=True)
_NULLABLE_SEED = {
    "response_body": '{"ok": true}',
    "response_headers": {"X-Test": "1"},
    "match_headers": {"X-Test": {"operator": "equalTo", "value": "1"}},
    "match_query": {"flag": "1"},
    "match_body": {"status": {"operator": "equalTo", "value": "paid"}},
    "match_path_params": {"id": {"operator": "equalTo", "value": "1"}},
    "pre_steps": [{"op_id": 1}],
    "response_format": "json",
    "delay_min": 100,
    "delay_max": 200,
    "asset_delivery": "inline",
}


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _fixture(session, tag: str):
    user = await _user(session, tag)
    project = await _project(session, user)
    api = await _api(session, project)
    # POST 才能携带 match_body（bodiless method 会被入口拒绝）。
    api.method = "POST"
    await session.commit()
    await session.refresh(api)
    example = await _example(session, api)
    return user, api, example


async def _put(example_id: int, username: str, body: dict):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.put(
            f"/api/v1/examples/{example_id}",
            headers=_bearer(username), json=body,
        )


async def _audit_count(session, example_id: int) -> int:
    return (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.resource_type == "example",
            AuditLog.resource_id == example_id,
        )
    )).scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", NON_NULL_FIELDS)
async def test_explicit_null_non_nullable_is_controlled_422(session, field):
    user, api, example = await _fixture(session, f"exnn-{field}")
    before = {name: getattr(example, name) for name in NON_NULL_FIELDS}
    response = await _put(example.id, user.username, {field: None})
    assert response.status_code == 422, (
        field, response.status_code, response.text[:500]
    )
    detail = response.json()["detail"]
    assert detail and detail[0]["msg"]
    assert detail[0].get("msg_en")
    assert field in detail[0].get("loc", ())
    await session.refresh(example)
    assert getattr(example, field) == before[field]
    assert await _audit_count(session, example.id) == 0
    with pytest.raises(ValidationError):
        TemplateUpdateInput(
            api_id=api.id, example_id=example.id, **{field: None},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", NULLABLE_FIELDS)
async def test_nullable_explicit_null_still_clears(session, field):
    user, _api_row, example = await _fixture(session, f"exny-{field}")
    seed = _NULLABLE_SEED[field]
    setattr(example, field, seed)
    await session.commit()
    await session.refresh(example)

    response = await _put(example.id, user.username, {field: None})
    assert response.status_code == 200, (field, response.text[:800])
    await session.refresh(example)
    assert getattr(example, field) is None


@pytest.mark.asyncio
async def test_omitted_fields_stay_and_other_nullable_clear_works(session):
    user, _api_row, example = await _fixture(session, "exnn-omit")
    example.response_body = '{"keep": true}'
    example.response_headers = {"X-Keep": "1"}
    await session.commit()
    await session.refresh(example)

    response = await _put(example.id, user.username, {"name": "Renamed"})
    assert response.status_code == 200, response.text[:500]
    await session.refresh(example)
    assert example.name == "Renamed"
    assert example.response_body == '{"keep": true}'
    assert example.response_headers == {"X-Keep": "1"}
    assert (example.match_mode, example.response_delay,
            example.delay_strategy, example.is_default) == ("all", 0, "none", False)


def test_schema_non_null_field_set_matches_db_contract():
    """单真源：schema validator 名单 == ORM 中可更新且 NOT NULL 的列集。

    测试自身不再手写字段名单；未来新增可更新的 NOT NULL 列而没补 validator
    时，这里会直接红。可空正控也由 ORM 派生，seed 必须覆盖全部可空字段。
    """
    assert set(EXAMPLE_UPDATE_NON_NULL_FIELDS) == set(NON_NULL_FIELDS)
    assert set(_NULLABLE_SEED) == set(NULLABLE_FIELDS)
