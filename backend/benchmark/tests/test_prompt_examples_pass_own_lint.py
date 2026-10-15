"""提示词内嵌的示例必须能通过**它自己那个 mode** 的 lint。

B1（2026-10-15 实测）就是这个形状：`assist` 喂给模型的 text 模式 few-shot 示例
`<div>hello ${request.query.name}</div>` **被平台自己的 lint 拒**，而引擎渲染正常。
模型照着自己被教的形状写，然后被判错——这是最不能接受的一类不一致。

已有守卫 `test_all_few_shot_examples_are_runnable` 只覆盖 `_FEW_SHOT_POOL`，
**不覆盖** `_TEMPLATE_SHAPE_EXAMPLE_*` 这四个（json/text 各中英两份）。
这条把它们全盖住。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from app.services import ai_assist as A  # noqa: E402

EXAMPLES = [
    ("_TEMPLATE_SHAPE_EXAMPLE_ZH", "json"),
    ("_TEMPLATE_SHAPE_EXAMPLE_EN", "json"),
    ("_TEMPLATE_SHAPE_EXAMPLE_TEXT_ZH", "text"),
    ("_TEMPLATE_SHAPE_EXAMPLE_TEXT_EN", "text"),
]


@pytest.mark.parametrize("name,mode", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_prompt_example_passes_its_own_lint(name, mode):
    raw = getattr(A, name, None)
    assert raw, f"{name} 不存在或为空"
    try:
        template = json.loads(raw)["template"]
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"{name} 不是合法 JSON 载荷或缺少 template 键：{e}")
    assert not A.lint_template(template, mode=mode), (
        f"{name}（mode={mode}）的模板被自己的 lint 拒了："
        f"{A.lint_template(template, mode=mode)}\n模板：{template!r}")


@pytest.mark.parametrize("name,mode", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_prompt_example_actually_renders(name, mode):
    """lint 放行还不够——示例必须真能渲染出东西。"""
    from app.services.ai_assist import _build_validation_context
    from app.template.engine import render_text
    from app.template.json_ast import render_json

    template = json.loads(getattr(A, name))["template"]
    ctx = _build_validation_context(
        {"method": "GET", "path": "/x", "query": {"name": "tom"},
         "headers": {}, "body": {}}, None)
    try:
        out = render_json(template, ctx) if mode == "json" else render_text(template, ctx)
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"{name} 渲染失败：{type(e).__name__}: {e}\n模板：{template!r}")
    assert out is not None and str(out) != "", f"{name} 渲染出空结果"
