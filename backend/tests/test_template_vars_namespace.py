"""${vars.bank.*} / ${vars.project.*} 命名空间与"变量未定义"文案回归。

背景（用户 2026-09-30 报）：接口编辑器「响应 → 实时预览」里，模板写
``${vars.bank.latest_user_id}`` 直接报错，报文是 CPython 原文
``变量未定义：'dict object' has no attribute 'bank'``。``vars.project`` 同样。

两个缺陷：
1. ``build_default_context`` 里 ``ns["vars"] = dict(vars or {})`` 只是把传进来的
   原样包一层，**不保证** bank / project 两个子键存在。三个调用方里只有
   ``routers/mock.py`` 显式初始化了，``routers/template_tools.py``（实时预览走这条）
   与 ``services/ai_assist.py`` 都不保证 —— 用户踩的就是第二条。
2. ``sandbox.py`` / ``engine.py`` 把 ``e.message`` 直接插值进中文前缀，
   那是 jinja2 从 CPython AttributeError 抄来的英文原文，违反 AGENTS.md
   "错误文案 vendor-neutral、不得出现英文引擎原文"。

本文件对两处都做了反向断言（不只看文案"好看"，而是显式禁止英文原文回流）。
"""

from __future__ import annotations

import pytest

from app.template import TemplateRenderError, render_text
from app.template.context import build_default_context
from app.template.errors import friendly_undefined_error
from app.template.sandbox import eval_expression


# 任何一条"变量未定义"文案里都不许出现的英文引擎原文 / 内部标识
_FORBIDDEN = (
    "has no attribute",
    "dict object",
    "no attribute",
    "UndefinedError",
    "jinja2",
    "StrictUndefined",
    "AttributeError",
    "'_RequestNs",
    "app.template",
)


def _assert_clean(msg: str) -> None:
    """文案必须是纯中文：既不许英文引擎原文，也不许服务端内部标识。"""
    for bad in _FORBIDDEN:
        assert bad not in msg, f"英文引擎原文/内部标识泄漏进了文案：{bad!r} -> {msg!r}"
    assert msg.startswith("变量未定义："), f"文案前缀丢了：{msg!r}"
    assert not msg.rstrip().endswith("："), f"文案把名字漏空了：{msg!r}"


def _err_message(expr: str, **ctx_kwargs) -> str:
    """跑一次求值，返回 TemplateRenderError 的文案。"""
    ctx = build_default_context(**ctx_kwargs)
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression(expr, ctx)
    assert ei.value.code == "undefined_variable", ei.value.code
    return ei.value.message


# ---------------------------------------------------------------------------
# 缺陷 1：命名空间保证存在
# ---------------------------------------------------------------------------

def test_vars_namespace_always_has_bank_and_project_when_vars_none():
    """vars 完全不传（template_tools 实时预览就是这条）：两个子命名空间都在。"""
    ns = build_default_context(vars=None)["vars"]
    assert "bank" in ns and "project" in ns
    assert ns["bank"] == {}
    assert ns["project"] == {}


def test_vars_namespace_fills_missing_side_only():
    """只传了 bank：bank 保留原值，project 兜底成空 dict（不覆盖已有值）。"""
    ns = build_default_context(vars={"bank": {"token": "abc"}})["vars"]
    assert ns["bank"] == {"token": "abc"}
    assert ns["project"] == {}


def test_vars_namespace_preserves_third_level_keys():
    """第三层键**保留**：调用方（AI 模板校验传 sample_vars）已有的自定义命名空间
    不能静默消失；且 ${vars.别的} 这条写法行为不变。"""
    ns = build_default_context(
        vars={"bank": {"b1": 1}, "自定义": {"x": 9}}
    )["vars"]
    assert ns["bank"] == {"b1": 1}
    assert ns["project"] == {}
    assert ns["自定义"] == {"x": 9}
    # 且确实能取到值
    ctx = build_default_context(vars={"自定义": {"x": 9}})
    assert eval_expression("vars.自定义.x", ctx) == 9


def test_vars_namespace_does_not_mutate_caller_dict():
    """必须是拷贝：引擎内部补键不许改到调用方的 dict 上（mock.py 复用同一份）。"""
    original = {"bank": {"t": 1}}
    ns = build_default_context(vars=original)["vars"]
    assert "project" in ns
    assert "project" not in original, "污染了调用方的 dict"


