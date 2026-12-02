"""JSON 模板 AST 测试。

覆盖：
- 单 ${expr} 保留原始类型（数字/对象）
- 混合字符串走文本拼接
- ${repeat(N)} 固定次数 / 表达式次数 / 数组遍历 + as
- 循环上下文变量 index/index1/total/first/last
- $if 单字段 / $if + $then/$else
- $switch 多分支
- $set 局部变量 + 嵌套
- $raw 原样
- 设计文档 §4.9 完整示例的关键能力
"""

from __future__ import annotations

import json

import pytest

from app.template import render_json, TemplateRenderError
from app.template.context import build_default_context
from app.template.functions.id_fns import _reset_counters


@pytest.fixture(autouse=True)
def _clean_counter():
    _reset_counters()
    yield
    _reset_counters()


def _ctx(**kwargs):
    return build_default_context(**kwargs)


def test_single_placeholder_preserves_type():
    """字符串值整段是 ${expr} 时，应保留原始类型（数字而非 "5"）。"""
    template = '{"n": "${1 + 2}"}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"n": 3}
    assert isinstance(out["n"], int)


def test_mixed_placeholder_becomes_string():
    template = '{"label": "user-${1+2}"}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"label": "user-3"}


def test_repeat_fixed_count():
    template = '{"items": ["${repeat(3)}", {"i": "${index}"}]}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"items": [{"i": 0}, {"i": 1}, {"i": 2}]}


def test_repeat_with_expression_count():
    """repeat(2 + 1) 等于 3。"""
    template = '{"x": ["${repeat(2 + 1)}", "hi"]}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"x": ["hi", "hi", "hi"]}


def test_repeat_over_array_with_as():
    template = (
        '{"out": ["${repeat(items, as=\'it\')}",'
        ' {"name": "${it.name}", "idx": "${index}"}]}'
    )
    ctx = _ctx()
    ctx["items"] = [{"name": "a"}, {"name": "b"}]
    out = json.loads(render_json(template, ctx))
    assert out == {"out": [{"name": "a", "idx": 0}, {"name": "b", "idx": 1}]}


def test_loop_variables():
    template = (
        '{"rows": ["${repeat(2)}",'
        ' {"idx": "${index}", "idx1": "${index1}", "total": "${total}",'
        '  "first": "${first}", "last": "${last}"}]}'
    )
    out = json.loads(render_json(template, _ctx()))
    assert out == {
        "rows": [
            {"idx": 0, "idx1": 1, "total": 2, "first": True, "last": False},
            {"idx": 1, "idx1": 2, "total": 2, "first": False, "last": True},
        ]
    }


def test_if_true_keeps_object():
    template = '{"a": {"$if": "1 == 1", "value": "ok"}}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"a": {"value": "ok"}}


def test_if_false_removes_object():
    template = '{"a": {"$if": "1 == 2", "value": "no"}, "b": 2}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"b": 2}


def test_if_then_else():
    template = (
        '{"label": {"$if": "x > 0", "$then": "positive", "$else": "non-positive"}}'
    )
    ctx = _ctx()
    ctx["x"] = 5
    assert json.loads(render_json(template, ctx)) == {"label": "positive"}
    ctx["x"] = -1
    assert json.loads(render_json(template, ctx)) == {"label": "non-positive"}


def test_switch():
    template = (
        '{"out": {"$switch": ['
        ' {"$if": "level == 1", "$then": "v1"},'
        ' {"$if": "level == 2", "$then": "v2"},'
        ' {"$else": "other"}]}}'
    )
    for v, expected in [(1, "v1"), (2, "v2"), (3, "other")]:
        ctx = _ctx()
        ctx["level"] = v
        assert json.loads(render_json(template, ctx)) == {"out": expected}


def test_set_local_variable():
    template = (
        '{"$set": {"uid": "${request.headers[\'X-User-Id\']}"},'
        ' "outer": {"id": "${uid}"}}'
    )
    ctx = _ctx(headers={"X-User-Id": "1001"})
    assert json.loads(render_json(template, ctx)) == {
        "outer": {"id": "1001"}
    }


