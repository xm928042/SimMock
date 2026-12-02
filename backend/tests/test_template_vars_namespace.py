"""${vars.global.*} 命名空间与"变量未定义"文案回归。

背景（用户 2026-09-30 报）：接口编辑器「响应 → 实时预览」里，模板写
``${vars.global.latest_user_id}`` 直接报错，报文是 CPython 原文
``变量未定义：'dict object' has no attribute 'global'``。

命名空间史（三次硬切，**都不留别名**）：
  2026-10-12 ``bank`` + ``project`` 合并进 ``global``（引擎只保证 global 一个键）；
  2026-10-13 ``project`` 删除、统一为 ``global``；
  2026-10-14 ``bank`` 改名 ``interface`` —— 活的分层是 ``vars.interface`` /
  ``vars.global``，两者是**两个层级、不是新旧关系**（接口级值不许污染项目级）。
原两处缺陷（命名空间不保证存在 + 英文原文回流）的修复仍有效，本文件对两处都做
反向断言。

两个旧名都报「变量未定义」并**各自指路到自己的新写法**（bank→interface、
project→global）：映射表是 ``errors._LEGACY_ROOTS_NEW``，两条分类分支
（命名空间整体缺失 / 链中断）都按它取值 —— 曾经两处各自硬编码一份
``project→global``，只把 ``bank`` 加进 ``_LEGACY_ROOTS`` 而不建表，就会把它
指错成 ``global``（三期 Task 12 收口）。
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
# 缺陷 1：命名空间保证存在（合并后只保证 global 一个）
# ---------------------------------------------------------------------------

def test_vars_namespace_always_has_global_when_vars_none():
    """vars 完全不传（template_tools 实时预览就是这条）：global 命名空间在。"""
    ns = build_default_context(vars=None)["vars"]
    assert "global" in ns
    assert ns["global"] == {}


def test_vars_namespace_preserves_global_and_downgrades_dirty():
    """global 传了就用原值；脏值降级成 {}（不覆盖已有、不炸 500）。"""
    kept = build_default_context(vars={"global": {"token": "abc"}})["vars"]
    assert kept["global"] == {"token": "abc"}
    for dirty in ("不是字典", None, 42, ["a"]):
        assert build_default_context(vars={"global": dirty})["vars"]["global"] == {}


def test_vars_namespace_preserves_third_level_keys():
    """第三层键（global 之外）**保留**：调用方（AI 校验传 sample_vars）的自定义
    命名空间不静默消失；且 ${vars.别的} 这条写法行为不变。"""
    ns = build_default_context(
        vars={"global": {"b1": 1}, "自定义": {"x": 9}}
    )["vars"]
    assert ns["global"] == {"b1": 1}
    assert ns["自定义"] == {"x": 9}
    ctx = build_default_context(vars={"自定义": {"x": 9}})
    assert eval_expression("vars.自定义.x", ctx) == 9


def test_vars_namespace_does_not_mutate_caller_dict():
    """必须是拷贝：引擎内部补 global 键不许改到调用方的 dict 上（mock.py 复用同一份）。"""
    original = {"自定义": {"t": 1}}  # 没传 global，引擎会补
    ns = build_default_context(vars=original)["vars"]
    assert "global" in ns
    assert "global" not in original, "污染了调用方的 dict"


def test_vars_namespace_tolerates_non_dict_vars_itself():
    """vars 本身是脏值（手改库 / 调用方传非 dict）时不能抛 ValueError。

    实测踩过：dict("nope") 抛 "dictionary update sequence element #0 has
    length 1; 2 is required"，实时预览会直接 500。
    """
    for junk in ("nope", [1, 2], 42, 0, ()):
        ns = build_default_context(vars=junk)["vars"]  # type: ignore[arg-type]
        assert ns["global"] == {}


# ---------------------------------------------------------------------------
# 分类器：不触发副作用、扛畸形对象 / 变量名
# ---------------------------------------------------------------------------

def test_classifier_does_not_trigger_property_side_effects():
    """分类器只是"找错"，绝不能执行 ctx 里的 property getter。"""
    triggered: list[int] = []

    class Trap:
        @property
        def trap(self) -> int:
            triggered.append(1)
            return 1

    ctx = {"vars": {"global": Trap()}}
    friendly_undefined_error("vars.global.missing", ctx)
    friendly_undefined_error("vars.global.trap", ctx)
    assert not triggered, f"分类器触发了 property 副作用：{triggered}"


def test_classifier_survives_malformed_objects():
    """畸形对象（__dir__ 抛异常等）不许把诊断路径带崩。"""
    class NoDir:
        def __dir__(self):
            raise RuntimeError("boom")

    for obj in (NoDir(), object(), {1: 2}, {None: 3}, {"a": None}):
        msg = friendly_undefined_error("vars.global.missing",
                                       {"vars": {"global": obj}})
        _assert_clean(msg)


def test_classifier_handles_weird_variable_names():
    """变量名是保留字 / 特殊字符 / 超长时，诊断不许崩也不许漏英文原文。"""
    ctx = build_default_context(vars={"global": {"ok": 1}})
    for name in ("key", "value", "class", "select", "中文名", "a-b", "x" * 200):
        with pytest.raises(TemplateRenderError) as ei:
            eval_expression(f"vars.global['{name}']", ctx)
        _assert_clean(ei.value.message)


# ---------------------------------------------------------------------------
# 真实调用语义：命名空间存在 ≠ 命名空间总是空的
# ---------------------------------------------------------------------------

def test_global_value_still_resolves_when_present():
    """合并后 ${vars.global.x} 必须照常取到值（不管来源是手动还是捕获）。"""
    ctx = build_default_context(
        vars={"global": {"latest_user_id": "u-42", "base_url": "https://x"}}
    )
    assert eval_expression("vars.global.latest_user_id", ctx) == "u-42"
    assert eval_expression("vars.global.base_url", ctx) == "https://x"
    assert render_text("uid=${vars.global.latest_user_id}", ctx) == "uid=u-42"


def test_global_multiple_values_coexist():
    """mock.py 的真实形状：捕获 + 写回的多个值合并进同一 global，共存可见。"""
    ctx = build_default_context(
        vars={"global": {"captured": "v1", "written": "v2"}}
    )
    assert eval_expression("vars.global.captured", ctx) == "v1"
    assert eval_expression("vars.global.written", ctx) == "v2"
    assert "global" in ctx["vars"]


# ---------------------------------------------------------------------------
# 缺陷 2：文案 —— 纯中文、点名变量、区分归因
# ---------------------------------------------------------------------------

def test_message_names_missing_variable_no_english():
    """核心回归：实时预览（不传 vars）下 ${vars.global.x} 的文案。"""
    msg = _err_message("vars.global.latest_user_id")
    _assert_clean(msg)
    # 点名到具体变量
    assert "vars.global.latest_user_id" in msg
    # 归因：命名空间为空 → 引导用户去「试一试 → 测试发送」
    assert "实时预览" in msg and "试一试" in msg
    # 不得说"拼错了"——命名空间根本没建，不是拼写问题
    assert "拼错" not in msg


def test_message_for_legacy_namespace_rejected():
    """硬切换：旧 ${vars.project.x} 不再是合法命名空间，报「已删除，统一为 global」。

    ⚠️ vars.bank **不在此列**（2026-10-14 它已改名 interface）：它走下面那条
    「已改名」文案，指路到 vars.interface。曾有「bank/project 都合并进 global」
    的改法，按 2026-10-13 的口径已否决。
    """
    msg = _err_message("vars.project.base_url")
    _assert_clean(msg)
    assert "project" in msg
    assert "vars.global" in msg
    assert "试一试" not in msg  # 旧命名空间不是"还没捕获"，药方是改写而非去试一试


def test_bank_namespace_is_gone_and_points_to_interface():
    """2026-10-14 改名：${vars.bank.x} 不再是受支持的命名空间。

    承重的是**指路**：只说「没有名为 x 的变量」会把人送去查拼写/捕获规则（错方向），
    而真正的问题是命名空间改名了 —— 文案必须点到 vars.interface。

    判别力自证（三期 Task 12 变异验证）：把 `_LEGACY_ROOTS_NEW["bank"]` 改成
    "global" → 本条红（文案指向一个错的命名空间）。
    """
    msg = _err_message("vars.bank.latest_user_id")
    _assert_clean(msg)
    assert "vars.bank" in msg
    assert "vars.interface" in msg, "必须指路到新命名空间（否则用户无从改写）"
    assert "vars.global" not in msg, "bank 是**改名**成 interface，不是合并进 global"
    assert "试一试" not in msg, "旧写法点「试一试」也修不好，药方是改写"


def test_legacy_hint_covers_chain_break_branch_for_both_names():
    """链中断（bad>1）那条分支也必须走同一张映射表 —— 它曾**另写死一份** project→global。

    触发条件：ctx 里真的存在一个同名子字典（调用方塞进来的自定义命名空间）。
    此时 `_first_bad_segment` 走到下标 3 才失败，命中的是 bad>1 那支，而不是
    「命名空间整体缺失」那支 —— 只改前一支的话，这里会指着 global 说「请改成
    vars.global.x」，把写 bank 的人送进另一个错命名空间。
    """
    for old, new in (("bank", "interface"), ("project", "global")):
        other = "global" if new == "interface" else "interface"
        msg = friendly_undefined_error(
            f"vars.{old}.a.c", {"vars": {old: {"a": {"b": 1}}}}
        )
        _assert_clean(msg)
        assert f"vars.{new}" in msg, f"{old} 的链中断分支没指路到 {new}：{msg}"
        assert f"vars.{other}" not in msg, f"{old} 的链中断分支指错了命名空间：{msg}"


def test_empty_interface_namespace_uses_preview_hint_not_typo():
    """空 interface 桶的归因必须落在「还没值」上：${vars.interface.typo} 说
    「命名空间里没有任何变量 / 去试一试」，**不是**「变量名拼错了」。

    这是 _VARS_ROOTS 漏改时最容易丢的那条归因：interface 不在集合里时，链会掉进
    最后一支的通用文案（"vars 里没有名为 x 的变量——可能拼错了"），把一个
    「还没有值」的问题伪装成「你写错了」。变异验证：_VARS_ROOTS 改回
    ("bank","global") → 本用例必红。

    ⚠️ 与三期 Task 12 的**普查键**互不冲突：本条 ctx 里没有普查（=真跑形态，
    引擎读的是全量），照旧判「空桶 → 去试一试」；只有预览侧带回"这个命名空间
    其实有行"时才换成「没这个名字」（见 test_namespace_census_*）。
    """
    msg = _err_message("vars.interface.typo")
    _assert_clean(msg)
    assert "vars.interface.typo" in msg
    assert "试一试" in msg
    assert "拼错" not in msg


def test_message_for_filled_namespace_missing_key_suggests_typo():
    """global 有值但没这个键 → 归因换成"拼错 / 捕获没命中"，不再说实时预览。"""
    ctx = build_default_context(vars={"global": {"other": 1}})
    assert ctx["vars"]["global"], "前提：命名空间必须非空，否则本测试无意义"
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars.global.latest_user_id", ctx)
    msg = ei.value.message
    _assert_clean(msg)
    assert "拼错" in msg or "捕获规则" in msg
    assert "实时预览不会真的执行前置步骤" not in msg, "归因给错了场景"


def test_message_for_empty_subdict_namespace_uses_preview_hint():
    """global 显式传空 dict：仍是"还没捕获到"而非"拼错"。"""
    ctx = build_default_context(vars={"global": {}})
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars.global.x", ctx)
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


# ---------------------------------------------------------------------------
# 预览侧的「命名空间普查」：空命名空间 vs 名字不存在，归因必须分开
# ---------------------------------------------------------------------------

def test_namespace_census_flips_empty_into_typo_for_the_message():
    """预览只按模板引用到的名字读表 → 拼错的名字让**非空**命名空间看起来是空的。

    真跑读的是全量，所以只有预览会撞上这个歧义。预览侧把「这个命名空间在变量表里
    到底有没有行」这一位带进 ctx（`errors._VARS_CENSUS_KEY`），归因据此落到
    「没这个名字」—— 否则预览会说「命名空间里没有任何变量，去点试一试」，
    而变量表里明明有 123 个，**试一试也变不出一个拼错的名字**（死循环指路）。

    判别力自证：删掉 `_namespace_state` 里读 census 那一支 → 本用例红。
    """
    from app.template.errors import _VARS_CENSUS_KEY

    base = {"vars": {"global": {}}}
    empty = friendly_undefined_error("vars.global.typo", dict(base))
    _assert_clean(empty)
    assert "试一试" in empty and "拼错" not in empty

    filled = friendly_undefined_error("vars.global.typo", {**base, _VARS_CENSUS_KEY: {"global": True}})
    _assert_clean(filled)
    assert "拼错" in filled or "捕获规则" in filled, filled
    assert "试一试" not in filled, filled

    # 普查说「这个命名空间一行都没有」时不许被它带偏（它只回答"有没有行"）
    still_empty = friendly_undefined_error(
        "vars.global.typo", {**base, _VARS_CENSUS_KEY: {"global": False}}
    )
    assert "试一试" in still_empty and "拼错" not in still_empty, still_empty


def test_namespace_census_key_is_unreachable_from_templates():
    """普查键是**内部通道**：名字里那个 `-` 是承重的 —— jinja 标识符不允许 `-`，
    所以模板引用不到它（`${vars-census}` 会被当成减法，报的是「变量未定义」）。
    换成下划线名（`_vars_census`）就变成"模板里能读出来的一个 ctx 键"了。
    """
    from app.template.errors import _VARS_CENSUS_KEY

    assert "-" in _VARS_CENSUS_KEY, "普查键必须不是合法 jinja 标识符"
    ctx = build_default_context()
    ctx[_VARS_CENSUS_KEY] = {"global": True}
    with pytest.raises(TemplateRenderError):
        render_text("${" + _VARS_CENSUS_KEY + "}", ctx)


def test_message_truncates_absurd_expression():
    """超长表达式不许整页倾倒。"""
    msg = _err_message("vars.global." + "x" * 400)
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
    filled = build_default_context(vars={"global": {"a": 1}})["vars"]
    m_empty = friendly_undefined_error("vars.global.missing", {"vars": empty})
    m_filled = friendly_undefined_error("vars.global.missing", {"vars": filled})
    assert m_empty != m_filled
    assert "试一试" in m_empty
    assert "拼错" in m_filled or "捕获规则" in m_filled


def test_classifier_handles_none_and_junk_ctx():
    """ctx 传 None / 非 dict 也不能抛（防御：调用方可能给脏值）。"""
    for junk in (None, "not-a-dict", 42, []):
        msg = friendly_undefined_error("vars.global.x", junk)  # type: ignore[arg-type]
        _assert_clean(msg)


def test_classifier_handles_bracket_notation():
    """vars['global']['x'] 这种下标写法也要能点名。"""
    ctx = build_default_context(vars={"global": {"x": "v"}})
    assert eval_expression("vars['global']['x']", ctx) == "v"
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars['global']['nope']", ctx)
    _assert_clean(ei.value.message)


def test_sandbox_underscore_attr_still_security_error_not_undefined():
    """下划线属性仍归 SecurityError —— 不能被新分类器误报成"变量未定义"。"""
    ctx = build_default_context(vars={"global": {"a": 1}})
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("vars.global.__class__", ctx)
    assert ei.value.code == "sandbox_violation", ei.value.code
    assert "has no attribute" not in ei.value.message


# ---------------------------------------------------------------------------
# render_text 路径（engine.py 那一处也要用新文案）
# ---------------------------------------------------------------------------

def test_render_text_uses_friendly_message():
    """render_text 的 _to_string 分支（engine.py）同样不许插值英文原文。"""
    ctx = build_default_context(vars=None)
    with pytest.raises(TemplateRenderError) as ei:
        render_text("uid=${vars.global.latest_user_id}", ctx)
    assert ei.value.code == "undefined_variable"
    _assert_clean(ei.value.message)
    assert "vars.global.latest_user_id" in ei.value.message


def test_captures_are_localized_not_merged():
    """请求期捕获只做 datetime 本地化，不并进 vars.global（两个层级）。

    _localize_captures 取代了已删除的 _merge_global_vars 的「本地化」那一半职责；
    「合并」那一半随分层恢复一并删除。
    """
    from app.routers.mock import _localize_captures

    out = _localize_captures({"a": 1})
    assert out == {"a": 1}
    # 不改调用方传入的 dict
    src = {"a": 1}
    _localize_captures(src)
    assert src == {"a": 1}
    # 空/None 不炸
    assert _localize_captures({}) == {}
    assert _localize_captures(None) == {}