def test_vars_namespace_tolerates_dirty_subdict():
    """脏数据：bank 传了字符串/None 时降级成 {}，不能炸 500 或英文原文。"""
    for dirty in ("不是字典", None, 42, ["a"]):
        ns = build_default_context(vars={"bank": dirty, "project": dirty})["vars"]
        assert ns["bank"] == {}
        assert ns["project"] == {}


def test_vars_namespace_tolerates_non_dict_vars_itself():
    """vars 本身是脏值（手改库 / 调用方传非 dict）时不能抛 ValueError。

    实测踩过：dict("nope") 抛 "dictionary update sequence element #0 has
    length 1; 2 is required"，实时预览会直接 500。
    """
    for junk in ("nope", [1, 2], 42, 0, ()):
        ns = build_default_context(vars=junk)["vars"]  # type: ignore[arg-type]
        assert ns["bank"] == {}
        assert ns["project"] == {}


def test_classifier_does_not_trigger_property_side_effects():
    """分类器只是"找错"，绝不能执行 ctx 里的 property getter。

    普通 getattr / dir 都会触发 property —— 诊断路径上跑用户代码的副作用
    不可接受。这里用 inspect.getattr_static 静态回溯。
    """
    triggered: list[int] = []

    class Trap:
        @property
        def trap(self) -> int:
            triggered.append(1)
            return 1

    ctx = {"vars": {"bank": Trap(), "project": {}}}
    friendly_undefined_error("vars.bank.missing", ctx)
    friendly_undefined_error("vars.bank.trap", ctx)
    assert not triggered, f"分类器触发了 property 副作用：{triggered}"


def test_classifier_survives_malformed_objects():
    """畸形对象（__dir__ 抛异常等）不许把诊断路径带崩。"""
    class NoDir:
        def __dir__(self):
            raise RuntimeError("boom")

    for obj in (NoDir(), object(), {1: 2}, {None: 3}, {"a": None}):
        msg = friendly_undefined_error("vars.bank.missing",
                                       {"vars": {"bank": obj, "project": {}}})
        _assert_clean(msg)


def test_classifier_handles_weird_variable_names():
    """变量名是保留字 / 特殊字符 / 超长时，诊断不许崩也不许漏英文原文。"""
    ctx = build_default_context(vars={"bank": {"ok": 1}})
    for name in ("key", "value", "class", "select", "中文名", "a-b", "x" * 200):
        with pytest.raises(TemplateRenderError) as ei:
            eval_expression(f"vars.bank['{name}']", ctx)
        _assert_clean(ei.value.message)


# ---------------------------------------------------------------------------
# 真实调用语义：命名空间存在 ≠ 命名空间总是空的
# ---------------------------------------------------------------------------

def test_bank_value_still_resolves_when_present():
    """前置步骤捕获到变量后，${vars.bank.x} 必须照常取到值。"""
    ctx = build_default_context(vars={"bank": {"latest_user_id": "u-42"}})
    assert eval_expression("vars.bank.latest_user_id", ctx) == "u-42"
    assert render_text("uid=${vars.bank.latest_user_id}", ctx) == "uid=u-42"


def test_project_value_still_resolves_when_present():
    """项目手动变量路径同样不能被修坏。"""
    ctx = build_default_context(
        vars={"project": {"base_url": "https://staging.example.com"}}
    )
    assert eval_expression("vars.project.base_url", ctx) == "https://staging.example.com"


def test_bank_capture_then_project_writeback_both_visible():
    """mock.py 的真实形状：前置捕获写 bank，同请求写回 project，两者共存。"""
    ctx = build_default_context(
        vars={
            "bank": {"captured": "v1"},
            "project": {"written": "v2"},
        }
    )
    assert eval_expression("vars.bank.captured", ctx) == "v1"
    assert eval_expression("vars.project.written", ctx) == "v2"
    ns = ctx["vars"]
    assert set(ns) >= {"bank", "project"}


# ---------------------------------------------------------------------------
# 缺陷 2：文案 —— 纯中文、点名变量、区分两种归因
# ---------------------------------------------------------------------------

def test_message_names_missing_variable_no_english():
    """核心回归：实时预览（不传 vars）下 ${vars.bank.x} 的文案。"""
    msg = _err_message("vars.bank.latest_user_id")
    _assert_clean(msg)
    # 点名到具体变量
    assert "vars.bank.latest_user_id" in msg
    # 归因：命名空间为空 → 引导用户去「试一试 → 测试发送」
    assert "实时预览" in msg and "试一试" in msg
    # 不得说"拼错了"——命名空间根本没建，不是拼写问题
    assert "拼错" not in msg