def test_set_in_loop():
    """$set 变量在循环里可见，循环内变量不会污染外层。"""
    template = (
        '{"$set": {"prefix": "ITEM"},'
        ' "rows": ["${repeat(2)}", {"name": "${prefix}-${index}"}]}'
    )
    out = json.loads(render_json(template, _ctx()))
    assert out == {"rows": [{"name": "ITEM-0"}, {"name": "ITEM-1"}]}


def test_raw_passes_through():
    """$raw 内部模板字符不被求值。"""
    template = '{"a": {"$raw": {"x": "${not_evaluated}"}}}'
    out = json.loads(render_json(template, _ctx()))
    assert out == {"a": {"x": "${not_evaluated}"}}


def test_render_failure_includes_path():
    template = '{"a": {"b": "${no_var}"}}'
    with pytest.raises(TemplateRenderError) as ei:
        render_json(template, _ctx())
    assert ei.value.code == "undefined_variable"
    # 路径应该指向出错的位置
    assert ei.value.path is not None
    assert "b" in ei.value.path


def test_invalid_json_template():
    with pytest.raises(TemplateRenderError) as ei:
        render_json("{not json", _ctx())
    assert ei.value.code.startswith("json_")


def test_spec_example_nested():
    """设计文档 §4.9 完整示例的关键能力：嵌套循环 + header + repeat 表达式 + 条件字段。"""
    template = (
        '{'
        '  "$set": {"uid": "${request.headers[\'X-User-Id\']}"},'
        '  "user": {"id": "${uid}", "level": "vip"},'
        '  "orders": ['
        '    "${repeat(2)}",'
        '    {'
        '      "order_id": "${index1}",'
        '      "user_id": "${uid}",'
        '      "items": ['
        '        "${repeat(2)}",'
        '        {"sku": "S-${index}"}'
        '      ]'
        '    }'
        '  ]'
        '}'
    )
    ctx = _ctx(headers={"X-User-Id": "1001"})
    out = json.loads(render_json(template, ctx))
    assert out["user"]["id"] == "1001"
    assert len(out["orders"]) == 2
    assert out["orders"][0]["order_id"] == 1
    assert len(out["orders"][0]["items"]) == 2
    assert out["orders"][0]["items"][0]["sku"] == "S-0"


def test_nesting_within_limit_renders():
    """正常合理深度的嵌套模板应正常渲染（不触发 nesting_limit）。"""
    depth = 20
    tpl = '"ok"'
    for _ in range(depth):
        tpl = '{"a": ' + tpl + "}"
    out = json.loads(render_json(tpl, _ctx()))
    for _ in range(depth):
        out = out["a"]
    assert out == "ok"


def test_nesting_exceeds_limit_raises():
    """恶意深嵌套模板应被拦截，抛出 nesting_limit_exceeded 而非 RecursionError。"""
    depth = 150
    tpl = '{"a": ' * depth + '"x"' + "}" * depth
    with pytest.raises(TemplateRenderError) as ei:
        render_json(tpl, _ctx())
    assert ei.value.code == "nesting_limit_exceeded"


@pytest.mark.parametrize("tpl", [
    '{"$repeat": 3, "a": 1}',
    '{"$swtich": [{"$if": "true", "$then": 1}], "b": 2}',
    '{"$iff": "true"}',
    '{"$raww": 1}',
    '{"$Repeat": 3}',
    '{"outer": {"$repeat": 1}}',          # 嵌套也要拦
])
def test_unknown_directive_is_loud(tpl: str) -> None:
    """未知的 `$` 前缀键必须**报错**，不许静默原样输出。

    ⚠️ 2026-10-16 全局审计实测：原来这类键落进"普通字段"分支被原样输出 ——
    `{"$repeat": 3, "a": 1}` → `'{"$repeat": 3, "a": 1}'`（HTTP 200，指令一个没跑）；
    `{"$swtich": [...]}` 更糟：内层 `$if/$then` **被求值了**，外层错名原样留下（**半执行**）。
    名字写错不报错、给出错误的值 —— 正是这一路在消灭的那类缺陷。

    `$` 前缀在本平台是**保留前缀**（指令位置），所以"未知 `$` 键"只能是笔误。
    """
    with pytest.raises(TemplateRenderError) as ei:
        render_json(tpl, _ctx())
    assert ei.value.code == "unknown_directive", tpl


