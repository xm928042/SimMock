"""Task 6：HTTP 出站变量渲染与步骤间变量累积。

覆盖（brief + task-6-rulings.md）：
- render_http_op：URL / header 值 / body / form 行按当前 vars_ctx 渲染，
  返回新对象、不动 ORM op；头闸门（CR/LF/C0 除 TAB）打在渲染后的同一份
  dict 上；文件行与停用行逐字节不动；header 名不渲染。
- run_http_request 顺序：interface 引用检查 → 渲染 → _safe_url →
  build_http_body_plan → _http_request_sync（渲染先行于 SSRF 闸，
  字面量模板绝不外发）。
- execute_steps_detailed(vars_ctx, api_id)：本次捕获/回退即合进 ctx，
  后续步骤可见；api_id 透传 execute_operation。
- mock._resolve_and_run_steps 把当前 ctx 与 result.api.id 透传执行器。

跑法（纯逻辑，不依赖 MySQL）：pytest tests/test_http_vars.py -q --noconftest
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AppError, ErrorCode
from app.services import step_runner
from app.services.http_body import HttpBodyPlan


def _op(**kw) -> SimpleNamespace:
    """op-like 替身（同 test_step_runner_http._op 的口径）。"""
    base = dict(id=1, name="op", op_type="http_request", project_id=1,
                http_method="POST", http_url="https://93.184.216.34/api",
                http_headers=None, http_body=None, http_body_format=None,
                http_raw_type=None, http_urlencoded=None, http_form_data=None,
                timeout_ms=5000, max_rows=100, is_write=False)
    base.update(kw)
    return SimpleNamespace(**base)


_CTX = {"global": {}, "interface": {}}


def _stub_http_outbound(monkeypatch, seen=None) -> None:
    """把 run_http_request 的三个出站点全部打桩：绝不发真网络。"""
    if seen is None:
        seen = []
    monkeypatch.setattr(step_runner, "_safe_url",
                        lambda u: seen.append(u) or True)

    async def _plan(op, session):
        return HttpBodyPlan()

    monkeypatch.setattr(step_runner, "build_http_body_plan", _plan)
    monkeypatch.setattr(step_runner, "_http_request_sync",
                        lambda *a, **k: {"status": 200, "headers": {}, "body": ""})
    return seen


# ---------------------------------------------------------------------------
# 1) render_http_op：字段渲染
# ---------------------------------------------------------------------------

def test_url_is_rendered():
    op = _op(http_url="https://93.184.216.34/${vars.global.path}")
    out = step_runner.render_http_op(
        op, {"global": {"path": "a/b"}, "interface": {}})
    assert out.http_url == "https://93.184.216.34/a/b"
    # 不动原 op（ORM 行不可被渲染副作用污染）
    assert op.http_url == "https://93.184.216.34/${vars.global.path}"


def test_json_body_renders_leaves_only():
    op = _op(http_body='{"a":"${vars.global.v}","b":1}')
    out = step_runner.render_http_op(
        op, {"global": {"v": 'x"y'}, "interface": {}})
    assert json.loads(out.http_body) == {"a": 'x"y', "b": 1}


def test_plain_text_body_whole_render():
    """非 JSON 文本整段渲染。"""
    op = _op(http_body="token=${vars.global.v}&x=1")
    out = step_runner.render_http_op(op, {"global": {"v": "T T"}, "interface": {}})
    assert out.http_body == "token=T T&x=1"


def test_body_undefined_ref_is_400():
    op = _op(http_body="hello ${vars.global.nope}")
    with pytest.raises(AppError) as ei:
        step_runner.render_http_op(op, dict(_CTX))
    assert ei.value.key == "errors.varRefs.undefined"


def test_header_value_with_crlf_rejected():
    """渲染值带 CR/LF → 400 httpHeaderInjection（不等 httpx 拒）。"""
    op = _op(http_headers={"X": "${vars.global.bad}"})
    with pytest.raises(AppError) as ei:
        step_runner.render_http_op(
            op, {"global": {"bad": "a\r\nb"}, "interface": {}})
    assert ei.value.key == "errors.step.httpHeaderInjection"


def test_header_value_with_nul_rejected():
    op = _op(http_headers={"X": "${vars.global.bad}"})
    with pytest.raises(AppError) as ei:
        step_runner.render_http_op(op, {"global": {"bad": "a\x00b"}, "interface": {}})
    assert ei.value.key == "errors.step.httpHeaderInjection"


def test_header_value_tab_allowed():
    """TAB 是唯一放行的 C0 控制字符（与 mock 响应头闸门同口径）。"""
    op = _op(http_headers={"X": "${vars.global.v}"})
    out = step_runner.render_http_op(op, {"global": {"v": "a\tb"}, "interface": {}})
    assert out.http_headers == {"X": "a\tb"}


def test_header_name_not_rendered():
    """头名永不渲染（渲染层只碰值）。"""
    op = _op(http_headers={"X-${vars.global.n}": "${vars.global.v}"})
    out = step_runner.render_http_op(
        op, {"global": {"n": "A", "v": "1"}, "interface": {}})
    assert list(out.http_headers) == ["X-${vars.global.n}"]
    assert out.http_headers["X-${vars.global.n}"] == "1"


def test_url_escape_renders_to_literal():
    """$${...} 转义：丢一个 $，其余原样（与引擎同口径）。"""
    op = _op(http_url="https://93.184.216.34/$${vars.global.path}")
    out = step_runner.render_http_op(op, dict(_CTX))
    assert out.http_url == "https://93.184.216.34/${vars.global.path}"


def test_none_value_stringifies_as_null():
    """None 是已定义标量，字符串化为 null（与 Task 1-5 语义一致）。"""
    op = _op(http_url="https://93.184.216.34/${vars.global.v}")
    out = step_runner.render_http_op(op, {"global": {"v": None}, "interface": {}})
    assert out.http_url == "https://93.184.216.34/null"


def test_draft_op_without_project_id_renders():
    """run_operation_fields 草稿没有 project_id：getattr 兜底，不炸。"""
    op = SimpleNamespace(
        name="d", op_type="http_request", http_method="POST",
        http_url="https://93.184.216.34/${vars.global.v}",
        http_headers=None, http_body=None, http_body_format=None,
        http_raw_type=None, http_urlencoded=None, http_form_data=None,
        timeout_ms=1000)
    out = step_runner.render_http_op(op, {"global": {"v": "x"}, "interface": {}})
    assert out.http_url == "https://93.184.216.34/x"
    assert out.project_id is None


def test_form_file_row_byte_identical():
    """文件行（含引用的 value）逐字节不动 —— 渲染层不碰文件行。"""
    row = {"key": "f", "value": "${vars.global.v}", "type": "file",
           "asset_id": 3, "enabled": True}
    op = _op(http_body_format="form_data", http_form_data=[row])
    out = step_runner.render_http_op(op, {"global": {"v": "x"}, "interface": {}})
    assert out.http_form_data[0] == row


def test_disabled_row_untouched():
    row = {"key": "a", "value": "${vars.global.v}", "enabled": False}
    op = _op(http_body_format="urlencoded", http_urlencoded=[row])
    out = step_runner.render_http_op(op, {"global": {"v": "x"}, "interface": {}})
    assert out.http_urlencoded[0]["value"] == "${vars.global.v}"


def test_urlencoded_row_value_rendered():
    op = _op(http_body_format="urlencoded",
             http_urlencoded=[{"key": "a", "value": "${vars.global.v}",
                               "enabled": True}])
    out = step_runner.render_http_op(op, {"global": {"v": "1 2"}, "interface": {}})
    assert out.http_urlencoded[0]["value"] == "1 2"
    assert out.http_urlencoded[0]["key"] == "a"


# ---------------------------------------------------------------------------
# 2) run_http_request：顺序与拒绝
# ---------------------------------------------------------------------------

async def test_run_http_request_ssrf_sees_rendered_url(monkeypatch):
    seen = _stub_http_outbound(monkeypatch, [])
    op = _op(http_url="https://93.184.216.34/${vars.global.path}")
    out = await step_runner.run_http_request(
        op, vars_ctx={"global": {"path": "a/b"}, "interface": {}})
    assert seen == ["https://93.184.216.34/a/b"]
    assert out["status"] == 200


async def test_run_http_request_without_ctx_rejects_template(monkeypatch):
    """vars_ctx 缺失 + 含引用 → 400 undefined，且发生在 SSRF 闸之前
    （渲染先行）：字面量模板与私网 URL 都轮不到出站。"""
    seen = _stub_http_outbound(monkeypatch, [])
    op = _op(http_url="https://93.184.216.34/${vars.global.p}")
    with pytest.raises(AppError) as ei:
        await step_runner.run_http_request(op)
    assert ei.value.key == "errors.varRefs.undefined"
    assert seen == []


async def test_run_http_request_no_refs_passthrough(monkeypatch):
    """无引用的存量操作：行为不变（URL 原样过 SSRF 闸）。"""
    seen = _stub_http_outbound(monkeypatch, [])
    op = _op(http_url="https://93.184.216.34/x", http_headers={"A": "b"})
    out = await step_runner.run_http_request(op)
    assert seen == ["https://93.184.216.34/x"]
    assert out["status"] == 200


async def test_http_interface_ref_without_api_rejected():
    """api_id 缺失 + interface 引用 → 400 interfaceNeedsApi（可操作文案，
    先于渲染与 SSRF 闸）。"""
    op = _op(http_url="https://93.184.216.34/${vars.interface.tok}")
    with pytest.raises(AppError) as ei:
        await step_runner.run_http_request(op, vars_ctx=dict(_CTX))
    assert ei.value.key == "errors.varRefs.interfaceNeedsApi"
    assert ei.value.params == {"p1": "${vars.interface.tok}"}


async def test_http_interface_ref_with_api_id_renders(monkeypatch):
    seen = _stub_http_outbound(monkeypatch, [])
    op = _op(http_url="https://93.184.216.34/${vars.interface.tok}")
    out = await step_runner.run_http_request(
        op, vars_ctx={"global": {}, "interface": {"tok": "T"}}, api_id=7)
    assert seen == ["https://93.184.216.34/T"]
    assert out["status"] == 200


async def test_http_interface_ref_in_body_without_api_rejected():
    """interface 引用不只在 URL：body 里的引用同样触发检查。"""
    op = _op(http_body='{"tok": "${vars.interface.tok}"}')
    with pytest.raises(AppError) as ei:
        await step_runner.run_http_request(op, vars_ctx=dict(_CTX))
    assert ei.value.key == "errors.varRefs.interfaceNeedsApi"


# ---------------------------------------------------------------------------
# 3) execute_steps_detailed：vars_ctx 累积与透传
# ---------------------------------------------------------------------------

def _db_step(name: str, rules: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, op_type="db_query", sql_text="SELECT 1",
                           http_url=None, capture_rules=rules or [])


async def test_step_capture_visible_to_next_step(monkeypatch):
    """第一步捕获 uid → 合进 ctx["interface"]；第二步（含 HTTP 步）可见；
    api_id 原样透传 execute_operation。"""
    seen: list[tuple[dict, int | None]] = []

    async def _exec(op, ds, binds=None, *, timeout_ms=None, session=None, **kw):
        seen.append((kw.get("vars_ctx"), kw.get("api_id")))
        return {"uid": 7} if op.name == "s1" else {"other": 1}

    monkeypatch.setattr(step_runner, "execute_operation", _exec)
    op1 = _db_step("s1", [{"var": "uid", "path": "$.uid"}])
    op2 = _db_step("s2")
    ctx = {"global": {}, "interface": {}}
    await step_runner.execute_steps_detailed(
        [(op1, None), (op2, None)], [{"op_id": 1}, {"op_id": 2}],
        vars_ctx=ctx, api_id=9)
    assert seen[0] == (ctx, 9)
    assert seen[1][0]["interface"]["uid"] == 7


async def test_step_global_write_updates_ctx_global(monkeypatch):
    async def _exec(op, ds, binds=None, *, timeout_ms=None, session=None, **kw):
        return {"tk": "v"}

    monkeypatch.setattr(step_runner, "execute_operation", _exec)
    op = _db_step("s", [{"var": "tk", "path": "$.tk", "scope": "global"}])
    ctx = {"global": {"tk": "old"}, "interface": {}}
    await step_runner.execute_steps_detailed(
        [(op, None)], [{"op_id": 1}], vars_ctx=ctx)
    assert ctx["global"]["tk"] == "v"


async def test_global_datetime_capture_is_localized_in_ctx(monkeypatch):
    """P2-3 同类残留：global 桶的 datetime 合入 ctx 前必须本地化。

    否则步骤 N+1 的 ${vars.global.t} 渲染出 UTC 文本，而同请求模板
    渲染/落库走 to_local_text，二者相差一个时区（UTC+8 少 8 小时）。
    落库桶 project_writes 仍保留原 datetime，序列化由写回侧同口径处理。
    """
    from datetime import datetime, timezone

    from app.utils.datetimes import to_local_text

    dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    async def _exec(op, ds, binds=None, *, timeout_ms=None, session=None, **kw):
        return {"t": dt}

    monkeypatch.setattr(step_runner, "execute_operation", _exec)
    op = _db_step("s", [{"var": "t", "path": "$.t", "scope": "global"}])
    ctx = {"global": {}, "interface": {}}
    _bank, writes, _details = await step_runner.execute_steps_detailed(
        [(op, None)], [{"op_id": 1}], vars_ctx=ctx)
    assert ctx["global"]["t"] == to_local_text(dt)
    assert isinstance(ctx["global"]["t"], str)
    assert writes["t"]["value"] is dt


async def test_optional_fallback_merges_into_ctx_interface(monkeypatch):
    async def _boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kw):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    monkeypatch.setattr(step_runner, "execute_operation", _boom)
    op = _db_step("s")
    ctx = {"global": {}, "interface": {}}
    bank, _writes, details = await step_runner.execute_steps_detailed(
        [(op, None)],
        [{"op_id": 1, "required": False, "fallback": {"fb": "F"}}],
        vars_ctx=ctx)
    assert bank == {"fb": "F"}
    assert ctx["interface"]["fb"] == "F"
    assert details[0]["status"] == "skipped"


async def test_details_keep_template_url(monkeypatch):
    """步骤明细记**模板** URL（脱敏口径），不记渲染值。"""
    _stub_http_outbound(monkeypatch)
    op = _op(http_url="https://93.184.216.34/${vars.global.p}", capture_rules=[])
    details: list = []
    await step_runner.execute_steps_detailed(
        [(op, None)], [{"op_id": 1}],
        vars_ctx={"global": {"p": "pp"}, "interface": {}}, details=details)
    assert details[0]["url"] == "https://93.184.216.34/${vars.global.p}"


async def test_http_step_renders_within_detailed(monkeypatch):
    """execute_steps_detailed 里的 HTTP 步也走渲染（ctx 生效）。"""
    seen = _stub_http_outbound(monkeypatch, [])
    op = _op(name="h", http_url="https://93.184.216.34/${vars.global.p}",
             capture_rules=[])
    await step_runner.execute_steps_detailed(
        [(op, None)], [{"op_id": 1}],
        vars_ctx={"global": {"p": "pp"}, "interface": {}}, api_id=5)
    assert seen == ["https://93.184.216.34/pp"]


# ---------------------------------------------------------------------------
# 4) mock wrapper：ctx 与 api_id 透传
# ---------------------------------------------------------------------------

async def test_mock_wrapper_threads_vars_ctx_and_api_id(monkeypatch):
    from app.routers import mock as mock_mod

    seen: dict = {}

    async def _exec(ops, steps, binds=None, **kw):
        seen.update(kw)
        return {}, {}, []

    monkeypatch.setattr(mock_mod, "execute_steps_detailed", _exec)

    class _S:
        async def get(self, model, _id):
            return SimpleNamespace(id=_id, code="p")

    ctx = {"global": {}, "interface": {}}
    await mock_mod._resolve_and_run_steps(
        _S(), 1, [], binds=None, vars_ctx=ctx, api_id=42)
    assert seen["vars_ctx"] is ctx
    assert seen["api_id"] == 42


import json  # noqa: E402  （放在文件尾避免顶部噪音；pytest 无所谓）


# ---------------------------------------------------------------------------
# 5) i18n：新键的双语可解析由 tests/test_error_keys.py 守卫；这里钉 key/params
# ---------------------------------------------------------------------------

def test_http_header_injection_error_shape():
    """httpHeaderInjection 的 key 与 params 形状（p1=头名）。"""
    op = _op(http_headers={"X-Bad": "${vars.global.bad}"})
    with pytest.raises(AppError) as ei:
        step_runner.render_http_op(
            op, {"global": {"bad": "a\r\nb"}, "interface": {}})
    assert ei.value.key == "errors.step.httpHeaderInjection"
    assert ei.value.params == {"p1": "X-Bad"}


# ---------------------------------------------------------------------------
# 6) 审计 round 1 修复（P1-1 / P2-1 / P2-2 / P2-3 / P2-4）
# ---------------------------------------------------------------------------

def test_escape_only_body_renders_escape():
    """P2-4（再裁决）：escape-only body 走 render_refs 的 escape 语义
    （丢一个 $），与 URL/header/行四面一致。"""
    op = _op(http_body='{"a":"$${vars.global.x}"}')
    out = step_runner.render_http_op(op, dict(_CTX))
    assert out.http_body == '{"a":"${vars.global.x}"}'


def test_escape_only_url_renders_escape():
    """P2-4（再裁决）：escape-only URL 同样丢一个 $（转义是显式请求，
    既有 test_url_escape_renders_to_literal 的语义，四面统一）。"""
    op = _op(http_url="https://93.184.216.34/$${vars.global.a}")
    out = step_runner.render_http_op(op, dict(_CTX))
    assert out.http_url == "https://93.184.216.34/${vars.global.a}"


def test_no_span_body_is_byte_identical():
    """完全无 span 的 body 仍逐字节原样（序列化形态不重建）。"""
    op = _op(http_body='{"a": 1, "b": "x y"}')
    out = step_runner.render_http_op(op, dict(_CTX))
    assert out.http_body == '{"a": 1, "b": "x y"}'



def test_escape_plus_real_ref_renders_escape():
    """真引用 + escape 混合：真引用渲染、escape 丢 $（render_refs 语义）。"""
    op = _op(http_url="https://93.184.216.34/${vars.global.v}-$${lit}")
    out = step_runner.render_http_op(
        op, {"global": {"v": "X"}, "interface": {}})
    assert out.http_url == "https://93.184.216.34/X-${lit}"


def test_non_dict_headers_rejected_like_legacy():
    """P2-1：非 dict headers 在渲染路径与 legacy 同判（400 而非静默丢头）。"""
    op = _op(http_headers=["X: y"])
    with pytest.raises(AppError) as ei:
        step_runner.render_http_op(op, dict(_CTX))
    assert ei.value.key == "errors.step.httpHeadersNotObject"


def test_non_str_url_does_not_typeerror():
    """P2-2：非 str http_url 在渲染路径 TypeError→500（legacy 是 400）。

    render_http_op 对 URL 先 str() 收敛；非 str 值最终交给 _safe_url 的 400
    （run_http_request 层）。这里只钉渲染层不炸。
    """
    op = _op(http_url=123)
    out = step_runner.render_http_op(op, dict(_CTX))
    assert out.http_url == "123"


async def test_non_str_url_rejected_by_legacy_gate(monkeypatch):
    """P2-2 全链：非 str URL 经 str 收敛后仍被 _safe_url 拒（400 不变）。"""
    monkeypatch.setattr(step_runner, "build_http_body_plan",
                        lambda op, session: HttpBodyPlan())
    op = _op(http_url=123)
    with pytest.raises(AppError) as ei:
        await step_runner.run_http_request(op, vars_ctx=dict(_CTX))
    assert ei.value.key == "errors.step.httpUrlInvalid"


async def test_datetime_capture_renders_local_text(monkeypatch):
    """P2-3：datetime 捕获在步骤间渲染为本机时区文本（同请求单口径）。"""
    from datetime import datetime
    from app.utils.datetimes import to_local_text

    seen: list[str] = []

    async def _exec(op, ds, binds=None, *, timeout_ms=None, session=None, **kw):
        if op.name == "s1":
            return {"t": datetime(2026, 11, 13, 8, 30, 0)}
        seen.append(str(kw.get("vars_ctx", {}).get("interface", {}).get("t")))
        return {}

    monkeypatch.setattr(step_runner, "execute_operation", _exec)
    op1 = _db_step("s1", [{"var": "t", "path": "$.t"}])
    op2 = _db_step("s2")
    await step_runner.execute_steps_detailed(
        [(op1, None), (op2, None)], [{"op_id": 1}, {"op_id": 2}],
        vars_ctx={"global": {}, "interface": {}})
    assert seen == [to_local_text(datetime(2026, 11, 13, 8, 30, 0))]


async def test_optional_fallback_datetime_localized(monkeypatch):
    """P2-3 fallback 面：fallback 里的 datetime 同样本地化后进 ctx。"""
    from datetime import datetime
    from app.utils.datetimes import to_local_text

    async def _boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kw):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    monkeypatch.setattr(step_runner, "execute_operation", _boom)
    op = _db_step("s")
    ctx: dict = {"global": {}, "interface": {}}
    await step_runner.execute_steps_detailed(
        [(op, None)],
        [{"op_id": 1, "required": False,
          "fallback": {"t": datetime(2026, 11, 13, 8, 30, 0)}}],
        vars_ctx=ctx)
    assert ctx["interface"]["t"] == to_local_text(datetime(2026, 11, 13, 8, 30, 0))
