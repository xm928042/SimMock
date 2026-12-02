"""AI 多协议（openai_chat / anthropic / openai_responses）+ 出口代理测试。

网络全 mock：只验证分支、解析、文案，不依赖真实供应商。
"""
from __future__ import annotations

import pytest

import app.services.ai_assist as ai_mod


class _FakeResp:
    def __init__(self, status_code, text="", json_data=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data
        self.headers = {}

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json


class _FakeAsyncClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.posts = []  # (url, payload, headers)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        self.posts.append((url, dict(json), dict(headers or {})))
        return self._responses.pop(0)

    async def get(self, url, headers=None):
        raise AssertionError("原生协议探测不应发 GET")


def _patch_net(monkeypatch, fake):
    async def _ok_url(url, **kwargs):
        return True, ""

    async def _pinned(client, url, **kwargs):
        kwargs.pop("extensions", None)
        return await client.post(url, **kwargs)

    async def _pinned_get(client, url, **kwargs):
        kwargs.pop("extensions", None)
        return await client.get(url, **kwargs)

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
    monkeypatch.setattr(ai_mod, "_pinned_post", _pinned)
    monkeypatch.setattr(ai_mod, "_pinned_get", _pinned_get)
    monkeypatch.setattr(ai_mod, "_client_for",
                        lambda proxy, timeout: fake)


def _settings(**kw):
    base = dict(base_url="https://api.example.com/v1", api_key="k",
                model="m", timeout_s=5, source="env")
    base.update(kw)
    return ai_mod.AISettings(**base)


# ---- 归一化与端点 ----

def test_normalize_api_format_fallback():
    assert ai_mod._normalize_api_format("anthropic") == "anthropic"
    assert ai_mod._normalize_api_format("openai_responses") == "openai_responses"
    assert ai_mod._normalize_api_format("xxx") == "openai_chat"
    assert ai_mod._normalize_api_format(None) == "openai_chat"
    assert ai_mod._normalize_api_format("") == "openai_chat"


def test_probe_prefix_strips_native_suffixes():
    assert ai_mod._probe_prefix("https://x/anthropic/messages") == "https://x/anthropic"
    assert ai_mod._probe_prefix("https://x/v1/responses") == "https://x/v1"
    assert ai_mod._probe_prefix("https://x/v1/chat/completions") == "https://x/v1"
    assert ai_mod._probe_prefix("https://x/v1") == "https://x/v1"


def test_protocol_endpoint_no_double_suffix():
    # 完整地址填法不双拼
    assert ai_mod._protocol_endpoint("https://x/anthropic/messages", "anthropic") == \
        "https://x/anthropic/messages"
    assert ai_mod._protocol_endpoint("https://x/v1", "anthropic") == "https://x/v1/messages"
    assert ai_mod._protocol_endpoint("https://x/v1", "openai_responses") == "https://x/v1/responses"


def test_protocol_headers():
    h = ai_mod._protocol_headers("anthropic", "k")
    assert h["x-api-key"] == "k" and h["anthropic-version"] == "2023-06-01"
    assert "Authorization" not in h
    assert ai_mod._protocol_headers("openai_chat", "k") == {"Authorization": "Bearer k"}


# ---- 解析 ----

def test_extract_anthropic_content():
    data = {"content": [{"type": "text", "text": "A"}, {"type": "tool_use", "id": "1"},
                        {"type": "text", "text": "B"}]}
    assert ai_mod._extract_anthropic_content(data) == "AB"


def test_extract_responses_content_message_blocks():
    data = {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "hi"},
        {"type": "output_text", "text": " there"}]}]}
    assert ai_mod._extract_responses_content(data) == "hi there"


def test_extract_responses_content_agg_fallback():
    assert ai_mod._extract_responses_content({"output": [], "output_text": "agg"}) == "agg"


def test_is_truncated_for_matrix():
    assert ai_mod._is_truncated_for("anthropic", {"stop_reason": "max_tokens"}) is True
    assert ai_mod._is_truncated_for("anthropic", {"stop_reason": "end_turn"}) is False
    assert ai_mod._is_truncated_for("openai_responses", {"status": "incomplete"}) is True
    assert ai_mod._is_truncated_for("openai_responses", {"status": "completed"}) is False
    assert ai_mod._is_truncated_for("openai_chat",
                                    {"choices": [{"finish_reason": "length"}]}) is True


# ---- _call_llm 分支 ----

async def test_call_llm_anthropic(monkeypatch):
    body = {"content": [{"type": "text", "text": '{"template": "x"}'}],
            "stop_reason": "end_turn"}
    fake = _FakeAsyncClient([_FakeResp(200, "", body)])
    _patch_net(monkeypatch, fake)
    content = await ai_mod._call_llm(
        _settings(api_format="anthropic"), [{"role": "user", "content": "hi"}])
    assert content == '{"template": "x"}'
    assert len(fake.posts) == 1
    url, payload, headers = fake.posts[0]
    assert url == "https://api.example.com/v1/messages"
    assert headers["x-api-key"] == "k"
    assert "response_format" not in payload  # 无 json 模式，走纯提示词
    assert payload["max_tokens"] == 128000