def test_known_directives_and_plain_keys_are_unaffected() -> None:
    """反方向：合法指令与普通键不许被这条检查误伤。"""
    assert render_json('{"a": 1}', _ctx()) == '{"a": 1}'
    assert render_json('{"$set": {"x": 1}, "v": "${x}"}', _ctx()) == '{"v": 1}'
    assert render_json('{"$if": "true", "$then": 1}', _ctx()) == "1"
    assert render_json('{"$switch": [{"$if": "true", "$then": 1}]}', _ctx()) == "1"
    # `$raw` 的值原样输出、**不被遍历**，所以里面的 `$` 键是数据不是指令
    assert render_json('{"$raw": {"$anything": 1}}', _ctx()) == '{"$anything": 1}'


@pytest.mark.parametrize("tpl", [
    '{"$oid": "507f1f77bcf86cd799439011"}',   # MongoDB Extended JSON
    '{"$schema": "https://json-schema.org/draft/2020-12/schema"}',
    '{"$ref": "#/definitions/x"}',
    '{"$id": "y"}',                            # ⚠️ 与 `$if` 只差一个字符，最容易误杀
    '{"$defs": {}}',
    '{"$date": "2026-01-01T00:00:00Z"}',
    '{"$numberLong": "123"}',
    '{"$inc": {"n": 1}}',                      # MongoDB 更新文档
    '{"$push": {"a": 1}}',
    '{"$jsonSchema": {}}',
])
def test_legitimate_dollar_prefixed_fields_pass_through(tpl: str) -> None:
    """**约定俗成的 `$` 业务字段**必须原样输出，不许当指令笔误拦掉。

    ⚠️ 2026-10-17 审计实测：第一版判据「`$` 开头但不是已知指令 → 一律报错」，
    前提写的是"没有『合法的普通 `$` 字段』这种情形" —— **那个前提是错的**。
    MongoDB Extended JSON（`$oid`/`$date`/`$numberLong`）、JSON Schema
    （`$schema`/`$ref`/`$id`/`$defs`）、MongoDB 更新文档（`$inc`/`$push`）都在用 `$`。
    一律拒绝会让「mock 一个返回这类结构的接口」从 200 变 500。

    ⚠️ `$id` 是最容易误杀的一个：它与指令 `$if` 的编辑距离是 1 ——
    所以模糊比对**只对长度 ≥4 的指令名**做，短名只认大小写无关的精确匹配。
    """
    assert json.loads(render_json(tpl, _ctx())) == json.loads(tpl)


def test_raw_is_the_escape_hatch_for_any_dollar_key() -> None:
    """想原样输出**任何** `$` 键都有明确出路：包进 `$raw`（引擎不遍历它的值）。"""
    assert render_json('{"$raw": {"$weird": 1, "$if": "x"}}', _ctx()) == '{"$weird": 1, "$if": "x"}'


@pytest.mark.parametrize("key", [
    "$if ", "$if\t", "$ifx", "$if_", "$if.", "$İf", "$ifｅ", "$$if", "$if$", "$ if",
    "$rep", "$iif",
])
def test_short_directive_typos_are_still_caught(key: str) -> None:
    """`$if` 的笔误形态必须仍被拦下（短名不能因为保护 `$id` 而失去模糊覆盖）。

    ⚠️ 2026-10-17 审计 F-2：为了不误杀 `$id`（与 `$if` 距离恰好 1），模糊比对只对
    **长度 ≥4** 的指令名做 —— 于是**最常用的 `$if` 拿到了零模糊覆盖**，14 种笔误
    （尾空格 / 制表符 / 多一个字符 / 全角字母 / `$$if` / 前缀截断…）全部**静默当普通键透出**。
    组合伤害：用户写 `"$if "` → `$then`/`$else` 是保留键被吃掉 → **两个分支都消失**，
    而 lint 与 validate 都放行。

    补的判据：名字不是纯 ASCII 标识符 / 是指令名的真前缀 / 长度 +1 的插入型笔误。
    """
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    # ⚠️ 用 `json.dumps` 构造：`$if\t` 里的真制表符如果直接写进 JSON 文本，
    # 那**文本本身**就非法（JSON 不许字符串里有裸控制字符）→ 会先报 json_parse_error，
    # 测不到"笔误判据"。转义后才是真实场景（键里带制表符）。
    tpl = json.dumps({key: "false", "b": 1})
    with pytest.raises(TemplateRenderError) as ei:
        render_json(tpl, build_default_context())
    assert ei.value.code == "unknown_directive", key


