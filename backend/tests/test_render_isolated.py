"""进程隔离渲染的守卫（2026-10-17 第 14 轮审计的架构结论）。

⚠️ 为什么必须用**进程**：静态闸（AST 估算结果规模）连续三轮每轮都被审计抓出 2–5 条 P0，
而且有**关不掉的残留**（`"x" * request.json.n` 这类变量参数）。唯一能中断"GIL 内 C 调用"
的是 `kill` 一个进程。这组守卫钉三件事：

1. 正常渲染照常；
2. 闸拦不住的炸弹**到点被 kill**（不是无限排队）；
3. 被 kill 之后 worker 自动重建、还能继续干活。
"""

from __future__ import annotations

import json
import time

import pytest

from app.services import render_isolated as ri
from app.template.errors import TemplateRenderError


def _ctx(**body) -> dict:
    return {
        "method": "GET", "path": "/x", "headers": {}, "query": {},
        "body": json.dumps(body or {"n": 5}), "path_params": {},
        "client_ip": "1.2.3.4", "vars": {}, "faker_locale": None,
    }


def test_normal_render_works() -> None:
    out = ri.render_isolated(
        {"template": '{"a": "${request.json.n}"}', "is_json_mode": True, "ctx": _ctx()}
    )
    assert json.loads(out) == {"a": 5}


def test_render_error_comes_back_structured() -> None:
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated(
            {"template": '{"a": "${nope_var}"}', "is_json_mode": True, "ctx": _ctx()}
        )
    assert ei.value.code == "undefined_variable"


def test_ungated_bomb_is_killed_and_worker_recovers(monkeypatch) -> None:
    """**闸拦不住**的那一类必须被硬 kill，而且 kill 之后还能继续渲染。

    ⚠️ 把超时**只在这一个用例里**压到 1 s（monkeypatch 模块常量），这样既走真实的
    kill 路径、又不用等满 10 s。
    """
    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 1.0)
    # `request.json.a ** request.json.b`：闸的 `_pow_reason` 对"变量底数 × 变量指数"
    # 判不出来（`_fold` 两边都是 None）→ 只能靠进程级硬界兜。
    bomb_ctx = _ctx(a=10**400, b=10**6)
    t0 = time.perf_counter()
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated(
            {
                "template": '{"a": "${request.json.a ** request.json.b}"}',
                "is_json_mode": True,
                "ctx": bomb_ctx,
            }
        )
    assert ei.value.code == "render_timeout"
    assert time.perf_counter() - t0 < 8.0
    # worker 已重建 → 还能继续干活
    out = ri.render_isolated(
        {"template": '{"a": "${1+1}"}', "is_json_mode": True, "ctx": _ctx()}
    )
    assert json.loads(out) == {"a": 2}


def test_shutdown_is_idempotent() -> None:
    ri.shutdown()
    ri.shutdown()


#: 真跑链的 ctx **原料**（`mock.py` 的 `_ctx_payload` 就是这一组）。
_CTX_PAYLOAD = {
    "method": "POST",
    "path": "/api/items/42",
    "headers": {"X-Tag": "vip", "Content-Type": "application/json"},
    "query": {"x": "1", "multi": ["a", "b"], "flag": "true"},
    "body": json.dumps({"n": 7, "s": "hi", "nested": {"k": [1, 2]}, "items": 9}),
    "path_params": {"id": "42"},
    "client_ip": "10.1.2.3",
    "vars": {"interface": {"tok": "ITOK"}, "global": {"base": "https://x"}},
    "faker_locale": "en_US",
}

