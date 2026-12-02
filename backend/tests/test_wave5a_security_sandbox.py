"""Wave 5A 第二轮高危扫描回归测试（D-1~D-7, F-1/F-2/F-4）。"""
from __future__ import annotations

import asyncio
import math
import uuid
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from app import ratelimit
from app.db import SessionLocal
from app.errors import AppError
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, decode_token_claims, hash_password
from app.services import fallback_proxy, outbound_guard as og
from app.services.confirm_token import issue as issue_token
from app.services.ai_assistant.write_actions import confirm_and_delete_targets
from app.services.http_body import HttpBodyPlan
from app.services.project_var_writeback import upsert_project_writes
from app.services.step_runner import _http_request_sync, run_db_query, validate_readonly_sql
from app.services.system_settings import set_setting
from app.template import engine as tpl_renderer
from app.template.errors import TemplateRenderError
from app.template.functions import http_fns


def test_d1_sandbox_blocks_str_format_and_format_map_attr_escape():
    """D-1 (P0)：str.format / format_map 不得绕过 Jinja2 SandboxedFormatter 读取 __globals__ 等私有属性。"""
    def _now():
        return "2026"

    ctx = {"now": _now, "secret_var": "topsecret"}
    for expr in (
        '{"{0.__globals__}".format(now)}',
        '{"{0.__class__.__mro__}".format("abc")}',
        '{"{0.__globals__}".format_map([now])}',
    ):
        tpl = "$" + expr
        with pytest.raises(TemplateRenderError):
            tpl_renderer.render_text(tpl, ctx)

    # 正常 str.format / format_map 仍然可用
    assert tpl_renderer.render_text('${"hi {0}".format("world")}', ctx) == "hi world"
    assert tpl_renderer.render_text('${"{k}".format_map({"k": "ok"})}', ctx) == "ok"


def test_d2_rejects_huge_width_across_all_format_syntaxes():
    """D-2 (P1)：format / format_map / 嵌套动态宽度 / %*s / %*.Nf / %(k)Ns / |format 全部毫秒级拒绝 OOM。"""
    from app.template.sandbox import find_syntax_error

    bad_templates = [
        '${"{:>1000000000}".format("x")}',
        '${"{1:>1000000000}".format("a", "x")}',
        '${"{0!s:>1000000000}".format("x")}',
        '${"{0:>{1}}".format("x", 1000000000)}',
        '${"{a:>1000000000}".format_map({"a": "x"})}',
        '${"%*s" % (1000000000, "x")}',
        '${"%*.1000000000f" % (10, 1.0)}',
        '${"%*.*f" % (10, 1000000000, 1.0)}',
        '${("%" + "*s") % (1000000000, "x")}',
        '${"%(a)1000000000s" % {"a": "x"}}',
        '${"%*s"|format(1000000000, "x")}',
        '${"%*.1000000000f"|format(10, 1.0)}',
    ]
    for tpl in bad_templates:
        with pytest.raises(TemplateRenderError) as exc_info:
            tpl_renderer.render_text(tpl, {})
        assert exc_info.value.code in ("expression_error", "sandbox_violation"), (tpl, exc_info.value.code)

    assert find_syntax_error('"%*s" % (1000000000, "x")') is not None
    assert find_syntax_error('"%*.1000000000f" % (10, 1.0)') is not None
    assert find_syntax_error('("%*s" % (1000000000, "x")) ~ ""') is not None
    assert find_syntax_error('("%" ~ "*s") % (1000000000, "x")') is not None


