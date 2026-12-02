"""M18：example.response_format 决定运行时 Content-Type 的派发。

测试覆盖以下场景（修复用户反馈的"模板切了 XML 但响应仍是 JSON"）：

1. 用户在模板上方选了 XML，但响应头里没写 Content-Type
   → 后端应按 response_format='xml' 派发 application/xml
2. 用户既写了 Content-Type 又设置了 response_format → 显式 Content-Type 优先
3. response_format=None（老数据）、headers 也没 Content-Type → 兜底 application/json
4. response_format='html' / 'text' 也要正确派发
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password


async def _seed(session, code: str):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _make_example(session, project, **kwargs):
    api = Api(project_id=project.id, method="GET", path="/r", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex_kwargs = {
        "api_id": api.id,
        "name": "default",
        "is_default": True,
        "status_code": 200,
        "response_body": "<root><ok/></root>",
    }
    ex_kwargs.update(kwargs)
    ex = ApiExample(**ex_kwargs)
    session.add(ex)
    await session.commit()
    return api


@pytest.mark.asyncio
async def test_response_format_xml_dispatches_xml_content_type(session):
    """场景 1：response_format=xml 时即使响应头里没 Content-Type，也按 XML 派发。"""
    p = await _seed(session, "fmt-xml")
    await _make_example(
        session,
        p,
        response_format="xml",
        response_headers=None,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-xml/r")
    assert r.status_code == 200
    # 关键断言：CT 应该是 xml，而不是兜底的 json
    assert r.headers["content-type"].startswith("application/xml")


@pytest.mark.asyncio
async def test_explicit_content_type_overrides_response_format(session):
    """场景 2：显式 Content-Type 始终覆盖 response_format 派发。"""
    p = await _seed(session, "fmt-explicit")
    await _make_example(
        session,
        p,
        response_format="xml",
        # 用户显式给了 text/plain，应当胜过 response_format='xml'
        response_headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-explicit/r")
    assert r.headers["content-type"].startswith("text/plain")


@pytest.mark.asyncio
async def test_no_format_no_header_falls_back_to_json(session):
    """场景 3：response_format=None 且没 Content-Type → 兜底 json。"""
    p = await _seed(session, "fmt-fallback")
    await _make_example(
        session,
        p,
        response_format=None,
        response_headers=None,
        response_body='{"a":1}',
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-fallback/r")
    assert r.headers["content-type"].startswith("application/json")


@pytest.mark.asyncio
async def test_response_format_html_and_text(session):
    """场景 4：html / text 派发。"""
    p = await _seed(session, "fmt-html")
    await _make_example(
        session,
        p,
        response_format="html",
        response_body="<p>hi</p>",
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-html/r")
    assert r.headers["content-type"].startswith("text/html")

    # 再来一个 text 的项目
    p2 = await _seed(session, "fmt-text")
    await _make_example(
        session,
        p2,
        response_format="text",
        response_body="plain",
    )
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-text/r")
    assert r.headers["content-type"].startswith("text/plain")


@pytest.mark.asyncio
async def test_response_format_header_key_case_insensitive(session):
    """场景 5：哪怕用户把 Content-Type 写成 content-type 也要识别为"显式"，
    避免把 response_format 派发上来覆盖用户意图。"""
    p = await _seed(session, "fmt-case")
    await _make_example(
        session,
        p,
        response_format="xml",
        response_headers={"content-type": "text/html"},
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-case/r")
    # 大小写不敏感判定 → 视为显式 → text/html 胜出
    assert r.headers["content-type"].startswith("text/html")


@pytest.mark.asyncio
async def test_global_headers_merged_and_stub_overrides(session):
    """REQ-028：全局头附加到所有响应；模板同名头覆盖全局。"""
    p = await _seed(session, "fmt-gh")
    p.global_headers = {"X-Global": "g", "X-Both": "global"}
    await session.commit()
    await _make_example(
        session,
        p,
        response_format="json",
        response_body='{"ok": true}',
        response_headers={"Content-Type": "application/json", "X-Both": "stub"},
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/mock/fmt-gh/r")
    assert r.status_code == 200
    assert r.headers["x-global"] == "g"
    assert r.headers["x-both"] == "stub"


@pytest.mark.asyncio
async def test_latency_split_render_delay_total(session):
    """REQ-022：人工延迟拆出 delay_ms，total = latency + delay。"""
    p = await _seed(session, "fmt-delay")
    await _make_example(
        session, p, response_format="json", response_body='{"ok": true}',
        delay_strategy="fixed", delay_min=300, delay_max=300,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/fmt-delay/r")
    assert r.status_code == 200
    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].delay_ms == 300
    assert logs[0].total_ms == (logs[0].latency_ms or 0) + 300
