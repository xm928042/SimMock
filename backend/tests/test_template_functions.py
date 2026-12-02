"""内置函数库测试 - 走 render_text 全链路。"""

from __future__ import annotations

import json
import re

import pytest

from app.template import render_text
from app.template.context import build_default_context
from app.template.functions import build_function_namespace
from app.template.json_ast import render_json
from app.template.functions.id_fns import _reset_counters


@pytest.fixture(autouse=True)
def _clean_incr_counter():
    _reset_counters()
    yield
    _reset_counters()


def _ctx(**kwargs):
    return build_default_context(**kwargs)


def test_random_int_in_range():
    for _ in range(20):
        v = int(render_text("${random_int(1, 5)}", _ctx()))
        assert 1 <= v <= 5


def test_random_choice():
    v = render_text("${random_choice(['a','b','c'])}", _ctx())
    assert v in {"a", "b", "c"}


def test_random_str_length():
    v = render_text("${random_str(10)}", _ctx())
    assert len(v) == 10


def test_uuid_short_length_and_format():
    v = render_text("${uuid_short()}", _ctx())
    assert re.fullmatch(r"[0-9a-f]{8}", v)


def test_uuid_v4_standard_format():
    # 修复 manual 元数据(uuid_v4) 与注册名(旧为 uuid) 不一致：
    # 函数库面板点 uuid_v4 试运行必须能真正调用到该函数。
    v = render_text("${uuid_v4()}", _ctx())
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        v,
    )


def test_incr_grows():
    a = int(render_text("${incr('k')}", _ctx()))
    b = int(render_text("${incr('k')}", _ctx()))
    assert b == a + 1
    # 不同 key 互不影响
    c = int(render_text("${incr('other')}", _ctx()))
    assert c == 1


def test_snowflake_strictly_increasing():
    a = int(render_text("${snowflake()}", _ctx()))
    b = int(render_text("${snowflake()}", _ctx()))
    assert b > a


def test_md5_value():
    out = render_text("${md5('abc')}", _ctx())
    assert out == "900150983cd24fb0d6963f7d28e17f72"


def test_base64_roundtrip():
    enc = render_text("${base64_encode('hello')}", _ctx())
    assert enc == "aGVsbG8="
    dec = render_text("${base64_decode('aGVsbG8=')}", _ctx())
    assert dec == "hello"


def test_url_encode():
    out = render_text("${url_encode('a b/c')}", _ctx())
    assert out == "a%20b%2Fc"


def test_jwt_roundtrip():
    enc = render_text(
        "${jwt_encode({'uid': 1}, 'secret')}", _ctx()
    )
    # 解码并验证 payload
    payload = json.loads(
        render_text(
            f"${{json_dumps(jwt_decode('{enc}', 'secret'))}}", _ctx()
        )
    )
    assert payload["uid"] == 1


def test_date_format_from_iso():
    out = render_text(
        "${date_format('2026-06-23T10:30:00+00:00', '%Y-%m-%d')}", _ctx()
    )
    assert out == "2026-06-23"


def test_date_add():
    out = render_text(
        "${date_format(date_add('2026-06-23T00:00:00+00:00', days=2), '%Y-%m-%d')}",
        _ctx(),
    )
    assert out == "2026-06-25"


def test_now_ms_is_number():
    out = render_text("${now_ms()}", _ctx())
    assert out.isdigit()


def test_json_dumps_parse():
    out = render_text("${json_dumps({'a': 1})}", _ctx())
    assert json.loads(out) == {"a": 1}


def test_default_fallback():
    assert render_text("${default(None, 'fb')}", _ctx()) == "fb"
    assert render_text("${default('', 'fb')}", _ctx()) == "fb"
    assert render_text("${default('hi', 'fb')}", _ctx()) == "hi"


def test_len_and_range_and_sum():
    assert render_text("${len([1,2,3])}", _ctx()) == "3"
    # range 在模板里返回列表
    assert render_text("${range(3)}", _ctx()) == "[0, 1, 2]"
    assert render_text("${sum([1,2,3,4])}", _ctx()) == "10"


def test_faker_name_returns_string():
    out = render_text("${faker.name()}", _ctx())
    assert isinstance(out, str)
    assert len(out) > 0


def test_request_context_headers_case_insensitive():
    ctx = _ctx(headers={"X-User-Id": "1001"})
    assert render_text("${request.headers['x-user-id']}", ctx) == "1001"
    assert render_text("${request.headers['X-USER-ID']}", ctx) == "1001"


def test_request_json_parsed():
    ctx = _ctx(body='{"name":"alice"}')
    assert render_text("${request.json.name}", ctx) == "alice"


def test_path_params_injected():
    ctx = _ctx(path_params={"order_id": "42"})
    assert render_text("${path.order_id}", ctx) == "42"


def test_http_get_unsafe_url_returns_none():
    # localhost 在 SSRF 黑名单里，应直接返回 None
    out = render_text("${http_get('http://localhost/x')}", _ctx())
    assert out == "null"


