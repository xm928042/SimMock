"""授权模型测试（拍平后）：系统配置授权 CRUD + 统一列表 + 解析顺序 + 用户授权。"""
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


async def _mk_system(c, name="sys"):
    r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
        "name": name, "base_url": "https://x/v1", "model": "m"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_ai_grants_crud_and_permissions(session):
    _, _, p1, p2 = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        pid = await _mk_system(c)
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
        assert all(g["provider_id"] == pid for g in r.json())  # 响应键名保持兼容
        # 列表
        r = await c.get(f"/api/v1/ai-providers/{pid}/grants", headers=_bearer("root"))
        assert r.status_code == 200 and len(r.json()) == 2, r.text
        # 授权不存在的系统配置 404
        r = await c.post("/api/v1/ai-providers/999999/grants",
                         headers=_bearer("root"), json={"project_ids": [p1.id]})
        assert r.status_code == 404, r.text
        # 取消 p2 授权：真实计数（1 个项目授权行，无用户授权、无默认指针）
        r = await c.delete(f"/api/v1/ai-providers/{pid}/grants/{p2.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        assert r.json()["revoked_projects"] == 1, r.text
        assert r.json()["revoked_user_grants"] == 0, r.text
        assert r.json()["cleared_defaults"] == 0, r.text
        # 重复取消 404
        r = await c.delete(f"/api/v1/ai-providers/{pid}/grants/{p2.id}",
                           headers=_bearer("root"))
        assert r.status_code == 404, r.text


async def test_revoke_returns_real_counts(session):
    """revoke 真实计数：连带删除的用户授权行与默认指针如实计算。"""
    _, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post("/api/v1/ai-providers", headers=H, json={
            "name": "hosted-rc", "base_url": "https://h/v1", "model": "hm",
            "api_key": "hk"})
        assert r.status_code == 201, r.text
        hosted = r.json()["id"]
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        # 挂 1 条用户授权 + 默认指针指向系统行
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_ai_binding_id": hosted})
        assert r.status_code == 200, r.text
        r = await c.delete(
            f"/api/v1/ai-providers/{hosted}/grants/{p1.id}", headers=H)
        assert r.status_code == 200, r.text
        assert r.json() == {"revoked": True, "revoked_projects": 1,
                            "revoked_user_grants": 1, "cleared_defaults": 1}, r.text
        # 副作用如实发生：默认指针已清、用户授权已清、统一列表消失
        r = await c.get(f"/api/v1/projects/{p1.id}", headers=H)
        assert r.json()["default_ai_binding_id"] is None, r.text
        r = await c.get(f"/api/v1/ai-providers/{hosted}/user-grants?"
                        f"project_id={p1.id}", headers=H)
        assert r.json() == [], r.text


async def test_grant_means_listed_and_revoke_means_gone(session):
    """授权即用：授权后统一列表出现 origin=system；取消后消失；解析回落。"""
    from app.models.project import ProjectMember
    from app.services.ai_assist import resolve_ai_settings

    admin, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post("/api/v1/ai-providers", headers=H, json={
            "name": "hosted", "base_url": "https://h/v1", "model": "hm",
            "api_key": "hosted-k"})
        assert r.status_code == 201, r.text
        sys_id = r.json()["id"]
        # 未授权：统一列表无系统行
        r = await c.get(f"/api/v1/projects/{p1.id}/ai-bindings",
                        headers=_bearer("bob"))
        assert all(b["origin"] == "project" for b in r.json()), r.text
        # 授权后：出现系统行（只读展示，Key 不回显）
        r = await c.post(f"/api/v1/ai-providers/{sys_id}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.get(f"/api/v1/projects/{p1.id}/ai-bindings",
                        headers=_bearer("bob"))
        sys_rows = [b for b in r.json() if b["origin"] == "system"]
        assert len(sys_rows) == 1 and sys_rows[0]["id"] == sys_id, r.text
        assert "hosted-k" not in r.text
        # 成员无用户授权 → 不可用（owner 短路可用）
        assert await resolve_ai_settings(session, p1.id, user=member) is None
        s = await resolve_ai_settings(session, p1.id, user=admin)
        assert s is not None and s.api_key == "hosted-k"
        # 取消授权：列表消失，解析 None
        r = await c.delete(f"/api/v1/ai-providers/{sys_id}/grants/{p1.id}",
                           headers=H)
        assert r.status_code == 200, r.text
        r = await c.get(f"/api/v1/projects/{p1.id}/ai-bindings",
                        headers=_bearer("bob"))
        assert all(b["id"] != sys_id for b in r.json()), r.text
        assert await resolve_ai_settings(session, p1.id, user=admin) is None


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
        H = _bearer("root")
        # 不存在的 binding 400
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_ai_binding_id": 999999})
        assert r.status_code == 400, r.text
        # 不存在的数据源 400
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_datasource_id": 999999})
        assert r.status_code == 400, r.text
        # 未授权系统行 → 400
        sys_id = await _mk_system(c, name="sysdef")
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_ai_binding_id": sys_id})
        assert r.status_code == 400, r.text
        # 无 Key 纯模板系统行（已授权）→ 400（不可解析）
        r = await c.post(f"/api/v1/ai-providers/{sys_id}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_ai_binding_id": sys_id})
        assert r.status_code == 400 and "Key" in r.text, r.text
        # 托管系统行（已授权）→ 200，可指系统行
        r = await c.post("/api/v1/ai-providers", headers=H, json={
            "name": "syshost", "base_url": "https://h/v1", "model": "hm",
            "api_key": "hk"})
        hosted = r.json()["id"]
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_ai_binding_id": hosted})
        assert r.status_code == 200, r.text
        assert r.json()["default_ai_binding_id"] == hosted
        # 本项目行 → 200
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings", headers=H, json={
            "name": "own", "base_url": "https://o/v1",
            "api_key": "ok", "model": "om"})
        own = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=H, json={
            "default_ai_binding_id": own})
        assert r.status_code == 200, r.text
        # 非 owner（member）改默认源：update_project 走 require_owner → 403
        r = await c.put(f"/api/v1/projects/{p1.id}", headers=_bearer("bob"), json={
            "default_ai_binding_id": None})
        assert r.status_code == 403, r.text


