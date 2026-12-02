"""T2 统一出站安全与边界回归测试套件。

覆盖 Plan Step 3 全部 7 组对抗/边界场景：
1. Redis SSRF 闸门（execute_operation 与直调 run_redis_query）
2. 端口精确粒度允许/禁止名单（IPv4/IPv6/CIDR）
3. 禁止名单优先级（同时拦截公网与已被允许名单命中之内网）
4. 双记录 DNS（公网 A + 内网 AAAA）、IPv6 字面量钉住、IPv4-mapped / NAT64
5. 畸形输入（127.0.0.1.3425、123123123、越界端口、0.0.0.0/0、::/0）与 S3 校验/SSRF
6. trust_env=False 校验与 AI 运行期代理 URL SSRF 拦截
7. 个人 AI 配置端到端：非管理员命中统一 allowlist 可建/改，表外端口拒，畸形拒，自定义代理拒
"""

from __future__ import annotations

import ipaddress
from types import SimpleNamespace
from unittest import mock

import pytest
from httpx import ASGITransport, AsyncClient

from app.errors import AppError
from app.main import app
from app.models.user import User
from app.security import create_access_token
from app.services import outbound_guard as og
from app.services import step_runner as sr
from app.services.ai_assist import validate_ai_base_url
from app.services.outbound_guard import (
    OutboundBlocked,
    OutboundPolicy,
    assert_host_allowed,
    assert_url_allowed,
    format_pinned_url,
)
from app.services.storage import S3Config, StorageConfigError, _s3_delete, _s3_get, _s3_put
from app.services.system_settings import set_setting


def _ds(db_type: str, host: str, port: int | None, db: str = "0"):
    return SimpleNamespace(
        id=99,
        name="t-ds",
        db_type=db_type,
        host=host,
        port=port,
        database_name=db,
        username="u",
        password_enc=None,
        preset_id=None,
    )


def _op(op_type: str = "db_query", sql_text: str = "GET k"):
    return SimpleNamespace(
        id=88,
        name="t-op",
        op_type=op_type,
        sql_text=sql_text,
        timeout_ms=1000,
        max_rows=10,
        is_write=False,
        http_method="GET",
        http_url="",
        http_headers={},
        http_body="",
        http_body_format="none",
        http_form_fields=[],
    )


# ---------------------------------------------------------------------------
# 1. Redis SSRF gate (execute_operation & direct run_redis_query)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_ssrf_enforced_via_execute_operation_and_direct_call(monkeypatch):
    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], [], ""))
    ds = _ds("redis", "127.0.0.1", 6379)

    with pytest.raises(AppError) as e1:
        await sr.execute_operation(_op("db_query", "GET secret"), ds)
    assert e1.value.status == 400
    assert "内网" in e1.value.message or "允许名单" in e1.value.message

    with pytest.raises(AppError) as e2:
        await sr.run_redis_query(ds, "GET secret", 1000, 10)
    assert e2.value.status == 400


@pytest.mark.asyncio
async def test_redis_respects_port_allowlist_and_denylist(monkeypatch):
    monkeypatch.setattr(
        sr, "_db_outbound_policy",
        lambda: (True, ["10.0.0.0/8:6379"], ["10.0.0.5"], ""),
    )
    # 表内被 denylist 命中的 IP 仍被拦
    with pytest.raises(AppError) as e1:
        await sr.execute_operation(_op("db_query", "GET k"), _ds("redis", "10.0.0.5", 6379))
    assert e1.value.key == "errors.outbound.denylisted"

    # 错误端口（6380 != 6379）被拦
    with pytest.raises(AppError) as e2:
        await sr.execute_operation(_op("db_query", "GET k"), _ds("redis", "10.0.0.8", 6380))
    assert e2.value.key == "errors.outbound.notAllowlisted"


# ---------------------------------------------------------------------------
# 2. Port-scoped allowlist / denylist
# ---------------------------------------------------------------------------


