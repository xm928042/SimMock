"""个人 AI 配置 API（2026-11-03 两级化）。

覆盖：本人 CRUD / 隐私（管理员也读不到他人个人配置）/ 默认生命周期 /
非管理员私网地址拦截 / 模型下拉只列可用配置。
"""
from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.user import User
from app.security import create_access_token
from app.services.secret_box import encrypt_secret

PUBLIC = "https://ai.example.com/v1"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


@pytest.fixture
def _allow_public(monkeypatch):
    async def _noop(url: str, field: str, *, error_key: str = "") -> None:
        return None

    monkeypatch.setattr("app.routers.users._validate_outbound_save", _noop)


async def _seed(session):
    alice = User(username="alice", password_hash="x")
    bob = User(username="bob", password_hash="x")
    root = User(username="root", password_hash="x", is_admin=True)
    session.add_all([alice, bob, root])
    await session.commit()
    system = AIConfig(
        name="sys-default-all", scope="system", base_url="https://sys.example.com/v1",
        model="m-system", api_key_enc=encrypt_secret("sk-system"),
        is_enabled=True, is_default=True, default_all=True,
    )
    secret = AIConfig(
        name="sys-no-access", scope="system", base_url="https://secret.example.com/v1",
        model="m-secret", api_key_enc=encrypt_secret("sk-secret"),
        is_enabled=True, is_default=False, default_all=False,
    )
    session.add_all([system, secret])
    await session.commit()
    return alice, bob, root


async def _create(c: AsyncClient, name: str, *, owner="alice",
                  model="m-mine", base_url=PUBLIC) -> dict:
    r = await c.post(
        "/api/v1/users/me/ai-configs",
        json={"name": name, "base_url": base_url, "model": model,
              "api_key": "sk-personal"},
        headers=_bearer(owner),
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _list(c: AsyncClient, owner="alice") -> list[dict]:
    r = await c.get("/api/v1/users/me/ai-configs", headers=_bearer(owner))
    assert r.status_code == 200, r.text
    return r.json()


async def test_first_config_is_default_second_is_not(session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create(c, "first")
        second = await _create(c, "second")
    assert first["is_default"] is True
    assert second["is_default"] is False
    assert first["has_key"] is True
    assert "api_key" not in first and "api_key_enc" not in first


async def test_manual_default_switch_and_delete_transfer(session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create(c, "first")
        second = await _create(c, "second")
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": second["id"]}, headers=_bearer("alice"))
        assert r.status_code == 204
        rows = await _list(c)
        assert [x["id"] for x in rows if x["is_default"]] == [second["id"]]

        r = await c.delete(
            f"/api/v1/users/me/ai-configs/{second['id']}", headers=_bearer("alice"))
        assert r.status_code == 204
        rows = await _list(c)
        assert [x["id"] for x in rows] == [first["id"]]
        assert rows[0]["is_default"] is True


async def test_delete_config_nulls_message_ref_but_keeps_pin(session, _allow_public):
    """删个人配置：消息行记录的实际使用配置置空；对话 pin 保留为失效态。"""
    alice, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create(c, "pinned")
    conv = AIConversation(user_id=alice.id, scope="global", kind="assistant",
                          title="t", selected_config_id=cfg["id"])
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    session.add(AIMessage(conversation_id=conv.id, role="user", content="hi",
                          ai_config_id=cfg["id"]))
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.delete(f"/api/v1/users/me/ai-configs/{cfg['id']}",
                           headers=_bearer("alice"))
    assert r.status_code == 204, r.text

    conv_id = conv.id  # expire_all 之后访问实例属性会触发同步懒加载
    session.expire_all()
    msg = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id)
    )).scalars().one()
    assert msg.ai_config_id is None
    pinned = await session.get(AIConversation, conv_id)
    assert pinned.selected_config_id == cfg["id"]


