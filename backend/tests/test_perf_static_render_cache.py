"""性能优化专项测试：父进程静态渲染缓存、合并 mock_render IPC 与模板引擎热路径。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services import mock_cache, render_isolated as ri, static_render_cache
from app.template.context import build_default_context
from app.template.engine import render_text_with_meta
from app.template.errors import TemplateRenderError
from app.template.functions import build_function_namespace
from app.template.functions.faker_fns import (
    faker_namespace,
    marked_codes,
    marked_namespaces,
)
from app.template.json_ast import clear_ast_cache, render_json_with_meta
from app.template.sandbox import eval_expression


async def _seed_mock(
    session,
    *,
    code: str,
    routes: list[tuple[str, str, dict[str, str], str]],
) -> None:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    for path, body, hdrs, fmt in routes:
        api = Api(project_id=p.id, method="GET", path=path, match_type="exact")
        session.add(api)
        await session.commit()
        await session.refresh(api)
        session.add(
            ApiExample(
                api_id=api.id,
                is_default=True,
                status_code=200,
                response_format=fmt,
                response_body=body,
                response_headers=hdrs,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_static_render_cache_skips_repeat_subprocess_calls(session, monkeypatch):
    from app.main import app
    from app.routers import mock as mock_router

    static_render_cache.clear()
    await _seed_mock(
        session,
        code="perfstat1",
        routes=[("/ok", '{"code":0,"msg":"ok","n":42}', {"X-Static": "yes"}, "json")],
    )

    calls: list[dict] = []
    orig_run_render = mock_router.run_render

    async def spy_run_render(fn, payload, **kwargs):
        calls.append(payload)
        return await orig_run_render(fn, payload, **kwargs)

    monkeypatch.setattr(mock_router, "run_render", spy_run_render)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r1 = await c.get("/mock/perfstat1/ok")
        assert r1.status_code == 200
        assert r1.json() == {"code": 0, "msg": "ok", "n": 42}
        assert r1.headers.get("X-Static") == "yes"
        assert len(calls) == 1

        r2 = await c.get("/mock/perfstat1/ok")
        assert r2.status_code == 200
        assert r2.json() == {"code": 0, "msg": "ok", "n": 42}
        assert r2.headers.get("X-Static") == "yes"
        # 第二次命中父进程静态渲染缓存，不再进 run_render / 子进程 IPC
        assert len(calls) == 1

    st = static_render_cache.stats()
    assert st["hits"] >= 1
    assert st["entries"] >= 1


@pytest.mark.asyncio
async def test_static_render_cache_never_caches_dynamic_bodies_or_headers(
    session, monkeypatch
):
    from app.main import app
    from app.routers import mock as mock_router

    static_render_cache.clear()
    await _seed_mock(
        session,
        code="perfdyn1",
        routes=[
            (
                "/cond",
                '{"$if": "request.query.x == \'1\'", "$then": {"branch": 1}, "$else": {"branch": 2}}',
                {},
                "json",
            ),
            (
                "/stat-body-dyn-hdr",
                '{"static": true}',
                {"X-Val": "${request.query.v}"},
                "json",
            ),
            (
                "/text-dyn",
                "hi-${request.query.name}",
                {},
                "text",
            ),
        ],
    )

    ops: list[str] = []
    orig_run_render = mock_router.run_render

    async def spy_run_render(fn, payload, **kwargs):
        ops.append(str(payload.get("op", "default")))
        return await orig_run_render(fn, payload, **kwargs)

    monkeypatch.setattr(mock_router, "run_render", spy_run_render)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r_a = await c.get("/mock/perfdyn1/cond?x=1")
        r_b = await c.get("/mock/perfdyn1/cond?x=2")
        assert r_a.json() == {"branch": 1}
        assert r_b.json() == {"branch": 2}

        t_a = await c.get("/mock/perfdyn1/text-dyn?name=alice")
        t_b = await c.get("/mock/perfdyn1/text-dyn?name=bob")
        assert t_a.text == "hi-alice"
        assert t_b.text == "hi-bob"

        # 静态 body + 动态头：第 1 次合并 mock_render，第 2 次 body 命中父进程缓存、头走 text_batch
        ops.clear()
        h1 = await c.get("/mock/perfdyn1/stat-body-dyn-hdr?v=first")
        h2 = await c.get("/mock/perfdyn1/stat-body-dyn-hdr?v=second")
        assert h1.json() == {"static": True} and h1.headers["X-Val"] == "first"
        assert h2.json() == {"static": True} and h2.headers["X-Val"] == "second"
        assert ops == ["mock_render", "text_batch"]


@pytest.mark.asyncio
async def test_mock_render_single_ipc_and_header_effect_abort(session, monkeypatch):
    from app.main import app
    from app.routers import mock as mock_router

    static_render_cache.clear()
    await _seed_mock(
        session,
        code="perfmerge1",
        routes=[
            (
                "/both-dyn",
                '{"q": "${request.query.b}", "n": 1}',
                {"X-H": "${request.query.h}"},
                "json",
            ),
            (
                "/bad-hdr-effect",
                '{"ok": true}',
                {"X-Net": "${http_try('http://127.0.0.1:1/x')}"},
                "json",
            ),
        ],
    )

    calls: list[dict] = []
    orig_run_render = mock_router.run_render

    async def spy_run_render(fn, payload, **kwargs):
        calls.append(payload)
        return await orig_run_render(fn, payload, **kwargs)

    monkeypatch.setattr(mock_router, "run_render", spy_run_render)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/perfmerge1/both-dyn?h=hdr1&b=body1")
        assert r.status_code == 200
        assert r.headers.get("X-H") == "hdr1"
        assert r.json() == {"q": "body1", "n": 1}
        assert len(calls) == 1
        assert calls[0]["op"] == "mock_render"

        r_eff = await c.get("/mock/perfmerge1/bad-hdr-effect")
        assert r_eff.status_code in (400, 502, 500)
        assert r_eff.status_code != 200


def test_static_render_cache_unit_eviction_and_entry_cap(monkeypatch):
    static_render_cache.clear()
    monkeypatch.setattr(static_render_cache, "_MAX_ENTRIES", 2)
    monkeypatch.setattr(static_render_cache, "_MAX_BYTES", 20)
    monkeypatch.setattr(static_render_cache, "_MAX_ENTRY_BYTES", 12)

    # 单条超 _MAX_ENTRY_BYTES 不缓存
    static_render_cache.put(True, "k_big", "0123456789abcdef")
    assert static_render_cache.get(True, "k_big") is None
    assert static_render_cache.stats()["entries"] == 0

    static_render_cache.put(True, "k1", "12345678")  # 8B
    static_render_cache.put(True, "k2", "abcdefgh")  # 8B (total 16B)
    assert static_render_cache.get(True, "k1") == "12345678"  # touch k1
    static_render_cache.put(True, "k3", "ijklmnop")  # 8B -> evict k2 (LRU)
    assert static_render_cache.get(True, "k2") is None
    assert static_render_cache.get(True, "k1") == "12345678"
    assert static_render_cache.get(True, "k3") == "ijklmnop"
    assert static_render_cache.stats()["bytes"] <= 20


def test_template_engine_hotpath_fastpaths_preserve_semantics():
    clear_ast_cache()
    ctx = build_default_context()

    # render_json_with_meta / render_text_with_meta 静态元信息
    out_static, is_st = render_json_with_meta('{"a": 1, "b": "plain"}', ctx)
    assert is_st is True and '"a":1' in out_static.replace(" ", "")

    out_txt_static, is_txt_st = render_text_with_meta("hello world", ctx)
    assert is_txt_st is True and out_txt_static == "hello world"

    # $set / $if / repeat 不误判为静态；去掉 deepcopy 后每轮仍彼此隔离
    tpl_loop = (
        '{"items": ["${repeat(range(5), as=\'i\')}", '
        '{"i": "${i}", "flag": {"$if": "i % 2 == 0", "$then": "even", "$else": "odd"}}]}'
    )
    out_loop, is_loop_st = render_json_with_meta(tpl_loop, ctx)
    assert is_loop_st is False
    import json

    parsed = json.loads(out_loop)
    assert [x["flag"] for x in parsed["items"]] == ["even", "odd", "even", "odd", "even"]

    # 指令笔误在缓存命中场景仍报错
    with pytest.raises(TemplateRenderError):
        render_json_with_meta('{"$iff": 1}', ctx)

    # sandbox bare-identifier fast path & Undefined / keyword guards
    assert eval_expression("foo", {"foo": 123}) == 123
    assert eval_expression("true", {}) is True
    assert eval_expression("none", {}) is None
    with pytest.raises(TemplateRenderError):
        eval_expression("missing_var", {})

    from jinja2 import StrictUndefined

    with pytest.raises(TemplateRenderError):
        eval_expression("u", {"u": StrictUndefined(name="u")})

    # _FakerNamespace 缓存不影响私有属性拦截与动态生成
    fn = faker_namespace("zh_CN")
    with pytest.raises(AttributeError):
        _ = fn._hidden_attr
    vals = {fn.uuid4() for _ in range(5)}
    assert len(vals) == 5

    # marked_namespaces 返回副本且不互相污染
    m1 = marked_namespaces()
    m1["injected"] = "bad"
    m2 = marked_namespaces()
    assert "injected" not in m2
    assert len(marked_codes()) >= 50
    ns = build_function_namespace()
    assert "faker_en" in ns and "http_get" in ns



def test_two_frame_body_error_preserves_origin_and_message_en():
    """F-06 回归：两帧路径下 body 错误透传 origin 与 message_en。"""
    from app.routers.mock import _extract_mock_render_body

    with pytest.raises(TemplateRenderError) as exc_info:
        _extract_mock_render_body(
            {"body": ("err", "render_timeout", "中文超时", None, "English timeout", "timeout")},
            True,
            '{"a":1}',
        )
    assert exc_info.value.origin == "timeout"
    assert getattr(exc_info.value, "message_en", "") == "English timeout"
