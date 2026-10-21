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
from sqlalchemy import select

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


async def _seed_example(session, api: Api, body: str) -> ApiExample:
    ex = ApiExample(api_id=api.id, is_default=True, response_body=body)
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
    # 值两端空白被去掉
    assert svc.normalize_session({"X-Mock-Session": "  s1  "}) == "s1"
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