def test_http_field_guard_falls_back_on_failure_and_non_json():
    """提示词推荐的 $set/$if 兜底必须真可用。

    http_get 失败时返回 None、非 JSON 响应的 .json 也是 None；直接链式
    取字段会抛「变量未定义」。这个形态写进了能力清单 usage，必须由引擎
    测试钉住，否则模型照着抄也会 500。
    """
    from app.services.ai_assistant.v2.planner import _HTTP_GUARD_EXAMPLE

    for response, expected in (
        (None, "unknown"),
        ({"status": 200, "headers": {}, "text": "ok", "json": None}, "unknown"),
        (
            {"status": 200, "headers": {}, "text": "{}", "json": {"status": "ok"}},
            "ok",
        ),
    ):
        ctx = _ctx()
        ctx["url"] = "x"
        ctx["http_get"] = lambda *args, _r=response, **kwargs: _r
        assert json.loads(render_json(_HTTP_GUARD_EXAMPLE, ctx)) == {
            "status": expected
        }


# ---------------------------------------------------------------------------
# 静态守卫：函数体不许引用**未绑定的全局名**（改名/搬移漏改的那种）
# ---------------------------------------------------------------------------


def _unbound_globals(fn) -> list[str]:
    """列出函数体里引用了、但既不在 globals 也不是内建的名字（含嵌套 code）。"""
    import builtins
    import dis

    bad: list[str] = []
    code = fn.__code__
    stack = [code]
    while stack:
        c = stack.pop()
        for ins in dis.get_instructions(c):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME") and isinstance(ins.argval, str):
                n = ins.argval
                if n not in fn.__globals__ and not hasattr(builtins, n):
                    bad.append(n)
        stack.extend(k for k in c.co_consts if hasattr(k, "co_code"))
    return bad


def test_no_function_references_an_unbound_global():
    """函数体不许引用未绑定的全局名 —— 这是"改名漏改一处"的**静态**守卫。

    真实事故（2026-10-16）：把 `http_request` 的形参 `json_body` 改名成 `json` 时，
    函数体里 `json=json_body` 那一处漏改。`NameError` 被
    `except Exception: return None` **吞掉**，于是 `http_get` / `http_post` /
    `http_request` **一次请求都不发、永远返回 None** —— 而 `None` 正是文档写明的
    "出错返回值"，调用方分不出（静默）。

    为什么必须是**静态**检查：动态调用测不出来（异常被吞成 None），
    只有 `tests/test_http_fns_ssrf.py` 那种带 mock transport 的测试才会显形 ——
    而它当时没被跑进选测集。静态检查不依赖"记得跑哪个文件"。
    """
    ns = build_function_namespace()

    def _functions_to_check():
        """命名空间里所有**带 code object 的函数** —— 含对象成员上的方法。

        ⚠️ 只遍历 `ns.items()` 里 `hasattr(fn, "__code__")` 的值会**漏掉整个 faker 命名空间**：
        `ns["faker"]` 是个对象，它自己没 `__code__`，而类里 34 个手写方法才是最容易
        改名漏改的地方。实测：把 `name()` 里的 `_call_` 改成 `_call_MUTANT`，
        旧判据全绿（2026-10-17 守卫质量审计）。
        """
        import importlib
        import pkgutil

        from app.template import functions as _pkg

        # ① 命名空间里可达的函数（含对象成员上的方法）
        for name, fn in ns.items():
            if hasattr(fn, "__code__"):
                yield name, fn
                continue
            for attr_name, attr in vars(type(fn)).items():
                if hasattr(attr, "__code__"):
                    yield f"{name}.{attr_name}", attr
        # ② **模块级函数**（含私有 helper）—— 2026-10-17 审计：`_faker_for` 里把
        #    `_FAKERS` 改成 `_FAKERS_MUTANT` 时，只扫 ① 会全绿；而这些 helper 是
        #    改名漏改的高发区（它们不在命名空间里，却天天被调用）。
        #
        # ⚠️ 射程是**整个 `app/template/**`**，不只是 `functions/`（2026-10-17 守卫质量
        # 审计 r4/r5）：原实现的 docstring 写"函数体不许引用未绑定的全局名"，但只遍历
        # `app.template.functions` 一个包 —— 把 `sandbox.py` 里的 `_SAFE_ENV` 或
        # `json_ast.py` 里的 `_RESERVED_KEYS` 改名，全绿。而那次真实事故
        # （`json_body` → `json` 漏改一处）正是"模块里的全局名被改名"，与在哪个文件无关。
        from app.template import __path__ as _tpl_path

        for _mi in pkgutil.walk_packages(_tpl_path, prefix="app.template."):
            _m = importlib.import_module(_mi.name)
            for _n, _v in vars(_m).items():
                if hasattr(_v, "__code__") and getattr(_v, "__module__", None) == _m.__name__:
                    yield f"{_mi.name}.{_n}", _v

    bad = []
    for name, fn in _functions_to_check():
        for n in _unbound_globals(fn):
            bad.append(f"{name} 引用了未绑定的名字 {n!r}")
    assert not bad, "函数体引用了未绑定全局名（改名/搬移漏改？）：\n  " + "\n  ".join(bad)


