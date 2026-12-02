"""B4-01 契约测试：http_* 单一源、typed 失败与 strict 上下文。

覆盖验收 31/41/43/44/51/52/53/64：
- 五个 http 副作用函数名与 ``export()`` 双向一致；
- ``http_try`` 失败返回 dict、不抛错；
- ``http_require`` 失败抛 ``TemplateEffectError``（``TemplateRenderError`` 子类）；
- 形状按 spec §8.1：``text``/``json``，没有 ``body``；
- ``strict_http_effects`` 在**上下文构造处**消费，并能穿过 spawn 边界；
- preview 的 CT 走 strict、body 走非 strict（spec §8.2）；
- JSON 单占位符不把 ``template_effect_failed`` 包成 ``expression_error``；
- 非 strict 保持旧契约（``http_get`` 失败仍是 ``null``）；
- SSRF：``file://`` 拒绝、私网默认拒绝、重定向不跟随。
"""

from __future__ import annotations

import socket
import ssl
from typing import Any

import httpx
import pytest

from app.template.context import build_default_context
from app.template.engine import render_text
from app.template.errors import TemplateEffectError, TemplateRenderError
from app.template.functions import http_fns
from app.template.functions.http_fns import (
    HTTP_EFFECT_FUNCTIONS,
    http_require,
    http_try,
)

# 字面量公网 IP：_safe_url 直接解析，不依赖运行环境的 DNS。
PUBLIC_URL = "https://93.184.216.34/api"

EXPECTED_HTTP_EFFECT_FUNCTIONS = {
    "http_get",
    "http_post",
    "http_request",
    "http_try",
    "http_require",
}


class _FakeClient:
    """httpx.Client 替身：不联网，但保留 follow_redirects 的真实语义。

    ``follow_redirects=True`` 时会真的"再请求一次"，这样"重定向不跟随"
    的用例才能被变异（代码一旦开启跟随，调用次数与最终状态都会变红）。
    """

    calls: list[tuple[str, str]] = []
    status = 200
    text = '{"a": 1}'
    headers: dict[str, str] = {"content-type": "application/json"}
    exc: Exception | None = None
    last_kwargs: dict[str, Any] = {}

    def __init__(self, **kwargs: Any) -> None:
        type(self).last_kwargs = dict(kwargs)
        self._follow = kwargs.get("follow_redirects") is True

    def __enter__(self) -> "_FakeClient":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if type(self).exc is not None:
            raise type(self).exc
        type(self).calls.append((method, url))
        if self._follow and type(self).status in (301, 302, 303, 307, 308):
            type(self).calls.append((method, url))
            return httpx.Response(
                200, headers=type(self).headers, text="followed"
            )
        return httpx.Response(
            type(self).status, headers=type(self).headers, text=type(self).text
        )


@pytest.fixture
def fake_client(monkeypatch):
    _FakeClient.calls = []
    _FakeClient.status = 200
    _FakeClient.text = '{"a": 1}'
    _FakeClient.headers = {"content-type": "application/json"}
    _FakeClient.exc = None
    _FakeClient.last_kwargs = {}
    monkeypatch.setattr(http_fns.httpx, "Client", _FakeClient)
    return _FakeClient


def _deny_private(monkeypatch) -> None:
    """私网总开关关闭 + 空名单：不碰数据库，判定失败即拒绝。"""
    monkeypatch.setattr(http_fns, "is_http_private_allowed", lambda: False)
    monkeypatch.setattr(http_fns, "get_http_allowlist", lambda: [])


# ---------------------------------------------------------------------------
# ① 单一源：五个名字与 export() 双向一致
# ---------------------------------------------------------------------------


def test_http_effect_functions_match_export_both_directions():
    exported = http_fns.export()

    # 先钉死契约集合（不是拿 export() 自证）：从常量里删名字必须变红。
    assert set(HTTP_EFFECT_FUNCTIONS) == EXPECTED_HTTP_EFFECT_FUNCTIONS
    assert set(exported) == EXPECTED_HTTP_EFFECT_FUNCTIONS
    assert set(exported) == set(HTTP_EFFECT_FUNCTIONS)
    for name, fn in exported.items():
        assert callable(fn), name


