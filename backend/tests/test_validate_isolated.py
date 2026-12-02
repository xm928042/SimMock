"""`validate_template` 必须走子进程隔离（AI 自验证链的硬界）。"""
from __future__ import annotations

import json

import pytest


def test_validate_template_goes_through_render_isolated(monkeypatch):
    """`validate_template` 的渲染必须在**子进程**里（有硬超时可 kill）。

    回归（第 15 轮审计实测）：它在**事件循环线程**里同步 `render_json`，
    `{"a": "${request.json.a ** request.json.b}"}`（sample body 里 a/b 是大数）
    **20 s 未返回** → 整个后端事件循环冻结，所有用户一起卡。
    真跑链已经隔离（`mock.py` 走 `render_isolated`），AI 自验证链漏了。
    """
    from app.services import ai_assist, render_isolated as ri

    calls = []
    real = ri.render_isolated

    def spy(payload):
        calls.append(payload)
        return real(payload)

    monkeypatch.setattr(ai_assist, "render_isolated", spy, raising=False)

    ok, out, err, _state = ai_assist.validate_template('{"t": "${1+1}"}', "json", {})
    assert calls, "validate_template 没走 render_isolated —— 炸弹仍会冻住事件循环"
    assert ok and out and '"t": 2' in out, f"渲染结果不对：ok={ok} out={out} err={err}"


def test_validate_template_reports_json_parse_error(monkeypatch):
    """反方向：非法 JSON 仍要给出「模板不是合法 JSON」，不能变成 worker 错误。"""
    from app.services import ai_assist

    ok, out, err, _state = ai_assist.validate_template("not json at all", "json", {})
    assert not ok
    assert err and "不是合法 JSON" in err, f"错误文案变了：{err!r}"


def test_validate_template_text_mode_still_works(monkeypatch):
    """反方向：text 模式仍能渲染。"""
    from app.services import ai_assist

    ok, out, err, _state = ai_assist.validate_template("hello ${1+1}", "text", {})
    assert ok, f"text 模式失败：{err!r}"
    assert out == "hello 2"


def test_validate_template_ctx_payload_matches_build_context():
    """原料必须与 `_build_validation_context` 的入参同名同值（防两链分叉）。"""
    from app.services import ai_assist
    from app.template.context import build_default_context

    ctx_in = {"method": "POST", "path": "/x", "query": {"q": "1"},
              "headers": {"x-a": "b"}, "body": {"a": 1}, "path_params": {"id": "7"}}
    vars_in = {"interface": {"k": "v"}}
    payload = ai_assist._validation_ctx_payload(ctx_in, vars_in, faker_locale="en_US")
    built = build_default_context(**payload)
    assert built["request"].method == "POST"
    assert built["request"].query.get("q") == "1"
    assert built["request"].json == {"a": 1}
    assert built["path_params"].get("id") == "7"
    assert built["vars"]["interface"]["k"] == "v"


@pytest.mark.parametrize(
    "err, must",
    [
        ("[render_timeout] 模板渲染超过 10s，已中止（进程已强制终止）。", "超大计算"),
        ("[render_worker_error] 渲染进程异常退出（可能是内存不足），已重建。", "异常退出"),
        ("[expression_error] 表达式被拒绝：重复出的列表约 100000000 个元素，太大", "过大的值"),
        ("[expression_error] 表达式被拒绝：幂运算的结果约 133333333 位数字，太大", "过大的值"),
        ("[render_busy] 渲染服务繁忙，请稍后重试", "不是模板的问题"),
        # ⚠️ `render_worker_error` 现在有**三个来源**，回喂必须分开：
        # 启动环境 / 内存或崩溃 / 不可序列化。混成一条会让 AI 对"环境问题"去改模板。
        ("[render_worker_error] 渲染子进程启动失败（RuntimeError: db_url is required）。"
         "这是**部署/启动环境**问题，不是模板问题", "不要改模板"),
        ("[render_worker_error] 渲染进程异常退出（可能是内存不足），已重建。", "异常退出"),
    ],
)
def test_render_errors_have_refeed_entries(err: str, must: str) -> None:
    """渲染类错误必须有**点对点**回喂条目，否则 AI 会往改语法的方向修。

    回归（第 15 轮审计实测）：`knowledge_for_error` 对 `render_timeout` /
    `render_worker_error` 都返回 `None`，`select_knowledge` 兜出无关的
    「请求上下文 request.*」块 —— AI 会去改语法/改变量名，而真正该做的是
    **把规模降下来**。
    """
    from app.services.ai_knowledge import knowledge_for_error

    block = knowledge_for_error(err)
    assert block, f"{err!r} 没有回喂条目 —— 会兜出无关知识块"
    assert must in block, f"回喂条目没点对点说明病因（缺 {must!r}）：{block[:120]}"


