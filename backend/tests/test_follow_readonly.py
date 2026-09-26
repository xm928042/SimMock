"""被授系统行只读（项目侧）：AI 拍平守卫 + 数据源镜像守卫。

AI 定版语义（拍平后）：统一列表中 origin=system 的行项目侧只读——
PUT 仅允许 is_enabled（调本项目授权开关，不影响其它项目），
其它字段一律 400“系统授权行只读，请联系管理员”；DELETE 系统行 400；
test 系统行 403（托管 Key 不可项目侧探测）；启用与默认可在项目侧调整。
本项目行（origin=project）全功能可写可删。

数据源侧不动：preset 非空且跟随为真即跟随行，同口径守卫。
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


async def _mk_ai_system(c, H, p, name="SYS1"):
    r = await c.post("/api/v1/ai-providers", headers=H, json={
        "name": "hosted-fr", "base_url": "https://h/v1", "model": "hm",
        "api_key": "hosted-k"})
    assert r.status_code == 201, r.text
    sys_id = r.json()["id"]
    r = await c.post(f"/api/v1/ai-providers/{sys_id}/grants", headers=H,
                     json={"project_ids": [p.id]})
    assert r.status_code == 201, r.text
    # 统一列表中以 origin=system 出现
    r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings", headers=H)
    got = next(b for b in r.json() if b["id"] == sys_id)
    assert got["origin"] == "system", r.text
    return sys_id


async def test_ai_system_row_readonly(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        sys_id = await _mk_ai_system(c, H, p)
        # 其它字段一律 400
        for payload in ({"name": "new"}, {"priority": 1},
                        {"remark": "x"},
                        {"thinking_meta": {"preferred": "off"}}):
            r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{sys_id}",
                            headers=H, json=payload)
            assert r.status_code == 400, r.text
            assert "系统授权行只读，请联系管理员" in r.text
        # 用量保留：启用可调 200（调本项目授权开关）
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{sys_id}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{sys_id}",
                        headers=H, json={"is_enabled": True})
        assert r.status_code == 200, r.text
        # 删除 400
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{sys_id}", headers=H)
        assert r.status_code == 400, r.text
        assert "系统授权行只读，请联系管理员" in r.text
        # 测试 403（托管 Key 项目侧不可探测）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings/{sys_id}/test",
                         headers=H)
        assert r.status_code == 403, r.text
        assert "托管" in r.text


async def test_ai_project_row_still_writable(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "own", "api_key": "k", "base_url": "https://s/v1", "model": "m"})
        assert r.status_code == 201, r.text
        assert r.json()["origin"] == "project"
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
        # 跟随行删除放行（任务 4：先转快照再删，不再 400 自锁）
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{dsid}", headers=H)
        assert r.status_code == 204, r.text
        r = await c.get(f"/api/v1/projects/{p.id}/datasources", headers=H)
        assert all(d["id"] != dsid for d in r.json()), r.text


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