def test_message_for_project_namespace_also_clean():
    """用户点名的第二条：${vars.project.x} 同样走通、同样纯中文。"""
    msg = _err_message("vars.project.base_url")
    _assert_clean(msg)
    assert "vars.project.base_url" in msg
    assert "试一试" in msg


def test_message_for_filled_namespace_missing_key_suggests_typo():
    """命名空间有值但没这个键 → 归因换成"拼错 / 捕获没命中"，不再说实时预览。"""
    ctx = build_default_context(vars={"bank": {"other": 1}})
    assert ctx["vars"]["bank"], "前提：命名空间必须非空，否则本测试无意义"
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars.bank.latest_user_id", ctx)
    msg = ei.value.message
    _assert_clean(msg)
    assert "拼错" in msg or "捕获规则" in msg
    assert "实时预览不会真的执行前置步骤" not in msg, "归因给错了场景"


def test_message_for_empty_subdict_namespace_uses_preview_hint():
    """bank 存在但是空 dict：仍是"还没捕获到"而非"拼错"。"""
    ctx = build_default_context(vars={"bank": {}, "project": {}})
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars.bank.x", ctx)
    msg = ei.value.message
    _assert_clean(msg)
    assert "试一试" in msg
    assert "拼错" not in msg


def test_message_for_non_vars_root_stays_clean():
    """非 vars 的根（request.* 等）未定义时也不许漏英文原文。"""
    msg = _err_message("request.nope.deeper")
    _assert_clean(msg)
    assert "request.nope.deeper" in msg


def test_message_for_bare_undefined_identifier_is_clean():
    """整条表达式认不出变量链时走通用兜底，仍须纯中文。"""
    msg = _err_message("some_function_call()")
    _assert_clean(msg)


def test_message_truncates_absurd_expression():
    """超长表达式不许整页倾倒。"""
    msg = _err_message("vars.bank." + "x" * 400)
    _assert_clean(msg)
    assert len(msg) < 400, f"文案过长：{len(msg)}"


# ---------------------------------------------------------------------------
# 分类器本身：结构化，不靠英文原文
# ---------------------------------------------------------------------------

def test_classifier_uses_expr_and_ctx_not_error_text():
    """friendly_undefined_error 不接 e、不读 e.message —— 分类纯靠 (expr, ctx)。

    同一个表达式，ctx 变了归因就变，证明判据来自上下文而非错误字符串。
    """
    empty = build_default_context(vars=None)["vars"]
    filled = build_default_context(vars={"bank": {"a": 1}})["vars"]
    m_empty = friendly_undefined_error("vars.bank.missing", {"vars": empty})
    m_filled = friendly_undefined_error("vars.bank.missing", {"vars": filled})
    assert m_empty != m_filled
    assert "试一试" in m_empty
    assert "拼错" in m_filled or "捕获规则" in m_filled


def test_classifier_handles_none_and_junk_ctx():
    """ctx 传 None / 非 dict 也不能抛（防御：调用方可能给脏值）。"""
    for junk in (None, "not-a-dict", 42, []):
        msg = friendly_undefined_error("vars.bank.x", junk)  # type: ignore[arg-type]
        _assert_clean(msg)


def test_classifier_handles_bracket_notation():
    """vars['bank']['x'] 这种下标写法也要能点名。"""
    ctx = build_default_context(vars={"bank": {"x": "v"}})
    assert eval_expression("vars['bank']['x']", ctx) == "v"
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars['bank']['nope']", ctx)
    _assert_clean(ei.value.message)


def test_sandbox_underscore_attr_still_security_error_not_undefined():
    """下划线属性仍归 SecurityError —— 不能被新分类器误报成"变量未定义"。"""
    ctx = build_default_context(vars={"bank": {"a": 1}})
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars.bank.__class__", ctx)
    assert ei.value.code == "sandbox_violation", ei.value.code
    assert "has no attribute" not in ei.value.message


# ---------------------------------------------------------------------------
# render_text 路径（engine.py:193 那一处也要用新文案）
# ---------------------------------------------------------------------------

def test_render_text_uses_friendly_message():
    """render_text 的 _to_string 分支（engine.py）同样不许插值英文原文。"""
    ctx = build_default_context(vars=None)
    with pytest.raises(TemplateRenderError) as ei:
        render_text("uid=${vars.bank.latest_user_id}", ctx)
    assert ei.value.code == "undefined_variable"
    _assert_clean(ei.value.message)
    assert "vars.bank.latest_user_id" in ei.value.message


