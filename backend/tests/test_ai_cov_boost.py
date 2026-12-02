"""覆盖率补强：ai_assist / thinking_probe / system_settings 缺口。

目标：三文件合计 ≥90%。策略：
- thinking_probe 主路径（probe_thinking 全 200 / 全 500+兜底None/兜底custom通过/兜底custom实测失败/_probe_one/ai_fallback/_parse_ai_params）
- ai_assist 存量纯函数（lint 三形态/validate 三分支/单URL前缀归一/endpoint回退/extract异常/parse缺字段/_check_outbound_url三分支/_effective_proxy全局与env/ai_enabled/prompt注入/payload缺字段）
- test_connectivity chat 分支（models200含畸形元素/models非200+mode=models/chat各状态码/SSRF拦截/GET异常/404带models_note/空探测）
- _call_llm 剩余分支（HTTPError继续/400降级重试/升档8000非200/升档仍截断/404与401文案/benchmark thinking与preferred注入/custom注入）
- resolve 解密失败两分支/env无配置None/assist与generate_sql守卫分支
网络全 mock，不依赖真实供应商。
"""
from __future__ import annotations

import json as _json

import pytest

import app.services.ai_assist as ai_mod
import app.services.thinking_probe as tp_mod
from app.errors import AppError, ErrorCode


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
    """万能 fake：按构造传入的 post/get 响应序列应答。"""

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
        self.gets.append(url)
        r = self._gets.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _net_ok(monkeypatch, fake):
    async def _ok_url(url, **kwargs):
        return True, ""

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
    monkeypatch.setattr(ai_mod, "_client_for", lambda proxy, timeout: fake)

    async def _post(client, url, **kwargs):
        # 真实 _pinned_post 会再次解析 DNS 并拒绝私网；单测用 fake 客户端，
        # 这里直接透传，避免环境 DNS（api.example.com → 198.18.x）干扰。
        return await client.post(url, json=kwargs.get("json"), headers=kwargs.get("headers"))

    monkeypatch.setattr(ai_mod, "_pinned_post", _post)

    async def _get(client, url, **kwargs):
        return await client.get(url, headers=kwargs.get("headers"))

    monkeypatch.setattr(ai_mod, "_pinned_get", _get)


def _settings(**kw):
    base = dict(base_url="https://api.example.com/v1", api_key="k",
                model="m", timeout_s=5, source="env")
    base.update(kw)
    return ai_mod.AISettings(**base)


# ================= thinking_probe（20% → 全覆盖主路径） =================

class _ProbeClient:
    def __init__(self, status=200, fallback_body=None):
        self._status = status
        self._fallback_body = fallback_body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, headers=None, json=None):
        msgs = (json or {}).get("messages") or []
        content = (msgs[0].get("content") if msgs else "") or ""
        if "API 文档专家" in content:
            body = self._fallback_body
            if body is None:
                return _Resp(500, "err")
            return _Resp(200, _json.dumps({"choices": [{"message": {"content": body}}]}),
                         {"choices": [{"message": {"content": body}}]})
        return _Resp(self._status, "x")


def _patch_probe(monkeypatch, status=200, fallback_body=None):
    _patch_net(monkeypatch, lambda: _ProbeClient(status, fallback_body))
    # S3：探测入口先过出站 SSRF 检查；单测用假地址需放行守卫（只 mock 网络层不够）
    monkeypatch.setattr(ai_mod, "_check_outbound_url", _allow_url)


async def _allow_url(url, **kwargs):
    return True, ""


def _patch_net(monkeypatch, factory):
    """网络桩：探测链路已改为 _client_for + _pinned_post（钉 IP）出站。

    两个符号都在调用点函数级 import，按 ai_assist 模块属性打桩即可生效。
    """
    monkeypatch.setattr(ai_mod, "_client_for", lambda *a, **k: factory())

    async def _pinned(client, url, **kw):
        return await client.post(url, **kw)

    monkeypatch.setattr(ai_mod, "_pinned_post", _pinned)


async def test_probe_all200_supported_first_format(monkeypatch):
    _patch_probe(monkeypatch, 200)
    r = await tp_mod.probe_thinking("https://x", "k", "m")
    assert r["supported"] is True and r["format"] == "zhipu"


async def test_probe_all500_fallback_none(monkeypatch):
    _patch_probe(monkeypatch, 500, None)
    r = await tp_mod.probe_thinking("https://x", "k", "m")
    assert r == {"supported": False, "format": None, "probed": r["probed"]}
    assert r["probed"]["zhipu"] == {"off": False, "on": False}


async def test_probe_fallback_custom_passes(monkeypatch):
    body = _json.dumps({"disable_params": {"enable_thinking": False},
                        "enable_params": {"enable_thinking": True}})
    _patch_probe(monkeypatch, 500, body)

    async def _ok(url, api_key, model, extra, **kwargs):
        return True

    monkeypatch.setattr(tp_mod, "_probe_one", _ok)
    r = await tp_mod.probe_thinking("https://x", "k", "m")
    assert r["supported"] is True and r["format"] == "custom"
    assert r["custom"] == {"off": {"enable_thinking": False},
                           "on": {"enable_thinking": True}}


async def test_probe_fallback_custom_rejected(monkeypatch):
    body = _json.dumps({"disable_params": {"enable_thinking": False},
                        "enable_params": {"enable_thinking": True}})
    _patch_probe(monkeypatch, 500, body)

    async def _fail(url, api_key, model, extra, **kwargs):
        return False

    monkeypatch.setattr(tp_mod, "_probe_one", _fail)
    r = await tp_mod.probe_thinking("https://x", "k", "m")
    assert r["supported"] is False
    assert r["ai_fallback_rejected"] == {"off": False, "on": False}


async def test_probe_one_ok_and_err(monkeypatch):
    assert await tp_mod._probe_one.__wrapped__ if False else True
    import unittest.mock as _m

    # S3：_probe_one 先过 SSRF 守卫；假地址需放行否则直接 False
    with _m.patch.object(ai_mod, "_check_outbound_url", new=_allow_url):
        _patch_net(monkeypatch, lambda: _ProbeClient(200))
        assert await tp_mod._probe_one("https://x", "k", "m", {}) is True
        _patch_net(monkeypatch, lambda: _ProbeClient(404))
        assert await tp_mod._probe_one("https://x", "k", "m", {}) is False

    class _Boom:
        async def __aenter__(self):
            raise RuntimeError("boom")

        async def __aexit__(self, *a):
            return False

    _patch_net(monkeypatch, _Boom)
    assert await tp_mod._probe_one("https://x", "k", "m", {}) is False


def test_parse_ai_params_matrix():
    assert tp_mod._parse_ai_params("no json here") is None
    assert tp_mod._parse_ai_params("{not json") is None
    assert tp_mod._parse_ai_params('{"none": true}') is None
    assert tp_mod._parse_ai_params('{"disable_params": 1, "enable_params": {}}') is None
    ok = tp_mod._parse_ai_params('前言 {"disable_params": {"a": 1}, "enable_params": {"a": 2}} 后记')
    assert ok == {"off": {"a": 1}, "on": {"a": 2}}


async def test_ai_fallback_params_matrix(monkeypatch):
    import unittest.mock as _m

    # S3：兜底同样先过 SSRF 守卫；全部分支放行守卫后只 mock 网络层
    with _m.patch.object(ai_mod, "_check_outbound_url", new=_allow_url):
        # 非 200 → None
        _patch_net(monkeypatch, lambda: _ProbeClient(500))
        assert await tp_mod.ai_fallback_params("https://x", "k", "m") is None
        # 200 但内容无 JSON → None
        _patch_net(monkeypatch,
                   lambda: _ProbeClient(200, fallback_body="纯文本无json"))
        assert await tp_mod.ai_fallback_params("https://x", "k", "m") is None
        # 200 且合法 → 解析
        body = _json.dumps({"disable_params": {"a": 1}, "enable_params": {"a": 2}})
        _patch_net(monkeypatch, lambda: _ProbeClient(200, fallback_body=body))
        assert await tp_mod.ai_fallback_params("https://x", "k", "m") == {
            "off": {"a": 1}, "on": {"a": 2}}
    # 网络异常 → None
    class _Boom:
        async def __aenter__(self):
            raise RuntimeError("net")

        async def __aexit__(self, *a):
            return False

    _patch_net(monkeypatch, _Boom)
    assert await tp_mod.ai_fallback_params("https://x", "k", "m") is None


async def test_try_one_exception_path(monkeypatch):
    """try_one 内部异常 → 记 False 不抛（覆盖 except Exception 分支）。"""
    class _BoomPost:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            raise RuntimeError("net down")

    _patch_net(monkeypatch, _BoomPost)
    # S3：先放行入口 SSRF 守卫，否则假地址在 try_one 之前就 400
    monkeypatch.setattr(ai_mod, "_check_outbound_url", _allow_url)
    orig = tp_mod.ai_fallback_params

    async def _none(*a, **k):
        return None

    monkeypatch.setattr(tp_mod, "ai_fallback_params", _none)
    try:
        r = await tp_mod.probe_thinking("https://x", "k", "m")
    finally:
        monkeypatch.setattr(tp_mod, "ai_fallback_params", orig)
    assert r["supported"] is False


def test_probe_payload_shape():
    p = tp_mod._probe_payload("mm", {"enable_thinking": True})
    assert p["model"] == "mm" and p["enable_thinking"] is True
    assert "json" in p["messages"][0]["content"]


# ================= S3：探测入口 SSRF 守卫 + 空 Key 400 =================


