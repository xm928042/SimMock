"""三级体系路由测试（Phase 3）：providers CRUD + bindings CRUD + 越权 + probe-thinking 补权。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret
from app.models.ai_config import AIConfig


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    member = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([admin, member])
    await session.commit()
    await session.refresh(admin)
    p = Project(code="pb1", name="pb1", owner_id=admin.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return admin, member, p


async def test_providers_member_forbidden(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 列表登录可见（无 Key 纯模板，供项目实例化选用）
        r = await c.get("/api/v1/ai-providers", headers=_bearer("bob"))
        assert r.status_code == 200, r.text
        # 写操作仅管理员
        r = await c.post("/api/v1/ai-providers", headers=_bearer("bob"), json={
            "name": "x", "base_url": "https://x/v1", "model": "m"})
        assert r.status_code == 403, r.text
        r = await c.put("/api/v1/ai-providers/1", headers=_bearer("bob"), json={
            "model": "x"})
        assert r.status_code == 403, r.text
        r = await c.delete("/api/v1/ai-providers/1", headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        r = await c.post("/api/v1/ai-providers/1/test", headers=_bearer("bob"),
                         json={"api_key": "k"})
        assert r.status_code == 403, r.text


async def test_providers_crud_and_test(session, monkeypatch):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 非法地址 400
        r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
            "name": "bad", "base_url": "  ", "model": "m"})
        assert r.status_code == 400, r.text
        # 非法代理 400
        r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
            "name": "bad2", "base_url": "https://x/v1", "model": "m",
            "default_proxy_url": "socks5://x"})
        assert r.status_code == 400, r.text
        # 正常创建
        r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
            "name": "P1", "base_url": "https://x/v1", "model": "m1",
            "api_format": "anthropic"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert r.json()["api_format"] == "anthropic"
        # 列表
        r = await c.get("/api/v1/ai-providers", headers=_bearer("root"))
        assert any(i["id"] == pid for i in r.json())
        # 更新
        r = await c.put(f"/api/v1/ai-providers/{pid}", headers=_bearer("root"),
                        json={"model": "m2", "is_enabled": False})
        assert r.status_code == 200 and r.json()["model"] == "m2", r.text
        # 更新不存在 404
        r = await c.put("/api/v1/ai-providers/999999", headers=_bearer("root"),
                        json={"model": "x"})
        assert r.status_code == 404, r.text
        # test：mock 连通（不断言上游，只断言走通 + SSRF 门）
        import app.services.ai_assist as ai_mod

        async def _ok_url(url):
            return True, ""

        class _Resp:
            status_code = 200

        class _Fake:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, json=None, headers=None):
                return _Resp()

        monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
        monkeypatch.setattr(ai_mod, "_client_for", lambda p, t: _Fake())
        r = await c.post(f"/api/v1/ai-providers/{pid}/test",
                         headers=_bearer("root"), json={"api_key": "k"})
        assert r.status_code == 200, r.text
        # 删除 + 删不存在 404
        r = await c.delete(f"/api/v1/ai-providers/{pid}", headers=_bearer("root"))
        assert r.status_code == 204, r.text
        r = await c.delete("/api/v1/ai-providers/999999", headers=_bearer("root"))
        assert r.status_code == 404, r.text


async def test_bindings_crud_and_cross_project(session):
    from app.models.ai_provider import AIProvider

    _, _, p = await _seed(session)
    prov = AIProvider(name="P", base_url="https://p/v1", model="pm")
    session.add(prov)
    await session.commit()
    await session.refresh(prov)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        # Q1 显式授权：先授权再实例化
        r = await c.post(f"/api/v1/ai-providers/{prov.id}/grants", headers=H,
                         json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        # 预设不存在 404
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "provider_id": 999999, "name": "x", "api_key": "k"})
        assert r.status_code == 404, r.text
        # 正常实例化（继承预设地址/模型）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "provider_id": prov.id, "name": "B1", "api_key": "sk1"})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["provider_id"] == prov.id
        assert body["base_url"] == "https://p/v1" and body["model"] == "pm"
        assert "sk1" not in r.text  # Key 永不回显
        bid = body["id"]
        # 模型缺失且预设无模型 → 400（用独立配置无预设、无模型）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "Bbad", "api_key": "k", "base_url": "https://y/v1"})
        assert r.status_code == 400, r.text
        # 列表排序
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings", headers=H)
        assert r.status_code == 200 and len(r.json()) == 1
        # 更新 Key 留空不改 + 改优先级
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"priority": 3, "is_enabled": False})
        assert r.status_code == 200 and r.json()["priority"] == 3, r.text
        # 跨项目按 404（bob 的项目调 root 项目的 binding）
        bob_p = Project(code="bobp", name="bobp", owner_id=2)
        session.add(bob_p)
        await session.commit()
        await session.refresh(bob_p)
        r = await c.put(f"/api/v1/projects/{bob_p.id}/ai-bindings/{bid}",
                        headers=_bearer("bob"), json={"priority": 1})
        assert r.status_code == 404, r.text
        r = await c.delete(f"/api/v1/projects/{bob_p.id}/ai-bindings/{bid}",
                           headers=_bearer("bob"))
        assert r.status_code == 404, r.text
        # 非成员建 binding → 403（路由层 require_member）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings",
                         headers=_bearer("bob"), json={
                             "name": "Bx", "api_key": "k", "base_url": "https://z/v1",
                             "model": "m"})
        assert r.status_code in (403, 404), r.text
        # 删除
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H)
        assert r.status_code == 204, r.text


async def test_probe_thinking_requires_manage(session):
    """probe-thinking 越权修复：非管理者 403。"""
    _, _, p = await _seed(session)
    session.add(AIConfig(scope="public", name="pub", base_url="https://x/v1",
                         api_key_enc=encrypt_secret("k"), model="m", is_active=True))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 先找 id
        r = await c.get("/api/v1/ai-configs", headers=_bearer("root"))
        cfg_id = r.json()[0]["id"]
        r = await c.post(f"/api/v1/ai-configs/{cfg_id}/probe-thinking",
                         headers=_bearer("bob"))
        assert r.status_code == 403, r.text


async def test_assist_override_binding_end_to_end(session, monkeypatch):
    """assist override：binding_id 指定 + 模型覆盖，全链路。"""
    from app.models.ai_provider import AIProvider

    _, _, p = await _seed(session)
    prov = AIProvider(name="P", base_url="https://p/v1", model="pm")
    session.add(prov)
    await session.commit()
    await session.refresh(prov)
    import app.services.ai_assist as ai_mod
    import json as _json

    seen = {}

    async def _fake_llm(settings, messages):
        seen["model"] = settings.model
        seen["source"] = settings.source
        return _json.dumps({"template": '{"a": 1}', "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", _fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        # Q1 显式授权：先授权再实例化
        r = await c.post(f"/api/v1/ai-providers/{prov.id}/grants", headers=H,
                         json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "provider_id": prov.id, "name": "B1", "api_key": "sk1"})
        bid = r.json()["id"]
        r = await c.post(f"/api/v1/projects/{p.id}/ai/template-assist", headers=H,
                         json={"intent": "做模板", "binding_id": bid,
                               "model": "m-override"})
        assert r.status_code == 200, r.text
        assert r.json()["render_ok"] is True
    assert seen["model"] == "m-override" and seen["source"] == "override"


async def test_ds_presets_crud_and_permissions(session):
    """数据源预设：读放行登录用户，写仅管理员；非法类型 400。"""
    from app.models.datasource_preset import DataSourcePreset

    admin, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        # 非法类型 400
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "bad", "db_type": "oracle", "host": "h"})
        assert r.status_code in (400, 422), r.text
        # 正常创建
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "D1", "db_type": "mysql", "host": "10.0.0.1",
            "port": 3306, "database_name": "db1", "username": "u1"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert "password" not in r.text  # 无密码字段
        # bob 可读
        r = await c.get("/api/v1/datasource-presets", headers=_bearer("bob"))
        assert r.status_code == 200 and any(i["id"] == pid for i in r.json())
        # bob 写 403
        r = await c.post("/api/v1/datasource-presets", headers=_bearer("bob"), json={
            "name": "x", "host": "h"})
        assert r.status_code == 403, r.text
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=_bearer("bob"),
                        json={"host": "y"})
        assert r.status_code == 403, r.text
        r = await c.delete(f"/api/v1/datasource-presets/{pid}", headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        # 更新 + 404
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"host": "10.0.0.2"})
        assert r.status_code == 200 and r.json()["host"] == "10.0.0.2", r.text
        r = await c.put("/api/v1/datasource-presets/999999", headers=H, json={"host": "y"})
        assert r.status_code == 404, r.text
        # 删除 + 404
        r = await c.delete(f"/api/v1/datasource-presets/{pid}", headers=H)
        assert r.status_code == 204, r.text
        r = await c.delete("/api/v1/datasource-presets/999999", headers=H)
        assert r.status_code == 404, r.text
