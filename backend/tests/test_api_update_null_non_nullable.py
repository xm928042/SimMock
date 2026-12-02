"""人工 PUT /apis/{id} 对非空列的显式 null 必须是受控 4xx，不能落到 MySQL 1048。

范围只包括 method / path / match_type；name/description 等可空字段的显式 null
仍是清空。AI 的 ApiUpdateInput 已自行拒绝 null，本文件不重复改。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select

from app.main import app
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.services.ai_assistant.v2.tools import ApiUpdateInput
from tests.test_apis import _bearer, _seed


async def _api(session):
    _user, project = await _seed(session)
    row = Api(
        project_id=project.id, method="GET", path="/x", match_type="exact",
        name="Old", description="keep",
        pre_steps=[{"op_id": 1}], post_steps=[{"op_id": 2}],
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _put(api_id: int, body: dict):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.put(
            f"/api/v1/apis/{api_id}", headers=_bearer("alice"), json=body,
        )


async def _audit_count(session, api_id: int) -> int:
    return (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.resource_id == api_id,
            AuditLog.resource_type.in_(("api", "api_steps")),
        )
    )).scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["method", "path", "match_type", "priority", "directory_id"],
)
async def test_non_nullable_explicit_null_is_controlled_4xx(session, field):
    row = await _api(session)
    response = await _put(row.id, {field: None})

    assert response.status_code == 422, (field, response.status_code, response.text)
    detail = response.json()["detail"]
    assert detail and detail[0]["msg"]
    assert detail[0].get("msg_en")
    assert field in detail[0].get("loc", ())

    await session.refresh(row)
    assert (row.method, row.path, row.match_type) == ("GET", "/x", "exact")
    assert await _audit_count(session, row.id) == 0


@pytest.mark.asyncio
async def test_nullable_explicit_null_still_clears_and_omitted_fields_are_untouched(
    session,
):
    row = await _api(session)
    response = await _put(row.id, {"description": None})
    assert response.status_code == 200, response.text
    await session.refresh(row)
    assert row.description is None
    assert (row.method, row.path, row.match_type) == ("GET", "/x", "exact")

    response = await _put(row.id, {"name": None})
    assert response.status_code == 200, response.text
    await session.refresh(row)
    assert row.name is None
    assert (row.method, row.path, row.match_type) == ("GET", "/x", "exact")

    response = await _put(row.id, {"description": "new"})
    assert response.status_code == 200, response.text
    await session.refresh(row)
    assert row.description == "new"
    assert (row.method, row.path, row.match_type) == ("GET", "/x", "exact")

    response = await _put(row.id, {"pre_steps": None})
    assert response.status_code == 200, response.text
    await session.refresh(row)
    assert row.pre_steps is None

    response = await _put(row.id, {"post_steps": None})
    assert response.status_code == 200, response.text
    await session.refresh(row)
    assert row.post_steps is None
    assert (row.method, row.path, row.match_type) == ("GET", "/x", "exact")


@pytest.mark.asyncio
async def test_ai_contract_still_rejects_null(session):
    row = await _api(session)
    for field in ("method", "path", "match_type"):
        with pytest.raises(ValidationError):
            ApiUpdateInput(api_id=row.id, **{field: None})