@pytest.mark.parametrize(
    "tpl, should_report",
    [
        # 数组只有首元素 `"${repeat(3)}"`，没有模板元素 -> 引擎抛 repeat_missing_template
        ('{"a":["${repeat(3)}"]}', True),
        ('{"a":["${repeat(request.json.n)}"]}', True),
        ('{"a":["${repeat(3)}", {"x":1}]}', False),   # 有模板元素 -> 合法
        ('{"a":["${repeat(3)}", "y"]}', False),
        ('{"a":["${1+1}"]}', False),                  # 首元素不是 repeat -> 无关
        # ⚠️ 指令子树（第 17 轮审计 P2-2）：`$then` / `$else` / `$switch` 分支 /
        # `$set` 的值**都会被引擎渲染**，漏掉它们等于"lint 说 OK、真跑 500"。
        ('{"$if": "true", "$then": ["${repeat(3)}"]}', True),
        ('{"$if": "false", "$then": 1, "$else": ["${repeat(3)}"]}', True),
        ('{"$switch": [{"$if":"true","$then":["${repeat(3)}"]}]}', True),
        ('{"$set": {"x": ["${repeat(3)}"]}, "y": 1}', True),
        # 反方向：指令子树里的**合法** repeat 不许误报
        ('{"$if": "true", "$then": ["${repeat(3)}", {"x":1}]}', False),
        ('{"$switch": [{"$if":"true","$then":["${repeat(3)}",{"x":1}]}]}', False),
        # `$raw` 的值不参与渲染 -> 不该报
        ('{"$raw": {"a": ["${repeat(3)}"]}}', False),
    ],
)
def test_lint_reports_repeat_missing_template(tpl: str, should_report: bool) -> None:
    """`lint_template` 必须和引擎同口径报 `repeat_missing_template`。

    回归（第 16 轮审计 P3-5，并行会话报给我）：`_walk_validate`（`/template/validate`）
    加了这条规则，但 **`lint_template` 没加** ——
        lint_isolated('{"a":["${repeat(3)}"]}', 'json') → None
        引擎                                            → repeat_missing_template
    后果：AI 生成的模板 lint 说 OK、编辑器不画线、真跑 500。

    ⚠️ 这条**必须在 `lint_template` 里**，不能只靠 `validate_template`：
    后者现在走子进程（`render_isolated`），子进程起不来时整条校验失效；
    lint 是纯静态的，是 AI 链**唯一不依赖子进程**的检查点。
    """
    from app.services.ai_assist import lint_template

    err = lint_template(tpl, mode="json")
    if should_report:
        assert err and "repeat_missing_template" in err, f"{tpl} 应当报 repeat_missing_template，实际 {err!r}"
    else:
        assert not (err and "repeat_missing_template" in err), f"{tpl} 不该报，实际 {err!r}"


def test_lint_reports_scan_truncated() -> None:
    """扫描预算耗尽时必须**明说**，不能静默少扫。

    回归（第 16 轮审计 P1，并行会话在 `7e58d1d` 把引擎侧改成了 fail-closed，
    但 `lint_template` 仍在用静默版 `_scan_placeholders`）：

        '{"v":"' + "${"*k + '${1+}"}'     （k 足够大时预算耗尽）
        静默版：返回 None（**该拦的没拦**）

    截断本身是对的（防 DoS），问题是**静默** —— AI 会以为通过。

    ⚠️ 触发阈值随扫描器演进而变（第 18 轮把预算改成"栈式单遍 + 重扫恢复"后，
    误伤大幅减少，k=67/500 已**不再截断**，实测要到 k≈2000 才耗尽）。
    所以这里用 k=8000（病态输入，稳定触发），而不是钉死一个会过期的阈值。
    """
    from app.services.ai_assist import lint_template

    tpl = '{"v":"' + "${" * 8000 + '${1+}"}'
    err = lint_template(tpl, mode="json")
    assert err and "lint_scan_truncated" in err, f"截断时必须明说，实际 {err!r}"