async def test_disable_default_transfers_to_newest_remaining(session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create(c, "first")
        second = await _create(c, "second")
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": second["id"]}, headers=_bearer("alice"))
        assert r.status_code == 204
        r = await c.put(
            f"/api/v1/users/me/ai-configs/{second['id']}",
            json={"is_enabled": False}, headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        rows = await _list(c)
    assert [x["id"] for x in rows if x["is_default"]] == [first["id"]]
    by_id = {x["id"]: x for x in rows}
    assert by_id[second["id"]]["is_enabled"] is False


async def test_disabled_config_cannot_be_set_default(session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create(c, "first")
        second = await _create(c, "second")
        await c.put(f"/api/v1/users/me/ai-configs/{second['id']}",
                    json={"is_enabled": False}, headers=_bearer("alice"))
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": second["id"]}, headers=_bearer("alice"))
        assert r.status_code == 400
        rows = await _list(c)
    assert [x["id"] for x in rows if x["is_default"]] == [first["id"]]


async def test_update_rejects_explicit_null(session, _allow_public):
    """显式 null 不是「清空」：NOT NULL 列必须在写库前 400，而不是 500。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create(c, "mine")
        for field in ("name", "base_url", "model", "timeout_s", "is_enabled"):
            r = await c.put(f"/api/v1/users/me/ai-configs/{cfg['id']}",
                            json={field: None}, headers=_bearer("alice"))
            assert r.status_code == 400, (field, r.status_code, r.text)
            assert r.json()["message_key"] == "errors.ai.fieldRequired"
        rows = await _list(c)
    assert rows[0]["name"] == "mine"
    assert rows[0]["base_url"] == PUBLIC
    assert rows[0]["is_enabled"] is True


async def test_create_rejects_blank_key(session, _allow_public):
    """Key 必填：纯空白经 strip 后为空，必须 400 而不是落一条永远不可用的行。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "blank", "base_url": PUBLIC, "model": "m",
                  "api_key": "   "},
            headers=_bearer("alice"),
        )
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.emptyKey"


async def test_personal_configs_are_owner_private(session, _allow_public):
    alice, bob, root = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        mine = await _create(c, "alice-mine")
        assert await _list(c, "bob") == []
        assert await _list(c, "root") == []
        # 管理员也不能按 id 读/改/删别人的个人配置（统一 404，防枚举）
        r = await c.put(f"/api/v1/users/me/ai-configs/{mine['id']}",
                        json={"name": "hijack"}, headers=_bearer("root"))
        assert r.status_code == 404, r.text
        r = await c.delete(f"/api/v1/users/me/ai-configs/{mine['id']}",
                           headers=_bearer("root"))
        assert r.status_code == 404, r.text
        # 设置默认也走同一归属校验
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": mine["id"]}, headers=_bearer("bob"))
        assert r.status_code == 404
        rows = await _list(c)
    assert [x["name"] for x in rows] == ["alice-mine"]


async def _grant(session, user, name: str) -> AIConfig:
    row = (await session.execute(
        select(AIConfig).where(AIConfig.name == name)
    )).scalar_one()
    session.add(AIConfigUserGrant(system_config_id=row.id, user_id=user.id))
    await session.commit()
    return row


async def test_set_default_accepts_granted_system_config(session, _allow_public):
    alice, _, _ = await _seed(session)
    alice_id = alice.id
    sysrow = await _grant(session, alice, "sys-no-access")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await _create(c, "mine")
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": sysrow.id}, headers=_bearer("alice"))
        assert r.status_code == 204, r.text
        rows = await _list(c)
        granted = await _granted(c)
        avail = (await c.get("/api/v1/users/me/available-ai-configs",
                             headers=_bearer("alice"))).json()

    assert [x["id"] for x in rows if x["is_default"]] == []
    assert [x["id"] for x in granted if x["is_default"]] == [sysrow.id]
    by_id = {x["id"]: x for x in avail}
    assert by_id[sysrow.id]["is_effective_default"] is True
    assert all(
        x["is_effective_default"] is False
        for x in avail if x["id"] != sysrow.id
    )
    sysrow_id = sysrow.id  # expire_all 之后读实例属性会触发同步懒加载
    session.expire_all()
    refreshed = await session.get(User, alice_id)
    assert refreshed.default_ai_config_id == sysrow_id


async def test_set_default_rejects_ungranted_system_config(session, _allow_public):
    await _seed(session)
    sysrow = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-no-access")
    )).scalar_one()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": sysrow.id}, headers=_bearer("alice"))
    assert r.status_code == 404, r.text
    assert r.json()["message_key"] == "errors.ai.systemConfigMissing"


