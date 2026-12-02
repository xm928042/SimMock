"""text 模式的 lint 假阳性（审计 B1，2026-10-15）。

实测：`lint_unquoted_expression` 是个 **JSON 引号状态机**，对 text 模板毫无意义，
但它对 text 模板全量误报——

  lint=拒绝  <div>${request.json.orderNo}</div>   引擎渲染 OK  '<div>A1</div>'
  lint=拒绝  order=${request.json.orderNo}        引擎渲染 OK  'order=A1'
  lint=拒绝  <p>${request.json.n} items</p>       引擎渲染 OK  '<p>3 items</p>'

**最硬的证据**：`assist` 自己喂给模型的 text few-shot 示例
`<div>hello ${request.query.name}</div>` **被平台自己的 lint 拒**，而引擎渲染正常。
于是 text 模式的 AI 生成 100% 失败，且回喂话术还教模型「把表达式用引号包起来」
——在 text 模式下这是**错的建议**。
"""

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from app.services.ai_assist import lint_template  # noqa: E402

TEXT_TPL = "<div>${request.json.orderNo}</div>"


def test_text_mode_accepts_a_plain_text_template():
    assert not lint_template(TEXT_TPL, mode="text"), \
        "引擎能渲染的 text 模板不该被 JSON 规则拦下"


def test_text_mode_accepts_the_prompts_own_few_shot_example():
    """提示词教的形状被自己的 lint 拒绝——这是最不能接受的形态。"""
    assert not lint_template("<div>hello ${request.query.name}</div>", mode="text")


def test_text_mode_accepts_expression_not_inside_quotes():
    for t in ["order=${request.json.orderNo}",
              "<p>${request.json.n} items</p>",
              "Hello ${faker.name()}, welcome"]:
        assert not lint_template(t, mode="text"), t


def test_json_mode_still_rejects_unquoted_expression():
    """回归守卫：修 text 模式**不能**把 JSON 模式的这条规则一起放过。"""
    assert lint_template(TEXT_TPL, mode="json"), "JSON 模式必须继续拦裸表达式"


def test_json_mode_is_the_default_so_existing_callers_are_unaffected():
    assert lint_template(TEXT_TPL), "不传 mode 时按 json 处理（既有调用点不变）"


def test_text_mode_still_catches_real_errors():
    """text 模式也要拦真错——不能因为修假阳性就整条规则关掉。"""
    assert lint_template("${request..orderNo}", mode="text"), "双点号在 text 模式也非法"


def test_every_lint_template_call_site_passes_mode():
    """AST 守卫：新增调用点忘了传 mode 会静默退回 JSON 规则（= 假阳性复发）。

    静态检查只保证「没漏传」；**行为**由上面几条测试覆盖。
    """
    root = Path(__file__).resolve().parents[2]
    found = 0
    for rel in ("app/services/ai_assist.py", "app/services/render_isolated.py",
                "benchmark/judge.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            name = n.func.id if isinstance(n.func, ast.Name) else None
            # 两种形态：直接调 `lint_template(t, mode)`，或丢进渲染池
            # `run_render(lint_isolated, t, mode)`（AI 链走子进程后是后者）。
            is_lint = name == "lint_template"
            is_isolated = (
                name == "run_render" and n.args
                and isinstance(n.args[0], ast.Name) and n.args[0].id == "lint_isolated"
            )
            if not (is_lint or is_isolated):
                continue
            found += 1
            kw = {k.arg for k in n.keywords}
            # mode 可以位置传（第 2 个参数 / run_render 的第 3 个参数）
            positional = len(n.args) >= (2 if is_lint else 3)
            assert "mode" in kw or positional, (
                f"{rel}:{n.lineno} 的 lint 调用没传 mode（会静默退回 JSON 规则）"
            )
    assert found >= 3, f"只找到 {found} 个调用点，预期至少 3（改名了？）"


def test_engine_never_evaluates_escapes_and_raw_values():
    """**引擎不求值的区域不该被任何 lint 规则误拒。**

    2026-10-15 审计发现：`lint_request_double_dot` 与 `lint_request_quote` 原先跑在
    **未屏蔽**的文本上，于是 `$${request..x}` / `{"$raw": "...request..x..."}`
    这类渲染正常的字面文案被误拒——而同一位置的另 4 条规则都走了屏蔽，结论相反。
    """
    from app.services.ai_assist import lint_template
    from app.template.engine import render_text

    # `$${` 是转义：渲染出字面量 `${`，里面不是表达式
    for t in ["<div>$${request..x}</div>", "<div>$${request.'x'}</div>"]:
        assert not lint_template(t, mode="text"), f"{t!r} 引擎不求值，不该被拒"
        # 要点是「渲染出**字面** `${`」——里面那串不是表达式
        assert "${" in render_text(t, {"request": {"json": {}, "query": {}, "headers": {}}}), \
            "`$${` 应渲染成字面量 `${`"

    # `$raw` 的值原样输出，引擎不求值
    t = '{"$raw": "<div>${request..x}</div>"}'
    assert not lint_template(t, mode="json"), "$raw 的值引擎不求值，不该被拒"

    # 对照：**真的**在 `${}` 里的双点号，两条规则都仍要拦
    assert lint_template('{"a": "${request..x}"}', mode="json")
    assert lint_template('{"a": "${request.\'x\'}"}', mode="json")