def test_lint_normal_template_is_not_marked_truncated() -> None:
    """反方向：正常模板不许被误报截断。"""
    from app.services.ai_assist import lint_template

    for tpl in ['{"a":"${1+1}"}', '{"a":"${request.json.x}"}', '{"a":["${repeat(3)}",{"x":1}]}']:
        err = lint_template(tpl, mode="json")
        assert not (err and "lint_scan_truncated" in err), f"{tpl} 被误报截断：{err!r}"


@pytest.mark.parametrize(
    "origin, must",
    [
        ("startup", "不是模板的问题"),
        ("busy", "不是模板的问题"),
        ("crash", "异常退出"),
        ("timeout", "超大计算"),
    ],
)
def test_knowledge_for_error_prefers_structured_origin(origin: str, must: str) -> None:
    """有 `origin` 时按**结构**分派，不靠文案关键词。

    第 18 轮（并行会话加的 `TemplateRenderError.origin`）：把"错误来源"做成稳定契约。
    价值在于**与文案解耦** —— 对方改了措辞，回喂方向也不会错。

    ⚠️ 注意：AI 链目前拿不到 origin —— `validate_template` 把异常转成了字符串
    （`f"[{code}] {e}"`），`assist()` 里 `knowledge_for_error(err)` 只有文本。
    所以这里测的是**结构化优先 + 关键词兜底**两层，不是"AI 链已经用上了"。
    """
    from app.services.ai_knowledge import knowledge_for_error

    # 文案故意写成**无关**的，逼它必须靠 origin 分派
    block = knowledge_for_error("[render_worker_error] 某段无关文案", origin=origin)
    assert block, f"origin={origin} 没有命中"
    assert must in block, f"origin={origin} 分派到了错的块：{block[:100]}"


def test_knowledge_for_error_falls_back_to_keywords_without_origin() -> None:
    """反方向：没有 origin（历史错误 / 从日志贴进来的）时仍靠关键词兜底。"""
    from app.services.ai_knowledge import knowledge_for_error

    block = knowledge_for_error(
        "[render_worker_error] 渲染子进程启动失败（RuntimeError: db_url is required）"
        "。这是**部署/启动环境**问题，不是模板问题"
    )
    assert block and "不是模板的问题" in block


@pytest.mark.parametrize(
    "err",
    [
        "[template_too_complex] 模板里有过多未闭合的 ${，渲染已中止",
        "[lint_scan_truncated] 模板里有过多未闭合的 `${`，静态检查已中止 —— 后面的表达式没有被检查",
    ],
)
def test_scan_truncation_errors_have_refeed_entries(err: str) -> None:
    """扫描截断类错误必须有回喂（第 18 轮审计 P3-2）。

    复现：`knowledge_for_error` 对这两个码都返回 `None`，`select_knowledge` 返回**空串**
    —— AI 拿到的是"什么都没有"，只能瞎猜。

    ⚠️ 这两个码指向**同一个病因**（模板里过多未闭合的 `${`），而 AI 最可能的
    错误反应是"改字段名 / 改语法"—— 必须点对点说清"是转义或括号的问题"。
    """
    from app.services.ai_knowledge import knowledge_for_error

    block = knowledge_for_error(err)
    assert block, f"{err!r} 没有回喂条目"
    assert "未闭合" in block
    assert "不要改" in block, f"没提醒 AI 别改错方向：{block[:120]}"