@pytest.mark.parametrize("tpl,expect", [
    ("${range(5)}", "[0, 1, 2, 3, 4]"),
    ("${range(1, 5)}", "[1, 2, 3, 4]"),
    ("${range(1, 5, 2)}", "[1, 3]"),
    ("${range(0)}", "[]"),
    ("${range(5, 1)}", "[]"),
    ("${range(5, 1, -1)}", "[5, 4, 3, 2]"),
    ("${range(start=1, stop=5, step=2)}", "[1, 3]"),
])
def test_range_matches_builtin_for_normal_inputs(tpl: str, expect: str) -> None:
    """`range` 的正常写法必须与 Python 内建一致（含按手册写关键字）。"""
    from app.template.context import build_default_context
    from app.template.engine import render_text

    assert render_text(tpl, build_default_context()) == expect


@pytest.mark.parametrize("tpl", ["${range(5, step=2)}", "${range(1, none)}",
                                 "${range(0, none)}", "${range(1, 5, 0)}"])
def test_range_edges_are_loud_not_silent(tpl: str) -> None:
    """`range` 的边界输入必须**大声**，不能静默给错值。

    ⚠️ `stop` 用 `None` 当"没传"的哨兵时，`range(5, step=2)` 会**静默丢掉 step**、
    `${range(1, request.json.stop)}`（JSON null）会静默变成 `range(1)` = `[0]` ——
    而 Python 内建对这两种都是 `TypeError`（2026-10-16 对抗验证实测）。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError):
        render_text(tpl, build_default_context())


def test_function_namespace_has_no_silent_key_collisions():
    """`build_function_namespace()` 里的键不许被**静默覆盖**。

    真实事故（2026-10-16）：`ns["faker_en"] = faker_fns.faker_en_namespace()` 紧接着被
    `ns.update(faker_fns.marked_namespaces())` 覆盖 —— 今天两者是同一个单例所以没有可见
    后果，但**改那一行完全无效、不报错**（将来谁想调整 `${faker_en}` 的语义，改动会静默
    丢弃）。与 faker `_HIDDEN` / `BLOCKED` 那次后门同族：都是"两份名单重叠，重叠处静默丢一边"。

    这条守卫做**两件事**，缺一件就抓不到真实缺陷（第一版只做了前一件，
    变异验证当场证明它抓不到"显式赋值被后面的 update 覆盖"）：
      1. 各来源之间逐份对账（能指出是哪两份重叠）
      2. **扫函数源码**里所有 `ns["..."] =` 显式赋值，看有没有哪个键也出现在
         某个 `update(...)` 的来源里 —— 覆盖发生在源码层面，只看来源字典看不出来
    """
    import inspect
    import re

    from app.template.functions import (
        encode_fns,
        faker_fns,
        http_fns,
        id_fns,
        random_fns,
        time_fns,
        utils_fns,
    )

    sources = {
        "random_fns": set(random_fns.export()),
        "id_fns": set(id_fns.export()),
        "time_fns": set(time_fns.export()),
        "encode_fns": set(encode_fns.export()),
        "utils_fns": set(utils_fns.export()),
        "faker（命名空间）": {"faker"},
        "marked_namespaces": set(faker_fns.marked_namespaces()),
        "http_fns": set(http_fns.export()),
    }
    seen: dict[str, str] = {}
    dup: list[str] = []
    for src, keys in sources.items():
        for k in sorted(keys):
            if k in seen:
                dup.append(f"{k!r}: {seen[k]} 与 {src}")
            seen[k] = src

    # (2) 源码层面的覆盖：显式赋值 `ns["k"] = ...` 的 k 若也在某个 update 的来源里，
    #     那次赋值就是**死代码** —— 改它不会有任何效果，而且不报错。
    # ⚠️ 必须**排除注释行**：`__init__.py` 的注释里就写了 `ns["faker_en"] = ...` 这个
    # 反例本身，不排除的话正则会把它当成真赋值 —— 守卫会**恒红**（第一版就是这样，
    # 实测基线就 failed），而恒红的守卫等于没有。
    _code_lines = [
        ln for ln in inspect.getsource(build_function_namespace).splitlines()
        if not ln.lstrip().startswith("#")
    ]
    explicit = set(re.findall(r'ns\["([^"]+)"\]\s*=', "\n".join(_code_lines)))
    # ⚠️ 只取**来自 `ns.update(...)` 的**那些来源：`"faker（命名空间）"` 这一条本身就是
    # 显式赋值的代表，把它算进来会让 `explicit ∩ updated` 恒含 "faker"（基线就红）。
    updated = set().union(
        *(keys for src, keys in sources.items() if src != "faker（命名空间）")
    )
    for k in sorted(explicit & updated):
        dup.append(
            f"{k!r}: 函数里的显式赋值 `ns[{k!r}] = ...` 被后面的 ns.update(...) 静默覆盖"
        )

    assert not dup, (
        "命名空间键被静默覆盖（改被覆盖的那一份不会有任何效果）：\n  " + "\n  ".join(dup)
    )


def test_every_functions_module_is_wired_into_the_namespace():
    """`app/template/functions/` 下的每个模块都必须真的接进 `build_function_namespace()`。

    真实事故（2026-08-30 落地 → 2026-10-16 才发现，**7 周**）：`state_fns.py` 写了
    88 行、docstring 承诺 `store.set/get/delete/keys` 可用，但**从未注册**
    （`${store}` → 变量未定义）、手册与文档 0 处提及、零测试、零引用。
    它是一句**会骗人的承诺**，而没人会注意到 —— 因为没有一条测试问
    "这个目录里的模块都接线了吗"。

    （该模块已按用户裁决删除：跨请求状态现由数据银行提供，而进程内 store 在
    多 worker 部署下会静默错值。守卫留着，防下一个"写了没接"的模块。）
    """
    import inspect
    import pkgutil

    from app.template import functions as fns_pkg
    from app.template.functions import build_function_namespace

    src = inspect.getsource(build_function_namespace)
    unwired = []
    for mod in pkgutil.iter_modules(fns_pkg.__path__):
        name = mod.name
        if name.startswith("_"):
            continue
        # 模块名必须出现在 build_function_namespace 的源码里（即被 import/注册过）
        if name not in src:
            unwired.append(name)
    assert not unwired, (
        f"这些模块没接进函数命名空间（写了但用户调不到）: {unwired} —— "
        "要么接线，要么删掉"
    )


@pytest.mark.parametrize("expr", [
    "10**100000000",              # 实测 302 s 且**持有 GIL**（预算一次都不触发）
    "10**20000000",               # 29.6 s
    "10**5000000",                # 3.3 s
    "10**request.json.n",         # 常量底数 + 变量指数（攻击者可控 n）
    "2**request.json.n",          # 小底数也一样：2**10**8 是 3000 万位
    "request.json.n**100000000",
    "(-2)**100000000",
])
def test_pow_bombs_are_rejected_fast(expr: str) -> None:
    """超大幂必须**立刻**拒绝，不能真的去算（第 12 轮审计 F1）。

    ⚠️ `budget.check_budget()` 是**协作式**的，只在渲染循环里检查 —— **单条表达式内部
    没有检查点**。`{"a": "${10**100000000}"}` 的全部成本在 CPython `long_pow` 这一次
    C 调用里：预算一次都不触发，而且**持有 GIL** → 事件循环、所有线程、所有用户一起冻住。
    实测 10**100000000 用 302.5 s（预算写的是 5 s）。而 `/mock/...` 是**免认证公开**
    端点、模板来自用户可控的 `response_body` → 一个匿名请求就能全站冻结几分钟。
    """
    import time

    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.sandbox import eval_expression

    t0 = time.perf_counter()
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression(expr, build_default_context())
    assert ei.value.code == "expression_error", expr
    assert time.perf_counter() - t0 < 1.0, f"{expr} 没有立刻拒绝（真的去算了）"


@pytest.mark.parametrize("expr", [
    '"a"*1000000000',            # 实测 7.4 s，一次 C 级分配、持 GIL
    '"a"*100000000',
    "[0]*100000000",             # 实测 800 MB —— 我的探针真跑过一次，进程被 OOM 杀掉
    "(0,)*100000000",
    '"ab"*50000000',
])
def test_repeat_bombs_are_rejected_fast(expr: str) -> None:
    """`"x" * N` / `[0] * N` 是**同一类**"单步就很大"的炸弹，也必须立刻拒绝。

    ⚠️ 与幂炸弹同源：一次 C 级分配，`budget` 的协作式检查一次都不触发，而且持 GIL。
    ⚠️ 判据必须含**列表/元组字面量** —— 第一版只认 str/bytes，`[0]*10**8` 从闸里漏过去，
    我自己的探针真跑了一次、800 MB 把进程 OOM 掉（exit 137）。
    """
    import time

    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.sandbox import eval_expression

    t0 = time.perf_counter()
    with pytest.raises(TemplateRenderError) as ei:
        eval_expression(expr, build_default_context())
    assert ei.value.code == "expression_error", expr
    assert time.perf_counter() - t0 < 1.0, f"{expr} 没有立刻拒绝"


@pytest.mark.parametrize("expr", [
    "10**5000000 ~ \"\"",             # Jinja 的 `~` 让 ast.parse 失败 → 不许 fail-open
    "10 ** request.json.class",        # 关键字属性名同理（`.class` 在 Python 里是语法错）
    "10**100000000 ~ \"\"",
])
def test_gate_does_not_fail_open_on_template_only_syntax(expr: str) -> None:
    """解析失败**不能等于放行**（第 13 轮审计 P0-1）。

    ⚠️ Jinja 语法不是 Python 子集：`~`（拼接）与关键字属性名（`.class` / `.global`）都让
    `ast.parse` 直接 SyntaxError。我第 12 轮那版 `except SyntaxError: return None` 于是
    **整条闸静默失效** —— `10**5000000 ~ ""` 实测 3.5 s、`10 ** request.json.class` >30 s。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, expr