@pytest.mark.parametrize("key", [
    "$in", "$id", "$or", "$ne", "$gt", "$lt", "$eq", "$mod", "$all", "$size", "$type",
    "$sort", "$skip", "$each", "$and", "$not", "$nor", "$nin", "$regex", "$options",
])
def test_short_legit_dollar_keys_are_not_false_positives(key: str) -> None:
    """**Mongo 查询运算符**这类短 `$` 键必须放行（保护 `$id` 的那条理由对它们同样成立）。

    两个方向都要成立：笔误要拦（上一条），合法短键要放行（这一条）。
    只测一个方向是这一路反复踩的坑（"一个样本堵不住一类"）。
    """
    from app.template.context import build_default_context
    from app.template.json_ast import render_json

    assert json.loads(render_json('{"%s": 1}' % key, build_default_context())) == {key: 1}


# ---------------------------------------------------------------------------
# 引号外的 ${...}：自动补引号（2026-10-21 用户反馈）
#
# 模板 `{"ZSW_ID": ${faker.address()}}` 不是合法 JSON，原来会回退到文本模式，
# 字符串结果被原样拼进去**不带引号** → 输出非法 JSON，但预览仍显示成功。
# 现在 JSON 模式会先给引号外的占位符补引号，再按 JSON 正规渲染。
# ---------------------------------------------------------------------------


def test_bare_placeholder_string_gets_quoted():
    """引号外的字符串占位符 → 输出合法 JSON，且值是字符串。"""
    out = json.loads(render_json('{"ZSW_ID": ${faker.address()}, "n": 1}', _ctx()))
    assert isinstance(out["ZSW_ID"], str)
    assert out["ZSW_ID"] != ""
    assert out["n"] == 1


def test_bare_placeholder_number_keeps_numeric_type():
    """数字占位符仍然是数字（不能被引号变成字符串）。"""
    out = json.loads(render_json('{"a": ${random_float(0, 1, 4)}}', _ctx()))
    assert isinstance(out["a"], (int, float))


def test_quoted_placeholder_unchanged():
    """引号内的占位符行为不变。"""
    out = json.loads(render_json('{"a": "${faker.name()}", "b": 2}', _ctx()))
    assert isinstance(out["a"], str) and out["a"] != ""
    assert out["b"] == 2


def test_bare_placeholder_with_nested_braces_and_quotes():
    """表达式内含字符串字面量/花括号时也能正确配对（$if 的 then 分支）。"""
    tpl = '{"x": ${ $if(1 == 1) }}'
    # 该写法本身无意义，重点是不崩、不误伤：能解析就解析，不能就报 json_parse_error
    try:
        json.loads(render_json(tpl, _ctx()))
    except TemplateRenderError:
        pass


def test_broken_template_still_reports_error():
    """确实坏掉的模板仍要报错，不能被"补引号"掩盖。"""
    with pytest.raises(TemplateRenderError):
        render_json('{"a": }', _ctx())


def test_quote_bare_placeholders_has_bounded_work():
    """病态输入不能把补引号变成 DoS（第 84 轮自查）。

    实测修前 `"${" * 10000` 要 9.08s（O(n²)）；加前瞻窗口 + 工作预算后
    应在 1s 内返回，且**放弃修复**（返回原文），让调用方按原 json_parse_error 报错。
    """
    import time

    from app.template.json_ast import _quote_bare_placeholders

    pathological = '{"a": ' + "${" * 10000 + "}"
    t0 = time.perf_counter()
    out = _quote_bare_placeholders(pathological)
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0, f"补引号耗时 {elapsed:.2f}s，超出预算"
    assert out == pathological  # 放弃修复 → 返回原文