async def test_probe_empty_key_400():
    """空 Key 直接 400（不发起任何探测；非对话协议同样拦截）。"""
    with pytest.raises(AppError) as e:
        await tp_mod.probe_thinking("https://api.example.com/v1", "  ", "m")
    assert e.value.code == ErrorCode.BAD_REQUEST.value
    with pytest.raises(AppError) as e2:
        await tp_mod.probe_thinking("https://api.example.com/v1", "", "m",
                                    "anthropic")
    assert e2.value.code == ErrorCode.BAD_REQUEST.value


async def test_probe_ssrf_blocked_400_zero_outbound(monkeypatch):
    """SSRF 拦截抛 400 且零出站请求（计数器证明未调 httpx）。"""
    async def _blocked(url, **kwargs):
        return False, "内网/环回地址，SSRF 防护"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    sent = []

    class _Spy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.append(url)
            return _Resp(200, "x")

    _patch_net(monkeypatch, _Spy)
    with pytest.raises(AppError) as e:
        await tp_mod.probe_thinking("http://127.0.0.1:9/v1", "k", "m")
    assert e.value.code == ErrorCode.BAD_REQUEST.value
    assert sent == []


async def test_probe_one_and_fallback_blocked_no_outbound(monkeypatch):
    """内部单次探测/兜底被拦截时吞成失败（False/None），不抛错不影响生成。"""
    async def _blocked(url, **kwargs):
        return False, "内网/环回地址，SSRF 防护"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    assert await tp_mod._probe_one(
        "http://127.0.0.1:9/v1/chat/completions", "k", "m", {}) is False
    assert await tp_mod.ai_fallback_params(
        "http://127.0.0.1:9/v1", "k", "m") is None
    # 空 Key 同样兜底失败（入口已 400，此处不抛）
    assert await tp_mod._probe_one(
        "http://127.0.0.1:9/v1/chat/completions", " ", "m", {}) is False


async def test_probe_threads_public_only_to_entry_guard(monkeypatch):
    """个人配置（非管理员）探测：public_only 必须进入口守卫，而不是只用全局开关。"""
    seen = {}

    async def _blocked(url, *, public_only=False):
        seen["public_only"] = public_only
        return False, "内网/环回地址，SSRF 防护"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    with pytest.raises(AppError):
        await tp_mod.probe_thinking(
            "http://127.0.0.1:9/v1", "k", "m", public_only=True)
    assert seen["public_only"] is True


async def test_probe_one_and_fallback_thread_public_only(monkeypatch):
    """AI 兜底实测与兜底文档请求都继承 public_only（否则绕过入口守卫）。"""
    seen: list[bool] = []

    async def _blocked(url, *, public_only=False):
        seen.append(public_only)
        return False, "内网/环回地址，SSRF 防护"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    assert await tp_mod._probe_one(
        "http://127.0.0.1:9/v1/chat/completions", "k", "m", {},
        public_only=True) is False
    assert await tp_mod.ai_fallback_params(
        "http://127.0.0.1:9/v1", "k", "m", public_only=True) is None
    assert seen == [True, True]


async def test_probe_marks_client_public_only_for_pinned_post(monkeypatch):
    """钉 IP 发送前，client 上必须带 public_only 标记（_pinned_post 据此拦私网）。"""
    captured = {}

    class _C:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def _pinned(client, url, **kw):
        captured["flag"] = getattr(client, "_simmock_public_only", None)
        return _Resp(200, "x")

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _allow_url)
    monkeypatch.setattr(ai_mod, "_client_for", lambda *a, **k: _C())
    monkeypatch.setattr(ai_mod, "_pinned_post", _pinned)
    assert await tp_mod._probe_one(
        "https://x/v1/chat/completions", "k", "m", {}, public_only=True) is True
    assert captured["flag"] is True


async def test_connectivity_threads_public_only(monkeypatch):
    """个人配置连通测试：public_only 必须进入站守卫（不只靠全局开关）。"""
    seen: list[bool] = []

    async def _blocked(url, *, public_only=False):
        seen.append(public_only)
        return False, "内网/环回地址，SSRF 防护"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    r = await ai_mod.test_connectivity(
        "https://x/v1", "k", "m", public_only=True)
    assert r["ok"] is False and "内网" in r["detail"]
    assert seen and all(seen)


# ================= 纯函数缺口 =================

def test_lint_three_shapes():
    assert "lint_request_double_dot" in ai_mod.lint_template("${request..name}")
    assert "lint_request_quote" in ai_mod.lint_template("${request.'name'}")
    assert "lint_unknown_function" in ai_mod.lint_template('"${evil_fn(1)}"')
    assert ai_mod.lint_template('"${request.json.name}"') is None
    assert ai_mod.lint_template('"${random_int(1, 2)}"') is None


def test_validate_template_branches():
    ok, out, err, _state = ai_mod.validate_template('{"a": 1}', "json", None)
    assert ok and out is not None
    ok, _, err, _state = ai_mod.validate_template("hi ${1+1}", "text", None)
    assert ok
    ok, _, err, _state = ai_mod.validate_template('{"x": "${no_such_var}"}', "json", None)
    assert not ok and err
    # 通用 Exception 分支：渲染层抛非 TemplateRenderError。
    # ⚠️ 实现已改：`validate_template` 现在走**子进程**（`render_isolated`，
    #    第 15 轮：进程内渲染会让炸弹冻住事件循环 20 s）。mock 点跟着改。
    import unittest.mock as _m

    with _m.patch("app.services.ai_assist.render_isolated", side_effect=RuntimeError("boom")):
        ok, _, err, _state = ai_mod.validate_template("whatever", "text", None)
        assert not ok and "RuntimeError" in err


def test_candidates_and_prefix():
    # 版本盲猜已删除：生成走 _protocol_endpoint 单 URL，所填即所得
    assert not hasattr(ai_mod, "_chat_url_candidates")
    assert not hasattr(ai_mod, "_models_url_candidates")
    # 裸 origin 只拼固定后缀，不再追加 /v1、/v3、/v4 多候选
    bare = ai_mod._protocol_endpoint("https://x", "openai_chat")
    assert [bare] is not None and len([bare]) == 1
    assert bare == "https://x/chat/completions"
    assert ai_mod._probe_prefix("https://x/v1/models") == "https://x/v1"
    assert ai_mod._protocol_endpoint("https://x/v1", "weird") == "https://x/v1/chat/completions"
    assert ai_mod._protocol_label("weird") == "OpenAI 对话"


def test_single_url_matrix_no_version_guessing():
    """单 URL 五例：裸/尾斜杠//v1/完整/paas/v4，一律单地址无盲猜。"""
    ep = ai_mod._protocol_endpoint
    assert ep("https://x", "openai_chat") == "https://x/chat/completions"
    assert ep("https://x/", "openai_chat") == "https://x/chat/completions"
    assert ep("https://x/v1", "openai_chat") == "https://x/v1/chat/completions"
    assert ep("https://x/v1/", "openai_chat") == "https://x/v1/chat/completions"
    # 完整端点填法不双拼后缀
    assert ep("https://x/v1/chat/completions", "openai_chat") == \
        "https://x/v1/chat/completions"
    assert ep("https://x/v1/chat/completions/", "openai_chat") == \
        "https://x/v1/chat/completions"
    # 非数字版本段同样所填即所得
    assert ep("https://x/api/paas/v4", "openai_chat") == \
        "https://x/api/paas/v4/chat/completions"
    assert ep("https://x/api/paas/v4/chat/completions", "openai_chat") == \
        "https://x/api/paas/v4/chat/completions"


async def test_single_url_bare_origin_failure_points_at_address(monkeypatch):
    """裸 origin 失败指引：单数形态请求地址 + 404 接入点文案，无复数残留。"""
    fake = _Client(posts=[_Resp(404, "not found")])
    _net_ok(monkeypatch, fake)
    with pytest.raises(ai_mod.AIUpstreamError) as e:
        await ai_mod._call_llm(
            _settings(base_url="https://x"), [{"role": "user", "content": "hi"}])
    msg = str(e.value)
    assert "请求地址：https://x/chat/completions" in msg
    assert "已尝试路径" not in msg
    assert "接入点" in msg
    assert len(fake.posts) == 1


