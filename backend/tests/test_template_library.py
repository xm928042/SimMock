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


def test_every_context_entry_renders():
    """填满的上下文下逐条真渲染（示例取值正确）。"""
    ctx = _ctx()
    for e in list_functions("context"):
        render_text(e["example"], ctx)  # 渲染失败直接抛，测试即红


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


def test_directive_entries_are_snippets_and_context_are_expr():
    """`kind` 决定前端给不给「试运行 / 插入」按钮，标错了就是给错按钮。"""
    assert list_functions("directive"), "directive 分类还没注册，用例正在空转"
    for e in list_functions("directive"):
        assert e["kind"] == "snippet", e["name"]
    for e in list_functions("context"):
        assert e.get("kind", "expr") == "expr", e["name"]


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