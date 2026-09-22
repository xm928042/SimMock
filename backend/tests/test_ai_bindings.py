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
        # 删除（显式置空引用行 + 返回影响数；无引用时为 0）+ 删不存在 404
        r = await c.delete(f"/api/v1/ai-providers/{pid}", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        assert r.json() == {"deleted": True, "nullified_bindings": 0}, r.text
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
        # 跟随行只读：仅 is_enabled 可调，优先级等其它字段 400
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"is_enabled": False})
        assert r.status_code == 200 and r.json()["is_enabled"] is False, r.text
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"priority": 3})
        assert r.status_code == 400, r.text
        # 前端编辑态 payload（含 api_format/probe_mode）更新独立快照行不 422
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "Bsnap", "api_key": "sk2", "base_url": "https://s/v1",
            "model": "sm", "api_format": "openai_chat", "probe_mode": "auto"})
        assert r.status_code == 201, r.text
        snap_bid = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{snap_bid}", headers=H,
                        json={"name": "Bsnap", "base_url": "https://s/v1",
                              "model": "sm", "timeout_s": 150,
                              "api_format": "openai_chat", "probe_mode": "chat"})
        assert r.status_code == 200, r.text
        assert r.json()["timeout_s"] == 150
        assert r.json()["probe_mode"] == "chat"
        # 非法协议/探测方式 422
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{snap_bid}", headers=H,
                        json={"api_format": "nope"})
        assert r.status_code == 422, r.text
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{snap_bid}", headers=H,
                        json={"probe_mode": "nope"})
        assert r.status_code == 422, r.text
        # 显式 null 视为未传（缺省不动），不 500 不改值
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{snap_bid}", headers=H,
                        json={"api_format": None, "probe_mode": None})
        assert r.status_code == 200, r.text
        assert r.json()["api_format"] == "openai_chat"
        assert r.json()["probe_mode"] == "chat"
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
        # 删除：跟随行只读不可删 400；独立快照行可删 204
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H)
        assert r.status_code == 400, r.text
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{snap_bid}", headers=H)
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


async def test_assist_override_binding_end_to_end(session, ai_env, monkeypatch):
    """用户调用覆盖已删除：binding_id/model 残留字段被静默忽略，走正常链路。

    源切换请用 source（见 test_template_assist_source_binding_and_fallback）。
    """
    _, _, p = await _seed(session)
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
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "B1", "api_key": "sk1", "base_url": "https://b1/v1",
            "model": "bm"})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        # 旧覆盖字段随请求发送：被忽略（extra=ignore），走队列行本身
        r = await c.post(f"/api/v1/projects/{p.id}/ai/template-assist", headers=H,
                         json={"intent": "做模板", "binding_id": bid,
                               "model": "m-override"})
        assert r.status_code == 200, r.text
        assert r.json()["render_ok"] is True
    assert seen["model"] == "bm" and seen["source"] == "queue"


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


# ---- B2：断开通路（一次 update 翻 follow_preset=false 并写入本行 Key） ----


async def _mk_hosted_prov(c, H, name="hosted", key="hosted-k"):
    r = await c.post("/api/v1/ai-providers", headers=H, json={
        "name": name, "base_url": "https://h/v1", "model": "hm",
        "api_key": key})
    assert r.status_code == 201, r.text
    assert r.json()["has_hosted_key"] is True
    return r.json()["id"]


async def _mk_exempt_binding(c, H, p, prov_id, name="exempt"):
    r = await c.post(f"/api/v1/ai-providers/{prov_id}/grants", headers=H,
                     json={"project_ids": [p.id]})
    assert r.status_code == 201, r.text
    r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H,
                     json={"provider_id": prov_id, "name": name})
    assert r.status_code == 201, r.text
    assert r.json()["follow_preset"] is True
    return r.json()["id"]


