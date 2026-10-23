"""拍平后路由测试：系统配置 CRUD + 本项目配置 CRUD + 统一列表 + 系统行只读 + 越权。"""
from __future__ import annotations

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
        # 列表登录可见（无 Key 纯模板，供授权选用）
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
        # 正常创建（读写模型字段名与拍平前一致，落库为系统域行）
        r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
            "name": "P1", "base_url": "https://x/v1", "model": "m1",
            "api_format": "anthropic", "default_timeout_s": 90,
            "sort_order": 3, "remark": "sys"})
        assert r.status_code == 201, r.text
        body = r.json()
        pid = body["id"]
        assert body["api_format"] == "anthropic"
        assert body["default_timeout_s"] == 90 and body["sort_order"] == 3
        assert body["has_hosted_key"] is False  # 未传 Key=纯模板
        # 落库确为 scope=system 行
        row = await session.get(AIConfig, pid)
        assert row.scope == "system" and row.project_id is None
        assert row.timeout_s == 90 and row.priority == 3
        # 列表
        r = await c.get("/api/v1/ai-providers", headers=_bearer("root"))
        assert any(i["id"] == pid for i in r.json())
        # 更新
        r = await c.put(f"/api/v1/ai-providers/{pid}", headers=_bearer("root"),
                        json={"model": "m2", "is_enabled": False,
                              "default_timeout_s": 120, "sort_order": 5})
        assert r.status_code == 200 and r.json()["model"] == "m2", r.text
        assert r.json()["default_timeout_s"] == 120
        assert r.json()["sort_order"] == 5
        # 更新不存在 404
        r = await c.put("/api/v1/ai-providers/999999", headers=_bearer("root"),
                        json={"model": "x"})
        assert r.status_code == 404, r.text
        # 项目域行 id 走系统路由 404（域隔离）
        r = await c.post("/api/v1/projects/1/ai-bindings", headers=_bearer("root"),
                         json={"name": "PX", "base_url": "https://px/v1",
                               "api_key": "k", "model": "pm"})
        assert r.status_code == 201, r.text
        proj_row_id = r.json()["id"]
        r = await c.put(f"/api/v1/ai-providers/{proj_row_id}",
                        headers=_bearer("root"), json={"model": "x"})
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

        async def _pinned(client, url, **kwargs):
            kwargs.pop("extensions", None)
            return await client.post(url, **kwargs)

        monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
        monkeypatch.setattr(ai_mod, "_pinned_post", _pinned)
        monkeypatch.setattr(ai_mod, "_client_for", lambda p, t: _Fake())
        r = await c.post(f"/api/v1/ai-providers/{pid}/test",
                         headers=_bearer("root"), json={"api_key": "k"})
        assert r.status_code == 200, r.text
        # 删除（删授权 + 清默认指针；无引用时撤销数为 0）+ 删不存在 404
        r = await c.delete(f"/api/v1/ai-providers/{pid}", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] is True
        assert r.json()["revoked_projects"] == 0, r.text
        r = await c.delete("/api/v1/ai-providers/999999", headers=_bearer("root"))
        assert r.status_code == 404, r.text


async def test_bindings_crud_and_cross_project(session):
    _, _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        # 正常新建本项目配置（Key 必填）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "B1", "base_url": "https://b1/v1",
            "api_key": "sk1", "model": "bm"})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["origin"] == "project"
        assert body["base_url"] == "https://b1/v1" and body["model"] == "bm"
        assert "sk1" not in r.text  # Key 永不回显
        bid = body["id"]
        # 缺 Key → 400
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "Bnokey", "base_url": "https://y/v1", "model": "m"})
        assert r.status_code == 400, r.text
        # 缺模型 → 400（无继承间接层）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "Bbad", "api_key": "k", "base_url": "https://y/v1"})
        assert r.status_code == 422, r.text
        # 旧引用字段误传 → 422（不静默吞掉，防"名自建实跟随"）
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "Bold", "base_url": "https://y/v1", "api_key": "k",
            "model": "m", "provider_id": 1})
        assert r.status_code == 422, r.text
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "Bold2", "base_url": "https://y/v1", "api_key": "k",
            "model": "m", "follow_preset": True})
        assert r.status_code == 422, r.text
        # 列表：统一列表仅本项目行
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings", headers=H)
        assert r.status_code == 200 and len(r.json()) == 1
        assert r.json()[0]["origin"] == "project"
        # 全字段可改
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"is_enabled": False})
        assert r.status_code == 200 and r.json()["is_enabled"] is False, r.text
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"priority": 3, "name": "B1x", "timeout_s": 150,
                              "api_format": "openai_chat", "probe_mode": "chat",
                              "is_enabled": True})
        assert r.status_code == 200, r.text
        assert r.json()["timeout_s"] == 150
        assert r.json()["probe_mode"] == "chat"
        # 非法协议/探测方式 422
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"api_format": "nope"})
        assert r.status_code == 422, r.text
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"probe_mode": "nope"})
        assert r.status_code == 422, r.text
        # 显式 null 视为未传（缺省不动），不 500 不改值
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"api_format": None, "probe_mode": None})
        assert r.status_code == 200, r.text
        assert r.json()["api_format"] == "openai_chat"
        assert r.json()["probe_mode"] == "chat"
        # 传 Key → 400（轮换请复制新建）
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"api_key": "new"})
        assert r.status_code == 400, r.text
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
        # 删除本项目行 204
        r = await c.delete(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H)
        assert r.status_code == 204, r.text