# ---- 拍平：解析顺序（默认 > 本项目行 > 被授系统行 > env） ----


async def test_resolve_project_beats_system(session):
    """本项目行优先于被授系统行；坏 Key 顺延。"""
    from app.models.ai_config import AIConfig
    from app.models.preset_grant import AIConfigGrant
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    sys_row = AIConfig(scope="system", name="SYS", base_url="https://sys/v1",
                       api_key_enc=encrypt_secret("sys-k"), model="sys-m",
                       priority=0, is_enabled=True)
    session.add(sys_row)
    await session.commit()
    session.add(AIConfigGrant(system_config_id=sys_row.id, project_id=p1.id,
                              is_enabled=True, granted_by=admin.id))
    session.add(AIConfig(scope="project", project_id=p1.id, name="OWN",
                         base_url="https://own/v1",
                         api_key_enc=encrypt_secret("own-k"), model="own-m",
                         priority=10, is_enabled=True))
    await session.commit()
    s = await resolve_ai_settings(session, p1.id, user=admin)
    assert s.source == "queue" and s.model == "own-m", s.model
    assert s.api_key == "own-k"


async def test_resolve_granted_system_when_no_project_rows(session):
    """无本项目行时落到被授系统行；系统禁用/授权暂停则跳过回落 env。"""
    from app.models.ai_config import AIConfig
    from app.models.preset_grant import AIConfigGrant
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    sys_row = AIConfig(scope="system", name="SYS", base_url="https://sys/v1",
                       api_key_enc=encrypt_secret("sys-k"), model="sys-m",
                       priority=0, is_enabled=True)
    session.add(sys_row)
    await session.commit()
    session.add(AIConfigGrant(system_config_id=sys_row.id, project_id=p1.id,
                              is_enabled=True, granted_by=admin.id))
    await session.commit()
    s = await resolve_ai_settings(session, p1.id, user=admin)
    assert s.source == "queue" and s.base_url == "https://sys/v1", s.base_url
    assert s.model == "sys-m" and s.api_key == "sys-k"
    # 系统行禁用 → 跳过（ai_env 无时返回 None；此处直接断言跳过该行）
    sys_row.is_enabled = False
    await session.commit()
    s2 = await resolve_ai_settings(session, p1.id, user=admin)
    assert s2 is None or s2.ai_config_id != sys_row.id


async def test_resolve_default_source_fallback(session):
    """默认源优先（可指系统行）；默认源禁用后回落队列。"""
    from app.models.ai_config import AIConfig
    from app.models.project import Project
    from app.models.preset_grant import AIConfigGrant
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    sys_row = AIConfig(scope="system", name="SYS", base_url="https://sys/v1",
                       api_key_enc=encrypt_secret("sys-k"), model="sys-m",
                       priority=0, is_enabled=True)
    session.add(sys_row)
    await session.commit()
    session.add(AIConfigGrant(system_config_id=sys_row.id, project_id=p1.id,
                              is_enabled=True, granted_by=admin.id))
    b2 = AIConfig(scope="project", project_id=p1.id, name="B2",
                  base_url="https://b2/v1",
                  api_key_enc=encrypt_secret("k2"), model="m2",
                  priority=0, is_enabled=True)
    session.add(b2)
    await session.commit()
    # 默认指向系统行
    p1 = await session.get(Project, p1.id)
    p1.default_ai_binding_id = sys_row.id
    await session.commit()
    s = await resolve_ai_settings(session, p1.id, user=admin)
    assert s.ai_config_id == sys_row.id, s.ai_config_id
    # 禁用系统行 → 回落本项目行
    sys_row.is_enabled = False
    await session.commit()
    s2 = await resolve_ai_settings(session, p1.id, user=admin)
    assert s2.ai_config_id == b2.id, s2.ai_config_id