@pytest.mark.parametrize("expr", [
    "2 ** 0.5", "2 ** 10.0", "2 ** (1/2)", "2 ** (3-1)", "100 ** 0.5",
    "2 ** 3 ** 2", "10 ** (2 ** 3)", "2 ** (2 ** 10)", "10**-999999999", "7**200000",
])
def test_normal_powers_are_not_false_positives(expr: str) -> None:
    """正常幂写法不许被误伤（第 13 轮审计的误伤族，8 条）。

    ⚠️ 我第 12 轮那版把"指数是不是 `Constant` 字面量"当成"底数会不会增长"的代理，
    于是开平方 `2 ** 0.5`、浮点指数、常量表达式 `2 ** (3-1)` 全被拦。
    修法是**常量折叠** + 按**结果位数上界**判。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is None, expr


@pytest.mark.parametrize("tpl,expect", [
    ('{"$if": 1, "$then": 2}', "2"),
    ('{"$if": true, "$then": 2}', "2"),
    ('{"$if": null, "$then": 2, "$else": 3}', "3"),
    ('{"$if": [1], "$then": 2}', "2"),
])
def test_non_string_if_value_matches_the_baseline(tpl: str, expect: str) -> None:
    """非字符串 `$if` 值要**与基线行为一致**（第 13 轮审计 P0-2）。

    ⚠️ 我第 12 轮的闸对非字符串抛**裸 `TypeError`**（`ast.parse(1)`）→ 逃出 `mock_entry`
    的 `except TemplateRenderError` → 匿名请求触发裸 500 且不写日志（基线是 200）。
    修法：照 Jinja 自己的口径**强转成字符串**（`str(1)` → `"1"` → 常量 1 → 按字面量真值），
    行为与基线完全一致，闸也能看见它。
    """
    from app.template.context import build_default_context
    from app.template.json_ast import render_json

    assert render_json(tpl, build_default_context()) == expect


@pytest.mark.parametrize("tpl", [
    # ⚠️ **位置参数也要钳**（第 13 轮自查实测）：第一版的钳制只处理 `kwargs`，而
    # `faker.pylist(10000000)` 是**位置参数** —— 照样 5 s+，钳制形同虚设。
    '${faker.pylist(10000000)}',
    '${faker.pystr(100000000, 100000000)}',
    '${faker.random_elements("abc", 100000000)}',
    '${faker.paragraphs(10000000)}',
    '${faker.words(100000000)}',
    # ⚠️ 下面这批是第 14 轮审计报的"手写名单漏网"（12 个方法 + 2 条死键）——
    # 判据已改成**按签名子串发现**（精确匹配时 `nb_texts` / `uncompressed_size` 匹配不上）。
    '${faker.csv(num_rows=1000000)}',
    '${faker.json(num_rows=1000000)}',
    '${faker.json_bytes(num_rows=1000000)}',
    '${faker.texts(nb_texts=1000000)}',
    '${faker.fixed_width(num_rows=1000000)}',
    '${faker.zip(uncompressed_size=1000000000)}',
    '${faker.tar(uncompressed_size=1000000000)}',
    '${faker.password(length=100000000)}',
    '${faker.nic_handles(count=1000000)}',
    '${faker.dga(length=10000000)}',
    '${faker.pystruct(count=1000000)}',
    '${faker.random_choices(["a", "b"], length=10000000)}',
    '${random_str(100000000)}',
    '${faker.pylist(nb_elements=10000000)}',
    '${faker.paragraphs(nb=10000000)}',
    '${faker.words(nb=100000000)}',
    '${"x"|center(1000000000)}',
])
def test_bulk_allocation_is_clamped(tpl: str) -> None:
    """按参数批量分配的函数/过滤器必须**钳上界**（第 13 轮审计 P1-5）。

    ⚠️ 这些成本在**一次调用内部**（协作式预算查不到）：`faker.pylist(1e7)` 47 s/801 MB、
    `faker.paragraphs(1e7)` >90 s、`random_str(1e8)` 14.5 s/894 MB、
    `"x"|center(1e9)` >1.6 GB。口径与已有的 `faker.text()`/`binary()` 一致：**钳制**。
    """
    import time

    from app.template.context import build_default_context
    from app.template.engine import render_text

    t0 = time.perf_counter()
    render_text(tpl, build_default_context())
    assert time.perf_counter() - t0 < 2.0, f"{tpl} 没有被钳制（耗时过长）"


@pytest.mark.parametrize("expr,expect", [
    ("2**10", 1024), ("10**3", 1000), ("(-2)**3", -8),
    ('"a"*3', "aaa"), ('"-"*5', "-----"),
    ("1**999999999", 1),            # 底数是 1 → 无害
    ("0.5**999999999", 0.0),        # 浮点溢出与指数无关 → 很快
    ("10**-999999999", 0.0),        # 负指数 → 0
])
def test_harmless_powers_still_work(expr: str, expect) -> None:
    """反方向：无害的幂运算不许被误伤（第 12 轮自查抓到三处误伤）。"""
    from app.template.context import build_default_context
    from app.template.sandbox import eval_expression

    assert eval_expression(expr, build_default_context()) == expect


@pytest.mark.parametrize(
    "expr, expect",
    [
        ("10001 * 2", 20002),
        ("2 * 10001", 20002),
        ("10000 * 100000", 1000000000),
        ("100000 * 1", 100000),
        ("1000000 * 2 / 2", 1000000),
        ("1.5 * 1000000", 1500000.0),
    ],
)
def test_numeric_multiplication_is_not_a_repeat_bomb(expr: str, expect) -> None:
    """数值乘法不是"重复未知序列"：两侧都是数字字面量时结果规模完全可知。

    回归（第 14 轮引入）：`_repeat_reason_loose` 把"未知一侧 × 大整数"一律
    按"长度未知的序列"拒，没区分那一侧是**数字**还是**序列** ——
    于是 `10001 * 2` 这种纯数字乘法也被拒（实测 da2f8f1 放行 / 7341757 拒绝）。
    数字乘法不分配序列内存，不存在规模问题。
    """
    from app.template.sandbox import eval_expression

    assert eval_expression(expr, build_default_context()) == expect


def test_bomb_message_does_not_mislabel_a_repeat_as_a_power() -> None:
    """炸弹文案不许把"重复"说成"幂运算"。

    回归（第 14 轮引入）：`eval_expression` 把**所有**炸弹理由都冠以
    "表达式里的**幂运算**被拒绝：" —— 包括列表/字符串重复、格式串宽度。
    模板里根本没有 `**`，AI 修复循环会照着去改一个不存在的东西（实测文案：
    "表达式里的幂运算被拒绝：把一个长度未知的序列重复 100000 次"）。
    """
    from app.template.errors import TemplateRenderError
    from app.template.sandbox import eval_expression

    with pytest.raises(TemplateRenderError) as ei:
        eval_expression("[0]*100000000", build_default_context())

    msg = str(ei.value)
    assert "幂运算" not in msg, f"文案把重复误标成幂运算：{msg}"
    assert "重复" in msg, f"文案丢掉了真实病因：{msg}"


@pytest.mark.parametrize(
    "expr",
    [
        "'a' * (2 * 50000000)",
        "[0] * (2 * 5000000)",
        "'a' * (100000 * 100000)",
        "request.json.s * (2 * 50000000)",
        "('a' * 1000) * (2 * 5000000)",
    ],
)
def test_sequence_times_numeric_product_is_still_rejected(expr: str) -> None:
    """序列 × **数字表达式**仍须被拒：内层纯数字不是外层的免罪符。

    回归（第 15 轮我自己引入，被对抗验证实测推翻）：`_repeat_reason_loose` 里
    `if _fold(seq_node) is not None: continue` 修掉了"内层纯数字乘法被误杀"，
    但同时删掉了旧版**偶然**兜住这一族的唯一路径 —— 旧版靠 `ast.walk` 访问内层
    `2 * 50000000` 并把它误判成"未知序列"拒掉，外层才跟着被拒。

    实测（`render_text`，真实渲染路径）：
      `${[0] * (2 * 5000000)}` 旧 = 0.000s/48MB 拒绝 → 新 = 23.7s/3531MB 才被
      输出上限拦下 —— **成本已经付完**（GIL 全程占用，正是这道闸存在的理由）。
    根因：`_fold` 对 `Mult` 套用了 `_FOLD_MAX_ABS`（因子 ≤ 10000 才折），
    于是 `2 * 50000000` 折不出来 → `_seq_kind_and_len` 看不见外层规模。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, f"{expr} 应当被拒（序列 × 数字表达式仍是炸弹）"