def test_quote_bare_placeholders_normal_still_works():
    """正常占位符仍然补引号（不能被预算误伤）。"""
    from app.template.json_ast import _quote_bare_placeholders

    assert _quote_bare_placeholders('{"a": ${faker.name()}}') == '{"a": "${faker.name()}"}'


def test_quote_bare_placeholders_ignores_inside_string():
    """字符串内的占位符不动（否则会双重加引号）。"""
    from app.template.json_ast import _quote_bare_placeholders

    src = '{"a": "${faker.name()}"}'
    assert _quote_bare_placeholders(src) == src


def test_quote_bare_placeholders_escapes_backslash():
    """补引号时必须先转义反斜杠（第 85 轮审计 C）。

    只转引号的话，表达式里的 `\\\\` 会被 JSON 层吃掉一层：
    `${"C:\\\\temp"}` 渲染出的值会变成 `C:<TAB>emp`，用户意图丢失。
    """
    import json as _json

    from app.template.json_ast import _quote_bare_placeholders

    src = '{"a": ${"C:\\\\temp"}}'          # 源码里两个反斜杠
    quoted = _quote_bare_placeholders(src)
    expr = _json.loads(quoted)["a"]
    # 表达式里的两个反斜杠必须原样保留（不能被 JSON 解码成 \t）
    assert "\\\\" in expr, repr(expr)
    assert "\t" not in expr, "反斜杠被吃掉一层，\\t 变成了 TAB"


def test_directive_key_in_value_does_not_disable_quoting():
    """D2（第 86 轮审计）：`$set` 只出现在**值**里时不该关掉补引号。

    原来用「整段原文子串搜索」判定指令键，于是
    `{"note": "see $set doc", "addr": ${faker.address()}}` 从 200 变 500。
    """
    import json as _json

    from app.template import render_json
    from app.template.context import build_default_context

    tpl = '{"note": "see $set doc", "addr": ${faker.address()}}'
    out = _json.loads(render_json(tpl, build_default_context()))
    assert out["note"] == "see $set doc"
    assert isinstance(out["addr"], str) and out["addr"]


def test_real_mixed_directive_still_rejected():
    """真·混合指令模板（`$if` 作为**键**）仍然放弃补引号 → 报 json_parse_error。"""
    from app.template import render_json, TemplateRenderError
    from app.template.context import build_default_context

    with pytest.raises(TemplateRenderError):
        render_json('{"a": ${1}, "$if": "true", "$then": {"x": 1}}', build_default_context())


# ---------------------------------------------------------------------------
# 第六轮对抗审计：补引号把整个 body 吞成**顶层字符串** → 指令键被降级成
# 字符串内容 → 指令**未执行** → `$then` 分支数据明文出现在输出里。
#
#   原文   ${'{'}"$if": "false", "$then": {"secret": "${vars.interface.token}"}}
#   正常   {"$if": "false", "$then": {...}}  → $if=false → 输出 null（无 secret）
#   攻击   → 补引号 → 整个 body 变成一个 JSON 字符串 → 渲染成
#          "{\"$if\": \"false\", \"$then\": {\"secret\": \"SECRET\"}}"（secret 明文）
#
# 根因：`_tree_has_directive_keys` 看的是**解析结果**——补引号后 body 已是
# 一个字符串，里面没有「键」→ 指令键检查失效 → 不放弃修复。
# ---------------------------------------------------------------------------


