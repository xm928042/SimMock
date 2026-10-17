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


# ---------------------------------------------------------------------------
# 第 15 轮审计：池的生命周期 / IPC 异常 / 关闭顺序
# ---------------------------------------------------------------------------


class _FakeProc:
    def __init__(self, log: list) -> None:
        self._log = log
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def kill(self) -> None:
        self._log.append("kill")
        self._alive = False

    def join(self, timeout=None) -> None:  # noqa: ANN001
        self._log.append("join")


class _FakeConn:
    def __init__(self, log: list, *, recv_exc=None, poll=True, send_exc=None) -> None:
        self._log = log
        self._recv_exc = recv_exc
        self._poll = poll
        self._send_exc = send_exc

    def send(self, payload) -> None:  # noqa: ANN001
        if self._send_exc is not None:
            raise self._send_exc

    def poll(self, timeout=None) -> bool:  # noqa: ANN001
        return self._poll

    def recv(self):
        if self._recv_exc is not None:
            raise self._recv_exc
        return ("ok", "{}")

    def close(self) -> None:
        self._log.append("close")


class _FakeWorker:
    """最小 worker 替身：只实现 `render_isolated` 用到的那几个方法。"""

    def __init__(self, *, alive=True, recv_exc=None, poll=True,
                 send_exc=None, restart_exc=None) -> None:
        self.log: list = []
        self.broken = False
        self._alive = alive
        self._restart_exc = restart_exc
        self.restarts = 0
        self.closed = 0
        self.proc = _FakeProc(self.log)
        self.conn = _FakeConn(self.log, recv_exc=recv_exc, poll=poll, send_exc=send_exc)

    def alive(self) -> bool:
        return self._alive

    def restart(self) -> None:
        if self._restart_exc is not None:
            raise self._restart_exc
        self.restarts += 1
        self._alive = True

    def close(self) -> None:
        self.closed += 1
        self.proc = None
        self.conn = None


def _pool_with(monkeypatch, worker) -> "queue.Queue":  # noqa: F821
    import queue as _queue

    q: _queue.Queue = _queue.Queue()
    q.put(worker)
    monkeypatch.setattr(ri, "_ensure_pool", lambda: q)
    # ⚠️ 假池必须**同时**是 `_free`：生产里 `_ensure_pool()` 返回的就是 `_free`，
    # `render_isolated` 的 finally 会据此判断"池是否被替换过"。只 patch `_ensure_pool`
    # 会让假 worker 被当成"来自已废弃的池"而改投到真实池里（第 18 轮审计后的回归）。
    monkeypatch.setattr(ri, "_free", q)
    # 前面的 `test_shutdown_*` 会把标志置 True；这里显式复位（monkeypatch 会还原）。
    monkeypatch.setattr(ri, "_shutting_down", False)
    return q


def test_spawn_failure_is_structured_and_pool_is_not_left_empty(monkeypatch) -> None:
    """spawn 同步失败 → 结构化错误，且 `_free` 保持 None（下次能重试）。

    ⚠️ 原来先 `_free = Queue()` 再建 worker：第一个 spawn 抛错后留下**空队列**，
    后续 `pool.get()` 永久阻塞，进程退出也挂死（第 15 轮审计 P1-2）。
    """
    ri.shutdown()
    try:
        class _Boom:
            def __init__(self) -> None:
                raise OSError(11, "Resource temporarily unavailable")

        with monkeypatch.context() as m:
            m.setattr(ri, "_Worker", _Boom)
            with pytest.raises(TemplateRenderError) as ei:
                ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
            assert ei.value.code == "render_worker_error"
            assert "无法启动渲染子进程" in str(ei.value)
            assert ri._free is None, "失败后不许留下空队列"
        # 资源恢复后，下一次调用能正常建池
        out = ri.render_isolated(
            {"template": '{"a": "${1+1}"}', "is_json_mode": True, "ctx": _ctx()}
        )
        assert json.loads(out) == {"a": 2}
    finally:
        ri.shutdown()


def test_truncated_pickle_frame_is_a_structured_error(monkeypatch) -> None:
    """子进程在 send 中途被 OOM 带走 → `UnpicklingError` 必须被收口。

    第 15 轮审计 P1-3：原来只捕 EOFError/OSError/BrokenPipeError，截断的 pickle 帧
    会逃出 `mock_entry` → 裸 500、不写调用日志、worker 还原样回池。
    """
    import pickle

    w = _FakeWorker(recv_exc=pickle.UnpicklingError("invalid load key"))
    _pool_with(monkeypatch, w)
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
    assert ei.value.code == "render_worker_error"
    assert w.restarts == 1, "坏掉的 worker 必须重建"
    assert not w.broken


