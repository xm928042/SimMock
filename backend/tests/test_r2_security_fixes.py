"""R2 审计修复回归：SSRF 内嵌 IPv4、日志脱敏/孤儿日志、默认 Stub、写权限。"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.log_writer import redact_body, redact_query


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


def test_redact_json_body_nested_and_camel_case():
    """写侧/读侧共用：嵌套 JSON 的敏感键必须整棵子树掩码，普通键保留。"""
    body = json.dumps({
        "user": {"password": "p", "profile": {"refresh_token": "r", "refreshToken": "r2", "name": "n"}},
        "api_key": "k", "ok": 1, "monkey": "not-sensitive",
    })
    out = json.loads(redact_body(body, {"Content-Type": "application/json"}) or "{}")
    assert out["user"]["password"] == "***"
    assert out["user"]["profile"]["refresh_token"] == "***"
    assert out["user"]["profile"]["refreshToken"] == "***"
    assert out["user"]["profile"]["name"] == "n"
    assert out["api_key"] == "***"
    assert out["ok"] == 1
    assert out["monkey"] == "not-sensitive"


def test_redact_form_body_and_query():
    assert redact_body("username=u&password=p&ok=1",
                       {"content-type": "application/x-www-form-urlencoded"}) == \
        "username=u&password=***&ok=1"
    assert redact_query({"token": "t", "page": "1"}) == {"token": "***", "page": "1"}


def test_redact_body_covers_malformed_json_and_plain_text():
    # 解析不了也要兜底，不能因为多一个尾字符就把密码原样落库。
    assert redact_body('{"password": ', {"Content-Type": "application/json"}) == '{"password": ***'
    assert redact_body("password=p&ok=1", {"Content-Type": "text/plain"}) == "password=***&ok=1"
    assert redact_body(
        '{"password":"p"} trailing', {"Content-Type": "application/json"}
    ) == '{"password":"***"} trailing'
    # 不声明 JSON 也要按结构脱敏，防 Content-Type 绕过
    assert json.loads(redact_body('{"password":"p"}', {"Content-Type": "text/plain"}))["password"] == "***"


def test_redact_covers_standard_auth_headers_and_multipart():
    from app.services.log_writer import _sensitive_name

    for name in ("X-Auth", "X-Signature", "X-AccessToken", "X-CSRFToken",
                 "X-Amz-Signature", "X-Auth-Key", "accessKeyId", "sig", "key"):
        assert _sensitive_name(name), name
    for name in ("X-Trace", "Content-Type", "monkey", "keyboard", "x-client-id"):
        assert not _sensitive_name(name), name
    body = (
        '--B\r\nContent-Disposition: form-data; name="password"\r\n\r\n'
        'MULTIPART_PW\r\n--B--'
    )
    out = redact_body(body, {"Content-Type": "multipart/form-data; boundary=B"})
    assert "MULTIPART_PW" not in out
    assert "***" in out


def test_deeply_nested_json_does_not_recurse_forever():
    # R3 P0：~1000 层嵌套（约 2KB）曾抛 RecursionError，让 mock 500 且丢日志。
    from app.services.log_writer import _build_payload

    body = "[" * 1200 + "]" * 1200
    payload = _build_payload(
        project_id=1, api_id=1, api_name="a", example_id=None,
        example_name=None, request_method="POST", request_path="/x",
        request_headers={"Content-Type": "application/json"},
        request_query=None, request_body=body, response_status=200,
        response_headers=None, response_body=body, latency_ms=1,
        client_ip=None, matched_rule=None, delay_ms=None,
        steps_detail=None, upstream_refs=None,
    )
    assert payload["request_body"] is not None
    assert len(payload["request_body"]) < 10_000


async def _user(session, name: str, *, admin: bool = False) -> User:
    u = User(username=name, password_hash=hash_password("p"), is_admin=admin)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def _project(session, owner: User, code: str, *, public: bool = False) -> Project:
    p = Project(code=code, name=code, owner_id=owner.id, is_public=public)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


def test_redact_multipart_and_standard_auth_headers():
    multipart = (
        '--B\r\nContent-Disposition: form-data; name="username"\r\n\r\nu\r\n'
        '--B\r\nContent-Disposition: form-data; name="password"\r\n\r\nsecret\r\n--B--'
    )
    out = redact_body(multipart, {"Content-Type": "multipart/form-data; boundary=B"})
    assert "secret" not in out
    assert "username" in out and "***" in out
    # 标准鉴权头名（R3 P1：x-auth/x-signature/x-accesstoken 之前全明文）
    from app.services.log_writer import _sensitive_name

    for name in ("x-auth", "x-signature", "x-accesstoken", "x-aws-signature",
                 "x-csrftoken", "accessKeyId", "X-Amz-Signature"):
        assert _sensitive_name(name) is True, name
    assert _sensitive_name("monkey") is False
    assert _sensitive_name("X-Trace") is False


def test_redact_deep_nested_json_does_not_crash():
    # R3 P0：深度 1200 的 JSON 曾 RecursionError 导致整条日志（含明细）丢失
    body = '{"a":' * 1200 + "1" + "}" * 1200
    out = redact_body(body, {"Content-Type": "application/json"})
    # 深度保护会把超深子树折叠成 ***，关键是"不抛异常、不丢整条日志"
    assert out is not None and "***" in out


def test_redact_body_json_and_form():
    body = json.dumps({
        "username": "u", "password": "p",
        "nested": {"access_token": "t", "keep": 1},
    })
    out = json.loads(redact_body(body, {"content-type": "application/json"}))
    assert out["password"] == "***"
    assert out["nested"]["access_token"] == "***"
    assert out["nested"]["keep"] == 1
    form = redact_body(
        "username=u&password=p&api_key=k",
        {"content-type": "application/x-www-form-urlencoded"},
    )
    assert "password=***" in form
    assert "api_key=***" in form


@pytest.mark.asyncio
async def test_log_detail_redacts_legacy_headers_and_body(session):
    owner = await _user(session, "log-owner")
    project = await _project(session, owner, "log-redact")
    log = RequestLog(
        project_id=project.id, request_method="POST", request_path="/x",
        request_headers={
            "Authorization": "Bearer secret", "Cookie": "sid=1",
            "Content-Type": "application/json", "X-Trace": "keep",
        },
        request_query={"token": "q-secret", "q": "ok"},
        request_body='{"password":"p","ok":1}',
        response_status=200,
        response_headers={"Set-Cookie": "sid=1", "Content-Type": "application/json"},
        response_body='{"access_token":"t","ok":2}',
        latency_ms=1,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("log-owner"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["request_headers"]["Authorization"] == "***"
    assert body["request_headers"]["Cookie"] == "***"
    assert body["request_headers"]["X-Trace"] == "keep"
    assert body["request_query"]["token"] == "***"
    assert json.loads(body["request_body"])["password"] == "***"
    assert body["response_headers"]["Set-Cookie"] == "***"
    assert json.loads(body["response_body"])["access_token"] == "***"
    assert "response_body_raw" not in body


@pytest.mark.asyncio
async def test_orphan_log_only_admin(session):
    await _user(session, "orphan-user")
    await _user(session, "orphan-admin", admin=True)
    log = RequestLog(
        project_id=None, request_method="GET", request_path="/missing",
        request_headers={"Authorization": "Bearer leaked"}, latency_ms=1,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("orphan-user"))).status_code == 404
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("orphan-admin"))
    assert r.status_code == 200, r.text
    assert r.json()["request_headers"]["Authorization"] == "***"


@pytest.mark.asyncio
async def test_recording_replaces_old_default(session):
    owner = await _user(session, "rec-owner")
    project = await _project(session, owner, "rec-default")
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    old = ApiExample(api_id=api.id, name="old", status_code=200,
                     response_body="old", is_default=True)
    session.add(old)
    log = RequestLog(
        project_id=project.id, api_id=api.id, request_method="GET",
        request_path="/x", response_status=200,
        # 展示副本已脱敏，录制必须取 raw 副本（R3 P1-2：不能把 *** 写进 Stub）。
        response_body='{"access_token":"***","ok":1}',
        response_body_raw='{"access_token":"real-secret","ok":1}',
        response_headers={"Content-Type": "application/json"}, latency_ms=1,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/logs/{log.id}/to-example",
            headers=_bearer("rec-owner"),
        )
    assert r.status_code == 200, r.text
    api_id = api.id
    # 接口里已 commit，当前测试 session 的 identity map 还缓存着旧值
    session.expire_all()
    rows = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api_id)
    )).scalars().all()
    defaults = [e for e in rows if e.is_default]
    assert len(defaults) == 1
    assert defaults[0].id == r.json()["id"]
    # 录制必须用 raw，不能把 *** 写进 Stub
    assert json.loads(defaults[0].response_body) == {
        "access_token": "real-secret", "ok": 1
    }
    assert "***" not in defaults[0].response_body


@pytest.mark.asyncio
async def test_public_guest_cannot_use_ai_or_bank_writes(session):
    owner = await _user(session, "pub-owner")
    await _user(session, "pub-stranger")
    project = await _project(session, owner, "pub-write", public=True)
    ds = DataSource(project_id=project.id, name="d", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="x", username="u",
                    password_enc="x")
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r_ai = await c.post(
            f"/api/v1/projects/{project.id}/ai-bindings",
            headers=_bearer("pub-stranger"),
            json={"name": "x", "base_url": "https://1.1.1.1", "api_key": "k", "model": "m"},
        )
        r_test = await c.post(
            f"/api/v1/projects/{project.id}/datasources/{ds.id}/test",
            headers=_bearer("pub-stranger"),
        )
    assert r_ai.status_code == 403, r_ai.text
    assert r_test.status_code == 403, r_test.text


@pytest.mark.asyncio
async def test_concurrent_default_example_creation_no_deadlock(session):
    """R3 实测 12 并发 9×500：默认清理必须先锁父 API、再单条 UPDATE。"""
    import asyncio

    owner = await _user(session, "concurrent-default")
    project = await _project(session, owner, "concurrent-default")
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    api_id = api.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        responses = await asyncio.gather(*(
            c.post(
                f"/api/v1/apis/{api_id}/examples",
                headers=_bearer("concurrent-default"),
                json={"name": f"v{i}", "is_default": True},
            )
            for i in range(12)
        ))
    assert [r.status_code for r in responses] == [201] * 12, [
        r.text for r in responses
    ]

    session.expire_all()
    rows = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api_id)
    )).scalars().all()
    assert len([e for e in rows if e.is_default]) == 1


def test_public_key_is_not_over_redacted():
    """R4 P2-2：public_key 是公钥，不是秘密；author 也不能因含 auth 被误伤。"""
    from app.services.log_writer import _sensitive_name

    assert _sensitive_name("public_key") is False
    assert _sensitive_name("author") is False
    assert _sensitive_name("api_key") is True
    out = json.loads(redact_body(
        '{"author":"bob","public_key":"pk-123","api_key":"secret"}',
        {"content-type": "application/json"},
    ))
    assert out["author"] == "bob"
    assert out["public_key"] == "pk-123"
    assert out["api_key"] == "***"


def test_recordable_headers_drop_masked_and_sensitive():
    from app.routers.logs import _recordable_headers

    out = _recordable_headers({
        "Content-Type": "application/json",
        "Set-Cookie": "sid=1",
        "X-Trace": "***",
        "X-Request-Id": "ok",
    })
    assert out == {"Content-Type": "application/json", "X-Request-Id": "ok"}


@pytest.mark.asyncio
async def test_public_project_logs_require_real_membership(session):
    owner = await _user(session, "log-public-owner")
    await _user(session, "log-public-stranger")
    project = await _project(session, owner, "log-public", public=True)
    log = RequestLog(
        project_id=project.id, request_method="GET", request_path="/x",
        request_headers={"Authorization": "Bearer secret"}, latency_ms=1,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r_list = await c.get(
            f"/api/v1/projects/{project.id}/logs",
            headers=_bearer("log-public-stranger"),
        )
        r_detail = await c.get(
            f"/api/v1/logs/{log.id}", headers=_bearer("log-public-stranger")
        )
    assert r_list.status_code == 403, r_list.text
    assert r_detail.status_code == 403, r_detail.text


@pytest.mark.asyncio
async def test_ai_config_list_hides_other_projects(session):
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    owner = await _user(session, "ai-cfg-owner")
    await _user(session, "ai-cfg-stranger")
    project = await _project(session, owner, "ai-cfg")
    cfg = AIConfig(
        scope="project", project_id=project.id, name="private-cfg",
        base_url="https://1.1.1.1", api_key_enc=encrypt_secret("k"), model="m",
    )
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        stranger = await c.get("/api/v1/ai-configs", headers=_bearer("ai-cfg-stranger"))
        owner_resp = await c.get("/api/v1/ai-configs", headers=_bearer("ai-cfg-owner"))
    assert stranger.status_code == 200, stranger.text
    assert cfg.id not in {row["id"] for row in stranger.json()}
    assert cfg.id in {row["id"] for row in owner_resp.json()}


@pytest.mark.asyncio
async def test_ai_binding_rejects_private_proxy(session):
    owner = await _user(session, "proxy-owner")
    project = await _project(session, owner, "proxy-private")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/ai-bindings",
            headers=_bearer("proxy-owner"),
            json={
                "name": "p", "base_url": "https://1.1.1.1", "api_key": "k",
                "model": "m", "proxy_url": "http://127.0.0.1:9",
            },
        )
    assert r.status_code == 400, r.text
    assert "出口代理" in r.text


@pytest.mark.asyncio
async def test_log_to_example_rejects_not_matched(session):
    owner = await _user(session, "nm-owner")
    project = await _project(session, owner, "not-matched")
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    log = RequestLog(
        project_id=project.id, api_id=api.id, matched_rule="not_matched",
        request_method="GET", request_path="/x", response_status=406,
        response_body="{}", response_body_raw="{}", latency_ms=1,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/logs/{log.id}/to-example",
            headers=_bearer("nm-owner"),
        )
    assert r.status_code == 400, r.text
    assert "未命中" in r.text


def test_redact_r4_bypass_matrix():
    """R4 P1-1：单引号/中文键/XML/multipart 大写 Boundary/无引号 name/LF 全要掩码。"""
    cases = [
        ("{'user':'bob','password':'S3CRET'}", "application/json"),
        ('{"用户名":"bob","密码":"S3CRET"}', "application/json"),
        ("<login><user>bob</user><password>S3CRET</password></login>", "text/xml"),
        (
            '--B\r\nContent-Disposition: form-data; name="password"\r\n\r\n'
            "S3CRET\r\n--B--",
            "multipart/form-data; Boundary=B",
        ),
        (
            "--B\r\nContent-Disposition: form-data; name=password\r\n\r\n"
            "S3CRET\r\n--B--",
            "multipart/form-data; boundary=B",
        ),
        (
            '--B\nContent-Disposition: form-data; name="password"\n\n'
            "S3CRET\n--B--",
            "multipart/form-data; boundary=B",
        ),
    ]
    for body, ctype in cases:
        out = redact_body(body, {"Content-Type": ctype})
        assert "S3CRET" not in out, (ctype, out)
        assert "***" in out, (ctype, out)


def test_redact_steps_detail_masks_urls_errors_and_sql():
    from app.schemas.log import normalize_steps_detail
    from app.services.log_writer import redact_steps_detail

    raw = {"pre": [{
        "url": "https://cbuser:cbpass@example.com/x?api_key=AKIA_STEP_LEAK",
        "error": "connect cbuser:cbpass failed",
        "sql_trunc": "UPDATE t SET password=STEP_SQL_LEAK WHERE id=1",
    }]}
    out = redact_steps_detail(normalize_steps_detail(raw))
    text = json.dumps(out, ensure_ascii=False)
    for secret in ("cbpass", "AKIA_STEP_LEAK", "STEP_SQL_LEAK"):
        assert secret not in text
    assert "***" in text


def test_redact_body_covers_array_nested_json_and_rfc5987_multipart():
    out = json.loads(redact_body(
        '["password=ARR", {"payload": "{\\"password\\":\\"DOUBLE\\"}"}]',
        {"Content-Type": "application/json"},
    ))
    assert "ARR" not in json.dumps(out)
    assert "DOUBLE" not in json.dumps(out)
    body = (
        "--B\r\nContent-Disposition: form-data; name*=UTF-8''password\r\n\r\n"
        "MP_STAR\r\n--B--"
    )
    assert "MP_STAR" not in redact_body(body, {"Content-Type": "multipart/form-data; boundary=B"})
    body2 = (
        "--B\r\nContent-Disposition: form-data; name=\"data\"\r\n"
        "Content-Type: application/json\r\n\r\n"
        '{"password":"MP_JSON"}\r\n--B--'
    )
    assert "MP_JSON" not in redact_body(body2, {"Content-Type": "multipart/form-data; boundary=B"})


def test_redact_query_code_and_referer_header():
    from app.services.log_writer import redact_request_headers

    assert redact_query({"code": "ABC123", "code2": "200"}) == {"code": "***", "code2": "200"}
    out = redact_request_headers({
        "Referer": "https://x.test/cb?token=REF_SECRET",
        "X-Trace": "ok",
    })
    assert "REF_SECRET" not in str(out)
    assert out["X-Trace"] == "ok"


def test_csv_cell_formula_injection_is_escaped():
    from app.routers.logs import _csv_cell

    for value in ("=cmd|' /C calc'!A0", "+1+1", "-2+3", "@SUM(A1)", "\t=1"):
        assert str(_csv_cell(value)).startswith("'")
    assert _csv_cell("normal") == "normal"


def test_redact_url_fails_closed_on_unparsable_url():
    from app.utils.redact import redact_url

    out = redact_url("https://cbuser:cbpass@exa mple.com/x?api_key=URL_LEAK")
    assert "cbpass" not in out and "URL_LEAK" not in out


@pytest.mark.asyncio
async def test_private_ai_proxy_rejected(monkeypatch):
    """R4 P1-4：proxy_url 也过 SSRF 门，不能拿它当内网跳板。"""
    import ipaddress

    from app.errors import AppError
    from app.routers.ai_assist import _assert_proxy_outbound
    from app.services import ai_assist as ai_mod
    from app.services import system_settings

    async def _deny():
        return False

    monkeypatch.setattr(system_settings, "is_ai_private_allowed", _deny)
    monkeypatch.setattr(
        ai_mod, "_resolve_ips", lambda host: [ipaddress.ip_address("10.0.0.5")]
    )
    with pytest.raises(AppError):
        await _assert_proxy_outbound("http://10.0.0.5:6379")


def test_redact_text_keeps_schema_labels_but_masks_credentials():
    """R5 全量回归：required:false 不是凭据，不能被 user:pass 规则误掩码。"""
    from app.utils.redact import redact_text

    msg = redact_text("在步骤上设 required:false + fallback 兜底，connect cbuser:cbpass failed")
    assert "required:false" in msg
    assert "cbpass" not in msg


async def test_pinned_post_pins_https_with_sni_and_http(monkeypatch):
    """R6 P2：无代理时 https 也要钉 IP，用 Host + sni 扩展保留证书校验。"""
    import ipaddress

    from app.services import ai_assist as ai_mod
    from app.services import system_settings

    class _C:
        def __init__(self, via_proxy=False):
            self.urls = []
            self.kwargs = []
            # _url_uses_proxy 的判据是 mode（explicit/env/None），旧布尔标记只
            # 表示「环境里有代理变量」，无法区分 HTTPS 目标是否真走代理。
            self._mockapi_via_proxy = via_proxy
            self._mockapi_proxy_mode = "explicit" if via_proxy else None

        async def post(self, url, **kwargs):
            self.urls.append(url)
            self.kwargs.append(kwargs)
            return url

    async def _allow():
        return True

    monkeypatch.setattr(system_settings, "is_ai_private_allowed", _allow)
    monkeypatch.setattr(
        ai_mod, "_resolve_ips", lambda host: [ipaddress.ip_address("127.0.0.1")]
    )
    c = _C()
    await ai_mod._pinned_post(c, "https://api.example.com/v1/chat", json={})
    await ai_mod._pinned_post(c, "http://api.example.com/v1/chat", json={})
    assert c.urls[0] == "https://127.0.0.1/v1/chat"
    assert c.kwargs[0]["headers"]["Host"] == "api.example.com"
    assert c.kwargs[0]["extensions"] == {"sni_hostname": "api.example.com"}
    assert c.urls[1] == "http://127.0.0.1/v1/chat"

    proxied = _C(via_proxy=True)
    await ai_mod._pinned_post(proxied, "https://api.example.com/v1/chat", json={})
    assert proxied.urls[0] == "https://api.example.com/v1/chat"
    assert c.urls[1] == "http://127.0.0.1/v1/chat"


def test_redact_text_masks_chinese_keys_and_query_embedded():
    from app.services.log_writer import redact_query
    from app.utils.redact import redact_text

    assert "SECRET123" not in redact_text("连接失败 密码=SECRET123 其他")
    assert "SECRET123" not in redact_text("Authorization: Bearer SECRET123")
    assert redact_query({"q": "password=SECRET123"})["q"].find("SECRET123") < 0
    # 正常业务值不能被误伤
    assert redact_text("X-Tag=ABC") == "X-Tag=ABC"


def test_redact_multipart_json_part_without_content_type():
    from app.services.log_writer import redact_body

    body = (
        "--B\r\nContent-Disposition: form-data; name=\"data\"\r\n\r\n"
        '{"password":"SECRET123","user":"alice"}\r\n--B--\r\n'
    )
    out = redact_body(body, {"Content-Type": "multipart/form-data; boundary=B"})
    assert "SECRET123" not in out
    assert "alice" in out


def test_redact_text_does_not_mask_normal_sql_or_schema_labels():
    """R6 P2-3：value/items/response 是正常文案/SQL 词，不能一律打码。"""
    from app.utils.redact import redact_text

    assert redact_text("SELECT * FROM t WHERE value = 100") == (
        "SELECT * FROM t WHERE value = 100"
    )
    assert redact_text("items: 20") == "items: 20"
    assert redact_text("response: 200 OK") == "response: 200 OK"
    assert "value=SECRET-TOKEN" not in redact_text("?value=SECRET-TOKEN")


def test_redact_text_masks_quoted_json_and_bare_bearer():
    """R6 P3-2/P3-3：JSON 引号键、裸 Bearer 也要掩码。"""
    from app.utils.redact import redact_text

    assert "SECRET123" not in redact_text('{"password":"SECRET123"}')
    assert "S1" not in redact_text('{"密码":"S1"}')
    assert "SECRET123" not in redact_text("X-Custom: Bearer SECRET123")


@pytest.mark.asyncio
async def test_pinned_get_checks_private_before_https_and_pins(monkeypatch):
    """R6 P2-2：GET 的私网复检不能因 https 早退而跳过。"""
    import ipaddress

    from app.errors import AppError
    from app.services import ai_assist as ai_mod
    from app.services import system_settings

    class _C:
        def __init__(self):
            self.urls = []
            self.kwargs = []

        async def get(self, url, **kwargs):
            self.urls.append(url)
            self.kwargs.append(kwargs)
            return url

    async def _deny():
        return False

    monkeypatch.setattr(system_settings, "is_ai_private_allowed", _deny)
    monkeypatch.setattr(
        ai_mod, "_resolve_ips", lambda host: [ipaddress.ip_address("10.0.0.5")]
    )
    with pytest.raises(AppError):
        await ai_mod._pinned_get(_C(), "https://evil.example.com/v1/models")

    async def _allow():
        return True

    monkeypatch.setattr(system_settings, "is_ai_private_allowed", _allow)
    monkeypatch.setattr(
        ai_mod, "_resolve_ips", lambda host: [ipaddress.ip_address("127.0.0.1")]
    )
    c = _C()
    await ai_mod._pinned_get(c, "https://api.example.com/v1/models")
    assert c.urls[0] == "https://127.0.0.1/v1/models"
    assert c.kwargs[0]["extensions"] == {"sni_hostname": "api.example.com"}


def test_redact_query_masks_sign_xsign_hash_but_not_design():
    """R6 P3-2：sign/x_sign/hash 是签名类凭据，design 不能被 sign 子串误伤。"""
    from app.services.log_writer import redact_query

    out = redact_query({
        "sign": "9f8e7d6c", "x_sign": "Zm9v", "hash": "d41d8cd9",
        "design": "ok", "sig": "abc",
    })
    assert out["sign"] == "***"
    assert out["x_sign"] == "***"
    assert out["hash"] == "***"
    assert out["sig"] == "***"
    assert out["design"] == "ok"


def test_redact_url_covers_x_sign_hash_array_and_matrix_params():
    """R7 P2：x_sign/hash 与 sign[]/;sign= 变体也要掩码。"""
    from app.utils.redact import redact_url

    out = redact_url(
        "https://h.example/pay?x_sign=XS_LEAK&hash=H_LEAK&sign[]=ARR_LEAK&design=ok"
    )
    assert "XS_LEAK" not in out
    assert "H_LEAK" not in out
    assert "ARR_LEAK" not in out
    assert "design=ok" in out
    matrix = redact_url("https://h.example/p;sign=MATRIX_LEAK;x=1")
    assert "MATRIX_LEAK" not in matrix


def test_redact_query_masks_x_csrftoken():
    from app.services.log_writer import redact_query

    assert redact_query({"x-csrftoken": "CSRF_SECRET"})["x-csrftoken"] == "***"


def test_parse_body_deep_json_does_not_raise_recursion_error():
    """R13 P1：match_body 的 50KB 嵌套 JSON 不能从 match_request 逃逸成 500。"""
    from app.services.mock_router import _parse_body

    body = ("[" * 25000) + ("]" * 25000)
    parsed, fmt = _parse_body(body)
    assert parsed is None
    # 50KB 嵌套 JSON 超过解析深度后按文本处理，不能抛 RecursionError。
    assert fmt == "text"
