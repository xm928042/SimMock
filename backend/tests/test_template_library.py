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
import re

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

    body 里放 `rows` 而不是 `items`：**2026-10-16 之前**字段名叫 `items` 会撞上
    `dict.items` 绑定方法（点号访问取到的是方法不是值，`repeat` 直接报
    「参数必须是整数或数组，收到 builtin_function_or_method」）；现在字段优先已
    上移到求值层，两种名字都能跑，这里保留 `rows` 只是不想无谓地改期望值。
    """
    return build_default_context(
        method="POST", path="/orders/42", headers={"X-Vip": "true"},
        query={"plan": "pro"},
        body='{"amount": 99, "rows": [{"name": "a"}, {"name": "b"}]}',
        client_ip="1.2.3.4", path_params={"id": "42"},
        vars={"global": {"base_url": "https://x"}},
    )


def _panel_default_ctx():
    """面板「试运行」在**用户什么都没填**时真正发出的上下文。

    取自 `frontend/.../workbench/ExampleEditor.vue:1335-1343` 的 `requestCtx`
    初始值：method/path 跟随所属接口（无接口时 GET /demo），其余全空 ——
    `headers:{}`、`query:{}`、`path_params:{}`、`body:''`、`client_ip:''`。
    `/template/try` 的 `_RequestCtx` **连 `vars` 字段都没有**，所以全局变量 /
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
    assert len(list_functions("context")) >= 13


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
    "vars.global.x": "https://x",  # vars={"global": {"base_url": "https://x"}}
}
# 刻意**不在** `_EXPECTED` 里的几条（都是「填满上下文里也拿不到真实值」，
# 不是漏登记）：
# - `request.form`         —— `_ctx()` 的 body 是 JSON 不是表单，且没有 username 字段，
#                            取到的必然是兜底值 'N/A'；
# - `vars.interface.x`     —— `_ctx()` 没造接口级变量，恒为兜底值 'N/A'
#                            （interface 是接口级命名空间，与 global 分层，见 manual.py）；
# - `vars.<自定义>.x`      —— `_ctx()` 里没有 `my_ns` 命名空间，恒为兜底值 'N/A'。
# 这几条的拼写正确性由「面板默认上下文」那条用例 + 人工过一遍 description 保证；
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
    """`kind="snippet"` 决定前端**两个按钮都不给**，标错了就是给错按钮。

    ⚠️ 这条**只钉后端这一半**。真正把它落成「不渲染按钮」的是前端的
    `FunctionLibrary.vue`，由 `frontend/scripts/function-library-snippet.test.mts`
    守住 —— 后端测试碰不到那段模板，两边都要有才闭环。第三层「序列化后
    `kind` 还在不在」由 `test_template_tools.py::test_functions_passes_kind_through_to_the_wire`
    守（响应体一旦套上漏字段的 `response_model`，`kind` 会被静默丢掉）。

    另有 **385 条**存量条目**没有** `kind` 键（346 条由 `faker_doc.py` 批量生成，
    其余 39 条手写在 `manual.py` 里），前端读侧必须按缺省当 expr。
    `test_context_entries_are_expr` 与前端守卫的 1.3 / 5.6 一起守着那个缺省路径。
    """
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
    """`${repeat(...)}` 的循环体变量必须写出来，否则用户写了 `${index}` 不知道从哪来。

    元组里的 5 个词与 `_LOOP_VARS` **逐字对应** —— `index1` 也在承诺范围内，
    漏掉它就会出现「文档说有、说明里没写、守卫也没查」的三方不一致。
    """
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        if "repeat" in e["name"]:
            for v in ("index", "index1", "total", "first", "last"):
                assert v in e["description"], f"{e['name']} 的说明里没有 {v}"


# 控制指令的期望输出，表与 `_EXPECTED` 同构：**全部是实跑 `_ctx()` 打印出来的**，
# 不是照着示例推的。
#
# 为什么必须钉死取值 —— 只断言「渲染出了非空结果」时，下面这类 mutant 全部存活：
# - `${index1}` 改成 `${total}`：3 行变成 `{"rows": [2, 2]}`，**非空、语法合法、
#   不报错**，但语义完全错（用户以为在拿序号，实际拿到总数）；
# - `as='x'` 示例的下标改成点号（`rows` 不撞 dict 方法名，两种写法都跑得通）：
#   输出一模一样，示例却不再演示 description 强调的「撞方法名时必须用下标」。
#
# 前者只有钉取值才杀得掉；后者要靠示例源码本身的形状（见下 `_SUBSCRIPT_EXAMPLE`）。
_DIRECTIVE_EXPECTED = {
    "$if": '{"tier": "vip"}',        # headers={"X-Vip": "true"} → 命中 $then
    "$switch": '{"limit": 100}',     # query={"plan": "pro"} → 命中第一个分支
    "$raw": '{"literal": "${not_rendered}"}',
    "${repeat(n)}": '{"items": [{"i": 0}, {"i": 1}, {"i": 2}]}',   # index 0 起，共 3 次
    "${repeat(arr, as='x')}": '{"rows": ["a", "b"]}',   # body 里 rows 长度 2
    "${repeat(arr)}": '{"rows": [1, 2]}',              # 同上，取 index1（1 起）
    "$${ 转义": '{"literal": "${not_a_placeholder}"}',
}
# `$set` 只能正则匹配：示例里是 `${random_int(1, 5)}`，每次渲染都不同。
# 范围不是拍脑袋的 —— `random_int` 实现是 `random.randint(min, max)`
# （`app/template/functions/random_fns.py:10-14`，**闭区间** [min, max]），
# 且实测 200 次恰好落在 1~5 五个值上、与闭区间一致。
#
# ⚠️ 这个 `[1-5]` 与示例源码里的 `random_int(1, 5)` **只靠这条注释绑定**，
# 没有代码层面的关联。**改示例的 `random_int` 参数必须同步改这里**，
# 否则这条用例会红（方向是安全的：变红而非静默变绿）。
_SET_PATTERN = re.compile(r'^\{"count": [1-5]\}$')
# `as='x'` 那条示例必须用**下标**取数组 —— 现在这是**文档选择**，不是必需：
# 撞名时点号也能用了（字段优先，2026-10-16 起）。保留下标是因为它是通用写法
# （key 含 `-` / 空格时只能下标），示例顺带演示它仍有价值。
_SUBSCRIPT_EXAMPLE = "${repeat(request.json['rows'], as='it')}"