@pytest.mark.parametrize(
    "expr, expect",
    [
        ("'a' * (20000 * 2)", "a" * 40000),      # 40000 < 上限 1e7 → 本就该放行
        ("100000 * 100000 * 100000", 10**15),    # 纯数字链式，结果 O(1)
        ("True * 100000", 100000),               # bool 也是数字
    ],
)
def test_numeric_product_forms_are_not_rejected(expr: str, expect) -> None:
    """反方向：把"序列 × 数字表达式"收回来时，不许把这些一并误杀。

    - `'a' * (20000 * 2)` = 40000 字符，远在上限内（对抗验证也确认这条是"修对了"）；
    - 链式纯数字与 bool 乘法结果是数字，规模 O(1)。
    """
    from app.template.sandbox import eval_expression

    assert eval_expression(expr, build_default_context()) == expect


@pytest.mark.parametrize(
    "expr",
    [
        "'a' * (1000000 * 1000001)",      # 1.000001e12，恰在 _FOLD_MAX_RESULT 之上
        "'a' * (2000000 * 2000000)",      # 4e12
        "[0] * (2000000 * 2000000)",
        "'a' * (1000000 * 1000000 * 2)",
    ],
)
def test_sequence_times_huge_numeric_product_is_rejected(expr: str) -> None:
    """乘积**超过** `_FOLD_MAX_RESULT` 时也必须拒 —— 不许出现"悬崖"。

    回归（第 15 轮第二轮对抗验证实测）：`_fold` 把"折不动"和"太大"**都**返回
    `None`，而 `_repeat_reason_loose` 对 `None` 是 `continue`（放行）。于是
    `'a' * (1000000*1000000)`（= 1e12，折得出）被拒，而
    `'a' * (1000000*1000001)`（= 1.000001e12，折不出）**放行** ——
    0.13s 内分配 >1GB。pre 版本两者都拒，是我上一轮引入的悬崖。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, f"{expr} 应当被拒（乘积超界也是确凿的大数）"


@pytest.mark.parametrize(
    "expr",
    [
        "[0] * (True * 100000)",
        "[0] * (True * 1000000)",
        "[0] * (True * 10**9)",
        "'a' * (True * 10**9)",
        "(True * 100000) * [0]",
    ],
)
def test_bool_times_big_inside_a_sequence_repeat_is_rejected(expr: str) -> None:
    """`SEQ * (True * N)` 必须拒。

    回归（第 15 轮我自己引入，第二轮对抗验证实测）：我给 `_repeat_reason_loose`
    加的"bool 常量 → continue"让内层 `True * N` 通过，而外层 `SEQ * (True*N)`
    因为 `_fold` 排除 bool 而折不出 → 整条放行。实测 `[0] * (True * 10**9)`
    ≈ 1TB 生成源码。pre 与 a35e6e2 都拒绝，只有我这一版放行 —— 净负。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, f"{expr} 应当被拒"


