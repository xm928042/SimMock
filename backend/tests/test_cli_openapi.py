"""WP4：OpenAPI 导出与 CLI lint/diff 测试。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.cli import openapi_diff, openapi_lint
from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _spec() -> dict:
    return {
        "openapi": "3.1.0",
        "info": {"title": "demo", "version": "1.0.0"},
        "paths": {
            "/pets/{petId}": {
                "get": {
                    "operationId": "getPet",
                    "parameters": [
                        {"name": "petId", "in": "path", "required": True, "schema": {"type": "string"}}
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }


def test_lint_accepts_minimal_valid_spec():
    assert openapi_lint(_spec()) == []


def test_lint_reports_duplicate_operation_id_and_missing_path_param():
    spec = _spec()
    spec["paths"]["/pets/{petId}"]["get"]["operationId"] = "dup"
    spec["paths"]["/other/{id}"] = {
        "post": {
            "operationId": "dup",
            "responses": {"200": {"description": "ok"}},
        }
    }
    problems = openapi_lint(spec)
    assert any("operationId 重复" in p for p in problems)
    assert any("路径参数 {id} 未在 parameters 声明" in p for p in problems)


def test_lint_rejects_bad_version_and_empty_paths():
    problems = openapi_lint({"openapi": "2.0", "info": {}, "paths": {}})
    assert any("3.x" in p for p in problems)
    assert any("info.title" in p for p in problems)
    assert any("paths 不能为空" in p for p in problems)


def test_diff_ignores_info_version_but_reports_contract_change():
    old = _spec()
    new = _spec()
    new["info"]["version"] = "2.0.0"
    assert openapi_diff(old, new) == []

    new["paths"]["/pets/{petId}"]["get"]["responses"]["200"]["description"] = "changed"
    changes = openapi_diff(old, new)
    assert any("changed" in c for c in changes)


def test_diff_reports_added_and_removed_paths():
    old = _spec()
    new = _spec()
    new["paths"]["/new"] = {"get": {"responses": {"200": {"description": "ok"}}}}
    del new["paths"]["/pets/{petId}"]
    changes = openapi_diff(old, new)
    assert any(c.startswith("+ /paths/~1new") for c in changes)
    assert any(c.startswith("- /paths/~1pets~1{petId}") for c in changes)


@pytest.mark.asyncio
async def test_openapi_export_maps_paths_examples_and_extensions(session):
    user = User(username="alice", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code="demo", name="Demo", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)

    api = Api(project_id=project.id, method="GET", path="/pets/{petId}", name="取宠物")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add_all(
        [
            ApiExample(
                api_id=api.id,
                name="猫",
                status_code=200,
                response_format="json",
                response_body='{"name":"mimi"}',
                is_default=True,
            ),
            ApiExample(
                api_id=api.id,
                name="模板",
                status_code=200,
                response_format="json",
                response_body='{"name":"${query.name}"}',
            ),
            ApiExample(
                api_id=api.id,
                name="错误",
                status_code=500,
                response_body="boom",
            ),
        ]
    )
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/openapi.json", headers=_bearer("alice")
        )
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["openapi"] == "3.1.0"
    assert openapi_lint(doc) == []
    assert doc["servers"] == [{"url": "/mock/demo"}]
    op = doc["paths"]["/pets/{petId}"]["get"]
    assert op["x-mock-api-id"] == api.id
    assert op["parameters"][0]["name"] == "petId"
    assert "200" in op["responses"] and "500" in op["responses"]
    examples = op["responses"]["200"]["content"]["application/json"]["examples"]
    assert len(examples) == 2
    values = {e["summary"]: e for e in examples.values()}
    assert values["猫"]["value"] == {"name": "mimi"}
    assert values["模板"]["x-mock-template"] is True
    assert values["猫"]["x-mock-is-default"] is True

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        dl = await c.get(
            f"/api/v1/projects/{project.id}/openapi.json?download=1",
            headers=_bearer("alice"),
        )
    assert dl.status_code == 200
    assert "attachment" in dl.headers["content-disposition"]
    assert "demo-openapi.json" in dl.headers["content-disposition"]


@pytest.mark.asyncio
async def test_openapi_export_keeps_higher_priority_variant(session):
    user = User(username="bob", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code="demo2", name="Demo2", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    low = Api(project_id=project.id, method="GET", path="/x", priority=1, name="low")
    high = Api(project_id=project.id, method="GET", path="/x", priority=9, name="high")
    session.add_all([low, high])
    await session.commit()
    await session.refresh(low)
    await session.refresh(high)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/openapi.json", headers=_bearer("bob")
        )
    assert r.status_code == 200, r.text
    op = r.json()["paths"]["/x"]["get"]
    assert op["x-mock-api-id"] == high.id
    assert len(op["x-mock-variants"]) == 2
