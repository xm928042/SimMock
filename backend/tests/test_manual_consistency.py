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
    # vars 默认样本：覆盖手册 7.9 的 ${vars.global.*} / ${vars.interface.*} 示例。
    # 两个命名空间**都要给**（2026-10-14 三期 Task 12）：接口级那条示例只给 global
    # 的话，渲染守卫测到的是「字段缺失」而不是「写法对不对」——那种红是噪音。
    base.setdefault(
        "vars",
        {
            "global": {"ok": 1, "token": "tk", "env_name": "staging"},
            "interface": {"itok": "i-1", "token": "tk"},
        },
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
        "7.9 vars.global 引用",
        json.dumps({"env": "${vars.global.env_name}"}),
        {"env": "staging"},
        {},
    ),
    (
        "7.9 vars.global 引用（前置步骤捕获）",
        json.dumps({"ok": "${vars.global.ok}"}),
        {"ok": 1},
        {},
    ),
    (
        "7.9 vars.interface 引用（接口级捕获）",
        json.dumps({"tok": "${vars.interface.itok}"}),
        {"tok": "i-1"},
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
        # 三期 Task 12：legacy 命名空间与 legacy scope 的**教学口径**零残留。
        # 这四个字面量今天在手册里是"教用户这么写"（响应头前缀清单、命名对照表、
        # scope 落库口径），而代码里它们**一个都不存在** —— 照抄必报「变量未定义」。
        # 真跑/预览的报错文案会指路到新写法，所以手册不必、也不许再复述旧写法
        # （这正是"教了却 undefined"的成因，见三期对抗验证 13 条）。
        ("legacy 命名空间 vars.bank", re.compile(r"vars\.bank")),
        ("legacy 命名空间 vars.project", re.compile(r"vars\.project")),
        ("legacy scope=bank", re.compile(r"scope=bank")),
        ("legacy scope=project", re.compile(r"scope=project")),
    ]
    for label, pattern in forbidden:
        assert not pattern.search(scrubbed), f"手册中出现了历史错误语法：{label}"


def test_function_panel_entries_have_no_legacy_namespace():
    """函数库面板的条目文案（manual.py）同样不许再教旧命名空间。

    面板是**用户可见的教学面**，与手册是两份副本 —— 只改手册不改这里，用户从面板
    抄走的仍是跑不通的写法（历史事故：裸 `client_ip` 曾同时存在于手册、ai_knowledge
    与前端常量三处，前两轮只抓到两处）。这里扫的是 `list_functions()` 的**条目**
    （名字/签名/描述/示例），不是源码注释：注释里的迁移史注记是给后人看的，不该拦。
    """
    from app.template.manual import list_functions

    blob = json.dumps(list_functions(), ensure_ascii=False)
    assert "vars.interface" in blob and "vars.global" in blob, (
        "面板条目里找不到两个命名空间 —— 本用例的前提失效了（扫描面变了？）"
    )
    for pat in ("vars.bank", "vars.project", "scope=bank", "scope=project"):
        assert pat not in blob, f"函数库面板条目里出现了 legacy 写法：{pat}"