async def test_write_once_secret_rejected(session):
    """更新带 Key → 400（明文与密文通道都拒）；数据源写一次仍 422。"""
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
        # AI 侧：更新传 Key 一律 400（轮换请复制新建）
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings", headers=H, json={
            "name": "b1", "api_key": "k", "base_url": "https://x/v1", "model": "m"})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key": "new"})
        assert r.status_code == 400, r.text
        # 密文通道无有效 RSA（key_id 对不上）：与新建口径一致，解密失败走 422
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"api_key_cipher": "x", "key_id": "y"})
        assert r.status_code == 422, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}/ai-bindings/{bid}",
                        headers=H, json={"priority": 7})
        assert r.status_code == 200, r.text


# ---- 助手源切换（sources + source 参数） ----


async def test_ai_sources_list(session):
    """sources 列表：本项目行 + 被授系统行 + env，各带可用性与 origin。"""
    from app.models.ai_config import AIConfig
    from app.models.preset_grant import AIConfigGrant
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    session.add(AIConfig(scope="project", project_id=p1.id, name="B1",
                         base_url="https://b1/v1",
                         api_key_enc=encrypt_secret("k1"), model="m1",
                         priority=0, is_enabled=True))
    sys_row = AIConfig(scope="system", name="SYS", base_url="https://sys/v1",
                       api_key_enc=encrypt_secret("sys-k"), model="sys-m",
                       priority=0, is_enabled=True)
    session.add(sys_row)
    await session.commit()
    session.add(AIConfigGrant(system_config_id=sys_row.id, project_id=p1.id,
                              is_enabled=True, granted_by=admin.id))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p1.id}/ai/sources", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        body = r.json()
        kinds = [s["kind"] for s in body["sources"]]
        assert "binding" in kinds and "env" in kinds
        # 「系统默认」层（ai_default_provider_id）已删除：正向断言删掉
        # "system" in kinds 只是"不再提及"，钉不住"别把它加回来"，故反转断言。
        assert "system" not in kinds, kinds
        bindings = [s for s in body["sources"] if s["kind"] == "binding"]
        assert {b["origin"] for b in bindings} == {"project", "system"}
        b = next(s for s in bindings if s["origin"] == "project")
        assert b["enabled"] is True and b["name"] == "B1"
        # env 未配 → 置灰带原因（测试环境无 MOCKAPI_AI_*）
        e = next(s for s in body["sources"] if s["kind"] == "env")
        assert e["enabled"] is False and e["disabled_reason"]


async def test_template_assist_source_binding_and_fallback(session, monkeypatch):
    """source=binding 走指定行（含系统行）；禁用源回落不抛错（warning）。"""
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


# ---- 拍平：系统托管 Key + 用户级授权 ----


async def _mk_hosted_system(c, name="hosted", key="hosted-k"):
    r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
        "name": name, "base_url": "https://h/v1", "model": "hm",
        "api_key": key})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_hosted_key"] is True
    assert key not in r.text  # 托管 Key 永不回显
    return body["id"]


async def test_hosted_system_pure_template_flag_and_clear(session):
    """纯模板（无 Key）has_hosted_key=False；置 Key→True；空串清除→False。"""
    _, _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_system(c, name="pure")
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


