"""step_runner http_request 防御测试：http_headers 类型归一（防 NoneType 500）。

背景（2026-08-31 排查）：JSON 列里的 http_headers 值可能是 int/bool/嵌套结构，
直接透传 httpx 会炸 TypeError 逃成 500（且 mock 主链路只捕 AppError，
异常会跳过调用日志）。_normalize_headers 统一转字符串、丢弃嵌套值。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AppError
from app.services.http_body import (
    HttpBodyPlan, apply_body_kwargs, build_http_body_plan,
)
from app.services.step_runner import _normalize_headers


def test_normalize_headers_none_passthrough():
    assert _normalize_headers(None) is None


def test_normalize_headers_coerces_scalars():
    assert _normalize_headers({"X-A": 1, "X-B": True, "X-C": 1.5}) == {
        "X-A": "1",
        "X-B": "True",
        "X-C": "1.5",
    }


def test_normalize_headers_drops_nested_values():
    assert _normalize_headers({"X-Ok": "v", "X-Bad": {"a": 1}, "X-Null": None}) == {
        "X-Ok": "v"
    }


def test_normalize_headers_rejects_non_dict():
    with pytest.raises(AppError):
        _normalize_headers(["X-A"])


# ---------------------------------------------------------------------------
# 0047：正文格式分支（build_http_body_plan / apply_body_kwargs）
#
# 本组只测「按格式准备要发的东西」与「怎么发」，**不发真 HTTP**：
# build_http_body_plan 是异步但只碰 session（取资产），apply_body_kwargs 是纯函数。
# 真发请求的路径由 test_bank.py 的 create→run 用例覆盖。
# ---------------------------------------------------------------------------

def _op(**kw) -> SimpleNamespace:
    """op-like 替身。刻意**不给** project_id / 格式列的默认值 —— 让每个用例自己
    决定给什么，这样「漏了某列会怎样」才是可见的。"""
    base = dict(id=1, name="op", op_type="http_request", project_id=1,
                http_method="POST", http_url="https://93.184.216.34/api",
                http_headers=None, timeout_ms=5000, max_rows=100, is_write=False)
    base.update(kw)
    return SimpleNamespace(**base)


# ---- 1) 存量行：NULL 一律按 raw 发，且与改造前逐字节一致 ----

async def test_legacy_null_format_sends_raw_body_verbatim():
    """0047 的安全红线：新列全 NULL 的存量行，发出的正文与改造前一致。

    改造前是 `content=op.http_body`（一个 str，没有任何 Content-Type）。
    这里断言 content 原样、且**没有** data/files —— 少一条 data 就变成了表单。
    """
    plan = await build_http_body_plan(
        _op(http_body='{"a":1}', http_body_format=None, http_raw_type=None), None)
    assert plan.content == '{"a":1}'
    assert plan.data is None and plan.files is None


async def test_legacy_empty_body_sends_nothing():
    """空正文 = 不发（改造前发的是空串，同样没有 CT）。"""
    plan = await build_http_body_plan(_op(http_body=""), None)
    assert plan.content is None and plan.data is None and plan.files is None


# ---- 2) 三种格式各自的形状 ----

async def test_raw_json_gets_json_content_type():
    plan = await build_http_body_plan(
        _op(http_body="{}", http_body_format="raw", http_raw_type="json"), None)
    assert (plan.content, plan.content_type) == ("{}", "application/json")


@pytest.mark.parametrize("raw_type,ct", [
    ("text", "text/plain"), ("xml", "application/xml")])
async def test_raw_text_and_xml_content_types(raw_type, ct):
    plan = await build_http_body_plan(
        _op(http_body="<a/>", http_body_format="raw", http_raw_type=raw_type), None)
    assert plan.content_type == ct


async def test_urlencoded_serializes_enabled_rows_only():
    """停用的行不进请求；顺序保持用户配的顺序。"""
    plan = await build_http_body_plan(_op(
        http_body_format="urlencoded",
        http_urlencoded=[
            {"key": "a", "value": "1", "enabled": True},
            {"key": "b", "value": "2", "enabled": False},
            {"key": "c", "value": "3", "enabled": True},
        ]), None)
    # dict[str, list[str]]，不是 list of tuple：httpx 的 encode_request 只认 Mapping，
    # 传 list 会被当成 raw content（urlencoded 直接 TypeError 变 400，form-data 则
    # 静默丢掉 files 发个空 body）
    assert plan.data == {"a": ["1"], "c": ["3"]}
    assert plan.files is None


async def test_urlencoded_keeps_duplicate_keys():
    """同名字段不能丢 —— 这正是用 dict[str, list[str]] 而不是 dict[str, str] 的原因。

    （也别退回 list of tuple：httpx 只认 Mapping，那条路是 400。）
    """
    plan = await build_http_body_plan(_op(
        http_body_format="urlencoded",
        http_urlencoded=[{"key": "tag", "value": "a"}, {"key": "tag", "value": "b"}],
    ), None)
    assert plan.data == {"tag": ["a", "b"]}


async def test_none_format_sends_no_body_at_all():
    plan = await build_http_body_plan(
        _op(http_body='{"a":1}', http_body_format="none"), None)
    assert plan.content is None and plan.data is None and plan.files is None


async def test_unknown_format_fails_instead_of_falling_back_to_raw():
    """不认识的格式必须炸。

    静默按 raw 发的后果：用户配了 form-data，发出去的却是 raw 正文，而界面上
    看不出任何异常。schema 层已封闭取值，这里防的是手工改库/导入写进来的值。
    """
    with pytest.raises(AppError) as e:
        await build_http_body_plan(_op(http_body_format="multipart"), None)
    assert "multipart" in str(e.value)


async def test_dirty_row_json_becomes_400_not_500():
    """JSON 列里的脏行在准备阶段就转 400。

    存量数据可能是本功能上线前写进去的旧形状，也可能是手工改过的。
    """
    with pytest.raises(AppError):
        await build_http_body_plan(_op(
            http_body_format="urlencoded", http_urlencoded=["not-a-dict"]), None)
    with pytest.raises(AppError):
        await build_http_body_plan(_op(
            http_body_format="urlencoded",
            http_urlencoded=[{"key": "a", "type": "nope"}]), None)


# ---- 3) Content-Type 裁定（承重：httpx 会自己写，用户残留的必须让位） ----

def test_multipart_strips_user_content_type():
    """用户头里残留 application/json 会盖掉 httpx 的 multipart boundary。

    服务端收到的是一个带错 boundary 的 multipart —— 请求不可解析，而报错往往在
    很远的地方。所以必须删，不是「尊重用户设置」。
    """
    kwargs, headers = apply_body_kwargs(
        HttpBodyPlan(data={"a": ["b"]}, files=[("f", ("n.png", b"x", "image/png"))]),
        "POST", {"Content-Type": "application/json", "X-Keep": "1"})
    assert "files" in kwargs and kwargs["data"] == {"a": ["b"]}
    assert not any(k.lower() == "content-type" for k in headers)
    assert headers["X-Keep"] == "1"


def test_urlencoded_strips_user_content_type():
    kwargs, headers = apply_body_kwargs(
        HttpBodyPlan(data={"a": ["b"]}), "POST", {"content-type": "application/json"})
    assert kwargs == {"data": {"a": ["b"]}}
    assert headers == {}


@pytest.mark.parametrize("user_ct", [None, "application/vnd.custom+json"])
def test_raw_fills_content_type_only_when_missing(user_ct):
    """raw 缺失时才补 CT；用户显式写了就照他的发。"""
    headers = {} if user_ct is None else {"Content-Type": user_ct}
    kwargs, out = apply_body_kwargs(
        HttpBodyPlan(content="{}", content_type="application/json"), "POST", headers)
    assert kwargs == {"content": "{}"}
    want = user_ct or "application/json"
    assert out.get("Content-Type") == want


def test_get_and_head_send_no_body_even_with_form_data():
    """GET/HEAD 一律不发 body（改造前就抑制）。

    即便配了 form-data 也不该发出一个空 multipart。
    """
    for m in ("GET", "HEAD", "get"):
        kwargs, headers = apply_body_kwargs(
            HttpBodyPlan(data={"a": ["b"]}, files=[("f", ("n", b"x", "image/png"))]),
            m, {"Content-Type": "application/json"})
        assert kwargs == {}, f"{m} 不该带 body"
        # 头不动：抑制 body 不等于替用户改头
        assert headers == {"Content-Type": "application/json"}


def test_apply_does_not_mutate_caller_headers():
    """入参 headers 不能被就地改（调用方接着要用于日志/重试）。"""
    original = {"Content-Type": "application/json"}
    _, out = apply_body_kwargs(HttpBodyPlan(data={"a": ["b"]}), "POST", original)
    assert original == {"Content-Type": "application/json"}
    assert out == {}


# ---- 4) form-data 的文本/文件混合 ----

async def test_form_data_mixes_text_and_file_rows(session):
    """文本行进 data，文件行进 files（各带 asset_id 指向的资产）。"""
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="hb", password_hash=hash_password("x"))
    session.add(u)
    await session.commit()
    p = Project(code="hb", name="hb", owner_id=u.id)
    session.add(p)
    await session.commit()
    a = Asset(project_id=p.id, kind="upload", name="n.png", mime="image/png",
              filename="n.png", size_bytes=1, content_b64="aGk=")
    session.add(a)
    await session.commit()

    plan = await build_http_body_plan(_op(
        http_body_format="form_data",
        http_form_data=[
            {"key": "grant_type", "value": "password"},
            {"key": "avatar", "type": "file", "asset_id": a.id},
        ]), session)
    assert plan.data == {"grant_type": ["password"]}
    assert plan.files == [("avatar", ("n.png", b"hi", "image/png"))]


async def test_form_data_all_disabled_sends_nothing(session):
    """全是停用行 → 不发，而不是发一个空 multipart。"""
    plan = await build_http_body_plan(_op(
        http_body_format="form_data",
        http_form_data=[{"key": "a", "value": "b", "enabled": False}]), session)
    assert plan.content is None and plan.data is None and plan.files is None


# ---- 5) 取值域：不认识的格式必须炸 ----






# ---------------------------------------------------------------------------
# ★ 线上编码：经过 httpx 真实 encode_request 的那一层
#
# 为什么必须有这一组：上面所有用例断言的是「我们传给 httpx 的 kwargs 形状」，
# 而 kwargs 形状正确**不等于**发出去的东西正确。实测踩过——`data` 传 list of tuple
# 时，httpx 的 `encode_request` 第一句 `if data is not None and not isinstance(
# data, Mapping): return encode_content(data)` 会把它当 raw content：urlencoded
# 直接 TypeError 变 400，form-data 则静默丢掉 files 发一个空 body。kwargs 那层全绿，
# 线上是坏的。所以这里假掉最外面那层（httpx.Client 换成挂 MockTransport 的真 client），
# 断言**编码后的字节**。
# ---------------------------------------------------------------------------

class _Wire:
    """真 httpx.Client，但 transport 是 MockTransport —— 记录编码后的请求。"""

    def __init__(self, *a, **kw):
        import httpx as _httpx
        self.seen = {}

        def handler(request: _httpx.Request) -> _httpx.Response:
            self.seen = {
                "method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": request.content,
            }
            return _httpx.Response(200, json={"ok": True}, request=request)

        self._client = _httpx.Client(transport=_httpx.MockTransport(handler), **kw)

    def __enter__(self):
        self._client.__enter__()
        return self._client

    def __exit__(self, *a):
        return self._client.__exit__(*a)


async def _wire(op, monkeypatch, session=None):
    import app.services.step_runner as _sr
    rec = _Wire()
    monkeypatch.setattr(_sr.httpx, "Client", lambda *a, **kw: rec)
    await _sr.run_http_request(op, session=session)
    return rec.seen


_URL = "https://93.184.216.34/api"


async def test_wire_urlencoded_body_and_content_type(monkeypatch):
    """urlencoded：线上真是 `a=1&tag=x&tag=y`，且 CT 是 form-urlencoded。"""
    seen = await _wire(_op(http_body_format="urlencoded", http_urlencoded=[
        {"key": "a", "value": "1"}, {"key": "tag", "value": "x"},
        {"key": "tag", "value": "y"},
    ]), monkeypatch)
    assert seen["body"] == b"a=1&tag=x&tag=y", seen["body"]
    assert seen["headers"]["content-type"] == "application/x-www-form-urlencoded"


async def test_wire_urlencoded_strips_leftover_json_content_type(monkeypatch):
    """用户头里残留的 application/json 不许活到线上（会盖掉 httpx 写的那个）。"""
    seen = await _wire(_op(
        http_body_format="urlencoded",
        http_headers={"Content-Type": "application/json"},
        http_urlencoded=[{"key": "a", "value": "1"}],
    ), monkeypatch)
    assert seen["headers"]["content-type"] == "application/x-www-form-urlencoded"
    assert seen["body"] == b"a=1"


async def test_wire_multipart_missing_asset_is_400_and_sends_nothing(monkeypatch):
    """文件行没选资产 → 400 且**请求不发出去**（不是发一个缺字段的 multipart）。"""
    import app.services.step_runner as _sr

    rec = _Wire()
    monkeypatch.setattr(_sr.httpx, "Client", lambda *a, **kw: rec)
    with pytest.raises(AppError) as e:
        await _sr.run_http_request(_op(
            http_body_format="form_data",
            http_headers={"Content-Type": "application/json"},
            http_form_data=[
                {"key": "grant_type", "value": "password"},
                {"key": "avatar", "type": "file", "asset_id": None},
            ],
        ))
    assert "还没有选择资源" in str(e.value)
    assert rec.seen == {}, "400 之前就把请求发出去了"


async def test_wire_multipart_files_only_sends_the_file(monkeypatch):
    """只有文件行时也要真发出 multipart（早年 data=[] 会把 files 一起吞掉）。"""
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    import app.services.step_runner as _sr

    class _S:
        async def execute(self, *a, **k):
            class _R:
                def scalar_one_or_none(self):
                    return Asset(project_id=1, kind="upload", name="n.png",
                                 mime="image/png", filename="n.png",
                                 size_bytes=2, content_b64="aGk=")
            return _R()

    seen = await _wire(_op(
        http_body_format="form_data",
        http_form_data=[{"key": "avatar", "type": "file", "asset_id": 12}],
    ), monkeypatch, session=_S())
    ct = seen["headers"]["content-type"]
    assert ct.startswith("multipart/form-data; boundary="), ct
    body = seen["body"]
    assert b'name="avatar"' in body and b"n.png" in body and b"hi" in body, body[:200]


async def test_wire_raw_json_gets_content_type(monkeypatch):
    """raw：线上带 application/json（改造前什么都不带，这是本次的修复）。"""
    seen = await _wire(_op(http_body='{"a":1}', http_body_format="raw"), monkeypatch)
    assert seen["body"] == b'{"a":1}'
    assert seen["headers"]["content-type"] == "application/json"



async def test_wire_ssrf_rejected_before_reading_assets(monkeypatch):
    """坏 URL 先被拒，不会为了它去读资产字节（顺序倒过来的代价是白读 11MB）。"""
    from app.models.asset import Asset

    reads = {"n": 0}

    class _S:
        async def execute(self, *a, **k):
            reads["n"] += 1

            class _R:
                def scalar_one_or_none(self):
                    return Asset(project_id=1, kind="upload", name="b.bin",
                                 mime="image/png", filename="b.bin",
                                 size_bytes=2, content_b64="aGk=")
            return _R()

    with pytest.raises(AppError) as e:
        await _wire(_op(http_url="http://169.254.169.254/latest/meta-data/",
                        http_body_format="form_data",
                        http_form_data=[{"key": "f", "type": "file", "asset_id": 12}]),
                    monkeypatch, session=_S())
    assert "内网" in str(e.value) or "SSRF" in str(e.value)
    assert reads["n"] == 0, "URL 都没过闸，不该去读资产"


# ---------------------------------------------------------------------------
# SSRF：明文 http 钉 IP 处的**白名单复验**
#
# 改前这里只判 `_is_private(ip)` 就拒 —— 而 `_safe_url` 是「总开关 + 白名单」，
# 于是运维显式开的白名单 host 过了第一道闸、又被这道闸拒掉（白名单对明文 http
# 静默失效）。现在两处共用 `http_fns.private_pin_allowed`。
# ---------------------------------------------------------------------------

def _allow(monkeypatch, entries, switch=True):
    """统一出站策略门打桩。"""
    from app.services.outbound_guard import OutboundPolicy

    monkeypatch.setattr(
        "app.services.outbound_guard.get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=switch, allowlist=tuple(entries), denylist=()),
    )


async def test_wire_allowlisted_private_http_passes(monkeypatch):
    """回归：白名单命中的私网明文 http 必须放行，且仍钉住 IP、带原 Host 头。"""
    _allow(monkeypatch, ["192.168.1.50"])
    seen = await _wire(_op(http_url="http://192.168.1.50:8080/hook"), monkeypatch)
    assert seen["url"] == "http://192.168.1.50:8080/hook"
    assert seen["headers"]["host"] == "192.168.1.50:8080"


async def test_wire_unlisted_private_http_still_rejected(monkeypatch):
    """未开白名单：私网明文 http 仍被拒（放宽的是白名单，不是这道闸）。"""
    _allow(monkeypatch, [], switch=False)
    with pytest.raises(AppError) as e:
        await _wire(_op(http_url="http://192.168.1.50:8080/hook"), monkeypatch)
    assert "内网" in str(e.value) or "SSRF" in str(e.value)


async def test_wire_switch_on_but_host_unlisted_still_rejected(monkeypatch):
    """总开关开着但名单里没有这个 host：仍拒（开关不是万能钥匙）。"""
    _allow(monkeypatch, ["10.9.9.9"])
    with pytest.raises(AppError) as e:
        await _wire(_op(http_url="http://192.168.1.50:8080/hook"), monkeypatch)
    assert "内网" in str(e.value) or "SSRF" in str(e.value)


async def test_wire_gate_passed_but_rebound_to_unlisted_private_rejected(monkeypatch):
    """门已过、钉住时却重绑到表外私网：复验拦截，不建连（TOCTOU 不因放宽而开口）。

    与 `test_http_fns_ssrf.py::test_http_request_rejects_rebound_to_unlisted` 同型：
    绕过第一道闸（打桩 `http_fns._safe_url`），只验这道复验本身。

    打桩打在 `step_runner._safe_url` 上：两处闸读的都是**模块级导入**的那个名字
    （`from ... import _safe_url` 绑的是函数对象，改 `http_fns._safe_url` 不影响它）。
    本测试踩过两次坑，故把结论写在这里：① 打在 `http_fns` 上无效；② `run_http_request`
    原先自带一行局部 import 遮住模块级名字，打在 `step_runner` 上也无效 —— 那行已删。
    两次的后果相同：拦下它的是**第一道闸**，钉 IP 那道复验压根没被走到（变异全开也不红）。
    """
    import ipaddress
    import app.services.step_runner as _sr

    _allow(monkeypatch, ["192.168.1.50"])
    monkeypatch.setattr(_sr, "_safe_url", lambda url: True)
    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda h: [ipaddress.ip_address("10.9.9.9")],
    )
    with pytest.raises(AppError) as e:
        await _wire(_op(http_url="http://hook.internal:8080/x"), monkeypatch)
    assert "内网" in str(e.value)