@pytest.mark.parametrize(
    "tpl, expect",
    [
        ("$${1+1}", "${1+1}"),
        ("${$${1+1}", "${${1+1}"),
        ("abc${def$${1+1}", "abc${def${1+1}"),
        ("$${a}$${b}", "${a}${b}"),
    ],
)
def test_escaped_placeholder_after_unclosed_is_still_escaped(tpl: str, expect: str) -> None:
    """`$${` 转义 + 未闭合 `${` 的交互：重扫起点必须是 `unclosed + 2`。

    回归（第 20 轮审计 P2-1，对方修它自己第 19 轮引入的 bug）：
    第 19 轮加 `nxt = template.find("${", unclosed + 2)` 短路时，**把重扫起点
    也改成了 `nxt`** —— 而 `find` 会命中 `$${` 里的 `${`，从那里起扫就丢掉
    "`$${` 是转义"的语义，`${$${1+1}` 会被求值成 `'${$2'`（正确是 `'${${1+1}'`）。

    ⚠️ 我上一轮验证尾部优化时**没测这个** —— 只测了 `abc${def${x}` 这种
    "未闭合后跟真占位符"，没测"未闭合后跟**转义**"。**一个样本堵不住一类**，
    这次是我自己漏的。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text

    assert render_text(tpl, build_default_context()) == expect


def test_every_run_render_call_site_is_guarded() -> None:
    """每个 `run_render(...)` 调用必须包在 `try` 块内。

    回归（第 15 轮我自己引入）：`assist()` 里的
    `lint_err = await run_render(lint_isolated, ...)` **不在 try 块内** ——
    `render_isolated` 抛的 `TemplateRenderError` **不是 `AppError`**，
    异常逃出 → 端点 500，而且会继续重试（环境问题被当成模板问题）。

    结构断言（AST）：扫描所有调用点，检查是否落在某个 `Try.body` 的行号范围内。
    ⚠️ 只算 `Try.body` —— `except` / `finally` 块里的异常会传播，不算被保护。

    这条守卫的价值：以后有人新增 `run_render` 调用点、忘了包 catch，会在 CI 红，
    而不是等生产上"某个环境问题让端点 500 且疯狂重试"。
    """
    import ast
    from pathlib import Path

    #: 能接住 `TemplateRenderError` 的异常类型（它是 `Exception` 子类）。
    _CATCHERS = {"Exception", "BaseException", "TemplateRenderError"}

    def _handler_catches(handler: ast.ExceptHandler) -> bool:
        """这个 `except` 能不能接住 `TemplateRenderError`？

        ⚠️ **必须检查捕获类型**（第 37 轮并行会话的同型发现）：只判断"调用点在
        `try` 里"是不够的 —— `except ValueError:` 也在 try 里，但捕不到
        `TemplateRenderError`，异常照样逃出。实测把 `except TemplateRenderError`
        改成 `except ValueError`，本守卫曾 **0 条红**。
        """
        if handler.type is None:            # 裸 `except:`
            return True
        t = handler.type
        if isinstance(t, ast.Tuple):
            names = [e.id for e in t.elts if isinstance(e, ast.Name)]
        elif isinstance(t, ast.Name):
            names = [t.id]
        else:
            names = []
        return any(n in _CATCHERS for n in names)

    root = Path(__file__).resolve().parents[1]
    targets = [
        "app/services/ai_assist.py",
        "app/routers/template_tools.py",
        "app/routers/mock.py",
        "app/services/step_runner.py",
    ]
    checked = 0
    for rel in targets:
        p = root / rel
        if not p.exists():
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        # 收集**有能接住的 handler** 的 try body 行号范围（不含 except/finally）
        guarded: list[tuple[int, int]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Try) and any(
                _handler_catches(h) for h in node.handlers
            ):
                for stmt in node.body:
                    guarded.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "run_render"
            ):
                continue
            checked += 1
            in_try = any(lo <= node.lineno <= hi for lo, hi in guarded)
            assert in_try, (
                f"{rel}:{node.lineno} 的 `run_render(...)` 没有被能接住 "
                "TemplateRenderError 的 `except` 保护 —— "
                "`render_isolated` 抛的是 TemplateRenderError（不是 AppError），"
                "没包住（或 except 写成了捕不到它的类型）会逃出端点变成 500"
            )
    assert checked >= 5, f"只找到 {checked} 个 run_render 调用点，预期至少 5（改名了？）"


@pytest.mark.parametrize("expr", ["${now}", "${uuid_v4}", "${random_int}", "${faker}", "${request}"])
def test_json_single_placeholder_bare_name_is_rejected(expr: str) -> None:
    """json 模式**单占位符**也不许把裸函数名渲染成堆地址。

    回归（第 24 轮 ② 的漏网路径）：`engine._to_string` 加了 callable 检查，
    但 `json_ast._eval_string` 的单占位符分支是：

        if is_single and expr is not None:
            return eval_expression(expr, ctx)     # ← 直接返回原生值，绕过 _to_string

    所以 `{"t":"${now}"}` 仍然 `render_ok=True` 且 sample 带 `0x...`，
    而 `{"t":"${now} 后缀"}`（混合拼接）已经正确报 `method_not_called`。
    **单占位符保留原生类型**是正确设计（`${1+1}` → 数字 2），
    但 callable 不是"合法原生值"，必须拒。
    """
    from app.services.ai_assist import validate_template

    ok, out, err, _state = validate_template('{"t":"' + expr + '"}', "json", {})
    assert not ok, f"{expr} 仍被判为通过，sample={out!r}"
    assert out is None or "0x" not in out, f"{expr} 仍泄漏堆地址：{out!r}"
    assert (
        "method_not_called" in (err or "")
        or "括号" in (err or "")
        or "对象" in (err or "")          # `${request}` 这类命名空间对象
    ), f"文案不对：{err!r}"


def test_json_single_placeholder_legit_value_still_works() -> None:
    """反方向：合法原生值仍保留类型（`${1+1}` → 数字 2，不是字符串 "2"）。"""
    from app.services.ai_assist import validate_template

    ok, out, err, _state = validate_template('{"t":"${1+1}"}', "json", {})
    assert ok and out == '{"t": 2}', f"原生类型丢失：{out!r} err={err!r}"


# ---------------------------------------------------------------------------
# C4 生成期自检（spec §8.3/§8.4）：含 http_* 的模板判 render_deferred
# ---------------------------------------------------------------------------

_HTTP_TEMPLATE = '{"v": "${http_get(\'http://127.0.0.1:9/probe\').status}"}'


def _forbid_render_and_outbound(monkeypatch):
    """装炸弹：真实渲染与任何 HTTP 出站都必须计数且立即失败。"""
    from app.services import ai_assist
    from app.template.functions import http_fns

    render_calls: list = []

    def bomb(payload):
        render_calls.append(payload)
        raise AssertionError("含 http_* 的模板不得真实渲染（0 外呼）")

    http_calls: list = []

    def record_attempt(*args, **kwargs):
        http_calls.append((args, kwargs))
        raise AssertionError("C4 自检阶段不得发起任何 HTTP 请求")

    monkeypatch.setattr(ai_assist, "render_isolated", bomb, raising=False)
    monkeypatch.setattr(http_fns, "_request_attempt", record_attempt, raising=False)
    return render_calls, http_calls


def test_http_template_is_render_deferred_with_zero_outbound(monkeypatch):
    """含 http_* 的模板：语法/编译通过 → render_deferred，且一次都不渲染/外呼。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)

    ok, out, err, state = ai_assist.validate_template(_HTTP_TEMPLATE, "json", {})

    assert render_calls == [], f"含 http_* 的模板被真实渲染了：{render_calls!r}"
    assert http_calls == [], f"自检阶段发生了出站请求：{http_calls!r}"
    assert (ok, out, err) == (True, None, None), (ok, out, err)
    assert state == "render_deferred"


