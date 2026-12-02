"""SQL 变量引用的掩码 / 绑定 / 保存期 lint（纯逻辑，``--noconftest`` 可跑）。

覆盖 Task 5：
- plan_sql_vars：掩码 token、原生值解析、字面量/注释位 400、非标量 400、
  未定义/非法/截断 400（p1 回退）、interface 无 api 上下文 400。
- $${ 转义：全 span 掩码 + 字面量绑定（双转义/嵌套/重叠窗口回归，
  判据 = 只接受 end > start+3 的第一个真实 span）。
- assert_refs_placement / mask_refs：保存期不解析值。
- bind_sql_params 第四遍：__simmock_vN__ 在代码区段内替换为驱动占位。
- vars_digest：值变 → digest 变。
"""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.services.sql_vars import (
    assert_refs_placement,
    mask_refs,
    plan_sql_vars,
    vars_digest,
)
from app.services.step_runner import bind_sql_params

V = {"global": {"id": 42, "delete": "x"}, "interface": {}}


# ---------------------------------------------------------------------------
# 掩码 + 绑定
# ---------------------------------------------------------------------------

def test_keyword_variable_name_is_masked_for_gate():
    """变量名是写关键字：掩码后不得残留 `${`（否则写闸门误杀）。"""
    plan = plan_sql_vars("SELECT * FROM t WHERE id = ${vars.global.delete}", V)
    assert "${" not in plan.masked
    assert "__simmock_v0__" in plan.masked


def test_bind_emits_parameter_not_inline():
    """变量值走参数绑定，绝不拼进 SQL 文本。"""
    plan = plan_sql_vars("SELECT * FROM t WHERE id = ${vars.global.id}", V)
    sql, params = bind_sql_params(plan.masked, None, "mysql", var_values=plan.values)
    assert sql == "SELECT * FROM t WHERE id = %(rb0)s"
    assert params == {"rb0": 42}


def test_sqlite_and_postgres_dialects():
    plan = plan_sql_vars("SELECT ${vars.global.id}", V)
    sqlite_sql, _ = bind_sql_params(plan.masked, None, "sqlite", var_values=plan.values)
    assert sqlite_sql.endswith(":rb0")
    pg_sql, pg_params = bind_sql_params(plan.masked, None, "postgres", var_values=plan.values)
    assert pg_params == [42]
    assert "$1" in pg_sql


def test_none_is_a_defined_scalar_and_binds():
    """NULL 是已定义标量：绑定 None，不得沿用 :request.* 的「None 即缺失」口径。"""
    plan = plan_sql_vars("SELECT ${vars.global.nil}", {"global": {"nil": None}, "interface": {}})
    sql, params = bind_sql_params(plan.masked, None, "mysql", var_values=plan.values)
    assert sql == "SELECT %(rb0)s"
    assert params == {"rb0": None}


def test_two_refs_get_sequential_tokens_and_shared_counter():
    """多个引用 → 序号连续；与 :request.* 共用同一 rb 计数器。"""
    plan = plan_sql_vars(
        "SELECT ${vars.global.id} FROM t WHERE s = :request.query.q AND d = ${vars.global.id}", V)
    assert "__simmock_v0__" in plan.masked and "__simmock_v1__" in plan.masked
    sql, params = bind_sql_params(
        plan.masked, {"query": {"q": "a"}}, "mysql", var_values=plan.values)
    assert params == {"rb0": "a", "rb1": 42, "rb2": 42}
    assert "%(rb0)s" in sql and "%(rb1)s" in sql and "%(rb2)s" in sql


def test_missing_token_in_var_values_is_400():
    """token 不在 var_values → 400（缺 var_values 上下文是调用方缺陷）。"""
    plan = plan_sql_vars("SELECT ${vars.global.id}", V)
    with pytest.raises(AppError):
        bind_sql_params(plan.masked, None, "mysql", var_values={})


def test_token_in_literal_not_replaced():
    """字面量里的 token 形态逐字保留（第四遍必须在 code-span 内替换）。"""
    plan = plan_sql_vars("SELECT ${vars.global.id}", V)
    sql, _ = bind_sql_params(
        "SELECT '__simmock_v0__'", None, "mysql", var_values=plan.values)
    assert sql == "SELECT '__simmock_v0__'"


# ---------------------------------------------------------------------------
# 保存期 lint / 掩码
# ---------------------------------------------------------------------------

def test_ref_inside_string_literal_rejected():
    with pytest.raises(AppError) as ei:
        plan_sql_vars("SELECT * FROM t WHERE s = '${vars.global.id}'", V)
    assert ei.value.key == "errors.varRefs.inLiteral"


def test_ref_inside_comment_rejected():
    with pytest.raises(AppError):
        plan_sql_vars("SELECT 1 -- ${vars.global.id}\n, ${vars.global.id}", V)