def test_port_scoped_allowlist_ipv4_ipv6_cidr():
    # IPv4:port
    assert assert_host_allowed(
        "127.0.0.1", 3425, allow_private=True, allowlist=["127.0.0.1:3425"]
    ) == "127.0.0.1"
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(
            "127.0.0.1", 3426, allow_private=True, allowlist=["127.0.0.1:3425"]
        )

    # IPv6:port
    assert assert_host_allowed(
        "::1", 8080, allow_private=True, allowlist=["[::1]:8080"]
    ) == "::1"
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(
            "::1", 8081, allow_private=True, allowlist=["[::1]:8080"]
        )

    # CIDR:port
    assert assert_host_allowed(
        "10.1.2.3", 6379, allow_private=True, allowlist=["10.0.0.0/8:6379"]
    ) == "10.1.2.3"
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(
            "10.1.2.3", 6380, allow_private=True, allowlist=["10.0.0.0/8:6379"]
        )


# ---------------------------------------------------------------------------
# 3. Denylist precedence over allowlist and public IPs
# ---------------------------------------------------------------------------


def test_denylist_overrides_allowlist_and_blocks_public_targets(monkeypatch):
    monkeypatch.setattr(
        og, "_resolve_ips",
        lambda h: [ipaddress.ip_address("93.184.216.34")] if h == "evil.example.com" else [ipaddress.ip_address(h)],
    )
    # 公网 IP/域名在黑名单中 -> 拒绝
    with pytest.raises(OutboundBlocked) as e_pub:
        assert_host_allowed(
            "93.184.216.34", 443,
            allow_private=False, allowlist=[], denylist=["93.184.216.34"],
        )
    assert e_pub.value.code == "denylisted"

    with pytest.raises(OutboundBlocked) as e_dom:
        assert_host_allowed(
            "evil.example.com", 443,
            allow_private=False, allowlist=[], denylist=["evil.example.com"],
        )
    assert e_dom.value.code == "denylisted"

    # 内网被 allowlist 网段命中但也在 denylist -> 黑名单优先拒绝
    with pytest.raises(OutboundBlocked) as e_priv:
        assert_host_allowed(
            "10.0.0.1", 8080,
            allow_private=True,
            allowlist=["10.0.0.0/8"],
            denylist=["10.0.0.1"],
        )
    assert e_priv.value.code == "denylisted"


# ---------------------------------------------------------------------------
# 4. Dual-record DNS, IPv6 pinning, IPv4-mapped & NAT64
# ---------------------------------------------------------------------------


def test_dual_record_ipv6_mapped_and_nat64(monkeypatch):
    # 公网 A + 私网 AAAA -> 开关关闭时直接拦；即使只把公网放入 allowlist 仍拦
    monkeypatch.setattr(
        og, "_resolve_ips",
        lambda _h: [ipaddress.ip_address("93.184.216.34"), ipaddress.ip_address("fd00::1")],
    )
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("dual.example", 80, allow_private=True, allowlist=["93.184.216.34"])

    # IPv6 字面量钉住带方括号
    pinned_url, host_hdr, sni = format_pinned_url("https://[::1]:8443/v1", "::1")
    assert pinned_url == "https://[::1]:8443/v1"
    assert host_hdr == "[::1]:8443"
    assert sni is None

    # IPv4-mapped ::ffff:127.0.0.1 / NAT64 64:ff9b::7f00:1 / 隧道与局部前缀包裹公网末 32 位均判为私网拦截
    monkeypatch.setattr(og, "_resolve_ips", lambda h: [ipaddress.ip_address(h)])
    for addr in (
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "64:ff9b:1:7f00:1::0808:0808",
        "2001::0808:0808",
        "2002:7f00:1::1",
        "::0808:0808",
    ):
        with pytest.raises(OutboundBlocked):
            assert_host_allowed(addr, 80, allow_private=False, allowlist=[])

    # ::1/128 在 denylist 与 allowlist 下均可精确匹配，且 ::1 不会被 ::/96 错配成 0.0.0.1
    assert (
        assert_host_allowed("::1", 80, allow_private=True, allowlist=["::1/128"]) == "::1"
    )
    with pytest.raises(OutboundBlocked) as e_v6_deny:
        assert_host_allowed(
            "::1", 80, allow_private=True, allowlist=["::1"], denylist=["::1/128"]
        )
    assert e_v6_deny.value.code == "denylisted"
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("::1", 80, allow_private=True, allowlist=["0.0.0.1"])