def test_text_http_template_is_also_render_deferred(monkeypatch):
    """text 模式同样跳过真实渲染（副作用判定不依赖 JSON 模式）。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)

    ok, _out, err, state = ai_assist.validate_template(
        "call ${http_post('http://127.0.0.1:9/p', '{}')}", "text", {},
    )

    assert render_calls == [] and http_calls == []
    assert ok and err is None
    assert state == "render_deferred"


def test_deferred_template_still_static_checks_undefined_variables(monkeypatch):
    """deferred 不等于放行：仍要做 undefined 静态检查，失败关闭为 render_failed。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = json.dumps({
        "v": "${http_get('http://127.0.0.1:9/probe').status}",
        "x": "${no_such_variable_xyz}",
    })

    ok, out, err, state = ai_assist.validate_template(template, "json", {})

    assert render_calls == [] and http_calls == []
    assert ok is False and out is None
    assert state == "render_failed"
    assert "no_such_variable_xyz" in (err or ""), err


def test_deferred_static_check_accepts_known_names_repeat_and_set(monkeypatch):
    """已知命名空间、repeat 循环变量与 $set 变量都不得被误判成 undefined。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = json.dumps({
        "v": "${http_get('http://127.0.0.1:9/probe').status}",
        "rows": [
            "${repeat(request.query.n)}",
            {
                "i": "${index}", "last": "${last}",
                "n": "${request.query.n}",
                "token": "${vars.interface.token}",
                "up": "${default(upstream.api[1].body.x, 'a')}",
                "name": "${faker.user_name()}",
                "scoped": {
                    "$set": {"local_x": "${request.query.n}"},
                    "value": "${local_x}",
                },
            },
        ],
        "rows_as": [
            "${repeat(request.query.rows, as='row')}",
            {
                "row_name": "${row.name}",
                "row_index": "${index1}",
                "first": "${first}",
                "total": "${total}",
            },
        ],
    })

    ok, _out, err, state = ai_assist.validate_template(template, "json", {})

    assert render_calls == [] and http_calls == []
    assert ok is True, err
    assert state == "render_deferred"


def test_deferred_static_check_ignores_raw_subtrees(monkeypatch):
    """`$raw` 优先级最高：它自己和同级字段都不求值，不得被当成 undefined。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = json.dumps({
        "v": "${http_get('http://127.0.0.1:9/probe').status}",
        # `$raw` 存在时引擎立即返回，本对象其余字段（含这一条）都不求值。
        "sibling": "${also_never_evaluated_xyz}",
        "$raw": {"x": "${no_such_variable_xyz}"},
    })

    ok, _out, err, state = ai_assist.validate_template(template, "json", {})

    assert render_calls == [] and http_calls == []
    assert ok is True, err
    assert state == "render_deferred"