async def test_set_default_rejects_disabled_system_config(session, _allow_public):
    await _seed(session)
    row = AIConfig(
        name="sys-off", scope="system", base_url="https://off.example.com/v1",
        model="m-off", api_key_enc=encrypt_secret("sk-off"),
        is_enabled=False, is_default=False, default_all=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": row.id}, headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.defaultMustBeEnabled"


async def test_set_default_rejects_keyless_system_config(session, _allow_public):
    await _seed(session)
    row = AIConfig(
        name="sys-keyless", scope="system",
        base_url="https://keyless.example.com/v1", model="m-keyless",
        api_key_enc=None, is_enabled=True, is_default=False, default_all=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": row.id}, headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.selectedConfigUnavailable"


async def test_create_personal_config_does_not_steal_system_default(
        session, _allow_public):
    alice, _, _ = await _seed(session)
    alice_id = alice.id
    sysrow = await _grant(session, alice, "sys-no-access")
    alice.default_ai_config_id = sysrow.id
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await _create(c, "mine")
    sysrow_id = sysrow.id  # expire_all 之后读实例属性会触发同步懒加载
    session.expire_all()
    refreshed = await session.get(User, alice_id)
    assert refreshed.default_ai_config_id == sysrow_id


async def test_set_default_granted_system_without_personal(session, _allow_public):
    """没有个人配置的用户也能直接把授权系统配置设为默认。"""
    alice, _, _ = await _seed(session)
    sysrow = await _grant(session, alice, "sys-no-access")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": sysrow.id}, headers=_bearer("alice"))
        assert r.status_code == 204, r.text
        rows = await _granted(c)
    assert [x["id"] for x in rows if x["is_default"]] == [sysrow.id]


async def test_non_admin_private_url_rejected(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "bad", "base_url": "http://127.0.0.1:9999/v1",
                  "model": "m", "api_key": "sk"},
            headers=_bearer("alice"),
        )
        assert r.status_code == 400, r.text
        assert "内网" in r.json()["message"]
        r = await c.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "bad-proxy", "base_url": PUBLIC,
                  "proxy_url": "http://127.0.0.1:7890",
                  "model": "m", "api_key": "sk"},
            headers=_bearer("alice"),
        )
        assert r.status_code == 400, r.text
        assert r.json().get("message_key") == "errors.ai.personalProxyForbidden", r.text
        r = await c.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "bad-proxy-public", "base_url": PUBLIC,
                  "proxy_url": "http://8.8.8.8:7890",
                  "model": "m", "api_key": "sk"},
            headers=_bearer("alice"),
        )
        assert r.status_code == 400, r.text
        assert r.json().get("message_key") == "errors.ai.personalProxyForbidden", r.text


async def test_admin_personal_private_proxy_rejected(
        session, monkeypatch):
    """管理员个人配置的出口代理同样过统一 SSRF 门（全局放行关闭时拒绝内网）。"""
    import ipaddress

    from app.services.outbound_guard import OutboundPolicy

    _, _, root = await _seed(session)

    async def _deny_private():
        return OutboundPolicy(allow_private=False, allowlist=(), denylist=())

    monkeypatch.setattr("app.routers.users.get_outbound_policy_async", _deny_private, raising=False)
    monkeypatch.setattr("app.services.outbound_guard.get_outbound_policy_async", _deny_private)
    # 只让「代理主机」解析到内网：base_url 先过门，验证 proxyUnavailable 错误键
    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda host: [ipaddress.ip_address(
            "10.0.0.5" if host == "proxy.internal" else "93.184.216.34")],
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "root-private-proxy", "base_url": PUBLIC,
                  "proxy_url": "http://proxy.internal:7890",
                  "model": "m", "api_key": "sk"},
            headers=_bearer("root"),
        )
    assert r.status_code == 400, r.text
    assert r.json().get("message_key") == "errors.ai.proxyUnavailable", r.text


async def test_connectivity_test_is_public_only_for_non_admin(
        session, _allow_public, monkeypatch):
    """个人配置「连通测试」走统一出站策略（不再强行 public_only=True）。"""
    await _seed(session)
    captured: dict = {}

    async def _fake(base_url, api_key, model, probe_mode, api_format,
                    proxy_url=None, **kwargs):
        captured.update(kwargs)
        return {"ok": True, "url": "", "models": [], "tried": [], "detail": ""}

    monkeypatch.setattr("app.services.ai_assist.test_connectivity", _fake)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create(c, "mine")
        r = await c.post(
            f"/api/v1/users/me/ai-configs/{cfg['id']}/test",
            json={}, headers=_bearer("alice"),
        )
    assert r.status_code == 200, r.text
    assert captured.get("public_only") is False


