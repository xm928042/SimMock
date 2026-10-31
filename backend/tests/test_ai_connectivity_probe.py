"""连通测试的 auto 模式必须真的验证「这个模型能不能回答」。

## 洞在哪

`test_connectivity(probe_mode="auto")` 先 GET `/models`，**200 就直接判可用并
返回**，从不发 chat/completions。于是：

- 模型配额耗尽（上游 429 `insufficient_quota`）→ 面板显示绿色，用户每次提问
  都失败；
- 模型名写错但网关的 `/models` 恒返回 200 → 同样显示绿色。

2026-10-31 实测：DeepSeek V4.1 Flash 的 chat 稳定 429，而三个 provider 的
test 端点全部 `ok:true`。管理员看到的是「可用」。

## 修法

`auto` = `/models` 过了**再补一次 1-token 对话探测**；`models` 模式保持原样
（一分钱不花，仅看列表），给确实想零成本的人留出口。
"""
from __future__ import annotations

import json

import pytest

import app.services.ai_assist as ai_mod


class _Resp:
    def __init__(self, status_code, text="", json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json


class _Client:
    def __init__(self, posts=None, gets=None):
        self._posts = list(posts or [])
        self._gets = list(gets or [])
        self.posts = []
        self.gets = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        self.posts.append((url, json, headers))
        r = self._posts.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def get(self, url, headers=None):
        self.gets.append((url, headers))
        r = self._gets.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _wire(monkeypatch, fake):
    async def _ok_url(url):
        return True, ""

    async def _post(client, url, **kwargs):
        return await client.post(url, json=kwargs.get("json"),
                                 headers=kwargs.get("headers"))

    async def _get(client, url, **kwargs):
        return await client.get(url, headers=kwargs.get("headers"))

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
    monkeypatch.setattr(ai_mod, "_client_for", lambda proxy, timeout: fake)
    monkeypatch.setattr(ai_mod, "_pinned_post", _post)
    monkeypatch.setattr(ai_mod, "_pinned_get", _get)


_MODELS_200 = _Resp(200, json.dumps({"data": [{"id": "m1"}, {"id": "m2"}]}),
                    {"data": [{"id": "m1"}, {"id": "m2"}]})

#: 真实的最小对话探测响应：choices 非空才证明模型真的回答了。
#: 旧桩用 `{}`——它不是合法 chat completion，却让「200 即成功」的实现
#: 全绿（审计 P1-1：测试自身把假绿固化了）。
_CHAT_BODY = {
    "id": "chatcmpl-1", "object": "chat.completion",
    "choices": [{"index": 0, "finish_reason": "length",
                 "message": {"role": "assistant", "content": "p"}}],
}
_CHAT_200 = _Resp(200, json.dumps(_CHAT_BODY), _CHAT_BODY)

#: 真实网关配额耗尽的响应体（2026-10-31 DeepSeek V4.1 Flash 实测原文，截断）
_QUOTA_BODY = {
    "error": {
        "code": 6004,
        "gateway_hint": "model_quota: 3 account(s) hit this model's usage limit",
        "message": "您的使用量已超出频率限制，将在 2026-10-31 10:05:25 UTC+8 重置",
    }
}


async def test_auto_mode_verifies_chat_even_when_models_ok(monkeypatch):
    """`/models` 200 不等于能用：auto 必须再发一次最小对话探测。"""
    fake = _Client(gets=[_MODELS_200], posts=[_CHAT_200])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is True
    assert len(fake.posts) == 1, "auto 模式没有真的发对话探测 —— 配额耗尽的模型会被判成可用"
    assert fake.posts[0][1]["max_tokens"] == 1, "探测必须是最小代价（1 token）"
    assert out["models"] == ["m1", "m2"], "对话探测通过后仍要把模型列表带回前端"


async def test_auto_mode_reports_quota_exhausted(monkeypatch):
    """配额耗尽必须判失败，且文案指向额度——不是「地址填成了控制台」。"""
    fake = _Client(gets=[_MODELS_200], posts=[_Resp(429, json.dumps(_QUOTA_BODY), _QUOTA_BODY)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is False, "配额耗尽的模型被判成可用"
    detail = out["detail"]
    assert "额度" in detail or "限流" in detail, detail
    assert "2026-10-31 10:05:25" in detail, f"上游给了重置时间却没透出：{detail}"
    assert "控制台地址" not in detail, f"把额度问题说成地址问题：{detail}"
    assert "/models 通过" in detail, f"没说清是哪一步过的、哪一步失败的：{detail}"


async def test_auto_mode_reports_bad_model_name(monkeypatch):
    """`/models` 200 但模型名不存在 → 400，文案必须指向模型名。"""
    fake = _Client(gets=[_MODELS_200],
                   posts=[_Resp(400, '{"error":{"message":"model not found"}}',
                                {"error": {"message": "model not found"}})])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="nope", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is False
    assert "模型名" in out["detail"], out["detail"]


async def test_models_mode_still_costs_nothing(monkeypatch):
    """`models` 模式必须保持零 token：不能顺手把对话探测也跑了。"""
    fake = _Client(gets=[_MODELS_200])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="models",
        api_format="openai_chat")

    assert out["ok"] is True and out["models"] == ["m1", "m2"]
    assert fake.posts == [], "「仅模型列表」模式偷偷发了对话请求（会烧 token）"


async def test_chat_mode_skips_models(monkeypatch):
    """`chat` 模式只看对话探测，不发 /models（有的供应商根本没有该端点）。"""
    fake = _Client(posts=[_CHAT_200])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="chat",
        api_format="openai_chat")

    assert out["ok"] is True
    assert fake.gets == [], "「仅对话探测」模式仍发了 /models"


@pytest.mark.parametrize("status", [401, 403])
async def test_auto_mode_auth_failure_after_models_ok(monkeypatch, status):
    """Key 无效但 /models 恰好放行 → 仍要判失败，并指向 Key。"""
    fake = _Client(gets=[_MODELS_200], posts=[_Resp(status, "denied")])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is False
    assert "鉴权失败" in out["detail"], out["detail"]
    # 不能自相矛盾：同一条消息里既说「Key 可达」又让你「检查 API Key」
    # （网关的 /models 常常不校验 Key，所以这个组合是真实存在的）。
    assert "Key 可达" not in out["detail"], out["detail"]


async def test_auto_mode_404_points_at_the_chat_endpoint(monkeypatch):
    """/models 过了而 /chat/completions 404：版本段是对的，别叫用户去改它。"""
    fake = _Client(gets=[_MODELS_200], posts=[_Resp(404, "<html>x</html>")])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is False
    assert "版本段是对的" in out["detail"], out["detail"]
    assert "请核对 API 地址的版本段" not in out["detail"], out["detail"]


async def test_quota_keeps_the_models_failure_note(monkeypatch):
    """/models 也失败时，429 分支不能把 /models 那一步的原因吞掉。"""
    fake = _Client(gets=[_Resp(500, "boom")],
                   posts=[_Resp(429, json.dumps(_QUOTA_BODY), _QUOTA_BODY)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is False
    assert "/models 探测" in out["detail"], out["detail"]


async def test_upstream_echoed_key_is_masked(monkeypatch):
    """上游把 Key 原样回显时，给项目成员看的 detail 里不能出现它。"""
    key = "sk-live-abcdef0123456789"
    body = {"error": {"message": f"Incorrect API key provided: {key}"}}
    fake = _Client(gets=[_Resp(500, "boom")],
                   posts=[_Resp(400, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is False
    assert key not in out["detail"], f"上游回显的 Key 原样透出：{out['detail']}"
    assert "***" in out["detail"], out["detail"]


async def test_native_protocol_429_reports_quota(monkeypatch):
    """原生协议的 429 也要说额度，不能落回「地址是否与协议匹配」。"""
    fake = _Client(posts=[_Resp(429, json.dumps(_QUOTA_BODY), _QUOTA_BODY)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/anthropic", "k", model="m", api_format="anthropic")

    assert out["ok"] is False
    assert "额度" in out["detail"] or "限流" in out["detail"], out["detail"]
    assert "协议匹配" not in out["detail"], out["detail"]


async def test_chat_200_with_error_body_is_not_success(monkeypatch):
    """200 + {"error": ...} 是网关伪装的失败，不能判连通。"""
    body = {"error": {"message": "insufficient_quota"}}
    fake = _Client(posts=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="chat",
        api_format="openai_chat")

    assert out["ok"] is False, "200 错误 JSON 被判成连通"
    assert "错误" in out["detail"], out["detail"]


async def test_chat_200_html_login_page_is_not_success(monkeypatch):
    """200 + HTML 登录页（json 解析失败）不能判连通。"""
    fake = _Client(posts=[_Resp(200, "<html>login</html>",
                                ValueError("not json"))])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="chat",
        api_format="openai_chat")

    assert out["ok"] is False, "200 HTML 登录页被判成连通"
    assert "不是 JSON" in out["detail"], out["detail"]


async def test_chat_200_empty_body_is_not_success(monkeypatch):
    """200 + 空 body 同样不是对话结果。"""
    fake = _Client(posts=[_Resp(200, "", None)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="chat",
        api_format="openai_chat")

    assert out["ok"] is False, "200 空 body 被判成连通"


async def test_models_200_html_is_not_success(monkeypatch):
    """models 模式：200 + HTML 不是模型列表，不能判可用。"""
    fake = _Client(gets=[_Resp(200, "<html>login</html>",
                               ValueError("not json"))])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="models",
        api_format="openai_chat")

    assert out["ok"] is False
    assert "不是 JSON" in out["detail"] or "不是模型列表" in out["detail"], out["detail"]


async def test_auto_models_500_chat_ok_does_not_claim_not_provided(monkeypatch):
    """/models 500 而 chat 通过：成功文案不能把 500 说成「不提供 /models」。"""
    fake = _Client(gets=[_Resp(500, "boom")], posts=[_CHAT_200])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", model="m1", probe_mode="auto",
        api_format="openai_chat")

    assert out["ok"] is True
    assert "不提供" not in out["detail"], out["detail"]
    assert "/models 未通过" in out["detail"], out["detail"]


async def test_native_protocol_models_mode_costs_nothing(monkeypatch):
    """原生协议没有 /models：models 模式必须明说，而不是偷偷发 POST。"""
    fake = _Client()
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/anthropic", "k", model="m", probe_mode="models",
        api_format="anthropic")

    assert out["ok"] is False
    assert "不适用" in out["detail"], out["detail"]
    assert fake.posts == [], "models 模式在原生协议下仍发了 POST（烧 token）"


async def test_native_200_html_is_not_success(monkeypatch):
    """原生协议的 200 也要校验响应体。"""
    fake = _Client(posts=[_Resp(200, "<html>login</html>",
                                ValueError("not json"))])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/anthropic", "k", model="m", api_format="anthropic")

    assert out["ok"] is False
    assert "不是 JSON" in out["detail"], out["detail"]


async def test_short_key_is_still_masked(monkeypatch):
    """长度 < 8 的 Key 同样是密钥：旧实现按长度放行，实测 7 字符泄露。"""
    key = "sk-1234"
    body = {"error": {"message": f"Incorrect API key provided: {key}"}}
    fake = _Client(posts=[_Resp(400, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, model="m", probe_mode="chat",
        api_format="openai_chat")

    assert out["ok"] is False
    assert key not in out["detail"], f"短 Key 原样透出：{out['detail']}"


async def test_upstream_uppercased_key_is_masked(monkeypatch):
    """上游把 Key 大写后回显，也不能透出（大小写变形）。"""
    key = "sk-live-abcdef0123456789"
    body = {"error": {"message": f"Incorrect API key provided: {key.upper()}"}}
    fake = _Client(posts=[_Resp(400, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, model="m", probe_mode="chat",
        api_format="openai_chat")

    assert key.upper() not in out["detail"], out["detail"]


async def test_ssrf_rejection_becomes_a_result_not_an_exception(monkeypatch):
    """钉 IP 的二次校验抛 AppError 时要变成 {ok:false}，不能漏成 400 异常。"""
    from app.errors import AppError, ErrorCode

    fake = _Client(posts=[_Resp(200, "{}", {})])
    _wire(monkeypatch, fake)

    async def _boom(client, url, **kwargs):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "h 解析到 127.0.0.1（私网/环回地址，SSRF 防护）",
        )

    monkeypatch.setattr(ai_mod, "_pinned_post", _boom)
    out = await ai_mod.test_connectivity(
        "https://h/v1", "k", model="m", probe_mode="chat",
        api_format="openai_chat")

    assert out["ok"] is False
    assert "API 地址不可用" in out["detail"], out["detail"]


async def test_invalid_port_is_a_failure_not_an_exception():
    """非法端口是用户可输入的值，必须变成可读失败而不是 500。"""
    for url in ("https://example.com:abc/v1", "https://example.com:99999/v1"):
        out = await ai_mod.test_connectivity(
            url, "k", model="m", probe_mode="chat",
            api_format="openai_chat")
        assert out["ok"] is False, url
        assert "端口" in out["detail"], out["detail"]