# ---------------------------------------------------------------------------
# 5. Malformed inputs + S3 settings validation + S3 SSRF gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_malformed_inputs_and_s3_validation(session):
    for bad in ("http://127.0.0.1.3425/v1", "http://123123123/v1", "http://host:99999/v1", "http://host:0/v1"):
        with pytest.raises(AppError):
            validate_ai_base_url(bad)

    for bad_list in ("0.0.0.0/0", "::/0", "127.0.0.1.3425", "127.0.0.1:0", "127.0.0.1:70000"):
        with pytest.raises(ValueError):
            await set_setting(session, "outbound_allowlist", bad_list, None)

    for bad_key, bad_val in (
        ("storage_s3_endpoint", "ftp://s3.internal"),
        ("storage_s3_endpoint", "http://127.0.0.1:99999"),
        ("storage_s3_endpoint", "http://user:pass@127.0.0.1:9000"),
        ("storage_s3_bucket", "UPPER_BAD"),
        ("storage_s3_region", "bad region!"),
        ("storage_s3_path_prefix", "../escape"),
        ("sqlite_data_dir", "/var/lib/../etc"),
    ):
        with pytest.raises(ValueError):
            await set_setting(session, bad_key, bad_val, None)


@pytest.mark.asyncio
async def test_s3_ssrf_blocks_private_and_uses_trust_env_false(monkeypatch):
    cfg = S3Config(
        endpoint="http://127.0.0.1:9000",
        bucket="simmock",
        access_key="ak",
        secret_key="sk",
    )
    monkeypatch.setattr(
        og, "get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=False, allowlist=(), denylist=()),
    )
    with pytest.raises(StorageConfigError):
        await _s3_put(cfg, "a.png", b"bytes", "image/png")
    with pytest.raises(StorageConfigError):
        async for _ in _s3_get(cfg, "a.png"):
            pass
    with pytest.raises(StorageConfigError):
        await _s3_delete(cfg, "a.png")


# ---------------------------------------------------------------------------
# 6. trust_env=False + AI proxy SSRF at runtime
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trust_env_false_and_ai_runtime_proxy_ssrf(monkeypatch):
    from app.services import ai_assist as ai_mod
    from app.services import storage as st_mod
    from app.template.functions import http_fns

    seen_client_kw: list[dict] = []

    class _FakeSyncClient:
        def __init__(self, **kw):
            seen_client_kw.append(kw)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, *a, **kw):
            return SimpleNamespace(status_code=200, headers={}, text="ok", json=lambda: {})

    monkeypatch.setattr(og, "_resolve_ips", lambda h: [ipaddress.ip_address("93.184.216.34")])
    monkeypatch.setattr(http_fns.httpx, "Client", _FakeSyncClient)
    http_fns.http_request("GET", "http://example.com/ok", timeout=1)
    assert seen_client_kw[-1].get("trust_env") is False
    assert seen_client_kw[-1].get("follow_redirects") is False

    # S3 trust_env=False
    s3_kw: list[dict] = []

    class _FakeAsyncClient:
        def __init__(self, **kw):
            s3_kw.append(kw)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def put(self, *a, **kw):
            return SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr(og, "get_outbound_policy_sync", lambda: OutboundPolicy(True, ("127.0.0.1:9000",), ()))
    monkeypatch.setattr(st_mod.httpx, "AsyncClient", _FakeAsyncClient)
    await _s3_put(S3Config("http://127.0.0.1:9000", "simmock", "ak", "sk"), "k.png", b"x", "image/png")
    assert s3_kw[-1].get("trust_env") is False
    assert s3_kw[-1].get("follow_redirects") is False

    # AI runtime proxy SSRF check
    async def _deny_priv():
        return OutboundPolicy(allow_private=False, allowlist=(), denylist=())

    monkeypatch.setattr(ai_mod, "get_outbound_policy_async", _deny_priv)
    monkeypatch.setattr(
        og, "_resolve_ips",
        lambda h: [ipaddress.ip_address("10.0.0.9" if h == "proxy.internal" else "93.184.216.34")],
    )
    c = ai_mod._client_for("http://proxy.internal:7890", 10)
    with pytest.raises(AppError):
        await ai_mod._pinned_post(c, "https://api.example.com/v1/chat", json={})