def test_true_times_small_is_still_allowed() -> None:
    """反方向：`True * 100000` 是数字乘法，不该被拒（这是 bool 那条改动的**本意**）。"""
    from app.template.sandbox import eval_expression

    assert eval_expression("True * 100000", build_default_context()) == 100000


@pytest.mark.parametrize(
    "expr",
    [
        "'a' * (2000000000 // 2)",         # FloorDiv：`_fold` 没有这个分支
        "'a' * (2 * (1000000000 // 1))",
        "'a' * (2000000000 % 3000000000)",
    ],
)
def test_sequence_times_floor_div_and_mod_is_rejected(expr: str) -> None:
    """`//` 与 `%` 同样要折叠 —— `_fold` 原先只认 `** + - * /`。

    存量盲区（第二轮对抗验证实测：pre/old/new 三棵树**全部放行** >900MB），
    与本次改动无关，但同属"闸看不见的算术"。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, f"{expr} 应当被拒"


@pytest.mark.parametrize(
    "expr",
    [
        "'a' * (1 << 30)",
        "'a' * (1 << 40)",
        "[0] * (1 << 30)",
        "'a' * (1 << 10**9)",
        "'a' * (100 << 30)",
    ],
)
def test_sequence_times_shift_is_rejected(expr: str) -> None:
    """`<<` 闸必须看得见 —— **防御性**，当前不可达。

    ⚠️ 实测：Jinja 不支持 `<<`，`'a' * (1 << 30)` 在引擎里是**语法错误**，
    到不了闸（见 `test_bitwise_ops_are_not_reachable_jinja_syntax`）。
    这条钉的是"闸不瞎"这个性质本身：若 Jinja 将来支持位运算，
    `_fold` 必须已经认得它，而不是静默放行。判据的**输入**应当是"作者写的原文"
    而不是"当前引擎恰好支持的子集"。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, f"{expr} 应当被拒"


