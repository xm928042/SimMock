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
        "username=u&password=%2A%2A%2A&ok=1"
    assert redact_query({"token": "t", "page": "1"}) == {"token": "***", "page": "1"}


def test_redact_body_covers_malformed_json_and_plain_text():
    # 解析不了也要兜底，不能因为多一个尾字符就把密码原样落库。
    assert redact_body('{"password": ', {"Content-Type": "application/json"}) == '{"password": '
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
    assert "password=%2A%2A%2A" in form
    assert "api_key=%2A%2A%2A" in form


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