async def test_user_grant_flow_member_blocked_until_granted(session):
    """托管系统行：成员无授权不可用；授权后可用；owner/admin 短路；user=None 跳过。"""
    from app.models.project import ProjectMember
    from app.services.ai_assist import list_ai_sources, resolve_ai_settings

    admin, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_system(c, key="hosted-k1")
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        # 成员无用户授权 → 不可用（无 env → None）
        assert await resolve_ai_settings(session, p1.id, user=member) is None
        # user=None → 托管行跳过（fail-closed）
        assert await resolve_ai_settings(session, p1.id) is None
        # owner/admin 短路可用，且 Key 取系统行托管 Key
        s = await resolve_ai_settings(session, p1.id, user=admin)
        assert s is not None and s.source == "queue"
        assert s.api_key == "hosted-k1"
        assert s.base_url == "https://h/v1"
        # sources 对成员置灰
        src = await list_ai_sources(session, p1.id, user=member)
        b = next(i for i in src["sources"]
                 if i["kind"] == "binding" and i["origin"] == "system")
        assert b["enabled"] is False
        # 授权成员后可用
        r = await c.post(f"/api/v1/ai-providers/{hosted}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        s2 = await resolve_ai_settings(session, p1.id, user=member)
        assert s2 is not None and s2.api_key == "hosted-k1"
        src2 = await list_ai_sources(session, p1.id, user=member)
        b2 = next(i for i in src2["sources"]
                  if i["kind"] == "binding" and i["origin"] == "system")
        assert b2["enabled"] is True


async def test_user_grants_api_crud_and_permissions(session):
    """用户授权接口：写权限仅管理员；批量去重；重复取消 404。"""
    admin, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_system(c)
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
        # 取消单条；重复取消 404；跨系统配置 grant_id 404
        gid = r.json()[0]["id"]
        r = await c.delete(
            f"/api/v1/ai-providers/{hosted}/user-grants/{gid}", headers=H)
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        r = await c.delete(
            f"/api/v1/ai-providers/{hosted}/user-grants/{gid}", headers=H)
        assert r.status_code == 404, r.text
        other = await _mk_hosted_system(c, name="other")
        r = await c.delete(
            f"/api/v1/ai-providers/{other}/user-grants/{gid}",
            headers=H)
        assert r.status_code == 404, r.text


async def test_system_row_test_forbidden(session):
    """被授系统行的项目侧连通测试直接 403（Key 归系统托管，不按行探测）。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_system(c)
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/ai-bindings/{hosted}/test",
                         headers=H)
        assert r.status_code == 403, r.text
        assert "托管" in r.text


async def test_provider_test_stored_or_supplied_key(session, monkeypatch):
    """系统配置连通测试：已存托管 Key 与本次输入 Key 二选一；都没有 → 400。"""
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
    async def _fake_pinned_get(client, url, **kwargs):
        return await client.get(url, **kwargs)
    monkeypatch.setattr(ai_mod, "_pinned_get", _fake_pinned_get)
    # auto 模式在 /models 通过后还会补一次最小对话探测（POST）；
    # 本用例只验 Key 二选一，钉 IP 交给 _pinned_get 的同类桩即可。
    async def _fake_pinned_post(client, url, **kwargs):
        return await client.post(url, **kwargs)
    monkeypatch.setattr(ai_mod, "_pinned_post", _fake_pinned_post)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        hosted = await _mk_hosted_system(c, key="stored-k")
        # 不带 Key：用已存托管 Key → 200
        r = await c.post(f"/api/v1/ai-providers/{hosted}/test",
                         headers=H, json={})
        assert r.status_code == 200, r.text
        # 带本次 Key：同样 200
        r = await c.post(f"/api/v1/ai-providers/{hosted}/test",
                         headers=H, json={"api_key": "adhoc-k"})
        assert r.status_code == 200, r.text
        # 纯模板无存 Key 又不带 Key → 400
        pure = await _mk_system(c, name="pure3")
        r = await c.post(f"/api/v1/ai-providers/{pure}/test",
                         headers=H, json={})
        assert r.status_code == 400, r.text


async def test_source_binding_denies_ungranted_member(session, monkeypatch):
    """源切换 binding 越权守卫：无用户授权的成员选托管系统行 → 回落 + warning。"""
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
        hosted = await _mk_hosted_system(c)
        r = await c.post(f"/api/v1/ai-providers/{hosted}/grants",
                         headers=H, json={"project_ids": [p1.id]})
        assert r.status_code == 201, r.text
        # 成员无用户授权：binding 源不可用 → 回落（无其他源 → 未启用错入会话，不 403/500）
        r = await c.post(f"/api/v1/projects/{p1.id}/ai/template-assist",
                         headers=_bearer("bob"),
                         json={"intent": "做模板",
                               "source": {"kind": "binding",
                                          "binding_id": hosted}})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["render_ok"] is False
        assert "回落" in (body.get("warning") or body.get("error") or "")


async def test_system_row_skipped_after_deleted(session):
    """系统配置删除后：解析落到本项目行（授权行同步清，无悬空）。"""
    from app.models.ai_config import AIConfig
    from app.models.preset_grant import AIConfigGrant
    from app.services.ai_assist import resolve_ai_settings
    from app.services.secret_box import encrypt_secret

    admin, _, p1, _ = await _seed(session)
    sys_row = AIConfig(scope="system", name="SYS", base_url="https://sys/v1",
                       api_key_enc=encrypt_secret("sys-k"), model="sys-m",
                       priority=0, is_enabled=True)
    session.add(sys_row)
    await session.commit()
    session.add(AIConfigGrant(system_config_id=sys_row.id, project_id=p1.id,
                              is_enabled=True, granted_by=admin.id))
    session.add(AIConfig(scope="project", project_id=p1.id, name="S",
                         base_url="https://s/v1",
                         api_key_enc=encrypt_secret("sk"), model="sm",
                         priority=5, is_enabled=True))
    await session.commit()
    # 默认指针指向系统行 → 系统行命中
    from app.models.project import Project as _P
    proj = await session.get(_P, p1.id)
    proj.default_ai_binding_id = sys_row.id
    await session.commit()
    s = await resolve_ai_settings(session, p1.id, user=admin)
    assert s is not None and s.model == "sys-m", s
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.delete(f"/api/v1/ai-providers/{sys_row.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200, r.text
    s2 = await resolve_ai_settings(session, p1.id, user=admin)
    assert s2 is not None and s2.model == "sm", s2


# ---- G3：授权并发幂等（IntegrityError 不走 500） ----


async def test_grant_repeat_idempotent(session):
    """重复授权幂等：两次 201、同 id，列表不翻倍（项目授权 + 用户授权）。"""
    admin, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_system(c)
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
        pid = await _mk_system(c)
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
        pid = await _mk_system(c)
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


# ---- 任务 4：数据源三级授权 + 活读 + 只读收紧 + 变量掩码（TDD 先写失败测试） ----


async def _mk_ds_preset(c, H, name="dsp4", db_type="sqlite",
                        database_name=":memory:"):
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": name, "db_type": db_type, "host": "127.0.0.1",
        "database_name": database_name, "username": "-"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _grant_ds_project(c, H, preset_id, project_id):
    r = await c.post(f"/api/v1/datasource-presets/{preset_id}/grants",
                     headers=H, json={"project_ids": [project_id]})
    assert r.status_code == 201, r.text


async def _mk_follow_ds_and_op(c, H, p, preset_id, sql="SELECT 1 AS one",
                               name="follow4"):
    r = await c.post(f"/api/v1/projects/{p.id}/datasources", headers=H, json={
        "name": name, "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": ":memory:", "username": "-", "password": "",
        "preset_id": preset_id})
    assert r.status_code == 201, r.text
    assert r.json()["follow_preset"] is True
    dsid = r.json()["id"]
    r = await c.post(f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
        "name": "op4", "op_type": "db_query",
        "datasource_id": dsid, "sql_text": sql})
    assert r.status_code == 201, r.text
    return dsid, r.json()["id"]


async def test_ds_preset_test_and_user_grant_gate(session):
    """预设联通测试（Admin）+ 个人授权门：未测试预设授权个人 400；测通后放行。"""
    from app.models.project import ProjectMember

    _, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_ds_preset(c, H)
        # 非管理员联通测试 403
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=_bearer("bob"), json={})
        assert r.status_code == 403, r.text
        # 未测试：个人授权 400
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 400, r.text
        # 联通测试通过（sqlite :memory: 真实执行 SELECT 1）
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=H, json={})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        # 非管理员读写个人授权 403
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=_bearer("bob"),
                         json={"project_id": p1.id, "user_ids": [member.id]})
        assert r.status_code == 403, r.text
        r = await c.get(f"/api/v1/datasource-presets/{pid}/user-grants",
                        headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        # 不存在项目/用户 404
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": 999999,
                                          "user_ids": [member.id]})
        assert r.status_code == 404, r.text
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [999999]})
        assert r.status_code == 404, r.text
        # 授权（含重复去重）+ 列表 + 过滤
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id, member.id]})
        assert r.status_code == 201 and len(r.json()) == 1, r.text
        g = r.json()[0]
        assert (g["preset_id"], g["project_id"], g["user_id"]) == (
            pid, p1.id, member.id)
        assert g["username"] == "bob"
        r = await c.get(f"/api/v1/datasource-presets/{pid}/user-grants",
                        headers=H)
        assert r.status_code == 200 and len(r.json()) == 1, r.text
        r = await c.get(
            f"/api/v1/datasource-presets/{pid}/user-grants?project_id={p1.id}",
            headers=H)
        assert r.status_code == 200 and len(r.json()) == 1, r.text
        # 取消 + 重复取消 404 + 跨预设 grant_id 404
        gid = r.json()[0]["id"]
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 404, r.text
        other = await _mk_ds_preset(c, H, name="dsp4-other")
        r = await c.delete(
            f"/api/v1/datasource-presets/{other}/user-grants/{gid}", headers=H)
        assert r.status_code == 404, r.text


async def test_ds_member_call_allowed_edit_gated_until_user_granted(session):
    """无个人授权的成员：**能调不能改**（用户规则 2026-09-30）。

    - 调用侧（试运行 / 联通测试）：项目授权有效即放行，**不查个人授权**。
    - 编辑侧（新建指向预设源的操作）：无个人授权 → 403；授权后放行；
      撤销后编辑又 403，但**调用侧照常 200**（调用侧不参与个人级判定）。
    最后那条"撤销后调用仍通"是规则的必然结果，已写进用户手册 20.3。
    """
    from app.models.project import ProjectMember

    _, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        B = _bearer("bob")
        pid = await _mk_ds_preset(c, H)
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=H, json={})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        await _grant_ds_project(c, H, pid, p1.id)
        dsid, opid = await _mk_follow_ds_and_op(c, H, p1, pid)
        # ---- 调用侧：无个人授权也放行（改前这里是 403）----
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=B)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"one": 1}], r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/datasources/{dsid}/test",
                         headers=B)
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        # ---- 编辑侧：无个人授权 403（本次要堵的洞）----
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations",
                         headers=B,
                         json={"name": "偷渡", "op_type": "db_query",
                               "datasource_id": dsid,
                               "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 403, r.text
        assert "个人授权" in r.text, r.text
        # ---- 授权个人后编辑放行 ----
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        gid = r.json()[0]["id"]
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations",
                         headers=B,
                         json={"name": "授权后建的", "op_type": "db_query",
                               "datasource_id": dsid,
                               "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 201, r.text
        # ---- 撤销个人授权：编辑又 403，但调用侧**仍然 200** ----
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations",
                         headers=B,
                         json={"name": "撤销后建的", "op_type": "db_query",
                               "datasource_id": dsid,
                               "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 403, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}/bank-operations/{opid}",
                        headers=B, json={"sql_text": "SELECT 2 AS one"})
        assert r.status_code == 403, r.text
        # 调用侧纹丝不动 —— 这是"撤销个人授权不会让调用断服"的实证
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=B)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"one": 1}], r.text


async def test_ds_follow_liveread_after_preset_change(session):
    """活读：预设改库后跟随源执行连新地址（行内存照仍是旧值）。"""
    import os
    import sqlite3
    import tempfile

    _, _, p1, _ = await _seed(session)
    # tmp_path 在 macOS 下前缀过长（database_name 限 100 字符），用 /tmp 短目录
    d = tempfile.mkdtemp(prefix="t4", dir="/tmp")
    a_db = os.path.join(d, "a.db")
    b_db = os.path.join(d, "b.db")
    for path, tag in ((a_db, "A"), (b_db, "B")):
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE t(v TEXT)")
        conn.execute("INSERT INTO t(v) VALUES (?)", (tag,))
        conn.commit()
        conn.close()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_ds_preset(c, H, database_name=a_db)
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=H, json={})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        await _grant_ds_project(c, H, pid, p1.id)
        # 跟随行建源时 database_name 故意写旧值：活读应以预设现行为准
        r = await c.post(f"/api/v1/projects/{p1.id}/datasources", headers=H, json={
            "name": "follow-live", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": a_db, "username": "-", "password": "",
            "preset_id": pid})
        assert r.status_code == 201, r.text
        dsid = r.json()["id"]
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations", headers=H, json={
            "name": "op-live", "op_type": "db_query",
            "datasource_id": dsid, "sql_text": "SELECT v FROM t"})
        assert r.status_code == 201, r.text
        opid = r.json()["id"]
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "A"}], r.text
        # 预设改库 → 跟随源执行连新地址
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"database_name": b_db})
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "B"}], r.text
        # 行内存照仍是旧值（活读发生在执行期，非落库同步）
        r = await c.get(f"/api/v1/projects/{p1.id}/datasources", headers=H)
        assert r.status_code == 200, r.text
        row = next(d for d in r.json() if d["id"] == dsid)
        assert row["database_name"] == a_db, r.text


async def test_ds_follow_delete_allowed_and_snapshot_preset_locked(session):
    """收紧与自锁修复：跟随行删除放行；快照行禁换 preset_id；其它字段仍可改。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_ds_preset(c, H)
        await _grant_ds_project(c, H, pid, p1.id)
        other = await _mk_ds_preset(c, H, name="dsp4-snap-other")
        await _grant_ds_project(c, H, other, p1.id)
        dsid, _ = await _mk_follow_ds_and_op(c, H, p1, pid)
        # 跟随行：非 is_enabled 字段仍 400
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                        headers=H, json={"host": "10.0.0.9"})
        assert r.status_code == 400, r.text
        # 跟随行删除放行（先转快照再删），删后列表无此行
        r = await c.delete(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                           headers=H)
        assert r.status_code == 204, r.text
        r = await c.get(f"/api/v1/projects/{p1.id}/datasources", headers=H)
        assert all(d["id"] != dsid for d in r.json()), r.text
        # 快照行：显式 follow_preset=False 建源
        r = await c.post(f"/api/v1/projects/{p1.id}/datasources", headers=H, json={
            "name": "snap4", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-", "password": "",
            "preset_id": pid, "follow_preset": False})
        assert r.status_code == 201, r.text
        snap = r.json()["id"]
        assert r.json()["follow_preset"] is False
        # 快照行禁换 preset_id → 400；其它字段仍可改
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{snap}",
                        headers=H, json={"preset_id": other})
        assert r.status_code == 400, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{snap}",
                        headers=H, json={"description": "hi"})
        assert r.status_code == 200, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{snap}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text