def test_fold_does_not_evaluate_a_huge_shift() -> None:
    """`_fold` 不许**真的**去算 `1 << 10**9` —— 那会把闸自己变成炸弹。

    修 `<<` 盲区时最容易踩的坑：直接 `a << b` 就分配 1e9 bit。必须先卡移位量。
    """
    import ast
    import time

    from app.template.sandbox import _TOO_BIG, _fold

    node = ast.parse("1 << 10**9", mode="eval").body
    t0 = time.time()
    r = _fold(node)
    dt = time.time() - t0
    assert dt < 0.5, f"`_fold` 花 {dt:.2f}s 去算移位，它自己成了炸弹"
    assert r is _TOO_BIG


@pytest.mark.parametrize("expr", ["1 << 3", "256 >> 4", "6 | 1", "6 & 3", "6 ^ 3"])
def test_bitwise_ops_are_not_reachable_jinja_syntax(expr: str) -> None:
    """钉住"补位运算分支"的**真实边界**：Jinja **不支持**位运算。

    实测 `eval_expression`：`1 << 3` → `unexpected '<'`、`6 | 1` → `expected token
    'name', got 'integer'`、`6 & 3` → `unexpected char '&'`。也就是说
    `'a' * (1 << 30)` 这类**到不了闸** —— 引擎在编译期就报语法错。
    所以 `_fold` 里那几个 `LShift` / `RShift` / `BitOr` / `BitAnd` / `BitXor`
    分支是**防御性**的（防 Jinja 将来支持、或 `_fold` 被别的入口复用），
    不是当前可达的修复。这条测试防止后人把它们当成活的判据去推理。

    对照：`//` 与 `%` **是**可达的（实测 `2000000000 // 2` → 1000000000），
    所以那两个分支是真修复。
    """
    from app.template.errors import TemplateRenderError
    from app.template.sandbox import eval_expression

    with pytest.raises(TemplateRenderError) as ei:
        eval_expression(expr, build_default_context())
    assert "语法错误" in str(ei.value), f"{expr} 应当是 Jinja 语法错误，实际：{ei.value}"


@pytest.mark.parametrize(
    "expr",
    [
        "'a' * ((1000000*1000001) // 1)",
        "[0] * ((1000000*1000001) // 1)",
        "'a' * ((1000000*1000001) - 0)",
        "'a' * ((1000000*1000001) % 10**15)",
        "request.json.s * ((1000000*1000001) // 1)",
        "request.json.big ** ((1000000*1000001) // 1)",
    ],
)
def test_too_big_is_not_downgraded_by_absorbing_ops(expr: str) -> None:
    """`_TOO_BIG` 不许被 `- / // %` 降级成 `None` —— `None` 在所有调用点都等于**放行**。

    回归（第 15 轮我自己引入，第三轮对抗验证实测）：`_fold` 里
    `if a is _TOO_BIG or b is _TOO_BIG:` 只让 `* + **` 传播哨兵，其余
    `return None`（理由是"这些算子会让结果变小"）。但 `None` 不是"变小"，
    是"**闸瞎了**" —— 于是 `'a' * ((1000000*1000001) // 1)` 放行，
    实测 1.000001e12 字符（1 TB，20s 未完成）。
    语义等价的两种写法判定相反：`'a' * 10000010` 拒 /
    `'a' * ((1000000*1000001) // 100000)` 放行（同一串 10,000,010 字符）。
    """
    from app.template.sandbox import _pow_bomb_reason

    assert _pow_bomb_reason(expr) is not None, f"{expr} 应当被拒"