def test_missing_and_non_scalar_rejected():
    with pytest.raises(AppError):
        plan_sql_vars("SELECT ${vars.global.nope}", V)
    with pytest.raises(AppError) as ei:
        plan_sql_vars("SELECT ${vars.global.obj}", {"global": {"obj": {"a": 1}}})
    assert ei.value.key == "errors.varRefs.nonScalar"


def test_missing_error_key_and_p1_fallback():
    with pytest.raises(AppError) as ei:
        plan_sql_vars("SELECT ${vars.global.nope}", V)
    assert ei.value.key == "errors.varRefs.undefined"
    assert ei.value.params == {"p1": "vars.global.nope"}


def test_invalid_expr_maps_to_undefined_with_p1():
    """非法命名空间（bad_expr）→ 同一 undefined 键；p1 回退到表达式原文。"""
    with pytest.raises(AppError) as ei:
        plan_sql_vars("SELECT ${request.x}", V)
    assert ei.value.key == "errors.varRefs.undefined"
    assert ei.value.params == {"p1": "request.x"}


def test_interface_ref_without_api_id_is_400():
    with pytest.raises(AppError) as ei:
        plan_sql_vars(
            "SELECT ${vars.interface.tok}", {"global": {}, "interface": {}})
    assert ei.value.key == "errors.varRefs.interfaceNeedsApi"
    assert ei.value.params == {"p1": "vars.interface.tok"}


def test_interface_ref_with_api_id_resolves():
    plan = plan_sql_vars(
        "SELECT ${vars.interface.tok}",
        {"global": {}, "interface": {"tok": "abc"}}, api_id=7)
    assert plan.values == {"__simmock_v0__": "abc"}
    assert plan.has_refs is True


def test_interface_needs_api_wins_over_in_literal():
    """同一条 SQL 里两类缺陷并存：位置（inLiteral）先报 —— 位置错了就谈不上值。"""
    with pytest.raises(AppError) as ei:
        plan_sql_vars(
            "SELECT '${vars.interface.tok}'", {"global": {}, "interface": {}})
    assert ei.value.key == "errors.varRefs.inLiteral"


def test_no_refs_plan_is_passthrough():
    plan = plan_sql_vars("SELECT 1", V)
    assert plan.masked == "SELECT 1"
    assert plan.values == {}
    assert plan.has_refs is False


def test_scan_truncated_is_400():
    """扫描预算耗尽 → 400，绝不静默少扫（漏一个引用 = 值被原样拼进 SQL）。

    引擎的重扫预算是 min(8M, max(32n, 1M))；小文本永远够用，所以这里用
    逼近预算的体量（100k 个未闭合 `${`，重扫区间远超 8M）实测 truncation
    真的发生、且 plan_sql_vars 把它 400 掉。40 个 `${` 实测**不**触发
    （预算充足），写成断言就是一条永不失败的假守卫。
    """
    evil = "SELECT " + "${" * 100000 + "vars.global.id"
    with pytest.raises(AppError):
        plan_sql_vars(evil, V)


def test_assert_refs_placement_accepts_clean_sql():
    assert_refs_placement("SELECT * FROM t WHERE id = ${vars.global.id}") is None


def test_assert_refs_placement_rejects_literal_and_bad_expr():
    with pytest.raises(AppError):
        assert_refs_placement("SELECT '${vars.global.id}'")
    with pytest.raises(AppError):
        assert_refs_placement("SELECT ${request.x}")


def test_mask_refs_masks_without_values():
    """mask_refs 只掩码不解析：interface 引用在保存期不因缺 api 上下文报错。"""
    masked = mask_refs("SELECT * FROM t WHERE id = ${vars.global.delete}")
    assert "${" not in masked and "__simmock_v0__" in masked
    masked2 = mask_refs("SELECT ${vars.interface.anything}")
    assert "${" not in masked2 and "__simmock_v0__" in masked2


def test_mask_refs_rejects_literal_position():
    with pytest.raises(AppError):
        mask_refs("SELECT '${vars.global.id}'")


# ---------------------------------------------------------------------------
# $${ 转义：全 span 掩码 + 字面量绑定（判据 = end > start+3 的第一个真实 span）
# ---------------------------------------------------------------------------

def test_escaped_ref_masked_as_full_span_with_literal_value():
    plan = plan_sql_vars("SELECT $${vars.global.delete}", V)
    assert "${" not in plan.masked
    assert "__simmock_v0__" in plan.masked
    assert plan.values == {"__simmock_v0__": "${vars.global.delete}"}


def test_escaped_ref_inside_literal_rejected():
    with pytest.raises(AppError) as ei:
        plan_sql_vars("SELECT '$${vars.global.delete}'", V)
    assert ei.value.key == "errors.varRefs.inLiteral"