def test_quote_bare_placeholders_must_not_swallow_directive_body():
    """补引号**不得**把「占位符以外的内容」一起吞进引号。

    ⚠️ 修复后（第七轮）这类模板的补引号结果**不是**合法 JSON → 上层
    `tree=None` → 按 `json_parse_error` 报错（fail-closed）。所以断言是
    「补引号结果要么是合法 JSON 且**不含**被吞进来的尾段，要么解析失败」
    —— 绝不能是「解析成功、但整个 body 变成一个字符串」（那是指令键被
    降级成字符串内容的形态，指令不执行 + 分支数据明文出站）。
    """
    import json as _json

    from app.template.engine import scan_placeholders
    from app.template.json_ast import _quote_bare_placeholders

    tpl = """${'{'}"$if": "false", "$then": {"secret": 1}}"""
    spans = [(s, e) for s, e, _x in scan_placeholders(tpl)]
    assert spans, "引擎没扫到占位符（复现前提失效）"
    tail = tpl[spans[0][1]:]          # 占位符之后的内容（`"$if": ...`）
    assert tail, "复现前提失效：占位符之后没有内容"

    repaired = _quote_bare_placeholders(tpl)
    try:
        parsed = _json.loads(repaired)
    except Exception:
        return  # 解析失败 → 上层按 json_parse_error 报错（fail-closed）→ 安全
    # 能解析 → 必须**没有**把尾段吞成字符串内容
    assert not isinstance(parsed, str), (
        f"补引号把整个 body 吞成了顶层字符串（指令键被降级）：{repaired!r}"
    )
    assert tail not in repaired, (
        f"补引号把占位符以外的内容一起吞进了引号：{repaired!r}"
    )


@pytest.mark.parametrize(
    "tpl",
    [
        # 攻击形态 A：前缀渲染出 `{`
        """${'{'}"$if": "false", "$then": {"secret": 1}}""",
        # 攻击形态 B：前缀渲染出空白 + 引号紧跟（`"$if"` 被吞进字符串）
        """${' '}"$if": "false", "$then": {"secret": 1}}""",
        # 攻击形态 C：前缀是 format 拼的引号
        """${'%c'|format(34)}$if${'%c'|format(34)}: "false", "$then": {"secret": 1}}""",
    ],
)
def test_render_json_must_not_emit_directive_body_as_string(tpl: str) -> None:
    """JSON 模式渲染**绝不能**把指令模板整体当字符串输出（指令未执行 → 泄漏）。

    对照语义：同一条指令在**正常写法**下 `$if=false` → 输出 `null`
    （分支数据不出现）；攻击形态下 secret 却出现在输出里 → 静默错值。
    """
    import json as _json

    from app.template import render_json, TemplateRenderError
    from app.template.context import build_default_context

    ctx = build_default_context()
    ctx["vars"] = {"interface": {"token": "SECRET_TOKEN_VALUE"}}
    try:
        out = render_json(tpl, ctx)
    except TemplateRenderError:
        return  # 报错（fail-closed）→ 安全
    parsed = _json.loads(out)
    assert not isinstance(parsed, str), (
        f"指令模板被当成字符串输出（指令未执行）：{out!r}"
    )
    # 若是 dict，$then 分支必须被真正处理（$if=false → 键消失）
    if isinstance(parsed, dict):
        assert "$then" not in parsed, f"指令未执行（$then 键还在）：{parsed!r}"


# ---------------------------------------------------------------------------
# 判据的**双向穷举**（memory: static-judgement-soundness）：修复要同时
# 拦住「顶层字符串 + 含指令键形态」和放过「顶层字符串 + 不含指令键形态」。
# 少一边的判据会被单边变异蒙混过关（实测：只钉一边时，另两边的变异全绿）。
# ---------------------------------------------------------------------------


