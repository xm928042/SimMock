"""系统跟随行只读（项目侧）：AI 与数据源镜像守卫。

定版语义：provider/preset 非空且跟随为真即跟随行；项目侧 PUT 仅允许
is_enabled，其它字段一律 400“系统跟随行只读，请联系管理员”；DELETE 跟随行 400；
启用与默认可在项目侧调整（PUT is_enabled 200）。
"""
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
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    p = Project(code="fr1", name="fr1", owner_id=admin.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return admin, p


async def _mk_ai_follow(c, H, p, name="F1"):
    r = await c.post("/api/v1/ai-providers", headers=H, json={
        "name": "hosted-fr", "base_url": "https://h/v1", "model": "hm",
        "api_key": "hosted-k"})
    assert r.status_code == 201, r.text
    prov = r.json()["id"]
    r = await c.post(f"/api/v1/ai-providers/{prov}/grants", headers=H,
                     json={"project_ids": [p.id]})
    assert r.status_code == 201, r.text
    r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H,
                     json={"provider_id": prov, "name": name})
    assert r.status_code == 201, r.text
    assert r.json()["follow_preset"] is True
    return r.json()["id"]


async def test_ai_follow_readonly(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        bid = await _mk_ai_follow(c, H, p)
        # 其它字段一律 400
        for payload in ({"name": "new"}, {"priority": 1},
                        {"remark": "x"}, {"follow_preset": False},
                        {"thinking_meta": {"preferred": "off"}}):
            r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                            headers=H, json=payload)
            assert r.status_code == 400, r.text
            assert "系统跟随行只读，请联系管理员" in r.text
        # 用量保留：启用可调 200
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        assert r.json()["is_enabled"] is False
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"is_enabled": True})
        assert r.status_code == 200, r.text
        # 删除 400
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H)
        assert r.status_code == 400, r.text
        assert "系统跟随行只读，请联系管理员" in r.text


async def test_ai_snapshot_still_writable(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "snap", "api_key": "k", "base_url": "https://s/v1", "model": "m"})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"priority": 7})
        assert r.status_code == 200, r.text
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H)
        assert r.status_code == 204, r.text


async def _mk_ds_follow(c, H, p, name="DSF"):
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": "dsp-fr", "db_type": "mysql", "host": "127.0.0.1",
        "database_name": "d", "username": "u"})
    assert r.status_code == 201, r.text
    preset = r.json()["id"]
    r = await c.post(f"/api/v1/datasource-presets/{preset}/grants", headers=H,
                     json={"project_ids": [p.id]})
    assert r.status_code == 201, r.text
    r = await c.post(f"/api/v1/projects/{p.id}/datasources", headers=H, json={
        "name": name, "db_type": "mysql", "host": "127.0.0.1",
        "database_name": "d", "username": "u", "password": "pw",
        "preset_id": preset})
    assert r.status_code == 201, r.text
    assert r.json()["follow_preset"] is True
    return r.json()["id"]


async def test_ds_follow_readonly(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        dsid = await _mk_ds_follow(c, H, p)
        for payload in ({"name": "new"}, {"description": "x"},
                        {"host": "10.0.0.9"}, {"follow_preset": False}):
            r = await c.put(f"/api/v1/projects/{p.id}/datasources/{dsid}",
                            headers=H, json=payload)
            assert r.status_code == 400, r.text
            assert "系统跟随行只读，请联系管理员" in r.text
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{dsid}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        assert r.json()["is_enabled"] is False
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{dsid}",
                        headers=H, json={"is_enabled": True})
        assert r.status_code == 200, r.text
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{dsid}", headers=H)
        assert r.status_code == 400, r.text
        assert "系统跟随行只读，请联系管理员" in r.text


async def test_ds_snapshot_still_writable(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post(f"/api/v1/projects/{p.id}/datasources", headers=H, json={
            "name": "snap", "db_type": "mysql", "host": "127.0.0.1",
            "database_name": "d", "username": "u", "password": "pw"})
        assert r.status_code == 201, r.text
        dsid = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{dsid}",
                        headers=H, json={"description": "hi"})
        assert r.status_code == 200, r.text
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{dsid}", headers=H)
        assert r.status_code == 204, r.text
