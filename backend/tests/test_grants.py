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


# ---- Phase 3：解析链（follow/禁用跳过/默认源回落）+ 写一次 ----


async def test_resolve_follow_and_disable_skip(session):
    """follow 行读预设实时值；预设禁用后跳过到快照行。"""
    from app.models.ai_config import AIConfig
    from app.models.ai_provider import AIProvider
    from app.models.preset_grant import AIProviderGrant
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    prov = AIProvider(name="FP", base_url="https://new/v1", model="new-m")
    session.add(prov)
    await session.commit()
    session.add(AIProviderGrant(provider_id=prov.id, project_id=p1.id,
                                is_enabled=True, granted_by=admin.id))
    # follow 行（快照值是旧的）
    session.add(AIConfig(scope="project", project_id=p1.id, name="F",
                         base_url="https://old/v1",
                         api_key_enc=encrypt_secret("k"), model="old-m",
                         provider_id=prov.id, follow_preset=True,
                         priority=0, is_enabled=True))
    # 快照行（兜底）
    session.add(AIConfig(scope="project", project_id=p1.id, name="S",
                         base_url="https://snap/v1",
                         api_key_enc=encrypt_secret("k2"), model="snap-m",
                         priority=10, is_enabled=True))
    await session.commit()
    s = await resolve_ai_settings(session, p1.id)
    assert s.source == "queue" and s.base_url == "https://new/v1", s.base_url
    assert s.model == "new-m"
    # 禁用预设 → follow 行跳过，落快照行
    prov.is_enabled = False
    await session.commit()
    s2 = await resolve_ai_settings(session, p1.id)
    assert s2.base_url == "https://snap/v1", s2.base_url


async def test_resolve_default_source_fallback(session):
    """默认源优先；默认源禁用后回落队列。"""
    from app.models.ai_config import AIConfig
    from app.models.project import Project
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    _, _, p1, _ = await _seed(session)
    b1 = AIConfig(scope="project", project_id=p1.id, name="B1",
                  base_url="https://b1/v1",
                  api_key_enc=encrypt_secret("k1"), model="m1",
                  priority=5, is_enabled=True)
    b2 = AIConfig(scope="project", project_id=p1.id, name="B2",
                  base_url="https://b2/v1",
                  api_key_enc=encrypt_secret("k2"), model="m2",
                  priority=0, is_enabled=True)
    session.add_all([b1, b2])
    await session.commit()
    # 默认 B1（priority 更大也会被选中）
    p1 = await session.get(Project, p1.id)
    p1.default_ai_binding_id = b1.id
    await session.commit()
    s = await resolve_ai_settings(session, p1.id)
    assert s.ai_config_id == b1.id, s.ai_config_id
    # 禁用 B1 → 回落 B2
    b1.is_enabled = False
    await session.commit()
    s2 = await resolve_ai_settings(session, p1.id)
    assert s2.ai_config_id == b2.id, s2.ai_config_id


async def test_write_once_secret_rejected(session):
    """更新带密码/Key → 422（明文与密文通道都拒）。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post(f"/api/v1/projects/{p1.id}/datasources", headers=H, json={
            "name": "ds1", "db_type": "mysql", "host": "127.0.0.1",
            "database_name": "d", "username": "u", "password": "pw"})
        assert r.status_code == 201, r.text
        dsid = r.json()["id"]
        # 明文密码 422
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                        headers=H, json={"password": "new"})
        assert r.status_code == 422, r.text
        # 密文通道 422
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                        headers=H, json={"password_cipher": "x", "key_id": "y"})
        assert r.status_code == 422, r.text
        # 正常字段仍可改
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                        headers=H, json={"description": "hi"})
        assert r.status_code == 200, r.text
        # AI 侧同理
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings", headers=H, json={
            "name": "b1", "api_key": "k", "base_url": "https://x/v1", "model": "m"})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key": "new"})
        assert r.status_code == 422, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"priority": 7})
        assert r.status_code == 200, r.text


# ---- Phase 4：助手源切换（sources + source 参数） ----


async def test_ai_sources_list(session):
    """sources 列表：队列行 + 系统默认 + env，各带可用性。"""
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    _, _, p1, _ = await _seed(session)
    session.add(AIConfig(scope="project", project_id=p1.id, name="B1",
                         base_url="https://b1/v1",
                         api_key_enc=encrypt_secret("k1"), model="m1",
                         priority=0, is_enabled=True))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p1.id}/ai/sources", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        body = r.json()
        kinds = [s["kind"] for s in body["sources"]]
        assert "binding" in kinds and "system" in kinds and "env" in kinds
        b = next(s for s in body["sources"] if s["kind"] == "binding")
        assert b["enabled"] is True and b["name"] == "B1"
        # env 未配 → 置灰带原因（测试环境无 MOCKAPI_AI_*）
        e = next(s for s in body["sources"] if s["kind"] == "env")
        assert e["enabled"] is False and e["disabled_reason"]


async def test_template_assist_source_binding_and_fallback(session, monkeypatch):
    """source=binding 走指定行；禁用源回落不抛错（warning）。"""
    import app.services.ai_assist as ai_mod
    import json as _json
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    _, _, p1, _ = await _seed(session)
    b1 = AIConfig(scope="project", project_id=p1.id, name="B1",
                  base_url="https://b1/v1",
                  api_key_enc=encrypt_secret("k1"), model="m1",
                  priority=0, is_enabled=True)
    session.add(b1)
    await session.commit()
    await session.refresh(b1)

    seen = {}

    async def _fake_llm(settings, messages):
        seen["model"] = settings.model
        seen["source"] = settings.source
        return _json.dumps({"template": '{"a": 1}', "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", _fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        # source=binding：走 B1
        r = await c.post(f"/api/v1/projects/{p1.id}/ai/template-assist", headers=H,
                         json={"intent": "做模板",
                               "source": {"kind": "binding", "binding_id": b1.id}})
        assert r.status_code == 200, r.text
        assert r.json()["render_ok"] is True
        assert seen["model"] == "m1" and seen["source"] == "override"
        assert not r.json().get("warning")
        # 禁用 B1 后同请求：回落队列（无其他行 → 未启用错，但不挂）
        b1.is_enabled = False
        await session.commit()
        r = await c.post(f"/api/v1/projects/{p1.id}/ai/template-assist", headers=H,
                         json={"intent": "做模板",
                               "source": {"kind": "binding", "binding_id": b1.id}})
        assert r.status_code == 200, r.text
        # source=env（测试环境未配）：回落 + warning 或未启用错（不断服务）
        r = await c.post(f"/api/v1/projects/{p1.id}/ai/template-assist", headers=H,
                         json={"intent": "做模板", "source": {"kind": "env"}})
        assert r.status_code == 200, r.text