async def test_available_configs_lists_personal_and_accessible_system(
        session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        mine = await _create(c, "alice-mine")
        r = await c.get("/api/v1/users/me/available-ai-configs",
                        headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        rows = r.json()
    by_id = {x["id"]: x for x in rows}
    assert by_id[mine["id"]]["scope"] == "personal"
    names = {x["name"] for x in rows}
    assert "sys-default-all" in names
    assert "sys-no-access" not in names  # 未授权 + default_all=0
    assert all("base_url" not in x and "api_key" not in x for x in rows)
    assert by_id[mine["id"]]["is_effective_default"] is True


async def test_non_admin_personal_runtime_rejects_private_dns(
    session, _allow_public, monkeypatch,
):
    """运行期个人配置统一走全局 outbound_allow_private + outbound_allowlist + outbound_denylist。"""
    import ipaddress

    from app.services import ai_assist as assist
    from app.services.outbound_guard import OutboundPolicy

    alice, _, root = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await _create(c, "mine")

    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda host: [ipaddress.ip_address("127.0.0.1")],
    )

    user = await session.get(User, alice.id)
    settings = await assist.resolve_ai_settings(session, None, user=user)
    assert settings is not None
    assert settings.public_only is False

    # 1) 开关关 -> 运行期拒绝内网 DNS 重绑定
    async def _deny() -> OutboundPolicy:
        return OutboundPolicy(allow_private=False, allowlist=(), denylist=())

    monkeypatch.setattr(assist, "get_outbound_policy_async", _deny)
    ok, reason = await assist._check_outbound_url(settings.base_url, public_only=settings.public_only)
    assert not ok and "内网" in reason, (ok, reason)

    # 2) 开关开但不在允许名单 -> 仍拒
    async def _unlisted() -> OutboundPolicy:
        return OutboundPolicy(allow_private=True, allowlist=("10.0.0.1",), denylist=())

    monkeypatch.setattr(assist, "get_outbound_policy_async", _unlisted)
    ok_unlisted, _ = await assist._check_outbound_url(settings.base_url, public_only=settings.public_only)
    assert ok_unlisted is False

    # 3) 开关开且命中允许名单 -> 个人与系统配置一致放行
    async def _listed() -> OutboundPolicy:
        return OutboundPolicy(allow_private=True, allowlist=("127.0.0.1",), denylist=())

    monkeypatch.setattr(assist, "get_outbound_policy_async", _listed)
    ok_listed, _ = await assist._check_outbound_url(settings.base_url, public_only=settings.public_only)
    assert ok_listed is True

    admin = await session.get(User, root.id)
    admin_settings = await assist.resolve_ai_settings(session, None, user=admin)
    assert admin_settings is not None and admin_settings.source == "system"
    assert admin_settings.public_only is False


async def test_conversation_pin_fails_closed_for_unavailable_config(
        session, _allow_public):
    """会话 pin 失效必须 fail-closed：不静默换供应商，/config 标记 invalid。"""
    from app.services import ai_assist as assist

    alice, bob, root = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        mine = await _create(c, "alice-mine")

    bob_row = await session.get(User, bob.id)
    root_row = await session.get(User, root.id)
    # 别人的个人配置：不可访问 → 不回落，直接 None
    assert await assist.resolve_ai_settings(
        session, None, user=bob_row, preferred_config_id=mine["id"]) is None
    # 管理员也不能读写他人的个人配置：pin 同样 fail-closed
    assert await assist.resolve_ai_settings(
        session, None, user=root_row, preferred_config_id=mine["id"]) is None
    # 已删除/不存在的 id：同样 None
    assert await assist.resolve_ai_settings(
        session, None, user=bob_row, preferred_config_id=999999) is None

    conv = AIConversation(user_id=bob.id, scope="global", kind="assistant",
                          title="pinned", selected_config_id=mine["id"])
    session.add(conv)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/ai/assistant/config",
                        params={"conversation_id": conv.id},
                        headers=_bearer("bob"))
    assert r.status_code == 200, r.text
    assert r.json()["configured"] is False
    assert r.json()["selected_config_invalid"] is True