async def test_ds_variables_masked(session):
    """变量掩码：masked=true 返回前3+***；缺省/False 返回原文；非成员 403。"""
    from app.models.project import ProjectMember
    from app.models.user import User

    from app.security import hash_password as _hp

    admin, member, p1, _ = await _seed(session)
    outsider = User(username="zed", password_hash=_hp("p"), is_admin=False)
    session.add(outsider)
    await session.commit()
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        B = _bearer("bob")
        Z = _bearer("zed")
        for name, value in (("tk", "secretvalue123"), ("short", "ab")):
            r = await c.post(f"/api/v1/projects/{p1.id}/bank-variables",
                             headers=H, json={"name": name, "value": value})
            assert r.status_code == 201, r.text
        # 非成员 403（掩码与原文同口径）
        for qs in ("?masked=true", ""):
            r = await c.get(f"/api/v1/projects/{p1.id}/bank-variables{qs}",
                            headers=Z)
            assert r.status_code == 403, r.text
        # 成员：缺省返回原文
        r = await c.get(f"/api/v1/projects/{p1.id}/bank-variables", headers=B)
        assert r.status_code == 200, r.text
        assert next(v for v in r.json()["items"] if v["name"] == "tk")["value"] == \
            "secretvalue123"
        # 掩码：前3+***；短值全掩码
        r = await c.get(f"/api/v1/projects/{p1.id}/bank-variables?masked=true",
                        headers=B)
        assert r.status_code == 200, r.text
        got = {v["name"]: v["value"] for v in r.json()["items"]}
        assert got["tk"] == "sec***", r.text
        assert got["short"] == "***", r.text


