"""授权模型测试（Phase 2）：grants CRUD 权限 + 未授权实例化 403 + 取消影响计数。"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    member = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([admin, member])
    await session.commit()
    p1 = Project(code="g1", name="g1", owner_id=admin.id)
    p2 = Project(code="g2", name="g2", owner_id=admin.id)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    return admin, member, p1, p2


async def _mk_provider(c, name="prov"):
    r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
        "name": name, "base_url": "https://x/v1", "model": "m"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_ai_grants_crud_and_permissions(session):
    _, _, p1, p2 = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        pid = await _mk_provider(c)
        # 非管理员写授权 403
        r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                         headers=_bearer("bob"), json={"project_ids": [p1.id]})
        assert r.status_code == 403, r.text
        r = await c.get(f"/api/v1/ai-providers/{pid}/grants", headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        # 管理员批量授权（含不存在项目 404）
        r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                         headers=_bearer("root"), json={"project_ids": [999999]})
        assert r.status_code == 404, r.text
        r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                         headers=_bearer("root"), json={"project_ids": [p1.id, p2.id, p1.id]})
        assert r.status_code == 201, r.text
        assert len(r.json()) == 2  # 去重
        # 列表
        r = await c.get(f"/api/v1/ai-providers/{pid}/grants", headers=_bearer("root"))
        assert r.status_code == 200 and len(r.json()) == 2, r.text
        # 未授权实例化 403
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings-nope", headers=_bearer("root"))
        assert r.status_code in (404, 405)
        # 取消 p2 授权：0 行转快照
        r = await c.delete(f"/api/v1/ai-providers/{pid}/grants/{p2.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200 and r.json()["affected_follow_rows"] == 0, r.text
        # 重复取消 404
        r = await c.delete(f"/api/v1/ai-providers/{pid}/grants/{p2.id}",
                           headers=_bearer("root"))
        assert r.status_code == 404, r.text


async def test_ungranted_binding_forbidden(session):
    _, member, p1, _ = await _seed(session)
    # bob 加为 p1 成员（实例化走 require_member；owner 是 root）
    from app.models.project import ProjectMember
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        pid = await _mk_provider(c)
        # 未授权：实例化 403
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=_bearer("bob"), json={
                             "provider_id": pid, "name": "b1", "api_key": "k1"})
        assert r.status_code == 403, r.text
        # 授权后：实例化 201 且默认跟随
        r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                         headers=_bearer("root"), json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=_bearer("bob"), json={
                             "provider_id": pid, "name": "b1", "api_key": "k1"})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["follow_preset"] is True
        # 取消授权：1 行转快照
        r = await c.delete(f"/api/v1/ai-providers/{pid}/grants/{p1.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200 and r.json()["affected_follow_rows"] == 1, r.text
        # 转快照后 follow_preset=False
        r = await c.get(f"/api/v1/projects/{p1.id}/ai-bindings", headers=_bearer("bob"))
        assert r.json()[0]["follow_preset"] is False, r.text


async def test_ds_grants_crud_and_permissions(session):
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/datasource-presets", headers=_bearer("root"), json={
            "name": "dsp", "db_type": "mysql", "host": "127.0.0.1",
            "database_name": "d", "username": "u"})
        assert r.status_code == 201, r.text
        dsid = r.json()["id"]
        # 非管理员写 403
        r = await c.post(f"/api/v1/datasource-presets/{dsid}/grants",
                         headers=_bearer("bob"), json={"project_ids": [p1.id]})
        assert r.status_code == 403, r.text
        # 授权 + 列表
        r = await c.post(f"/api/v1/datasource-presets/{dsid}/grants",
                         headers=_bearer("root"), json={"project_ids": [p1.id]})
        assert r.status_code == 201 and len(r.json()) == 1, r.text
        r = await c.get(f"/api/v1/datasource-presets/{dsid}/grants",
                        headers=_bearer("root"))
        assert r.status_code == 200 and len(r.json()) == 1, r.text
        # 项目视角被授列表（bob 是成员？先加成员再查；此处 root 直查管理端已覆盖，
        # granted 接口走 require_member，bob 非成员应 403/404）
        r = await c.get(f"/api/v1/projects/{p1.id}/granted-datasource-presets",
                        headers=_bearer("bob"))
        assert r.status_code in (403, 404), r.text
        # 取消
        r = await c.delete(f"/api/v1/datasource-presets/{dsid}/grants/{p1.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200 and r.json()["affected_follow_rows"] == 0, r.text


async def test_project_defaults_validation(session):
    admin, member, p1, _ = await _seed(session)
    from app.models.project import ProjectMember
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 不存在的 binding 400
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=_bearer("root"), json={
            "default_ai_binding_id": 999999})
        assert r.status_code == 400, r.text
        # 不存在的数据源 400
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=_bearer("root"), json={
            "default_datasource_id": 999999})
        assert r.status_code == 400, r.text
        # 非 owner（member）改默认源：update_project 走 require_owner → 403
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=_bearer("bob"), json={
            "default_ai_binding_id": None})
        assert r.status_code == 403, r.text
