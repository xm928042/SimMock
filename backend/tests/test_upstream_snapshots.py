"""上游响应引用（0053）测试。

覆盖两层：
- 服务层：会话归一、引用扫描、TTL/截断/upsert、跨会话与跨项目隔离、可观测性格式化；
- 端到端：A 响应 → B 用 `${upstream...}` 引用（模板 + 响应头 + 调用日志），
  以及"B 这次不依赖 A"时 default() 兜底、渲染失败不记录、非法 session 头。

设计真源：docs/superpowers/specs/2026-10-21-upstream-response-reference-design.md
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.user import User
from app.security import hash_password
from app.services import upstream_snapshots as svc
from jinja2.exceptions import UndefinedError

from app.template import TemplateRenderError
from app.template.context import build_default_context
from app.template.sandbox import get_env


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
async def _seed_project(session, code: str = "up") -> Project:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _seed_api(session, project: Project, path: str) -> Api:
    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _seed_example(
    session, api: Api, body: str, headers: dict | None = None,
) -> ApiExample:
    ex = ApiExample(
        api_id=api.id, is_default=True, response_body=body,
        response_headers=headers,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    return ex


async def _get(c, url: str, headers: dict[str, str] | None = None):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(url, headers=headers or {})


# ---------------------------------------------------------------------------
# 1. 会话归一
# ---------------------------------------------------------------------------
def test_normalize_session_accepts_valid_and_rejects_dirty():
    assert svc.normalize_session({"X-Mock-Session": "abc-1.2_3:x"}) == "abc-1.2_3:x"
    # 头名大小写不敏感
    assert svc.normalize_session({"x-mock-session": "s1"}) == "s1"
    # 值两端空白按非法处理（不 strip，避免 " ABC " 与 "ABC" 静默合并）
    assert svc.normalize_session({"X-Mock-Session": "  s1  "}) == ""
    # 非法：空、超长、空格、非 ASCII、控制字符
    assert svc.normalize_session({"X-Mock-Session": ""}) == ""
    assert svc.normalize_session({"X-Mock-Session": "x" * 65}) == ""
    assert svc.normalize_session({"X-Mock-Session": "a b"}) == ""
    assert svc.normalize_session({"X-Mock-Session": "会话"}) == ""
    assert svc.normalize_session({"X-Mock-Session": "a\nb"}) == ""
    assert svc.normalize_session({}) == ""
    assert svc.normalize_session(None) == ""


# ---------------------------------------------------------------------------
# 2. 引用扫描
# ---------------------------------------------------------------------------
def test_refs_from_text_supports_bracket_and_dot_forms():
    assert svc.refs_from_text("${upstream.api[12].body.x}") == {("api", 12)}
    assert svc.refs_from_text("${upstream.api.12.body.x}") == {("api", 12)}
    assert svc.refs_from_text("${upstream.example[9].body}") == {("example", 9)}
    assert svc.refs_from_text("${upstream.example.9.body}") == {("example", 9)}
    assert svc.refs_from_text("upstream . api [ 7 ] . body") == {("api", 7)}
    assert svc.refs_from_text("没有引用") == set()
    # 动态 id 不加载（文档已写明不支持），不能被误当字面量
    assert svc.refs_from_text("${upstream.api[some_var].body.x}") == set()
    assert svc.refs_from_text(None) == set()


def test_refs_from_sql_and_any():
    assert svc.refs_from_sql(
        "SELECT * FROM t WHERE a = :upstream.api.12.body.order_id"
    ) == {("api", 12)}
    assert svc.refs_from_sql(
        "SELECT :upstream.example.9.body.x, :upstream.api.3.status"
    ) == {("example", 9), ("api", 3)}
    assert svc.refs_from_sql("SELECT :request.query.x") == set()
    assert svc.refs_from_any({
        "a": "${upstream.example[3].body.x}",
        "b": ["${upstream.api[4].status}", {"c": "${upstream.api[4].body}"}],
    }) == {("example", 3), ("api", 4)}
    assert svc.refs_from_any(None) == set()


# ---------------------------------------------------------------------------
# 3. 记录 / 加载
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_record_and_load_by_api_and_example(session):
    p = await _seed_project(session, "load")
    await svc.record_snapshot(
        session, project_id=p.id, session_key="s1",
        api_id=11, example_id=22, status_code=200,
        body_text=json.dumps({"order_id": "A1"}),
    )
    by_api = await svc.load_snapshots(session, p.id, "s1", {("api", 11)})
    assert by_api["api"][11]["body"] == {"order_id": "A1"}
    assert by_api["api"][11]["status"] == 200
    assert by_api["api"][11]["example_id"] == 22
    by_ex = await svc.load_snapshots(session, p.id, "s1", {("example", 22)})
    assert by_ex["example"][22]["body"] == {"order_id": "A1"}


@pytest.mark.asyncio
async def test_record_is_upsert_not_append(session):
    p = await _seed_project(session, "upsert")
    for body in ('{"v": 1}', '{"v": 2}'):
        await svc.record_snapshot(
            session, project_id=p.id, session_key="", api_id=1, example_id=2,
            status_code=200, body_text=body,
        )
    rows = (await session.execute(select(UpstreamSnapshot))).scalars().all()
    assert len(rows) == 1
    loaded = await svc.load_snapshots(session, p.id, "", {("api", 1)})
    assert loaded["api"][1]["body"] == {"v": 2}


@pytest.mark.asyncio
async def test_session_isolation_and_no_session_fallback(session):
    p = await _seed_project(session, "sess")
    await svc.record_snapshot(
        session, project_id=p.id, session_key="s1", api_id=1, example_id=2,
        status_code=200, body_text='"from-s1"',
    )
    # 同会话能读到
    assert (await svc.load_snapshots(session, p.id, "s1", {("api", 1)}))["api"][1]["body"] == "from-s1"
    # 别的会话读不到（严格隔离，不回落）
    assert (await svc.load_snapshots(session, p.id, "s2", {("api", 1)}))["api"] == {}
    # 不带会话：回落项目内最近一次（可跨会话）
    assert (await svc.load_snapshots(session, p.id, "", {("api", 1)}))["api"][1]["body"] == "from-s1"


@pytest.mark.asyncio
async def test_cross_project_isolation(session):
    p1 = await _seed_project(session, "p1")
    p2 = await _seed_project(session, "p2")
    await svc.record_snapshot(
        session, project_id=p1.id, session_key="", api_id=1, example_id=2,
        status_code=200, body_text='"p1"',
    )
    assert (await svc.load_snapshots(session, p2.id, "", {("api", 1)}))["api"] == {}


@pytest.mark.asyncio
async def test_ttl_expiry_and_cleanup(session):
    p = await _seed_project(session, "ttl")
    old = UpstreamSnapshot(
        project_id=p.id, session_key="", api_id=1, example_id=2,
        status_code=200, body='"old"',
        updated_at=datetime.now(timezone.utc) - svc.SNAPSHOT_TTL - timedelta(minutes=1),
    )
    session.add(old)
    await session.commit()
    # 过期行读不到
    assert (await svc.load_snapshots(session, p.id, "", {("api", 1)}))["api"] == {}
    # 清理后行被删除
    deleted = await svc.cleanup_expired(session, p.id)
    await session.commit()
    assert deleted == 1
    assert (await session.execute(select(UpstreamSnapshot))).scalars().all() == []


@pytest.mark.asyncio
async def test_body_truncated_to_32kb(session):
    p = await _seed_project(session, "trunc")
    big = "x" * (svc.MAX_BODY_BYTES + 5000)
    await svc.record_snapshot(
        session, project_id=p.id, session_key="", api_id=1, example_id=2,
        status_code=200, body_text=big,
    )
    row = (await session.execute(select(UpstreamSnapshot))).scalars().one()
    assert len(row.body.encode("utf-8")) == svc.MAX_BODY_BYTES


def test_header_and_meta_formatting():
    loaded = {
        "api": {12: {"snapshot_id": 5, "at": "2026-10-21T07:30:00+00:00"}},
        "example": {9: {"snapshot_id": 6, "at": "2026-10-21T07:31:00+00:00"}},
    }
    assert svc.format_refs_header(loaded) == "api:12#5,example:9#6"
    assert svc.format_refs_header(None) is None
    assert svc.format_refs_header({"api": {}, "example": {}}) is None
    assert svc.refs_meta(loaded) == [
        {"kind": "api", "id": 12, "snapshot_id": 5, "at": "2026-10-21T07:30:00+00:00"},
        {"kind": "example", "id": 9, "snapshot_id": 6, "at": "2026-10-21T07:31:00+00:00"},
    ]
    assert svc.refs_meta(None) is None


# ---------------------------------------------------------------------------
# 4. 模板上下文语义
# ---------------------------------------------------------------------------
def test_context_missing_upstream_is_chainable_undefined():
    env = get_env()
    ctx = build_default_context(upstream={
        "api": {12: {"status": 200, "body": {"order_id": "A1"},
                     "api_id": 12, "example_id": 9, "snapshot_id": 5, "at": "x"}},
    })
    assert env.from_string("${upstream.api[12].body.order_id}").render(**ctx) == "A1"
    assert env.from_string("${upstream.api.12.status}").render(**ctx) == "200"
    # 缺失 id：可链式访问，default() 兜得住，is defined 为 False
    assert env.from_string(
        "${upstream.api[99].body.x | default('none')}"
    ).render(**ctx) == "none"
    assert env.from_string("${upstream.api[99] is defined}").render(**ctx) == "False"
    # 连 upstream 都没传：命名空间仍存在，default() 照样可用
    empty = build_default_context()
    assert env.from_string(
        "${upstream.api[1].body.x | default('none')}"
    ).render(**empty) == "none"
    # 未兜底直接渲染仍然大声报错（不能静默空串）
    with pytest.raises(UndefinedError):
        env.from_string("${upstream.api[99].body.x}").render(**ctx)
    # 容器里也必须大声（审计 B-1）：只继承 StrictUndefined 时 `|string` 会把
    # 元素 repr 渲染成 "[Undefined]" 静默进响应体，绕过 _LoudUndefined 防线。
    with pytest.raises(UndefinedError):
        env.from_string("${[upstream.api[99].body.x]|string}").render(**ctx)
    with pytest.raises(UndefinedError):
        env.from_string("${{'k': upstream.api[99].body.x}|string}").render(**ctx)


# ---------------------------------------------------------------------------
# 5. 端到端：A 响应 → B 引用
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b_reads_a_response_and_logs_reference(session):
    p = await _seed_project(session, "e2e")
    a = await _seed_api(session, p, "/a")
    a_ex = await _seed_example(
        session, a, json.dumps({"order_id": "A-001", "status": "paid"})
    )
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({
        "api_ref": "${default(upstream.api[%d].body.order_id, 'none')}" % a.id,
        "example_ref": "${default(upstream.example[%d].body.order_id, 'none')}" % a_ex.id,
        "status_ref": "${default(upstream.api[%d].status, 0)}" % a.id,
    }))

    ra = await _get(c=None, url=f"/mock/e2e/a")
    assert ra.status_code == 200
    rb = await _get(c=None, url="/mock/e2e/b")
    assert rb.status_code == 200
    data = rb.json()
    assert data["api_ref"] == "A-001"
    assert data["example_ref"] == "A-001"
    # JSON 模式保留原生类型：status 是 int
    assert data["status_ref"] == 200
    # 响应头暴露"用了哪条快照"（不含 session key）
    assert f"api:{a.id}#" in rb.headers.get("x-mock-upstream", "")

    # 调用日志记录引用关系
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == b.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    refs = log.upstream_refs
    assert refs and {r["kind"] for r in refs} == {"api", "example"}
    assert all("session" not in json.dumps(r) for r in refs)


@pytest.mark.asyncio
async def test_b_without_upstream_falls_back_to_default(session):
    p = await _seed_project(session, "fallback")
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({
        "v": "${default(upstream.api[999].body.x, 'none')}",
        "branch": {"$if": "default(upstream.api[999].body.x, '') == 'yes'",
                   "hit": True},
    }))
    r = await _get(c=None, url="/mock/fallback/b")
    assert r.status_code == 200
    assert r.json() == {"v": "none"}


@pytest.mark.asyncio
async def test_session_scoping_end_to_end(session):
    p = await _seed_project(session, "scoped")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"order_id": "A-S1"}))
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({
        "v": "${default(upstream.api[%d].body.order_id, 'none')}" % a.id,
    }))

    assert (await _get(None, "/mock/scoped/a", {"X-Mock-Session": "s1"})).status_code == 200
    # 别的会话读不到
    r2 = await _get(None, "/mock/scoped/b", {"X-Mock-Session": "s2"})
    assert r2.json()["v"] == "none"
    # 同会话读得到
    r1 = await _get(None, "/mock/scoped/b", {"X-Mock-Session": "s1"})
    assert r1.json()["v"] == "A-S1"
    # 不带会话：回落项目内最近一次
    r0 = await _get(None, "/mock/scoped/b")
    assert r0.json()["v"] == "A-S1"


@pytest.mark.asyncio
async def test_invalid_session_header_is_treated_as_absent(session):
    p = await _seed_project(session, "badsess")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": 1}))
    r = await _get(None, "/mock/badsess/a", {"X-Mock-Session": "bad value"})
    assert r.status_code == 200
    row = (await session.execute(select(UpstreamSnapshot))).scalars().one()
    assert row.session_key == ""


@pytest.mark.asyncio
async def test_render_failure_is_not_recorded(session):
    p = await _seed_project(session, "fail")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": "${no_such_var}"}))
    r = await _get(None, "/mock/fail/a")
    assert r.status_code == 500
    assert (await session.execute(select(UpstreamSnapshot))).scalars().all() == []


@pytest.mark.asyncio
async def test_cross_project_reference_is_not_visible(session):
    p1 = await _seed_project(session, "cp1")
    p2 = await _seed_project(session, "cp2")
    a = await _seed_api(session, p1, "/a")
    await _seed_example(session, a, json.dumps({"order_id": "P1"}))
    b = await _seed_api(session, p2, "/b")
    await _seed_example(session, b, json.dumps({
        "v": "${default(upstream.api[%d].body.order_id, 'none')}" % a.id,
    }))
    assert (await _get(None, "/mock/cp1/a")).status_code == 200
    r = await _get(None, "/mock/cp2/b")
    assert r.json()["v"] == "none"


# ---------------------------------------------------------------------------
# 6. 审计/测试工程师发现的回归（2026-10-21）
# ---------------------------------------------------------------------------
def test_eleven_digit_dot_form_is_not_truncated_to_ten():
    """11 位点号形态不能被截成前 10 位去借用别人的快照（审计 G2）。"""
    assert svc.refs_from_text("${upstream.api.12345678901.body.v}") == set()
    assert svc.refs_from_text("${upstream.api[12345678901].body.v}") == set()
    assert svc.refs_from_sql(":upstream.api.12345678901.body.v") == set()
    # 10 位仍然认
    assert svc.refs_from_text("${upstream.api.1234567890.body.v}") == {("api", 1234567890)}


def test_bracket_quoted_namespace_is_scanned():
    """`upstream['api'][12]` 是 Python 直觉写法，扫描必须认（审计 A-2）。"""
    assert svc.refs_from_text("${upstream['api'][12].body.v}") == {("api", 12)}
    assert svc.refs_from_text('${upstream["example"][9].body.v}') == {("example", 9)}


@pytest.mark.asyncio
async def test_null_body_normalized_to_empty_string(session):
    """NULL body（A 返回空体）→ 模板里是空串，不是字面量 "None"（审计 G1）。"""
    p = await _seed_project(session, "nullbody")
    await svc.record_snapshot(
        session, project_id=p.id, session_key="", api_id=1, example_id=2,
        status_code=204, body_text=None,
    )
    loaded = await svc.load_snapshots(session, p.id, "", {("api", 1)})
    assert loaded["api"][1]["body"] == ""
    env = get_env()
    ctx = build_default_context(upstream=loaded)
    assert env.from_string("${upstream.api[1].body}").render(**ctx) == ""


@pytest.mark.asyncio
async def test_latest_wins_within_same_second(session):
    """同一秒内多次调用，api 级"最近一次"必须取最后写入的（审计 S-3）。"""
    p = await _seed_project(session, "micro")
    for i in range(1, 4):
        await svc.record_snapshot(
            session, project_id=p.id, session_key="", api_id=1, example_id=10 + i,
            status_code=200, body_text=json.dumps({"v": i}),
        )
    loaded = await svc.load_snapshots(session, p.id, "", {("api", 1)})
    assert loaded["api"][1]["body"] == {"v": 3}


@pytest.mark.asyncio
async def test_session_header_redacted_in_request_log(session):
    """会话 key 不能原样落进调用日志（审计 S-1：可被用于伪造他人会话快照）。"""
    p = await _seed_project(session, "redact")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": 1}))
    assert (await _get(None, "/mock/redact/a", {"X-Mock-Session": "secret-sess"})).status_code == 200
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == a.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    assert log.request_headers["x-mock-session"] == "***"
    assert "secret-sess" not in json.dumps(log.request_headers)


@pytest.mark.asyncio
async def test_asset_response_not_recorded(session):
    """资源响应不记快照（spec §4；body 只是 asset:<id>，没有可引用字段）。"""
    p = await _seed_project(session, "asset")
    a = await _seed_api(session, p, "/a")
    session.add(ApiExample(
        api_id=a.id, is_default=True, response_format="asset",
        response_body="asset:999999",
    ))
    await session.commit()
    r = await _get(None, "/mock/asset/a")
    assert r.status_code == 500  # 资源不存在 → invalid_asset_body
    assert (await session.execute(select(UpstreamSnapshot))).scalars().all() == []


@pytest.mark.asyncio
async def test_record_failure_does_not_break_response(session, monkeypatch):
    """快照写入失败只 warning：响应 200、日志照常写（审计 B1）。"""
    async def boom(*a, **k):
        raise RuntimeError("snapshot store down")

    monkeypatch.setattr("app.routers.mock.record_snapshot", boom)
    p = await _seed_project(session, "best")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": "OK"}))
    r = await _get(None, "/mock/best/a")
    assert r.status_code == 200, r.text
    assert r.json() == {"v": "OK"}
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == a.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    assert log.response_status == 200


@pytest.mark.asyncio
async def test_platform_header_cannot_be_spoofed_by_global_headers(session):
    """项目级同名响应头不得冒充 `X-Mock-Upstream`（审计 G3）。"""
    from sqlalchemy import update

    p = await _seed_project(session, "spoof")
    await session.execute(update(Project).where(Project.id == p.id).values(
        global_headers={"X-Mock-Upstream": "api:999#1"}))
    await session.commit()
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({"v": 1}))
    r = await _get(None, "/mock/spoof/b")
    assert r.status_code == 200
    assert "x-mock-upstream" not in r.headers


@pytest.mark.asyncio
async def test_concurrent_mock_requests_same_key_all_200(session):
    """并发首写同一 key：全部 200、只 1 行（审计 B2/B3）。"""
    import asyncio

    p = await _seed_project(session, "conc")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": 1}))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        rs = await asyncio.gather(*[c.get("/mock/conc/a") for _ in range(6)])
    assert [r.status_code for r in rs] == [200] * 6
    rows = (await session.execute(select(UpstreamSnapshot))).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_single_request_refs_are_capped(session):
    """单次请求引用数上限（防免认证端点内存放大）：只加载前 N 个，不抛错。"""
    p = await _seed_project(session, "cap")
    session.add_all([
        UpstreamSnapshot(
            project_id=p.id, session_key="", api_id=i, example_id=i,
            status_code=200, body=json.dumps({"i": i}),
        )
        for i in range(1, 101)
    ])
    await session.commit()
    refs = {("api", i) for i in range(1, 101)}
    loaded = await svc.load_snapshots(session, p.id, "", refs)
    assert len(loaded["api"]) == svc.MAX_REFS_PER_REQUEST
    assert set(loaded["api"]) == set(range(1, svc.MAX_REFS_PER_REQUEST + 1))



@pytest.mark.asyncio
async def test_json_null_body_normalized_to_empty_string(session):
    """JSON 字面量 null 的 body 也归一空串（不能渲染出 "None"）。"""
    p = await _seed_project(session, "jsonnull")
    await svc.record_snapshot(
        session, project_id=p.id, session_key="", api_id=1, example_id=2,
        status_code=200, body_text="null",
    )
    loaded = await svc.load_snapshots(session, p.id, "", {("api", 1)})
    assert loaded["api"][1]["body"] == ""



@pytest.mark.asyncio
async def test_cors_exposes_upstream_header(monkeypatch):
    """跨域部署时前端要能读到 X-Mock-Upstream（否则抽屉静默不显示）。

    测试环境的 `cors_origins` 默认为空（`_setup_cors` 直接不注册中间件），
    所以这里用一个**新 FastAPI app** + monkeypatch settings 真实注册一次
    CORSMiddleware，再发带 Origin 的请求验证 expose 头 —— 比只断言列表常量
    更接近线上行为。
    """
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    import app.main as main_mod

    class _Settings:
        cors_origins_list = ["http://example.com"]

    monkeypatch.setattr(main_mod, "get_settings", lambda: _Settings())
    test_app = FastAPI()
    main_mod._setup_cors(test_app)

    @test_app.get("/probe")
    async def _probe():
        return JSONResponse({"v": 1}, headers={"X-Mock-Upstream": "api:1#1"})

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/probe", headers={"Origin": "http://example.com"})
        assert r.status_code == 200
        expose = r.headers.get("access-control-expose-headers", "")
        assert "x-mock-upstream" in expose.lower(), expose

        # 预检必须放行 X-Mock-Session：不放行则跨域请求发不出去，
        # 会话隔离在跨域部署下不可用（审计实测 Starlette 400）。
        pre = await c.options("/probe", headers={
            "Origin": "http://example.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-mock-session",
        })
    assert pre.status_code == 200, pre.text
    allowed = pre.headers.get("access-control-allow-headers", "").lower()
    assert "x-mock-session" in allowed, allowed



@pytest.mark.asyncio
async def test_lowercase_spoofed_header_is_stripped(session):
    """项目级头用小写写 X-Mock-Upstream 也不能冒充（大小写不敏感剥离）。"""
    from sqlalchemy import update

    p = await _seed_project(session, "spoof2")
    await session.execute(update(Project).where(Project.id == p.id).values(
        global_headers={"x-mock-upstream": "api:999#1"}))
    await session.commit()
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({"v": 1}))
    r = await _get(None, "/mock/spoof2/b")
    assert r.status_code == 200
    assert "x-mock-upstream" not in r.headers



@pytest.mark.asyncio
async def test_cleanup_with_rows_loaded_in_session_does_not_typeerror(session, monkeypatch):
    """清理时 session 里已加载快照行也不能炸（历史 TypeError 根因）。

    `DELETE ... WHERE updated_at < cutoff` 在 ORM 默认 synchronize_session=auto
    下会对 identity map 里的对象做 Python 比较；若列类型丢了 aware 转换，
    就会抛 `can't compare offset-naive and offset-aware datetimes`，清理静默失败
    → 5000 行上限形同虚设。这里先把行加载进 session，再调用清理。
    """
    monkeypatch.setattr(svc, "MAX_ROWS_PER_PROJECT", 5)
    p = await _seed_project(session, "cleanload")
    session.add_all([
        UpstreamSnapshot(
            project_id=p.id, session_key="", api_id=i, example_id=i,
            status_code=200, body=json.dumps({"i": i}),
        )
        for i in range(1, 8)
    ])
    await session.commit()
    # 模拟 record_snapshot 的 select：行进入 identity map
    loaded = (
        await session.execute(
            select(UpstreamSnapshot).where(UpstreamSnapshot.project_id == p.id)
        )
    ).scalars().all()
    assert len(loaded) == 7

    deleted = await svc.cleanup_expired(session, p.id)
    await session.commit()
    assert deleted == 2
    rows = (
        await session.execute(
            select(UpstreamSnapshot).where(UpstreamSnapshot.project_id == p.id)
        )
    ).scalars().all()
    assert len(rows) == 5
    # 淘汰最旧（id/updated_at 最小的 1、2）
    assert {r.api_id for r in rows} == {3, 4, 5, 6, 7}



@pytest.mark.asyncio
async def test_load_snapshot_failure_is_best_effort(session, monkeypatch):
    """快照读取失败（表缺失/DB 抖动）→ 按无上游继续，响应仍 200。"""
    async def boom(*a, **k):
        raise RuntimeError("snapshot store down")

    monkeypatch.setattr("app.routers.mock.load_snapshots", boom)
    p = await _seed_project(session, "bestload")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({
        "v": "${default(upstream.api[999].body.x, 'OK')}",
    }))
    r = await _get(None, "/mock/bestload/a")
    assert r.status_code == 200, r.text
    assert r.json() == {"v": "OK"}



@pytest.mark.asyncio
async def test_response_header_template_can_reference_upstream(session):
    """响应头模板也能引用 upstream（手册 §7.9b 的承诺；点号/下标两种写法）。"""
    p = await _seed_project(session, "hdr")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"order_id": "O-1"}))
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({"v": "ok"}), headers={
        "X-Up-Status": f"${{upstream.api[{a.id}].status}}",
        "X-Up-Order": f"${{upstream.api[{a.id}].body.order_id}}",
        "X-Up-Bracket": f"${{upstream['api'][{a.id}].body.order_id}}",
    })
    assert (await _get(None, "/mock/hdr/a")).status_code == 200
    r = await _get(None, "/mock/hdr/b")
    assert r.status_code == 200, r.text
    assert r.headers.get("x-up-status") == "200", r.headers
    assert r.headers.get("x-up-order") == "O-1", r.headers
    assert r.headers.get("x-up-bracket") == "O-1", r.headers


# ---------------------------------------------------------------------------
# 7. 第二轮审计/测试发现的问题（2026-10-21）
# ---------------------------------------------------------------------------
def test_literal_text_is_not_scanned_but_placeholders_and_directives_are():
    """字面量文本里的 `upstream.api[1]` 不算引用；`${...}` 与 `$` 指令值才算。"""
    # 字面量文本（JSON 字符串值）不扫描
    assert svc.refs_from_template('{"note": "upstream.api[1].body.x"}') == set()
    # 占位符扫描
    assert svc.refs_from_template(
        '{"v": "${upstream.api[1].body.x}"}'
    ) == {("api", 1)}
    # $if 裸表达式扫描
    assert svc.refs_from_template(
        '{"$if": "upstream.api[2].body.pay == \'paid\'", "$then": {"a": 1}}'
    ) == {("api", 2)}
    # 响应头 value 只认占位符
    assert svc.refs_from_any({"X-Note": "upstream.api[3]"}) == set()
    assert svc.refs_from_any({"X-Up": "${upstream.api[3].body.x}"}) == {("api", 3)}


def test_zero_and_leading_zero_ids_are_not_scanned():
    """0 与前导零不是合法快照 id（自增从 1 开始；Jinja 里 `012` 是语法错误）。"""
    assert svc.refs_from_text("${upstream.api[0].body}") == set()
    assert svc.refs_from_text("${upstream.api[012].body}") == set()
    assert svc.refs_from_text("${upstream.api[1].body}") == {("api", 1)}


def test_scan_cap_ignores_refs_beyond_limit(monkeypatch):
    """扫描上限：超限只扫前 N 字符（病态模板不能烧事件循环）。"""
    monkeypatch.setattr(svc, "MAX_SCAN_CHARS", 40)
    text = "${upstream.api[1].body.x}" + "x" * 100 + "${upstream.api[2].body.x}"
    assert svc.refs_from_text(text) == {("api", 1)}


def test_undefined_message_names_upstream_reference():
    """过滤器/条件里的未定义要指向 upstream 引用，而不是过滤器名（审计 G-4）。"""
    from app.template.errors import friendly_undefined_error

    for expr in (
        "upstream.api[12].body.pay == 'paid'",
        "upstream.api[12].body.x | upper",
        "upstream.api[12].body.x ~ '-suffix'",
        "upstream['api'][12].body.x",
    ):
        msg = friendly_undefined_error(expr, {})
        assert "upstream" in msg, (expr, msg)
        assert "default(" in msg, (expr, msg)
        assert "变量未定义：upper" not in msg
        assert "变量未定义：paid" not in msg



@pytest.mark.asyncio
async def test_session_key_is_case_sensitive(session):
    """会话值区分大小写（utf8mb4_bin）：ABC 与 abc 不能互相覆盖。"""
    p = await _seed_project(session, "casesess")
    await svc.record_snapshot(
        session, project_id=p.id, session_key="ABC", api_id=1, example_id=1,
        status_code=200, body_text='{"v":"upper"}',
    )
    # 小写读不到大写
    assert (await svc.load_snapshots(session, p.id, "abc", {("api", 1)}))["api"] == {}
    # 小写写入不覆盖大写：两行
    await svc.record_snapshot(
        session, project_id=p.id, session_key="abc", api_id=1, example_id=1,
        status_code=200, body_text='{"v":"lower"}',
    )
    rows = (await session.execute(select(UpstreamSnapshot))).scalars().all()
    assert len(rows) == 2
    assert {r.session_key for r in rows} == {"ABC", "abc"}


# ---------------------------------------------------------------------------
# 8. 第三轮审计/测试发现的问题（2026-10-21 晚）
# ---------------------------------------------------------------------------
def test_json_escaped_quote_bracket_form_is_scanned():
    """JSON 里转义双引号的下标形态（`${upstream[\"api\"][1]...}`）必须能扫到。"""
    raw = '{"v": "${upstream[\\"api\\"][1].body.order_id}"}'
    assert svc.refs_from_template(raw) == {("api", 1)}


def test_then_else_literals_not_scanned_but_if_and_set_expressions_are():
    """`$then/$else` 是模板内容（只扫 ${...}）；`$if`/`$set` 的裸表达式要扫。"""
    assert svc.refs_from_template(
        '{"$if": "1 == 1", "$then": {"note": "upstream.api[1].body.x"}}'
    ) == set()
    # $set 的裸串是字面量（引擎不求值），不加载；${...} 形态才加载
    assert svc.refs_from_template(
        '{"$set": {"x": "upstream.api[2].body.x"}, "v": "${x}"}'
    ) == set()
    assert svc.refs_from_template(
        '{"$switch": [{"$if": "upstream.api[3].body.x == 1", "$then": {"a": 1}}]}'
    ) == {("api", 3)}


def test_pathological_scan_is_bounded(monkeypatch):
    """病态模板（大量 `${`）的扫描工作量必须有硬上限，不能线性放大。"""
    monkeypatch.setattr(svc, "MAX_SCAN_WORK", 20_000)
    text = "upstream" + "${" * 50_000  # 100KB
    import time as _t

    t0 = _t.perf_counter()
    refs = svc.refs_from_placeholders(text)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 500, f"扫描耗时 {elapsed:.1f}ms，工作量上限失效"



@pytest.mark.asyncio
async def test_load_does_not_fetch_all_sessions_for_one_id(session):
    """一个 api 有上千个 session 时只取最新一行（防 165MB 行放大）。"""
    p = await _seed_project(session, "amp")
    session.add_all([
        UpstreamSnapshot(
            project_id=p.id, session_key=f"s{i}", api_id=1, example_id=1,
            status_code=200, body=json.dumps({"v": i}),
        )
        for i in range(300)
    ])
    await session.commit()
    loaded = await svc.load_snapshots(session, p.id, "", {("api", 1)})
    assert len(loaded["api"]) == 1
    # 最新一行（最后插入、updated_at 最大）——不保证一定 v=299（同微秒），但必须是单条
    assert loaded["api"][1]["body"]["v"] in range(300)



@pytest.mark.asyncio
async def test_escaped_bracket_reference_end_to_end(session):
    """JSON 转义下标形态端到端可用（旧实现漏加载 → 500）。"""
    p = await _seed_project(session, "esc")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"order_id": "O-9"}))
    b = await _seed_api(session, p, "/b")
    # json.dumps 会把内层双引号转义成 \" —— 正是要覆盖的形态
    await _seed_example(session, b, json.dumps({
        "v": '${upstream["api"][%d].body.order_id}' % a.id,
    }))
    assert (await _get(None, "/mock/esc/a")).status_code == 200
    r = await _get(None, "/mock/esc/b")
    assert r.status_code == 200, r.text
    assert r.json() == {"v": "O-9"}


def test_pathological_json_many_strings_is_bounded():
    """900 个 1KB 病态字符串的合法 JSON：共享预算必须把总耗时压住。

    没有跨字符串预算时实测 16s（每个字符串各烧 1M 工作量）。
    """
    import time as _t

    evil = "upstream" + "${" * 500  # ~1KB
    text = json.dumps([evil] * 900)
    t0 = _t.perf_counter()
    refs = svc.refs_from_template(text)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 1000, f"病态 JSON 扫描耗时 {elapsed:.0f}ms，跨字符串预算失效"


def test_pathological_headers_are_bounded():
    """1000 个 1KB 病态响应头：条数/长度/总预算必须把耗时压住（原 17s）。"""
    import time as _t

    evil = "upstream" + "${" * 500
    headers = {f"X-{i}": evil for i in range(1000)}
    t0 = _t.perf_counter()
    refs = svc.refs_from_any(headers)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 1000, f"病态响应头扫描耗时 {elapsed:.0f}ms，上限失效"


def test_header_scan_caps_count():
    """只扫前 64 条头（与渲染侧 `_MAX_RESPONSE_HEADERS` 同口径）。"""
    headers = {f"X-{i}": "${upstream.api[1].body.x}" for i in range(100)}
    assert svc.refs_from_any(headers) == {("api", 1)}
    headers2 = {f"X-{i}": "${upstream.api[1].body.x}" for i in range(70)}
    headers2["X-Late"] = "${upstream.api[2].body.x}"
    # 第 65 条之后的引用不加载（X-Late 排在第 71 位）
    assert svc.refs_from_any(headers2) == {("api", 1)}


def test_literal_upstream_headers_do_not_starve_real_reference():
    """不含 `${}` 的纯文本头不能吃掉共享扫描预算（否则后面的真引用漏加载）。"""
    lit = ("upstream " * 8000)[:65536]
    headers = {f"X-Lit-{i}": lit for i in range(20)}
    headers["X-Real"] = "${upstream.api[1].body.x}"
    assert svc.refs_from_any(headers) == {("api", 1)}


def test_large_node_count_json_is_not_parsed():
    """>1MB 的合法 JSON 不解析（3M 节点实测 1s），只扫前 1MB 占位符。"""
    import time as _t

    big = json.dumps(["x"] * 1_000_000)  # ~5MB、百万节点
    t0 = _t.perf_counter()
    refs = svc.refs_from_template(big)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 200, f"大 JSON 扫描耗时 {elapsed:.0f}ms，长度闸失效"


def test_sql_literals_are_not_scanned_for_refs():
    """SQL 字符串字面量/注释里的 :upstream 不算引用（审计 G6）。"""
    sql = (
        "SELECT 1 WHERE n=':upstream.api.9.body.x' "
        "-- :upstream.api.8.body.x\n"
        "AND m = :upstream.api.1.body.y"
    )
    assert svc.refs_from_sql(sql) == {("api", 1)}


def test_set_bare_literal_and_if_string_literal_are_not_refs():
    """`$set` 裸串是字面量、`$if` 字符串字面量不该被当引用（审计 G5）。"""
    assert svc.refs_from_template(
        '{"$set": {"x": "upstream.api[1].body.y"}, "a": "${x}"}'
    ) == set()
    assert svc.refs_from_template(
        '{"$if": "note == \'upstream.api[3].body.x\'", "$then": 1}'
    ) == set()
    # 但 $set 里的 ${...} 仍要扫
    assert svc.refs_from_template(
        '{"$set": {"x": "${upstream.api[2].body.y}"}, "a": "${x}"}'
    ) == {("api", 2)}


def test_undefined_message_not_hijacked_by_unrelated_var():
    """`missing_var ~ default(upstream...)` 不该把错误归因到 upstream（审计 G14）。"""
    from app.template.errors import friendly_undefined_error

    msg = friendly_undefined_error(
        "missing_var ~ default(upstream.api[1].body.x, '')", {}
    )
    assert "upstream" not in msg or "missing_var" in msg, msg


def test_deadlock_error_classification():
    from app.services.upstream_snapshots import _is_retryable_db_error

    class Orig(Exception):
        def __init__(self, code):
            self.args = (code, "msg")

    class Wrapper(Exception):
        def __init__(self, orig):
            self.orig = orig

    assert _is_retryable_db_error(Wrapper(Orig(1213)))
    assert _is_retryable_db_error(Wrapper(Orig(1205)))
    assert not _is_retryable_db_error(Wrapper(Orig(1062)))



@pytest.mark.asyncio
async def test_collect_step_refs_failure_is_best_effort(session, monkeypatch):
    """步骤 SQL 引用扫描失败 → 200 + 调用日志，不 500（审计 G1）。"""
    async def boom(*a, **k):
        raise RuntimeError("step sql scan down")

    monkeypatch.setattr("app.routers.mock.collect_step_refs", boom)

    async def _no_steps(*a, **k):
        return {}, {}

    # 步骤执行本身也打桩：本用例只验"扫描失败 → 200 + 日志"，不验步骤能否跑
    monkeypatch.setattr("app.routers.mock._resolve_and_run_steps", _no_steps)
    p = await _seed_project(session, "collectfail")
    a = await _seed_api(session, p, "/a")
    # 配一个 pre_step 才会走 collect_step_refs
    from app.models.bank_operation import BankOperation
    op = BankOperation(project_id=p.id, name="noop", op_type="db_query",
                       datasource_id=None, sql_text="SELECT 1", capture_rules=[])
    session.add(op)
    await session.commit()
    await session.refresh(op)
    a.pre_steps = [{"op_id": op.id}]
    await _seed_example(session, a, json.dumps({"v": "OK"}))
    await session.commit()
    r = await _get(None, "/mock/collectfail/a")
    assert r.status_code == 200, r.text
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == a.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    assert log.response_status == 200



@pytest.mark.asyncio
async def test_cleanup_converges_to_cap_in_one_call(session, monkeypatch):
    """预算内循环批删：一次调用就把行数压回 cap（审计 P2-1 回归）。"""
    monkeypatch.setattr(svc, "MAX_ROWS_PER_PROJECT", 10)
    monkeypatch.setattr(svc, "CLEANUP_BATCH", 100)
    p = await _seed_project(session, "conv")
    session.add_all([
        UpstreamSnapshot(
            project_id=p.id, session_key=f"s{i}", api_id=i, example_id=i,
            status_code=200, body="{}",
        )
        for i in range(1, 301)
    ])
    await session.commit()
    import time as _t

    t0 = _t.perf_counter()
    deleted = await svc.cleanup_expired(session, p.id)
    await session.commit()
    elapsed = (_t.perf_counter() - t0) * 1000
    left = (
        await session.execute(
            select(func.count()).select_from(UpstreamSnapshot).where(
                UpstreamSnapshot.project_id == p.id
            )
        )
    ).scalar_one()
    assert deleted == 290, deleted
    assert left == 10, left
    assert elapsed < 500, f"清理耗时 {elapsed:.0f}ms"


@pytest.mark.asyncio
async def test_cleanup_failure_clears_throttle(session, monkeypatch):
    """清理失败后清掉节流时间戳，下一次请求立即重试（审计 P3-4）。"""
    async def boom(*a, **k):
        raise RuntimeError("cleanup down")

    monkeypatch.setattr(svc, "cleanup_expired", boom)
    svc._last_cleanup.clear()
    await svc._maybe_cleanup(session, 424242)
    # 失败后不立即重试、也不等 60s：排到约 5s 后
    import time as _t

    retry_at = svc._last_cleanup[424242]
    # 下一次允许清理的时间 = retry_at + interval；距现在应约 CLEANUP_RETRY_AFTER_S
    wait = retry_at + svc._CLEANUP_INTERVAL_S - _t.monotonic()
    assert 0 < wait <= svc.CLEANUP_RETRY_AFTER_S + 1, wait


def test_refs_header_skips_none_snapshot_id():
    """防御：snapshot_id 为 None 时不发 `api:12#None`（审计 P3-3）。"""
    loaded = {"api": {12: {"snapshot_id": None}}, "example": {}}
    assert svc.format_refs_header(loaded) is None


@pytest.mark.asyncio
async def test_cascade_delete_projects_removes_snapshots(session):
    """删项目必须带走快照，避免永久孤儿行（审计 P3-2）。"""
    from app.services.cascade import cascade_delete_projects

    p = await _seed_project(session, "cascade")
    session.add(UpstreamSnapshot(
        project_id=p.id, session_key="", api_id=1, example_id=1,
        status_code=200, body="{}",
    ))
    await session.commit()
    await cascade_delete_projects(session, [p.id])
    await session.commit()
    assert (
        await session.execute(
            select(func.count()).select_from(UpstreamSnapshot).where(
                UpstreamSnapshot.project_id == p.id
            )
        )
    ).scalar_one() == 0


def test_large_node_count_json_keeps_trailing_reference():
    """>20 万节点的 ≤1MB JSON 末尾引用不能静默丢（第 13 轮测试 P2 回归）。"""
    # 紧凑分隔符：20 万节点约 800KB（默认 `", "` 会到 1MB 触发长度闸）
    big = json.dumps(["x"] * 200_000 + ["${upstream.api[1].body.x}"],
                     separators=(",", ":"))
    assert len(big) < svc.MAX_SCAN_CHARS
    assert svc.refs_from_template(big) == {("api", 1)}



@pytest.mark.asyncio
async def test_long_forwarded_for_does_not_500(session):
    """长 X-Forwarded-For 不能撑爆 request_logs.client_ip(50) 把成功响应变 500。"""
    p = await _seed_project(session, "xff")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": 1}))
    r = await _get(None, "/mock/xff/a", {"X-Forwarded-For": "1.1.1.1" + "x" * 60})
    assert r.status_code == 200, r.text
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == a.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    assert len(log.client_ip) <= 50



@pytest.mark.asyncio
async def test_long_path_does_not_500(session):
    """>255 的长路径不能撑爆 request_logs.request_path(255) 把成功响应变 500。"""
    p = await _seed_project(session, "longpath")
    a = Api(project_id=p.id, method="GET", path="/lp", match_type="contains")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    await _seed_example(session, a, json.dumps({"v": 1}))
    long_path = "/mock/longpath/lp/" + "a" * 300
    r = await _get(None, long_path)
    assert r.status_code == 200, r.text
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == a.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    assert len(log.request_path) <= 255



@pytest.mark.asyncio
async def test_cascade_delete_apis_removes_snapshots(session):
    """删接口必须带走快照（防孤儿占 cap / id 复用串读，第 13 轮 P3-2）。"""
    from app.services.cascade import cascade_delete_apis

    p = await _seed_project(session, "cascadeapi")
    a = await _seed_api(session, p, "/a")
    session.add(UpstreamSnapshot(
        project_id=p.id, session_key="", api_id=a.id, example_id=1,
        status_code=200, body="{}",
    ))
    await session.commit()
    await cascade_delete_apis(session, [a.id])
    await session.commit()
    assert (
        await session.execute(
            select(func.count()).select_from(UpstreamSnapshot).where(
                UpstreamSnapshot.api_id == a.id
            )
        )
    ).scalar_one() == 0


def test_header_scan_budget_matches_render_budget():
    """引用扫描总预算必须与响应头渲染总预算对齐（第 13 轮 P3-1）。"""
    from app.routers.mock import _HEADER_SCAN_WORK_BUDGET

    assert svc.MAX_HEADER_SCAN_WORK == _HEADER_SCAN_WORK_BUDGET



@pytest.mark.asyncio
async def test_asset_response_survives_write_log_rollback(session, monkeypatch):
    """write_log 失败 rollback 后，asset 分支不能再读 example.status_code（P1 回归）。"""
    import base64

    from app.models.asset import Asset

    p = await _seed_project(session, "assetroll")
    a = await _seed_api(session, p, "/a")
    data = b"\x89PNG\r\n\x1a\n" + b"x" * 20
    asset = Asset(
        project_id=p.id, kind="upload", name="p", mime="image/png",
        filename="p.png", size_bytes=len(data),
        content_b64=base64.b64encode(data).decode(), delivery="attachment",
    )
    session.add(asset)
    await session.commit()
    await session.refresh(asset)
    session.add(ApiExample(
        api_id=a.id, is_default=True, response_format="asset",
        response_body=f"asset:{asset.id}",
    ))
    await session.commit()

    async def fake_write_log(session, **kw):
        await session.rollback()  # 模拟 log_writer 双次 commit 失败

    monkeypatch.setattr("app.routers.mock.write_log", fake_write_log)
    r = await _get(None, "/mock/assetroll/a")
    assert r.status_code == 200, r.text
    assert r.content == data



@pytest.mark.asyncio
async def test_real_api_delete_path_purges_snapshots(session):
    """真实删接口路径统一调 purge_interface_variables_for_apis（P2 回归）。"""
    from app.services.cascade import purge_interface_variables_for_apis

    p = await _seed_project(session, "delapi")
    a = await _seed_api(session, p, "/a")
    session.add(UpstreamSnapshot(
        project_id=p.id, session_key="", api_id=a.id, example_id=1,
        status_code=200, body="{}",
    ))
    await session.commit()
    await purge_interface_variables_for_apis(session, [a.id])
    await session.commit()
    assert (
        await session.execute(
            select(func.count()).select_from(UpstreamSnapshot).where(
                UpstreamSnapshot.api_id == a.id
            )
        )
    ).scalar_one() == 0


def test_disabled_headers_do_not_consume_scan_budget():
    """disabled 头渲染侧跳过、扫描侧也必须跳过（第 13 轮 P3）。"""
    headers = {
        "X-Dis": {"value": "${upstream.api[1].body.x}", "enabled": False},
        "X-On": {"value": "${upstream.api[2].body.x}", "enabled": True},
    }
    assert svc.refs_from_any(headers) == {("api", 2)}


def test_raw_directive_is_not_scanned():
    """`$raw` 的值不参与渲染，扫描侧必须整棵跳过（第 13 轮 P2）。"""
    assert svc.refs_from_template(
        '{"$raw": {"x": "${upstream.api[1].body.x}"}}'
    ) == set()
    # 引擎遇 $raw 会丢弃同对象所有兄弟键：兄弟键也不能扫
    assert svc.refs_from_template(
        '{"$raw": "x", "y": "${upstream.api[3].body.x}"}'
    ) == set()
    assert svc.refs_from_template(
        '{"$raw": {"$if": "upstream.api[2].body.x == 1"}}'
    ) == set()


def test_raw_literals_do_not_consume_ref_cap():
    """`$raw` 里的字面量不能挤占 64 引用上限，把真引用饿死。"""
    raw = {"doc": {"$raw": {f"k{i}": f"upstream.api[{i}].body.x" for i in range(1, 65)}}}
    raw["sibling"] = {"$raw": "doc", "x": "${upstream.api[64].status}"}
    raw["real"] = "${upstream.api[65].status}"
    refs = svc.refs_from_template(json.dumps(raw))
    assert refs == {("api", 65)}


def test_list_header_values_cannot_bypass_scan_budget():
    """list 形态头值不能绕过 wall-clock 预算（第 13 轮 P2 回归）。"""
    import time as _t

    evil = "upstream" + "${" * 800  # ~1.6KB/项
    headers = {"X-Bad": [evil] * 8, "X-Real": "${upstream.api[1].body.x}"}
    t0 = _t.perf_counter()
    refs = svc.refs_from_any(headers)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == {("api", 1)}
    assert elapsed < 300, f"list 头扫描耗时 {elapsed:.0f}ms，预算被绕过"



@pytest.mark.asyncio
async def test_spoofed_header_not_recorded_in_log(session):
    """日志 response_headers 必须记录实际发出的头（不含被剥掉的伪造头）。"""
    from sqlalchemy import update

    p = await _seed_project(session, "spoof3")
    await session.execute(update(Project).where(Project.id == p.id).values(
        global_headers={"X-Mock-Upstream": "api:999#1"}))
    await session.commit()
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({"v": 1}))
    r = await _get(None, "/mock/spoof3/b")
    assert r.status_code == 200
    assert "x-mock-upstream" not in r.headers
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == b.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    assert "x-mock-upstream" not in json.dumps(log.response_headers or {}).lower()


def test_large_json_with_upstream_text_but_no_dollar_early_exits():
    """0.8MB JSON 只在字段名里出现 upstream、无 $ 时必须早退（现实形态）。"""
    import time as _t

    doc = {f"upstream_{i}": "x" * 40 for i in range(15_000)}
    text = json.dumps(doc)
    assert len(text) > 700_000
    t0 = _t.perf_counter()
    refs = svc.refs_from_template(text)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 20, f"无 $ 的大 JSON 扫描 {elapsed:.1f}ms，早退失效"


def test_sql_with_upstream_text_but_no_placeholder_early_exits():
    """SQL 里只有 upstream 字样（注释/字段名）时不应跑词法。"""
    import time as _t

    sql = "-- upstream note\n" + "SELECT " + "x, " * 200_000 + "1"
    t0 = _t.perf_counter()
    refs = svc.refs_from_sql(sql)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 10, f"无 :upstream. 的大 SQL 扫描 {elapsed:.1f}ms，早退失效"


def test_pathological_template_scan_is_time_bounded():
    """0.9MB 病态模板（大量 upstream 引用）扫描有时间上限。"""
    import time as _t

    text = json.dumps({"v": " ".join(
        f"${{upstream.api[{i % 64 + 1}].body.x}}" for i in range(30_000)
    )})
    t0 = _t.perf_counter()
    refs = svc.refs_from_template(text)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert len(refs) <= 64
    # 全量套件并发跑时计时会抖；阈值放宽到 500ms（仍能抓住 200ms+ 回归）
    assert elapsed < 500, f"病态模板扫描 {elapsed:.1f}ms，时限失效"


def test_string_literal_inside_placeholder_is_not_a_ref():
    """占位符表达式里的字符串字面量不是引用（第 13 轮 P3-1）。"""
    assert svc.refs_from_placeholders(
        "${default(upstream.api[12].body.x, 'upstream.api[99]')}"
    ) == {("api", 12)}


def test_over_1mb_template_scan_is_time_bounded():
    """>1MB 模板分支也必须带 deadline + 单次工作量上限。"""
    import time as _t

    text = "upstream " + "${" * 600_000  # >1MB
    t0 = _t.perf_counter()
    refs = svc.refs_from_template(text)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 500, f">1MB 模板扫描 {elapsed:.1f}ms，时限失效"


def test_header_render_single_value_work_is_capped():
    """渲染侧单条头工作量上限 200k（与服务层同口径，第 13 轮 P2）。"""
    from app.routers.mock import _HEADER_EXPR_SCAN_MAX_WORK

    assert _HEADER_EXPR_SCAN_MAX_WORK == 200_000



@pytest.mark.asyncio
async def test_other_platform_headers_cannot_be_spoofed(session):
    """X-Mock-Api-Id/Example-Id/Matched-Rule 也不允许被小写同名头冒充。"""
    from sqlalchemy import update

    p = await _seed_project(session, "spoof4")
    await session.execute(update(Project).where(Project.id == p.id).values(
        global_headers={
            "x-mock-api-id": "999",
            "x-mock-example-id": "888",
            "x-mock-matched-rule": "fake",
        }))
    await session.commit()
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({"v": 1}))
    r = await _get(None, "/mock/spoof4/b")
    assert r.status_code == 200
    assert r.headers.get("x-mock-api-id") == str(b.id)
    assert r.headers.get("x-mock-example-id") != "888"
    assert r.headers.get("x-mock-matched-rule") != "fake"


def test_huge_list_header_is_skipped_before_str():
    """10MB list 头不能先 str() 再判长度（第 13 轮 P2）。"""
    import time as _t

    big = ["x" * 1000 for _ in range(10_000)]  # ~10MB
    t0 = _t.perf_counter()
    refs = svc.refs_from_any({"X-Big": big})
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 50, f"10MB list 头扫描 {elapsed:.1f}ms，str 前长度闸失效"


def test_unicode_escaped_dollar_is_not_early_exited():
    """JSON `\u0024{...}` 解析后是 `${...}`，不能因原文没有 `$` 而早退。"""
    raw = '{"v": "\\u0024{upstream.api[1].body.x}"}'
    assert svc.refs_from_template(raw) == {("api", 1)}


def test_sql_comment_only_placeholder_early_exits():
    """只在注释里出现 :upstream. 的 SQL 不跑词法。"""
    import time as _t

    sql = "-- :upstream.api.1.body.x\n" + "SELECT " + "x, " * 200_000 + "1"
    t0 = _t.perf_counter()
    refs = svc.refs_from_sql(sql)
    elapsed = (_t.perf_counter() - t0) * 1000
    assert refs == set()
    assert elapsed < 100, f"注释占位 SQL 扫描 {elapsed:.1f}ms，早退失效"


def test_response_headers_size_limit_validator():
    from app.schemas.example import _check_response_headers_size

    _check_response_headers_size({"X": "small"})
    try:
        _check_response_headers_size({"X": "x" * 300_000})
    except ValueError as e:
        assert "256KB" in str(e) or "262144" in str(e)
    else:  # pragma: no cover
        raise AssertionError("超长响应头未被拒绝")


def test_sql_string_literal_comment_marker_does_not_hide_ref():
    """字符串字面量里的 `--` 不能把后面的真引用一起剥掉（第 13 轮 P2）。"""
    assert svc.refs_from_sql(
        "SELECT '--' AS marker, :upstream.api.7.body.v FROM t"
    ) == {("api", 7)}
    assert svc.refs_from_sql(
        "SELECT 'a--b' AS x, :upstream.api.8.body.v FROM t"
    ) == {("api", 8)}


def test_cache_key_separates_template_and_sql():
    """同一段文本的模板扫描结果不能污染 SQL 扫描（第 13 轮 P2）。"""
    text = '{"v": "${upstream.api[1].body.x}"}'
    assert svc.refs_from_template(text) == {("api", 1)}
    # SQL 扫描器看同一段文本：没有 :upstream. 占位，应为空
    assert svc.refs_from_sql(text) == set()


def test_truncated_scan_result_is_not_cached(monkeypatch):
    """被时限截断的残缺结果不能固化进 LRU（第 13 轮 P2）。"""
    svc._ref_cache.clear()
    text = json.dumps({"v": " ".join(
        f"${{upstream.api[{i % 64 + 1}].body.x}}" for i in range(2000)
    )})
    monkeypatch.setattr(svc, "MAX_TEMPLATE_SCAN_TIME_S", 1e-9)
    first = svc.refs_from_template(text)
    monkeypatch.setattr(svc, "MAX_TEMPLATE_SCAN_TIME_S", 5.0)
    second = svc.refs_from_template(text)
    assert len(second) > len(first), (len(first), len(second))



@pytest.mark.asyncio
async def test_example_save_populates_upstream_refs_column(session):
    """保存模板时 ORM 事件把引用算好落库（运行时不再扫描）。"""
    p = await _seed_project(session, "savecol")
    a = await _seed_api(session, p, "/a")
    ex = ApiExample(
        api_id=a.id, is_default=True,
        response_body='{"v": "${upstream.api[7].body.x}"}',
        response_headers={"X": "${upstream.example[8].body.y}"},
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    assert svc.refs_from_column(ex.upstream_refs) == {("api", 7), ("example", 8)}



@pytest.mark.asyncio
async def test_truncated_save_scan_writes_null_not_partial(session):
    """扫描被预算截断时保存 NULL，不能把残缺引用写进列（P3-2）。

    NULL 会在运行时回退扫描；残缺列非 NULL 后运行时不再回退，引用永久丢。
    """
    p = await _seed_project(session, "truncsave")
    a = await _seed_api(session, p, "/t")
    # 大量未闭合 ${ 会让全量扫描触发引擎的重扫预算（report=True）
    patho = (
        "x" * 20_000
        + "".join("${" for _ in range(4_000))
        + "${upstream.api[7].body.x}"
    )
    ex = ApiExample(
        api_id=a.id, is_default=True, response_body=patho,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    assert ex.upstream_refs is None


@pytest.mark.asyncio
async def test_operation_save_populates_upstream_refs_column(session):
    """保存数据银行操作时把 SQL 引用算好落库。"""
    from app.models.bank_operation import BankOperation

    p = await _seed_project(session, "saveop")
    op = BankOperation(
        project_id=p.id, name="q", op_type="db_query", datasource_id=None,
        sql_text="SELECT 1 WHERE a = :upstream.api.9.body.x", capture_rules=[],
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    assert svc.refs_from_column(op.upstream_refs) == {("api", 9)}



@pytest.mark.asyncio
async def test_mock_uses_stored_refs_without_scanning(session, monkeypatch):
    """运行时不得再扫描模板（扫描已在保存时完成）。"""
    async def boom(*a, **k):
        raise AssertionError("运行时不应扫描模板")

    monkeypatch.setattr("app.routers.mock.refs_from_template", boom)
    p = await _seed_project(session, "noscan")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"order_id": "O-1"}))
    b = await _seed_api(session, p, "/b")
    await _seed_example(session, b, json.dumps({
        "v": "${upstream.api[%d].body.order_id}" % a.id,
    }))
    assert (await _get(None, "/mock/noscan/a")).status_code == 200
    r = await _get(None, "/mock/noscan/b")
    assert r.status_code == 200, r.text
    assert r.json() == {"v": "O-1"}



@pytest.mark.asyncio
async def test_legacy_null_example_is_backfilled_on_first_request(session):
    """存量 NULL 行回退扫描后必须回写列，避免每请求重扫（第 14 轮 P2-1）。"""
    from sqlalchemy import update

    p = await _seed_project(session, "legacy")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"order_id": "O-1"}))
    b = await _seed_api(session, p, "/b")
    b_ex = await _seed_example(session, b, json.dumps({
        "v": "${upstream.api[%d].body.order_id}" % a.id,
    }))
    # 模拟 0054 之前的存量行
    await session.execute(update(ApiExample).where(
        ApiExample.id == b_ex.id).values(upstream_refs=None))
    await session.commit()
    assert (await _get(None, "/mock/legacy/a")).status_code == 200
    assert (await _get(None, "/mock/legacy/b")).status_code == 200
    await session.refresh(b_ex)
    assert b_ex.upstream_refs is not None
    assert {x["id"] for x in b_ex.upstream_refs} == {a.id}



@pytest.mark.asyncio
async def test_save_time_scan_ignores_runtime_deadline(session, monkeypatch):
    """保存时扫描必须用全量模式：运行时时限不能把残缺结果落库（第 14 轮 P2-2）。"""
    monkeypatch.setattr(svc, "MAX_TEMPLATE_SCAN_TIME_S", 1e-9)
    p = await _seed_project(session, "savefull")
    a = await _seed_api(session, p, "/a")
    ex = ApiExample(
        api_id=a.id, is_default=True,
        response_body='{"v": "${upstream.api[7].body.x}"}',
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    assert svc.refs_from_column(ex.upstream_refs) == {("api", 7)}



@pytest.mark.asyncio
async def test_unrelated_update_keeps_good_refs(session):
    """只改名字不能重算/覆盖已算好的引用列（第 14 轮 P2-2）。"""
    p = await _seed_project(session, "unrel")
    a = await _seed_api(session, p, "/a")
    ex = ApiExample(
        api_id=a.id, is_default=True,
        response_body='{"v": "${upstream.api[7].body.x}"}',
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    before = svc.refs_from_column(ex.upstream_refs)
    ex.name = "renamed"
    await session.commit()
    await session.refresh(ex)
    assert svc.refs_from_column(ex.upstream_refs) == before == {("api", 7)}


def test_postgres_jsonb_operator_does_not_hide_ref():
    """PG `#>>` 在 MySQL 词法里是注释；取两种方言并集后必须扫到引用。"""
    sql = (
        "SELECT * FROM orders WHERE meta #>> '{id}' = "
        ":upstream.api.12.body.order_id"
    )
    assert svc.refs_from_sql(sql) == {("api", 12)}



@pytest.mark.asyncio
async def test_legacy_null_scan_failure_still_200(session, monkeypatch):
    """存量 NULL 行回退扫描抛错也不能把 mock 打成 500（第 14 轮 P2）。"""
    from sqlalchemy import update

    p = await _seed_project(session, "legacyfail")
    b = await _seed_api(session, p, "/b")
    b_ex = await _seed_example(session, b, json.dumps({
        "v": "${default(upstream.api[1].body.x, 'fb')}",
    }))
    await session.execute(update(ApiExample).where(
        ApiExample.id == b_ex.id).values(upstream_refs=None))
    await session.commit()

    async def boom(*a, **k):
        raise RuntimeError("scan down")

    monkeypatch.setattr("app.routers.mock.refs_from_template", boom)
    r = await _get(None, "/mock/legacyfail/b")
    assert r.status_code == 200, r.text
    assert r.json() == {"v": "fb"}



@pytest.mark.asyncio
async def test_save_full_scans_single_string_over_1mb(session):
    """保存时 full 扫描不能按 1MB 截断单个大字符串（第 14 轮 P3）。"""
    p = await _seed_project(session, "bigstr")
    a = await _seed_api(session, p, "/a")
    big = "x" * 1_200_000 + "${upstream.api[7].body.x}"
    ex = ApiExample(
        api_id=a.id, is_default=True,
        response_body=json.dumps({"v": big}),
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    assert svc.refs_from_column(ex.upstream_refs) == {("api", 7)}


def test_refs_column_is_capped_and_parsed_fast():
    """引用列最多 64 个；解析大列表只取前 64（第 14 轮 P2）。"""
    from app.models.upstream_snapshot import MAX_REFS_COLUMN, refs_from_column, refs_to_column

    many = {("api", i) for i in range(1, 5001)}
    col = refs_to_column(many)
    assert len(col) == MAX_REFS_COLUMN
    assert refs_from_column(col) == {("api", i) for i in range(1, 65)}
    # 脏列：超出上限的列表也只解析前 64，不随长度放大
    dirty = [{"kind": "api", "id": i} for i in range(1, 200_001)]
    assert refs_from_column(dirty) == {("api", i) for i in range(1, 65)}



@pytest.mark.asyncio
async def test_static_content_type_survives_dynamic_header_budget(session, monkeypatch):
    """动态头预算耗尽不能丢掉后面的静态 Content-Type（第 17 轮 P2）。"""
    monkeypatch.setattr("app.routers.mock._HEADER_SCAN_TIME_BUDGET", 0.0)
    p = await _seed_project(session, "ctkeep")
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"v": "ok"}), headers={
        "X-Dyn": "${upstream.api[%d].body.x}" % a.id,
        "Content-Type": "text/html; charset=utf-8",
    })
    r = await _get(None, "/mock/ctkeep/a")
    assert r.status_code == 200, r.text
    assert r.headers.get("content-type", "").startswith("text/html")


def test_save_schema_rejects_oversize_template_and_sql():
    """保存侧体积闸：模板 >1MB / SQL >256KB 直接 422，避免全量扫描冻结事件循环。"""
    import pydantic

    from app.schemas.bank import OperationCreate
    from app.schemas.example import ExampleCreate

    ExampleCreate(name="e", response_body="x" * 1_000_001) if False else None
    try:
        ExampleCreate(name="e", response_body="x" * 1_000_001)
    except pydantic.ValidationError:
        pass
    else:  # pragma: no cover
        raise AssertionError("1MB+ 模板未被拒绝")
    try:
        OperationCreate(name="q", op_type="db_query", sql_text="x" * 262_145)
    except pydantic.ValidationError:
        pass
    else:  # pragma: no cover
        raise AssertionError("256KB+ SQL 未被拒绝")



@pytest.mark.asyncio
async def test_read_models_do_not_reject_legacy_oversize(session):
    """读模型不能带保存侧 max_length：存量 >1MB 模板/ >256KB SQL 必须能读。"""
    from app.schemas.bank import OperationRead
    from app.schemas.example import ExampleRead

    p = await _seed_project(session, "readbig")
    a = await _seed_api(session, p, "/a")
    ex = ApiExample(
        api_id=a.id, is_default=True,
        response_body="x" * 1_200_000,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    ExampleRead.model_validate(ex)  # 不抛

    from app.models.bank_operation import BankOperation
    op = BankOperation(
        project_id=p.id, name="q", op_type="db_query",
        sql_text="SELECT 1 -- " + "x" * 300_000, capture_rules=[],
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    OperationRead.model_validate(op)  # 不抛


def test_apis_router_has_upstream_helpers_imported():
    """clone_api 的 legacy NULL 分支用到的名字必须在 apis 模块可见（第 23 轮 P1）。"""
    import app.routers.apis as apis_module

    assert callable(getattr(apis_module, "refs_for_save_template", None))
    assert callable(getattr(apis_module, "refs_to_column", None))


def test_import_model_has_no_body_size_cap():
    """导入校验不能带 1MB 上限：存量 >1MB 模板必须能导出再导入。"""
    from app.schemas.example import ExampleCreate, ExampleImportBase

    big = "x" * 1_200_000
    ExampleImportBase(response_body=big)  # 不抛
    ExampleImportBase(
        response_body=big,
        response_headers={"X": "y" * 300_000},
    )  # 头也不受 256KB 闸
    try:
        ExampleCreate(response_body=big)
    except Exception:
        pass
    else:  # pragma: no cover
        raise AssertionError("create 仍应有 1MB 上限")



@pytest.mark.asyncio
async def test_snapshot_recording_env_toggle_and_return_snapshot_false(session, monkeypatch):
    """SIMMOCK_UPSTREAM_SNAPSHOT_RECORD=0 跳过写库；return_snapshot=False 省略回读 SELECT。"""
    p = await _seed_project(session, "uptog")
    api = await _seed_api(session, p, "/a")
    ex = await _seed_example(session, api, '{"v": 1}')

    monkeypatch.setenv("SIMMOCK_UPSTREAM_SNAPSHOT_RECORD", "0")
    assert svc.snapshot_recording_enabled() is False

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/uptog/a", headers={"X-Mock-Session": "sess-toggle"})
        assert r.status_code == 200

    cnt_disabled = (
        await session.execute(
            select(func.count(UpstreamSnapshot.id)).where(
                UpstreamSnapshot.project_id == p.id
            )
        )
    ).scalar_one()
    assert cnt_disabled == 0

    monkeypatch.setenv("SIMMOCK_UPSTREAM_SNAPSHOT_RECORD", "1")
    assert svc.snapshot_recording_enabled() is True
    got = await svc.record_snapshot(
        session,
        project_id=p.id,
        session_key="sess-direct",
        api_id=api.id,
        example_id=ex.id,
        status_code=200,
        body_text='{"ok": true}',
        return_snapshot=False,
    )
    assert got is None
    row = (
        await session.execute(
            select(UpstreamSnapshot).where(
                UpstreamSnapshot.project_id == p.id,
                UpstreamSnapshot.session_key == "sess-direct",
            )
        )
    ).scalar_one_or_none()
    assert row is not None and row.body == '{"ok": true}'
