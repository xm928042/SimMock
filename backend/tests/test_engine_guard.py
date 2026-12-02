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


def test_scan_placeholders_is_linear_on_unclosed_dollars():
    """病态输入不许退化成 O(n²)（第 16 轮审计 P0-1）。

    `"${" * k` 的每个起点都会扫到串尾：旧实现实测 8KB 1.2s / 16KB 4.7s / 32KB 18.8s。
    而这条扫描在**免认证** `/mock` 热路径（响应头 value）和预览的变量引用提取里
    都在父进程事件循环里同步跑 —— 一个 32KB 的 header 就能冻住全服 19 秒。
    """
    import time

    from app.template.engine import _scan_placeholders_ex

    s = "${" * 16000                       # 32KB
    t0 = time.perf_counter()
    spans, truncated, _work = _scan_placeholders_ex(s)
    dt = time.perf_counter() - t0
    assert dt < 1.0, f"扫描退化了：32KB 用了 {dt:.2f}s（旧实现 18.8s）"
    assert spans == [], "未闭合的 ${ 本来就不该产出占位符"
    # 病态到重扫预算耗尽时必须**大声**（truncated=True），不能静默少扫
    assert truncated is True


def test_scan_placeholders_still_finds_normal_spans():
    """预算不能把正常模板的占位符吃掉（反方向）。"""
    from app.template.engine import _scan_placeholders

    got = _scan_placeholders('{"a": "${x}", "b": "$${lit}", "c": "${vars.global.y}"}')
    # 期望值用**引擎实测**打印出来钉的（手算错过一次：位置差 3/13）
    assert [(s, e, x) for s, e, x in got] == [
        (7, 11, "x"), (20, 23, None), (36, 52, "vars.global.y"),
    ]
    # 嵌套花括号 + 字符串里的 `}` 仍要正确配对
    assert _scan_placeholders("${ {'k': '}'}['k'] }")[0][2] == " {'k': '}'}['k'] "


def test_unclosed_dollars_do_not_hide_later_placeholders():
    """大量未闭合 `${` 不能连带丢掉后面的合法占位符（第 18 轮审计 P2-3）。

    上一版用工作量预算（`4n+4096`），10KB 模板里 5 个未闭合 `${` 就会被判"截断"
    → `render_text` 抛 `template_too_complex`（旧行为是原样透出，属**误伤**），
    16MB 病态输入还要烧 5.6s 才失败。
    栈式单遍扫描：未闭合的按字面量处理，已配对的照常产出；O(n)、无预算。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text, scan_placeholders_ex

    tpl = "${" * 67 + "${1+1}"
    spans, truncated = scan_placeholders_ex(tpl)
    assert truncated is False
    # 期望值用引擎实测打印出来钉的（手算又错了一次：140 写成了 142）
    assert spans == [(134, 140, "1+1")], spans
    out = render_text(tpl, build_default_context())
    assert out.endswith("2"), out[-20:]
    # 反方向：正常模板照旧
    _spans, _tr = scan_placeholders_ex('{"a": "${x}"}')
    assert _tr is False


def test_tail_unclosed_dollars_do_not_truncate_large_templates():
    """未闭合 `${` 在**尾部**时不该触发重扫（第 19 轮审计 P2-1）。

    `_scan_placeholders_ex` 先 `find` 下一个 `${`，没有就直接结束 —— 零成本消掉
    "JS 模板串/语法文档里的字面 `${` 在模板末尾"这一整类误报。
    """
    import time

    from app.template.engine import scan_placeholders_ex

    for size in (64_000, 512_000):
        t = "x" * (size - 200 * 6 - 2 * 40) + "${1+1}" * 200 + "${" * 40
        t0 = time.perf_counter()
        spans, truncated = scan_placeholders_ex(t)
        dt = time.perf_counter() - t0
        assert truncated is False, f"size={size} 被误判截断"
        assert len(spans) == 200
        assert dt < 0.5, f"size={size} 用了 {dt:.2f}s"


def test_escape_after_unclosed_dollar_is_preserved():
    """`$${` 转义在"前面有未闭合 `${`"时也不能被求值（第 20 轮审计 P2-1）。

    `find("${")` 会命中 `$${` 里的 `${`；若拿它当重扫起点，转义语义就丢了 ——
    `${$${1+1}` 会被求值成 `'${$2'`（正确是 `'${${1+1}'`）。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text, scan_placeholders_ex

    for tpl in ("${$${1+1}", "abc${$${1+1}", "${a$${1+1}b"):
        spans, truncated = scan_placeholders_ex(tpl)
        assert truncated is False
        # 位置随前缀变化（实测钉的），只断言"存在一个转义 span"
        assert any(expr is None for _s, _e, expr in spans), (tpl, spans)
        out = render_text(tpl, build_default_context())
        assert "2" not in out, f"{tpl!r} 里的转义被求值了：{out!r}"
        assert "${1+1}" in out, (tpl, out)


def test_bare_function_name_is_loud_not_a_heap_address():
    """`${now}` 不许渲染成 `<function now at 0x...>`（第 24 轮并行会话审计）。

    原行为：`_to_string` 对 callable 直接 `str()` → 内存地址进响应体，而且
    `validate_template` 会把它判成"渲染通过"（**静默错值**）。现在抛
    `method_not_called`，与 faker 成员漏括号同一口径。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        render_text("${now}", build_default_context())
    assert ei.value.code == "method_not_called"
    assert "0x" not in str(ei.value)
    # 反方向：加了括号照常渲染
    out = render_text("${now().year}", build_default_context())
    assert out.isdigit(), out


def test_functions_and_objects_are_rejected_at_any_depth():
    """裸函数/对象（含**嵌套在容器里**）不许渲染成 repr（第 24 轮并行会话）。

    `${[now]}` 的顶层是 list（类型安全），只查顶层会放过里面的函数 ——
    `_json_default` 把它 str() 成 `<function ... at 0x...>`，内存地址照样进响应体。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    ctx = build_default_context()
    for tpl in ("${now}", "${[now]}", "${request}", "${faker}"):
        with pytest.raises(TemplateRenderError) as ei:
            render_text(tpl, ctx)
        assert ei.value.code in ("method_not_called", "unsupported_value"), tpl
        assert "0x" not in str(ei.value)
    # 反方向：原生值保留
    assert render_text("${1+1}", ctx) == "2"
    assert render_text("${[1,2]}", ctx) == "[1, 2]"


def test_json_single_placeholder_rejects_functions_and_objects():
    """JSON 模式的**单占位符**分支同样要拒（它绕过 `_to_string`）。"""
    import json as _json

    from app.template.context import build_default_context
    from app.template.json_ast import render_json
    from app.template.errors import TemplateRenderError

    ctx = build_default_context()
    for tpl in ('{"t": "${now}"}', '{"t": "${[now]}"}', '{"t": "${request}"}'):
        with pytest.raises(TemplateRenderError) as ei:
            render_json(tpl, ctx)
        assert ei.value.code in ("method_not_called", "unsupported_value"), tpl
    assert _json.loads(render_json('{"t": "${1+1}"}', ctx)) == {"t": 2}
    assert _json.loads(render_json('{"t": "${[1,2]}"}', ctx)) == {"t": [1, 2]}