# ---- 第 1 轮修复（审查四发现）：快照不断服务 + mock 统一门 + 快照冻结 ----


def _mk_file_db_pair():
    """建一对 sqlite 文件库（A/B 不同标记），返回 (a_db, b_db)。"""
    import os
    import sqlite3
    import tempfile

    d = tempfile.mkdtemp(prefix="t4r1", dir="/tmp")
    pair = []
    for name, tag in (("a.db", "A"), ("b.db", "B")):
        path = os.path.join(d, name)
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE t(v TEXT)")
        conn.execute("INSERT INTO t(v) VALUES (?)", (tag,))
        conn.commit()
        conn.close()
        pair.append(path)
    return pair[0], pair[1]


async def _mk_file_preset_follow(c, H, p, a_db, name="r1"):
    """预设（指 a 库）→ 测通 → 项目授权 → 跟随源 + 查询操作。返回 (pid, dsid, opid)。"""
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": f"dsp-{name}", "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": a_db, "username": "-"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                     headers=H, json={})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                     headers=H, json={"project_ids": [p.id]})
    assert r.status_code == 201, r.text
    r = await c.post(f"/api/v1/projects/{p.id}/datasources", headers=H, json={
        "name": f"follow-{name}", "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": a_db, "username": "-", "password": "",
        "preset_id": pid})
    assert r.status_code == 201, r.text
    dsid = r.json()["id"]
    r = await c.post(f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
        "name": f"op-{name}", "op_type": "db_query",
        "datasource_id": dsid, "sql_text": "SELECT v FROM t"})
    assert r.status_code == 201, r.text
    return pid, dsid, r.json()["id"]


