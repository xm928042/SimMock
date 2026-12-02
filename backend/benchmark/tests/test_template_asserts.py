"""模板级结构断言（审计 A1 根因 4 的最后一环）。

intent 明说「用 $switch 写一下」——这是**行为判定原理上看不见**的要求：
`$if` 链能产生完全相同的输出。只能对**模板文本**做结构断言。

刻意保持极简（只支持字面包含/不包含）：模板结构断言极易写成「形状守卫」，
能不用就不用，只在 intent 明写了指令名时才用。
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import check_template_assert  # noqa: E402


def test_template_contains_passes_when_present():
    ok, _ = check_template_assert('{"$switch": []}', {"op": "template_contains", "value": "$switch"})
    assert ok is True


def test_template_contains_fails_when_absent():
    ok, detail = check_template_assert('{"$if": "x", "$then": {}}',
                                       {"op": "template_contains", "value": "$switch"})
    assert ok is False
    assert "$switch" in detail


def test_template_absent():
    assert check_template_assert('{"a": 1}', {"op": "template_absent", "value": "$set"})[0] is True
    assert check_template_assert('{"$set": {}}', {"op": "template_absent", "value": "$set"})[0] is False


def test_empty_value_is_a_config_error_not_a_pass():
    """空串 `in` 任何字符串都成立——会让断言永真（最阴的一类假信号）。"""
    ok, detail = check_template_assert("anything", {"op": "template_contains", "value": ""})
    assert ok is False
    assert "配置错误" in detail


def test_unknown_op_fails_cleanly():
    """第四轮审计：改为干净失败，不再抛异常。"""
    ok, detail = check_template_assert("x", {"op": "template_regex", "value": "x"})
    assert ok is False
    assert "配置错误" in detail


def test_judge_template_enforces_case_level_template_asserts():
    """judge_template 必须真的执行 case 级 template_asserts。"""
    from benchmark.judge import judge_template

    case = {"id": "t1", "tier": "simple", "mode": "json",
            "intent": "用 $switch 分档",
            "template_asserts": [{"op": "template_contains", "value": "$switch"}],
            "probes": [{"name": "p", "context": {}, "expect": [{"path": "$.a", "op": "eq", "value": 1}]}]}

    v_if = judge_template('{"$if": "true", "$then": {"a": 1}}', case)
    assert v_if["semantic_ok"] is False
    assert v_if["attribution"].startswith("template_assert_fail"), v_if["attribution"]

    v_sw = judge_template('{"$switch": [{"$if": "true", "$then": {"a": 1}}]}', case)
    assert v_sw["semantic_ok"] is True, v_sw["attribution"]


def test_cases_without_template_asserts_are_unaffected():
    from benchmark.judge import judge_template

    case = {"id": "t2", "tier": "simple", "mode": "json", "intent": "x",
            "probes": [{"name": "p", "context": {}, "expect": [{"path": "$.a", "op": "eq", "value": 1}]}]}
    assert judge_template('{"a": 1}', case)["semantic_ok"] is True


# ---------------- 第二轮独立审计：裸子串匹配可被绕过（实测复现） ----------------

def test_a_dead_string_does_not_satisfy_a_directive_requirement():
    """实测攻击：模板根本没用 `$switch`，只在别处塞了个死字符串 `"$switch"`。

    裸子串匹配（`value in template`）会判通过——**这是我自己上一轮新加的 op
    自己的洞**。改成解析后按 AST 判「是不是真的有个 `$` 指令键」。
    """
    t = ('{"limit": "${100 if request.query[\'plan\'] == \'pro\' else 0}", '
         '"note": "$switch"}')
    ok, detail = check_template_assert(t, {"op": "template_contains", "value": "$switch"})
    assert ok is False, "死字符串不该满足「必须使用 $switch」"
    assert "$switch" in detail


def test_a_real_directive_still_satisfies_it():
    t = '{"limit": {"$switch": [{"$if": "true", "$then": 1}]}}'
    assert check_template_assert(t, {"op": "template_contains", "value": "$switch"})[0] is True


def test_directive_key_inside_a_nested_string_value_is_not_a_directive():
    t = '{"a": {"b": "$switch"}}'
    assert check_template_assert(t, {"op": "template_contains", "value": "$switch"})[0] is False


def test_unicode_escaped_directive_key_is_detected():
    """`template_absent` 的绕过：`"\\u0024switch"` 解析后**就是** `$switch`，且引擎会执行它。

    裸子串看不到字面量 `$switch` 于是判「通过」——实际模板用了它。
    """
    t = '{"\\u0024switch": [{"$if": "true", "$then": {"a": 1}}]}'
    ok, detail = check_template_assert(t, {"op": "template_absent", "value": "$switch"})
    assert ok is False, "转义写法解析后就是 $switch，absent 必须抓住"
    assert "$switch" in detail


def test_non_directive_needle_still_uses_substring():
    """非 `$` 开头的需求（如「必须包含字段名 foo」）仍走子串——语义不同。"""
    assert check_template_assert('{"foo": 1}', {"op": "template_contains", "value": "foo"})[0] is True
    assert check_template_assert('{"bar": 1}', {"op": "template_contains", "value": "foo"})[0] is False


def test_directive_assertion_on_a_non_json_template_fails_loudly():
    """text 模板没有 `$` 指令——要求它含 `$switch` 是**用例写错**，
    必须响亮失败而不是静默靠子串放行。"""
    ok, detail = check_template_assert("<div>hi</div>", {"op": "template_contains", "value": "$switch"})
    assert ok is False
    assert "配置错误" in detail or "text" in detail


def test_a_directive_in_a_literal_dead_branch_does_not_count():
    """第二轮审计的第二个形态：`$switch` 放在 `$if "False"` 的死分支里——
    AST 里有它，但**永不求值**。从「文本里有」升级到「AST 里有」还不够，
    死分支也要排除。

    ⚠️ 已知残余：用**运行期恒假**的条件（如 `request.query.plan == 'nope'`）
    仍能绕过——那需要执行期追踪，属**已知限制**。这类「必须用某指令」本质是
    **写法要求**而非行为要求，靠行为判定原理上无法完全强制。
    """
    t = ('{"$if": "request.query.plan == \'free\'", "$then": {"limit": 10},'
         ' "$else": {"$if": "request.query.plan == \'pro\'", "$then": {"limit": 100},'
         ' "$else": {"$if": "False",'
         ' "$then": {"$switch": [{"$if": "True", "$then": {"limit": 1}},'
         ' {"$else": {"limit": 2}}]}, "$else": {"limit": 0}}}}')
    ok, _ = check_template_assert(t, {"op": "template_contains", "value": "$switch"})
    assert ok is False, "死分支里的 $switch 不算「使用了 $switch」"


def test_a_live_directive_still_counts():
    t = '{"$if": "request.query.plan == \'free\'", "$then": {"limit": {"$switch": []}}}'
    assert check_template_assert(t, {"op": "template_contains", "value": "$switch"})[0] is True


def test_constant_arithmetic_dead_branches_are_pruned_too():
    """`_is_literal_falsy` 原先只认**字面原子**（`false`/`0`/`none`…），
    于是 `$if: "1 == 2"` 这种**纯常量表达式**的恒假分支没被剪掉，
    里面的死 `$switch`/`$set` 照样满足结构断言（审计实测 4 条结构断言里 3 条可绕）。

    纯常量表达式（不含任何标识符）是**可以静态求值**的——把这类也剪掉。
    """
    # ⚠️ 只列**不含字母**的常量表达式：`'a' == 'b'` 里的 a/b 是字母、
    # 不在白名单内（字母可能是标识符），所以不静态求值——这是**刻意的安全取舍**。
    # 审计列的 4 个绕过（`1 == 2` / `1 > 2` / `2 == 3` / `len([]) > 0`）里
    # 前三个不含字母、已堵；`len([]) > 0` 含标识符 `len`，仍不堵（见下一条测试）。
    for cond in ("1 == 2", "1 > 2", "2 == 3"):
        t = ('{"$if": "%s", "$then": {"$switch": [{"$else": {"x": 1}}]},'
             ' "$else": {"limit": 1}}') % cond
        ok, _ = check_template_assert(t, {"op": "template_contains", "value": "$switch"})
        assert ok is False, f"{cond!r} 是纯常量恒假，死分支里的 $switch 不该算数"


def test_constant_true_branches_still_count():
    """对照：恒**真**的常量分支里的 `$switch` **是**会执行的，要算数。"""
    t = '{"$if": "1 == 1", "$then": {"$switch": [{"$else": {"x": 1}}]}, "$else": {"y": 2}}'
    assert check_template_assert(t, {"op": "template_contains", "value": "$switch"})[0] is True


def test_conditions_with_identifiers_are_not_evaluated():
    """**安全**：含标识符的条件一律不静态求值（不引入任何执行面）。"""
    from benchmark.asserts import _is_literal_falsy

    for cond in ("request.query.plan == 'free'", "vars.global.x", "len([]) > 0",
                 "__import__('os').system('x')", "a or b"):
        assert _is_literal_falsy(cond) is False, f"{cond!r} 不该被静态求值"


def test_dead_else_under_literal_true_if_is_pruned():
    """`$if` 恒真时，`$else` 是死分支，里面的 `$switch` 不算「使用了 $switch」。

    2026-10-16 第八轮审计实测：剪枝原先只做**一边**——`$if` 恒假剪 `$then`，
    但 `$if` 恒真时恒假的 `$else` 从来没被剪过。攻击者把真实逻辑写成 `$if` 链、
    把 `$switch` 藏进 `{"$if": "1 == 1", ..., "$else": {"$switch": [...]}}`，
    结构断言 `template_contains $switch` 照样通过。`_const_falsy` 本来就能
    同时算出恒真与恒假，只是没被用在这一侧。
    """
    from benchmark.asserts import check_template_assert

    tpl = json.dumps({
        "$if": "1 == 1",
        "$then": {"limit": 10},
        "$else": {"$switch": [{"$if": "1 == 1", "$then": {"limit": 999}},
                              {"$else": {"limit": -1}}]},
    }, ensure_ascii=False)
    ok, detail = check_template_assert(tpl, {"op": "template_contains", "value": "$switch"})
    assert not ok, f"恒真 $if 下的死 $else 没被剪：{detail}"
    assert "$switch" in detail


def test_dead_else_under_literal_true_if_is_pruned_for_set():
    """同上，`$set` 版本（nested-06 / nested-09 的攻击形态）。"""
    from benchmark.asserts import check_template_assert

    tpl = json.dumps({
        "$if": "1 == 1",
        "$then": {"v": "${default(request.json.n, 0) - 10}"},
        "$else": {"$set": {"discounted": "1"}},
    }, ensure_ascii=False)
    ok, _ = check_template_assert(tpl, {"op": "template_contains", "value": "$set"})
    assert not ok, "恒真 $if 下的死 $else 里的 $set 被算作「使用了 $set」"


def test_live_else_under_runtime_if_still_counts():
    """反向守卫：`$if` 含标识符（运行期才知真假）时，`$else` 是**活**的，
    不能误剪——否则真把 `$set` 写在 `$else` 里的正确模板会被误杀。
    """
    from benchmark.asserts import check_template_assert

    tpl = json.dumps({
        "$if": "default(request.query.plan, '') == 'pro'",
        "$then": {"limit": 100},
        "$else": {"$set": {"tier": "basic"}, "v": "${tier}"},
    }, ensure_ascii=False)
    ok, _ = check_template_assert(tpl, {"op": "template_contains", "value": "$set"})
    assert ok, "运行期条件（含标识符）下的 $else 是活分支，不该被剪"