def test_double_escape_consecutive():
    """两个转义并存：各自绑定各自的字面值（重叠窗口回归）。"""
    plan = plan_sql_vars(
        "SELECT $${vars.global.a} $${vars.global.b}", {"global": {}, "interface": {}})
    assert plan.values["__simmock_v0__"] == "${vars.global.a}"
    assert plan.values["__simmock_v1__"] == "${vars.global.b}"
    assert "__simmock_v0__" in plan.masked and "__simmock_v1__" in plan.masked


def test_double_escape_nested_form_literal():
    """$${${...}} 形态：转义全 span 覆盖整个嵌套体，内部 `${...}` 属于转义体
    字面值，**不**另解析成变量（原文扫描与 suffix 扫描口径不同会把它另报成
    真引用；重叠 span 若不合并，逆序替换会互吞字符）。绑定值 = 原文去掉首 $。"""
    src = "SELECT $${${vars.global.id}}"
    plan = plan_sql_vars(src, {"global": {"id": 1}, "interface": {}})
    assert plan.values == {"__simmock_v0__": "$${${vars.global.id}}"[1:]}
    assert plan.masked == "SELECT __simmock_v0__"


def test_escape_arbitrary_body_is_literal():
    """转义体任意内容按字面值绑定（裁决 16：绑定值 = 去掉首 $ 的原文，
    含前导花括号）。不是 bad_expr —— 判据是引擎口径，不是表达式合法性。"""
    plan = plan_sql_vars("SELECT $${bad expr}", {"global": {}, "interface": {}})
    assert plan.values == {"__simmock_v0__": "${bad expr}"}


def test_double_escape_with_suffix_real_ref():
    """转义 + 真引用并存（后缀扫描重叠窗口）：两者互不吞并。"""
    plan = plan_sql_vars(
        "SELECT $${vars.global.a} AND ${vars.global.id}", {"global": {"id": 3}, "interface": {}})
    assert plan.values["__simmock_v0__"] == "${vars.global.a}"
    assert plan.values["__simmock_v1__"] == 3


def test_double_escape_adjacent_no_space():
    plan = plan_sql_vars(
        "SELECT $${vars.global.a}$${vars.global.b}", {"global": {}, "interface": {}})
    assert plan.values["__simmock_v0__"] == "${vars.global.a}"
    assert plan.values["__simmock_v1__"] == "${vars.global.b}"


def test_escape_unclosed_is_400():
    """转义 body 没闭合（bad_expr）→ 400，绝不退化为字面量前缀。"""
    with pytest.raises(AppError):
        plan_sql_vars("SELECT $${vars.global.delete", {"global": {}, "interface": {}})


def test_escape_bad_expr_is_400():
    """转义体未闭合 → suffix 扫描没有起点 0 的真实 span → bad_expr 400。"""
    with pytest.raises(AppError):
        plan_sql_vars("SELECT $${vars.global.delete", {"global": {}, "interface": {}})


# ---------------------------------------------------------------------------
# digest
# ---------------------------------------------------------------------------

def test_digest_changes_with_value():
    a = plan_sql_vars("SELECT ${vars.global.id}", V)
    b = plan_sql_vars("SELECT ${vars.global.id}", {"global": {"id": 43}, "interface": {}})
    assert vars_digest(a.values) != vars_digest(b.values)


def test_digest_stable_and_sorted_by_token():
    """同值 dict 的 digest 与插入序无关（sort_keys），且 None 与 0 不混淆。

    注意性质边界：token 键本身随原文顺序编号，所以「两条 SQL 交换引用位置」
    会交换键名、digest 必然不同 —— 那不是缺陷（掩码 SQL 也不同，票据绑的
    是同一次 plan 的产物）。digest 的职责是「同一 plan 的值变了 → 变」。
    """
    p1 = plan_sql_vars(
        "SELECT ${vars.global.id} AND ${vars.global.other}",
        {"global": {"id": 1, "other": 2}, "interface": {}})
    p2 = plan_sql_vars(
        "SELECT ${vars.global.id} AND ${vars.global.other}",
        {"global": {"id": 1, "other": 2}, "interface": {}})
    assert vars_digest(p1.values) == vars_digest(p2.values)
    reordered = dict(reversed(list(p1.values.items())))
    assert vars_digest(p1.values) == vars_digest(reordered)


def test_digest_covers_none_value():
    a = plan_sql_vars("SELECT ${vars.global.n}", {"global": {"n": None}, "interface": {}})
    b = plan_sql_vars("SELECT ${vars.global.n}", {"global": {"n": 0}, "interface": {}})
    assert vars_digest(a.values) != vars_digest(b.values)