# ---------------------------------------------------------------------------
# vars.global 迁移（2026-10-12）：规范名落地，vars.project 退为别名
#
# 背景：前端 BankOpDialog.vue 早就教用户写 ${vars.global.变量名}（含「全局」
# 复选框），后端却只认 vars.project —— UI 教的写法引擎不求值。本组用例钉住
# 「global 与 project 同源同值」，且旧名不许因迁移消失。
# ---------------------------------------------------------------------------

async def test_vars_namespace_always_has_global_when_vars_none():
    """vars=None 时 global 也必须存在（与 bank/project 同理）。

    否则 ${vars.global.x} 会在空 dict 上取属性那一步炸出 CPython 原文
    "'dict object' has no attribute 'global'"，与 bank/project 曾有的缺陷同源。
    """
    ns = build_default_context(vars=None)
    assert "global" in ns["vars"], f"global 子字典缺失：{sorted(ns['vars'])}"
    assert ns["vars"]["global"] == {}


async def test_global_and_project_resolve_to_the_same_value():
    """规范名与 deprecated 别名必须同值——迁移不能让旧模板静默改变行为。"""
    ns = build_default_context(vars={"project": {"env_name": "staging"}})
    assert ns["vars"]["global"]["env_name"] == "staging"
    assert ns["vars"]["project"]["env_name"] == "staging"


def test_global_and_project_render_identically_through_engine():
    """同值不能只停在 dict 层面：真实求值路径上两个名字的输出必须逐字相同。"""
    ctx = build_default_context(vars={"project": {"env_name": "staging"}})
    assert render_text('{"env": "${vars.global.env_name}"}', ctx) == '{"env": "staging"}'
    assert render_text('{"env": "${vars.project.env_name}"}', ctx) == '{"env": "staging"}'
    assert eval_expression("vars.global.env_name", ctx) == "staging"


def test_global_sees_writeback_after_reload():
    """写回后重载：global 不能停留在旧 dict。

    这是「别名逐点同步赋」的回归守卫。若实现图省事只赋一次同一对象，
    重载后 vars.global 会看不到新写回的变量，而 vars.project 看得到——
    用户按 UI 教的 ${vars.global.x} 写法取不到值。
    """
    from app.routers.mock import _set_global_vars

    # 直接模拟 mock 链路：构造 ctx → 重载 → 再取
    vars_ctx: dict = {"bank": {}, "project": {}, "global": {}}
    _set_global_vars(vars_ctx, {"a": "1"})
    assert vars_ctx["global"]["a"] == "1"
    # 重载（对应 mock.py 写回后的两处重载）
    _set_global_vars(vars_ctx, {"a": "1", "b": "2"})
    assert vars_ctx["global"] == {"a": "1", "b": "2"}, (
        f"重载后 global 未同步：{vars_ctx['global']}"
    )


def test_mock_load_points_all_go_through_set_global_vars():
    """mock.py 每一处 _load_project_vars 都必须经 _set_global_vars 落到两个键上。

    结构性守卫（数调用点，不跑请求）：将来有人加第 4 处装载/重载却直接写
    ``vars_ctx["project"] = await _load_project_vars(...)``，global 就会停留在
    旧 dict —— 正是上面那条用例要防的漂移。
    """
    import inspect
    import re

    from app.routers import mock

    # 折叠空白再数：三处调用有的换行写（重载点实参长），按原文子串数会漏。
    flat = re.sub(r"\s+", " ", inspect.getsource(mock))
    loads = flat.count("await _load_project_vars(")
    # `_set_global_vars(` 的出现次数 = def 1 处 + 调用 N 处
    calls = flat.count("_set_global_vars(") - 1
    assert loads >= 3, f"装载点只剩 {loads} 处，迁移被回退了？"
    assert loads == calls, (
        f"{loads} 处 _load_project_vars 装载却只有 {calls} 处 _set_global_vars 调用，"
        "global 与 project 会漂移"
    )


def test_header_known_ns_includes_vars_global():
    """响应头自动识别白名单必须认 vars.global（与前端 varTokens 对账）。"""
    from app.routers.mock import _HEADER_KNOWN_NS

    assert "vars.global." in _HEADER_KNOWN_NS, _HEADER_KNOWN_NS
    assert "vars.project." in _HEADER_KNOWN_NS, "旧名不能因迁移被删"
