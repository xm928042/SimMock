"""公开项目只读策略测试。

规则：公开项目对所有登录用户可读（树/成员/接口/模板/日志/诊断），
但写操作（新建/修改/删除/排序/导入/还原）仅 owner / 成员 / 管理员可执行，
陌生访客一律 403 且消息为“公开项目仅项目成员可编辑”。
"""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _setup(session):
    session.add(User(username="owner", password_hash=hash_password("p")))
    session.add(User(username="member", password_hash=hash_password("p")))
    session.add(User(username="stranger", password_hash=hash_password("p")))
    session.add(User(username="viewer", password_hash=hash_password("p")))
    await session.commit()


async def _public_project_with_api(c) -> tuple[int, int]:
    r = await c.post(
        "/api/v1/projects",
        headers=_bearer("owner"),
        json={"code": "pub-ro", "name": "PublicRO", "is_public": True},
    )
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    await c.post(
        f"/api/v1/projects/{pid}/members",
        headers=_bearer("owner"),
        json={"username": "member"},
    )
    r = await c.post(
        f"/api/v1/projects/{pid}/apis",
        headers=_bearer("owner"),
        json={"method": "GET", "path": "/hello"},
    )
    assert r.status_code == 201, r.text
    return pid, r.json()["id"]


@pytest.mark.asyncio
async def test_stranger_can_read_public_project(session):
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, api_id = await _public_project_with_api(c)
        s = _bearer("stranger")
        assert (await c.get(f"/api/v1/projects/{pid}/tree", headers=s)).status_code == 200
        assert (await c.get(f"/api/v1/projects/{pid}/members", headers=s)).status_code == 200
        assert (await c.get(f"/api/v1/apis/{api_id}", headers=s)).status_code == 200
        assert (
            await c.get(f"/api/v1/apis/{api_id}/examples", headers=s)
        ).status_code == 200


@pytest.mark.asyncio
async def test_stranger_cannot_write_public_project(session):
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, api_id = await _public_project_with_api(c)
        s = _bearer("stranger")
        cases = [
            ("POST", f"/api/v1/projects/{pid}/apis",
             {"method": "GET", "path": "/hack"}),
            ("PUT", f"/api/v1/apis/{api_id}", {"path": "/hacked"}),
            ("POST", f"/api/v1/projects/{pid}/directories", {"name": "hack"}),
            ("POST", f"/api/v1/apis/{api_id}/examples", {"name": "hack"}),
            ("POST", f"/api/v1/projects/{pid}/reorder",
             {"items": []}),
            ("POST", f"/api/v1/projects/{pid}/import",
             {"schema_version": 1, "project": {}, "apis": []}),
        ]
        for method, url, payload in cases:
            r = await c.request(method, url, headers=s, json=payload)
            assert r.status_code == 403, f"{method} {url} -> {r.status_code} {r.text}"
            assert r.json()["message"] == "公开项目仅项目成员可编辑"
        # 删除同样 403
        r = await c.delete(f"/api/v1/apis/{api_id}", headers=s)
        assert r.status_code == 403
        assert r.json()["message"] == "公开项目仅项目成员可编辑"


@pytest.mark.asyncio
async def test_member_and_admin_can_still_write_public(session):
    await _setup(session)
    session.add(User(username="root", password_hash=hash_password("p"), is_admin=True))
    await session.commit()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, api_id = await _public_project_with_api(c)
        # 成员可写
        r = await c.post(
            f"/api/v1/projects/{pid}/apis",
            headers=_bearer("member"),
            json={"method": "GET", "path": "/by-member"},
        )
        assert r.status_code == 201, r.text
        # 管理员可写
        r = await c.put(
            f"/api/v1/apis/{api_id}",
            headers=_bearer("root"),
            json={"path": "/by-admin"},
        )
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_stranger_match_test_allowed(session):
    """诊断类接口不改配置，访客可用（试一试的基础）。"""
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, api_id = await _public_project_with_api(c)
        r = await c.post(
            f"/api/v1/apis/{api_id}/examples",
            headers=_bearer("owner"),
            json={"name": "stub", "response_body": "{}"},
        )
        assert r.status_code == 201, r.text
        ex_id = r.json()["id"]
        r = await c.post(
            f"/api/v1/examples/{ex_id}/match-test",
            headers=_bearer("stranger"),
            json={"method": "GET", "headers": {}, "query": {}},
        )
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_stranger_cannot_read_logs_datasources_or_ai_bindings(session):
    """R4 P1/P2：日志、数据源、AI 绑定含调用凭证/连接信息，公开项目访客不可读。"""
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, _ = await _public_project_with_api(c)
        s = _bearer("stranger")
        # 造一条变量与一条操作，验证读侧同样收紧（R5 P1-1）
        assert (await c.post(
            f"/api/v1/projects/{pid}/bank-variables", headers=_bearer("owner"),
            json={"name": "secret_var", "value": "SECRET-TOKEN-ABC"},
        )).status_code == 201
        assert (await c.post(
            f"/api/v1/projects/{pid}/bank-operations", headers=_bearer("owner"),
            json={"name": "op", "op_type": "http_request",
                  "http_method": "GET", "http_url": "http://example.com/x"},
        )).status_code == 201
        for path in ("logs", "datasources", "ai-bindings", "bank-variables",
                     "bank-operations"):
            r = await c.get(f"/api/v1/projects/{pid}/{path}", headers=s)
            assert r.status_code == 403, (path, r.status_code, r.text)
        # viewer 是项目成员：日志/数据源/变量/操作可读（R5 P1-2），但仍不可写
        await c.post(
            f"/api/v1/projects/{pid}/members", headers=_bearer("owner"),
            json={"username": "viewer", "role": "viewer"},
        )
        v = _bearer("viewer")
        for path in ("logs", "datasources", "ai-bindings", "bank-variables",
                     "bank-operations"):
            r = await c.get(f"/api/v1/projects/{pid}/{path}", headers=v)
            assert r.status_code == 200, (path, r.status_code, r.text)
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-variables", headers=v,
            json={"name": "nope", "value": "x"},
        )
        assert r.status_code == 403