_EQUIV_CASES = [
    ('{"m": "${request.method}"}', True),
    ('{"p": "${request.path}"}', True),
    ("{\"h\": \"${request.headers['X-Tag']}\"}", True),
    ('{"q": "${request.query.x}"}', True),
    ('{"qm": "${request.query.multi}"}', True),
    ('{"b": "${request.json.n}"}', True),
    ('{"bs": "${request.json.s}"}', True),
    ('{"bn": "${request.json.nested.k[1]}"}', True),
    ('{"items": "${request.json.items}"}', True),
    ('{"path": "${path.id}"}', True),
    ('{"pp": "${path_params.id}"}', True),
    ('{"ip": "${request.client_ip}"}', True),
    ('{"vi": "${vars.interface.tok}"}', True),
    ('{"vg": "${vars.global.base}"}', True),
    ("""{"if": {"$if": "request.query.x == '1'", "yes": 1}}""", True),
    ('{"r": ["${repeat(3)}", {"i": "${index}"}]}', True),
    ('{"fk": "${faker.name() != \'\'}"}', True),
    ('{"t": "文本 ${request.json.s}"}', False),
    # ⚠️ 非 JSON 但可 pickle 的值（SQL 捕获的 DATETIME / 数值）也要一致
    ('{"dt": "${vars.interface.dt}"}', True),
    ('{"dec": "${vars.interface.dec}"}', True),
    ('{"nil": "${vars.interface.nil}"}', True),
]


@pytest.mark.parametrize("tpl,is_json", _EQUIV_CASES)
def test_isolated_ctx_is_equivalent_to_in_process(tpl: str, is_json: bool) -> None:
    """**必验 1**：子进程重建的 ctx 必须与 `build_default_context` **逐字段等价**。

    ⚠️ 这是进程隔离引入的最大风险（并行会话在心跳里点名要求验证）：真跑链改成
    "父进程备原料 → 子进程重建 ctx"，而 AI 自验证（预览）仍是进程内 —— 一旦重建出来的
    ctx 与 `build_default_context` 不等价，"预览通过"就不能信（前几轮反复踩的
    "预览绿、真跑错"）。

    本守卫用**同一份 payload** 两条路径各渲染一遍，输出必须逐字相同（错误码也要相同）。
    faker / random 类只取**确定性的比较结果**（如 `faker.name() != ''`）避免随机值。
    """
    import datetime
    import decimal

    from app.routers.mock import render_body_with_fallback
    from app.template.context import build_default_context

    payload = dict(_CTX_PAYLOAD)
    payload["vars"] = {
        "interface": {
            "tok": "ITOK",
            "dt": datetime.datetime(2026, 10, 17, 3, 14, 15),
            "dec": decimal.Decimal("12.34"),
            "nil": None,
        },
        "global": {"base": "https://x"},
    }

    try:
        in_process = render_body_with_fallback(
            tpl, build_default_context(**payload), is_json_mode=is_json
        )
        err_in = None
    except TemplateRenderError as e:
        in_process, err_in = None, e.code
    try:
        isolated = ri.render_isolated(
            {"template": tpl, "is_json_mode": is_json, "ctx": payload}
        )
        err_iso = None
    except TemplateRenderError as e:
        isolated, err_iso = None, e.code

    assert (err_in, in_process) == (err_iso, isolated), (
        f"子进程 ctx 与 in-process 不等价：\n"
        f"  in-process: {err_in} {in_process!r}\n"
        f"  isolated:   {err_iso} {isolated!r}"
    )


def test_unpicklable_payload_is_a_structured_error() -> None:
    """payload 不可序列化时必须是**结构化错误**，不能抛裸 `PicklingError`/`TypeError`。

    ⚠️ `conn.send` 用的是 pickle：`vars` 里若混进不可 pickle 的值（Lock / lambda /
    连接对象…）会抛裸异常 → 逃出 `mock_entry` 的 `except TemplateRenderError` →
    裸 500 且不写调用日志。实际难触发（`vars` 来自数据库、都是普通值），但同一类洞要收口。
    """
    import threading

    ctx = _ctx()
    ctx["vars"] = {"interface": {"bad": threading.Lock()}, "global": {}}
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": '{"a": 1}', "is_json_mode": True, "ctx": ctx})
    assert ei.value.code == "render_worker_error"
    # worker 没被这次失败带走
    out = ri.render_isolated(
        {"template": '{"a": "${1+1}"}', "is_json_mode": True, "ctx": _ctx()}
    )
    assert json.loads(out) == {"a": 2}