async def test_conversation_pin_rejects_other_users_personal_config(
        session, _allow_public):
    alice, bob, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        mine = await _create(c, "alice-mine")
        r = await c.post(
            "/api/v1/ai/assistant/conversations",
            json={"title": "hi", "selected_config_id": mine["id"]},
            headers=_bearer("bob"),
        )
    assert r.status_code == 400, r.text


async def test_probe_thinking_is_404_for_non_owner(
        session, _allow_public, monkeypatch):
    """探测端点不得成为存在性/归属的枚举器。

    别人的个人配置（含管理员）与「不存在的 id」必须返回同一 404 +
    同一 message_key；否则 403 会泄露「这个 id 是某个人的配置」。
    正向对照：本人探测走通（否则「全员 404」也能让本测绿）。
    """
    async def _fake_probe(*args, **kwargs):
        return {"supported": False, "format": None, "probed": {}}

    monkeypatch.setattr(
        "app.services.thinking_probe.probe_thinking", _fake_probe)
    alice, bob, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        mine = await _create(c, "alice-mine")

        own = await c.post(f"/api/v1/ai-configs/{mine['id']}/probe-thinking",
                           headers=_bearer("alice"))
        assert own.status_code == 200, own.text

        missing = await c.post("/api/v1/ai-configs/999999/probe-thinking",
                               headers=_bearer("alice"))
        assert missing.status_code == 404, missing.text
        expected_key = missing.json()["message_key"]
        assert expected_key == "errors.ai.configNotFound"

        for who in ("bob", "root"):
            r = await c.post(f"/api/v1/ai-configs/{mine['id']}/probe-thinking",
                             headers=_bearer(who))
            assert r.status_code == 404, r.text
            assert r.json()["message_key"] == expected_key
            assert r.json()["message"] == missing.json()["message"]


async def _granted(c: AsyncClient, owner: str = "alice") -> list[dict]:
    r = await c.get("/api/v1/users/me/granted-ai-configs",
                    headers=_bearer(owner))
    assert r.status_code == 200, r.text
    return r.json()


async def test_granted_configs_only_lists_accessible_enabled(
        session, _allow_public):
    await _seed(session)
    disabled = AIConfig(
        name="sys-disabled", scope="system",
        base_url="https://disabled.example.com/v1", model="m-disabled",
        api_key_enc=encrypt_secret("sk-disabled"),
        is_enabled=False, is_default=False, default_all=True,
    )
    keyless = AIConfig(
        name="sys-keyless", scope="system",
        base_url="https://keyless.example.com/v1", model="m-keyless",
        api_key_enc=None, is_enabled=True, is_default=False, default_all=True,
    )
    session.add_all([disabled, keyless])
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        rows = await _granted(c)
    names = {r["name"] for r in rows}
    assert names == {"sys-default-all", "sys-keyless"}
    assert "sys-no-access" not in names
    assert "sys-disabled" not in names
    by_name = {r["name"]: r for r in rows}
    assert by_name["sys-default-all"]["has_key"] is True
    assert by_name["sys-keyless"]["has_key"] is False
    assert set(by_name["sys-default-all"]) == {
        "id", "name", "model", "scope", "is_enabled", "user_enabled",
        "has_key", "is_default"}
    assert all("base_url" not in r and "api_key" not in r for r in rows)


async def test_granted_configs_admin_sees_all_enabled_system(
        session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        rows = await _granted(c, owner="root")
    names = {r["name"] for r in rows}
    assert {"sys-default-all", "sys-no-access"} <= names


async def test_granted_configs_marks_effective_default(session, _allow_public):
    alice, _, _ = await _seed(session)
    sysrow = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-default-all")
    )).scalar_one()
    alice.default_ai_config_id = sysrow.id
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        rows = await _granted(c)
    assert [r["name"] for r in rows if r["is_default"]] == ["sys-default-all"]


async def _toggle_granted(
        c: AsyncClient, config_id: int, enabled: bool, owner: str = "alice"):
    r = await c.put(
        f"/api/v1/users/me/granted-ai-configs/{config_id}",
        json={"user_enabled": enabled}, headers=_bearer(owner))
    return r