def test_restart_failure_drops_the_worker(monkeypatch) -> None:
    """重建失败 → 结构化错误，**坏 worker 不许放回池**（第 15 轮审计 P2-4）。"""
    w = _FakeWorker(alive=False, restart_exc=OSError(12, "Cannot allocate memory"))

    class _NoSpawn:
        def __init__(self) -> None:
            raise OSError(12, "Cannot allocate memory")

    monkeypatch.setattr(ri, "_Worker", _NoSpawn)
    q = _pool_with(monkeypatch, w)
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
    assert ei.value.code == "render_worker_error"
    assert w.broken is True
    assert w.closed == 1, "坏 worker 必须被关闭"
    assert q.empty(), "坏 worker 不许回池"


def test_close_kills_the_process_before_closing_the_pipe() -> None:
    """`close()` 必须**先 kill 再关 conn**（第 15 轮审计 P2-5）。

    反过来的话，另一个线程阻塞在 `conn.poll()`，关 fd 不会唤醒它 → 等满硬超时，
    随后还会在 shutdown 之后重建出一个孤儿进程。
    """
    w = object.__new__(ri._Worker)
    w.broken = False
    w.proc = _FakeProc([])
    w.conn = _FakeConn([])
    w.proc._log = w.conn._log = log = []
    w.close()
    assert log == ["kill", "join", "close"], log


def test_restart_is_suppressed_while_shutting_down(monkeypatch) -> None:
    """关闭中不许重建（否则留下孤儿进程）。"""
    w = _FakeWorker(alive=False)
    _pool_with(monkeypatch, w)
    monkeypatch.setattr(ri, "_shutting_down", True)
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
    assert ei.value.code == "render_worker_error"
    assert w.restarts == 0, "关闭中重建了子进程"
    assert w.broken is True


def test_deeply_nested_payload_has_a_clear_message() -> None:
    """超过 pickle 递归上限 → 文案说"嵌套过深"，不说"不可序列化"（P3-8）。"""
    deep: dict = {}
    cur = deep
    for _ in range(6000):
        cur["x"] = {}
        cur = cur["x"]
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated(
            {
                "template": "${1+1}",
                "is_json_mode": False,
                "ctx": {**_ctx(), "vars": {"interface": {"deep": deep}}},
            }
        )
    assert ei.value.code == "render_worker_error"
    assert "嵌套过深" in str(ei.value)


@pytest.mark.asyncio
async def test_queue_wait_is_bounded_and_fails_fast(monkeypatch) -> None:
    """排队超过上限 → 立刻 `render_busy`，不许"假装在渲染"到 15s。

    第 15 轮审计 P2-6：外层 15s 从**提交**计时、内层 10s 从**开始渲染**计时，
    排队 6s + 渲染 10s = 16s > 15s —— 客户端先拿 500，线程却还要再跑 10s。
    """
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from app.services import render_pool as rp

    ex = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(rp, "_RENDER_EXECUTOR", ex)
    monkeypatch.setattr(rp, "RENDER_QUEUE_TIMEOUT_S", 0.2)
    release = threading.Event()
    loop = asyncio.get_running_loop()
    blocker = loop.run_in_executor(ex, release.wait)      # 占满唯一的线程
    try:
        t0 = time.perf_counter()
        with pytest.raises(TemplateRenderError) as ei:
            await rp.run_render(lambda: "x")
        assert ei.value.code == "render_busy"
        assert time.perf_counter() - t0 < 2.0, "没有快速失败"
    finally:
        release.set()
        await blocker
        ex.shutdown()


def test_output_too_large_recycles_the_worker(monkeypatch) -> None:
    """输出超限（分配之后才检查）要回收子进程 —— 它的 RSS 不会归还。

    第 15 轮审计 P2-7 实测：炸弹之后子进程 879 MB 常驻，后续请求继续用这个"胖"进程。
    """
    w = _FakeWorker()
    w.conn._recv_exc = None
    w.conn.recv = lambda: ("err", "output_too_large", "渲染输出超过上限", None)
    _pool_with(monkeypatch, w)
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
    assert ei.value.code == "output_too_large"
    assert w.restarts == 1, "输出超限后没有回收子进程"


def test_lint_runs_in_the_subprocess_and_returns_str_or_none() -> None:
    """`op="lint"`：合法模板 → None，非法 → 错误文案（plumbing）。"""
    assert ri.lint_isolated('{"a": "${1+1}"}', "json") is None
    # 用**静态可判**的错误（未定义变量是运行期的，lint 不该报）
    msg = ri.lint_isolated('{"$iff": 1}', "json")
    assert isinstance(msg, str) and msg
    # `mode` 会改变结果：值位置裸表达式只有 json 模式才判得出
    assert ri.lint_isolated("${1+1}", "json")
    assert ri.lint_isolated("${1+1}", "text") is None