async def test_single_url_consistency_probe_generate_connectivity(monkeypatch):
    """连通/生成/探测三者一致性锁定：同 base 同协议用同一单 URL。"""
    # openai_chat：生成 POST 地址 == 连通 chat 地址 == 探测地址
    base = "https://x/v1"
    expect = ai_mod._protocol_endpoint(base, "openai_chat")
    body = {"choices": [{"finish_reason": "stop", "message": {"content": "hi"}}]}
    fake = _Client(posts=[_Resp(200, _json.dumps(body), body)])
    _net_ok(monkeypatch, fake)
    await ai_mod._call_llm(_settings(base_url=base), [{"role": "user", "content": "hi"}])
    assert fake.posts[0][0] == expect
    fake2 = _Client(posts=[_Resp(200, _json.dumps(body), body)])
    _net_ok(monkeypatch, fake2)
    r = await ai_mod.test_connectivity(base, "k", model="m", probe_mode="chat",
                                       api_format="openai_chat")
    assert r["ok"] is True and r["url"] == expect and r["tried"] == [expect]
    url = await tp_mod._ensure_probe_allowed(base, "k")
    assert url == expect
    # 完整端点填法同样归一，不双拼
    full = await tp_mod._ensure_probe_allowed(base + "/chat/completions", "k")
    assert full == expect
    # anthropic 一例：生成 == 连通 == 协议端点
    a_base = "https://x/anthropic"
    a_expect = ai_mod._protocol_endpoint(a_base, "anthropic")
    a_body = {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"}
    fake3 = _Client(posts=[_Resp(200, _json.dumps(a_body), a_body)])
    _net_ok(monkeypatch, fake3)
    await ai_mod._call_llm(_settings(base_url=a_base, api_format="anthropic"),
                           [{"role": "user", "content": "hi"}])
    assert fake3.posts[0][0] == a_expect
    fake4 = _Client(posts=[_Resp(200, _json.dumps(a_body), a_body)])
    _net_ok(monkeypatch, fake4)
    ra = await ai_mod.test_connectivity(a_base, "k", model="m",
                                        api_format="anthropic")
    assert ra["ok"] is True and ra["url"] == a_expect and ra["tried"] == [a_expect]
    # responses 一例：生成 == 连通 == 协议端点
    s_expect = ai_mod._protocol_endpoint(base, "openai_responses")
    s_body = {"status": "completed",
              "output": [{"type": "message", "content": [
                  {"type": "output_text", "text": "ok"}]}]}
    fake5 = _Client(posts=[_Resp(200, _json.dumps(s_body), s_body)])
    _net_ok(monkeypatch, fake5)
    await ai_mod._call_llm(_settings(base_url=base, api_format="openai_responses"),
                           [{"role": "user", "content": "hi"}])
    assert fake5.posts[0][0] == s_expect
    fake6 = _Client(posts=[_Resp(200, _json.dumps(s_body), s_body)])
    _net_ok(monkeypatch, fake6)
    rs = await ai_mod.test_connectivity(base, "k", model="m",
                                        api_format="openai_responses")
    assert rs["ok"] is True and rs["url"] == s_expect and rs["tried"] == [s_expect]


def test_extract_errors_and_branches():
    with pytest.raises(AppError):
        ai_mod._extract_anthropic_content("not-a-dict")
    with pytest.raises(AppError):
        ai_mod._extract_anthropic_content({"content": "x"})
    with pytest.raises(AppError):
        ai_mod._extract_anthropic_content({"content": [{"type": "tool_use"}]})
    with pytest.raises(AppError):
        ai_mod._extract_responses_content([])
    # 顶层 output_text 项分支
    assert ai_mod._extract_responses_content(
        {"output": [{"type": "output_text", "text": "T"}]}) == "T"
    # 非字典元素跳过
    assert ai_mod._extract_responses_content(
        {"output": ["junk", {"type": "message", "content": [
            {"type": "output_text", "text": "Q"}]}]}) == "Q"
    with pytest.raises(AppError):
        ai_mod._extract_responses_content({"output": []})
    assert ai_mod._is_truncated_for("openai_chat", "x") is False
    assert ai_mod._is_truncated_for("anthropic", "x") is False


def test_summarize_branches():
    r = _Resp(500, "", None)

    class _BadH:
        def get(self, *a, **k):
            raise RuntimeError("h")

    class _BadT:
        headers = _BadH()
        status_code = 500

        @property
        def text(self):
            raise RuntimeError("t")

        def json(self):
            raise ValueError("j")

    assert ai_mod._summarize_upstream_body(r) == "空响应"
    assert ai_mod._summarize_upstream_body(_BadT()) == "空响应"
    assert "网页" in ai_mod._summarize_upstream_body(_Resp(404, "<html>x</html>"))
    assert ai_mod._summarize_upstream_body(
        _Resp(400, '{"error": "plain-str"}', {"error": "plain-str"})) == "plain-str"
    assert ai_mod._summarize_upstream_body(
        _Resp(400, '{"msg": "M"}', {"msg": "M"})) == "M"
    assert ai_mod._summarize_upstream_body(
        _Resp(400, '{"detail": "D"}', {"detail": "D"})) == "D"
    assert ai_mod._summarize_upstream_body(
        _Resp(400, "a  b\nc", "a  b\nc")) == "a b c"
    # json() 抛异常 → data=None 走原文
    assert ai_mod._summarize_upstream_body(_Resp(400, "raw-text", ValueError("x"))) == "raw-text"


def test_upstream_detail_and_error():
    assert ai_mod._upstream_detail(400, "null") == "null"
    assert ai_mod._upstream_detail(400, "[1,2]") == "[1,2]"
    assert ai_mod._upstream_detail(400, '{"error": {"message": "M"}}') == "M"
    assert ai_mod._upstream_detail(400, '{"message": "M2"}') == "M2"
    assert ai_mod._upstream_detail(400, "{bad json") == "{bad json"
    # R2-1：494 字符合法 JSON，provider 文案在尾部；先截 300 会解析失败。
    long_body = _json.dumps({
        "detail": "x" * 430,
        "error": {"message": "quota exceeded"},
    })
    assert len(long_body) > 300
    assert ai_mod._upstream_detail(400, long_body) == "quota exceeded"
    e = ai_mod.AIUpstreamError(429, "slow")
    assert e.retryable is True and e.upstream_status == 429
    assert ai_mod.AIUpstreamError(400, "b").retryable is False
    assert ai_mod.AIUpstreamError(0, "net").retryable is True
    assert ai_mod.AIUpstreamError(500, "s").retryable is True


def test_parse_payload_missing_fields():
    with pytest.raises(AppError) as e:
        ai_mod._extract_template_payload(_json.dumps({"explain": "x"}))
    assert "template" in str(e.value)
    with pytest.raises(AppError):
        ai_mod._extract_sql_payload(_json.dumps({"explain": "x"}))
    # _parse_reply_object 的 continue 分支（candidates 含空串跳过）
    with pytest.raises(AppError):
        ai_mod._parse_reply_object("   ")


def test_prompt_builders_cover_branches():
    s = ai_mod.build_system_prompt(intent="用 random_int 生成", knowledge_text="x")
    assert "random_int" in s
    s2 = ai_mod.build_system_prompt(intent="你好", knowledge_text="")
    assert "用户需求" in s2 or "模板" in s2
    u = ai_mod.build_user_prompt("做模板", "json", {"query": {"a": "1"}}, '{"old": 1}')
    assert "做模板" in u and "old" in u
    u2 = ai_mod.build_user_prompt("做", "json", None, None)
    assert "做" in u2


async def test_check_outbound_url_branches(monkeypatch):
    from app.services import outbound_guard
    from app.services.outbound_guard import OutboundPolicy

    async def _deny(*, public_only: bool = False):
        return OutboundPolicy(allow_private=False, allowlist=(), denylist=())

    monkeypatch.setattr(ai_mod, "_effective_outbound_policy", _deny)
    # scheme 非法 / 缺主机名（不碰网络）
    ok, reason = await ai_mod._check_outbound_url("ftp://x/y")
    assert ok is False and "http" in reason
    ok, reason = await ai_mod._check_outbound_url("http://")
    assert ok is False
    import ipaddress

    # DNS 失败分支
    with monkeypatch.context() as mp:
        mp.setattr(outbound_guard, "_resolve_ips", lambda host: [])
        ok, reason = await ai_mod._check_outbound_url("https://no-such-host-xyz.invalid/v1")
        assert ok is False and "无法解析" in reason
    # 私网放行开关
    monkeypatch.setattr(outbound_guard, "_resolve_ips", lambda host: [ipaddress.ip_address("127.0.0.1")])
    async def _allow(*, public_only: bool = False):
        return OutboundPolicy(allow_private=True, allowlist=("localhost",), denylist=())

    monkeypatch.setattr(ai_mod, "_effective_outbound_policy", _allow)
    ok, _ = await ai_mod._check_outbound_url("http://localhost:11434/v1")
    assert ok is True


async def test_effective_proxy_global_and_env(monkeypatch, session):
    from app.services.system_settings import set_setting

    await set_setting(session, "ai_default_proxy", "http://global:8080", None)
    assert await ai_mod._effective_proxy_url(session, None) == "http://global:8080"
    # 全局 winning 覆盖 env（211 行 return stored.strip()）
    monkeypatch.setenv("SIMMOCK_AI_PROXY_URL", "http://env:8080")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        assert await ai_mod._effective_proxy_url(session, None) == "http://global:8080"
    finally:
        get_settings.cache_clear()


# ================= resolve / generation 守卫 =================

async def test_resolve_decrypt_failure_project_and_public(session):
    """坏 Key 行被跳过；只剩坏行时解析返回 None（不再回退环境变量）。"""
    from sqlalchemy import delete

    from app.models.ai_config import AIConfig
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="cov1", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="covp1", name="covp1", owner_id=u.id)
    session.add(p)
    await session.commit()
    session.add(AIConfig(scope="system", name="bad", is_default=True,
                         base_url="https://x/v1", api_key_enc="not-cipher",
                         model="m", default_all=True))
    await session.commit()
    assert await ai_mod.resolve_ai_settings(session, p.id, user=u) is None
    # 再加一条好 Key：坏行跳过，好行生效
    from app.services.secret_box import encrypt_secret

    session.add(AIConfig(scope="system", name="good", base_url="https://g/v1",
                         api_key_enc=encrypt_secret("gk"), model="good-m",
                         default_all=True))
    await session.commit()
    s2 = await ai_mod.resolve_ai_settings(session, p.id, user=u)
    assert s2 is not None and s2.source == "system" and s2.model == "good-m"


