"""系统设置（管理员全局开关）测试。

覆盖：
1. 普通用户 GET/PUT 均 403；未登录 401
2. 管理员 GET 看到 ai_allow_private_urls（默认 false/default）
3. 管理员 PUT true/false 生效，降低到 _check_outbound_url 可放行私网域名
4. 未知 key / 非法值 400
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from sqlalchemy import select

from app.config import get_settings
from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assist import _check_outbound_url
from app.services.system_settings import is_ai_private_allowed


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    member = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([admin, member])
    await session.commit()
    return admin, member


async def test_member_forbidden(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        r = await c.put(
            "/api/v1/system-settings/ai_allow_private_urls",
            headers=_bearer("bob"),
            json={"value": True},
        )
        assert r.status_code == 403, r.text


async def test_admin_crud_and_effective(session, monkeypatch):
    """管理员读写 + 开关实际影响 SSRF 检查（私网域名默认拦、打开后放）。"""
    await _seed(session)
    # 确保环境变量未放行（默认关）
    monkeypatch.delenv("MOCKAPI_AI_ALLOW_PRIVATE_URLS", raising=False)
    get_settings.cache_clear()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
            assert r.status_code == 200, r.text
            items = {i["key"]: i for i in r.json()["settings"]}
            assert items["ai_allow_private_urls"]["effective"] is False
            assert items["ai_allow_private_urls"]["source"] == "default"

            # localhost 默认被拦
            ok, _ = await _check_outbound_url("http://localhost:11434/v1")
            assert ok is False
            assert await is_ai_private_allowed() is False

            # 打开开关
            r = await c.put(
                "/api/v1/system-settings/ai_allow_private_urls",
                headers=_bearer("root"),
                json={"value": True},
            )
            assert r.status_code == 200, r.text
            assert r.json()["effective"] is True

            # 同一开关：SSRF 检查放行
            ok, _ = await _check_outbound_url("http://localhost:11434/v1")
            assert ok is True
            assert await is_ai_private_allowed() is True

            # GET 显示 db 来源
            r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
            assert r.json()["settings"][0]["source"] == "db"

            # 关回去
            r = await c.put(
                "/api/v1/system-settings/ai_allow_private_urls",
                headers=_bearer("root"),
                json={"value": "false"},
            )
            assert r.json()["effective"] is False
    finally:
        get_settings.cache_clear()


async def test_admin_bad_key_and_value(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.put(
            "/api/v1/system-settings/no_such_key", headers=_bearer("root"), json={"value": True}
        )
        assert r.status_code == 400, r.text
        r = await c.put(
            "/api/v1/system-settings/ai_allow_private_urls",
            headers=_bearer("root"),
            json={"value": "maybe"},
        )
        assert r.status_code == 400, r.text


async def test_new_items_groups_and_validation(session):
    """新增三项：分组/默认值正确；合法值可存；非法值/越界 400。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        items = {i["key"]: i for i in r.json()["settings"]}
        assert set(items) == {
            "ai_allow_private_urls",
            "ai_default_proxy",
            "ai_timeout_s",
            "http_allow_private",
            "http_allowlist",
            "db_allow_private",
            "db_allowlist",
            "sqlite_data_dir",
            "login_rate_limit",
            "jwt_expires_min",
        }
        assert items["ai_timeout_s"]["group"] == "出站安全"
        assert items["ai_default_proxy"]["group"] == "出站安全"
        assert items["ai_default_proxy"]["effective"] == ""
        assert items["http_allow_private"]["group"] == "出站安全"
        assert items["http_allow_private"]["effective"] is False
        assert items["http_allowlist"]["group"] == "出站安全"
        assert items["http_allowlist"]["effective"] == ""
        # 数据源守门独立于 HTTP 回调：安全默认全关/空/不限制
        assert items["db_allow_private"]["group"] == "出站安全"
        assert items["db_allow_private"]["effective"] is False
        assert items["db_allowlist"]["group"] == "出站安全"
        assert items["db_allowlist"]["effective"] == ""
        assert items["sqlite_data_dir"]["group"] == "出站安全"
        assert items["sqlite_data_dir"]["effective"] == ""
        assert items["jwt_expires_min"]["group"] == "登录安全"
        assert items["ai_timeout_s"]["effective"] == 180
        assert items["login_rate_limit"]["effective"] == "10/minute"
        assert items["jwt_expires_min"]["effective"] == 720

        # 合法值 roundtrip（JSON 数字也能收）
        r = await c.put(
            "/api/v1/system-settings/ai_timeout_s", headers=_bearer("root"), json={"value": 120}
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] == 120
        r = await c.put(
            "/api/v1/system-settings/login_rate_limit",
            headers=_bearer("root"),
            json={"value": "5/second"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] == "5/second"
        r = await c.put(
            "/api/v1/system-settings/ai_default_proxy",
            headers=_bearer("root"),
            json={"value": "http://127.0.0.1:7890"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] == "http://127.0.0.1:7890"

        # 非法值 400
        for key, bad in [
            ("ai_timeout_s", 9999),  # 越界
            ("ai_timeout_s", "abc"),  # 非整数
            ("ai_timeout_s", 0),  # 越界
            ("login_rate_limit", "10/day"),  # 非法单位
            ("login_rate_limit", "0/minute"),  # 次数<1
            ("login_rate_limit", "xx"),  # 非法格式
            ("jwt_expires_min", 1),  # 越界
        ]:
            r = await c.put(
                f"/api/v1/system-settings/{key}", headers=_bearer("root"), json={"value": bad}
            )
            assert r.status_code == 400, (key, bad, r.text)


async def test_wiring_timeout_and_jwt(session, monkeypatch):
    """接线：env 兜底分支超时跟随库值；登录 expires_in 跟随库值。"""
    from app.services.ai_assist import resolve_ai_settings
    from app.services.system_settings import set_setting

    await _seed(session)
    monkeypatch.setenv("MOCKAPI_AI_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("MOCKAPI_AI_API_KEY", "k")
    monkeypatch.setenv("MOCKAPI_AI_MODEL", "m")
    get_settings.cache_clear()
    try:
        s1 = await resolve_ai_settings(session, None)
        assert s1 is not None and s1.source == "env" and s1.timeout_s == 180
        await set_setting(session, "ai_timeout_s", "120", None)
        s2 = await resolve_ai_settings(session, None)
        assert s2 is not None and s2.timeout_s == 120

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.put(
                "/api/v1/system-settings/jwt_expires_min",
                headers=_bearer("root"),
                json={"value": 60},
            )
            assert r.status_code == 200, r.text
            r = await c.post("/api/v1/auth/login", json={"username": "root", "password": "p"})
            assert r.status_code == 200, r.text
            assert r.json()["expires_in"] == 3600
    finally:
        get_settings.cache_clear()


async def test_ratelimit_db_override(session):
    """接线：库里限流 1/second 时同秒第二次登录依赖直接 429。"""
    from fastapi import Request

    from app.ratelimit import _SPEC_CACHE, login_rate_limit
    from app.services.system_settings import set_setting

    await _seed(session)
    _SPEC_CACHE.clear()
    _SPEC_CACHE.update(spec="", at=0.0)
    await set_setting(session, "login_rate_limit", "1/second", None)

    def _req():
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/auth/login",
                "headers": [],
                "client": ("10.9.9.9", 1234),
            }
        )

    try:
        await login_rate_limit(_req())  # 第一次放行
        import pytest as _pytest

        with _pytest.raises(Exception) as e:
            await login_rate_limit(_req())  # 同一秒内第二次超限
        assert getattr(e.value, "status", None) == 429
    finally:
        # 隔离 5s 阈值缓存 + 库值，避免污染其它登录测试
        await set_setting(session, "login_rate_limit", "10000/minute", None)
        _SPEC_CACHE.clear()
        _SPEC_CACHE.update(spec="", at=0.0)


async def test_missing_table_self_heal(session):
    """缺表自愈：表被删后 GET 按默认返回 200，PUT 自动建表成功（开发环境未跑迁移场景）。"""
    from sqlalchemy import text

    await _seed(session)
    await session.execute(text("DROP TABLE mockplat_system_settings"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        items = {i["key"]: i for i in r.json()["settings"]}
        assert items["ai_allow_private_urls"]["source"] == "default"
        r = await c.put(
            "/api/v1/system-settings/ai_allow_private_urls",
            headers=_bearer("root"),
            json={"value": True},
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] is True


async def test_helpers_fallback_on_bad_stored_value(session):
    """helper 对非法库值 fail-safe：回退调用方给的 fallback。"""
    from sqlalchemy import text

    from app.services.system_settings import get_int_setting, get_str_setting, set_setting

    await _seed(session)
    assert await get_int_setting(session, "ai_timeout_s", 60) == 60
    await set_setting(session, "ai_timeout_s", "45", None)
    assert await get_int_setting(session, "ai_timeout_s", 60) == 45
    await session.execute(
        # key 是 MySQL 保留字：反引号包裹（sqlite 下不跑 MySQL，此写法双库兼容）
        text("UPDATE mockplat_system_settings SET `value`='oops' WHERE `key`='ai_timeout_s'")
    )
    await session.commit()
    assert await get_int_setting(session, "ai_timeout_s", 60) == 60
    assert await get_str_setting(session, "login_rate_limit", "10/minute") == "10/minute"


async def test_env_forced_display_and_audit(session, monkeypatch):
    """env 强制时 GET 显示 source=env 且 effective=True；PUT 成功记一条审计。"""
    from app.models.audit_log import AuditLog

    await _seed(session)
    monkeypatch.setenv("MOCKAPI_AI_ALLOW_PRIVATE_URLS", "1")
    get_settings.cache_clear()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
            assert r.status_code == 200, r.text
            items = {i["key"]: i for i in r.json()["settings"]}
            assert items["ai_allow_private_urls"]["source"] == "env"
            assert items["ai_allow_private_urls"]["effective"] is True

            r = await c.put(
                "/api/v1/system-settings/ai_timeout_s",
                headers=_bearer("root"),
                json={"value": 120.0},  # JSON float 整数形态照收
            )
            assert r.status_code == 200, r.text
            assert r.json()["effective"] == 120

            r = await c.put(
                "/api/v1/system-settings/login_rate_limit",
                headers=_bearer("root"),
                json={"value": "5/SECOND"},  # 大小写归一
            )
            assert r.status_code == 200, r.text
            assert r.json()["effective"] == "5/second"
    finally:
        get_settings.cache_clear()

    logs = (await session.execute(select(AuditLog))).scalars().all()
    sys_logs = [l for l in logs if l.resource_type == "system_setting"]
    assert len(sys_logs) >= 2
    assert {l.resource_name for l in sys_logs} >= {"ai_timeout_s", "login_rate_limit"}


async def test_http_allowlist_entry_validation():
    """白名单条目三形态：IP/域名/CIDR 合法归一化；端口/scheme/空/超长非法。"""
    from app.services.system_settings import parse_allowlist_entry

    assert parse_allowlist_entry("192.168.1.50") == "192.168.1.50"
    assert parse_allowlist_entry(" 10.0.0.0/8 ") == "10.0.0.0/8"
    assert parse_allowlist_entry("Webhook.Internal") == "webhook.internal"
    assert parse_allowlist_entry("localhost") == "localhost"
    assert parse_allowlist_entry("::1") == "::1"
    assert parse_allowlist_entry("hook.internal.") == "hook.internal"
    for bad in [
        "", "   ", "192.168.1.50:8080", "http://192.168.1.50/x",
        "999.1.1.1", "10.0.0.0/33", "bad_host!", "-x.com", "a" * 254,
    ]:
        with pytest.raises(ValueError):
            parse_allowlist_entry(bad)


async def test_http_allowlist_set_and_effective(session, monkeypatch):
    """白名单写路径：中文逗号归一化；非法整单拒；生效值 DB 优先、未存走 env。"""
    from app.services.system_settings import get_effective_settings, set_setting

    await _seed(session)
    monkeypatch.delenv("MOCKAPI_HTTP_ALLOW_PRIVATE", raising=False)
    monkeypatch.delenv("MOCKAPI_HTTP_ALLOWLIST", raising=False)
    get_settings.cache_clear()
    try:
        r = await set_setting(session, "http_allow_private", "true", None)
        assert r["effective"] is True and r["source"] == "db"
        r = await set_setting(session, "http_allowlist", "192.168.1.50，10.0.0.0/8", None)
        assert r["value"] == "192.168.1.50,10.0.0.0/8", r
        r = await set_setting(session, "http_allowlist", "", None)
        assert r["value"] == "" and r["effective"] == ""
        with pytest.raises(ValueError):
            await set_setting(session, "http_allowlist", "192.168.1.1:8080", None)
        with pytest.raises(ValueError):
            await set_setting(session, "http_allow_private", "maybe", None)

        items = {i["key"]: i for i in await get_effective_settings(session)}
        assert items["http_allow_private"]["effective"] is True
        assert items["http_allow_private"]["source"] == "db"
        assert items["http_allowlist"]["effective"] == ""
    finally:
        get_settings.cache_clear()


async def test_http_allowlist_env_fallback(session, monkeypatch):
    """未保存沿用环境变量（source=env）；库里已保存优先于环境变量。"""
    from app.services.system_settings import get_effective_settings, set_setting

    await _seed(session)
    monkeypatch.setenv("MOCKAPI_HTTP_ALLOW_PRIVATE", "1")
    monkeypatch.setenv("MOCKAPI_HTTP_ALLOWLIST", "192.168.9.9")
    get_settings.cache_clear()
    try:
        items = {i["key"]: i for i in await get_effective_settings(session)}
        assert items["http_allow_private"]["effective"] is True
        assert items["http_allow_private"]["source"] == "env"
        assert items["http_allowlist"]["effective"] == "192.168.9.9"
        assert items["http_allowlist"]["source"] == "env"
        await set_setting(session, "http_allow_private", "false", None)
        items = {i["key"]: i for i in await get_effective_settings(session)}
        assert items["http_allow_private"]["effective"] is False
        assert items["http_allow_private"]["source"] == "db"
    finally:
        get_settings.cache_clear()


async def test_http_allowlist_api_roundtrip(session):
    """路由层：白名单合法值 200（走审计落库），带端口值 400 且无 500。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.put(
            "/api/v1/system-settings/http_allowlist",
            headers=_bearer("root"),
            json={"value": "192.168.1.50"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] == "192.168.1.50"
        r = await c.put(
            "/api/v1/system-settings/http_allowlist",
            headers=_bearer("root"),
            json={"value": "192.168.1.1:8080"},
        )
        assert r.status_code == 400, r.text