def test_every_directive_example_renders_in_template():
    """合法 JSON 只是底线 —— 示例还要真的渲染出**正确**的东西。

    用 `render_json` 走完整 AST 遍历，覆盖 `$set` / `$if` / `$switch` /
    `$repeat` 的结构处理。`json.loads` 只能验语法，验不了「指令名字写错了
    没有」—— 把 `$raw` 拼成 `$raww` 它照样是合法 JSON，只是不生效。

    上下文沿用 `_ctx()`（与简报里内联的那份逐字段相同）：body 里带 `rows`
    字段，示例演示下标取数组。
    ⚠️ 这条注释原来写的理由是「`items` 撞 `dict.items` 绑定方法，点号写法会报
    「repeat 参数必须是整数或数组」」——**2026-10-16 起已不成立**（字段优先搬到
    求值层后点号也能取到字段值）。保留下标是文档选择，不是必需。

    ⚠️ 这里守的是**渲染语义**，不是面板「试运行」。面板「试运行」走的是
    `unwrapTemplateExpr` → `/template/try` → `eval_expression`，那 8 条示例
    全是合法 Python dict 字面量，会**求值成功并原样回显未渲染的模板**
    （实测 8/8 ok=true，`$if` 那条还会显示 `$then` / `$else` 这种真实结果里
    不存在的键）。所以**隐藏按钮是唯一防线**，见 `manual.py` 的
    `_DIRECTIVE_ENTRIES` 区块注释；不要指望那里「优雅报错」。
    """
    from app.template.json_ast import render_json

    ctx = _ctx()
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        out = render_json(e["example"], ctx)
        # ⚠️ `"null"` 必须在黑名单里：顶层条件不成立时 `render_json` 返回的是
        # 字符串 "null"（`json_ast.py:332-334`，_REMOVE → JSON null），
        # **不是** "{}"。漏了它，「把 $if 条件改成恒假 / 删掉 $else」这种
        # 最贴近真实编辑事故的 mutant 会静默存活。
        assert out.strip() not in ("", "{}", "null"), f"{e['name']} 渲染出空结果: {e['example']}"


def test_every_directive_example_renders_expected_value():
    """「渲染出非空结果」仍不够 —— 必须钉死**取值**，否则语义错也全绿。

    典型 mutant：`${repeat(arr)}` 的循环体里把 `${index1}` 改成 `${total}`，
    输出从 `{"rows": [1, 2]}` 变成 `{"rows": [2, 2]}` —— 非空、合法、不报错，
    但用户以为在拿序号、实际拿到总数。这类 bug 只有取值守卫杀得掉。
    """
    from app.template.json_ast import render_json

    ctx = _ctx()
    # ⚠️ 断言放在**循环之前**：分类没注册时 list_functions("directive") 是空列表，
    # 循环体一次都不执行，for 里的 `name in _DIRECTIVE_EXPECTED` 断言同样不执行 ——
    # 写进循环体等于没写，用例会静默通过。理由同本文件其它 directive 用例。
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        out = render_json(e["example"], ctx).strip()
        name = e["name"]
        if name == "$set":
            # 唯一的随机条目：示例用 random_int(1, 5)，闭区间，值必然是 1~5。
            assert _SET_PATTERN.match(out), (
                f"$set 应渲染成 {{\"count\": 1..5}}（random_int 是闭区间），实得 {out!r}"
            )
            continue
        assert name in _DIRECTIVE_EXPECTED, (
            f"{name} 不在 _DIRECTIVE_EXPECTED 里 —— 新增 directive 条目请一并登记期望值，"
            f"否则它不受取值守卫保护"
        )
        assert out == _DIRECTIVE_EXPECTED[name], (
            f"{name} 渲染成 {out!r} 而不是 {_DIRECTIVE_EXPECTED[name]!r}"
            f"（示例：{e['example']}）"
        )


def test_as_example_demonstrates_subscript_access():
    """`as='x'` 那条示例必须用下标取数组，否则它没在教用户该用的写法。

    光靠取值守卫杀不掉这个 mutant：`rows` 不撞 dict 方法名，点号与下标
    渲染结果一模一样，示例却悄悄从「示范下标」退化成「示范点号」。
    """
    ex = next(e for e in list_functions("directive") if e["name"] == "${repeat(arr, as='x')}")
    assert _SUBSCRIPT_EXAMPLE in ex["example"], (
        f"示例应演示下标写法 {_SUBSCRIPT_EXAMPLE}，实得 {ex['example']}"
    )