async def test_call_llm_responses(monkeypatch):
    body = {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": '{"template": "y"}'}]}]}
    fake = _FakeAsyncClient([_FakeResp(200, "", body)])
    _patch_net(monkeypatch, fake)
    msgs = [{"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"}]
    content = await ai_mod._call_llm(_settings(api_format="openai_responses"), msgs)
    assert content == '{"template": "y"}'
    url, payload, headers = fake.posts[0]
    assert url == "https://api.example.com/v1/responses"
    assert payload["instructions"] == "sys"
    assert payload["input"] == [{"role": "user", "content": "hi"}]
    assert "max_output_tokens" not in payload
    assert headers["Authorization"] == "Bearer k"


async def test_call_llm_proxy_passthrough(monkeypatch):
    """代理透传：transport 收到期望 proxy。"""
    seen = {}

    class _T:
        def __init__(self, proxy=None):
            seen["proxy"] = proxy

    async def _ok_url(url, **kwargs):
        return True, ""

    body = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
    fake = _FakeAsyncClient([_FakeResp(200, "", body)])
    async def _pinned(client, url, **kwargs):
        kwargs.pop("extensions", None)
        return await client.post(url, **kwargs)

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
    monkeypatch.setattr(ai_mod, "_pinned_post", _pinned)
    monkeypatch.setattr(ai_mod.httpx, "AsyncHTTPTransport", _T)
    def _make_client(transport=None, timeout=None, follow_redirects=None):
        assert follow_redirects is False
        return fake

    monkeypatch.setattr(ai_mod.httpx, "AsyncClient", _make_client)
    await ai_mod._call_llm(_settings(proxy_url="http://127.0.0.1:7890"),
                           [{"role": "user", "content": "hi"}])
    assert seen["proxy"] == "http://127.0.0.1:7890"


async def test_effective_proxy_priority(monkeypatch):
    """配置 > 全局 > 环境变量。"""
    # 配置 wins（不碰 session）
    assert await ai_mod._effective_proxy_url(None, "http://cfg:8080") == "http://cfg:8080"
    # 环境变量兜底（无库：session=None 读库失败回退）
    monkeypatch.setenv("SIMMOCK_AI_PROXY_URL", "http://env:8080")
    from app.config import get_settings
    get_settings.cache_clear()
    try:
        assert await ai_mod._effective_proxy_url(None, None) == "http://env:8080"
        assert await ai_mod._effective_proxy_url(None, "   ") == "http://env:8080"
    finally:
        get_settings.cache_clear()
    monkeypatch.delenv("SIMMOCK_AI_PROXY_URL", raising=False)
    get_settings.cache_clear()
    assert await ai_mod._effective_proxy_url(None, None) is None


# ---- test_connectivity 分支 ----

async def test_connectivity_anthropic_models_mode_is_inapplicable(monkeypatch):
    """原生协议没有 /models：models 模式必须明说不适用，且零请求。

    旧行为忽略 probe_mode 直接发 /messages（「仅模型列表」反而烧 token）；
    2026-10-31 加固后 models 模式一分钱不花，原生协议只能报不适用。
    """
    fake = _FakeAsyncClient([_FakeResp(200, "", {"content": []})])
    _patch_net(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/anthropic", "k", "claude-x",
                                       probe_mode="models", api_format="anthropic")
    assert r["ok"] is False
    assert "不适用" in r["detail"], r["detail"]
    assert r["tried"] == []


async def test_connectivity_anthropic_401(monkeypatch):
    fake = _FakeAsyncClient([_FakeResp(401, "unauthorized")])
    _patch_net(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/anthropic", "bad", "claude-x",
                                       api_format="anthropic")
    assert r["ok"] is False
    assert "鉴权失败" in r["detail"]


async def test_connectivity_responses_400_model_hint(monkeypatch):
    fake = _FakeAsyncClient([_FakeResp(400, '{"message": "model not found"}')])
    _patch_net(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/v1", "k", "bad-model",
                                       api_format="openai_responses")
    assert r["ok"] is False
    assert "bad-model" in r["detail"]


async def test_connectivity_native_no_vendor_names(monkeypatch):
    """失败文案 vendor-neutral：不出现供应商名、不倾倒 HTML。"""
    fake = _FakeAsyncClient([_FakeResp(404, "<html>not found</html>")])
    _patch_net(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/anthropic", "k", "m",
                                       api_format="anthropic")
    assert r["ok"] is False
    for name in ("DeepSeek", "火山", "方舟", "GLM", "<html"):
        assert name not in r["detail"]


# ---- 思考探测 ----

async def test_probe_thinking_non_openai_unsupported():
    from app.services.thinking_probe import probe_thinking
    r = await probe_thinking("https://x", "k", "m", "anthropic")
    assert r == {"supported": False, "format": None, "probed": {}}


def test_parse_proxy_url_validation():
    from app.services.system_settings import parse_proxy_url
    assert parse_proxy_url(None) == ""
    assert parse_proxy_url("   ") == ""
    assert parse_proxy_url("http://127.0.0.1:7890") == "http://127.0.0.1:7890"
    with pytest.raises(ValueError):
        parse_proxy_url("socks5://x:1080")
    with pytest.raises(ValueError):
        parse_proxy_url("127.0.0.1:7890")


async def test_call_llm_anthropic_system_goes_top_level(monkeypatch):
    """Anthropic：system 走顶层 system 参数，不进 messages（否则上游 400）。"""
    body = {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"}
    fake = _FakeAsyncClient([_FakeResp(200, "", body)])
    _patch_net(monkeypatch, fake)
    msgs = [{"role": "system", "content": "SYS"},
            {"role": "user", "content": "hi"}]
    await ai_mod._call_llm(_settings(api_format="anthropic"), msgs)
    _, payload, _ = fake.posts[0]
    assert payload["system"] == "SYS"
    assert payload["messages"] == [{"role": "user", "content": "hi"}]


# ---- Codex/cc-switch 风格 /models（仅 slug，无 id/name）----
class _FakeGetClient:
    """支持 GET /models 的 fake client（openai_chat 探测用）。"""

    def __init__(self, resp):
        self._resp = resp
        self.get_urls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, headers=None):
        self.get_urls.append(url)
        return self._resp

    async def post(self, url, json=None, headers=None):
        raise AssertionError("本用例只走 /models，不应发 POST")


async def test_connectivity_openai_chat_codex_style_slug_models(monkeypatch):
    """cc-switch /v1/models 返回 {models:[{slug,...}]}：模型列表不应为空。"""
    payload = {"models": [
        {"slug": "muse-spark-1.3-contributor-free", "display_name": "muse-spark-1.3-contributor-free"},
        {"slug": "big-pickle", "display_name": "big-pickle"},
    ]}
    fake = _FakeGetClient(_FakeResp(200, json_data=payload))
    _patch_net(monkeypatch, fake)
    out = await ai_mod.test_connectivity(
        "http://127.0.0.1:15721/v1", "k", model="", probe_mode="models",
        api_format="openai_chat", proxy_url=None,
    )
    assert out["ok"] is True
    assert out["models"] == ["muse-spark-1.3-contributor-free", "big-pickle"]


async def test_connectivity_400_auth_flavored_points_at_key(monkeypatch):
    """上游 400 摘要含 free tier/鉴权字样 → 应指向 Key/授权而非模型名。"""
    import json as _json
    body = {"error": {"message": "CC Switch local proxy failed. cause: free tier can only be used in OpenCode"}}
    fake = _FakeAsyncClient([_FakeResp(400, _json.dumps(body), json_data=body)])
    _patch_net(monkeypatch, fake)
    r = await ai_mod.test_connectivity("http://127.0.0.1:15721/v1", "k",
                                       model="muse-spark-1.3-contributor-free",
                                       api_format="openai_responses")
    assert r["ok"] is False
    assert "Key/授权" in r["detail"]
    assert "本身无误" in r["detail"]


async def test_connectivity_400_plain_still_points_at_model(monkeypatch):
    """普通 400（如模型不存在）→ 仍提示检查模型名，不误判。"""
    import json as _json2
    body = {"error": {"message": "model 'nope' does not exist"}}
    fake = _FakeAsyncClient([_FakeResp(400, _json2.dumps(body), json_data=body)])
    _patch_net(monkeypatch, fake)
    r = await ai_mod.test_connectivity("http://x/v1", "k", model="nope",
                                       api_format="openai_responses")
    assert r["ok"] is False
    assert "请检查模型名" in r["detail"]


# ---- 审计回归：升档重试/脏代理 500 逃逸 ----

async def test_call_llm_truncated_non_json_no_500(monkeypatch):
    """截断不再升档：直接抛 AppError（400），不裸抛 JSONDecodeError（500 逃逸）。"""
    import json as _json

    from app.errors import AppError

    first = {"choices": [{"finish_reason": "length",
                          "message": {"content": "x"}}]}
    fake = _FakeAsyncClient([
        _FakeResp(200, _json.dumps(first), json_data=first),
        _FakeResp(200, "not-json-at-all", json_data=ValueError("no json")),
    ])
    _patch_net(monkeypatch, fake)
    with pytest.raises(AppError) as e:
        await ai_mod._call_llm(
            _settings(api_format="openai_chat"), [{"role": "user", "content": "hi"}])
    assert "截断" in str(e.value)
    assert len(fake.posts) == 1  # 不再升档重试


def test_client_for_rejects_bad_proxy_no_500():
    """脏代理（如 env 漏 scheme）→ AppError 400，不让 httpx 内部异常逃逸成 500。"""
    from app.errors import AppError, ErrorCode

    with pytest.raises(AppError) as e:
        ai_mod._client_for("127.0.0.1:7890", 5)
    assert e.value.code_enum == ErrorCode.BAD_REQUEST
    assert "出口代理" in str(e.value)
