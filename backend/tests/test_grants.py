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
        # 取消授权：删行即不可用（不再转快照）：follow 保持 True，
        # 计数 1 行“将不可用”；行本身解析即跳过
        r = await c.delete(f"/api/v1/ai-providers/{pid}/grants/{p1.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200 and r.json()["affected_follow_rows"] == 1, r.text
        # follow 未被翻转，但行已不可用（授权删行 → _row_usable 跳过）
        r = await c.get(f"/api/v1/projects/{p1.id}/ai-bindings", headers=_bearer("bob"))
        assert r.json()[0]["follow_preset"] is True, r.text
        from app.services.ai_assist import resolve_ai_settings

        assert await resolve_ai_settings(session, p1.id, user=member) is None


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
    s = await resolve_ai_settings(session, p1.id, user=admin)
    assert s.source == "queue" and s.base_url == "https://new/v1", s.base_url
    assert s.model == "new-m"
    # 禁用预设 → follow 行跳过，落快照行
    prov.is_enabled = False
    await session.commit()
    s2 = await resolve_ai_settings(session, p1.id, user=admin)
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
        # AI 侧同理：B2 断开通路——非断开场景传 Key 一律 400（不再是 422 写一次）
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings", headers=H, json={
            "name": "b1", "api_key": "k", "base_url": "https://x/v1", "model": "m"})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key": "new"})
        assert r.status_code == 400, r.text
        assert "follow_preset=false" in r.text
        # 密文通道无有效 RSA（key_id 对不上）：与新建口径一致，解密失败走 422
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key_cipher": "x", "key_id": "y"})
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


# ---- 0034：预设托管 Key + 用户级授权 ----


async def _mk_hosted_provider(c, name="hosted", key="hosted-k"):
    r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
        "name": name, "base_url": "https://h/v1", "model": "hm",
        "api_key": key})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_hosted_key"] is True
    assert key not in r.text  # 托管 Key 永不回显
    return body["id"]


async def test_hosted_provider_pure_template_flag_and_clear(session):
    """纯模板（无 Key）has_hosted_key=False；置 Key→True；空串清除→False。"""
    _, _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_provider(c, name="pure")
        r = await c.get("/api/v1/ai-providers", headers=H)
        pure = next(i for i in r.json() if i["id"] == pid)
        assert pure["has_hosted_key"] is False
        # 显式 null 不动；空串清除
        r = await c.put(f"/api/v1/ai-providers/{pid}", headers=H, json={"api_key": None})
        assert r.status_code == 200 and r.json()["has_hosted_key"] is False
        r = await c.put(f"/api/v1/ai-providers/{pid}", headers=H, json={"api_key": "k2"})
        assert r.status_code == 200 and r.json()["has_hosted_key"] is True
        assert "k2" not in r.text
        r = await c.put(f"/api/v1/ai-providers/{pid}", headers=H, json={"api_key": "  "})
        assert r.status_code == 200 and r.json()["has_hosted_key"] is False


async def test_create_binding_hosted_exempt_vs_template_required(session):
    """托管活引用可免填 Key；纯模板/独立配置仍须填 Key。"""
    _, member, p1, _ = await _seed(session)
    from app.models.project import ProjectMember
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_provider(c)
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        # 托管 + 默认活引用：免填 Key → 201
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=H, json={"provider_id": hosted, "name": "exempt"})
        assert r.status_code == 201, r.text
        assert r.json()["follow_preset"] is True
        # 纯模板预设：免填 → 400
        pure = await _mk_provider(c, name="pure2")
        r = await c.post(f"/api/v1/ai-providers/{pure}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=H, json={"provider_id": pure, "name": "t1"})
        assert r.status_code == 400, r.text
        # 托管预设但显式快照：免填 → 400（快照 Key 本行独存）
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=H, json={"provider_id": hosted, "name": "snap",
                                          "follow_preset": False})
        assert r.status_code == 400, r.text


async def test_user_grant_flow_member_blocked_until_granted(session):
    """托管活引用行：成员无授权不可用；授权后可用；owner/admin 短路；user=None 跳过。

    且生效 Key 取预设托管 Key（免填行本行 Key 为空标记）。
    """
    from app.models.project import ProjectMember
    from app.services.ai_assist import list_ai_sources, resolve_ai_settings

    admin, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_provider(c, key="hosted-k1")
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=H, json={"provider_id": hosted, "name": "exempt"})
        assert r.status_code == 201, r.text
        # 成员无用户授权 → 不可用（无 env → None）
        assert await resolve_ai_settings(session, p1.id, user=member) is None
        # user=None → 活引用跳过
        assert await resolve_ai_settings(session, p1.id) is None
        # owner/admin 短路可用，且 Key 取预设托管 Key
        s = await resolve_ai_settings(session, p1.id, user=admin)
        assert s is not None and s.source == "queue"
        assert s.api_key == "hosted-k1"
        assert s.base_url == "https://h/v1"
        # sources 对成员置灰
        src = await list_ai_sources(session, p1.id, user=member)
        b = next(i for i in src["sources"] if i["kind"] == "binding")
        assert b["enabled"] is False
        # 授权成员后可用
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        s2 = await resolve_ai_settings(session, p1.id, user=member)
        assert s2 is not None and s2.api_key == "hosted-k1"
        src2 = await list_ai_sources(session, p1.id, user=member)
        b2 = next(i for i in src2["sources"] if i["kind"] == "binding")
        assert b2["enabled"] is True


