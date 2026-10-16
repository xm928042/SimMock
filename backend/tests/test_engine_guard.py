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
    """`range()` 的元素上限必须真的由**它自己**拦住。

    ⚠️ 原来写的是 `${range(200000)}` 直接渲染 —— 那条**空转**：200000 个 int 的输出
    本身就会撞**输出上限**（1MB），所以把 range 的 cap 整个删掉，这条照样绿
    （2026-10-16 守卫质量审计实测：`no-cap range(200000)` 仍报 `output_too_large`）。
    改用 `|length`（输出只有几个字符），输出上限就掩盖不了它。
    """
    t0 = time.monotonic()
    with pytest.raises(TemplateRenderError) as e:
        render_text("${range(100001)|length}", _ctx())
    assert time.monotonic() - t0 < 8
    assert "元素过多" in str(e.value), str(e.value)
    # 边界：刚好到上限要通过
    assert render_text("${range(100000)|length}", _ctx()) == "100000"
    assert render_text("${range(3)}", _ctx()) == "[0, 1, 2]"


def test_output_capped():
    t0 = time.monotonic()
    with pytest.raises(TemplateRenderError) as e:
        render_text("${'x' * 2000000}", _ctx())
    assert time.monotonic() - t0 < 8
    assert e.value.code == "output_too_large"
    assert render_text("${'x' * 10}", _ctx()) == "x" * 10


def test_json_output_capped():
    """**JSON 模式**的输出上限必须真的走 `render_json`。

    ⚠️ 原来这条与 `test_output_capped` **逐字相同**（只把 `x` 换成 `y`），调的是
    `render_text` —— 也就是 `json_ast._MAX_OUTPUT_CHARS` 这条路径**零覆盖**：
    把它设成 1e9，全套守卫照样绿（2026-10-16 守卫质量审计实测）。
    """
    from app.template.json_ast import render_json

    big = '{"v": "${' + repr("y" * 2000000) + '}"}'
    with pytest.raises(TemplateRenderError) as e:
        render_json(big, _ctx())
    assert e.value.code == "output_too_large"
    # 小输出照常
    assert render_json('{"v": "x"}', _ctx()) == '{"v": "x"}'


def test_err_dict_scrubs_paths():
    d = _err_dict(ValueError('bad File "/srv/app/backend/app/template/context.py" obj app.template.context._RequestNs'))
    assert "app.template.context" not in d["message"]
    assert "/srv/app/backend" not in d["message"]
    assert d["code"] == "internal_error"
    d2 = _err_dict(TemplateRenderError("undefined_variable", "变量未定义：app.template.context._RequestNs has no attr"))
    assert "app.template.context" not in d2["message"]
    assert d2["code"] == "undefined_variable"


def test_environment_exposes_no_undocumented_jinja_globals():
    """模板里能用的**全局名**必须都在平台自己的命名空间里 —— 不许有 Jinja 暗面。

    Jinja 默认往 `env.globals` 塞 `cycler` / `dict` / `joiner` / `lipsum` / `namespace`，
    它们**可达但没有任何文档**（手册、AI 提示词、前端补全、全部测试里 0 处提及）。
    留着就是"能写、查不到、也不知道以后还会不会变"的暗面。
    `range` 是唯一允许留下的：它由**平台自己**注册（手册有），只是在 Jinja 的
    globals 里同名的那个槽位上被 ctx 覆盖。

    这条守卫是**钉死整个集合**（不是"名单里的都不许有"）—— Jinja 升级后新增一个
    全局名，它会红；用名单式的写法就抓不到。
    """
    from app.template.sandbox import get_env

    leaked = sorted(set(get_env().globals) - {"range"})
    assert not leaked, (
        f"这些全局名没进手册却在模板里可用: {leaked} —— 要么接线进命名空间并写进手册，"
        "要么在 _JINJA_DEFAULT_GLOBALS 里清掉"
    )