def test_ctx_payload_keys_match_build_default_context_kwargs() -> None:
    """**父进程备的原料**必须与 `build_default_context` 的入参**同名同数**。

    ⚠️ 这是 `test_isolated_ctx_is_equivalent_to_in_process` 的盲区（第 15 轮实测）：
    那条守卫用**测试自己构造的 payload**，不走 `mock.py` 的 `_ctx_payload` ——
    所以"父进程漏传一个字段"它抓不到。实测把 `_ctx_payload` 里的
    `client_ip=_client_ip(request)` 删掉后，那条守卫 **21 条全绿**，
    而真实渲染 `${request.client_ip}` 从 `"1.2.3.4"` 变成 `null`
    （真跑错、预览对 —— 正是前几轮反复踩的"预览绿、真跑错"）。

    本守卫直接读源码比对两侧的 keyword 集合，不依赖运行时构造。
    """
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app/routers/mock.py").read_text("utf-8")
    tree = ast.parse(src)

    # 1) 找 `_ctx_payload = dict(...)`，取其 keyword 名
    payload_keys = None
    payload_end = -1
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "_ctx_payload" for t in node.targets):
            continue
        call = node.value
        assert isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "dict", (
            "_ctx_payload 必须写成 dict(**kwargs) 形式，本守卫才能静态比对"
        )
        payload_keys = {kw.arg for kw in call.keywords}
        payload_end = node.end_lineno
        break

    assert payload_keys is not None, "没找到 `_ctx_payload = dict(...)` —— 渲染原料的构造点被改名/搬走了？"

    # 2) 找紧随其后的 `build_default_context(...)`
    ctx_call = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (isinstance(node.func, ast.Name) and node.func.id == "build_default_context"):
            continue
        if node.lineno <= payload_end:
            continue
        ctx_call = node
        break

    assert ctx_call is not None, "没找到 `_ctx_payload` 之后的 `build_default_context(...)` 调用"

    # ⚠️ **父进程 ctx 必须由 `_ctx_payload` 派生**（2026-10-17 跨会话复核后改的）：
    # 如果写成 `build_default_context(**_ctx_payload)`，两者**物理上不可能分叉** ——
    # 比"两份手抄再比对"更强。手写 kwarg 的旧形态直接判红（防有人改回去）。
    single_source = (
        len(ctx_call.keywords) == 1
        and ctx_call.keywords[0].arg is None
        and isinstance(ctx_call.keywords[0].value, ast.Name)
        and ctx_call.keywords[0].value.id == "_ctx_payload"
        and not ctx_call.args
    )
    assert single_source, (
        "`build_default_context` 必须写成 `build_default_context(**_ctx_payload)` —— "
        "两份手抄会在删字段时静默分叉（真跑与预览各拿一份，正是\"预览绿、真跑错\"）"
    )

    # ⚠️ 单一真源只保证"两处一致"，**不保证"没漏字段"**（跨会话复核实测：把
    # `client_ip` 从 `_ctx_payload` 里删掉，单一真源形态下两处仍然一致、但真实渲染
    # `${request.client_ip}` 变成 null）。所以这里再对 **`build_default_context` 的签名**
    # 比对 —— 契约而非副本，ctx 以后加参数也会被这条抓住。
    import inspect

    from app.template.context import build_default_context

    expected = {
        p.name
        for p in inspect.signature(build_default_context).parameters.values()
        if p.kind is inspect.Parameter.KEYWORD_ONLY
    }
    assert payload_keys == expected, (
        "渲染原料与 `build_default_context` 的签名不一致（真跑会少字段）：\n"
        f"  只在 _ctx_payload 里: {sorted(payload_keys - expected)}\n"
        f"  只在签名里: {sorted(expected - payload_keys)}"
    )
