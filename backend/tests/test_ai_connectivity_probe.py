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
    async def _ok_url(url, **kwargs):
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
            "h 解析到 127.0.0.1（内网/环回地址，SSRF 防护）",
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


# ---------------------------------------------------------------------------
# 第二轮审计（2026-10-31）：脱敏面 / 200 判据 / models 语义 / 异常边界
# ---------------------------------------------------------------------------

async def test_key_echoed_in_models_names_is_masked(monkeypatch):
    """上游可以把 Key 放进模型名；models 字段也必须脱敏（审计 P0-1）。"""
    key = "sk-live-abcdef0123456789"
    body = {"data": [{"id": key}, {"id": "model-" + key}]}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, "m", "models", "openai_chat")

    assert out["ok"] is True
    assert all(key not in m for m in out["models"]), out["models"]
    assert all("***" in m for m in out["models"]), out["models"]


async def test_key_in_url_query_is_masked_in_url_and_tried(monkeypatch):
    """Key 在 URL query 里时，url / tried 字段同样不能回显（审计 P0-1）。"""
    key = "sk-live-abcdef0123456789"
    base = "https://x/v1?token=" + key
    body = {"data": [{"id": "m1"}]}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        base, key, "m1", "models", "openai_chat")

    assert key not in out["url"], out["url"]
    assert all(key not in u for u in out["tried"]), out["tried"]


async def test_key_wrapped_across_lines_is_masked(monkeypatch):
    """上游按行宽折断 Key（"sk-liv\\ne-..."）时，精确匹配失效（审计 P0-2）。"""
    key = "sk-live-abcdef0123456789"
    err = {"error": {"message": "invalid key: sk-liv\ne-abcdef0123456789"}}
    fake = _Client(posts=[_Resp(400, json.dumps(err), err)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, "m", "chat", "openai_chat")

    assert out["ok"] is False
    assert "sk-liv" not in out["detail"], out["detail"]
    assert key not in out["detail"].replace("\n", ""), out["detail"]


async def test_url_encoded_key_is_masked(monkeypatch):
    """Key 含 / + = 时上游可能按百分号编码回显（审计 P0-2）。"""
    import urllib.parse

    key = "sk-a/b+c=d"
    enc = urllib.parse.quote(key, safe="")
    err = {"error": {"message": "key=" + enc}}
    fake = _Client(posts=[_Resp(400, json.dumps(err), err)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, "m", "chat", "openai_chat")

    assert key not in urllib.parse.unquote(out["detail"]), out["detail"]


async def test_long_key_is_masked_before_truncation(monkeypatch):
    """先脱敏再截断：长 Key 被截断后就匹配不到了（审计 P1-1）。"""
    key = "sk-" + "A" * 400
    err = {"error": {"message": "Incorrect API key provided: " + key}}
    fake = _Client(posts=[_Resp(400, json.dumps(err), err)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, "m", "chat", "openai_chat")

    assert "A" * 20 not in out["detail"], out["detail"]
    assert "***" in out["detail"], out["detail"]


def test_base64_unpadded_key_is_masked():
    import base64

    key = "sk-live-abcdef012345678"
    raw = base64.b64encode(key.encode()).decode().rstrip("=")
    masked = ai_mod._mask_secret("key=" + raw, key)
    assert raw not in masked, masked


def test_ellipsis_truncated_key_is_masked():
    key = "sk-live-abcdef0123456789"
    trunc = key[:8] + "..." + key[-4:]
    masked = ai_mod._mask_secret("provided: " + trunc, key)
    assert trunc not in masked, masked


@pytest.mark.parametrize("body", [
    {"choices": [{}]},
    {"choices": ["x"]},
    {"choices": [{"message": {}}]},
    {"choices": [{"message": None}]},
    {"choices": []},
    {},
])
async def test_chat_200_shapes_without_content_are_failures(monkeypatch, body):
    """200 只证明 HTTP 成功：形状不对的 JSON 不算「模型能回答」。"""
    fake = _Client(posts=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "chat", "openai_chat")

    assert out["ok"] is False, body


async def test_models_empty_list_is_failure(monkeypatch):
    """`/models` 返回 200 但列表为空：不能判可用（审计 P1）。"""
    body = {"data": []}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "models", "openai_chat")

    assert out["ok"] is False
    assert "为空" in out["detail"], out["detail"]


async def test_models_all_malformed_items_is_failure(monkeypatch):
    """元素全缺 id/name 时模型列表实际为空，同样不能判可用。"""
    body = {"data": [{"foo": 1}, 42, None]}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "models", "openai_chat")

    assert out["ok"] is False


async def test_models_falls_back_to_models_array(monkeypatch):
    """有的网关把列表放在 models 而不是 data 下。"""
    body = {"models": [{"id": "m9"}]}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "models", "openai_chat")

    assert out["ok"] is True
    assert out["models"] == ["m9"]