# ---------------------------------------------------------------------------
# 7. Non-admin personal AI config end-to-end with unified outbound policy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_admin_personal_ai_unified_policy_end_to_end(session):
    alice = User(username="alice_e2e", password_hash="x", is_admin=False)
    session.add(alice)
    await session.commit()
    hdr = {"Authorization": f"Bearer {create_access_token('alice_e2e')}"}

    await set_setting(session, "outbound_allow_private", "true", None)
    await set_setting(session, "outbound_allowlist", "127.0.0.1:3425", None)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        # 创建公网域名报错验证畸形数字 typo 先被拦截
        bad_typo = await client.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "typo", "base_url": "http://127.0.0.1.3425/v1", "model": "m", "api_key": "sk"},
            headers=hdr,
        )
        assert bad_typo.status_code == 400, bad_typo.text

        # 允许端口 3425 -> 创建成功
        ok = await client.post(
            "/api/v1/users/me/ai-configs",
            json={"name": "local-3425", "base_url": "http://127.0.0.1:3425/v1", "model": "m", "api_key": "sk"},
            headers=hdr,
        )
        assert ok.status_code == 201, ok.text
        cid = ok.json()["id"]

        # 表外端口 3426 -> 拒绝（新增与编辑均拒）
        bad_port = await client.put(
            f"/api/v1/users/me/ai-configs/{cid}",
            json={"base_url": "http://127.0.0.1:3426/v1"},
            headers=hdr,
        )
        assert bad_port.status_code == 400, bad_port.text

        # 编辑期 typo 也拒
        bad_edit_typo = await client.put(
            f"/api/v1/users/me/ai-configs/{cid}",
            json={"base_url": "http://127.0.0.1.3425/v1"},
            headers=hdr,
        )
        assert bad_edit_typo.status_code == 400, bad_edit_typo.text

        # 非管理员依然禁止设置 proxy_url
        bad_proxy = await client.put(
            f"/api/v1/users/me/ai-configs/{cid}",
            json={"proxy_url": "http://127.0.0.1:3425"},
            headers=hdr,
        )
        assert bad_proxy.status_code == 400
        assert bad_proxy.json().get("message_key") == "errors.ai.personalProxyForbidden"


@pytest.mark.asyncio
async def test_explicit_env_false_overrides_legacy_db_in_effective_settings(session, monkeypatch):
    from sqlalchemy import text
    from app.config import get_settings
    from app.services.system_settings import get_effective_settings

    await session.execute(
        text(
            "INSERT INTO simmock_system_settings (`key`, `value`) VALUES ('ai_allow_private_urls', 'true') "
            "ON DUPLICATE KEY UPDATE `value`='true'"
        )
    )
    await session.commit()
    monkeypatch.setenv("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "false")
    get_settings.cache_clear()
    try:
        items = {i["key"]: i for i in await get_effective_settings(session)}
        assert items["outbound_allow_private"]["effective"] is False
        assert items["outbound_allow_private"]["source"] == "env"
        pol = og.get_outbound_policy_sync()
        assert pol.allow_private is False
    finally:
        get_settings.cache_clear()
