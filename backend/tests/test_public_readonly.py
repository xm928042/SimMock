"""公开项目只读策略测试。

规则：公开项目对所有登录用户可读（树/成员/接口/模板/日志/诊断），
但写操作（新建/修改/删除/排序/导入/还原）仅 owner / 成员 / 管理员可执行，
陌生访客一律 403 且消息为“公开项目仅项目成员可编辑”。
"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.deps import assert_member_strict
from app.errors import AppError
from app.main import app
from app.models.project import Project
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
async def test_viewer_gets_readonly_message_not_member_or_public(session):
    """viewer 是成员但没有写权限：拒绝文案不能说“不是成员”或“公开项目”。

    覆盖 require_member_strict（项目级写）与 assert_member_strict（资源级写）。
    """
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, api_id = await _public_project_with_api(c)
        r = await c.post(
            f"/api/v1/projects/{pid}/members", headers=_bearer("owner"),
            json={"username": "viewer", "role": "viewer"},
        )
        assert r.status_code == 201, r.text
        v = _bearer("viewer")
        # 项目级写：require_member_strict
        r = await c.post(
            f"/api/v1/projects/{pid}/apis", headers=v,
            json={"method": "GET", "path": "/viewer-denied"},
        )
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.viewerReadOnly", r.text
        assert r.json()["message"] == (
            "你当前是只读访客，无权执行该操作；"
            "请联系项目负责人或项目管理员调整你的权限"
        )
        # 资源级写：assert_member_strict
        r = await c.put(
            f"/api/v1/apis/{api_id}", headers=v, json={"path": "/viewer-edit"},
        )
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.viewerReadOnly", r.text
        # 删除也走 assert_member_strict（默认 fence=True）：同一文案
        r = await c.delete(f"/api/v1/apis/{api_id}", headers=v)
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.viewerReadOnly", r.text


@pytest.mark.asyncio
async def test_viewer_in_private_project_gets_readonly_message(session):
    """私有项目的 viewer 也不该报“你不是该项目成员”（viewer 是成员）。"""
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects", headers=_bearer("owner"),
            json={"code": "priv-ro", "name": "PrivateRO", "is_public": False},
        )
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert (await c.post(
            f"/api/v1/projects/{pid}/members", headers=_bearer("owner"),
            json={"username": "viewer", "role": "viewer"},
        )).status_code == 201
        assert (await c.post(
            f"/api/v1/projects/{pid}/members", headers=_bearer("owner"),
            json={"username": "member"},
        )).status_code == 201
        r = await c.post(
            f"/api/v1/projects/{pid}/apis", headers=_bearer("owner"),
            json={"method": "GET", "path": "/hello"},
        )
        assert r.status_code == 201, r.text
        api_id = r.json()["id"]
        # 正向对照：可写成员不受新分支影响
        r = await c.post(
            f"/api/v1/projects/{pid}/apis", headers=_bearer("member"),
            json={"method": "GET", "path": "/member-ok"},
        )
        assert r.status_code == 201, r.text
        v = _bearer("viewer")
        r = await c.post(
            f"/api/v1/projects/{pid}/apis", headers=v,
            json={"method": "GET", "path": "/viewer-denied"},
        )
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.viewerReadOnly", r.text
        r = await c.put(
            f"/api/v1/apis/{api_id}", headers=v, json={"path": "/viewer-edit"},
        )
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.viewerReadOnly", r.text
        # 非成员仍是 notMember，不能被 viewer 分支吞掉
        r = await c.put(
            f"/api/v1/apis/{api_id}", headers=_bearer("stranger"),
            json={"path": "/stranger-edit"},
        )
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.notMember", r.text


@pytest.mark.asyncio
async def test_assert_member_strict_fence_false_viewer_message(session):
    """fence=False（AI 删除项目路径）也走同一 viewerReadOnly 文案。

    DELETE /apis 走默认 fence=True；这里直接调 deps，覆盖 current=False 分支。
    """
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, _ = await _public_project_with_api(c)
        r = await c.post(
            f"/api/v1/projects/{pid}/members", headers=_bearer("owner"),
            json={"username": "viewer", "role": "viewer"},
        )
        assert r.status_code == 201, r.text
    viewer = (await session.execute(
        select(User).where(User.username == "viewer")
    )).scalar_one()
    project = await session.get(Project, pid)
    assert project is not None
    with pytest.raises(AppError) as excinfo:
        await assert_member_strict(session, project, viewer, fence=False)
    assert excinfo.value.key == "errors.project.viewerReadOnly"
    assert excinfo.value.status == 403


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
async def test_stranger_cannot_read_logs_datasources_or_secrets(session):
    """R4 P1/P2：日志、数据源、变量/操作含调用凭证/连接信息，公开项目访客不可读。"""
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
        for path in ("logs", "datasources", "bank-variables",
                     "bank-operations"):
            r = await c.get(f"/api/v1/projects/{pid}/{path}", headers=s)
            assert r.status_code == 403, (path, r.status_code, r.text)
        # viewer 是项目成员：日志/数据源/变量/操作可读（R5 P1-2），但仍不可写
        await c.post(
            f"/api/v1/projects/{pid}/members", headers=_bearer("owner"),
            json={"username": "viewer", "role": "viewer"},
        )
        v = _bearer("viewer")
        for path in ("logs", "datasources", "bank-variables",
                     "bank-operations"):
            r = await c.get(f"/api/v1/projects/{pid}/{path}", headers=v)
            assert r.status_code == 200, (path, r.status_code, r.text)
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-variables", headers=v,
            json={"name": "nope", "value": "x"},
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_member_only_error_keys_differ_by_domain(session):
    """权限文案按域分开：bank 被拒不说「调用日志」（2026-11-13 用户报告）。

    工作台详情页挂载期会拉 bank-operations / last-request，访客两者都被拒，
    但一个是数据银行、一个是调用日志——文案必须与被拒的资源对得上，
    否则用户看到「权限冲突」的观感（拒绝的是银行请求，弹的却是日志文案）。
    """
    await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid, api_id = await _public_project_with_api(c)
        s = _bearer("stranger")
        # bank 域：数据银行文案（不再借用日志文案）
        r = await c.get(f"/api/v1/projects/{pid}/bank-operations", headers=s)
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.membersOnlyForBank", r.text
        # logs 域：调用日志文案不变
        r = await c.get(f"/api/v1/projects/{pid}/logs/last-request?api_id={api_id}", headers=s)
        assert r.status_code == 403, r.text
        assert r.json()["message_key"] == "errors.project.membersOnlyForLogs", r.text