def test_deferred_self_check_fails_closed_when_scan_truncated(monkeypatch):
    """占位符扫描被预算截断时不得放行：后面的表达式没被检查过。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = "${" * 2000 + "http_get('http://127.0.0.1:9/probe')"

    ok, _out, err, state = ai_assist.validate_template(template, "text", {})

    assert render_calls == [] and http_calls == []
    assert ok is False
    assert state == "render_failed"
    assert "lint_scan_truncated" in (err or ""), err


# ---------------------------------------------------------------------------
# C4 生成期硬禁止 http_require（spec §8.4）：其余 http_* 仍 deferred
# ---------------------------------------------------------------------------

_ALLOWED_HTTP_EXPRESSIONS = [
    "http_try('http://127.0.0.1:9/probe').ok",
    "http_get('http://127.0.0.1:9/probe').status",
    "http_post('http://127.0.0.1:9/probe', '{}').status",
    "http_request('GET', 'http://127.0.0.1:9/probe').status",
]


@pytest.mark.parametrize("expr", _ALLOWED_HTTP_EXPRESSIONS)
def test_allowed_http_functions_stay_render_deferred(monkeypatch, expr):
    """spec §8.4：http_try/http_get/http_post/http_request 允许但 deferred。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = json.dumps({"v": "${" + expr + "}"})

    ok, out, err, state = ai_assist.validate_template(template, "json", {})

    assert render_calls == [] and http_calls == [], (render_calls, http_calls)
    assert (ok, out, err) == (True, None, None), (ok, out, err)
    assert state == "render_deferred", state


def test_http_require_is_forbidden_by_c4_self_check(monkeypatch):
    """spec §8.4：C4 生成期禁止 http_require，硬判 render_failed 且点名替代函数。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = json.dumps({
        "v": "${http_require('http://127.0.0.1:9/probe').status}",
    })

    ok, out, err, state = ai_assist.validate_template(template, "json", {})

    assert render_calls == [] and http_calls == [], (render_calls, http_calls)
    assert ok is False and out is None
    assert state == "render_failed", state
    assert "[template_self_check_forbidden]" in (err or ""), err
    assert "http_require" in (err or "") and "http_try" in (err or ""), err


def test_http_require_in_bare_json_condition_is_also_forbidden(monkeypatch):
    """裸条件（$if）同样求值：不能只扫 ${} 就放行 http_require。"""
    from app.services import ai_assist

    render_calls, http_calls = _forbid_render_and_outbound(monkeypatch)
    template = json.dumps({
        "$if": "http_require('http://127.0.0.1:9/probe').status == 200",
        "$then": {"ok": True},
        "$else": {"ok": False},
    })

    ok, _out, err, state = ai_assist.validate_template(template, "json", {})

    assert render_calls == [] and http_calls == [], (render_calls, http_calls)
    assert ok is False
    assert state == "render_failed", state
    assert "[template_self_check_forbidden]" in (err or ""), err


def test_template_without_effects_is_render_validated():
    """无副作用模板仍走真实渲染，并返回 render_validated。"""
    from app.services import ai_assist

    ok, out, err, state = ai_assist.validate_template('{"t": "${1+1}"}', "json", {})

    assert ok and out and '"t": 2' in out, (ok, out, err)
    assert err is None
    assert state == "render_validated", state