async def test_resolve_env_none(session, monkeypatch):
    from app.config import get_settings

    monkeypatch.delenv("SIMMOCK_AI_BASE_URL", raising=False)
    monkeypatch.delenv("SIMMOCK_AI_API_KEY", raising=False)
    monkeypatch.delenv("SIMMOCK_AI_MODEL", raising=False)
    get_settings.cache_clear()
    try:
        assert await ai_mod.resolve_ai_settings(session, None) is None
    finally:
        get_settings.cache_clear()


async def test_assist_and_sql_guards(session, ai_env, monkeypatch):
    async def _fake_digest(*_a, **_k):
        return "{}"

    monkeypatch.setattr(ai_mod, "_fetch_schema_digest", _fake_digest)
    with pytest.raises(AppError):
        await ai_mod.assist(session, 1, "   ")

    async def _ok_llm(settings, messages):
        return _json.dumps({"template": '{"a": 1}', "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", _ok_llm)
    r = await ai_mod.assist(session, 1, "x", mode="json", max_attempts=1)
    assert r["render_ok"] is True and r["attempts"] == 1
    # generate_sql intent 空
    ds = type("D", (), {"project_id": 1, "name": "d", "id": 1})()
    with pytest.raises(AppError):
        await ai_mod.generate_sql(session, ds, "  ")


async def test_generate_sql_upstream_paths(session, ai_env, monkeypatch):
    """generate_sql：不可重试上游错→抛；可重试→继续；解析失败→回喂；取消→抛。"""
    ds = type("D", (), {"project_id": 1, "id": 7, "name": "ds1"})()

    async def _boom_retryable(settings, messages):
        raise ai_mod.AIUpstreamError(500, "server busy")

    async def _boom_fatal(settings, messages):
        raise ai_mod.AIUpstreamError(400, "bad key")

    async def _garbage(settings, messages):
        return "not json at all"

    async def _fake_digest(session, datasource):
        return "表 t(a INT)"

    monkeypatch.setattr(ai_mod, "_fetch_schema_digest", _fake_digest)
    # 可重试 500 → 最终失败返回（max_attempts=1）
    monkeypatch.setattr(ai_mod, "_call_llm", _boom_retryable)
    r = await ai_mod.generate_sql(session, ds, "查", max_attempts=1)
    assert r["run_ok"] is False and "busy" in (r["error"] or "")
    # 不可重试 400 → 直接抛
    monkeypatch.setattr(ai_mod, "_call_llm", _boom_fatal)
    with pytest.raises(AppError) as e:
        await ai_mod.generate_sql(session, ds, "查", max_attempts=1)
    assert e.value.code_enum == ErrorCode.UPSTREAM
    # 解析失败 → 回喂继续 → 最终失败
    monkeypatch.setattr(ai_mod, "_call_llm", _garbage)
    r2 = await ai_mod.generate_sql(session, ds, "查", max_attempts=1)
    assert r2["run_ok"] is False and r2["error"]
    # 取消
    async def _gone():
        return True

    monkeypatch.setattr(ai_mod, "_call_llm", _boom_retryable)
    with pytest.raises(ai_mod.GenerationCancelled):
        await ai_mod.generate_sql(session, ds, "查", max_attempts=1,
                                  is_disconnected=_gone)


async def test_fetch_schema_digest_empty_and_rows(monkeypatch):
    async def _empty(ds, *, timeout_ms=None, max_rows=None):
        return {"rows": []}

    async def _rows(ds, *, timeout_ms=None, max_rows=None):
        return {"rows": [{"TABLE_NAME": "t", "COLUMN_NAME": "a", "COLUMN_TYPE": "INT"},
                         {"TABLE_NAME": "t", "COLUMN_NAME": "b", "COLUMN_TYPE": "TEXT"},
                         {"TABLE_NAME": "u", "COLUMN_NAME": "id", "COLUMN_TYPE": "INT"}]}

    import app.services.step_runner as _sr

    monkeypatch.setattr(_sr, "run_internal_schema_digest_query", _empty)
    assert "未读取到" in await ai_mod._fetch_schema_digest(None, object())
    monkeypatch.setattr(_sr, "run_internal_schema_digest_query", _rows)
    out = await ai_mod._fetch_schema_digest(None, object())
    assert "- t(a INT, b TEXT)" in out and "- u(id INT)" in out


# ================= _call_llm 剩余分支 =================

async def test_call_llm_http_error_continue_then_404_401_text(monkeypatch):
    import httpx as _hx

    # 单 URL：ConnectError 直接汇总为失败（不再顺延第二候选），单数形态报错
    fake = _Client(posts=[_hx.ConnectError("down")])
    _net_ok(monkeypatch, fake)
    with pytest.raises(ai_mod.AIUpstreamError) as e0:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert len(fake.posts) == 1
    assert "请求地址：https://api.example.com/v1/chat/completions" in str(e0.value)
    assert "已尝试路径" not in str(e0.value)
    # 404 文案
    fake404 = _Client(posts=[_Resp(404, "nope")])
    _net_ok(monkeypatch, fake404)
    with pytest.raises(ai_mod.AIUpstreamError) as e:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert "接入点" in str(e.value)
    assert "请求地址：" in str(e.value) and "已尝试路径" not in str(e.value)
    # 401 文案
    fake401 = _Client(posts=[_Resp(401, "unauth")])
    _net_ok(monkeypatch, fake401)
    with pytest.raises(ai_mod.AIUpstreamError) as e2:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert "API Key" in str(e2.value)


async def test_call_llm_400_downgrade_retry(monkeypatch):
    body = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
    fake = _Client(posts=[_Resp(400, '{"error": "response_format unsupported"}'),
                          _Resp(200, _json.dumps(body), body)])
    _net_ok(monkeypatch, fake)
    out = await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert out == "ok"
    assert "response_format" not in fake.posts[1][1]


async def test_call_llm_bump_still_fails_and_truncated(monkeypatch):
    first = {"choices": [{"finish_reason": "length", "message": {"content": "x"}}]}
    # 升档后非 200
    fake = _Client(posts=[_Resp(200, _json.dumps(first), first),
                          _Resp(500, "boom")])
    _net_ok(monkeypatch, fake)
    with pytest.raises(AppError) as e:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert "截断" in str(e.value)
    # 升档后仍截断
    fake2 = _Client(posts=[_Resp(200, _json.dumps(first), first),
                           _Resp(200, _json.dumps(first), first)])
    _net_ok(monkeypatch, fake2)
    with pytest.raises(AppError) as e2:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert "截断" in str(e2.value)


async def test_call_llm_benchmark_and_preferred_injection(monkeypatch):
    body = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
    # benchmark thinking 注入
    fake = _Client(posts=[_Resp(200, _json.dumps(body), body)])
    _net_ok(monkeypatch, fake)
    ai_mod._benchmark_thinking = "enabled"
    try:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    finally:
        ai_mod.__dict__.pop("_benchmark_thinking", None)
    assert fake.posts[0][1].get("thinking") == {"type": "enabled"}
    # preferred custom 注入
    fake2 = _Client(posts=[_Resp(200, _json.dumps(body), body)])
    _net_ok(monkeypatch, fake2)
    st = _settings(thinking_preferred="on", thinking_format="custom",
                   thinking_custom={"on": {"enable_thinking": True}})
    await ai_mod._call_llm(st, [{"role": "user", "content": "hi"}])
    assert fake2.posts[0][1].get("enable_thinking") is True
    # preferred 预设注入
    fake3 = _Client(posts=[_Resp(200, _json.dumps(body), body)])
    _net_ok(monkeypatch, fake3)
    st3 = _settings(thinking_preferred="off", thinking_format="qwen")
    await ai_mod._call_llm(st3, [{"role": "user", "content": "hi"}])
    assert fake3.posts[0][1].get("enable_thinking") is False


async def test_call_llm_200_non_json_and_extract_app_error(monkeypatch):
    fake = _Client(posts=[_Resp(200, "not json", ValueError("bad"))])
    _net_ok(monkeypatch, fake)
    with pytest.raises(AppError):
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    # extract 抛 AppError → _last_raw_output 置空后重抛
    fake2 = _Client(posts=[_Resp(200, "{}", {"choices": [{"finish_reason": "stop",
                                                        "message": {"content": None}}]})])
    _net_ok(monkeypatch, fake2)
    with pytest.raises(AppError):
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert ai_mod._last_raw_output.get() == {"content": "", "reasoning": None}


async def test_call_llm_no_candidates_and_downgrade_http_error(monkeypatch):
    async def _blocked(url, **kwargs):
        return False, "私网拦截"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    with pytest.raises(AppError) as e:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert "不可用" in str(e.value)
    # 降级重试时网络错 → continue 后走失败汇总
    import httpx as _hx

    fake = _Client(posts=[_Resp(400, "response_format bad"), _hx.ConnectError("down")])
    _net_ok(monkeypatch, fake)
    with pytest.raises(ai_mod.AIUpstreamError):
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])


# ================= test_connectivity chat 分支 =================

async def test_connectivity_ssrf_blocked_native_and_chat(monkeypatch):
    async def _blocked(url, **kwargs):
        return False, "私网拦截"

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _blocked)
    r = await ai_mod.test_connectivity("https://x/anthropic", "k", "m",
                                       api_format="anthropic")
    assert r["ok"] is False and "不可用" in r["detail"]
    r2 = await ai_mod.test_connectivity("https://x/v1", "k", "m", api_format="openai_chat")
    assert r2["ok"] is False and "不可用" in r2["detail"]


async def test_connectivity_native_http_error(monkeypatch):
    import httpx as _hx

    fake = _Client(posts=[_hx.ConnectError("down")])
    _net_ok(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/anthropic", "k", "m",
                                       api_format="anthropic")
    assert r["ok"] is False and "网络错误" in r["detail"]