async def test_r1_revoke_project_grant_snapshot_still_serves(session):
    """修复一/四：项目 revoke 后跟随行转快照（冻结现行参数），执行仍 200（含无个人授权成员）。"""
    from sqlalchemy import select

    from app.models.data_source import DataSource
    from app.models.project import ProjectMember

    _, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    a_db, b_db = _mk_file_db_pair()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H, B = _bearer("root"), _bearer("bob")
        pid, dsid, opid = await _mk_file_preset_follow(c, H, p1, a_db)
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.json()["result"]["rows"] == [{"v": "A"}], r.text
        # 预设改库 → 活读到 B
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"database_name": b_db})
        assert r.status_code == 200, r.text
        # 取消项目授权：转快照并冻结现行（B）参数
        r = await c.delete(f"/api/v1/datasource-presets/{pid}/grants/{p1.id}",
                           headers=H)
        assert r.status_code == 200 and r.json()["affected_follow_rows"] == 1, r.text
        ds = (await session.execute(
            select(DataSource).where(DataSource.id == dsid))).scalar_one()
        assert ds.follow_preset is False and ds.preset_id == pid
        assert ds.database_name == b_db, "快照应冻结预设现行参数，而非行内旧值"
        # 快照不断服务：owner 与无个人授权成员都 200 到 B
        for auth in (H, B):
            r = await c.post(
                f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                headers=auth)
            assert r.status_code == 200, r.text
            assert r.json()["result"]["rows"] == [{"v": "B"}], r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/datasources/{dsid}/test",
                         headers=B)
        assert r.status_code == 200 and r.json()["ok"] is True, r.text


async def test_r1_delete_preset_freezes_current_params(session):
    """修复三：改库后删预设，快照冻结现行值（读到 B），行变独立自建源。"""
    from sqlalchemy import select

    from app.models.data_source import DataSource

    _, _, p1, _ = await _seed(session)
    a_db, b_db = _mk_file_db_pair()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, dsid, opid = await _mk_file_preset_follow(c, H, p1, a_db, name="r1del")
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"database_name": b_db})
        assert r.status_code == 200, r.text
        r = await c.delete(f"/api/v1/datasource-presets/{pid}", headers=H)
        assert r.status_code == 204, r.text
        ds = (await session.execute(
            select(DataSource).where(DataSource.id == dsid))).scalar_one()
        assert ds.preset_id is None and ds.follow_preset is False
        assert ds.database_name == b_db, "删预设快照应冻结现行值"
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "B"}], r.text


