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
    """面板「试运行」用的请求上下文。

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
    ctx = _ctx()
    for e in list_functions("context"):
        render_text(e["example"], ctx)  # 渲染失败直接抛，测试即红


def test_every_directive_example_is_valid_json():
    for e in list_functions("directive"):
        try:
            json.loads(e["example"])
        except json.JSONDecodeError as ex:
            pytest.fail(f"{e['name']} 的示例不是合法 JSON：{ex}\n{e['example']}")


def test_directive_entries_are_snippets_and_context_are_expr():
    """`kind` 决定前端给不给「试运行 / 插入」按钮，标错了就是给错按钮。"""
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
    for e in list_functions("directive"):
        if "$switch" in e["name"]:
            assert isinstance(json.loads(e["example"])["$switch"], list), e["example"]