async def test_probe_thinking_requires_manage(session):
    """probe-thinking 越权修复：非管理者 403。"""
    _, _, p = await _seed(session)
    session.add(AIConfig(scope="project", project_id=p.id, name="proj",
                         base_url="https://x/v1",
                         api_key_enc=encrypt_secret("k"), model="m"))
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


# ---- 拍平：本项目行 Key 不可直接修改（轮换请复制新建） ----


async def test_binding_key_write_rejected_plaintext(session):
    """更新传 Key（一律 400，Key 不被覆盖）+ 密文通道同样 400。"""
    import base64

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    def _enc(pub_b64: str, plain: str) -> str:
        pub = serialization.load_der_public_key(base64.b64decode(pub_b64))
        return base64.b64encode(pub.encrypt(
            plain.encode(),
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))).decode()

    _, _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings", headers=H, json={
            "name": "B1", "base_url": "https://b1/v1",
            "api_key": "sk1", "model": "m"})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        row = await session.get(AIConfig, bid)
        before = row.api_key_enc
        # 明文 Key → 400
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key": "k"})
        assert r.status_code == 400, r.text
        # 密文通道 → 400（解密后同样落到 Key 写口）
        pub = (await c.get("/api/v1/auth/pubkey")).json()
        cipher = _enc(pub["public_key"], "cipherkey")
        r = await c.put(f"/api/v1/projects/{p.id}/ai-bindings/{bid}", headers=H,
                        json={"api_key_cipher": cipher, "key_id": pub["key_id"]})
        assert r.status_code == 400, r.text
        assert "cipherkey" not in r.text
        await session.refresh(row)
        assert row.api_key_enc == before  # 未被覆盖


# ---- G2：托管标记按有效 Key 计算（空标记视为无） ----


async def test_system_empty_mark_not_hosted(session):
    """G2：encrypt("") 空标记密文非空串，但解密为空 → has_hosted_key 必须 False。"""
    _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post("/api/v1/ai-providers", headers=H, json={
            "name": "HP", "base_url": "https://h/v1", "model": "m",
            "api_key": "real-k"})
        assert r.json()["has_hosted_key"] is True
        pid = r.json()["id"]
        # 手工置空标记：读接口必须报无托管
        prow = await session.get(AIConfig, pid)
        prow.api_key_enc = encrypt_secret("")
        await session.commit()
        r = await c.get("/api/v1/ai-providers", headers=H)
        got = next(i for i in r.json() if i["id"] == pid)
        assert got["has_hosted_key"] is False, r.text


# ---- 拍平：删除系统配置清授权与默认指针 ----


async def test_delete_system_config_cleans_grants_and_defaults(session):
    """删除系统配置：授权行清、默认指针清、统一列表即不可见、解析回落。"""
    from app.models.preset_grant import AIConfigGrant
    from app.services.ai_assist import resolve_ai_settings

    admin, _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post("/api/v1/ai-providers", headers=H, json={
            "name": "todel", "base_url": "https://h/v1", "model": "hm",
            "api_key": "hosted-k"})
        assert r.status_code == 201, r.text
        sys_id = r.json()["id"]
        r = await c.post(f"/api/v1/ai-providers/{sys_id}/grants", headers=H,
                         json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        # 统一列表可见系统行
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings", headers=H)
        assert any(b["id"] == sys_id and b["origin"] == "system"
                   for b in r.json()), r.text
        # 设为默认
        r = await c.put(f"/api/v1/projects/{p.id}", headers=H,
                        json={"default_ai_binding_id": sys_id})
        assert r.status_code == 200, r.text
        s = await resolve_ai_settings(session, p.id, user=admin)
        assert s is not None and s.ai_config_id == sys_id
        # 删除系统配置
        r = await c.delete(f"/api/v1/ai-providers/{sys_id}", headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] is True
        assert r.json()["revoked_projects"] == 1, r.text
        assert r.json()["cleared_defaults"] == 1, r.text
        # 授权行已清、统一列表不可见、默认指针已清
        left = (await session.execute(
            __import__("sqlalchemy").select(AIConfigGrant))).scalars().all()
        assert left == []
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings", headers=H)
        assert all(b["id"] != sys_id for b in r.json()), r.text
        r = await c.get(f"/api/v1/projects/{p.id}", headers=H)
        assert r.json()["default_ai_binding_id"] is None