def test_swallowed_body_judgement_is_two_sided():
    """`_body_swallowed_with_directives` 的双向穷举：该拦的拦，不该拦的放行。

    ⚠️ 这条是**直接单元测试**（不经过 render_json）：第七轮把补引号的词法器
    统一到引擎之后，「吞成字符串」这条路径基本不可达了 —— 若只靠端到端
    测试钉它，改判据的变异会**永远绿**（分支走不到）→ 变异验证假绿。
    所以这里直接喂判据函数，让「顶层非 str」「笔误键」两处缺口也可观测。

    - 该拦：顶层字符串**且**含 `"$xxx"` 键形态（指令被降级了）；
    - 该拦：顶层字符串里含**笔误键**形态（`"$iff"` / `"$thenn"`）——
      守卫层 `looks_like_directive_typo` 认这些，引擎层判据也必须认
      （否则两侧口径不一致：正常 JSON 位置引擎报 unknown_directive，
      吞成字符串后却静默原样输出）；
    - 该拦：顶层是 **list/dict** 且里面有指令键形态（吞法不只发生在顶层）；
    - 该放：顶层字符串但**不含**指令键形态（普通的单占位符模板）；
    - 该放：顶层字符串里只有**裸** `$if` 字样（没有带引号的键形态）——
      值里的 `$if` 文字是合法数据（第 86 轮审计 D2 的同款教训）；
    - 该放：顶层是 dict（正常的值位置占位符补引号）；
    - 该放：顶层是 dict 且**值里**有 `"$if"` 形态的字符串 —— 那是数据，不是键；
    - 该放：不是合法 JSON（交上层报错）。
    """
    from app.template.json_ast import _body_swallowed_with_directives

    # 该拦：整个 body 被吞成字符串，里面有 `"$if"` / `"$then"` 键形态
    assert _body_swallowed_with_directives(
        '"{\\"$if\\": \\"false\\", \\"$then\\": {\\"secret\\": 1}}"'
    ) is True
    # 该拦：笔误键形态（`$iff` / `$thenn` —— 守卫层认，引擎层判据也要认）
    assert _body_swallowed_with_directives(
        '"{\\"$iff\\": \\"false\\", \\"$thenn\\": {\\"secret\\": 1}}"'
    ) is True
    # 该拦：顶层是 list，指令键在元素里（吞法不只发生在顶层）
    assert _body_swallowed_with_directives('["{\\"$if\\": \\"false\\"}"]') is True
    # 该拦：顶层是 dict，指令键在值里
    assert _body_swallowed_with_directives('{"outer": "{\\"$if\\": \\"false\\"}"}') is True
    # 该放：顶层字符串但没有指令键形态
    assert _body_swallowed_with_directives('"{\\"a\\": 1}"') is False
    # 该放：顶层字符串里只有**裸** `$if` 字样（没有带引号的键形态）——
    # 值里的 `$if` 文字是合法数据（第 86 轮审计 D2 的同款教训）。
    # ⚠️ 这条专治「把带引号的键形态放宽成裸字样」的变异。
    assert _body_swallowed_with_directives('"use $if to switch branches"') is False
    # 该放：顶层是 dict（值位置占位符补引号）
    assert _body_swallowed_with_directives('{"a": "b"}') is False
    # 该放：顶层是 dict，**值里**有 `"$if"` 形态字符串（数据，不是键）
    assert _body_swallowed_with_directives('{"note": "\\"$if\\" is a key name"}') is False
    # 该放：不是合法 JSON（交上层报错）
    assert _body_swallowed_with_directives("{not json") is False


def test_render_json_single_placeholder_still_renders_normally():
    """顶层字符串形态**不含**指令键时，补引号必须照旧工作（别过度收紧）。

    `${1+1}` 补引号后是顶层字符串 `"1+1"` → 渲染成 2。这条若被「一律放弃
    修复」误伤，正常模板会从 200 变 500（过度收紧 = 另一种误杀）。
    """
    import json as _json

    from app.template import render_json
    from app.template.context import build_default_context

    out = render_json("${1+1}", build_default_context())
    assert _json.loads(out) == 2

    # 值位置占位符（补引号后是 dict）也必须照旧工作
    out2 = render_json('{"a": ${faker.address()}}', build_default_context())
    assert isinstance(_json.loads(out2)["a"], str)