def test_manual_contains_correct_switch_and_repeat():
    """正确语法的关键特征必须存在于手册（防止被改丢）。"""
    text = MANUAL.read_text(encoding="utf-8")
    required = [
        ("数据银行两 Tab 说明", "抽屉只有两个 Tab"),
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
# 4) 上下文变量守卫：手册 §7.2 与 AI 知识卡片 7.2 教的写法必须真的能跑
# ---------------------------------------------------------------------------

# §7.2「上下文变量清单」有两个副本：docs/user-manual.md 的表格，和
# app/services/ai_knowledge.py 的内置知识卡片（anchor 7.2）。二者任一漂移，
# 用户照抄都会报「变量未定义」，所以两个来源都要校验。
#
# 取值说明：读的是 **内置条目 _BUILTIN_ENTRIES** 的正文，不是写死一份字符串。
# 因为 ai_knowledge._entries() 在手册文件存在时会用手册原文覆盖内置正文
# （开发环境恒成立），直接取 _entries() 等于又测了一遍手册、内置那份永远测不到；
# 而内置那份正是**部署环境没有手册文件时的兜底**，也是唯一会静默漂移的副本。
_CARD_ANCHOR = "7.2"
# 变量与数据银行那条卡片（2026-10-14 三期 Task 12 纳入守卫）。
# 它坏过一次且**没人发现**：卡片正文还在教 `scope=project` 落库 / `scope=bank`
# 仅本次请求，而代码里两个值都不存在（真值是 interface/global，且**两者都落库**）。
# 之所以没人发现，见 _knowledge_card_body 的取值说明。
_CARD_ANCHOR_NS = "7.9"

# 命名空间限定的表达式：request.x.y / path_params.id / vars.global.x
_NS_EXPR_RE = re.compile(r"\b(?:request|path_params|vars|path)(?:\.[A-Za-z_][A-Za-z0-9_]*)+(?:\['[^']*'\])?")
# default(...) 调用：卡片用它演示缺字段兜底，渲染时要整体求值而不是拆内层表达式
_DEFAULT_CALL_RE = re.compile(r"\bdefault\(([^()]*)\)")
# 表/卡片里的占位符 → 上下文里真实存在的键。不替换的话测到的是「字段缺失」
# 而不是「写法对不对」，那种红是噪音，会让人养成绕过测试的习惯。
_PLACEHOLDER_SUBS = [
    (re.compile(r"'X-Xxx'"), "'X-Vip'"),  # 头名占位符
    (re.compile(r"\bquery\.foo\b"), "query.plan"),  # 查询参数占位符 → 上下文里的 plan
    (re.compile(r"\bform\.foo\b"), "form.foo"),  # 表单占位符（表单上下文里真有 foo 键）
]
# 手册 §7.2 必须覆盖的上下文变量（前缀匹配：request.headers 命中 request.headers['X-Vip']）
_REQUIRED_CONTEXT_VARS = [
    "request.method",
    "request.path",
    "request.headers",
    "request.query",
    "request.body",
    "request.json",
    "request.body_json",
    "request.form",
    "path_params",
    "request.client_ip",
]


def _probe_contexts() -> list[tuple[str, dict]]:
    """§7.2 可能出现的两类请求场景，各给一份上下文。

    守卫的职责是「教的上下文变量写法必须真的能跑」，不是「把每一格都当断言」：
    `request.form.*` 只在表单请求里有值（引擎的 form 是拿 parse_qs 解析 body
    得到的，JSON body 下取不到），这是正常的请求语义、不是文档写错。所以给一份
    JSON 请求 + 一份表单请求，任一能跑通即算该写法有效；两种都不通才是真的教错了。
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


def _manual_section_7_2() -> str:
    """手册 §7.2 正文。split 的两个锚点都要先断言存在，否则改名后边界失效会
    静默吞进后续 6 章，报错完全误导（实测会解析出 438 条「表达式」）。"""
    manual = MANUAL.read_text(encoding="utf-8")
    assert "### 7.2 请求上下文" in manual, "手册缺少 §7.2 请求上下文 章节"
    assert "### 7.3" in manual, "手册缺少 ### 7.3 锚点（§7.2 边界会失效）"
    return manual.split("### 7.2 请求上下文")[1].split("### 7.3")[0]


def _manual_section_8() -> str:
    """手册第 8 章正文（到第 9 章为止）。锚点缺失先断言，否则边界静默失效。"""
    manual = MANUAL.read_text(encoding="utf-8")
    assert "## 8. 内置函数库" in manual, "手册缺少 ## 8. 内置函数库 章节"
    assert "## 9. 试一试抽屉" in manual, "手册缺少 ## 9 锚点（§8 边界会失效）"
    return manual.split("## 8. 内置函数库")[1].split("## 9. 试一试抽屉")[0]


def _knowledge_card_body(anchor: str = _CARD_ANCHOR) -> str:
    """ai_knowledge 里 anchor=<anchor> 的内置知识卡片正文（部署无手册时的兜底文案）。

    ⚠️ 取值方式**必须**是 `_BUILTIN_ENTRIES`：`_entries()` 在手册文件存在时用手册
    原文覆盖内置正文（开发环境恒成立），取它等于又测了一遍手册，内置那份永远测不到。
    """
    from app.services.ai_knowledge import _BUILTIN_ENTRIES

    bodies = [e["body"] for e in _BUILTIN_ENTRIES if e["anchor"] == anchor]
    assert len(bodies) == 1, f"内置知识卡片 anchor={anchor} 应恰好 1 条，实得 {len(bodies)}"
    return bodies[0]


def _llm_facing_card_body(anchor: str) -> str:
    """`_entries()` 里 anchor=<anchor> 的正文——**LLM 实际看到的那一份**。

    有手册文件时（开发 + 生产恒成立）这条路径用手册原文覆盖内置正文，并截断到
    700 字符（`ai_knowledge.py::_entries` 的 `body[:700]`）。所以新事实必须落在
    手册小节前部，否则「手册写了」不等于「LLM 看得到」。
    """
    from app.services.ai_knowledge import _entries

    bodies = [e["body"] for e in _entries() if e["anchor"] == anchor]
    assert len(bodies) == 1, f"`_entries()` 里 anchor={anchor} 应恰好 1 条，实得 {len(bodies)}"
    return bodies[0]


def _card_expressions(body: str) -> list[str]:
    """从知识卡片正文里抽出它教的表达式。

    卡片不是 markdown 表格，是要点式散文（`- request.query.foo：Query 参数`），
    所以用「命名空间限定」来识别；default(...) 整体取出单独渲染，其内层表达式
    不再重复抽（`default(request.json.x, 兜底值)` 的 x 本来就不存在，
    拆开渲染必然假红）。
    """
    covered = [m.span() for m in _DEFAULT_CALL_RE.finditer(body)]
    renderables = []
    for m in _DEFAULT_CALL_RE.finditer(body):
        first_arg = m.group(1).split(",")[0].strip()
        # 兜底值在卡片里是中文说明文字（"兜底值"），渲染时换成合法字面量
        renderables.append(f"default({first_arg}, '')")
    for m in _NS_EXPR_RE.finditer(body):
        if any(start <= m.start() < end for start, end in covered):
            continue
        renderables.append(m.group(0))
    return renderables


def _bare_context_var_hits(body: str, leaves: set[str]) -> list[tuple[str, str]]:
    """找出正文里**裸写**（没挂命名空间）的上下文变量名，返回 (名字, 上下文)。

    这是裸 `client_ip` 那类错的直接探针：靠 needles 只能发现「少写」，
    发现不了「写了个跑不通的名字」。已排除 `{id}` / 引号 / 括号包裹的用法——
    `/orders/{id}` 里的 id 是路径模板占位符，不是变量引用。
    """
    hits = []
    for leaf in sorted(leaves):
        pat = re.compile(r"(?<![\w.\-{(<\"'])" + re.escape(leaf) + r"\b")
        for m in pat.finditer(body):
            hits.append((leaf, body[max(0, m.start() - 16) : m.end() + 8]))
    return hits


def _assert_exprs_render(label: str, exprs: list[str]) -> None:
    """每个表达式都要在至少一份候选上下文里渲染通过。"""
    assert exprs, f"{label} 没解析出任何表达式（结构变了？）"
    contexts = _probe_contexts()
    for expr in exprs:
        probe = expr
        for pattern, repl in _PLACEHOLDER_SUBS:
            probe = pattern.sub(repl, probe)
        errors = []
        for scenario, ctx in contexts:
            try:
                render_text("${" + probe + "}", ctx)
                break
            except (TemplateRenderError, KeyError, TypeError, AttributeError) as e:
                errors.append(f"[{scenario}] {type(e).__name__}: {e}")
        else:
            pytest.fail(
                f"{label} 教的 `{probe}`（原文 `{expr}`）渲染失败：\n  " + "\n  ".join(errors)
            )


def test_manual_documented_context_vars_render():
    """手册 §7.2 表格 + AI 知识卡片 7.2，两者教的上下文变量都必须能真实渲染。

    2026-10-10 实测事故（两处）：
    - 手册 §7.2 把调用方 IP 写成裸 `client_ip`，而 context.py 只把它挂在
      `request.client_ip` 下 —— 用户照抄直接报「变量未定义」；
    - 同一份清单的第二个副本 ai_knowledge 内置卡片 7.2 犯了同样的错，
      且它是**部署环境无手册时的兜底文案**，手册改了它不会跟着改。

    这类错误没有任何现有测试能抓到：markdown 里的表格从来没人解析，
    知识卡片更是只存在于源码字符串里。
    """
    manual_exprs = re.findall(r"^\| `([^`]+)` \|", _manual_section_7_2(), re.M)
    card_body = _knowledge_card_body()
    _assert_exprs_render("手册 §7.2", manual_exprs)
    _assert_exprs_render(f"ai_knowledge 知识卡片 {_CARD_ANCHOR}", _card_expressions(card_body))

    # 缺行缺口：只渲染挡不住「整行被删」（守卫不报 = 静默绿），所以钉住必须有的行。
    # needles 同时覆盖两个来源，否则第二个副本还是会漏。
    card_exprs = _card_expressions(card_body)
    for label, exprs in (
        ("手册 §7.2", manual_exprs),
        (f"ai_knowledge 知识卡片 {_CARD_ANCHOR}", card_exprs),
    ):
        for needle in _REQUIRED_CONTEXT_VARS:
            assert any(e.startswith(needle) for e in exprs), (
                f"{label} 缺少必须记录的上下文变量 `{needle}`（现有：{exprs}）"
            )

    # 裸写探针：needles 只能发现「少写」，发现不了「写了个跑不通的名字」
    leaves = {
        e.split(".")[-1]
        for e in manual_exprs
        if e.count(".") >= 1
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", e.split(".")[-1])
        and e.split(".")[-1] != "foo"  # foo 是占位符，不是真变量
    }
    bare = _bare_context_var_hits(card_body, leaves)
    assert not bare, "ai_knowledge 知识卡片里出现了裸写的上下文变量（必须挂 request. 命名空间）：" + str(bare)


def test_ai_knowledge_card_7_9_teaches_current_namespace_scopes():
    """内置知识卡片 7.9 的命名空间 / scope 口径必须与代码一致。

    漂移史（2026-10-14 三期对抗验证发现）：卡片正文教「scope=project 落库（所有请求
    可见），scope=bank 仅本次请求」——**两个 scope 值都不存在**（代码是
    interface/global，见 `schemas/bank.py::CaptureRule.scope`），而且「不落库」
    也反了（接口级同样落库，只是作用域是单个接口）。照这张卡片生成的模板/AI 解释
    会把用户带进沟里。

    为什么长期没人发现：`_entries()` 在手册存在时用手册原文覆盖内置正文（开发环境
    恒成立），所以这份只在**无手册的部署**里生效 —— 而它正是唯一会静默漂移的副本。
    所以本用例读 `_BUILTIN_ENTRIES`（见 `_knowledge_card_body` 的取值说明）。

    判别力自证：把 body 里的 `scope=global` 改回 `scope=project` → 本条红。
    """
    body = _knowledge_card_body(_CARD_ANCHOR_NS)
    for bad in ("scope=bank", "scope=project"):
        assert bad not in body, f"ai_knowledge 内置卡片 {_CARD_ANCHOR_NS} 还在教不存在的 {bad}：{body}"
    for needle in ("vars.interface", "vars.global", "scope=interface", "scope=global"):
        assert needle in body, f"ai_knowledge 内置卡片 {_CARD_ANCHOR_NS} 缺少 {needle}：{body}"
    # 默认值也要说清：不写「默认」就等于没教「不勾复选框是什么行为」
    assert "默认" in body, f"ai_knowledge 内置卡片 {_CARD_ANCHOR_NS} 没说 scope 的默认值：{body}"


def test_ai_knowledge_card_7_9_llm_facing_copy_still_teaches_namespaces():
    """★ 喂给 LLM 的**那一份**（`_entries()` 的截断产物）也必须带着命名空间教学。

    上面那条钉的是 `_BUILTIN_ENTRIES`（**无手册**部署生效的那份）。但有手册的部署
    （开发 + 生产恒成立）走的是另一条路：`_entries()` 用手册 §7.9 原文覆盖内置正文，
    并**截断到 700 字符**（`ai_knowledge.py:151` 的 `body[:700]`）。

    → 于是「手册整体没有旧命名空间」**不等于**「LLM 看到的那 700 字符里有新命名空间」。
    2026-10-14 三期对抗验证指出：上面那条守卫守的是**另一份**，给人一种"已经覆盖了
    LLM 实际输入"的错觉（与本次 bug 同型：守了却守错对象）。

    本用例钉的是**截断之后**的内容：关键教学必须落在前 700 字符里，
    否则手册怎么写都不影响 LLM 实际看到的东西。

    判别力自证：把 §7.9 的命名空间教学挪到 700 字符之后（或把截断值调小）→ 本条红。
    """
    from app.services.ai_knowledge import _entries

    bodies = [e["body"] for e in _entries() if e["anchor"] == _CARD_ANCHOR_NS]
    assert len(bodies) == 1, f"`_entries()` 里 anchor={_CARD_ANCHOR_NS} 应恰好 1 条，实得 {len(bodies)}"
    body = bodies[0]

    for needle in ("vars.interface", "vars.global"):
        assert needle in body, (
            f"LLM 实际看到的那份卡片（截断到 700 字符）里没有 {needle} —— "
            f"手册整体写了也没用，教学被截断挡在后面了：{body!r}"
        )
    for bad in ("scope=bank", "scope=project"):
        assert bad not in body, f"LLM 实际看到的那份卡片里还有不存在的 {bad}：{body!r}"


# ---------------------------------------------------------------------------
# AI v2（2026-11-09）：HTML 上游正文 + 静态资源响应的 LLM 可达性
# ---------------------------------------------------------------------------
# 事实源：docs/superpowers/specs/2026-11-09-ai-html-upstream-and-assets-design.md
# 与 Task 1/4 的实现契约。两个 LLM 可见副本必须同时覆盖：
#   - _BUILTIN_ENTRIES：部署环境没有手册文件时的兜底文案；
#   - _entries()：开发/生产用手册原文覆盖，并**截断到 700 字符**。
# 所以新事实必须落在手册 §7.9b / §7.13 的前部，否则「手册写了」不等于
# 「LLM 实际看得到」。中英文手册是用户可见文案，也按同一组事实对账。
_MANUAL_EN = MANUAL.with_name("user-manual.en.md")

_HTML_UPSTREAM_FACTS_ZH = (
    "HTML", "XML", "文本",              # 适用格式
    "default(upstream.api[__step_output__:",  # 受限占位符 + 完整表达式前缀
    ".body.",
    "'访客')",                          # 固定兜底字面量
    "上游绑定",                          # 必须与上游绑定同时使用
    "恰好一个",                          # 正文里只允许一个表达式
    "原样保留",                          # 正文其余内容逐字保留
    "不会被替换",                        # 缺上游绑定时占位符保持字面量（实现真相）
    # 用「语法错误失败」而非「语法错误」：§7.9b 同节另有「数据库语法错误」
    # 旧文案，短串会让中文手册断言失去判别力（R2 re-review 指出）。
    "语法错误失败",                      # 缺上游绑定时调用在渲染期失败（实现真相）
)
_HTML_UPSTREAM_FACTS_EN = (
    "HTML", "XML", "text",
    "default(upstream.api[__step_output__:",
    ".body.",
    "'访客')",
    "bind the upstream API",
    "exactly one",
    "verbatim",
    "is not replaced",                  # 缺上游绑定时占位符保持字面量（实现真相）
    # 英文手册 §7.9b 另有一处「SQL 步骤 syntax error」旧文案，用更长的邻接串，
    # 避免事实断言被同节的无关文本满足（变异：删掉本句后必须红）。
    "expression syntax error",           # 缺上游绑定时调用在渲染期失败（实现真相）
)
_ASSET_FACTS_ZH = (
    "asset:<正整数>",                    # 整体静态引用形态
    "整体",
    "不渲染",                            # 服务端完全不渲染
    "只保存地址",                         # URL 型资源只存地址
    "从不请求",                          # 服务端不抓取
    "首尾空白",                          # 允许首尾空白（_STRICT_RE 实况）
    "10 位",                            # id 最多 10 位
    "2147483647",                       # 且不超过 MySQL INT 上限
)
_ASSET_FACTS_EN = (
    "asset:<positive integer>",
    "a whole",
    "never renders",
    "stores only the address",
    "never requests",
    "surrounding whitespace",
    "10 digits",
    "2147483647",
)


def _assert_facts(label: str, body: str, facts: tuple[str, ...]) -> None:
    for fact in facts:
        assert fact in body, f"{label} 缺少事实 {fact!r}：{body[:400]!r}"


def _zh_manual_section(anchor: str) -> str:
    """中文手册 anchor 小节正文（复用 ai_knowledge 的同一解析器）。"""
    from app.services.ai_knowledge import _parse_manual_sections

    sections = _parse_manual_sections(MANUAL)
    assert anchor in sections, f"中文手册缺少 §{anchor}"
    return sections[anchor]


def _english_manual_section(anchor: str) -> str:
    """英文手册 anchor 小节正文（到下一个 h2/h3 标题为止）。

    英文标题用 ASCII 括号，`ai_knowledge._parse_manual_sections` 只认中文全角
    括号，所以英文侧按标题行切。锚点缺失先断言，避免边界失效后静默扫到别的章节。
    """
    text = _MANUAL_EN.read_text(encoding="utf-8")
    m = re.search(rf"^### {re.escape(anchor)} ", text, re.M)
    assert m, f"英文手册缺少 ### {anchor} 标题"
    rest = text[m.end():]
    nxt = re.search(r"^#{2,3} ", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def test_html_upstream_body_fact_reaches_llm_and_both_manuals() -> None:
    """HTML/XML/文本正文的受限上游表达式：手册 + 两份知识副本都要写到。

    判别力自证（变异）：删掉手册 §7.9b 或内置卡片里的 `'访客'` /
    `__step_output__` / 「原样保留」/「不会被替换」/「语法错误失败」→ 本条红；
    把这段挪到 700 字符之后 → `_entries()` 那条断言红。
    """
    _assert_facts("中文手册 §7.9b", _zh_manual_section("7.9b"), _HTML_UPSTREAM_FACTS_ZH)
    _assert_facts(
        "英文手册 §7.9b", _english_manual_section("7.9b"), _HTML_UPSTREAM_FACTS_EN,
    )
    _assert_facts(
        "ai_knowledge 内置卡片 7.9b",
        _knowledge_card_body("7.9b"),
        _HTML_UPSTREAM_FACTS_ZH,
    )
    _assert_facts(
        "LLM 实际看到的手册 7.9b（截断 700 字符）",
        _llm_facing_card_body("7.9b"),
        _HTML_UPSTREAM_FACTS_ZH,
    )


def test_static_asset_fact_reaches_llm_and_both_manuals() -> None:
    """静态资源响应边界：手册 + 两份知识副本都要写到。

    判别力自证（变异）：删掉 `asset:<正整数>` / 「不渲染」/「只保存地址」/
    「从不请求」任一条 → 本条红。
    """
    _assert_facts("中文手册 §7.13", _zh_manual_section("7.13"), _ASSET_FACTS_ZH)
    _assert_facts(
        "英文手册 §7.13", _english_manual_section("7.13"), _ASSET_FACTS_EN,
    )
    _assert_facts(
        "ai_knowledge 内置卡片 7.13",
        _knowledge_card_body("7.13"),
        _ASSET_FACTS_ZH,
    )
    _assert_facts(
        "LLM 实际看到的手册 7.13（截断 700 字符）",
        _llm_facing_card_body("7.13"),
        _ASSET_FACTS_ZH,
    )


# ---------------------------------------------------------------------------
# 3) 面板分类 vs 手册第 8 章：面板有的分类，手册必须写到（K-1 回归守卫）
# ---------------------------------------------------------------------------
# 背景：函数库面板加了 context / directive 两个分类，手册第 8 章没跟上，
# 且导语还写着「所有函数都可以试运行」「卡片右上角有两个按钮」—— 对 8 个
# directive 条目是**假的**（两个按钮都没有）。手册在教用户点不存在的按钮。
# 这条守卫钉两件事：分类不许漏、按钮话术不许回退。

_PANEL_LABEL_TO_MANUAL_ANCHOR = {
    "随机": "### 8.1 随机",
    "标识": "### 8.2 标识",
    "时间": "### 8.3 时间",
    "编解码": "### 8.4 编解码",
    "Faker 假数据": "### 8.5 Faker",
    "假数据语言": "#### 语言：",
    "上下文变量": "### 8.8 上下文变量",
    "控制指令": "### 8.9 控制指令",
    "HTTP 回调": "### 8.6 HTTP 回调",
    "工具": "### 8.7 工具",
}


def test_manual_chapter8_covers_every_panel_category():
    """面板每个页签，手册第 8 章都要有一处写它。漏一个 = 用户翻遍手册找不到。"""
    from app.template.manual import list_categories

    sec8 = _manual_section_8()
    labels = [c["label"] for c in list_categories()]
    # 映射表与真实页签数量对得上：新增分类却忘了在这里登记，也会红。
    assert set(labels) == set(_PANEL_LABEL_TO_MANUAL_ANCHOR), (
        "函数库页签与本测试的映射表不一致："
        f"面板有 {sorted(labels)}，映射表有 {sorted(_PANEL_LABEL_TO_MANUAL_ANCHOR)}"
    )
    missing = [
        (lbl, _PANEL_LABEL_TO_MANUAL_ANCHOR[lbl])
        for lbl in labels
        if _PANEL_LABEL_TO_MANUAL_ANCHOR[lbl] not in sec8
    ]
    assert not missing, "面板页签在手册第 8 章里没有对应小节：" + str(missing)


def test_manual_chapter8_button_claim_is_accurate_for_snippets():
    """导语不许把「两个按钮」说成对所有条目成立 —— snippet 类两个都不给。"""
    from app.template.manual import list_functions

    directives = [f for f in list_functions("directive") if f.get("kind") == "snippet"]
    assert len(directives) >= 1, "没有 snippet 条目，本用例的前提失效了？"

    sec8 = _manual_section_8()
    # 「所有函数/所有条目都可以试运行」这类一刀切的话术，回退即红。
    for bad in ("所有函数都可以在", "所有条目都可以在", "每个函数卡片右上角有两个按钮"):
        assert bad not in sec8, (
            f"§8 导语出现一刀切话术 {bad!r}：snippet 条目两个按钮都没有，"
            "这么写等于教用户去点一个不存在的按钮"
        )
    # 反向自证：这几句若恒真，上面两条断言全是摆设。
    assert "片段类（控制指令" in sec8 or "片段类" in sec8, (
        "§8 导语必须说明片段类条目两个按钮都没有（现在完全没提）"
    )


def test_directive_entries_are_snippet_and_context_entries_are_expr():
    """两个新分类的 kind 值域：写错会让前端静默按 expr 渲染并照给按钮。"""
    from app.template.manual import list_functions

    for f in list_functions("directive"):
        assert f.get("kind") == "snippet", f"{f['name']} 应为 snippet，实际 {f.get('kind')!r}"
    for f in list_functions("context"):
        assert f.get("kind") == "expr", f"{f['name']} 应为 expr，实际 {f.get('kind')!r}"


def test_list_functions_asserts_kind_domain():
    """出口值域断言必须真的生效（对 faker 那 346 条尤其关键，它们绕过 Literal）。"""
    from app.template import manual

    out = manual.list_functions()
    assert len(out) > 400
    for f in out:
        if "kind" in f:
            assert f["kind"] in ("expr", "snippet"), f"{f['name']}: kind={f['kind']!r}"

    # 变异验证：塞一个打错的 kind，断言必须当场炸（证明它不是恒真的摆设）。
    saved = manual._FUNCTIONS[0]
    manual._FUNCTIONS[0] = {**saved, "kind": "snipet"}
    try:
        with pytest.raises(AssertionError, match="snipet"):
            manual.list_functions()
    finally:
        manual._FUNCTIONS[0] = saved


def test_manual_documents_default_namespace_boundary():
    """手册必须写明 default() 兜不住「命名空间整体缺失」（面板教了、手册没教）。"""
    sec72 = _manual_section_7_2()
    assert "default(vars.my_ns, {})" in sec72, (
        "手册 §7.2 必须给出 default(vars.my_ns, {}).get(...) 这个正确写法"
    )
    # 边界说明本身
    assert "兜不住" in sec72 or "兜不住「命名空间整体不存在」" in sec72, (
        "手册 §7.2 必须说明 default() 兜不住命名空间整体缺失这个边界"
    )


def test_default_cannot_catch_missing_namespace_but_can_catch_missing_field():
    """上面那条手册说法的行为依据，钉死以免引擎改动后手册说谎。"""
    ctx = _ctx()
    ctx["vars"] = {"global": {"ok": 1}}  # 没有 my_ns 这个命名空间
    with pytest.raises(TemplateRenderError, match="my_ns"):
        render_json('{"v": "${default(vars.my_ns.k, \'N/A\')}"}', ctx)
    out = render_json('{"v": "${default(vars.my_ns, {}).get(\'k\', \'N/A\')}"}', ctx)
    assert json.loads(out) == {"v": "N/A"}
    # 对照：命名空间存在、只是字段缺失时，default() 正常生效（§7.2 原话没说错）
    ctx2 = _ctx()
    ctx2["vars"] = {"my_ns": {}}
    assert json.loads(render_json('{"v": "${default(vars.my_ns.k, \'N/A\')}"}', ctx2)) == {"v": "N/A"}


def test_manual_has_no_hardcoded_faker_method_count_outside_generated_block():
    """§8.5 导语不许手写方法总数（生成块里的标题才是唯一真源，会随上游漂移）。"""
    manual = MANUAL.read_text(encoding="utf-8")
    lead = manual.split("### 8.5 Faker")[1].split("<!-- faker-locales:begin -->")[0]
    assert not re.search(r"\d+\s*\+?\s*个方法", lead), (
        "§8.5 导语里出现了手写的方法数量，应指向生成表格标题里的数字"
    )


def test_frontend_snippet_menu_has_no_bare_context_vars():
    """前端「片段」模板里不许裸写上下文变量（I-1 回归守卫）。

    `SnippetMenu.vue` 的片段是**平台一键插入**的：用户点一下就进模板编辑器，
    保存后 mock 调用直接 500（`变量未定义：client_ip`）。比手册里的裸写更严重
    —— 手册是「照抄」，这里是「替你插」。裸写曾有三个副本（手册 / ai_knowledge /
    这个 .vue），前两轮只抓到前两个，因为它在前端常量里、旧的守卫扫不到。
    """
    vue = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "workbench" / "SnippetMenu.vue"
    src = vue.read_text(encoding="utf-8")
    # 只看 `${...}` 插值点本身：整份 .vue 扫会误伤中文说明文字、CSS 的 `body{`、
    # HTML 的 `</body>`，真正要守的只是插进模板的表达式。
    leaves = {"client_ip", "method", "path", "headers", "query", "body", "json", "body_json", "form"}
    bare = []
    found = re.findall(r"\$\{([^{}]+)\}", src)
    # ⚠️ 这条 `assert` 不许删：正则写错时 findall 返回 []、下面的循环一次都不执行，
    # `assert not bare` 变成恒真 —— 守卫曾因此在裸写真实存在时依然全绿（实测
    # `${method}` mutant 穿过去了）。抽取不到插值点 = 探针坏了，不是文件干净。
    assert found, "没从 SnippetMenu.vue 抽取到任何 ${...} 插值点：正则坏了或结构变了"
    bare = []
    for expr in found:
        bare += [
            (leaf, expr)
            for leaf in leaves
            if re.search(r"(?<![\w.])" + re.escape(leaf) + r"\b", expr)
        ]
    assert not bare, (
        "SnippetMenu.vue 的 `${...}` 插值里出现了裸写的上下文变量"
        "（一键插入后会直接 500，必须挂 request. 命名空间）：" + str(bare)
    )

    # 正向自证：修好之后这里确实是带命名空间的写法（否则上面恒真）。
    assert "${request.client_ip}" in src, "SnippetMenu.vue 应使用 ${request.client_ip}"


def test_documented_function_parameter_names_match_implementation():
    """手册（与提示词）教的参数名与顺序，必须与实现**一致**。

    ⚠️ 这条守卫来自一次实测事故（2026-10-16）：

        http_post  手册 http_post(url, headers=None, json=None, data=None, timeout=3)
                   实现 (url, json=None, data=None, headers=None, timeout=3.0)
                   → **第 2/3 位相反**。按手册写位置参数 http_post(url, {'X-A':'1'})，
                     headers 会被当成**请求体**发出去 —— 不报错、语义全变（静默错值）
        http_get   手册多写了一个实现里根本没有的 params
                   → `unexpected keyword argument`（教了却调不通）

    为什么只比**名字与顺序**、不比默认值：手册有意用「人读的简写」表达默认值
    （`random_str(length, charset='A-Za-z0-9')` 里的字符集是说明，不是字面量）。
    名字与顺序是契约，默认值的字面量不是。

    没有括号的条目（`faker_ar` 这类语言命名空间标记）不是调用，跳过。
    """
    import inspect
    import re

    from app.template.functions import build_function_namespace
    from app.template.manual import list_functions

    ns = build_function_namespace()
    bad = []
    for e in list_functions():
        sig = e.get("signature") or ""
        m = re.search(r"\(([^)]*)\)", sig)
        if not m:
            continue
        fn = ns.get(e["name"])
        if not callable(fn):
            # ⚠️ 原来直接 `continue` —— 那会**放过"教了一个引擎里不存在的函数"**
            # （2026-10-17 守卫质量审计实测：往 manual.py 加一条 `mutant_missing_fn(a, b)`
            # 仍然全绿）。函数类分类（random/id/time/encode/http/utils）的条目**必须**
            # 在命名空间里；context/directive/faker 那些名字本来就不在（它们是点号路径或指令）。
            if e.get("category") in ("random", "id", "time", "encode", "http", "utils"):
                bad.append(
                    f"{e['name']}: 手册教了这个函数，但引擎的函数命名空间里没有它"
                )
            continue
        doc = [
            part.split("=")[0].strip()
            for part in m.group(1).split(",")
            if part.strip() and part.strip() not in ("...", "*")
        ]
        real = list(inspect.signature(fn).parameters)
        if doc != real:
            bad.append(f"{e['name']}: 手册 {sig} vs 实现 {inspect.signature(fn)}")
    assert not bad, "手册签名与实现不符（教了却调不通 / 位置顺序相反）：\n  " + "\n  ".join(bad)


# ---------------------------------------------------------------------------
# 跨语言对账：编辑器认识的指令名必须与引擎一致
# ---------------------------------------------------------------------------


def _frontend_src(rel: str) -> str:
    from pathlib import Path

    p = Path(__file__).resolve().parents[2] / "frontend" / "src" / rel
    assert p.exists(), f"找不到前端文件 {p}（守卫失去判别力）"
    return p.read_text(encoding="utf-8")


def test_frontend_directive_docs_match_engine_directives():
    """前端 `DIRECTIVE_DOCS` 的指令名必须与引擎的 `_RESERVED_KEYS` **完全一致**。

    ⚠️ 2026-10-16 全局审计实测：前端里有一个 `$repeat` 条目，而引擎**没有这个指令** ——
    编辑器会在用户写 `$repeat` 时弹出"看起来像官方指令"的文档，把人引导到一个
    引擎里不存在的名字（写出来被静默当普通键输出）。`$switch` 的签名也是**编造的**
    （`branches` / `$default` 两个名字在任何实现里都不存在）。

    两份名单跨语言、各自维护 —— 必须机械对账，否则必然漂移。
    """
    import re

    from app.template.json_ast import _RESERVED_KEYS

    src = _frontend_src("utils/tplCompletionProvider.ts")
    block = re.search(r"const DIRECTIVE_DOCS[^{]*\{(.*?)\n\}", src, re.S)
    assert block, "没找到 DIRECTIVE_DOCS，守卫失去判别力"
    names = set(re.findall(r"^\s{2}(\$[A-Za-z]+):", block.group(1), re.M))
    assert names == set(_RESERVED_KEYS), (
        f"前端认识的指令与引擎不一致。前端多: {sorted(names - set(_RESERVED_KEYS))}；"
        f"引擎多: {sorted(set(_RESERVED_KEYS) - names)}"
    )


def test_frontend_monarch_highlights_exactly_the_engine_directives():
    """编辑器**着色**成指令的名字，也必须与引擎一致（着色 = 视觉上宣称"这是合法指令"）。

    ⚠️ 同上一件事的另一半：monarch 的正则里曾有 `\\$repeat`，于是它被着色成指令 key
    （2026-10-16 全局审计）。
    """
    import re

    from app.template.json_ast import _RESERVED_KEYS

    src = _frontend_src("components/workbench/TemplateEditor.vue")
    m = re.search(r'/"[^/]*\(([^)]*\$[^)]*)\)"/', src)
    assert m, "没找到 monarch 的指令正则，守卫失去判别力"
    names = set(re.findall(r"\\\$([A-Za-z]+)", m.group(1)))
    names = {"$" + n for n in names}
    assert names == set(_RESERVED_KEYS), (
        f"monarch 着色的指令与引擎不一致。着色多: {sorted(names - set(_RESERVED_KEYS))}；"
        f"引擎多: {sorted(set(_RESERVED_KEYS) - names)}"
    )


def test_every_documented_single_placeholder_renders_in_a_response_header():
    """**每条**单占位符的文档示例，都必须在响应头里被判为"可渲染"。

    ⚠️ 2026-10-16 全局审计实测：74 条文档示例在响应头里**静默透出原文**
    （56 个 `faker_<lang>` 的 `${faker_ar.name()}` + 17 个 `${faker("en_US").ein()}`
    + `path_params.` 那族）—— 用户照文档写进响应头，拿到的是字面量而不是值。
    根因是"已知项"的判据只认「名字后紧跟 `(`」，于是**命名空间 + 方法**这种写法整族落空。

    这条守卫是**机械穷举**（不是抽样）：把手册里所有"整段单个 `${...}`"的示例
    逐条喂给响应头的判据，一条不通过就红。
    """
    import re

    from app.routers.mock import _header_expr_known
    from app.template.manual import list_functions

    bad = []
    total = 0
    for e in list_functions():
        m = re.fullmatch(r"\$\{([^{}]*)\}", (e.get("example") or "").strip())
        if not m:
            continue
        total += 1
        if not _header_expr_known(m.group(1)):
            bad.append(f"{e['name']}: ${{{m.group(1)}}}")
    assert total > 300, f"只枚举到 {total} 条示例，守卫失去判别力"
    assert not bad, "这些文档示例在响应头里不会渲染（会原样透出）:\n  " + "\n  ".join(bad)


def test_header_known_rule_keeps_bare_names_and_literals_literal():
    """反方向：**裸名**与字面量必须仍然原样透出（手册 §6.2 原话"须带括号调用，裸名不算"）。

    收紧不能反过来 —— 把 `${now}` 判成可渲染会让存量响应头里的字面量突然被求值。
    """
    from app.routers.mock import _header_expr_known

    for expr in ("now", "uuid_v4", "x", "1 + 2", "'literal'", "{'a': 1}", ""):
        assert not _header_expr_known(expr), f"{expr!r} 被判成可渲染了"
    # 已知项仍然可渲染
    for expr in ("now()", "random_str(10)", "request.method", "faker.name()",
                 "path.id", "path_params.id", "faker_ar.name()",
                 'faker("en_US").ein()', "vars.global.x", "vars.interface.x"):
        assert _header_expr_known(expr), f"{expr!r} 被判成不可渲染了"


def test_frontend_var_tokens_agrees_with_backend_header_namespaces():
    """前端着色用的命名空间名单，必须与后端响应头判据**一致**（三方对账的前两方）。

    ⚠️ `path_params` 是这次补上的：手册 §7.2 写 `path.id` 与 `path_params.id` 等价，
    后端 `_HEADER_KNOWN_NS` 已收录 —— 前端少了它就会"后端渲染、前端不着色"。
    """
    import re

    from app.routers.mock import _HEADER_KNOWN_NS

    src = _frontend_src("utils/varTokens.ts")
    m = re.search(r"/\^\((request\|[^)]*)\)\[\.\(\]/", src)
    assert m, "没找到 varTokens 的命名空间正则，守卫失去判别力"
    fe_names = set(m.group(1).split("|"))
    assert fe_names == set(_HEADER_KNOWN_NS), (
        f"前端与后端的命名空间名单不一致。前端多: {sorted(fe_names - set(_HEADER_KNOWN_NS))}；"
        f"后端多: {sorted(set(_HEADER_KNOWN_NS) - fe_names)}"
    )


def test_every_bare_function_name_in_the_library_exists_in_the_namespace():
    """函数库里**裸标识符**形态的名字，必须真的在函数命名空间里。

    ⚠️ 2026-10-16 全局审计：编辑器补全会把"签名里没有 `(`"的条目补成 `name()`，
    而那 76 条里有 20 条补出来**必然报错**。根因是"函数库"这个出口混装了三类东西
    （真函数 / 上下文变量 / JSON 指令），而补全逻辑只按签名里有没有 `(` 二选一。

    这条守卫守的是其中最基础的一半：**裸标识符的名字必须真的可调用**。
    （`request.method` 这类带点的、`$set` 这类指令，由各自的条目形态负责，不在此列。）
    """
    import re

    from app.template.functions import build_function_namespace
    from app.template.manual import list_functions

    ns = build_function_namespace()
    bad = []
    checked = 0
    for e in list_functions():
        name = e["name"]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue          # 带点的（request.x / faker.name）与指令（$set）不在本条范围
        checked += 1
        if name not in ns:
            bad.append(f"{name}（{e['category']}）")
    assert checked > 30, f"只对账了 {checked} 条，守卫失去判别力"
    assert not bad, "这些裸名在函数库里、却不在函数命名空间里（补出来必然报错）:\n  " + "\n  ".join(bad)


def test_frontend_completion_names_all_resolve_in_the_context():
    """前端补全列的**上下文名**必须真的在引擎上下文里（跨语言对账）。

    ⚠️ 2026-10-16 全局审计实测两处：
    - `CTX_VARS` 里有裸 `client_ip` —— 引擎里是 `request.client_ip`
      （手册 §7.2 明写"必须带 `request.` 前缀，裸写会报变量未定义"）
    - `REQUEST_PROPS` 里有 `path_params` —— `_RequestNs` 上**没有**这个属性
      （路径参数是**顶层**的 `path.x` / `path_params.x`）

    两处补出来都必然报变量未定义 —— 编辑器主动教一个必然失败的写法。
    """
    import re

    from app.template.context import build_default_context

    ctx = build_default_context()
    src = _frontend_src("utils/tplCompletionProvider.ts")

    def _labels(block_name: str) -> list[str]:
        m = re.search(rf"const {block_name} = \[(.*?)\n\]", src, re.S)
        assert m, f"没找到 {block_name}，守卫失去判别力"
        return re.findall(r"label:\s*'([^']+)'", m.group(1))

    ctx_vars = _labels("CTX_VARS")
    assert ctx_vars, "CTX_VARS 解析为空，守卫失去判别力"
    assert not [n for n in ctx_vars if n not in ctx], (
        f"CTX_VARS 里有引擎里不存在的顶层名: {[n for n in ctx_vars if n not in ctx]}"
    )

    props = _labels("REQUEST_PROPS")
    assert props, "REQUEST_PROPS 解析为空，守卫失去判别力"
    req = ctx["request"]
    assert not [n for n in props if not hasattr(req, n)], (
        f"REQUEST_PROPS 里有 request 对象上不存在的属性: "
        f"{[n for n in props if not hasattr(req, n)]}"
    )


def _extract_vue_snippets(src: str) -> list[tuple[str, str]]:
    """从 `SnippetMenu.vue` 里抠出每个片段的 `key` 与**实际插入的文本**。

    片段是「模板字符串用 `+` 拼接」写的，所以要把反引号里的内容拼起来，
    再把 `\\n` / `\\${` 还原成真字符（与浏览器里插入的内容一致）。
    """
    import re

    out: list[tuple[str, str]] = []
    # ⚠️ 引号要**两种都认**（2026-10-17 审计：只认单引号时，把某条的 key 改成双引号
    # 就会让它**完全不受检**，而阈值 `>= 8` 恰好允许静默丢一条）。
    for m in re.finditer(
        r"""key:\s*['"]([^'"]+)['"],.*?snippet:\s*((?:`(?:[^`\\]|\\.)*`\s*\+?\s*)+)""",
        src,
        re.S,
    ):
        parts = re.findall(r"`((?:[^`\\]|\\.)*)`", m.group(2))
        body = "".join(parts).replace("\\n", "\n").replace("\\${", "${")
        out.append((m.group(1), body))
    return out


def test_snippet_extractor_accepts_both_quote_styles() -> None:
    r"""片段抽取器**两种引号都要认**，而且拼接 / 转义还原要正确。

    ⚠️ 2026-10-17 守卫质量审计：原守卫只对**真实的 .vue 文件**跑，而那份文件里
    9 条片段今天全是单引号 —— 把抽取正则退回"只认单引号"，整组守卫仍全绿
    （`key:` 那句"两种都认"的注释零判别力）。这条用例直接喂**合成的两种引号样本**，
    让那句断言有样本可判。
    """
    src = (
        "  {\n    key: 'a',\n    snippet: `{\"x\": 1}`,\n  },\n"
        "  {\n    key: \"b\",\n    snippet: `L1\\nL2` + `\\${vars.global.t}`,\n  },\n"
    )
    got = dict(_extract_vue_snippets(src))
    assert got == {"a": '{"x": 1}', "b": "L1\nL2${vars.global.t}"}, got


def _extract_vue_snippet_en(src: str) -> dict[str, str]:
    """抠出声明了 `snippetEn` 的片段：key → 英文界面实际插入的正文。

    ⚠️ 与 `_extract_vue_snippets` 分开抽，**不能**用「`snippet:` 后面接着
    `snippetEn:`」这种形状假设：`snippetEn` 是可选的，跨条目 `.*?` 会把
    下一条的正文错配给上一条 key。这里的键控正则要求 `snippetEn:` 出现在
    同一个 `key:` 条目内 —— 用「条目边界」切块更稳。
    """
    import re

    # 以 `key: '...'` 为条目起点切块，块内找 `snippetEn:` 的模板串。
    blocks = re.split(r"(?=\bkey:\s*['\"])", src)
    out: dict[str, str] = {}
    for block in blocks:
        km = re.match(r"""key:\s*['"]([^'"]+)['"]""", block)
        if not km:
            continue
        em = re.search(r"snippetEn:\s*((?:`(?:[^`\\]|\\.)*`\s*\+?\s*)+)", block, re.S)
        if not em:
            continue
        parts = re.findall(r"`((?:[^`\\]|\\.)*)`", em.group(1))
        out[km.group(1)] = "".join(parts).replace("\\n", "\n").replace("\\${", "${")
    return out


def test_snippet_en_extractor_self_check() -> None:
    """`_extract_vue_snippet_en` 的正样本 / 负样本 / **跨条目不错配**。

    ⚠️ 负样本是关键：没有这条，抽取器写成 `.*?snippetEn:` 跨条目扫时，
    「上一条没写 snippetEn、下一条写了」会把下一条的英文正文错记到上一条上，
    而所有断言仍然全绿（键集合没变、正文也渲染得出来）。
    """
    src = (
        "  {\n    key: 'a',\n    snippet: `A`,\n  },\n"
        "  {\n    key: 'b',\n    snippet: `B`,\n    snippetEn: `B-en` + `\\n!`,\n  },\n"
        "  {\n    key: 'c',\n    snippet: `C`,\n  },\n"
    )
    got = _extract_vue_snippet_en(src)
    assert got == {"b": "B-en\n!"}, got


def test_frontend_snippet_menu_english_variants_render():
    """英文界面插入的片段正文，不许夹**中文示例载荷**，且必须真能被引擎渲染。

    ⚠️ 2026-10-30 用户实测（截图）：英文界面点「Error body」新建响应模板，
    正文是 `"message": "参数错误"`；「HTML page」片段标题/正文也是中文。
    旧裁定「代码示例不翻译」（设计 §173）本意是别翻 JSON 键名与指令，
    但示例**文案**跟着界面语言走，否则用户会当成 i18n 漏翻。

    判据分四层：
      1) `snippetEn` 里**没有汉字**（示例文案翻干净了）；
      2) 每个 `snippetEn` 都能走真实渲染入口（与中文正文同一入口）；
      3) 反过来：有 `snippetEn` 的片段，其中文正文里**确实有**汉字 ——
         否则这条英文变体是多余的（防止给纯结构片段复制一份，两边漂移）；
      4) **正向不变量**：中文正文含汉字的片段**必须**有 `snippetEn` ——
         只遍历 `en` 的话，新加中文载荷却忘写英文变体时本守卫全绿。

    ⚠️ 本守卫的边界：抽取器是**正则**，不剥注释 —— 把 `snippetEn` 整块注释掉时，
    它仍会把注释里的正文抽出来渲染（2026-10-30 审计 M2 实测：本测试 rc=0）。
    这条路径由前端 `scripts/sample-payload-i18n.test.mts` 的 TypeScript AST 判据
    关掉（同一变异下前端 rc=1）。两层各管一段，删任何一层都留缺口。
    """
    import re as _re

    from app.routers.mock import render_body_with_fallback
    from app.template.context import build_default_context

    src = _frontend_src("components/workbench/SnippetMenu.vue")
    zh = dict(_extract_vue_snippets(src))
    en = _extract_vue_snippet_en(src)

    # 前置：确实抽到了东西（正则坏了会让下面全部空转）
    assert en, "没有从 SnippetMenu.vue 抽到任何 snippetEn —— 抽取器坏了"
    # 已知的两条示例载荷片段（删掉/改名都会红，逼着同步更新这条清单）
    assert set(en) == {"html_page", "error"}, sorted(en)

    # 与 `no-hardcoded-cjk.test.mts` 同一范围：Ext A（U+3400-4DBF）+ 基本区
    # （U+4E00-9FFF）+ 兼容区（U+F900-FAFF）；窄范围 `[一-鿿]` 会漏掉 `㐀`、`豈`
    # 这类汉字（2026-10-30 审计实测）。⚠️ 不含部首补充与 astral Ext B+。
    cjk = _re.compile(r"[㐀-䶿一-鿿豈-﫿]")

    # ★正向不变量（2026-10-30 审计 M1）：中文正文**含汉字**的片段必须有 `snippetEn`。
    # 只遍历 `en` 的话，「新加一条中文载荷片段但忘写 snippetEn」时本守卫全绿 ——
    # 英文界面照样插入中文，而这正是用户报的那个 bug 的同一形态。
    missing = sorted(k for k, body in zh.items() if cjk.search(body) and k not in en)
    assert not missing, f"这些片段的中文正文含汉字但没有 snippetEn：{missing}"

    bad: list[str] = []
    for key, body in en.items():
        if cjk.search(body):
            bad.append(f"{key}: 英文正文里还有汉字 —— {body[:60]!r}")
        if key not in zh:
            # 与"多余的英文变体"分开报：抽取错配时这条诊断才指得准（2026-10-30 审计）
            bad.append(f"{key}: 抽取器在中文片段里找不到同名 key（是抽取错配，不是多余变体）")
        elif not cjk.search(zh[key]):
            bad.append(f"{key}: 中文正文里没有汉字，这条 snippetEn 是多余的")
    assert not bad, "；".join(bad)

    ctx = build_default_context(
        method="POST", path="/x", headers={"X-User-Role": "admin"},
        query={"type": "a", "page": "2", "size": "5"}, body='{"a": 1}',
    )
    for key, body in en.items():
        is_json = body.lstrip()[:1] in ("{", "[")
        try:
            out = render_body_with_fallback(body, ctx, is_json_mode=is_json)
        except Exception as e:  # noqa: BLE001
            bad.append(f"{key}: 英文正文渲染失败 {getattr(e, 'code', type(e).__name__)}")
            continue
        # ⚠️ 不判「渲染结果里没有汉字」：`faker.name()` 生成的是中文姓名，
        # 那是**数据**不是片段文案；把数据也判进来会逼着给数据函数加语言参数，
        # 超出本守卫的职权。判源码即可 —— 示例文案是作者写的，数据是引擎产的。
        # `strip()` 而不是 `not out`：纯空白也是"空模板"，用户点一下得到一片空白
        # （2026-10-30 审计实测：`snippetEn: '   '` 渲染出 `'   '`，真值判据放过）
        if not out.strip():
            bad.append(f"{key}: 英文正文渲染为空（或只有空白）")
    assert not bad, "snippetEn 有问题：\n  " + "\n  ".join(bad)


def test_frontend_snippet_menu_snippets_all_render():
    """编辑器「片段」菜单里**一键插入**的模板，必须真的能被引擎渲染。

    ⚠️ 2026-10-17 审计：`SnippetMenu.vue` 的「多分支」片段插的是
    `{"$switch": "<expr>", "branches": {...}, "$default": {...}}` —— 而引擎要求
    `$switch` 的值是**数组**，实测一键插入后直接报 `switch_invalid`。
    编辑器主动提供一个必然报错的片段，而且**没有任何测试会发现**
    （前端跑不了引擎，后端不知道有这份片段清单）。

    这条守卫是跨语言的：从 `.vue` 里抠出片段 → 用**真实的渲染入口**
    （`render_body_with_fallback`，即 mock 路由用的那个）逐个跑。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.context import build_default_context

    def _has_directive_key(node):
        """回退结果的键里有没有指令名（= 指令被当普通键静默输出了）。

        ⚠️ 2026-10-17：这个判据原先直接 import `mock._contains_reserved_key`；那一版
        扫的是**渲染结果**，会把"来自请求数据的 `$` 键"误判成指令（第 5 轮审计 FP-1），
        于是改成扫**模板原文**（`mock._template_has_directive_key`）。本测试要判的是
        "片段自己写没写指令"，片段是**固定字面量、没有请求数据**，所以保留结果侧判据
        才是对的 —— 就地实现，不再借 mock 的内部函数（借了就会随它一起变形）。
        """
        from app.template.json_ast import _RESERVED_KEYS, looks_like_directive_typo

        stack = [node]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                if any(
                    isinstance(k, str)
                    and (k in _RESERVED_KEYS or looks_like_directive_typo(k))
                    for k in cur
                ):
                    return True
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
        return False

    # ⚠️ 先给这条断言**一个正样本**（2026-10-17 第 6 轮守卫质量审计 F2）：9 条真实片段
    # 没有一条会命中 `_has_directive_key` → 把 helper 首行改成 `return False` 也全绿，
    # 即"该抓的抓到了"从未被验证过。这里直接喂一条**必然半执行**的多行模板，
    # 走**同一条**断言链（`render_body_with_fallback` + `_has_directive_key`）。
    # ⚠️ 生产入口现在会**先**把这种模板拦下（`_template_has_directive_key`）→ 走不到
    # 渲染后的断言，所以正样本要**直接喂给判据本身**（这才是"判据对不对"的验证；
    # 9 条真实片段永远走到 `else` 分支是设计使然，不是缺陷）。
    assert _has_directive_key(json.loads('{"a": 1, "$if": 2}')) is True, (
        "半执行判据抓不到带指令键的输出 —— 这条断言（含下面 9 条片段的同一断言）是空转的"
    )
    assert _has_directive_key(json.loads('{"a": 1, "$swtich": 2}')) is True
    assert _has_directive_key(json.loads('{"a": 1, "b": [{"$then": 2}]}')) is True
    assert _has_directive_key(json.loads('{"a": 1, "$ease-in": 2}')) is False
    assert _has_directive_key(json.loads('{"a": {"b": 1}}')) is False

    src = _frontend_src("components/workbench/SnippetMenu.vue")
    snippets = _extract_vue_snippets(src)
    # ⚠️ 条数必须与**显式清单**对上（2026-10-17 第 7 轮守卫质量审计 ⑥）：原来的
    # `len(snippets) == _declared` 是**自指分母**（两边都由同一个文件数出来）——
    # 实测**整条删掉一个片段**（label + description + snippet 一起删）两条守卫全绿。
    # 现在钉一份显式 key 清单：删一条、改名、加一条都会红。
    assert [k for k, _ in snippets] == [
        "list", "pagination", "branch", "switch", "set", "echo", "xml_resp",
        "html_page", "error",
    ], [k for k, _ in snippets]
    # ⚠️ 条数必须与文件里的 `key:` **机械对上**（2026-10-17 审计：阈值 `>= 8` 而实际 9 条
    # → 恰好允许静默丢掉一条；引号换一种就完全不受检）
    # ⚠️ 分母要用 **`label: '`（带引号）** 而不是 `key:`：后者还会命中 TS 类型声明
    # `key: string` 与函数参数 `onPick(key: string)`（实测 11 处里只有 9 处是片段）。
    # 带引号的 `label: '` / `label: "` 才是"一个片段一条"。
    # 2026-10-29：标签改走 i18n（`labelKey:`，见 81aa404），分母跟着换锚点。
    # 仍要带引号：`labelKey: string` 类型声明不算一条片段。
    _declared = src.count("labelKey: '") + src.count('labelKey: "')
    assert len(snippets) == _declared, (
        f"文件里有 {_declared} 条片段，只解析出 {len(snippets)} 条 —— "
        "抽取正则漏了某种写法（守卫会静默放过没解析到的片段）"
    )
    assert len(snippets) >= 8, f"只解析出 {len(snippets)} 个片段，守卫失去判别力"

    ctx = build_default_context(
        method="POST", path="/x", headers={"X-User-Role": "admin"},
        query={"type": "a", "page": "2", "size": "5"}, body='{"a": 1}',
    )
    bad = []
    for label, body in snippets:
        # JSON 结构的片段走 JSON 模式；纯文本的（XML / HTML）走文本模式 ——
        # 与平台按 Content-Type 分派的意图一致
        is_json = body.lstrip()[:1] in ("{", "[")
        try:
            out = render_body_with_fallback(body, ctx, is_json_mode=is_json)
        except Exception as e:  # noqa: BLE001
            bad.append(f"{label}: {getattr(e, 'code', type(e).__name__)}")
            continue
        # ⚠️ 还要断言**没把指令当普通键输出**（"半执行"）：一键插入的片段如果
        # 输出里带着 `$if`/`$then` 这种键，说明指令静默失效（2026-10-17 审计实测：
        # 只断言"不抛异常"时，一个"值位置没引号 + $if 守着分支"的片段照样通过）
        if is_json:
            try:
                if _has_directive_key(json.loads(out)):
                    bad.append(f"{label}: 输出里带着指令键（指令被当普通键静默输出）")
            except Exception:  # noqa: BLE001 —— 非 JSON 输出在文本模式下正常
                pass
    assert not bad, "这些片段一键插入后有问题：\n  " + "\n  ".join(bad)


def test_every_documented_example_passes_lint():
    """`list_functions()` 里每条文档示例塞进 JSON 模板后，lint **必须放行**。

    ⚠️ 2026-10-17 第 6 轮审计 F1（**我上一轮引入的回归**）：为修 FP-4（JSON 转义）
    把 lint 的表达式提取换成了非贪婪正则 `\$\{(.*?)\}` —— 它**不配对花括号**，于是
    `${json_dumps({'a':1})}` 被截成 `json_dumps({'a':1` → 假语法错。平台**自己文档里**
    的示例（`json_dumps` / `http_post(..., json={...})` / `jwt_encode` / `default` 套用）
    被自己的静态检查判错；而 `lint_template` 是 AI 生成回路的门（`lint_err` 直接
    `ok=False` 并回喂"你语法错了"）→ 用户抄文档示例会被逼着删掉字典字面量。

    这条是**机械穷举**（不是抽样）：405 条带 `${}` 的示例全跑。

    ⚠️ 有牙的是**这一整条链**，不是某一个常量（2026-10-17 第 7 轮守卫质量审计 ⑧）：
    实测把 `_EXPR_SPAN` 单独退回非贪婪正则**全绿**（因为语法检查已经改走
    `_scan_placeholders`，`_EXPR_SPAN` 只剩别处用途）；只有"非贪婪 + 拿它做语法提取"
    的**组合**变异才红。所以别把这条守卫的功劳记在 `_EXPR_SPAN` 上。
    """
    import json as _json

    from app.services.ai_assist import lint_template
    from app.template.manual import list_functions

    bad, total = [], 0
    for e in list_functions():
        ex = (e.get("example") or "").strip()
        if "${" not in ex:
            continue
        total += 1
        err = lint_template(_json.dumps({"v": ex}, ensure_ascii=False))
        if err:
            bad.append(f"{e['name']}: {ex} -> {err[:60]}")
    # ⚠️ 阈值不能留大缝（2026-10-17 第 7 轮守卫质量审计 ③）：实测 405 条，原来写
    # `> 300` —— 允许 **26%** 的示例静默消失仍绿。收紧到 400（删掉 6 条以上就红）。
    assert total >= 400, f"只枚举到 {total} 条示例（实测 405 条），守卫失去判别力"
    assert not bad, "这些**平台自己的文档示例**被判静态错误：\n  " + "\n  ".join(bad)


def test_snippet_descriptions_do_not_teach_nonexistent_directives():
    """片段菜单的**描述文案**里不许出现 `$repeat`（它没有这个指令）。

    ⚠️ 2026-10-17 第 6 轮审计 ⑦：同轮的 `tplCompletionProvider.ts` 与
    `TemplateEditor.vue` 都已改口（明写"没有 `$repeat`"），只有 `SnippetMenu.vue`
    的描述还留着 `$repeat 循环 N 条…` —— 用户在菜单里读到它，照着写
    `{"$repeat": [...]}` 会拿到 `unknown_directive`。原守卫只渲染**片段体**、
    不校验描述文案，所以抓不到。
    """
    import re as _re

    from app.template.json_ast import _RESERVED_KEYS

    # 2026-10-29：描述改走 i18n 目录（`descriptionKey:` → locales/<lang>/snippetMenu.ts），
    # 锚点从 `.vue` 里的字面量换到**目录里真正显示的文案**。两文都要查：
    # 英文目录漏了 `$repeat` 同样会教错人。
    #
    # ⚠️ **必须有分母**（2026-10-17 第 7 轮守卫质量审计 ①）：原来只有 `assert not bad`，
    # 于是抽取正则"永不匹配"时 `bad` 恒空 → **整条守卫永真**。
    # 分母同时钉住两件事：与真实片段条数相等、且每种语言各自都抽到了同样多条。
    snippets = _extract_vue_snippets(_frontend_src("components/workbench/SnippetMenu.vue"))
    bad: list[str] = []
    for lang in ("zh-CN", "en"):
        text = _frontend_src(f"locales/{lang}/snippetMenu.ts")
        descs = [
            m.group(1)
            for m in _re.finditer(r"description:\s*'([^']*)'", text)
        ]
        assert len(descs) == len(snippets), (
            f"{lang} 目录里匹配到 {len(descs)} 条描述，而片段有 {len(snippets)} 条 —— "
            "抽取正则漏了某种写法（守卫会静默放过没解析到的描述）"
        )
        for d in descs:
            # 比原来只查 `$repeat` 更严：描述里出现的每个 `$xxx` 都必须是**真指令**
            # （`$repeat` 不在 `_RESERVED_KEYS` 里 → 照样红）。
            for name in _re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", d):
                if f"${name}" not in _RESERVED_KEYS:
                    bad.append(f"[{lang}] ${name} 不是指令：{d}")
    assert not bad, "片段描述里在教不存在的指令：\n  " + "\n  ".join(bad)


def test_ai_few_shot_templates_all_render():
    """AI 提示词里的 few-shot 模板必须**真能渲染**（第 8 轮审计 ⑦）。

    ⚠️ 实测：few-shot 教的 `{"orders": [${repeat(...)}, {...}]}` 是**裸**占位符 ——
    JSON 解析失败 → 回退文本模式 → 文本模式里 `repeat` 不是函数 → **500**。
    手册教的是**带引号**的 `"${repeat(n)}"`，那条才对。平台自己教一条跑不通的形态，
    用户照抄必然失败（而且和"数组里的裸占位符"那条判据叠加）。
    这条守卫把提示词里所有 `{"..."}` 形态的示例抠出来逐个跑。
    """
    import re as _re

    from app.routers.mock import render_body_with_fallback
    from app.template.context import build_default_context

    src = (Path(__file__).resolve().parents[1] / "app/services/ai_assist.py").read_text(
        encoding="utf-8"
    )
    # ⚠️ ctx 必须覆盖 few-shot 里用到的**所有**字段（`count`/`vip`/`username`/`email`）——
    # 少一个就变成 `undefined_variable`，看起来像"few-shot 跑不通"，其实是守卫自己漏字段。
    ctx = build_default_context(
        method="POST", path="/x", headers={}, query={},
        body=json.dumps({"count": 2, "vip": True, "username": "u", "email": "a@b.c"}),
    )
    checked, bad = 0, []
    for m in _re.finditer(r'输出：\n(\{\{.*?\}\})\n', src, _re.S):
        tpl = m.group(1).replace("{{", "{").replace("}}", "}")
        checked += 1
        try:
            render_body_with_fallback(tpl, ctx, is_json_mode=True)
        except Exception as e:  # noqa: BLE001
            bad.append(f"{tpl[:60]} -> {getattr(e, 'code', type(e).__name__)}")
    assert checked >= 2, f"只从提示词里抠到 {checked} 条示例，守卫失去判别力"
    assert not bad, "AI 提示词的 few-shot 里有跑不通的模板：\n  " + "\n  ".join(bad)


def test_http_section_matches_manual_contract():
    """§8.6 的签名/返回键必须与 manual.py 单一真源一致（中英文两版）。

    真实缺陷（2026-11-16）：manual 已返回 {status, headers, text, json}，
    用户手册仍写 body 与不存在的 params=None；V1 助手的 search_manual
    会把旧口径注入模型，继续教出 `.body`。
    """
    from app.template.manual import list_functions

    http_items = list_functions("http")
    expected = {item["signature"] for item in http_items}
    shapes = {
        item["signature"]: item["returns"].split("{", 1)[1].split("}", 1)[0]
        for item in http_items
    }
    for path, heading in (
        (MANUAL, "### 8.6 HTTP 回调（http）"),
        (_MANUAL_EN, "### 8.6 HTTP callbacks (http)"),
    ):
        text = path.read_text(encoding="utf-8")
        assert heading in text, path
        section = text.split(heading, 1)[1].split("### 8.7", 1)[0]
        rows = {
            line.split("`", 2)[1].split("(", 1)[0]: line
            for line in section.splitlines()
            if line.startswith("| `http_")
        }
        assert set(rows) == {s.split("(", 1)[0] for s in expected}, path
        for signature in expected:
            name = signature.split("(", 1)[0]
            row = rows[name]
            assert f"`{signature}`" in row, (path.name, signature)
            shape = f"`{{{shapes[signature]}}}`"
            if name == "http_get":
                # 首行必须写全返回键；http_post/http_request 可写「同上」。
                assert shape in row, (path.name, shapes[signature])
            else:
                assert (
                    shape in row or "返回同上" in row or "the same shape" in row
                ), (path.name, shapes[signature])
        assert "body" not in section, path
        assert "params=None" not in section, path
