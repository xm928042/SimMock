"""函数库面板新增分类（上下文变量 / 控制指令）的守卫。

这两个分类是 2026-10-10 加的：手册 §7 一直在教 `${request.*}`、`$if`、
`${repeat(...)}`，但函数库里一条都没有 —— 用户看得见语法却没法一键插入。

这里守两件事：
1. 每条上下文变量的示例**真的能渲染**（挡住「手册/面板教了个调不通的写法」）
2. 每条控制指令的示例**是合法 JSON**（控制指令是 JSON 结构级的，写坏了
   用户粘进模板才发现）
"""

from __future__ import annotations

import json

import pytest

from app.template.context import build_default_context
from app.template.engine import render_text
from app.template.manual import list_categories, list_functions


def _ctx():
    """一份**手工填满**的请求上下文：字段齐全，用来证明示例在「有数据」时也对。

    ⚠️ 别把它当成面板「试运行」的真实上下文 —— 面板抽屉底部的「模拟请求
    上下文」默认是空的（`headers:{}, query:{}, path_params:{}, body:''`，
    见 `frontend/src/components/workbench/ExampleEditor.vue:1335-1343`），
    真实默认值由 `_panel_default_ctx()` 守。两者都要过：填满的过说明示例
    取值正确，空的过说明卡片点「试运行」不会报错。

    body 里放 `rows` 而不是 `items`：字段名叫 `items` 会撞上 `dict.items`
    绑定方法，点号访问取到的是方法不是值（实测 `repeat` 直接报
    「参数必须是整数或数组，收到 builtin_function_or_method」）。
    """
    return build_default_context(
        method="POST", path="/orders/42", headers={"X-Vip": "true"},
        query={"plan": "pro"},
        body='{"amount": 99, "rows": [{"name": "a"}, {"name": "b"}]}',
        client_ip="1.2.3.4", path_params={"id": "42"},
        vars={"project": {"base_url": "https://x"}},
    )


def _panel_default_ctx():
    """面板「试运行」在**用户什么都没填**时真正发出的上下文。

    取自 `frontend/.../workbench/ExampleEditor.vue:1335-1343` 的 `requestCtx`
    初始值：method/path 跟随所属接口（无接口时 GET /demo），其余全空 ——
    `headers:{}`、`query:{}`、`path_params:{}`、`body:''`、`client_ip:''`。
    `/template/try` 的 `_RequestCtx` **连 `vars` 字段都没有**，所以项目变量 /
    数据银行变量在这份上下文里恒为空。

    这份上下文守的是「点一下卡片上的『试运行』会不会报错」—— 报的那句
    「请确认变量名拼写正确」是误导：拼写是对的，是上下文没填。

    ⚠️ **手抄警告**：前端改了 `ExampleEditor.vue` 的 `requestCtx` 初始值，
    这里**不会自动跟着变**，守门会静默退化成「看着有守卫、其实没盖住」。
    改那边就回来同步改这 7 个值。
    """
    return build_default_context(
        method="GET", path="/demo",
        headers={}, query={}, body="",
        path_params={}, client_ip="",
    )


def test_context_and_directive_categories_registered():
    keys = [c["key"] for c in list_categories()]
    assert "context" in keys
    assert "directive" in keys


def test_context_entries_are_non_empty():
    assert len(list_functions("context")) >= 14


def test_context_entries_have_example_without_dollar_wrapper():
    """示例必须是能直接插进模板的 `${...}` 字面量。"""
    for e in list_functions("context"):
        assert e["example"].startswith("${"), e["name"]
        assert e["example"].endswith("}"), e["name"]


# `_EXPECTED` 里的值**全部是实跑 `_ctx()` 打印出来的**，不是照着示例推的。
# 收录标准：这条示例在填满的 `_ctx()` 下**必须取到真实值**，而不是 `default()`
# 的兜底值。
#
# 为什么必须钉死取值，而不只是「渲染不抛异常」：示例统一加了 `default()` 兜底
# （为了面板默认空上下文下点「试运行」不报错），代价是**字段名拼错会被静默兜底** ——
# `default(request.query.plna, 'N/A')` 返回 'N/A'，渲染成功、测试全绿，
# 而卡片上的「试运行」也只显示兜底值，用户看不出字段名拼错了。
# 只有把「取到的是真实值」钉成断言，拼写错误才重新变得可检出。
_EXPECTED = {
    "request.method": "POST",
    "request.path": "/orders/42",
    "request.client_ip": "1.2.3.4",
    "request.headers": "true",      # headers={"X-Vip": "true"}
    "request.query": "pro",         # query={"plan": "pro"}
    "request.body": '{"amount": 99, "rows": [{"name": "a"}, {"name": "b"}]}',
    "request.json": "99",           # body 里 amount=99（渲染成字符串，见下）
    "request.body_json": "99",      # 同上，body_json 是 json 的别名
    "path.x": "42",                 # path_params={"id": "42"}
    "path_params.x": "42",
    "vars.project.x": "https://x",  # vars={"project": {"base_url": "https://x"}}
}
# 刻意**不在** `_EXPECTED` 里的 3 条（都是「填满上下文里也拿不到真实值」，
# 不是漏登记）：
# - `request.form`         —— `_ctx()` 的 body 是 JSON 不是表单，且没有 username 字段，
#                            取到的必然是兜底值 'N/A'；
# - `vars.bank.x`          —— `_ctx()` 没造数据银行捕获值，恒为兜底值 'N/A'；
# - `vars.<自定义>.x`      —— `_ctx()` 里没有 `my_ns` 命名空间，恒为兜底值 'N/A'。
# 这 3 条的拼写正确性由「面板默认上下文」那条用例 + 人工过一遍 description 保证；
# 要让它们也进表，得往 `_ctx()` 里补造对应的数据。
#
# `request.json` / `request.body_json` 在这里是字符串 '99' 而不是数字 99：
# `render_text` 走文本插值，值一律字符串化（JSON 模式才保留原始类型）。
# 断言按实跑的字符串写，别想当然写成 99。