# ---------------------------------------------------------------------------
# ② http_try：失败返回 dict，不抛错
# ---------------------------------------------------------------------------


def test_http_try_returns_typed_failure_instead_of_raising(fake_client):
    result = http_try("file:///etc/passwd")

    assert set(result) == {"ok", "status", "headers", "text", "json", "error"}
    assert result["ok"] is False
    assert result["error"] == "invalid_url"
    # 网络类错误没有任何响应事实：字段按 spec §8.1 取空值。
    assert result["status"] is None
    assert result["headers"] == {}
    assert result["text"] == ""
    assert result["json"] is None
    assert fake_client.calls == [], "file:// 必须在建连前被拒绝"


def test_http_try_rejects_private_host_by_default(monkeypatch, fake_client):
    _deny_private(monkeypatch)

    result = http_try("http://127.0.0.1:8080/hook")

    assert result["ok"] is False
    assert result["error"] == "ssrf_blocked"
    assert fake_client.calls == [], "私网默认拒绝，不得发出请求"


def test_http_try_dns_failure_is_typed(monkeypatch, fake_client):
    _deny_private(monkeypatch)

    def _fail(*args: Any, **kwargs: Any):
        raise socket.gaierror("mock dns failure")

    monkeypatch.setattr(http_fns.socket, "getaddrinfo", _fail)

    result = http_try("http://no-such-host.invalid/x")

    assert result["ok"] is False
    assert result["error"] == "dns_error"
    assert fake_client.calls == []


def test_http_try_success_shape(fake_client):
    result = http_try(PUBLIC_URL)

    assert set(result) == {"ok", "status", "headers", "text", "json", "error"}
    assert result["ok"] is True
    assert result["status"] == 200
    assert result["headers"]["content-type"] == "application/json"
    # text 永远是原文；json 只在可解析时是对象（spec §8.1，两者不互相替代）。
    assert result["text"] == '{"a": 1}'
    assert result["json"] == {"a": 1}
    assert result["error"] is None


def test_http_try_non_json_body_keeps_text_and_null_json(fake_client):
    fake_client.status = 200
    fake_client.text = "plain text"
    fake_client.headers = {"content-type": "text/plain"}

    result = http_try(PUBLIC_URL)

    assert result["ok"] is True
    assert result["text"] == "plain text"
    assert result["json"] is None


def test_http_try_http_error_status_is_typed_failure(fake_client):
    fake_client.status = 500
    fake_client.text = "boom"
    fake_client.headers = {"content-type": "text/plain"}

    result = http_try(PUBLIC_URL)

    assert result["ok"] is False
    assert result["error"] == "http_status"
    assert result["status"] == 500
    assert result["text"] == "boom"
    assert result["json"] is None


def test_http_try_timeout_is_typed(fake_client):
    fake_client.exc = httpx.TimeoutException("slow")

    result = http_try(PUBLIC_URL)

    assert result["ok"] is False
    assert result["error"] == "timeout"


def test_http_try_tls_error_is_typed(fake_client):
    exc = httpx.ConnectError("tls handshake failed")
    exc.__cause__ = ssl.SSLError("certificate verify failed")
    fake_client.exc = exc

    result = http_try(PUBLIC_URL)

    assert result["ok"] is False
    assert result["error"] == "tls_error"


def test_http_try_does_not_follow_redirects(fake_client):
    fake_client.status = 302
    fake_client.headers = {"location": "https://93.184.216.34/next"}
    fake_client.text = ""

    result = http_try("https://93.184.216.34/start")

    assert result["ok"] is True
    assert result["status"] == 302
    assert len(fake_client.calls) == 1, "重定向必须原样返回，不得自动跟随"
    assert fake_client.last_kwargs.get("follow_redirects") is not True


