"""WP9：断言求值与 /verify 契约校验。"""

from __future__ import annotations

import hashlib

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.project_token import ProjectApiToken
from app.models.user import User
from app.security import hash_password
from app.services.assertions import resolve_json_path, run_assertions


def test_resolve_json_path_subset():
    doc = {"a": {"b": [{"c": 3}]}, "a-b": 4}
    assert resolve_json_path(doc, "$.a.b[0].c") == 3
    assert resolve_json_path(doc, "$['a-b']") == 4
    assert resolve_json_path(doc, "$.missing") is not doc


def test_run_assertions_all_ops():
    checks = run_assertions(
        [
            {"source": "status", "op": "eq", "expected": 200},
            {"source": "header", "path": "x-test", "op": "eq", "expected": "yes"},
            {"source": "body", "path": "$.id", "op": "eq", "expected": 7},
            {"source": "body", "path": "$.name", "op": "contains", "expected": "bo"},
            {"source": "body", "path": "$.name", "op": "regex", "expected": "^bob$"},
            {"source": "body", "path": "$.id", "op": "exists"},
            {"source": "body", "path": "$.missing", "op": "exists"},
        ],
        status=200,
        headers={"X-Test": "yes"},
        body_text='{"id":7,"name":"bob"}',
    )
    assert [c["passed"] for c in checks] == [True, True, True, True, True, True, False]
    assert "不存在" in checks[-1]["message"]


def test_run_assertions_failure_message_has_expected_and_actual():
    checks = run_assertions(
        [{"source": "status", "op": "eq", "expected": 201}],
        status=200, headers={}, body_text="",
    )
    assert not checks[0]["passed"]
    assert "201" in checks[0]["message"] and "200" in checks[0]["message"]


async def _seed(session, code="verify-demo", assertions=None):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/users/{id}", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id, name="default", is_default=True, status_code=200,
        response_body='{"id":7,"name":"bob"}',
        assertions=assertions,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    raw = f"smp_{code}_token"
    session.add(
        ProjectApiToken(
            project_id=p.id, name="ci", scopes="read",
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        )
    )
    await session.commit()
    return p, api, ex, raw


class _FakeClient:
    def __init__(self, response: httpx.Response):
        self.response = response
        self.calls: list[tuple] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.response


@pytest.mark.asyncio
async def test_verify_endpoint_passes_and_uses_test_request(session, monkeypatch):
    assertions = [
        {"source": "status", "op": "eq", "expected": 200},
        {"source": "body", "path": "$.id", "op": "eq", "expected": 7},
    ]
    p, api, ex, raw = await _seed(session, "verify-pass", assertions)
    ex.test_request = {
        "method": "POST", "path": "/users/7",
        "headers": {"X-A": "b"}, "query": {"q": "1"}, "body": {"a": 1},
    }
    await session.commit()
    fake = _FakeClient(httpx.Response(200, json={"id": 7, "name": "bob"}))
    monkeypatch.setattr("app.routers.verify.httpx.AsyncClient", lambda: fake)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/verify",
            json={"example_ids": [ex.id]},
            headers={"Authorization": f"Bearer {raw}"},
        )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["passed"] == 1 and data["failed"] == 0
    method, url, kwargs = fake.calls[0]
    assert method == "POST" and url == "http://test/mock/verify-pass/users/7"
    assert kwargs["params"] == {"q": "1"} and kwargs["headers"]["X-A"] == "b"
    assert kwargs["json"] == {"a": 1}


@pytest.mark.asyncio
async def test_verify_endpoint_failure_and_skipped(session, monkeypatch):
    p, api, ex, raw = await _seed(
        session, "verify-fail",
        [{"source": "status", "op": "eq", "expected": 500}],
    )
    fake = _FakeClient(httpx.Response(200, json={"ok": True}))
    monkeypatch.setattr("app.routers.verify.httpx.AsyncClient", lambda: fake)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/verify", json={"example_ids": [ex.id]},
            headers={"Authorization": f"Bearer {raw}"},
        )
    assert r.status_code == 200
    assert r.json()["failed"] == 1
    assert r.json()["results"][0]["assertions"][0]["message"]

    # 无断言模板：显式指定时计 skipped
    ex.assertions = None
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/verify", json={"example_ids": [ex.id]},
            headers={"Authorization": f"Bearer {raw}"},
        )
    assert r.json()["skipped"] == 1 and r.json()["total"] == 1


@pytest.mark.asyncio
async def test_verify_requires_valid_token(session):
    p, _, _, _ = await _seed(session, "verify-auth")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/verify", json={})
    assert r.status_code == 401