def test_every_context_entry_renders():
    """填满的上下文下逐条真渲染，且**关键条目必须取到真实值**。

    后半段（`_EXPECTED`）才是「示例取值正确」的真正守门；前半段只保证不抛异常。
    """
    ctx = _ctx()
    for e in list_functions("context"):
        got = render_text(e["example"], ctx)  # 渲染失败直接抛，测试即红
        if e["name"] in _EXPECTED:
            assert got == _EXPECTED[e["name"]], (
                f"{e['name']} 取到的是 {got!r} 而不是 {_EXPECTED[e['name']]!r}"
                f" —— 多半是 default() 把「字段名拼错」静默兜底了"
                f"（示例：{e['example']}）"
            )


def test_every_context_entry_renders_in_panel_default_context():
    """面板「试运行」的**默认（空）上下文**下逐条真渲染。

    这是「卡片点一下不报错」的守门。缺了它，示例只要在填满的上下文里能跑
    就会被判合格 —— 可用户看到的第一屏就是空上下文，点「试运行」得到的却是
    「变量未定义：请确认变量名拼写正确」，而拼写并没有错。
    """
    ctx = _panel_default_ctx()
    for e in list_functions("context"):
        render_text(e["example"], ctx)  # 渲染失败直接抛，测试即红


def test_every_directive_example_is_valid_json():
    # ⚠️ 断言放在**循环之前**：分类没注册时 list_functions("directive") 是空列表，
    # 循环体一次都不执行 —— 写进循环体里的断言同样不会执行，等于没写，
    # 用例会静默通过。分类名拼错正是要在这里被拦下的情况。
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        try:
            json.loads(e["example"])
        except json.JSONDecodeError as ex:
            pytest.fail(f"{e['name']} 的示例不是合法 JSON：{ex}\n{e['example']}")


def test_directive_entries_are_snippets():
    """`kind` 决定前端给不给「试运行 / 插入」按钮，标错了就是给错按钮。"""
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        assert e["kind"] == "snippet", e["name"]


def test_context_entries_are_expr():
    """context 条目必须逐条显式写 `kind="expr"`。

    用 `e["kind"]` 而不是 `e.get("kind", "expr")`：缺键就该红，`.get` 的默认值
    会把「漏写 kind」悄悄判成 expr，正是 manual.py 注释里警告的那种退化。

    从 `test_directive_entries_are_snippets` 里拆出来单独跑：那个用例开头有
    「directive 没注册就红」的防静默断言，任务 5 落地前它总是先在那里红掉，
    context 这段根本执行不到 —— 合在一起等于这段守卫今天是死的。
    """
    for e in list_functions("context"):
        assert e["kind"] == "expr", e["name"]


def test_then_and_else_have_no_standalone_entries():
    """`{"$else": {...}}` 单独写会**静默渲染成 `{}`**，不能作为可插入条目教出去。

    依据 `json_ast.py:243-247`：`_RESERVED_KEYS` 在普通字段循环里被 continue
    跳过，不报错、什么都不出 —— 比报错更危险。
    """
    names = {e["name"] for e in list_functions("directive")}
    assert "$then" not in names
    assert "$else" not in names
    assert any("$if" in n for n in names), "应保留 $if 条目"


def test_switch_example_is_an_array():
    """`$switch` 的值必须是数组，对象写法会被 `switch_must_be_list` 拒。"""
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        if "$switch" in e["name"]:
            assert isinstance(json.loads(e["example"])["$switch"], list), e["example"]


def test_directive_entries_are_non_empty():
    """防「分类没注册 → 循环体一次都不跑 → 下面所有断言假绿」。"""
    assert len(list_functions("directive")) >= 8


def test_repeat_examples_mention_loop_vars():
    """`${repeat(...)}` 的循环体变量必须写出来，否则用户写了 `${index}` 不知道从哪来。"""
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        if "repeat" in e["name"]:
            for v in ("index", "total", "first", "last"):
                assert v in e["description"], f"{e['name']} 的说明里没有 {v}"


def test_every_directive_example_renders_in_template():
    """合法 JSON 只是底线 —— 示例还要真的渲染得出东西。

    用 `render_json` 走完整 AST 遍历，覆盖 `$set` / `$if` / `$switch` /
    `$repeat` 的结构处理。`json.loads` 只能验语法，验不了「指令名字写错了
    没有」—— 把 `$raw` 拼成 `$raww` 它照样是合法 JSON，只是不生效。

    上下文沿用 `_ctx()`（与简报里内联的那份逐字段相同）：body 里特意带了
    `rows` 字段 —— 数组字段名如果叫 `items`，点号写法会撞上 `dict.items`
    绑定方法（实测报「repeat 参数必须是整数或数组，收到
    builtin_function_or_method」），示例必须演示下标写法。

    注意：控制指令示例引用的是 `request.headers['X-Vip']` /
    `request.query.plan` / `request.json['rows']` 这些**只在填满上下文里
    才存在**的字段。这里只守「示例本身能渲染出非空结果」；面板默认空上下文
    下会渲染成 fallback/被移除，那不是缺陷 —— snippet 类卡片本就不给
    「试运行」按钮（前端按 `kind` 隐藏）。
    """
    from app.template.json_ast import render_json

    ctx = _ctx()
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        out = render_json(e["example"], ctx)
        assert out.strip() not in ("", "{}"), f"{e['name']} 渲染出空对象: {e['example']}"