# ---------------------------------------------------------------------------
# ③ http_require：失败抛 TemplateEffectError
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1/hook"])
def test_http_require_failure_raises_typed_error(monkeypatch, url):
    _deny_private(monkeypatch)

    with pytest.raises(TemplateEffectError) as excinfo:
        http_require(url)

    err = excinfo.value
    assert isinstance(err, TemplateRenderError)
    assert err.code == "template_effect_failed"


def test_http_require_http_error_raises(fake_client):
    fake_client.status = 503
    fake_client.text = "down"

    with pytest.raises(TemplateEffectError) as excinfo:
        http_require(PUBLIC_URL)

    assert excinfo.value.code == "template_effect_failed"
    assert "503" in excinfo.value.message


def test_http_require_success_shape(fake_client):
    result = http_require(PUBLIC_URL)

    assert set(result) == {"status", "headers", "text", "json"}
    assert result["status"] == 200
    assert result["headers"]["content-type"] == "application/json"
    assert result["text"] == '{"a": 1}'
    assert result["json"] == {"a": 1}


# ---------------------------------------------------------------------------
# ④/⑤ strict 上下文与非 strict 旧契约
# ---------------------------------------------------------------------------


def test_render_text_strict_turns_http_try_failure_into_typed_error():
    ctx = build_default_context()

    with pytest.raises(TemplateEffectError) as excinfo:
        render_text(
            "${http_try('file:///etc/passwd')}", ctx, strict_http_effects=True
        )

    assert excinfo.value.code == "template_effect_failed"


def test_render_text_strict_does_not_mutate_caller_ctx():
    ctx = build_default_context()
    original = ctx["http_try"]

    with pytest.raises(TemplateEffectError):
        render_text(
            "${http_try('file:///etc/passwd')}", ctx, strict_http_effects=True
        )

    assert ctx["http_try"] is original, "strict 必须用 ctx 副本，不能污染调用方"


def test_render_text_non_strict_keeps_legacy_contract():
    ctx = build_default_context()

    # http_get 的 None 契约在 strict / 非 strict 下都不变（spec §8.5）。
    assert render_text("${http_get('file:///etc/passwd')}", ctx) == "null"
    assert (
        render_text(
            "${http_get('file:///etc/passwd')}", ctx, strict_http_effects=True
        )
        == "null"
    )
    # 非 strict 的 http_try 失败仍以 dict 形状参与渲染，而不是抛错。
    rendered = render_text("${http_try('file:///etc/passwd')}", ctx)
    assert "invalid_url" in rendered


def test_http_require_raises_in_both_contexts():
    ctx = build_default_context()

    for strict in (False, True):
        with pytest.raises(TemplateEffectError) as excinfo:
            render_text(
                "${http_require('file:///etc/passwd')}",
                ctx,
                strict_http_effects=strict,
            )
        assert excinfo.value.code == "template_effect_failed"


# ---------------------------------------------------------------------------
# ⑥ strict 标志在上下文构造处消费，并穿过 spawn 边界（spec §8.2）
# ---------------------------------------------------------------------------


def test_context_strict_flag_is_consumed_at_construction():
    """不传 render_text 的 kwarg，只靠 build_default_context 的 flag 就要生效。"""
    ctx = build_default_context(strict_http_effects=True)

    with pytest.raises(TemplateEffectError) as excinfo:
        render_text("${http_try('file:///etc/passwd')}", ctx)
    assert excinfo.value.code == "template_effect_failed"

    # http_get 的 None 契约在 strict 下也不变（spec §8.5）。
    assert render_text("${http_get('file:///etc/passwd')}", ctx) == "null"


