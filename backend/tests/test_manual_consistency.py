"""手册-实现一致性守卫测试。

背景（2026-08-29 评审发现）：手册第 7 章曾长期教一种与引擎不符的指令语法
（$cases 对象写法、$repeat 对象写法、$if 里包 ${...}），按手册写模板必然
渲染失败。本文件是"以引擎为唯一真相"的守卫：

1. render_guard：手册第 7 章的每个指令示例必须能用引擎真实渲染通过
   （示例模板直接从 user-manual.md 提取，改手册而不改引擎时这里会红）
2. forbid_legacy：手册里禁止再出现历史错误语法模式
3. require_new：手册里必须包含正确语法的关键特征

新增/修改手册示例时的规矩：改了手册 → 跑本测试；改了引擎 → 也跑本测试。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.template.context import build_default_context
from app.template.engine import render_text
from app.template.errors import TemplateRenderError
from app.template.json_ast import render_json

MANUAL = Path(__file__).resolve().parents[2] / "docs" / "user-manual.md"

# ---------------------------------------------------------------------------
# 1) render_guard：从手册里提取的第 7 章模板示例 + 对应请求上下文
# ---------------------------------------------------------------------------

BODY_DEMO = '{"user": {"id": "u-1", "vip": true}, "amount": 99}'
BODY_SKUS = '{"skus": [{"name": "A"}, {"name": "B"}]}'


def _ctx(**kw) -> dict:
    """构造覆盖手册示例所需字段的富上下文。"""
    base = dict(
        method="POST",
        path="/orders",
        headers={"X-User-Id": "u-123", "X-Vip": "true", "Content-Type": "application/json"},
        query={"plan": "pro", "version": "2"},
        body=kw.pop("body", BODY_DEMO),
        path_params={"id": "42"},
        client_ip="10.0.0.1",
    )
    base.update(kw)
    # vars 默认样本：覆盖手册 7.9 的 ${vars.project.*} / ${vars.bank.*} 示例
    base.setdefault(
        "vars",
        {"bank": {"ok": 1, "token": "tk"}, "project": {"env_name": "staging"}},
    )
    return build_default_context(**base)


# (名字, 模板字符串, 期望输出(json.loads 后)或 None 表示只要求渲染成功, 上下文覆盖项)
RENDER_CASES = [
    (
        "7.1 表达式",
        json.dumps(
            {
                "user_id": "${request.headers['X-User-Id']}",
                "amount": "${request.json['amount']}",
                "at": "${request.query.version}",
            }
        ),
        {"user_id": "u-123", "amount": 99, "at": "2"},
        {},
    ),
    (
        "7.2 request.json 点号与下标",
        json.dumps(
            {
                "echo_id": "${request.json.user.id}",
                "echo_vip": "${request.json.user.vip}",
                "amount": "${request.json['amount']}",
                "body_len": "${len(request.body)}",
            }
        ),
        None,  # body_len 依赖 json.dumps 的确切长度，只要求渲染成功
        {},
    ),
    (
        "7.2 body_json 别名",
        json.dumps({"id": "${request.body_json.user.id}"}),
        {"id": "u-1"},
        {},
    ),
    (
        "7.3 $set + repeat(n)",
        json.dumps(
            {
                "$set": {"n": "${3}"},
                "count": "${n}",
                "list": ["${repeat(n)}", {"index": "${index}"}],
            }
        ),
        {"count": 3, "list": [{"index": 0}, {"index": 1}, {"index": 2}]},
        {},
    ),
    (
        "7.4 $if/$then/$else（裸表达式）",
        json.dumps(
            {
                "$if": "request.headers['X-Vip'] == 'true'",
                "$then": {"tier": "vip", "discount": 0.2},
                "$else": {"tier": "normal", "discount": 0},
            }
        ),
        {"tier": "vip", "discount": 0.2},
        {},
    ),
    (
        "7.4 $if 为假走 $else",
        json.dumps(
            {
                "$if": "request.headers['X-Vip'] == 'false'",
                "$then": {"tier": "vip"},
                "$else": {"tier": "normal"},
            }
        ),
        {"tier": "normal"},
        {},
    ),
    (
        "7.5 $repeat 固定次数",
        json.dumps({"items": ["${repeat(3)}", {"id": "${index}"}]}),
        {"items": [{"id": 0}, {"id": 1}, {"id": 2}]},
        {},
    ),
    (
        "7.5 $repeat 遍历数组 as",
        json.dumps(
            {"items": ["${repeat(request.json.skus, as='s')}", {"name": "${s.name}", "seq": "${index1}"}]}
        ),
        {"items": [{"name": "A", "seq": 1}, {"name": "B", "seq": 2}]},
        {"body": BODY_SKUS},
    ),
    (
        "7.6 $switch 数组分支",
        json.dumps(
            {
                "$switch": [
                    {"$if": "request.query.plan == 'free'", "$then": {"limit": 10}},
                    {"$if": "request.query.plan == 'pro'", "$then": {"limit": 100}},
                    {"$if": "request.query.plan == 'vip'", "$then": {"limit": 1000}},
                    {"$else": {"limit": 0}},
                ]
            }
        ),
        {"limit": 100},
        {},
    ),
    (
        "7.6 $switch 全不中走 $else",
        json.dumps(
            {
                "$switch": [
                    {"$if": "request.query.plan == 'free'", "$then": {"limit": 10}},
                    {"$else": {"limit": 0}},
                ]
            }
        ),
        {"limit": 0},
        {"query": {"plan": "enterprise"}},
    ),
    (
        "7.9 vars.project 引用",
        json.dumps({"env": "${vars.project.env_name}"}),
        {"env": "staging"},
        {},
    ),
    (
        "7.9 vars.bank 引用（前置步骤捕获）",
        json.dumps({"ok": "${vars.bank.ok}"}),
        {"ok": 1},
        {},
    ),
    (
        "7.7 $raw",
        json.dumps({"desc": {"$raw": "使用 ${var} 表示占位符"}}),
        {"desc": "使用 ${var} 表示占位符"},
        {},
    ),
]


@pytest.mark.parametrize("name,template,expected,ctx_kw", RENDER_CASES, ids=[c[0] for c in RENDER_CASES])
def test_manual_chapter7_examples_render(name, template, expected, ctx_kw):
    """手册第 7 章每个模板示例必须能被引擎渲染（期望值则精确断言）。"""
    out = render_json(template, _ctx(**ctx_kw))
    got = json.loads(out)
    if expected is not None:
        assert got == expected, f"手册示例渲染结果与文档承诺不符: {got}"


def test_manual_text_mode_escape():
    """7.8 转义：$${ 输出字面 ${；单独 $ 原样通过。"""
    assert render_text("$${var}", _ctx()) == "${var}"
    assert render_text("price: $100", _ctx()) == "price: $100"
    assert render_text("$${a} and $${b}", _ctx()) == "${a} and ${b}"


def test_repeat_limit_guard():
    """7.5 上限：repeat 超过 10000 必须报 repeat_limit_exceeded 而不是卡死。"""
    with pytest.raises(TemplateRenderError) as ei:
        render_json('{"items": ["${repeat(10001)}", {"id": "${index}"}]}', _ctx())
    assert ei.value.code == "repeat_limit_exceeded"


def test_if_with_placeholder_wrapper_gets_guidance():
    """$if 里误包 ${...} 时，报错信息必须包含纠错引导（高频误用）。"""
    with pytest.raises(TemplateRenderError) as ei:
        render_json(
            json.dumps(
                {"a": {"$if": "${request.headers['X-Vip'] == 'true'}", "$then": 1}}
            ),
            _ctx(),
        )
    assert ei.value.code == "template_syntax_error"
    assert "${" in ei.value.message  # 引导文案里说明不要包 ${}


def test_manual_missing_key_reports_undefined_variable():
    """手册 §7.4/§7.6：条件引用的字段缺失时报 undefined_variable，不走 $else。

    回归锚点：手册曾写"不传 plan 走 $else"，引擎实测为抛错（任务 6 修正）。
    """
    with pytest.raises(TemplateRenderError) as ei:
        render_json(
            json.dumps(
                {
                    "$switch": [
                        {"$if": "request.query.plan == 'free'", "$then": {"limit": 10}},
                        {"$else": {"limit": 0}},
                    ]
                }
            ),
            _ctx(query={}),
        )
    assert ei.value.code == "undefined_variable"
    with pytest.raises(TemplateRenderError) as ei2:
        render_json(
            json.dumps(
                {
                    "$if": "request.headers['X-Vip'] == 'true'",
                    "$then": {"tier": "vip"},
                    "$else": {"tier": "normal"},
                }
            ),
            _ctx(headers={}),
        )
    assert ei2.value.code == "undefined_variable"


def test_manual_null_subfield_reports_undefined_variable():
    """手册 §7.2：body 非 JSON 时 request.json 为 null，对 null 取子字段报 undefined_variable。

    回归锚点：手册曾写"访问子字段也是 null（不报错）"，引擎实测为抛错（final 修复，
    `render_json('{"a": "${request.json.user.id}"}', body 非 JSON 上下文)` →
    `undefined_variable: 'None' has no attribute 'user'`）。缺字段用 default() 兜底。
    """
    with pytest.raises(TemplateRenderError) as ei:
        render_json('{"a": "${request.json.user.id}"}', _ctx(body="not-json{{{"))
    assert ei.value.code == "undefined_variable"


def test_manual_default_workaround_for_missing_key():
    """手册 §7.4/§7.6 推荐写法：default() 给缺省后缺字段可正常走分支。"""
    out = render_json(
        json.dumps(
            {
                "$switch": [
                    {"$if": "default(request.query.plan, '') == 'free'", "$then": {"limit": 10}},
                    {"$else": {"limit": 0}},
                ]
            }
        ),
        _ctx(query={}),
    )
    assert json.loads(out) == {"limit": 0}


# ---------------------------------------------------------------------------
# 2) 手册文本的静态防漂移：错误语法禁止再现，正确语法必须存在
# ---------------------------------------------------------------------------

def test_manual_forbids_legacy_syntax():
    """历史上手册教过的错误写法，禁止再次出现在手册里。

    反例行（含"错误"二字的警示说明）会被排除——它们是刻意引用来说明
    "不要这么写"的；真正要拦的是把错误语法当成正确写法教给用户。
    """
    text = MANUAL.read_text(encoding="utf-8")
    # 排除反例警示行后，再检查错误模式
    lines = [
        ln
        for ln in text.splitlines()
        if "错误" not in ln and "禁止" not in ln and "不要" not in ln
    ]
    scrubbed = "\n".join(lines)
    forbidden = [
        ("$cases 对象写法", re.compile(r'"\$cases"')),
        ("$default 对象写法", re.compile(r'"\$default"')),
        ('$repeat 对象写法', re.compile(r'\{"\$repeat"')),
        ("$if 包 ${} 的示例", re.compile(r'"\$if": "\$\{')),
    ]
    for label, pattern in forbidden:
        assert not pattern.search(scrubbed), f"手册中出现了历史错误语法：{label}"


def test_manual_contains_correct_switch_and_repeat():
    """正确语法的关键特征必须存在于手册（防止被改丢）。"""
    text = MANUAL.read_text(encoding="utf-8")
    required = [
        ("数据银行四 Tab 说明", "四个 Tab"),
        ("AI 会话式说明", "会话"),
        ("$switch 数组形式", '"$switch": ['),
        ("$switch 分支 $if/$then", '{"$if": "'),
        ("$repeat 数组首元素形式", '["${repeat('),
        ("request.json 引用", "request.json."),
        ("body_json 别名", "request.body_json"),
    ]
    for label, needle in required:
        assert needle in text, f"手册缺少正确语法说明：{label}"


# ---------------------------------------------------------------------------
# 3) 上下文变量守卫：手册 §7.2 教的写法必须真的能跑
# ---------------------------------------------------------------------------


def _probe_contexts() -> list[tuple[str, dict]]:
    """§7.2 表格里可能出现的两类请求场景，各给一份上下文。

    守卫的职责是「手册教的上下文变量写法必须真的能跑」，不是「把表里每一格
    都当断言」：`request.form.*` 只在表单请求里有值（引擎的 form 是拿
    parse_qs 解析 body 得到的，JSON body 下必然取不到），这是正常的请求语义、
    不是手册写错。所以这里给一份 JSON 请求 + 一份表单请求，任一能跑通即算
    该写法有效；两种都不通，才是真的教错了（比如裸 `client_ip`）。
    """
    return [
        ("json", _ctx()),
        (
            "form",
            _ctx(
                body="foo=1&amount=99",
                headers={"X-Vip": "true", "Content-Type": "application/x-www-form-urlencoded"},
            ),
        ),
    ]


# 表里的占位符 → 上下文里真实存在的键。`X-Xxx` 是头名占位符，`foo` 是
# 「用户自己的字段名」占位符；不替换的话测到的是「字段缺失」而不是「写法对不对」。
_PLACEHOLDER_SUBS = [
    (re.compile(r"'X-Xxx'"), "'X-Vip'"),  # headers 头名占位符
    (re.compile(r"\bquery\.foo\b"), "query.plan"),  # 查询参数占位符 → 上下文里的 plan
]


def test_manual_documented_context_vars_render():
    """手册 §7.2 表格里出现的每个上下文变量都要能真实渲染。

    2026-10-10 实测事故：手册把调用方 IP 写成裸 `client_ip`，而 `context.py`
    一直只把它挂在 `request.client_ip` 下面 —— 用户照抄直接报「变量未定义」。
    这类错误没有任何现有测试能抓到：markdown 里的表格从来没人解析。
    """
    manual = MANUAL.read_text(encoding="utf-8")
    assert "### 7.2 请求上下文" in manual, "手册缺少 §7.2 请求上下文 章节"
    # 只取 §7.2 请求上下文那张表的「表达式」列（每行首列反引号里的内容）
    section = manual.split("### 7.2 请求上下文")[1].split("### 7.3")[0]
    exprs = re.findall(r"^\| `([^`]+)` \|", section, re.M)
    assert exprs, "§7.2 的上下文变量表没解析出任何表达式（表格结构变了？）"

    for expr in exprs:
        probe = expr
        for pattern, repl in _PLACEHOLDER_SUBS:
            probe = pattern.sub(repl, probe)
        errors = []
        for scenario, ctx in _probe_contexts():
            try:
                render_text("${" + probe + "}", ctx)
                break
            except Exception as e:  # noqa: BLE001 — 任何失败都算该写法不可用
                errors.append(f"[{scenario}] {type(e).__name__}: {e}")
        else:
            pytest.fail(
                f"手册 §7.2 教的 `{probe}`（原文 `{expr}`）渲染失败：\n  "
                + "\n  ".join(errors)
            )