def test_lint_bomb_is_killed(monkeypatch) -> None:
    """Jinja 的**编译期常量折叠会真的执行表达式** → lint 也必须有进程硬界。

    第 15 轮审计 + 并行会话实测：`${'a' * (10**8 if true else 1)}` 在 lint 里
    峰值 457 MB；`to_thread` 只能保住事件循环、杀不掉线程，只有进程能 kill。
    """
    # 0.3s：炸弹本身约 0.9s（预热后）；留足区分度，也不让测试变慢
    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 0.3)
    t0 = time.perf_counter()
    with pytest.raises(TemplateRenderError) as ei:
        ri.lint_isolated('{"a": "${\'a\' * (10**8 if true else 1)}"}', "json")
    assert ei.value.code == "render_timeout"
    assert time.perf_counter() - t0 < 6.0
    # worker 已重建 → 正常 lint 照旧
    assert ri.lint_isolated('{"a": "${1+1}"}', "json") is None


def test_worker_startup_failure_is_reported_as_environment_issue(monkeypatch) -> None:
    """子进程**启动失败**必须报"部署/启动环境"，不能伪装成"内存不足"。

    ⚠️ 第 17 轮审计 P2-3：ready 握手会消费子进程的 `startup` 帧，所以真正会走到
    用户的路径是 `_ensure_pool` → `_WorkerStartupError` → `render_isolated` 的
    `except _WorkerStartupError`。守卫必须测**这条**，不能往 recv 里塞 `startup` 帧
    （那是死代码，测了也永远是绿的）。
    """
    ri.shutdown()

    class _Boom:
        def __init__(self) -> None:
            raise ri._WorkerStartupError("RuntimeError: Settings() 读不到配置")

    monkeypatch.setattr(ri, "_Worker", _Boom)
    monkeypatch.setattr(ri, "_shutting_down", False)
    try:
        with pytest.raises(TemplateRenderError) as ei:
            ri.render_isolated(
                {"template": "x", "is_json_mode": False, "ctx": _ctx()}
            )
        assert ei.value.code == "render_worker_error"
        assert "启动环境" in str(ei.value)
        assert "内存不足" not in str(ei.value)
    finally:
        ri.shutdown()



def test_pool_recovers_after_capacity_drops_to_zero(monkeypatch) -> None:
    """池容量被降到 0（补位失败）后，下一次请求要能**重建**，不能永远 render_busy。

    第 16 轮审计 P2-1：`_ensure_pool` 只看 `_free is None`，而补位失败留下的
    `_free` 是个**空队列** → 资源恢复后仍然一直 `render_busy`。
    """
    import queue as _queue

    ri.shutdown()                       # 真实清空 `_all_workers` 与 `_free`
    empty: _queue.Queue = _queue.Queue()
    monkeypatch.setattr(ri, "_free", empty)
    monkeypatch.setattr(ri, "_shutting_down", False)
    monkeypatch.setattr(ri, "_POOL_GET_TIMEOUT_S", 0.2)
    try:
        out = ri.render_isolated(
            {"template": '{"a": "${1+1}"}', "is_json_mode": True, "ctx": _ctx()}
        )
        assert json.loads(out) == {"a": 2}
    finally:
        ri.shutdown()


def test_restart_completed_during_shutdown_is_closed(monkeypatch) -> None:
    """`restart()` 期间发生 shutdown → 新进程必须立刻关掉（否则是无跟踪的孤儿）。"""
    w = _FakeWorker(alive=False)

    def _restart_then_shutdown() -> None:
        w.restarts += 1
        ri._shutting_down = True

    w.restart = _restart_then_shutdown
    monkeypatch.setattr(ri, "_shutting_down", False)
    monkeypatch.setattr(ri, "_all_workers", [])
    assert ri._restart_or_drop(w) is False
    assert w.closed == 1, "重建出来的进程没被关掉（孤儿）"
    assert w.broken is True


def test_drop_worker_spawned_during_shutdown_is_closed(monkeypatch) -> None:
    """补位 spawn 期间发生 shutdown → 新 worker 不登记、立刻关闭。"""
    import queue as _queue

    class _Fresh(_FakeWorker):
        def __init__(self) -> None:
            super().__init__()
            ri._shutting_down = True       # 模拟 spawn 期间 shutdown 置位

    monkeypatch.setattr(ri, "_Worker", _Fresh)
    monkeypatch.setattr(ri, "_shutting_down", False)
    monkeypatch.setattr(ri, "_all_workers", [])
    q: _queue.Queue = _queue.Queue()
    ri._drop_worker(_FakeWorker(), q)
    assert q.empty(), "关闭期间补位的 worker 不该回池"
    assert ri._all_workers == [], "关闭期间补位的 worker 不该登记"