def test_spawn_payload_carries_strict_flag_and_legacy_payload_defaults_false():
    from app.services.render_isolated import render_isolated

    tpl = "${http_try('file:///etc/passwd')}"

    strict = render_isolated(
        {
            "op": "text_batch",
            "templates": [tpl],
            "ctx": {},
            "strict_http_effects": True,
        }
    )
    assert strict[0][0] == "err"
    assert strict[0][1] == "template_effect_failed"

    # 旧 caller 的 payload 没有字段：`.get(..., False)` 兼容，仍返回 dict。
    legacy = render_isolated({"op": "text_batch", "templates": [tpl], "ctx": {}})
    assert legacy[0][0] == "ok"
    assert "invalid_url" in legacy[0][1]


# ---------------------------------------------------------------------------
# ⑦ JSON 单占位符保留 typed code（sandbox 必须重抛 TemplateRenderError）
# ---------------------------------------------------------------------------


def test_json_single_placeholder_preserves_template_effect_failed():
    from app.template import render_json

    ctx = build_default_context()

    with pytest.raises(TemplateEffectError) as excinfo:
        render_json('{"x": "${http_require(\'file:///etc/passwd\')}"}', ctx)
    assert excinfo.value.code == "template_effect_failed"


def test_json_single_placeholder_non_strict_try_keeps_dict_value():
    from app.template import render_json

    ctx = build_default_context()
    out = render_json('{"x": "${http_try(\'file:///etc/passwd\')}"}', ctx)

    assert '"invalid_url"' in out


# ---------------------------------------------------------------------------
# ⑧ preview：CT strict / body 非 strict（spec §8.2/§8.5）
# ---------------------------------------------------------------------------


def test_preview_content_type_is_strict_while_body_is_not():
    from app.routers.template_tools import _render_preview_sync

    ctx = build_default_context()
    failing_try = "${http_try('file:///etc/passwd')}"

    with pytest.raises(TemplateEffectError) as excinfo:
        _render_preview_sync(
            "body",
            ctx,
            "text",
            "text",
            is_json=False,
            response_headers={"Content-Type": failing_try},
        )
    assert excinfo.value.code == "template_effect_failed"

    # 同一个 ctx 上的 body 仍走非 strict：dict 参与渲染，不抛错。
    # （用混合文本：裸 `${...}` 单占位会被指令键守卫当成 JSON 模板形状。）
    out, mode = _render_preview_sync(
        f"status={failing_try}", ctx, "text", "text", is_json=False
    )
    assert mode == "text"
    assert "invalid_url" in out


def test_preview_content_type_http_get_keeps_none_contract():
    from app.routers.template_tools import _render_preview_sync

    ctx = build_default_context()
    out, mode = _render_preview_sync(
        "body",
        ctx,
        "text",
        "text",
        is_json=False,
        response_headers={"Content-Type": "${http_get('file:///etc/passwd')}"},
    )

    assert (out, mode) == ("body", "text")


# ---------------------------------------------------------------------------
# ⑨ /mock 响应头：strict 副作用失败是响应级错误（spec §8.5 → 500）
# ---------------------------------------------------------------------------


def test_header_fn_names_derive_http_subset_from_single_source():
    from app.routers.mock import _HEADER_FN_NAMES, _header_expr_known

    assert set(HTTP_EFFECT_FUNCTIONS) <= _HEADER_FN_NAMES
    # faker_ar 不是 http 副作用函数，但它是 manual 里的已知名 —— 必须保留，
    # 否则它的响应头会被 known-gate 判成未知而原样透出（spec §8.1「避免误伤」）。
    assert "faker_ar" not in HTTP_EFFECT_FUNCTIONS
    assert "faker_ar" in _HEADER_FN_NAMES
    assert _header_expr_known("faker_ar.name()")
    assert _header_expr_known("http_try('https://93.184.216.34/x')")