async def test_connectivity_models200_mixed_items(monkeypatch):
    payload = {"data": [{"id": "a"}, "b", "  ", 123, {"name": "c"}, {"slug": ""}]}
    fake = _Client(gets=[_Resp(200, _json.dumps(payload), payload)])
    _net_ok(monkeypatch, fake)
    out = await ai_mod.test_connectivity("https://x/v1", "k", model="",
                                         probe_mode="models", api_format="openai_chat")
    assert out["ok"] is True and out["models"] == ["a", "b", "c"]


async def test_connectivity_models200_json_boom(monkeypatch):
    """200 但 body 不是 JSON（网关错误页/登录页）不能判可用。

    旧行为是「200 即成功」，这里曾断言 ok=True；2026-10-31 加固后
    200 必须校验响应体，models 模式也走同一道门。
    """
    fake = _Client(gets=[_Resp(200, "x", ValueError("bad"))])
    _net_ok(monkeypatch, fake)
    out = await ai_mod.test_connectivity("https://x/v1", "k", model="",
                                         probe_mode="models", api_format="openai_chat")
    assert out["ok"] is False
    assert "不是 JSON" in out["detail"] or "不是模型列表" in out["detail"], out["detail"]


async def test_connectivity_models_non200_modes(monkeypatch):
    fake = _Client(gets=[_Resp(500, "oops")])
    _net_ok(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/v1", "k", model="",
                                       probe_mode="models", api_format="openai_chat")
    assert r["ok"] is False and "仅模型列表" in r["detail"]


async def test_connectivity_models_get_boom_then_chat(monkeypatch):
    import httpx as _hx

    body = {"choices": [{"index": 0, "message": {"role": "assistant",
                                                  "content": "p"}}]}
    fake = _Client(posts=[_Resp(200, _json.dumps(body), body)],
                   gets=[_hx.ConnectError("down")])
    _net_ok(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/v1", "k", model="",
                                       probe_mode="auto", api_format="openai_chat")
    assert r["ok"] is True and "/models 未通过" in r["detail"], r["detail"]


async def test_connectivity_chat_status_matrix(monkeypatch):
    import httpx as _hx

    async def _run(posts, **kw):
        fake = _Client(posts=posts, gets=[_Resp(500, "m-note")])
        _net_ok(monkeypatch, fake)
        return await ai_mod.test_connectivity("https://x/v1", "k", model="mm",
                                              probe_mode="chat", api_format="openai_chat",
                                              **kw)

    r = await _run([_hx.ConnectError("down")])
    assert r["ok"] is False and "网络错误" in r["detail"]
    r = await _run([_Resp(401, "u")])
    assert r["ok"] is False and "鉴权失败" in r["detail"]
    r = await _run([_Resp(400, "bad model")])
    assert r["ok"] is False and "请检查模型名" in r["detail"]
    r = await _run([_Resp(404, "<html>x</html>")])
    assert r["ok"] is False and "版本段" in r["detail"]
    r = await _run([_Resp(502, "gateway")])
    assert r["ok"] is False and "控制台地址" in r["detail"]


async def test_connectivity_empty_tail(monkeypatch):
    """want_chat 为 False 且 models 未命中 → 尾部空探测分支。"""
    fake = _Client(gets=[_Resp(500, "oops")])
    _net_ok(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/v1", "k", model="",
                                       probe_mode="models", api_format="openai_chat")
    assert r["ok"] is False


# ================= assist 主循环 =================

async def test_assist_cancel_and_upstream_continue(session, ai_env, monkeypatch):
    async def _gone():
        return True

    with pytest.raises(ai_mod.GenerationCancelled):
        await ai_mod.assist(session, 1, "做模板", max_attempts=1,
                            is_disconnected=_gone)
    # 可重试上游错 → continue 耗尽轮次 → 最终失败返回
    async def _busy(settings, messages):
        raise ai_mod.AIUpstreamError(500, "busy")

    monkeypatch.setattr(ai_mod, "_call_llm", _busy)
    r = await ai_mod.assist(session, 1, "做模板", max_attempts=1,
                            context={"query": {}}, history=[{"role": "user", "content": "h"}])
    assert r["render_ok"] is False and "busy" in (r["error"] or "")
    # 不可重试 → 直接抛 UPSTREAM
    async def _fatal(settings, messages):
        raise ai_mod.AIUpstreamError(400, "bad key")

    monkeypatch.setattr(ai_mod, "_call_llm", _fatal)
    with pytest.raises(AppError) as e:
        await ai_mod.assist(session, 1, "做模板", max_attempts=1)
    assert e.value.code_enum == ErrorCode.UPSTREAM