@pytest.mark.asyncio
async def test_d3_fallback_non_latin1_header_and_recorded_stub_no_ssti(session, monkeypatch):
    """D-3 (P1)：上游返回非 Latin-1 头不抛 500；record_misses=True 录制含 ${...} 正文回放时不执行模板。"""
    from httpx import ASGITransport, AsyncClient
    from app.main import app

    cleaned = fallback_proxy._response_headers(
        httpx.Headers(
            [(b"content-type", b"application/json"), (b"x-bad", "中文头".encode("utf-8")), (b"x-ok", b"ascii")],
            encoding="utf-8",
        )
    )
    assert "x-bad" not in {k.lower() for k in cleaned} and cleaned["x-ok"] == "ascii"

    u = User(username=f"d3_{uuid.uuid4().hex[:8]}", password_hash=hash_password("p"))
    session.add(u)
    await session.flush()
    p = Project(
        code=f"d3-{uuid.uuid4().hex[:6]}",
        name="d3",
        owner_id=u.id,
        fallback_upstream={"enabled": True, "base_url": "https://up.example", "timeout_s": 5},
        record_misses=True,
    )
    session.add(p)
    await session.flush()
    api = Api(project_id=p.id, method="GET", path="/items", match_type="exact")
    session.add(api)
    await session.commit()

    payload_with_ssti = b'{"v":"${1+1}","secret":"${"{0.__globals__}".format("a")}"}'

    async def fake_forward(*a, **kw):
        return fallback_proxy.ProxyResult(
            200,
            {"Content-Type": "application/json"},
            payload_with_ssti,
        )

    monkeypatch.setattr("app.routers.mock.forward", fake_forward)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.get(f"/mock/{p.code}/items")
        r2 = await client.get(f"/mock/{p.code}/items")
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.text == payload_with_ssti.decode("utf-8")

    # 通过共用 service（如 AI api_example.update，track_headers=False）编辑正文后必须清除 is_recorded 与审计快照
    from sqlalchemy import select
    from app.schemas.example import ExampleUpdate
    from app.services.example_service import apply_example_update

    rec_ex = (await session.execute(select(ApiExample).where(ApiExample.api_id == api.id))).scalar_one()
    assert rec_ex.is_recorded is True
    _sb, snapshot_after, body_changed, _ = await apply_example_update(
        session, example=rec_ex, update=ExampleUpdate(response_body='{"v":"${1+1}"}'), user=u, track_headers=False,
    )
    assert body_changed is True
    assert rec_ex.is_recorded is False and snapshot_after["is_recorded"] is False
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r3 = await client.get(f"/mock/{p.code}/items")
    assert r3.status_code == 200 and r3.json() == {"v": 2}


def test_d4_validate_readonly_sql_blocks_select_into():
    """D-4 (P1)：Postgres SELECT ... INTO 建表及 MySQL INTO @var 均被只读闸门拦截。"""
    with pytest.raises(AppError):
        validate_readonly_sql("SELECT * INTO evil_table FROM users", db_type="postgres")
    with pytest.raises(AppError):
        validate_readonly_sql("WITH c AS (SELECT 1 AS a) SELECT * INTO evil FROM c", db_type="postgres")
    with pytest.raises(AppError):
        validate_readonly_sql("SELECT id INTO @x FROM users LIMIT 1", db_type="mysql")
    assert validate_readonly_sql("SELECT id, name FROM users LIMIT 5", db_type="postgres").startswith("SELECT")