# ---------------------------------------------------------------------------
# 第七轮对抗审计（3 个 P0，同一根因族）：`_quote_bare_placeholders` 里**手写了
# 第二份占位符词法器**，只认双引号字符串；而引擎的 `_stack_pass`
# （engine.py）**单/双引号都认**。两套词法器对同一占位符给出**不同的结束
# 位置** → 补引号把「占位符以外的内容」一起吞进引号 → 整个 body 变成一个
# JSON 字符串 → 指令键从**键位置**降级成**字符串内容** → 指令不执行 +
# 分支数据明文出站（真跑 200）。
#
# 这三个 P0 都是同一吞法的不同变体：
# - P0-1 指令键用 **Unicode 转义**（`$if`）
# - P0-2 吞进 **list 元素 / dict 值**（顶层不是 str）
# - P0-3 指令键是**笔误键**（`$iff` / `$thenn`）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tpl",
    [
        # P0-1 Unicode 转义键（引擎 json.loads 会把 $ 解成 $ → 引擎认是指令）
        """${'{'}"\\u0024if": "false", "\\u0024then": {"secret": "S3CR3T"}}""",
        # P0-2 吞进 list 元素
        """[${'{'}"$if": "false", "$then": {"secret": "S3CR3T"}}]""",
        # P0-2b 吞进 dict 值
        """{"outer": ${'{'}"$if": "false", "$then": {"secret": "S3CR3T"}}}""",
        # P0-3 笔误键（守卫层认，引擎层原判据不认 → 两侧口径不一致）
        """${'{'}"$iff": "false", "$thenn": {"secret": "S3CR3T"}}""",
    ],
)
def test_render_json_must_not_swallow_directive_body_in_any_position(tpl: str) -> None:
    """指令模板被吞成字符串（**任何位置**）时，JSON 模式绝不能静默输出它。

    判据是「输出里不能出现指令键形态」+「不能出现分支数据」：
    指令要么被真正执行（`$if=false` → 键消失 / 输出 null），要么报错。
    """
    import json as _json

    from app.template import render_json, TemplateRenderError
    from app.template.context import build_default_context

    ctx = build_default_context()
    ctx["vars"] = {"interface": {"token": "S3CR3T"}}
    try:
        out = render_json(tpl, ctx)
    except TemplateRenderError:
        return  # 报错（fail-closed）→ 安全
    # 输出里不许出现分支数据
    assert "S3CR3T" not in out, f"分支数据明文出站：{out!r}"
    # 也不许把指令键原样吐出来
    parsed = _json.loads(out)
    assert "$then" not in parsed and "$iff" not in parsed, (
        f"指令键原样出站（指令未执行）：{parsed!r}"
    )


def test_quote_bare_placeholders_must_use_engine_lexer():
    """补引号的占位符识别必须与**引擎同口径**（同一份 span 源）。

    引擎的 `_stack_pass` 认**单引号**字符串（`in_str` 对 `'` 和 `"` 都成立），
    而手写的内层扫描只认双引号 → `${'a}b'}` 这种表达式的结束位置在两处
    不一样 → 补引号把占位符**以外**的内容一起吞进引号。
    """
    import json as _json

    from app.template.engine import scan_placeholders
    from app.template.json_ast import _quote_bare_placeholders

    # 含单引号 + 花括号的表达式：引擎认为占位符结束于 index 8
    tpl = "${'a}b'}\"a\": 1}"
    spans = [(s, e) for s, e, _x in scan_placeholders(tpl)]
    assert spans == [(0, 8)], f"引擎 span 变了：{spans}"

    # 补引号必须**恰好**包住那一个占位符（不能把后面的 `"a": 1}` 吞进去）。
    # 判据：补引号后，**引擎 span 的结束位置**处必须已经出了补引号产生的引号
    # —— 即占位符之后的尾段内容**不在**补引号的引号内。
    # 修好后这类模板的补引号结果**不是**合法 JSON → 上层 fail-closed 报错
    # （安全）；关键是**不能**是「整个 body 变成一个字符串」。
    repaired = _quote_bare_placeholders(tpl)
    span_end = spans[0][1]
    # 补引号把 `${...}` 换成了 `"${...}"`（长度 +2）→ span 结束位置后移 2
    quoted_span_end = span_end + 2
    # 该位置往后应当是**尾段的开头**（`"a": 1}`），而不是引号内部的内容
    assert repaired[quoted_span_end:].startswith('"a": 1}'), (
        f"补引号把占位符以外的内容一起吞进了引号：{repaired!r}"
    )
    # 且不能是「整个 body 变成一个字符串」
    try:
        parsed = _json.loads(repaired)
    except Exception:
        return  # 解析失败 → 上层 fail-closed（安全）
    assert not isinstance(parsed, str), (
        f"补引号把整个 body 吞成了顶层字符串：{repaired!r}"
    )