async def test_models_list_capped_at_20(monkeypatch):
    body = {"data": [{"id": f"m{i}"} for i in range(30)]}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "models", "openai_chat")

    assert len(out["models"]) == 20


async def test_unknown_probe_mode_rejected_without_request(monkeypatch):
    """非法探测方式不能静默降级成 auto（会偷偷烧 token）。"""
    fake = _Client()
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "bogus", "openai_chat")

    assert out["ok"] is False
    assert "未知的探测方式" in out["detail"], out["detail"]
    assert fake.gets == [] and fake.posts == []


async def test_url_control_chars_are_readable_failure():
    out = await ai_mod.test_connectivity(
        "https://x/v1\x00", "k", "m", "chat", "openai_chat")
    assert out["ok"] is False
    assert "控制字符" in out["detail"], out["detail"]


async def test_userinfo_and_zero_port_are_readable_failures():
    """直接测地址门：走 test_connectivity 会在变异后真的发网络请求。"""
    ok, reason = await ai_mod._check_outbound_url("https://user:pass@x/v1")
    assert ok is False and "账号密码" in reason, reason

    ok, reason = await ai_mod._check_outbound_url("https://example.com:0/v1")
    assert ok is False and "端口" in reason, reason


async def test_malformed_ipv6_is_readable_failure():
    out = await ai_mod.test_connectivity(
        "http://[::1/v1", "k", "m", "chat", "openai_chat")
    assert out["ok"] is False
    assert "URL 格式不合法" in out["detail"], out["detail"]


async def test_client_construction_error_becomes_result(monkeypatch):
    """client 构造抛 AppError 时不能穿透成 500（审计 P0）。"""
    from app.errors import AppError, ErrorCode

    def _boom(proxy, timeout):
        raise AppError(ErrorCode.BAD_REQUEST, "出口代理地址无效（须以 http:// 开头）")

    async def _get(client, url, **kwargs):
        return await client.get(url, headers=kwargs.get("headers"))

    async def _ok(url, **kwargs):
        return True, ""

    monkeypatch.setattr(ai_mod, "_client_for", _boom)
    monkeypatch.setattr(ai_mod, "_pinned_get", _get)
    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "models", "openai_chat")

    assert out["ok"] is False
    # 必须由探测内部的 except 转成结果；wrapper 兜底会说「连通测试失败：」
    assert "API 地址不可用" in out["detail"], out["detail"]
    assert "代理" in out["detail"], out["detail"]


async def test_wrapper_turns_unexpected_exception_into_masked_result(monkeypatch):
    """公开入口兜底：任何异常都变成结果，且异常文本里的 Key 也要脱敏。"""
    key = "sk-live-abcdef0123456789"

    async def _boom(*args, **kwargs):
        raise RuntimeError(f"internal failure with key {key}")

    monkeypatch.setattr(ai_mod, "_probe_connectivity", _boom)

    out = await ai_mod.test_connectivity(
        "https://x/v1", key, "m", "auto", "openai_chat")

    assert out["ok"] is False
    assert "RuntimeError" in out["detail"], out["detail"]
    assert key not in out["detail"], out["detail"]


def test_validate_ai_base_url_rejects_control_chars():
    from app.errors import AppError

    for bad in ("https://x/v1\x00", "https://x/\nv1", "https://x/v\t1"):
        with pytest.raises(AppError):
            ai_mod.validate_ai_base_url(bad)


async def test_proxy_env_only_http_proxy_does_not_affect_https(monkeypatch):
    """只设 HTTP_PROXY 时 HTTPS 目标不走代理，不能被当成走代理而跳过钉 IP。"""
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
              "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:8080")

    client = ai_mod._client_for(None, 5)
    try:
        assert ai_mod._url_uses_proxy(client, "https://api.example.com/v1") is False
        assert ai_mod._url_uses_proxy(client, "http://api.example.com/v1") is True
    finally:
        await client.aclose()


async def test_proxy_no_proxy_excludes_host(monkeypatch):
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
              "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    monkeypatch.setenv("NO_PROXY", "api.example.com")

    client = ai_mod._client_for(None, 5)
    try:
        assert ai_mod._url_uses_proxy(client, "https://api.example.com/v1") is False
        assert ai_mod._url_uses_proxy(client, "https://other.example.com/v1") is True
    finally:
        await client.aclose()


async def test_short_key_does_not_scrub_model_names(monkeypatch):
    """1 字符 Key 对 models 做子串替换会毁掉模型名；短 Key 只洗 detail。"""
    body = {"data": [{"id": "muse-spark"}]}
    fake = _Client(gets=[_Resp(200, json.dumps(body), body)])
    _wire(monkeypatch, fake)

    out = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", "models", "openai_chat")

    assert out["models"] == ["muse-spark"], out["models"]
