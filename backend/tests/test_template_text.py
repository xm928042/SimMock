"""文本模式模板渲染测试。

覆盖：
- 基础 ${expr} 求值
- $${ 转义
- 类型转字符串规则
- 沙箱拒绝危险属性访问 / open / 双下划线
"""

from __future__ import annotations

import pytest

from app.template import TemplateRenderError, render_text


def test_render_plain_text_passthrough():
    """没有 ${} 的字符串原样返回。"""
    assert render_text("hello world", {}) == "hello world"


def test_render_simple_expression():
    assert render_text("hello ${name}", {"name": "alice"}) == "hello alice"


def test_render_arithmetic_and_dict_access():
    ctx = {"a": 2, "b": 3, "user": {"id": 99}}
    assert render_text("${a + b}", ctx) == "5"
    assert render_text("uid=${user.id}", ctx) == "uid=99"


def test_render_bool_and_none_to_string():
    """文本模式下 None → 'null'，True → 'true'。"""
    assert render_text("${flag}", {"flag": True}) == "true"
    assert render_text("${x}", {"x": None}) == "null"


def test_render_object_to_json():
    """字典/数组在文本模式下用 json.dumps 拼接。"""
    s = render_text("${obj}", {"obj": {"k": 1}})
    assert s == '{"k": 1}'


def test_render_escape_dollar_brace():
    """$${ 输出字面量 ${ 。"""
    assert render_text("$${x}", {}) == "${x}"
    # 中间夹一个真实表达式
    assert render_text("$${a} -> ${b}", {"b": 2}) == "${a} -> 2"


def test_render_unknown_var_raises():
    with pytest.raises(TemplateRenderError) as ei:
        render_text("${no_such}", {})
    assert ei.value.code == "undefined_variable"


def test_render_syntax_error_raises():
    with pytest.raises(TemplateRenderError) as ei:
        render_text("${1 + }", {"a": 1})
    assert ei.value.code == "template_syntax_error"


def test_sandbox_blocks_double_underscore():
    """禁止访问 __class__ 等危险属性。"""
    with pytest.raises(TemplateRenderError):
        render_text("${x.__class__}", {"x": ""})


def test_sandbox_no_open():
    """sandbox 默认不暴露 open / __import__。"""
    with pytest.raises(TemplateRenderError):
        render_text("${open('/etc/passwd')}", {})


def test_render_multiple_placeholders():
    ctx = {"a": 1, "b": 2}
    assert render_text("${a}+${b}=${a+b}", ctx) == "1+2=3"


def test_block_syntax_disabled():
    """{% if %} 不应触发 Jinja2 控制语法（保留为字面量）。"""
    out = render_text("{% if true %}x{% endif %}", {})
    assert out == "{% if true %}x{% endif %}"


# ---------------------------------------------------------------------------
# request.. 双点号引擎归一化（2026-09-01 用户批准：ark/GLM 双模型偏置兜底）
# ---------------------------------------------------------------------------


def test_normalize_request_double_dot():
    ctx = {"request": {"json": {"orderNo": "A1"}, "query": {}, "headers": {}}}
    # 双点号归一化为 request.json
    assert render_text("${request..orderNo}", ctx) == "A1"


def test_normalize_keeps_literal_text():
    # 字面文本中的 request.. 不触碰（用户内容保护）
    assert render_text("文档示例 request..orderNo 保持原样", {}) == "文档示例 request..orderNo 保持原样"


def test_normalize_escape_not_touched():
    # $${ 转义 = 字面输出 ${（引擎既有转义语义），表达式不解析
    assert render_text("$${request..orderNo}", {}) == "${request..orderNo}"


def test_normalize_json_mode():
    from app.template.json_ast import render_json
    jctx = {"request": {"json": {"orderNo": "A1"}, "query": {}, "headers": {}}}
    out = render_json('{"a": "${request..orderNo}"}', jctx)
    assert out == '{"a": "A1"}'