async def test_r1_mock_render_project_gate_then_snapshot_serves(session):
    """公开 mock 渲染：**项目级门**失败时 500 不泄露；revoke 转快照后 200 出数。

    2026-09-30：门拆成项目级/个人级后，匿名公开渲染**只查项目级**（调用所有人
    都可调），所以"匿名 → 500"那条 fail-closed 改成"项目授权被停用 → 500"。
    项目级这道在所有路径上仍然 fail-closed，泄露防护不变。
    """
    import os
    import sqlite3
    import tempfile

    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.preset_grant import DataSourcePresetGrant
    from sqlalchemy import select

    _, _, p1, _ = await _seed(session)
    d = tempfile.mkdtemp(prefix="t4mock", dir="/tmp")
    m_db = os.path.join(d, "m.db")
    conn = sqlite3.connect(m_db)
    conn.execute("CREATE TABLE t(v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES ('MOCKSECRET')")
    conn.commit()
    conn.close()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, _, opid = await _mk_file_preset_follow(c, H, p1, m_db, name="r1mock")
        # 操作加捕获，模板消费银行变量
        session.add(Api(project_id=p1.id, method="GET", path="/v",
                        match_type="exact", pre_steps=[{"op_id": opid}]))
        await session.commit()
        api = (await session.execute(
            select(Api).where(Api.project_id == p1.id))).scalar_one()
        # 给操作挂捕获规则
        from app.models.bank_operation import BankOperation

        op = await session.get(BankOperation, opid)
        op.capture_rules = [{"var": "tk", "path": "$.rows[0].v"}]
        await session.commit()
        session.add(ApiExample(api_id=api.id, name="默认", is_default=True,
                               response_format="json",
                               # 规则不带 scope ⇒ 缺省**接口级**捕获，模板读
                               # ${vars.interface.tk}（读 vars.global 只会拿到
                               # undefined：那条路要走显式 scope=global 落库）
                               response_body='{"tk": "${vars.interface.tk}"}'))
        await session.commit()
        # 项目授权有效：匿名公开渲染照常 200 出数（调用对所有人开放）
        r = await c.get(f"/mock/{p1.code}/v")
        assert r.status_code == 200, r.text
        assert r.json() == {"tk": "MOCKSECRET"}, r.text
        # 停用**项目级**授权 → 500 且不泄露库内值（项目级仍 fail-closed）
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p1.id))).scalar_one()
        g.is_enabled = False
        await session.commit()
        r = await c.get(f"/mock/{p1.code}/v")
        assert r.status_code == 500, r.text
        assert r.json()["error"] == "pre_steps_failed", r.text
        assert "MOCKSECRET" not in r.text
        # 恢复项目授权 + revoke → 转快照：同一公开地址 200 出数（不断服务）
        g.is_enabled = True
        await session.commit()
        r = await c.delete(f"/api/v1/datasource-presets/{pid}/grants/{p1.id}",
                           headers=H)
        assert r.status_code == 200, r.text
        r = await c.get(f"/mock/{p1.code}/v")
        assert r.status_code == 200, r.text
        assert r.json() == {"tk": "MOCKSECRET"}, r.text


async def test_r1_personal_revoke_touches_no_rows(session):
    """修复四：个人 revoke 只删授权行，不碰 DataSource 行；行仍跟随可用。"""
    from sqlalchemy import select

    from app.models.data_source import DataSource
    from app.models.datasource_user_grant import DataSourceUserGrant

    _, member, p1, _ = await _seed(session)
    a_db, _ = _mk_file_db_pair()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, dsid, opid = await _mk_file_preset_follow(c, H, p1, a_db, name="r1p")
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        gid = r.json()[0]["id"]
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        # 授权行清零，数据源行原样（仍跟随）
        assert (await session.execute(
            select(DataSourceUserGrant))).scalars().all() == []
        ds = (await session.execute(
            select(DataSource).where(DataSource.id == dsid))).scalar_one()
        assert ds.follow_preset is True and ds.preset_id == pid
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "A"}], r.text


async def test_r1_mock_denied_optional_step_uses_fallback(session):
    """项目级门失败的可选步记 skipped，用 fallback 继续渲染 200。

    2026-09-30：门拆段后要制造"门失败"只能停用**项目级**授权 —— 个人级已不
    参与 mock 渲染链（匿名渲染本来就没有 user），拿它当失败条件测不到这条分支。
    """
    import os
    import sqlite3
    import tempfile

    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.preset_grant import DataSourcePresetGrant
    from sqlalchemy import select

    _, _, p1, _ = await _seed(session)
    d = tempfile.mkdtemp(prefix="t4fb", dir="/tmp")
    m_db = os.path.join(d, "m.db")
    conn = sqlite3.connect(m_db)
    conn.execute("CREATE TABLE t(v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES ('SHOULD_NOT_LEAK')")
    conn.commit()
    conn.close()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, _, opid = await _mk_file_preset_follow(c, H, p1, m_db, name="r1fb")
        from app.models.bank_operation import BankOperation

        op = await session.get(BankOperation, opid)
        op.capture_rules = [{"var": "tk", "path": "$.rows[0].v"}]
        await session.commit()
        # 停用项目级授权 → 门失败（个人级与本路径无关）
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p1.id))).scalar_one()
        g.is_enabled = False
        await session.commit()
        session.add(Api(project_id=p1.id, method="GET", path="/w",
                        match_type="exact",
                        pre_steps=[{"op_id": opid, "required": False,
                                    "fallback": {"tk": "FB"}}]))
        await session.commit()
        api = (await session.execute(
            select(Api).where(Api.project_id == p1.id,
                              Api.path == "/w"))).scalar_one()
        session.add(ApiExample(api_id=api.id, name="默认", is_default=True,
                               response_format="json",
                               # 同上：缺省接口级。这条**只能**读 interface ——
                               # fallback 结构性不落库（§3.1），resume 成 global
                               # 也只是把值写进项目级行，本次请求读不到它。
                               response_body='{"tk": "${vars.interface.tk}"}'))
        await session.commit()
        r = await c.get(f"/mock/{p1.code}/w")
        assert r.status_code == 200, r.text
        assert r.json() == {"tk": "FB"}, r.text
        assert "SHOULD_NOT_LEAK" not in r.text