async def test_granted_configs_user_toggle_persists_and_clears_default(
        session, _allow_public):
    """系统行本人启停：只影响自己、列表仍返回、默认指针清空、下拉同步。"""
    alice, _, _ = await _seed(session)
    sysrow = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-default-all")
    )).scalar_one()
    alice.default_ai_config_id = sysrow.id
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        rows = await _granted(c)
        assert all(r["user_enabled"] is True for r in rows)

        r = await _toggle_granted(c, sysrow.id, False)
        assert r.status_code == 200, r.text
        assert r.json() == {"user_enabled": False}

        rows = await _granted(c)
        row = next(x for x in rows if x["id"] == sysrow.id)
        # 停用后仍在列表里（否则用户无法重新打开），但不再算默认
        assert row["user_enabled"] is False
        assert row["is_default"] is False

        await session.refresh(alice)
        assert alice.default_ai_config_id is None

        available = await c.get(
            "/api/v1/users/me/available-ai-configs", headers=_bearer("alice"))
        assert available.status_code == 200, available.text
        assert sysrow.id not in [s["id"] for s in available.json()]

        # 停用的系统配置不能设为默认
        r = await c.put("/api/v1/users/me/ai-config",
                        json={"config_id": sysrow.id}, headers=_bearer("alice"))
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.ai.defaultMustBeEnabled"

        # 重新启用：列表状态恢复，下拉重新出现（幂等 upsert，不新增第二行）
        r = await _toggle_granted(c, sysrow.id, True)
        assert r.status_code == 200 and r.json() == {"user_enabled": True}
        r = await _toggle_granted(c, sysrow.id, True)
        assert r.status_code == 200
        rows = await _granted(c)
        assert next(x for x in rows if x["id"] == sysrow.id)["user_enabled"] is True
        available = await c.get(
            "/api/v1/users/me/available-ai-configs", headers=_bearer("alice"))
        assert sysrow.id in [s["id"] for s in available.json()]


async def test_granted_configs_user_toggle_is_per_user_and_404_for_inaccessible(
        session, _allow_public):
    alice, bob, _ = await _seed(session)
    sysrow = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-default-all")
    )).scalar_one()
    secret = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-no-access")
    )).scalar_one()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await _toggle_granted(c, sysrow.id, False)).status_code == 200
        # 别人不受影响
        bob_rows = await _granted(c, owner="bob")
        assert next(x for x in bob_rows if x["id"] == sysrow.id)["user_enabled"] is True
        # 未授权 / 不存在 一律 404，不暴露存在性
        for config_id in (secret.id, 999999):
            r = await _toggle_granted(c, config_id, False)
            assert r.status_code == 404, (config_id, r.text)
            assert r.json()["message_key"] == "errors.ai.systemConfigMissing"


async def test_granted_configs_concurrent_first_toggle_does_not_500(
        session, _allow_public):
    """两个 Tab 并发首次启停同一行：唯一键冲突必须退化为更新，不能 500。"""
    await _seed(session)
    sysrow = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-default-all")
    )).scalar_one()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        rs = await asyncio.gather(
            _toggle_granted(c, sysrow.id, False),
            _toggle_granted(c, sysrow.id, False),
        )
        assert [r.status_code for r in rs] == [200, 200], [
            (r.status_code, r.text) for r in rs]
        rows = await _granted(c)
        assert next(x for x in rows if x["id"] == sysrow.id)["user_enabled"] is False


async def test_disabled_system_config_is_skipped_by_resolver(session, _allow_public):
    """本人停用后解析链不再选中它（含会话 pin），重新启用即恢复。"""
    from app.services import ai_assist as assist

    alice, _, _ = await _seed(session)
    sysrow = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-default-all")
    )).scalar_one()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        user = await session.get(User, alice.id)
        before = await assist.resolve_ai_settings(session, None, user=user)
        assert before is not None and before.ai_config_id == sysrow.id

        assert (await _toggle_granted(c, sysrow.id, False)).status_code == 200
        await session.refresh(user)
        # 唯一可访问的系统行被本人停用 → 无可用配置
        assert await assist.resolve_ai_settings(session, None, user=user) is None
        # 会话 pin 同样 fail-closed，不静默换供应商
        assert await assist.resolve_ai_settings(
            session, None, user=user, preferred_config_id=sysrow.id) is None

        assert (await _toggle_granted(c, sysrow.id, True)).status_code == 200
        await session.refresh(user)
        after = await assist.resolve_ai_settings(session, None, user=user)
        assert after is not None and after.ai_config_id == sysrow.id


