"""模板引擎资源护栏（R2 红队 D2/D3）。

- range() 元素上限：超限抛错（内存 bound，1e8 个 int 可达 GB 级）
- 输出上限：单次渲染文本超 1MB 抛错（'x'*1e8 类 100MB 响应）
- 错误脱敏：_err_dict 不得透出服务端模块路径
"""
from __future__ import annotations

import time

import pytest

from app.routers.template_tools import _err_dict
from app.template.engine import render_text
from app.template.errors import TemplateRenderError


def _ctx():
    from app.template.context import build_default_context

    return build_default_context(method="GET", path="/x")


def test_range_capped():
    t0 = time.monotonic()
    with pytest.raises(TemplateRenderError):
        render_text("${range(200000)}", _ctx())
    assert time.monotonic() - t0 < 8
    assert render_text("${range(3)}", _ctx()) == "[0, 1, 2]"


def test_output_capped():
    t0 = time.monotonic()
    with pytest.raises(TemplateRenderError) as e:
        render_text("${'x' * 2000000}", _ctx())
    assert time.monotonic() - t0 < 8
    assert e.value.code == "output_too_large"
    assert render_text("${'x' * 10}", _ctx()) == "x" * 10


def test_json_output_capped():
    with pytest.raises(TemplateRenderError) as e:
        render_text("${'y' * 2000000}", _ctx())
    assert e.value.code == "output_too_large"


def test_err_dict_scrubs_paths():
    d = _err_dict(ValueError('bad File "/srv/app/backend/app/template/context.py" obj app.template.context._RequestNs'))
    assert "app.template.context" not in d["message"]
    assert "/srv/app/backend" not in d["message"]
    assert d["code"] == "internal_error"
    d2 = _err_dict(TemplateRenderError("undefined_variable", "变量未定义：app.template.context._RequestNs has no attr"))
    assert "app.template.context" not in d2["message"]
    assert d2["code"] == "undefined_variable"