@pytest.mark.parametrize(
    "expr",
    [
        "10 ** (10**10000)",
        "10 ** 10**10000",
        "request.json.s * 10**10000",
        "'a' * (10**10000)",
        "10**10000 * 10**10000",
    ],
)
def test_big_int_never_breaks_the_gate_itself(expr: str) -> None:
    """闸**自己**不许抛异常：大整数插值进文案会撞 CPython 的 4300 位 int→str 上限。

    存量 P0（第三轮对抗验证实测：8355 条组合里 265 条抛 `ValueError`）：
    `_pow_reason` 的 `f"约 {bits // 3} 位数字"` 与 `_repeat_reason_loose` 的
    `f"重复 {n} 次"` 都直接插值。`10 ** (10**10000)` 的 `bits` 是 10001 位整数 →
    `str()` 抛 `ValueError: Exceeds the limit (4300 digits)…`，而
    `_pow_bomb_reason` 的调用在 `eval_expression` 的 `try` **之外**、
    `render_body_with_fallback` 只 catch `TemplateRenderError` → **裸 500**。
    """
    from app.template.sandbox import _pow_bomb_reason

    r = _pow_bomb_reason(expr)  # 不许抛
    assert r is None or (isinstance(r.zh, str) and isinstance(r.en, str)), f"{expr} 返回了 {type(r)}"
    if r is not None:
        # 双语原因必须都短：长了说明把原始大整数插进了文案
        for msg in (r.zh, r.en):
            assert len(msg) < 500, f"文案过长，可能插了原始大整数：{msg[:120]}"


def test_known_cost_fail_closed_may_over_reject_a_weird_form() -> None:
    """**已知代价**：fail-closed 传播会误拒"超界中间值再除回来"的构造。

    `'a' * ((1000000*1000001) // 1000000)` 真值是 1000001 字符（1MB，合法），
    但 `_fold` 在 `1000000*1000001` 处就返回 `_TOO_BIG`，`//` 传播它 →
    闸按最坏情况拒。

    这**不是 bug**，是刻意选的取舍：`None`（放行）与 `_TOO_BIG`（拒）之间没有
    第三种表达，而"包一层 `//` 就能把闸关掉"的代价是 1 TB 分配
    （见 `test_too_big_is_not_downgraded_by_absorbing_ops`）。
    闸的立场：宁可拒一个怪写法，不可放一个 1 TB。

    ⚠️ 若后人想"修好"这条，等于重新打开那个 1 TB 的洞 —— 要改就得先给
    `_fold` 一个能表达"上界"的返回值（而不是 `None` / `_TOO_BIG` 二值），
    那是另一件事。
    """
    from app.template.sandbox import _pow_bomb_reason

    # 已知会拒（代价）
    assert _pow_bomb_reason("'a' * ((1000000*1000001) // 1000000)") is not None
    # 真实业务写法不受影响 —— 这才是这条取舍能不能接受的关键
    for ok in ["'a' * 1000001", "'a' * (10**6)", "'a' * (1000*1000)",
               "'a' * (20000*2)", "request.json.amount * 100",
               "request.json.total * 1.13"]:
        assert _pow_bomb_reason(ok) is None, f"{ok} 被误杀了"


@pytest.mark.parametrize(
    "expr",
    [
        "'x'.center(1000000)",
        "'x'.ljust(1000000)",
        "'x'.rjust(1000000)",
        "'x'.zfill(1000000)",
    ],
)
def test_str_width_methods_are_actually_capped(expr: str) -> None:
    """宽度方法必须真被钳到 10000 —— 否则免认证端点单请求 1 GB。

    存量 P0（第 14 轮声称已修，实际是 no-op；第 15 轮第三轮对抗验证报告，
    我实测确认）：`_bounded_str_method` 的签名 `_limited(value, *args)` 把
    **绑定方法**（`obj.center`，接收者已绑定）的**第一个实参**当成了 `value`，
    于是 `args` 恒为空、`if args:` 永假 → **一次都没钳**。
    实测 `'x'.center(1000000000)` → 10 亿字符 / **1001 MB**（免认证端点，
    且 `_MAX_OUTPUT_CHARS` 是求值**之后**才检查的，内存早已付掉）。
    """
    from app.template.sandbox import eval_expression

    r = eval_expression(expr, build_default_context())
    assert len(r) <= 10000, f"{expr} 产出 {len(r)} 字符，未被钳到 10000"


@pytest.mark.parametrize(
    "expr, expect_len",
    [
        ("'x'.center(5)", 5),
        ("'x'.ljust(3)", 3),
        ("'x'.rjust(3)", 3),
        ("'ab'.center(6, '*')", 6),
        ("'x'.expandtabs(4)", 1),
    ],
)
def test_normal_width_calls_still_work(expr: str, expect_len: int) -> None:
    """反方向：正常宽度（及不传宽度）不许被误伤。"""
    from app.template.sandbox import eval_expression

    r = eval_expression(expr, build_default_context())
    assert len(r) == expect_len, f"{expr} 得到 {r!r}"