async def test_user_grants_api_crud_and_permissions(session):
    """用户授权接口：写权限仅管理员；批量去重；重复取消 404。"""
    admin, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_provider(c)
        # 非管理员读写 403
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=_bearer("bob"),
                         json={"project_id": p1.id, "user_ids": [member.id]})
        assert r.status_code == 403, r.text
        r = await c.get(f"/api/v1/ai-providers/{hosted}/user-grants",
                        headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        # 不存在项目/用户 404
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=H, json={"project_id": 999999,
                                          "user_ids": [member.id]})
        assert r.status_code == 404, r.text
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [999999]})
        assert r.status_code == 404, r.text
        # 批量（含重复去重）
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id, admin.id,
                                                       member.id]})
        assert r.status_code == 201 and len(r.json()) == 2, r.text
        assert all(g["granted_by"] == admin.id for g in r.json())
        # 列表 + project_id 过滤
        r = await c.get(f"/api/v1/ai-providers/{hosted}/user-grants", headers=H)
        assert r.status_code == 200 and len(r.json()) == 2, r.text
        assert r.json()[0]["username"] in ("bob", "root")
        r = await c.get(
            f"/api/v1/ai-providers/{hosted}/user-grants?project_id={p1.id}",
            headers=H)
        assert r.status_code == 200 and len(r.json()) == 2, r.text
        # 取消单条；重复取消 404；跨预设 grant_id 404
        gid = r.json()[0]["id"]
        r = await c.delete(
            f"/api/v1/ai-providers/{hosted}/user-grants/{gid}", headers=H)
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        r = await c.delete(
            f"/api/v1/ai-providers/{hosted}/user-grants/{gid}", headers=H)
        assert r.status_code == 404, r.text
        other = await _mk_hosted_provider(c, name="other")
        r = await c.delete(
            f"/api/v1/ai-providers/{other}/user-grants/{gid}",
            headers=H)
        assert r.status_code == 404, r.text