async def test_binding_disconnect_write_key_plaintext(session):
    """只读语义下断开通道已关闭：跟随行翻 follow_preset=false/写 Key 一律 400，Key 不被覆盖。"""
    from app.models.ai_config import AIConfig
    from app.services.secret_box import decrypt_secret

    _, _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        prov = await _mk_hosted_prov(c, H)
        bid = await _mk_exempt_binding(c, H, p, prov)
        row = await session.get(AIConfig, bid)
        before = row.api_key_enc
        # 断开不带 Key → 400（只读）
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"follow_preset": False})
        assert r.status_code == 400, r.text
        # 非断开场景传 Key → 400
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key": "k"})
        assert r.status_code == 400, r.text
        # 断开带空 Key → 400
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"follow_preset": False, "api_key": "  "})
        assert r.status_code == 400, r.text
        # 断开 + 写 Key → 400（只读，断开通路已关闭）
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"follow_preset": False, "api_key": "mykey"})
        assert r.status_code == 400, r.text
        await session.refresh(row)
        assert row.api_key_enc == before  # 未被覆盖
        assert row.follow_preset is True  # 仍跟随
        # 快照行再传 Key（轮换）→ 400，走复制新建
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"follow_preset": False, "api_key": "k2"})
        assert r.status_code == 400, r.text


async def test_binding_disconnect_write_key_cipher(session):
    """只读语义下密文断开同样关闭：跟随行写 Key 一律 400，Key 不被覆盖。"""
    import base64

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    from app.models.ai_config import AIConfig

    def _enc(pub_b64: str, plain: str) -> str:
        pub = serialization.load_der_public_key(base64.b64decode(pub_b64))
        return base64.b64encode(pub.encrypt(
            plain.encode(),
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))).decode()

    _, _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        prov = await _mk_hosted_prov(c, H, name="hosted2")
        bid = await _mk_exempt_binding(c, H, p, prov, name="exempt2")
        row = await session.get(AIConfig, bid)
        before = row.api_key_enc
        pub = (await c.get("/api/v1/auth/pubkey")).json()
        cipher = _enc(pub["public_key"], "cipherkey")
        # 密文但不断开 → 400
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"api_key_cipher": cipher, "key_id": pub["key_id"]})
        assert r.status_code == 400, r.text
        # 密文 + 断开 → 400（只读，断开通路已关闭），Key 不被覆盖
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"follow_preset": False,
                              "api_key_cipher": cipher, "key_id": pub["key_id"]})
        assert r.status_code == 400, r.text
        assert "cipherkey" not in r.text
        await session.refresh(row)
        assert row.api_key_enc == before
        assert row.follow_preset is True


# ---- G2：托管标记按有效 Key 计算（空标记视为无） ----


async def test_provider_empty_mark_not_hosted(session):
    """G2：encrypt("") 空标记密文非空串，但解密为空 → has_hosted_key 必须 False。"""
    from app.models.ai_provider import AIProvider

    _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post("/api/v1/ai-providers", headers=H, json={
            "name": "HP", "base_url": "https://h/v1", "model": "m",
            "api_key": "real-k"})
        assert r.json()["has_hosted_key"] is True
        pid = r.json()["id"]
        # 手工置空标记（托管免填行同类密文）：读接口必须报无托管
        prow = await session.get(AIProvider, pid)
        prow.api_key_enc = encrypt_secret("")
        await session.commit()
        r = await c.get("/api/v1/ai-providers", headers=H)
        got = next(i for i in r.json() if i["id"] == pid)
        assert got["has_hosted_key"] is False, r.text


# ---- G5：删除预设显式置空引用行并返回影响数 ----


async def test_delete_provider_nullifies_refs_and_counts(session):
    """G5：引用行保留且 provider_id 置 NULL；返回置空数；无引用为 0。"""
    _, _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        prov = await _mk_hosted_prov(c, H, name="todel")
        bid = await _mk_exempt_binding(c, H, p, prov, name="keepme")
        r = await c.delete(f"/api/v1/ai-providers/{prov}", headers=H)
        assert r.status_code == 200, r.text
        assert r.json() == {"deleted": True, "nullified_bindings": 1}, r.text
        # 行保留、引用置空
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings", headers=H)
        assert r.status_code == 200, r.text
        kept = next(b for b in r.json() if b["id"] == bid)
        assert kept["provider_id"] is None
        # 无引用删除计数为 0
        prov2 = await _mk_hosted_prov(c, H, name="lonely")
        r = await c.delete(f"/api/v1/ai-providers/{prov2}", headers=H)
        assert r.json() == {"deleted": True, "nullified_bindings": 0}, r.text