async def test_set_default_404_message_key_is_uniform(session, _allow_public):
    """不存在的 id、他人 personal、未授权 system 返回同一 message_key，防枚举。"""
    alice, bob, _ = await _seed(session)
    secret = (await session.execute(
        select(AIConfig).where(AIConfig.name == "sys-no-access")
    )).scalar_one()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await _create(c, "bob-mine", owner="bob")
        other = (await session.execute(
            select(AIConfig).where(AIConfig.name == "bob-mine")
        )).scalar_one()
        keys = []
        for config_id in (999999, other.id, secret.id):
            r = await c.put("/api/v1/users/me/ai-config",
                            json={"config_id": config_id},
                            headers=_bearer("alice"))
            assert r.status_code == 404, (config_id, r.text)
            keys.append(r.json()["message_key"])
    assert keys == ["errors.ai.systemConfigMissing"] * 3


async def test_personal_config_context_window_crud_validation_and_resolution(
    session, _allow_public,
):
    """个人 AI 配置支持新增/修改/清空 context_window，并在 resolve_ai_settings 透传。"""
    from app.services.ai_assist import resolve_ai_settings
    from app.services.ai_assistant.context_budget import (
        DEFAULT_CONTEXT_WINDOW,
        effective_context_window,
    )

    alice, *_ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        def_row = await _create(c, "mine-cw-default")
        assert def_row["context_window"] is None
        s_def = await resolve_ai_settings(
            session, None, user=alice, preferred_config_id=def_row["id"],
        )
        assert s_def is not None
        assert effective_context_window(s_def) == DEFAULT_CONTEXT_WINDOW

        r = await c.post(
            "/api/v1/users/me/ai-configs",
            json={
                "name": "mine-cw-32k", "base_url": PUBLIC, "model": "m-32k",
                "api_key": "sk-p", "max_tokens": 2048, "context_window": 32768,
            },
            headers=_bearer("alice"),
        )
        assert r.status_code == 201, r.text
        created = r.json()
        assert created["context_window"] == 32768
        s_custom = await resolve_ai_settings(
            session, None, user=alice, preferred_config_id=created["id"],
        )
        assert s_custom is not None
        assert s_custom.context_window == 32768
        assert s_custom.max_tokens == 2048

        up = await c.put(
            f"/api/v1/users/me/ai-configs/{created['id']}",
            json={"context_window": 262_144},
            headers=_bearer("alice"),
        )
        assert up.status_code == 200, up.text
        assert up.json()["context_window"] == 262_144

        clr = await c.put(
            f"/api/v1/users/me/ai-configs/{created['id']}",
            json={"context_window": None},
            headers=_bearer("alice"),
        )
        assert clr.status_code == 200, clr.text
        assert clr.json()["context_window"] is None

        for bad in (4095, 2_000_001):
            bad_r = await c.put(
                f"/api/v1/users/me/ai-configs/{created['id']}",
                json={"context_window": bad},
                headers=_bearer("alice"),
            )
            assert bad_r.status_code == 422, bad_r.text


async def test_personal_timeout_bounds_5_to_600(session, _allow_public):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        ok_max = await c.post(
            "/api/v1/users/me/ai-configs",
            json={
                "name": "mine-600", "base_url": PUBLIC, "model": "m-600",
                "api_key": "sk-600", "timeout_s": 600,
            },
            headers=_bearer("alice"),
        )
        assert ok_max.status_code == 201, ok_max.text
        created = ok_max.json()
        assert created["timeout_s"] == 600

        ok_min = await c.put(
            f"/api/v1/users/me/ai-configs/{created['id']}",
            json={"timeout_s": 5},
            headers=_bearer("alice"),
        )
        assert ok_min.status_code == 200, ok_min.text
        assert ok_min.json()["timeout_s"] == 5

        for bad in (4, 601):
            r_post = await c.post(
                "/api/v1/users/me/ai-configs",
                json={
                    "name": f"bad-{bad}", "base_url": PUBLIC, "model": "m-bad",
                    "api_key": "sk-bad", "timeout_s": bad,
                },
                headers=_bearer("alice"),
            )
            assert r_post.status_code == 422, r_post.text
            r_put = await c.put(
                f"/api/v1/users/me/ai-configs/{created['id']}",
                json={"timeout_s": bad},
                headers=_bearer("alice"),
            )
            assert r_put.status_code == 422, r_put.text