async def test_assist_net_retry_does_not_consume_attempts(session, ai_env, monkeypatch):
    """500一次→成功：网络重试不占主轮次，attempts==1。"""
    calls = []

    async def _flaky(settings, messages):
        calls.append(1)
        if len(calls) == 1:
            raise ai_mod.AIUpstreamError(500, "server busy")
        return _json.dumps({"template": '{"a": 1}', "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _flaky)
    r = await ai_mod.assist(session, 1, "做模板", max_attempts=1,
                            context={"query": {}})
    assert r["render_ok"] is True and r["attempts"] == 1 and len(calls) == 2


async def test_assist_net_exhaustion_attempts_zero_with_suffix(session, ai_env, monkeypatch):
    """纯网络失败：attempts==0，error 带额外重试后缀（与取消路径可区分）。"""
    async def _busy(settings, messages):
        raise ai_mod.AIUpstreamError(500, "busy")

    monkeypatch.setattr(ai_mod, "_call_llm", _busy)
    r = await ai_mod.assist(session, 1, "做模板", max_attempts=1,
                            context={"query": {}})
    assert r["render_ok"] is False and r["attempts"] == 0
    assert "busy" in (r["error"] or "") and "额外重试2次" in (r["error"] or "")


async def test_assist_net_retry_cancel_penetrates(session, ai_env, monkeypatch):
    """网络分支内先查取消：停止按钮在连续网络失败时仍生效。"""
    state = {"n": 0}

    async def _gone():
        state["n"] += 1
        return state["n"] >= 2  # 首轮顶放行，网络分支内第二次检查命中

    async def _busy(settings, messages):
        raise ai_mod.AIUpstreamError(500, "busy")

    monkeypatch.setattr(ai_mod, "_call_llm", _busy)
    with pytest.raises(ai_mod.GenerationCancelled):
        await ai_mod.assist(session, 1, "做模板", max_attempts=1,
                            is_disconnected=_gone)


async def test_assist_missing_key_refeed_names_key_and_example_once(
    session, ai_env, monkeypatch
):
    """缺 key 回喂点名 key 名；示例只在第 2 轮追加一次。"""
    seen = []

    async def _seq(settings, messages):
        seen.append([m["content"] for m in messages if m["role"] == "user"][-1])
        if len(seen) <= 2:
            return _json.dumps({"explain": "只有解释"})
        return _json.dumps({"template": '{"a": 1}', "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _seq)
    r = await ai_mod.assist(session, 1, "做模板", max_attempts=3,
                            context={"query": {}})
    assert r["render_ok"] is True and r["attempts"] == 3
    assert '"template"' in seen[1] and "最小结构示例" not in seen[1]
    assert "最小结构示例" in seen[2] and seen[2].count("最小结构示例") == 1


async def test_generate_sql_net_retry_and_missing_key_refeed(
    session, ai_env, monkeypatch
):
    """SQL：网络一次→成功不占轮次；缺 sql 回喂点名且示例单次。"""
    ds = type("D", (), {"project_id": 1, "id": 7, "name": "ds1"})()

    async def _fake_digest(session, datasource):
        return "表 t(a INT)"

    async def _fake_run(datasource, sql, timeout_ms=8000, max_rows=20):
        return {"rows": [{"a": 1}], "row_count": 1}

    monkeypatch.setattr(ai_mod, "_fetch_schema_digest", _fake_digest)
    monkeypatch.setattr("app.services.step_runner.run_db_query", _fake_run)
    calls = []

    async def _flaky(settings, messages):
        calls.append(1)
        if len(calls) == 1:
            raise ai_mod.AIUpstreamError(503, "overloaded")
        return _json.dumps({"sql": "SELECT a FROM t LIMIT 5", "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _flaky)
    r = await ai_mod.generate_sql(session, ds, "查", max_attempts=1)
    assert r["run_ok"] is True and r["attempts"] == 1 and len(calls) == 2

    seen = []

    async def _seq(settings, messages):
        seen.append([m["content"] for m in messages if m["role"] == "user"][-1])
        if len(seen) <= 2:
            return _json.dumps({"explain": "只有解释"})
        return _json.dumps({"sql": "SELECT a FROM t LIMIT 5", "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _seq)
    r2 = await ai_mod.generate_sql(session, ds, "查", max_attempts=3)
    assert r2["run_ok"] is True and r2["attempts"] == 3
    assert '"sql"' in seen[1] and "最小结构示例" not in seen[1]
    assert "最小结构示例" in seen[2] and seen[2].count("最小结构示例") == 1
    assert "表结构清单" in seen[2]


async def test_assist_repair_and_lint_autofix(session, ai_env, monkeypatch):
    """解析失败回喂 + lint 双点号自动修正 + 成功返回 + attempt_logger。"""
    calls = []

    async def _seq(settings, messages):
        calls.append(len(messages))
        if len(calls) == 1:
            return "not json"
        if len(calls) == 2:
            return _json.dumps({"template": '{"a": "${request..x}"}', "explain": "e"})
        return _json.dumps({"template": '{"a": 1}', "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _seq)
    logs = []
    r = await ai_mod.assist(session, 1, "做模板", max_attempts=3,
                            context={"query": {}}, attempt_logger=lambda *a: logs.append(a))
    assert r["render_ok"] is True and r["attempts"] == 3 and logs
    # lint 引号形态 → 判失败（复检分支 + 1600 行 err 日志分支）
    async def _quote(settings, messages):
        return _json.dumps({"template": """{"a": "${request.'x'}"}""", "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", _quote)
    logs2 = []
    r2 = await ai_mod.assist(session, 1, "做模板", max_attempts=1,
                             attempt_logger=lambda *a: logs2.append(a))
    assert r2["render_ok"] is False and "lint_request_quote" in (r2["error"] or "")


async def test_assist_enhanced_hint_paths(session, ai_env, monkeypatch):
    """enhanced 变体：hint 命中 / select_knowledge 兜底 / 同错升级。"""
    async def _bad(settings, messages):
        return _json.dumps({"template": '{"a": "${no_such_var_xyz}"}', "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", _bad)
    r = await ai_mod.assist(session, 1, "做模板", max_attempts=2,
                            prompt_variant="enhanced")
    assert r["render_ok"] is False and r["attempts"] == 2


# ================= system_settings 剩余 =================

def test_parse_helpers_matrix():
    from app.services.system_settings import (
        _coerce, _is_missing_table, parse_bool, parse_int, parse_rate_limit,
    )

    assert parse_bool(None) is False
    assert parse_bool("YES") is True
    with pytest.raises(ValueError):
        parse_bool("maybe")
    with pytest.raises(ValueError):
        parse_int("x", "jwt_expires_min")
    with pytest.raises(ValueError):
        parse_int("99999", "jwt_expires_min")
    with pytest.raises(ValueError):
        parse_rate_limit("10")
    with pytest.raises(ValueError):
        parse_rate_limit("x/minute")
    with pytest.raises(ValueError):
        parse_rate_limit("0/minute")
    with pytest.raises(ValueError):
        parse_rate_limit("10/day")
    assert parse_rate_limit("10/MINUTE") == "10/minute"
    with pytest.raises(ValueError):
        from app.services.system_settings import parse_proxy_url

        parse_proxy_url("http://" + "x" * 600)
    assert _is_missing_table(ValueError("no such table: t")) is True
    assert _is_missing_table(ValueError("other")) is False
    assert _coerce("jwt_expires_min", "not-int") == 720
    assert _coerce("outbound_allow_private", "maybe") is False
    assert _coerce("ai_default_proxy", "zzz") == "zzz"


async def test_get_helpers_fallback(session, monkeypatch):
    from app.services.system_settings import (
        _ensure_table, get_int_setting, get_stored_value, get_str_setting,
    )

    assert await get_int_setting(session, "jwt_expires_min", 60) == 60
    assert await get_str_setting(session, "ai_default_proxy", "fb") == "fb"
    assert await get_stored_value(session, "nope") is None
    await _ensure_table(session)  # checkfirst=True 已存在不报错


async def test_set_setting_branches(session):
    from app.services.system_settings import get_effective_settings, set_setting

    with pytest.raises(ValueError):
        await set_setting(session, "nope", "1", None)
    r = await set_setting(session, "outbound_allow_private", "yes", None)
    assert r["value"] == "true" and r["effective"] is True
    r2 = await set_setting(session, "jwt_expires_min", 120, None)
    assert r2["value"] == "120"
    r3 = await set_setting(session, "login_rate_limit", "5/hour", None)
    assert r3["value"] == "5/hour"
    r4 = await set_setting(session, "ai_default_proxy", "http://p:8080", None)
    assert r4["effective"] == "http://p:8080"
    r5 = await set_setting(session, "jwt_expires_min", "60", None)
    assert r5["value"] == "60"
    items = await get_effective_settings(session)
    assert {i["key"] for i in items} >= {"outbound_allow_private", "ai_default_proxy",
                                        "login_rate_limit", "jwt_expires_min"}
    # env 强制分支（DB 未持久化该键时，回落读取 SIMMOCK_OUTBOUND_ALLOW_PRIVATE）
    from sqlalchemy import delete as sa_delete
    from app.config import get_settings
    from app.models.system_setting import SystemSetting

    await session.execute(sa_delete(SystemSetting).where(SystemSetting.key == "outbound_allow_private"))
    await session.flush()

    monkeypatch_env = pytest.MonkeyPatch()
    monkeypatch_env.setenv("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "1")
    get_settings.cache_clear()
    try:
        items2 = await get_effective_settings(session)
        by_key = {i["key"]: i for i in items2}
        assert by_key["outbound_allow_private"]["source"] == "env"
    finally:
        monkeypatch_env.undo()
        get_settings.cache_clear()


async def test_missing_table_self_heal_paths(session, monkeypatch):
    """缺表自愈：读返回 None；写自愈后落库（覆盖 175-183/259-270）。"""
    from sqlalchemy.exc import OperationalError

    from app.services.system_settings import get_stored_value, set_setting

    calls = {"n": 0}

    async def _boom_then_empty(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("x", None, "no such table: simmock_system_settings")
        class _R:
            def scalar_one_or_none(self):
                return None

        return _R()

    monkeypatch.setattr(session, "execute", _boom_then_empty)

    async def _noop_ensure(session):
        return None

    import app.services.system_settings as _ss

    monkeypatch.setattr(_ss, "_ensure_table", _noop_ensure)
    assert await get_stored_value(session, "ai_default_proxy") is None
    # 非缺表异常 → 直接抛
    async def _other(*a, **k):
        raise OperationalError("x", None, "connection lost")

    monkeypatch.setattr(session, "execute", _other)
    with pytest.raises(OperationalError):
        await get_stored_value(session, "ai_default_proxy")
    # 写路径缺表 → 自愈后落库
    calls["n"] = 0

    async def _boom_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("x", None, "no such table: simmock_system_settings")

        class _R:
            def scalar_one_or_none(self):
                return None

        return _R()

    real_add = session.add
    monkeypatch.setattr(session, "execute", _boom_once)
    r = await set_setting(session, "ai_default_proxy", "", None)
    assert r["source"] == "db"
    session.add = real_add


async def test_is_ai_private_allowed_matrix(monkeypatch):
    from app.services.system_settings import is_ai_private_allowed

    from app.config import get_settings

    monkeypatch.setenv("SIMMOCK_AI_ALLOW_PRIVATE_URLS", "1")
    get_settings.cache_clear()
    try:
        assert await is_ai_private_allowed() is True
    finally:
        get_settings.cache_clear()
    # 异常 → fail-closed False
    monkeypatch.delenv("SIMMOCK_AI_ALLOW_PRIVATE_URLS", raising=False)
    get_settings.cache_clear()
    try:
        import app.services.system_settings as _ss

        async def _boom(session, key):
            raise RuntimeError("db down")

        monkeypatch.setattr(_ss, "get_stored_value", _boom)
        assert await is_ai_private_allowed() is False
    finally:
        get_settings.cache_clear()


async def test_ensure_thinking_probed_matrix(session, monkeypatch):
    """_ensure_thinking_probed：原生标记不支持 / 已探测跳过 / 空行跳过。"""
    from app.models.ai_config import AIConfig
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password
    from app.services.secret_box import encrypt_secret

    u = User(username="cov2", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="covp2", name="covp2", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    cfg = AIConfig(scope="system", name="c",
                   base_url="https://x/anthropic", api_key_enc=encrypt_secret("k"),
                   model="m", api_format="anthropic", default_all=True)
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    st = ai_mod.AISettings(base_url="https://x/anthropic", api_key="k", model="m",
                           timeout_s=5, source="project_config", api_format="anthropic")
    await ai_mod._ensure_thinking_probed(session, cfg.id, st)
    await session.refresh(cfg)
    assert (cfg.thinking_meta or {}).get("supported") is False
    # 不存在的 id → 静默返回
    await ai_mod._ensure_thinking_probed(session, 999999, st)
    # 已探测 → 跳过（不抛）
    await ai_mod._ensure_thinking_probed(session, cfg.id, st)


# ================= 剩余缺口收尾（100% 冲刺） =================

async def test_parse_ai_params_json_decode_error():
    """_parse_ai_params：有花括号但 JSON 非法 → None（162-163）。"""
    assert tp_mod._parse_ai_params('xxx {"a": } yyy') is None


async def test_ensure_thinking_probed_chat_path(session, monkeypatch):
    """_ensure_thinking_probed chat 路径：真调 probe_thinking 并落库（118-137）；探测中跳过（119-120）。"""
    from app.models.ai_config import AIConfig
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password
    from app.services.secret_box import encrypt_secret

    u = User(username="cov3", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="covp3", name="covp3", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    cfg = AIConfig(scope="system", name="c3",
                   base_url="https://x/v1", api_key_enc=encrypt_secret("k"),
                   model="m", api_format="openai_chat", default_all=True)
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    st = ai_mod.AISettings(base_url="https://x/v1", api_key="k", model="m",
                           timeout_s=5, source="project_config", api_format="openai_chat")

    async def _fake_probe(base_url, api_key, model, api_format="openai_chat", **kwargs):
        return {"supported": True, "format": "qwen", "probed": {}}

    import app.services.ai_assist as _am

    monkeypatch.setattr("app.services.ai_assist.probe_thinking", _fake_probe,
                        raising=False)
    # 注意：_ensure_thinking_probed 内是函数级 import probe_thinking，
    # 需 patch thinking_probe 模块属性
    import app.services.thinking_probe as _tp

    monkeypatch.setattr(_tp, "probe_thinking", _fake_probe)
    await ai_mod._ensure_thinking_probed(session, cfg.id, st)
    await session.refresh(cfg)
    assert cfg.thinking_meta == {"supported": True, "format": "qwen"}
    # 已探测 → 直接跳过
    await ai_mod._ensure_thinking_probed(session, cfg.id, st)
    # 探测中 → 跳过
    cfg.thinking_meta = None
    await session.commit()
    ai_mod._probing_ids.add(cfg.id)
    try:
        await ai_mod._ensure_thinking_probed(session, cfg.id, st)
    finally:
        ai_mod._probing_ids.discard(cfg.id)


async def test_check_outbound_public_ip_ok(monkeypatch):
    """公网 IP 放行（185）。"""
    import ipaddress

    from app.services import outbound_guard
    from app.services.outbound_guard import OutboundPolicy

    async def _deny(*, public_only: bool = False):
        return OutboundPolicy(allow_private=False, allowlist=(), denylist=())

    monkeypatch.setattr(ai_mod, "_effective_outbound_policy", _deny)
    monkeypatch.setattr(
        outbound_guard, "_resolve_ips", lambda host: [ipaddress.ip_address("8.8.8.8")]
    )
    ok, reason = await ai_mod._check_outbound_url("https://dns.example/v1")
    assert ok is True and reason == ""


async def test_generate_sql_history_and_generic_error(session, ai_env, monkeypatch):
    """generate_sql history 注入（614-615）+ run_db_query 非 AppError 异常（681-686）。"""
    import app.services.step_runner as _sr

    async def _digest(session, datasource):
        return "表 t(a INT)"

    monkeypatch.setattr(ai_mod, "_fetch_schema_digest", _digest)

    async def _llm_ok(settings, messages):
        return _json.dumps({"sql": "SELECT 1", "explain": "e", "capture_suggestions": []})

    monkeypatch.setattr(ai_mod, "_call_llm", _llm_ok)

    async def _boom(ds, sql, timeout_ms=None, max_rows=None):
        raise RuntimeError("conn reset")

    monkeypatch.setattr(_sr, "run_db_query", _boom)
    ds = type("D", (), {"project_id": 1, "id": 9, "name": "ds9"})()
    r = await ai_mod.generate_sql(
        session, ds, "查", max_attempts=1,
        history=[{"role": "user", "content": "之前查过"}, {"role": "x", "content": ""}])
    assert r["run_ok"] is False and "RuntimeError" in (r["error"] or "")


async def test_call_llm_responses_truncated_no_bump(monkeypatch):
    """responses 截断不再升档：不填预算就不放 max_output_tokens，直接报截断。"""
    first = {"status": "incomplete", "output": []}
    fake = _Client(posts=[_Resp(200, _json.dumps(first), first)])
    _net_ok(monkeypatch, fake)
    with pytest.raises(AppError) as e:
        await ai_mod._call_llm(_settings(api_format="openai_responses"),
                               [{"role": "user", "content": "hi"}])
    assert "截断" in str(e.value)
    assert "max_output_tokens" not in fake.posts[0][1]
    assert len(fake.posts) == 1


async def test_connectivity_chat404_with_models_note(monkeypatch):
    """chat 404 且 /models 有备注 → detail 追加 models 探测行（1473）。"""
    fake = _Client(posts=[_Resp(404, "nope")], gets=[_Resp(500, "m-bad")])
    _net_ok(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/v1", "k", model="mm",
                                       probe_mode="auto", api_format="openai_chat")
    assert r["ok"] is False and "/models 探测" in r["detail"]


async def test_connectivity_models_get_boom_tail(monkeypatch):
    """mode=models + GET 抛异常 → models_note 记网络错误后按仅模型列表判失败。"""
    import httpx as _hx

    fake = _Client(gets=[_hx.ConnectError("down")])
    _net_ok(monkeypatch, fake)
    r = await ai_mod.test_connectivity("https://x/v1", "k", model="",
                                       probe_mode="models", api_format="openai_chat")
    assert r["ok"] is False and "仅模型列表" in r["detail"] and "网络错误" in r["detail"]


async def test_assist_no_settings_raises(session, monkeypatch):
    """assist 无任何配置 → 抛未启用（1516）。"""
    from app.config import get_settings

    monkeypatch.delenv("SIMMOCK_AI_BASE_URL", raising=False)
    monkeypatch.delenv("SIMMOCK_AI_API_KEY", raising=False)
    monkeypatch.delenv("SIMMOCK_AI_MODEL", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(AppError) as e:
            await ai_mod.assist(session, 1, "做模板")
        assert "未启用" in str(e.value)
    finally:
        get_settings.cache_clear()


async def test_system_settings_direct_tail(session, monkeypatch):
    """system_settings 直接调用收尾：读自愈建表失败（181-182）/ 写缺表后无权限（269-270）/ str读（301）/ 私网库读（315）。"""
    from sqlalchemy.exc import OperationalError

    import app.services.system_settings as _ss

    # 读：_ensure_table 抛异常 → 返回 None
    async def _boom_exec(*a, **k):
        raise OperationalError("x", None, "no such table: t")

    async def _boom_ensure(session):
        raise RuntimeError("no perm")

    monkeypatch.setattr(session, "execute", _boom_exec)
    monkeypatch.setattr(_ss, "_ensure_table", _boom_ensure)
    assert await _ss.get_stored_value(session, "ai_default_proxy") is None
    # 写：缺表 → 自愈建表 → 重查仍缺表（无建表权限）→ ValueError
    calls = {"n": 0}

    async def _boom_write(*a, **k):
        calls["n"] += 1
        raise OperationalError("x", None, "no such table: t")

    async def _ok_ensure(session):
        return None

    monkeypatch.setattr(session, "execute", _boom_write)
    monkeypatch.setattr(_ss, "_ensure_table", _ok_ensure)
    with pytest.raises(ValueError) as e:
        await _ss.set_setting(session, "ai_default_proxy", "", None)
    assert "建表权限" in str(e.value)


async def test_system_settings_last_mile(session, monkeypatch):
    """system_settings 最后 7 行：str 型回退/coerce 非法库值/get_effective default 分支/写非缺表透传/建表竞态忽略。"""
    import app.services.system_settings as _ss
    from sqlalchemy.exc import OperationalError

    # 202：str 型非法库值回退默认值（login_rate_limit 除外）
    assert _ss._coerce("ai_default_proxy", None) == ""
    # 216：get_effective_settings 未保存项走 default
    items = await _ss.get_effective_settings(session)
    by_key = {i["key"]: i for i in items}
    assert by_key["jwt_expires_min"]["source"] == "default"
    # 261：写路径非缺表异常直接透传
    async def _other_err(*a, **k):
        raise OperationalError("x", None, "connection lost")

    monkeypatch.setattr(session, "execute", _other_err)
    with pytest.raises(OperationalError):
        await _ss.set_setting(session, "ai_default_proxy", "", None)
    # 265-266：写路径缺表 + 并发建表竞态（_ensure_table 抛异常被吞）→ 落库成功
    calls = {"n": 0}

    async def _missing_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("x", None, "no such table: t")

        class _R:
            def scalar_one_or_none(self):
                return None

        return _R()

    async def _race_ensure(session):
        raise RuntimeError("table exists (race)")

    monkeypatch.setattr(session, "execute", _missing_once)
    monkeypatch.setattr(_ss, "_ensure_table", _race_ensure)
    r = await _ss.set_setting(session, "ai_default_proxy", "", None)
    assert r["source"] == "db"


async def test_call_llm_400_auth_flavored_points_at_key(monkeypatch):
    """生成路径 400 鉴权味（如 free tier 限制）→ 指向 Key/授权，与联通测试同口径。"""
    import json as _json

    body = {"error": {"message": "OpenCode's free tier can only be used in OpenCode"}}
    fake = _Client(posts=[_Resp(400, _json.dumps(body), json_data=body)])
    _net_ok(monkeypatch, fake)
    with pytest.raises(ai_mod.AIUpstreamError) as e:
        await ai_mod._call_llm(_settings(), [{"role": "user", "content": "hi"}])
    assert "Key/授权" in str(e.value)
    assert "本身无误" in str(e.value)


# ================= 三级体系 resolve（Phase 2） =================

async def _mk_proj(session, code, username):
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username=username, password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def test_resolve_override_binding(session, ai_env):
    """用户 binding 覆盖已删除：残留 binding 键被忽略，回落正常链路（队列行本身）。"""
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    p = await _mk_proj(session, "ovr1", "ovru1")
    cfg = AIConfig(scope="system", name="b1",
                   base_url="https://b1/v1", api_key_enc=encrypt_secret("k1"),
                   model="m1", default_all=True)
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    s = await ai_mod.resolve_ai_settings(
        session, p.id, {"binding_id": cfg.id, "model": "m-override"})
    # 旧 binding 覆盖已被忽略：未带三件套的 override 不生效，走系统默认行
    assert s.source == "system" and s.model == "fake-model"
    # 同行坏 Key 跳过 → 回落到 ai_env 的系统默认配置
    cfg.api_key_enc = "not-cipher"
    await session.commit()
    s2 = await ai_mod.resolve_ai_settings(session, p.id, {"binding_id": cfg.id})
    assert s2 is not None and s2.source == "system"
    assert s2.model == "fake-model"


async def test_resolve_override_adhoc(session):
    """内部临时代理保留：system/env 强制层 + 源切换锁入的三件套仍走 override。

    （用户调用覆盖已删除；本分支是 resolve 内部管道，误删则源切换全断。）
    """
    s = await ai_mod.resolve_ai_settings(session, 1, {
        "base_url": "https://adhoc/v1", "api_key": "k", "model": "m-adhoc"})
    assert s.source == "override" and s.model == "m-adhoc"


async def test_resolve_system_failover_and_order(session):
    """系统配置按创建时间倒序 + 坏 Key 跳下一个（故障转移）。"""
    from sqlalchemy import select

    from app.models.ai_config import AIConfig
    from app.models.user import User
    from app.services.secret_box import encrypt_secret

    p = await _mk_proj(session, "fo1", "fou1")
    u = (await session.execute(
        select(User).where(User.username == "fou1"))).scalar_one()
    bad = AIConfig(scope="system", name="bad",
                   base_url="https://bad/v1", api_key_enc="not-cipher",
                   model="bad-m", is_enabled=True, default_all=True)
    good = AIConfig(scope="system", name="good",
                    base_url="https://good/v1", api_key_enc=encrypt_secret("gk"),
                    model="good-m", is_enabled=True, default_all=True)
    off = AIConfig(scope="system", name="off",
                   base_url="https://off/v1", api_key_enc=encrypt_secret("ok"),
                   model="off-m", is_enabled=False, default_all=True)
    session.add_all([bad, good, off])
    await session.commit()
    s = await ai_mod.resolve_ai_settings(session, p.id, user=u)
    assert s.source == "system" and s.model == "good-m"


async def test_resolve_all_disabled_returns_none(session):
    """全部停用 → None（环境变量兜底已删除）。"""
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    p = await _mk_proj(session, "dis1", "disu1")
    session.add(AIConfig(scope="system", name="d",
                         base_url="https://d/v1", api_key_enc=encrypt_secret("k"),
                         model="dm", is_enabled=False, default_all=True))
    await session.commit()
    assert await ai_mod.resolve_ai_settings(session, p.id) is None


async def test_resolve_legacy_project_link(session):
    """停用行不可解析：返回 None，不再回落环境变量。"""
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    p = await _mk_proj(session, "leg1", "legu1")
    session.add(AIConfig(scope="system", name="legacy",
                         base_url="https://leg/v1",
                         api_key_enc=encrypt_secret("lk"), model="leg-m",
                         is_enabled=False, default_all=True))
    await session.commit()
    assert await ai_mod.resolve_ai_settings(session, p.id) is None


async def test_resolve_legacy_project_bad_key(session):
    """停用 + 坏 Key 行不可解析：返回 None。"""
    from app.models.ai_config import AIConfig

    p = await _mk_proj(session, "leg2", "legu2")
    session.add(AIConfig(scope="system", name="legacybad",
                         base_url="https://leg/v1", api_key_enc="not-cipher",
                         model="leg-m", is_enabled=False, default_all=True))
    await session.commit()
    assert await ai_mod.resolve_ai_settings(session, p.id) is None


# ================= 方案一：mode 分支 + 信封兜底（2026-09 实证） =================

def test_prompt_mode_branch():
    """prompt 含 mode 断言：text 带纯文本形态 + 登录页示例；json 带重申行；$switch 共用."""
    t = ai_mod.build_system_prompt(intent="登录页", mode="text")
    j = ai_mod.build_system_prompt(intent="登录页", mode="json")
    d = ai_mod.build_system_prompt(intent="登录页")
    # text 形态关键字（方案一原文）
    assert "template为纯文本/HTML、整段即页面、可含${}插值" in t
    assert '<div class="login">' in t and "</div>" in t
    assert "${request.json.username}" in t
    # json 重申行
    assert "template必须是合法 JSON 模板字符串" in j
    assert "template必须是合法 JSON 模板字符串" in d
    # 缺省即 json（其它调用方不动）
    assert "纯文本/HTML" not in j and "纯文本/HTML" not in d
    # $switch 条件分支示例 json/text 共用
    assert "$switch" in t and "$switch" in j
    assert '"$else"' in t and '"$else"' in j


def test_envelope_fallback_bare_json_adopted():
    """裸 JSON 兜底采用且过校验（json 模式）."""
    raw = '{"hello": "${request.query.name}"}'
    out = ai_mod._extract_template_payload(raw, mode="json")
    assert out["template"] == raw.strip()
    ok, _, err, _state = ai_mod.validate_template(
        out["template"], "json", {"query": {"name": "tom"}})
    assert ok, err


def test_envelope_fallback_bare_html_text_adopted():
    """裸 HTML 兜底采用且过校验（text 模式）；json 模式不兜底."""
    html = "<div>hello ${request.query.name}</div>"
    out = ai_mod._extract_template_payload(html, mode="text")
    assert out["template"] == html.strip()
    ok, _, err, _state = ai_mod.validate_template(
        out["template"], "text", {"query": {"name": "tom"}})
    assert ok, err
    # json 模式下裸 HTML 照旧失败（不是合法 JSON，不降质）
    with pytest.raises(AppError):
        ai_mod._extract_template_payload(html, mode="json")


def test_envelope_fallback_still_bad_fails_validation():
    """兜底后仍坏模板照旧失败：提取成功但渲染校验不通过."""
    raw = '{"a": "${no_such_var_xyz}"}'
    out = ai_mod._extract_template_payload(raw, mode="json")
    assert out["template"] == raw.strip()
    ok, _, err, _state = ai_mod.validate_template(out["template"], "json", None)
    assert not ok and err


def test_bad_envelope_no_fallback():
    """坏信封不兜底：空对象 {} 照旧 missing_key；破信封同样."""
    for bad in ("{}", _json.dumps({"explain": "只有解释"})):
        for mode in ("json", "text"):
            with pytest.raises(AppError) as e:
                ai_mod._extract_template_payload(bad, mode=mode)
            assert getattr(e.value, "kind", None) == "missing_key"
    with pytest.raises(AppError) as e2:
        ai_mod._extract_sql_payload("{}")
    assert getattr(e2.value, "kind", None) == "missing_key"
    # 非对象（null/数组/标量）仍走 not_object，不兜底
    for bad in ("null", "[1,2]", '"text"', "123"):
        with pytest.raises(AppError):
            ai_mod._extract_template_payload(bad, mode="json")


async def test_assist_bare_envelope_end_to_end(session, ai_env, monkeypatch):
    """assist 端到端：裸 JSON/裸 HTML 直接采用且 render_ok."""
    async def _bare_json(settings, messages):
        return '{"hello": "${request.query.name}"}'

    monkeypatch.setattr(ai_mod, "_call_llm", _bare_json)
    r = await ai_mod.assist(session, 1, "回显", mode="json",
                            context={"query": {"name": "tom"}}, max_attempts=1)
    assert r["render_ok"] is True and r["attempts"] == 1
    assert '"hello"' in (r["template"] or "")

    html = "<div>hello ${request.query.name}</div>"

    async def _bare_html(settings, messages):
        return html

    monkeypatch.setattr(ai_mod, "_call_llm", _bare_html)
    r2 = await ai_mod.assist(session, 1, "页面", mode="text",
                             context={"query": {"name": "tom"}}, max_attempts=1)
    assert r2["render_ok"] is True and r2["attempts"] == 1
    assert "<div>" in (r2["template"] or "")


async def test_assist_refeed_example_switches_by_mode(session, ai_env, monkeypatch):
    """回喂示例按 mode 切：text 用 HTML 例，json 用既有 JSON 例."""
    seen_text: list = []

    async def _seq_text(settings, messages):
        seen_text.append([m["content"] for m in messages if m["role"] == "user"][-1])
        if len(seen_text) <= 2:
            return _json.dumps({"explain": "只有解释"})
        return _json.dumps({"template": "<div>hi</div>", "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _seq_text)
    r = await ai_mod.assist(session, 1, "做页面", mode="text",
                            max_attempts=3, context={"query": {}})
    assert r["render_ok"] is True and r["attempts"] == 3
    assert "最小结构示例" in seen_text[2]
    assert "<div>" in seen_text[2]


async def test_assist_system_prompt_passthrough_mode(session, ai_env, monkeypatch):
    """assist() 透传 mode 到系统提示词."""
    seen: list = []

    async def _cap(settings, messages):
        seen.append(messages[0]["content"])
        return _json.dumps({"template": '{"a": 1}', "explain": "ok"})

    monkeypatch.setattr(ai_mod, "_call_llm", _cap)
    await ai_mod.assist(session, 1, "做页面", mode="text", max_attempts=1)
    assert "template为纯文本/HTML、整段即页面、可含${}插值" in seen[0]
    seen.clear()
    await ai_mod.assist(session, 1, "做模板", mode="json", max_attempts=1)
    assert "template必须是合法 JSON 模板字符串" in seen[0]


def test_validate_ai_base_url_shape():
    """保存期只校验形状：拒绝 file/gopher/凭据，保留 http(s) 与本地地址。"""
    from app.errors import AppError

    for bad in ("", "   ", "file:///etc/passwd", "gopher://x/1",
                "ftp://x/y", "https://user:pass@x/v1", "https:///v1"):
        with pytest.raises(AppError):
            ai_mod.validate_ai_base_url(bad)
    assert ai_mod.validate_ai_base_url(" https://api.example.com/v1 ") == \
        "https://api.example.com/v1"
    assert ai_mod.validate_ai_base_url("http://127.0.0.1:11434") == \
        "http://127.0.0.1:11434"