def test_broken_pipe_on_send_is_reported_as_a_crash(monkeypatch) -> None:
    """子进程已死时 `send` 抛 BrokenPipeError：报"进程异常退出"，不是"参数不可序列化"。"""
    w = _FakeWorker(send_exc=BrokenPipeError("broken pipe"))
    _pool_with(monkeypatch, w)
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
    assert ei.value.code == "render_worker_error"
    assert "写管道失败" in str(ei.value)
    assert "不可序列化" not in str(ei.value)
    assert w.restarts == 1, "死 worker 必须重建"


def test_single_element_frame_is_a_structured_error(monkeypatch) -> None:
    """长度 1 的帧不许在 `msg[1]` 抛 IndexError 逃出 endpoint。"""
    w = _FakeWorker()
    w.conn.recv = lambda: ("ok",)
    _pool_with(monkeypatch, w)
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
    assert ei.value.code == "render_worker_error"
    assert "无法识别" in str(ei.value)


def test_concurrent_waiters_recover_when_pool_is_rebuilt(monkeypatch) -> None:
    """池降到 0 时，**多个**等待线程不能只有 1 个恢复（第 17 轮审计 P2-1）。

    旧逻辑：第一个线程重建池后，其余线程拿锁时 `_all_workers` 已非空 →
    `rebuild=False` → 直接 `render_busy`，明明池已经健康（审计实测 4 线程 3 个假繁忙）。
    新逻辑：锁内同时读出当前 `_free`，若已被别人换掉就对**新池**再取一次。
    """
    import queue as _queue
    import threading

    ri.shutdown()
    empty: _queue.Queue = _queue.Queue()
    monkeypatch.setattr(ri, "_free", empty)
    monkeypatch.setattr(ri, "_shutting_down", False)
    # 1.0s：冷 worker 的**首次**渲染要约 0.4s（faker/context 懒加载），
    # 0.2s 会把"正常的首次渲染"误判成繁忙 —— 这正是审计 P3-4 说的冷启动成本。
    monkeypatch.setattr(ri, "_POOL_GET_TIMEOUT_S", 1.0)
    results: list[tuple[str, str]] = []

    def _run() -> None:
        try:
            out = ri.render_isolated(
                {"template": '{"a": "${1+1}"}', "is_json_mode": True, "ctx": _ctx()}
            )
            results.append(("ok", out))
        except TemplateRenderError as e:  # noqa: PERF203
            results.append(("err", e.code))

    try:
        threads = [threading.Thread(target=_run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert [r[0] for r in results].count("ok") == 4, results
    finally:
        ri.shutdown()


def test_errors_carry_a_structured_origin(monkeypatch) -> None:
    """同一个 `code` 的不同来源要有**结构化字段**，不能靠文案关键词。

    2026-10-17 跨会话：`knowledge_for_error` 按关键词匹配"启动失败"，而我每次改文案
    都可能把它的分支打断（已经断过一次）。`TemplateRenderError.origin` 就是给消费者
    用的稳定契约。
    """
    cases = [
        ("timeout", _FakeWorker(poll=False)),
        ("crash", _FakeWorker(recv_exc=BrokenPipeError("boom"))),
        ("payload", _FakeWorker(send_exc=TypeError("cannot pickle"))),
        ("too_large", _FakeWorker()),
    ]
    # 用子上下文：假池的 monkeypatch 必须在 startup 用例前撤销，否则
    # `_ensure_pool` 还指向上一个假 worker。
    with monkeypatch.context() as m:
        for expected, w in cases:
            if expected == "too_large":
                w.conn.recv = lambda: ("err", "output_too_large", "超过上限", None)
            _pool_with(m, w)
            with pytest.raises(TemplateRenderError) as ei:
                ri.render_isolated(
                    {"template": "x", "is_json_mode": False, "ctx": _ctx()}
                )
            assert ei.value.origin == expected, (
                expected, ei.value.code, ei.value.message
            )

    # startup：走 `_ensure_pool` 的真实路径
    class _Boom:
        def __init__(self) -> None:
            raise ri._WorkerStartupError("Settings() 读不到配置")

    ri.shutdown()
    monkeypatch.setattr(ri, "_Worker", _Boom)
    monkeypatch.setattr(ri, "_shutting_down", False)
    try:
        with pytest.raises(TemplateRenderError) as ei:
            ri.render_isolated({"template": "x", "is_json_mode": False, "ctx": _ctx()})
        assert ei.value.origin == "startup"
    finally:
        ri.shutdown()