def test_d5_http_fns_and_step_runner_stream_truncate_and_clamp_timeout(monkeypatch):
    """D-5 (P1)：http_fns 与 _http_request_sync 真客户端走流式截断，超大体不读全包，timeout 被钳制。"""
    import ipaddress

    monkeypatch.setattr("app.services.outbound_guard._resolve_ips", lambda h: [ipaddress.ip_address("8.8.8.8")])
    monkeypatch.setattr(og, "get_outbound_policy_sync", lambda: og.OutboundPolicy(allow_private=False, allowlist=(), denylist=()))

    seen_timeout: dict[str, float] = {}
    big_chunk = b"a" * 600_000  # 3 chunks -> 1.8MB for step_runner (limit 1MB); 5 chunks -> 3MB for http_fns

    def _stream_handler(request: httpx.Request) -> httpx.Response:
        seen_timeout["t"] = request.extensions.get("timeout", {}).get("read", 0)
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            content=big_chunk * 5,
            request=request,
        )

    orig_client_cls = http_fns._ORIG_SYNC_CLIENT

    class _StreamTransportClient(orig_client_cls):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(_stream_handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(http_fns, "httpx", SimpleNamespace(
        Client=_StreamTransportClient,
        TimeoutException=httpx.TimeoutException,
        HTTPError=httpx.HTTPError,
        InvalidURL=httpx.InvalidURL,
    ))
    monkeypatch.setattr(http_fns, "_ORIG_SYNC_CLIENT", _StreamTransportClient)

    res, err, _ = http_fns._request_attempt("GET", "http://example.com/big", timeout=9999.0)
    assert err is None and res is not None
    assert len(res["text"]) == http_fns._MAX_HTTP_RESPONSE_BYTES
    assert seen_timeout["t"] <= 30.0

    # 同样测试 step_runner._http_request_sync 截断 1MB 且标记 truncated=True
    monkeypatch.setattr("app.services.step_runner._ORIG_SYNC_CLIENT", _StreamTransportClient)
    monkeypatch.setattr("app.services.step_runner.httpx.Client", _StreamTransportClient)
    op = BankOperation(id=1, name="big-http", http_method="GET", http_url="http://example.com/big")
    out = _http_request_sync(op, 5.0, HttpBodyPlan())
    assert out["truncated"] is True
    assert len(out["body"]) == 1_000_000
    # F-5：非法 charset 不得抛 LookupError 500，回退 utf-8
    assert http_fns._normalize_bytes(200, {}, b"hello", "bogus-charset-xyz")["text"] == "hello"


@pytest.mark.asyncio
async def test_d6_project_var_writeback_deterministic_order(session):
    """D-6 (P2)：乱序多变量写回按槽位与名称确定性落库不丢写。"""
    u = User(username=f"d6_{uuid.uuid4().hex[:8]}", password_hash=hash_password("p"))
    session.add(u)
    await session.flush()
    p = Project(code=f"d6-{uuid.uuid4().hex[:6]}", name="d6", owner_id=u.id)
    session.add(p)
    await session.commit()

    await upsert_project_writes(
        session,
        p.id,
        {
            "zeta": {"value": "1", "scope": "global"},
            "Alpha": {"value": "2", "scope": "global"},
            "mid": {"value": "3", "scope": "global"},
        },
    )
    # 乱序更新验证
    await upsert_project_writes(
        session,
        p.id,
        {
            "alpha": {"value": "22", "scope": "global"},
            "zeta": {"value": "11", "scope": "global"},
        },
    )
    from app.services.bank_vars import load_bank_vars

    g, _i = await load_bank_vars(session, p.id, None)
    assert g["zeta"] == "11" and g["mid"] == "3" and (g.get("Alpha") == "22" or g.get("alpha") == "22")


@pytest.mark.asyncio
async def test_d7_mysql_connect_timeout_ceil_when_subsecond(monkeypatch):
    """D-7 (P2)：timeout_ms=500 时 connect_timeout 必须 >= 1，不得为 0。"""
    captured: dict[str, object] = {}

    async def _fake_connect(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop")

    import aiomysql

    monkeypatch.setattr(aiomysql, "connect", _fake_connect)
    monkeypatch.setattr("app.services.step_runner.assert_host_allowed", lambda h, p, **kw: "8.8.8.8")
    ds = DataSource(
        id=9,
        project_id=1,
        name="ms",
        db_type="mysql",
        host="db.example.com",
        port=3306,
        database_name="appdb",
        username="u",
        password_enc="x",
    )
    monkeypatch.setattr("app.services.step_runner.decrypt_secret", lambda v: "p")
    with pytest.raises(AppError):
        await run_db_query(ds, "SELECT 1", timeout_ms=500, max_rows=10, binds={})
    assert captured["connect_timeout"] == max(1, math.ceil(0.5)) and captured["connect_timeout"] == 1


def test_f1_client_ip_uses_rightmost_xff_and_limiter_has_max_buckets():
    """F-1 (P1)：回环反代下优先 X-Real-IP 或 XFF 末段，防止伪造首段绕过限流；_LIMITER 有桶上限。"""
    def _req(headers: dict[str, str], peer: str = "127.0.0.1") -> Request:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
            "client": (peer, 12345),
        }
        return Request(scope)

    assert ratelimit._client_ip(_req({"X-Forwarded-For": "10.0.0.99, 198.51.100.8"})) == "198.51.100.8"
    assert ratelimit._client_ip(_req({"X-Forwarded-For": "10.0.0.99", "X-Real-IP": "203.0.113.5"})) == "203.0.113.5"
    assert ratelimit._client_ip(_req({"X-Forwarded-For": "10.0.0.99"}, peer="203.0.113.7")) == "203.0.113.7"
    assert ratelimit._LIMITER._max_buckets == 16_384

    # LRU 语义：k1 被再次访问后升至 MRU，灌满容量时先逐出未再访问的 k2
    lim = ratelimit._WindowLimiter(max_buckets=2)
    assert lim.allow("k1", 5, 60.0)
    assert lim.allow("k2", 5, 60.0)
    assert lim.allow("k1", 5, 60.0)
    assert lim.allow("k3", 5, 60.0)
    assert "k1" in lim._buckets and "k3" in lim._buckets and "k2" not in lim._buckets


@pytest.mark.asyncio
async def test_f2_single_session_concurrent_login_produces_distinct_session_versions(session):
    """F-2 (P1)：开启 single_session 时并发两次登录必拿严格不同的 sv，先登录者 token 立即失效。"""
    from httpx import ASGITransport, AsyncClient
    from app.main import app

    await set_setting(session, "single_session", "true", None)
    uname = f"f2_{uuid.uuid4().hex[:8]}"
    u = User(username=uname, password_hash=hash_password("Pass1234"))
    session.add(u)
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1, r2 = await asyncio.gather(
            client.post("/api/v1/auth/login", json={"username": uname, "password": "Pass1234"}),
            client.post("/api/v1/auth/login", json={"username": uname, "password": "Pass1234"}),
        )
    assert r1.status_code == 200 and r2.status_code == 200
    t1, t2 = r1.json()["access_token"], r2.json()["access_token"]
    sv1 = decode_token_claims(t1)["sv"]
    sv2 = decode_token_claims(t2)["sv"]
    assert sv1 != sv2 and {sv1, sv2} == {1, 2}

    # 版本号较小的 token 必须被 /users/me 拒签（401）
    older_token = t1 if sv1 < sv2 else t2
    newer_token = t2 if sv1 < sv2 else t1
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {older_token}"})).status_code == 401
        assert (await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {newer_token}"})).status_code == 200


@pytest.mark.asyncio
async def test_f4_confirm_delete_targets_rechecks_member_after_verify_token(session, monkeypatch):
    """F-4 (P1)：直接调用在 verify_token 前无权不耗票；verify_token 提交期间降权仍被锁后重查拒绝。"""
    owner = User(username=f"f4o_{uuid.uuid4().hex[:8]}", password_hash=hash_password("p"))
    member = User(username=f"f4m_{uuid.uuid4().hex[:8]}", password_hash=hash_password("p"))
    session.add_all([owner, member])
    await session.flush()
    proj = Project(code=f"f4-{uuid.uuid4().hex[:6]}", name="f4", owner_id=owner.id)
    session.add(proj)
    await session.flush()
    pm = ProjectMember(project_id=proj.id, user_id=member.id, role="member")
    api = Api(project_id=proj.id, method="GET", path="/delme", match_type="exact")
    api2 = Api(project_id=proj.id, method="GET", path="/delme2", match_type="exact")
    session.add_all([pm, api, api2])
    await session.commit()

    payload = {
        "target_type": "api",
        "target_ids": [api.id],
        "names": [api.path],
        "impact_digest": "d" * 64,
    }
    from sqlalchemy import select
    from app.models.ai_conversation import AIConversation
    from app.services.ai_assistant import write_actions
    from app.services.ai_assistant.write_actions import delete_impact_snapshot, delete_payload_digest

    conv = AIConversation(
        project_id=proj.id, user_id=member.id, scope="global", kind="assistant", title="f4",
    )
    session.add(conv)
    await session.commit()

    impact = await delete_impact_snapshot(session, payload)
    digest = delete_payload_digest(payload, impact)
    token = issue_token(digest, None, {"project_id": proj.id, "impact": payload["impact_digest"]}, is_write=True)

    # 1) 调用前已失去成员权限：前置预检拒绝且不得浪费消费票据
    stale_member = User(id=member.id, username=member.username, is_admin=False)
    await session.delete(pm)
    await session.commit()

    ok, msg, _ = await confirm_and_delete_targets(
        session,
        user=stale_member,
        conversation_id=conv.id,
        project_id=proj.id,
        payload=payload,
        token=token,
    )
    assert ok is False and "无权" in (msg or "")
    assert (await session.get(Api, api.id)) is not None

    # 恢复成员后原票据仍未消费，可直接执行删除
    pm_restored = ProjectMember(project_id=proj.id, user_id=member.id, role="member")
    session.add(pm_restored)
    await session.commit()
    ok_after, err_after, _ = await confirm_and_delete_targets(
        session,
        user=stale_member,
        conversation_id=conv.id,
        project_id=proj.id,
        payload=payload,
        token=token,
    )
    assert ok_after is True, err_after

    # 2) TOCTOU 窗口：前置通过后、verify_token 提交释放锁期间成员被移除，锁后重查仍拦截
    payload2 = {
        "target_type": "api",
        "target_ids": [api2.id],
        "names": [api2.path],
        "impact_digest": "e" * 64,
    }
    impact2 = await delete_impact_snapshot(session, payload2)
    digest2 = delete_payload_digest(payload2, impact2)
    token2 = issue_token(digest2, None, {"project_id": proj.id, "impact": payload2["impact_digest"]}, is_write=True)
    real_verify = write_actions.verify_token

    async def _revoke_mid_flight(sess, *args, **kwargs):
        res = await real_verify(sess, *args, **kwargs)
        cur_pm = (await sess.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == proj.id,
                ProjectMember.user_id == member.id,
            )
        )).scalar_one_or_none()
        if cur_pm is not None:
            await sess.delete(cur_pm)
            await sess.commit()
        return res

    monkeypatch.setattr(write_actions, "verify_token", _revoke_mid_flight)
    ok2, msg2, _ = await confirm_and_delete_targets(
        session,
        user=stale_member,
        conversation_id=conv.id,
        project_id=proj.id,
        payload=payload2,
        token=token2,
    )
    assert ok2 is False and "无权" in (msg2 or "")
    assert (await session.get(Api, api2.id)) is not None