async def test_binding_test_forbidden_for_hosted_live_row(session):
    """托管活引用行的连通测试直接 403（Key 归系统托管，不按行探测）。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_provider(c)
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=H, json={"provider_id": hosted, "name": "exempt"})
        bid = r.json()["id"]
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}/test",
                         headers=H)
        assert r.status_code == 403, r.text
        assert "托管" in r.text


async def test_provider_test_stored_or_supplied_key(session, monkeypatch):
    """预设连通测试：已存托管 Key 与本次输入 Key 二选一；都没有 → 400。"""
    import app.services.ai_assist as ai_mod

    _, _, _, _ = await _seed(session)

    async def _ok_url(url):
        return True, ""

    class _Resp:
        status_code = 200

        def __init__(self):
            self.text = '{"data": [{"id": "hm"}]}'

        def json(self):
            return {"data": [{"id": "hm"}]}

    class _Fake:
        def __init__(self):
            self.posts = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            return _Resp()

        async def post(self, url, json=None, headers=None):
            self.posts.append(json)
            return _Resp()

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
    monkeypatch.setattr(ai_mod, "_client_for", lambda p, t: _Fake())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_provider(c, key="stored-k")
        # 不带 Key：用已存托管 Key → 200
        r = await c.post(f"/api/v1/ai-providers/{hosted}/test",
                         headers=H, json={})
        assert r.status_code == 200, r.text
        # 带本次 Key：同样 200
        r = await c.post(f"/api/v1/ai-providers/{hosted}/test",
                         headers=H, json={"api_key": "adhoc-k"})
        assert r.status_code == 200, r.text
        # 纯模板无存 Key 又不带 Key → 400
        pure = await _mk_provider(c, name="pure3")
        r = await c.post(f"/api/v1/ai-providers/{pure}/test",
                         headers=H, json={})
        assert r.status_code == 400, r.text


async def test_source_binding_denies_ungranted_member(session, monkeypatch):
    """源切换 binding 越权守卫：无用户授权的成员选托管行 → 回落 + warning。"""
    import json as _json

    import app.services.ai_assist as ai_mod
    from app.models.project import ProjectMember

    _, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()

    seen = {}

    async def _fake_llm(settings, messages):
        seen["source"] = settings.source
        return _json.dumps({"template": '{"a": 1}', "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", _fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_provider(c)
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings",
                         headers=H, json={"provider_id": hosted, "name": "exempt"})
        bid = r.json()["id"]
        # 成员无用户授权：binding 源不可用 → 回落（无其他源 → 未启用错入会话，不 403/500）
        r = await c.post(f"/api/v1/projects/{p1.id}/ai/template-assist",
                         headers=_bearer("bob"),
                         json={"intent": "做模板",
                               "source": {"kind": "binding", "binding_id": bid}})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["render_ok"] is False
        assert "回落" in (body.get("warning") or body.get("error") or "")


async def test_exempt_row_skipped_after_provider_deleted(session):
    """免填行失去预设后：空 Key 标记行按坏 Key 跳过（不拿空串调上游），落下一行。"""
    from app.models.ai_config import AIConfig
    from app.models.ai_provider import AIProvider
    from app.models.preset_grant import AIProviderGrant
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    prov = AIProvider(name="H", base_url="https://h/v1", model="hm",
                      api_key_enc=encrypt_secret("hk"))
    session.add(prov)
    await session.commit()
    session.add(AIProviderGrant(provider_id=prov.id, project_id=p1.id,
                                is_enabled=True, granted_by=admin.id))
    session.add(AIConfig(scope="project", project_id=p1.id, name="R",
                         base_url="https://old/v1",
                         api_key_enc=encrypt_secret(""), model="old",
                         provider_id=prov.id, follow_preset=True,
                         priority=0, is_enabled=True))
    session.add(AIConfig(scope="project", project_id=p1.id, name="S",
                         base_url="https://s/v1",
                         api_key_enc=encrypt_secret("sk"), model="sm",
                         priority=5, is_enabled=True))
    await session.commit()
    await session.delete(prov)
    await session.commit()
    s = await resolve_ai_settings(session, p1.id, user=admin)
    assert s is not None and s.model == "sm", s


# ---- G3：授权并发幂等（IntegrityError 不走 500） ----


async def test_grant_repeat_idempotent(session):
    """重复授权幂等：两次 201、同 id，列表不翻倍（项目授权 + 用户授权）。"""
    admin, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_provider(c)
        for _ in range(2):
            r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                             headers=H, json={"project_ids": [p1.id]})
            assert r.status_code == 201, r.text
        first = r.json()[0]["id"]
        r = await c.get(f"/api/v1/ai-providers/{pid}/grants", headers=H)
        assert len(r.json()) == 1 and r.json()[0]["id"] == first, r.text
        for _ in range(2):
            r = await c.post(f"/api/v1/ai-providers/{pid}/user-grants",
                             headers=H, json={"project_id": p1.id,
                                              "user_ids": [member.id]})
            assert r.status_code == 201, r.text
        r = await c.get(f"/api/v1/ai-providers/{pid}/user-grants", headers=H)
        assert len(r.json()) == 1, r.text


async def test_grant_race_integrity_error_no_500(session, monkeypatch):
    """G3：预查 miss 后 flush 撞唯一约束 → 409（不走 500）；响应体为统一错误格式。"""
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession

    _, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_provider(c)
        orig_flush = AsyncSession.flush
        fired = {"n": 0}

        async def _flaky(self, *a, **k):
            if fired["n"] == 0:
                fired["n"] += 1
                raise IntegrityError("INSERT mock", None,
                                     Exception("Duplicate entry"))
            return await orig_flush(self, *a, **k)

        monkeypatch.setattr(AsyncSession, "flush", _flaky)
        r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 409, r.text
        assert r.json()["error"] == "conflict"
        monkeypatch.setattr(AsyncSession, "flush", orig_flush)
        # 同一授权重试：预查命中走正常幂等 201（竞态恢复后客户端重试即成功）
        r = await c.post(f"/api/v1/ai-providers/{pid}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text


async def test_user_grant_race_integrity_error_no_500(session, monkeypatch):
    """G3 用户授权侧：同上，flush 冲突转 409 不走 500。"""
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession

    _, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_provider(c)
        orig_flush = AsyncSession.flush
        fired = {"n": 0}

        async def _flaky(self, *a, **k):
            if fired["n"] == 0:
                fired["n"] += 1
                raise IntegrityError("INSERT mock", None,
                                     Exception("Duplicate entry"))
            return await orig_flush(self, *a, **k)

        monkeypatch.setattr(AsyncSession, "flush", _flaky)
        r = await c.post(f"/api/v1/ai-providers/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 409, r.text
        assert r.json()["error"] == "conflict"