async def test_mock_header_payload_is_strict_and_effect_failure_escapes(monkeypatch):
    from app.routers import mock as mock_router

    captured: dict[str, Any] = {}

    async def _fake_run_render(fn, payload, **kwargs):
        captured.update(payload)
        return [("err", "template_effect_failed", "boom", None)]

    monkeypatch.setattr(mock_router, "run_render", _fake_run_render)

    with pytest.raises(TemplateEffectError):
        await mock_router._render_header_values_isolated(
            ["${http_try('file:///etc/passwd')}"], {}, "example-1"
        )

    assert captured.get("strict_http_effects") is True
    assert captured.get("op") == "text_batch"


async def _seed_mock_example(session, code: str, response_headers: dict[str, Any]):
    """建一个最小项目/接口/示例，直接打 /mock 的端到端链路。"""
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    user = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    api = Api(project_id=project.id, method="GET", path="/r", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    example = ApiExample(
        api_id=api.id,
        name="default",
        is_default=True,
        status_code=200,
        response_body="ok",
        response_headers=response_headers,
    )
    session.add(example)
    await session.commit()


async def test_mock_header_effect_failure_is_500(session):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    await _seed_mock_example(
        session,
        "b402-hdr-500",
        {"X-Probe": "${http_try('file:///etc/passwd')}"},
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.get("/mock/b402-hdr-500/r")

    assert response.status_code == 500
    assert response.json()["error"] == "internal_error"


async def test_mock_header_http_get_failure_stays_200_with_null(session):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    await _seed_mock_example(
        session,
        "b402-hdr-null",
        {"X-Probe": "${http_get('file:///etc/passwd')}"},
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.get("/mock/b402-hdr-null/r")

    assert response.status_code == 200
    assert response.headers["x-probe"] == "null"


async def _auth_headers(session, username: str) -> dict[str, str]:
    from app.models.user import User
    from app.security import create_access_token, hash_password

    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def test_preview_content_type_effect_failure_returns_ok_false(session):
    """spec §8.5：preview 的 CT strict 失败是 200 + ok=false（不是 HTTP 500）。"""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    headers = await _auth_headers(session, "u-b402-preview-ct")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": "body",
                "mode": "text",
                "is_json": False,
                "response_headers": {
                    "Content-Type": "${http_try('file:///etc/passwd')}"
                },
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "template_effect_failed"


async def test_preview_body_stays_non_strict_for_http_try(session):
    """同一端点：body 里的 http_try 仍返回 dict，不需要 CT 也能预览成功。"""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    headers = await _auth_headers(session, "u-b402-preview-body")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": "status=${http_try('file:///etc/passwd')}",
                "mode": "text",
                "is_json": False,
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert "invalid_url" in body["output"]


def test_manual_http_category_matches_http_effect_functions_both_ways():
    """spec §8.1：手册 http 分类与 ``HTTP_EFFECT_FUNCTIONS`` 双向相等。

    单向断言（export ⊆ manual）会漏「手册多写了已删除/未实现的名字」；
    ``faker_ar`` 的反向用例钉住「别把非 http 名误标成 http」。
    """
    from app.template.manual import list_functions

    manual_names = {item["name"] for item in list_functions("http")}
    exported = set(HTTP_EFFECT_FUNCTIONS)

    assert exported <= manual_names, (
        f"HTTP_EFFECT_FUNCTIONS 里有、手册 http 分类缺失：{sorted(exported - manual_names)}"
    )
    assert manual_names <= exported, (
        f"手册 http 分类里有、HTTP_EFFECT_FUNCTIONS 没有：{sorted(manual_names - exported)}"
    )
    assert manual_names == exported

    # 非 http 名不得被误标成 http（faker_ar 是 manual 里的已知名）。
    assert "faker_ar" not in manual_names
    assert "faker_ar" in {item["name"] for item in list_functions("faker_lang")}

    by_name = {item["name"]: item for item in list_functions("http")}
    for name in ("http_try", "http_require"):
        assert name in by_name, f"手册 http 分类缺 {name}"
        returns = by_name[name].get("returns", "")
        assert "text" in returns and "json" in returns, (name, returns)
        assert "body" not in returns, (name, returns)
