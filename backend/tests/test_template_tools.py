"""M3-E：模板工具接口测试。

覆盖：
- preview：JSON 模式 + 文本模式 + 错误返回结构化错误
- validate：合法 JSON、非法 JSON、$if/$switch 形状错误
- try：表达式成功 + 表达式异常
- functions：返回函数清单 + 分类过滤

鉴权策略沿用现有测试约定：直接调 create_access_token 给 user 签 token。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password


async def _auth_headers(session) -> dict[str, str]:
    """造一个 user 并返回 Authorization 头。"""
    u = User(username="tester", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return {"Authorization": f"Bearer {create_access_token(u.username)}"}


async def _client():
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


# ---------------- preview ----------------

@pytest.mark.asyncio
async def test_preview_text_mode(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": "hello ${request.query.who}",
                "mode": "text",
                "request": {"query": {"who": "world"}},
            },
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "text"
    assert body["output"] == "hello world"


@pytest.mark.asyncio
async def test_preview_json_mode(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": '{"x": "${request.query.x}"}',
                "mode": "json",
                "request": {"query": {"x": "1"}},
            },
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "json"
    assert body["output"] == '{"x": "1"}'


@pytest.mark.asyncio
async def test_preview_auto_detects_json(session):
    """auto 模式：以 { 开头按 JSON 处理。"""
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": '{"n": "${random_int(1, 1)}"}',
                "mode": "auto",
            },
        )
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "json"
    assert body["output"] == '{"n": 1}'


@pytest.mark.asyncio
async def test_preview_error_returns_structured(session):
    """模板抛错时返回 ok=false + error 结构化字段。"""
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": "${no_such_function()}",
                "mode": "text",
            },
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"]["code"]
    assert "message" in body["error"]


@pytest.mark.asyncio
async def test_preview_requires_auth():
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            json={"template": "hi", "mode": "text"},
        )
    assert r.status_code in (401, 403)


# ---------------- validate ----------------

@pytest.mark.asyncio
async def test_validate_valid_json(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"a": 1}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is True
    assert body["issues"] == []


@pytest.mark.asyncio
async def test_validate_bad_json(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"a": ,}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is False
    # ⚠️ 前缀而不是等值（2026-10-30 i18n）：JSON 解析错误已细分为 10 个
    # json_* code（前端按 code 取译文）。这条断言的意图是「报了 JSON 解析类
    # 错误」，不是「必须是哪一个」。
    assert any(i["code"].startswith("json_") for i in body["issues"])
    # M9-A：JSON 解析错误必须带 1-based 行 / 列，前端用它在 Monaco 编辑器
    # 上 setMarkers 高亮错误位置。这里只校验存在性和数据类型，
    # 不强求具体值（Python json 模块在不同小版本上列号可能差 1）。
    bad = next(i for i in body["issues"] if i["code"].startswith("json_"))
    assert isinstance(bad["line"], int) and bad["line"] >= 1
    assert isinstance(bad["column"], int) and bad["column"] >= 1


@pytest.mark.asyncio
async def test_validate_bare_expr_hint(session):
    # 值位置写裸 ${...} 不是合法 JSON：报错应提示用引号包裹，
    # 并澄清整段表达式会还原为原始类型（避免用户误以为加引号会变字符串）。
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"id": ${random_int(1, 100)}}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is False
    # ⚠️ 这里断**等值**而不是前缀（2026-10-30 i18n）：带 ${...} 的模板后端
    # **故意**不细分 code（routers/template_tools.py：带 ${} 后缀时文案也不唯一，
    # 退回大 code 让前端回退中文 message）。写成前缀就再也抓不到「这条路径被误
    # 细分」—— 细分后前端按 json_expecting_value 取通用文案，
    # 「需用引号包裹」那句针对性提示会被整段丢掉。
    bad = next(i for i in body["issues"] if i["code"] == "json_parse_error")
    assert "引号" in bad["message"]
    assert "原始类型" in bad["message"]
    assert "原始类型" in bad["message"]


@pytest.mark.asyncio
async def test_validate_if_literal_value_is_a_warning(session):
    """`$if` 的值是**字面量**时报 **warning**（不是 error）。

    ⚠️ 2026-10-17 第 9 轮自查改的：引擎把非字符串 `$if` 当**字面量真值**处理 ——
    实测 `{"$if": 1, "$then": 2}` → `2`、`{"$if": 0, "$then": 2, "$else": 3}` → `3`、
    `null`/`[]`/`{}` 都是假，**全部 200**。所以报 error 会让能跑的模板被标红
    （静态判定对引擎不 sound）；但字面量多半不是用户本意（`$if` 的值本该是表达式
    字符串），给提示最合适。
    """
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"v": {"$if": 1, "x": 1}}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is True, body           # warning 不影响 ok
    bad = next(i for i in body["issues"] if i["code"] == "if_literal_value")
    assert bad["level"] == "warning"


@pytest.mark.asyncio
async def test_validate_switch_branch_shape(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={
                "template": '{"v": {"$switch": [{"case": "x"}]}}',
                "mode": "json",
            },
        )
    body = r.json()
    assert body["ok"] is False
    assert any(i["code"] == "switch_branch_shape" for i in body["issues"])


# ---------------- M12: validate 行列定位 ----------------

@pytest.mark.asyncio
async def test_validate_if_carries_line_and_column(session):
    """M12-A：$if 类型错的 issue 必须带 line/column，
    且行列指向源码里 ``"$if"`` 这个 key 自身，而不是固定的第 1 行。"""
    headers = await _auth_headers(session)
    # 第 2 行第 3 列出现 "$if"（缩进 2 空格）；多行 JSON 才能区分行号
    tpl = '{\n  "$if": 1,\n  "x": 1\n}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": tpl, "mode": "json"},
        )
    body = r.json()
    bad = next(i for i in body["issues"] if i["code"] == "if_literal_value")
    assert bad["line"] == 2
    assert bad["column"] == 3


@pytest.mark.asyncio
async def test_validate_switch_branch_carries_line(session):
    """M12-A：$switch 缺 then 的分支也要给出行/列，指向那条分支对象的起始。"""
    headers = await _auth_headers(session)
    tpl = '{\n  "v": {\n    "$switch": [\n      {"case": "x"}\n    ]\n  }\n}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": tpl, "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is False
    bad = next(i for i in body["issues"] if i["code"] == "switch_branch_shape")
    # 第 4 行第 7 列：缩进 6 空格后是 "{"，那就是分支对象起始
    assert bad["line"] == 4
    assert bad["column"] == 7


@pytest.mark.asyncio
async def test_validate_repeat_misplaced(session):
    """M12-A：``{"$repeat": ...}`` 作为对象 key 是常见误用，应该报 repeat_misplaced
    并带上 line/column 指向那把 ``"$repeat"`` key。"""
    headers = await _auth_headers(session)
    tpl = '{\n  "list": {\n    "$repeat": 3\n  }\n}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": tpl, "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is False
    bad = next(i for i in body["issues"] if i["code"] == "repeat_misplaced")
    assert bad["line"] == 3
    assert bad["column"] == 5


@pytest.mark.asyncio
async def test_validate_nested_if_inside_set_is_walked(session):
    """M12-A：$set 内嵌的 expression 子树里如果出现 $if 形状错，
    walker 也要走得到——之前因为「key.startswith('$') 就 continue」会漏掉。"""
    headers = await _auth_headers(session)
    # $set.x.body 里塞一个错的 $if，期望被发现
    tpl = '{\n  "$set": {\n    "x": {"$if": 1}\n  },\n  "v": "${x}"\n}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": tpl, "mode": "json"},
        )
    body = r.json()
    # 至少有一个 if_literal_value；path 应该提及 $set 子树
    bad = next(i for i in body["issues"] if i["code"] == "if_literal_value")
    assert "$set" in (bad["path"] or "")


# ---------------- try ----------------

@pytest.mark.asyncio
async def test_try_expression_ok(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/try",
            headers=headers,
            json={"expression": "1 + 2"},
        )
    body = r.json()
    assert body["ok"] is True
    assert body["value"] == 3
    assert body["type"] == "int"


@pytest.mark.asyncio
async def test_try_expression_error(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/try",
            headers=headers,
            json={"expression": "no_such_fn()"},
        )
    body = r.json()
    assert body["ok"] is False
    assert "code" in body["error"]


# ---------------- functions ----------------

@pytest.mark.asyncio
async def test_functions_list(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.get("/api/v1/template/functions", headers=headers)
    assert r.status_code == 200
    body = r.json()
    names = {f["name"] for f in body["functions"]}
    assert "random_int" in names
    assert "now" in names
    # categories 至少包含 random / time
    cat_keys = {c["key"] for c in body["categories"]}
    assert {"random", "time", "encode", "faker", "http", "utils", "id"} <= cat_keys


@pytest.mark.asyncio
async def test_functions_passes_kind_through_to_the_wire(session):
    """`kind` 必须真的出现在 HTTP 响应体里 —— 这是本契约唯一没人守的一环。

    ⚠️ 为什么要这条：这条契约是跨三层的，前两层的测试都碰不到中间那层。

      - `test_template_library.py` 断的是 `list_functions()`（Python 函数返回）；
      - `frontend/scripts/function-library-snippet.test.mts` 断的是**手写语料**，
        不经过 HTTP；
      - 中间「序列化后 `kind` 还在不在」两边都够不着。

    今天成立是因为 `routers/template_tools.py` 的 `/functions` 返回
    `dict[str, Any]`、**没有** `response_model`。一旦有人给它补上一个 Pydantic
    `FunctionsResp`，而那个模型漏了 `kind` 字段，FastAPI 会**静默丢掉**它：
    控制指令立刻恢复两个按钮 + 假成功试运行，而**两侧守卫全绿** ——
    前端那份用的是自己的语料，跑不到真接口；后端那份看的是函数返回的 dict，
    不是响应体。这条断言就是给那个静默退化准备的。

    两条都要断，且第二条必须断**键不存在**而不是「值等于 expr」：
    385 条存量条目（346 条由 `faker_doc.py` 批量生成 + 39 条手写）**确实没有**
    这个键，前端读侧正是靠「缺省当 expr」兜住它们。写成 `kind == "expr"`
    反而会把「顺手给所有条目补上 kind」这种行为判成错。
    """
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.get("/api/v1/template/functions", headers=headers)
    assert r.status_code == 200
    by_name = {f["name"]: f for f in r.json()["functions"]}

    # 防静默空转：响应体非空、directive 分类确实在
    assert by_name, "响应体里一条函数都没有，用例正在空转"
    directives = [f for f in by_name.values() if f.get("category") == "directive"]
    assert directives, "directive 分类没出现在响应里，用例正在空转"
    # ★ 正面：snippet 的 kind 必须原样透传到线上
    # ⚠️ 失败消息必须自己带上「哪几条丢了」：直接写 `f["kind"]` 在键被丢掉时抛的是
    #   KeyError，只显示一条键名，看不出是 8 条里的哪几条、是全丢还是丢一部分。
    lost = [f"{f['name']}(kind={f.get('kind', '<键不存在>')})" for f in directives
            if f.get("kind") != "snippet"]
    assert not lost, f"directive 条目的 kind 没原样透传到线上：{lost}"

    # ★ 反面：存量条目必须**没有**这个键（前端按缺省当 expr）
    randoms = [f for f in by_name.values() if f.get("category") == "random"]
    assert randoms, "random 分类没出现在响应里，用例正在空转"
    added = [f"{f['name']}(kind={f['kind']})" for f in randoms if "kind" in f]
    assert not added, f"存量条目不应带 kind 键（前端靠缺省当 expr）：{added}"


@pytest.mark.asyncio
async def test_functions_filtered_by_category(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.get(
            "/api/v1/template/functions?category=random",
            headers=headers,
        )
    body = r.json()
    assert all(f["category"] == "random" for f in body["functions"])


# ---------------- manual ----------------

@pytest.mark.asyncio
async def test_manual_returns_markdown(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.get("/api/v1/template/manual", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["format"] == "markdown"
    # 手册标题与正文标识必须出现，避免手册被改残（标题由 46738fb 手册重写）
    assert "# 用户手册" in body["content"]
    assert "易摹 SimMock" in body["content"]
    assert "$repeat" in body["content"]


@pytest.mark.asyncio
async def test_manual_is_public():
    """手册是公开帮助文档，无需登录即可访问；防止有人误给 manual 加上认证依赖。"""
    async with await _client() as c:
        r = await c.get("/api/v1/template/manual")
    assert r.status_code == 200


def test_try_endpoint_returns_structured_error_for_undefined_in_container():
    """`/template/try` 对"容器里嵌了未定义值"必须返回**结构化错误**，不许裸异常逃出。

    ⚠️ 端点里的 JSON 化兜底是 `except Exception: serialized = str(value)`，
    而 `str(容器)` 走元素的 `repr` —— `_LoudUndefined.__repr__` 是**故意**抛的。
    2026-10-16 对抗验证实测 R1：`${[request.json.zzz]}` 从"静默返回 '[Undefined]'"
    变成"裸异常逃出 endpoint" → `app/errors.py` 只注册了 `AppError` 的 handler
    → FastAPI 默认 **500**，连 `_err_dict` 的友好文案都没有。
    """
    import asyncio

    from app.routers import template_tools as tt

    async def run(expr: str):
        payload = tt.TryRequest(expression=expr, request=tt._RequestCtx(body='{"a":1}'))
        return await tt.try_expression(payload, session=None, user=None)

    for expr in ("[request.json.zzz]", '{"k": request.json.zzz}', "[request.json.a, request.json.zzz]"):
        out = asyncio.run(run(expr))
        assert out.ok is False, f"{expr} 竟然 ok=True"
        # ⚠️ 必须钉**具体 code**：只断言"有 code"的话，通用 `except Exception` 兜底
        # 也能满足它（实测：把 `except UndefinedError` 换成别的类型，守卫照样绿）。
        # 钉 `undefined_variable` 才同时守住"不裸逃"与"给的是友好文案"。
        assert out.error and out.error.get("code") == "undefined_variable", out.error
    # 正常表达式不受影响
    out = asyncio.run(run("[request.json.a, 2]"))
    assert out.ok is True and out.value == [1, 2], out


def test_repeat_object_key_reports_exactly_one_issue():
    """`{"$repeat": [...]}` 只报 `repeat_misplaced` 一条，别重复报未知指令。

    ⚠️ 2026-10-17 审计 F-8：`$repeat` 在笔误表里、又有专门规则，于是新加的通用规则
    与旧规则各报一条（纯文案重复，不影响 `ok`，但会让人以为是两个问题）。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues = []
    _walk_validate(_json.loads('{"$repeat": [1, 2]}'), "$", issues)
    assert [i.code for i in issues] == ["repeat_misplaced"], [i.code for i in issues]


# ---------------------------------------------------------------------------
# 静态校验的 CPU 成本与事件循环（2026-10-17 第 5 轮审计 N-9）
# ---------------------------------------------------------------------------


def test_validate_endpoint_compiles_out_of_process() -> None:
    """`/template/validate` 的表达式编译必须在**子进程**里（第 16 轮审计 P1-2）。

    历史：它曾是同步 `def`（丢线程池）—— 只保住事件循环，**线程杀不掉**；而
    `{"a": "${'a' * (10**8 if true else 1)}"}` 的编译期常量折叠**真的会执行**，
    实测 558ms / 峰值 +350MB，40 个并发就能把父进程 OOM。
    现在：async 端点 + `run_render(render_isolated, {"op": "validate", ...})`。
    """
    import ast
    import inspect
    import textwrap

    from app.routers import template_tools

    tree = ast.parse(textwrap.dedent(inspect.getsource(template_tools.validate)))
    calls = {
        n.func.id for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "run_render" in calls, "校验没走渲染池"
    direct = calls & {"find_syntax_error", "_walk_validate", "compile_expression"}
    assert not direct, f"端点在进程内编译了：{sorted(direct)}"


@pytest.mark.asyncio
async def test_validate_skips_very_large_template_with_warning(session):
    """超过上限的模板：**跳过**静态校验并给 warning（不报错、不影响渲染/保存）。

    上限的意义是别让一个请求把线程池 worker 占住几秒；它是编辑器的**辅助**接口，
    渲染路径完全不依赖它。
    """
    from app.routers.template_tools import VALIDATE_MAX_CHARS

    headers = await _auth_headers(session)
    tpl = '{"a": "' + "x" * (VALIDATE_MAX_CHARS + 1) + '"}'
    async with await _client() as c:
        r = await c.post("/api/v1/template/validate", headers=headers,
                         json={"template": tpl, "mode": "json"})
    body = r.json()
    assert body["ok"] is True, body
    assert [i["code"] for i in body["issues"]] == ["template_too_large"]
    assert body["issues"][0]["level"] == "warning"
    # 反方向：刚好在上限内的正常模板照旧校验
    async with await _client() as c:
        r = await c.post("/api/v1/template/validate", headers=headers,
                         json={"template": '{"a": ,}', "mode": "json"})
    assert [i["code"] for i in r.json()["issues"]] == ["json_expecting_value"]
    # ⚠️ **边界样本**（2026-10-17 第 6 轮守卫质量审计 F3）：把判据从 `>` 改成 `>=`
    # 时，原来那组用例全绿 —— 恰好等长的模板会静默从"正常校验"变成"跳过 + warning"。
    _edge = '{"a": "' + "x" * (VALIDATE_MAX_CHARS - len('{"a": ""}')) + '"}'
    assert len(_edge) == VALIDATE_MAX_CHARS
    async with await _client() as c:
        r = await c.post("/api/v1/template/validate", headers=headers,
                         json={"template": _edge, "mode": "json"})
    assert [i["code"] for i in r.json()["issues"]] == [], r.json()


# ---------------------------------------------------------------------------
# 第 6 轮审计 F7 / F8：编辑器端点（`/template/validate`）也要报"引擎静默丢东西"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tpl,codes", [
    ('{"$then": 1, "a": 2}', ["orphan_branch_key"]),
    ('{"$then": {"secret": 1}}', ["orphan_branch_key"]),
    ('{"$else": 1, "a": 2}', ["orphan_branch_key"]),
    ('{"a": 2, "$set": {"x": 1}}', ["set_not_first"]),
    # lint 侧早就有"指令与兄弟键并列 → 兄弟被静默丢掉"，validate 侧一直没有 →
    # **编辑器里看不到红线**，只有 AI 生成回路才拦（F8）
    ('{"a": 1, "$if": "true", "$then": 2}', ["sibling_key_dropped"]),
    ('{"a": 1, "$raw": {"b": 2}}', ["sibling_key_dropped"]),
])
def test_validate_reports_silently_dropped_directives(tpl: str, codes: list[str]) -> None:
    """`_walk_validate` 必须报出引擎会**静默丢掉**的那三类（F7/F8）。

    ⚠️ 编辑器只跑 `/template/validate`（`ExampleEditor.vue`）—— lint 侧有的规则
    validate 侧没有，用户就在编辑器里看不到任何提示。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == codes, f"{tpl} -> {[(i.code, i.path) for i in issues]}"


@pytest.mark.parametrize("tpl,codes", [
    ('{"$switch": [{"$set": {"a": 1}, "$if": "true", "$then": "${a}"}]}',
     ["set_in_switch_branch"]),
    # ⚠️ 分支里 `$set` 非首位时**只能报一条**（第 7 轮审计 ④）：既报
    # `set_in_switch_branch` 又报 `set_not_first` 会让前端画两个重叠 marker。
    ('{"$switch": [{"$if": "true", "$set": {"a": 1}, "$then": 1}]}',
     ["set_in_switch_branch"]),
])
def test_validate_reports_set_inside_a_switch_branch(tpl: str, codes: list[str]) -> None:
    """`$switch` 分支里的 `$set` 不生效 —— validate 侧也要报，且只报一条。"""
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == codes, f"{tpl} -> {[(i.code, i.path) for i in issues]}"


def test_validate_never_reports_the_same_issue_twice() -> None:
    """同一个缺陷**不许报两条**（第 7 轮审计 ②）。

    ⚠️ `$switch` 分支子树曾被 walk **两遍**（新加的"分支本身过一遍" + 既有的"逐键过一遍"）
    → 路径与 code 都相同，前端 Monaco 画两个重叠 marker、面板计数翻倍。同样地，分支的
    `$if` 条件曾从父层以 `$.$if` 这个**指不到位置**的路径再报一遍。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    for tpl in ('{"$switch": [{"$if": "x==1", "$then": {"v": "${faker.name}"}}]}',
                '{"$switch": [{"$if": "faker.name", "$then": 1}]}',
                '{"$switch": [{"$if": "1", "$then": {"a": "${faker.nosuch}"}}]}'):
        issues: list = []
        _walk_validate(_json.loads(tpl), "$", issues)
        pairs = [(i.code, i.path) for i in issues]
        assert len(pairs) == len(set(pairs)), f"{tpl} 报了重复项：{pairs}"
        assert all(p != "$.$if" for _, p in pairs), f"{tpl} -> {pairs}"


@pytest.mark.parametrize("tpl", [
    '{"$if": "true", "$then": 1}',
    '{"$set": {"x": 1}, "a": "${x}"}',
    '{"$switch": [{"$if": "1", "$then": 2}, {"$else": 3}]}',
    '{"$switch": [{"$if": "1", "$then": {"$set": {"a": 1}, "v": "${a}"}}]}',
])
def test_validate_does_not_flag_legitimate_shapes(tpl: str) -> None:
    """反方向：合法的 `$if`/`$then`、首位 `$set`、分支里的 `$else` 不许被误伤。

    ⚠️ 第一版把 lint 侧的**递归**扫描器当节点级判据用，实测同一个缺陷报两条、
    且 `path` 全指向根（`$.$else` + `$.$switch[0].$then.$else`）—— 所以这三条判据
    在 validate 侧必须是**浅判据**。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == [], f"{tpl} -> {[(i.code, i.path) for i in issues]}"


def test_validate_skips_raw_siblings_like_lint_does() -> None:
    """`$raw` 节点的**兄弟子树**整个不求值 —— validate 要与 lint 同口径（第 8 轮审计 ⑤）。

    ⚠️ 第 7 轮只给 lint 侧的两个扫描器加了 `$raw` 跳过，validate 侧没加 →
    `{"x": {"$then": 1}, "$raw": 1}` 上 lint 说 A、validate 说 B，而**引擎 200** ——
    编辑器为一份能跑通的模板画红线。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate
    from app.services.ai_assist import lint_template

    tpl = '{"x": {"$then": 1}, "$raw": 1}'
    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == ["sibling_key_dropped"], (
        f"validate 与 lint 不同口径：{[(i.code, i.path) for i in issues]}"
    )
    assert lint_template(tpl) == "[lint_if_sibling_keys] 指令与普通键并列（`x`）：引擎遇到 "\
        "`$raw` 会**直接返回它的结果**，同一对象里的其它键被**静默丢掉**且不报错。"\
        "正确写法：把要保留的键移出这个对象（`$raw` 的分支节点里），或让整个对象就只有 `$raw`。"


@pytest.mark.parametrize("tpl", [
    '{"$switch": [{"$set": 1, "$if": "true", "$then": 2}]}',
    '{"$switch": [{"$if": "true", "$set": {"x": 1}, "$then": 2}]}',
])
def test_switch_branch_set_reports_exactly_one_issue(tpl: str) -> None:
    """分支里的 `$set` **只报一条**（第 8 轮审计 ④）。

    ⚠️ 第 7 轮的去重只压掉了 `set_not_first`，没压 `set_must_be_dict` —— 于是
    `{"$switch":[{"$set": 1, …}]}` 同一 path 报两条，前端画两个重叠 marker。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == ["set_in_switch_branch"], (
        f"{tpl} -> {[(i.code, i.path) for i in issues]}"
    )


@pytest.mark.parametrize("tpl", [
    '{"$raw": 1, "$if": "1 == == 2"}',          # $raw 旁的死条件
    '{"$raw": 1, "$if": 1}',                     # $raw 旁的字面量
    '{"a": {"$raw": 1, "$if": "1 == == 2"}}',    # 嵌套
])
def test_raw_short_circuits_the_if_condition_check(tpl: str) -> None:
    """`$raw` 在同一个对象里时，`$if` 是**死条件**，validate 不许报（第 9 轮自查）。

    ⚠️ 引擎遇 `$raw` **立刻返回它的值**、根本不会看 `$if`（实测
    `{"$raw": 1, "$if": "1 == == 2"}` → `1`，200）—— 扫这个死条件是误报。
    lint 侧的 `_iter_if_conditions` 早就跳过了 `$raw` 节点，两侧口径要一致。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == [], f"{tpl} -> {[(i.code, i.path) for i in issues]}"


def test_if_literal_value_is_a_warning_not_an_error() -> None:
    """`$if` 字面量 → **warning**（不是 error）—— 不依赖 DB 的判据守卫（第 9 轮自查）。

    ⚠️ 端点那条测试要 DB；这条直接钉 `_walk_validate` 的 level 与 code，变异验证才干净。
    引擎把非字符串 `$if` 当字面量真值处理（`1`/`true` 真，`0`/`null`/`[]` 假，全部 200），
    所以报 error 会让能跑的模板被标红。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads('{"$if": 1, "$then": 2}'), "$", issues)
    assert [(i.level, i.code) for i in issues] == [("warning", "if_literal_value")], (
        f"{[(i.level, i.code) for i in issues]}"
    )
    # 反方向：字符串条件不报
    issues2: list = []
    _walk_validate(_json.loads('{"$if": "true", "$then": 2}'), "$", issues2)
    assert issues2 == []


def test_live_if_condition_is_still_checked() -> None:
    """反方向：没有 `$raw` 时，`$if` 的条件照旧要校（别把上面那条放宽成"不校条件"）。"""
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads('{"$if": "1 == == 2", "$then": 1}'), "$", issues)
    assert [i.code for i in issues] == ["expression_syntax"], (
        f"{[(i.code, i.path) for i in issues]}"
    )


@pytest.mark.parametrize("tpl,codes", [
    # ⚠️ 引擎的 `_reject_unknown_dollar_keys` 跑在 `$raw` 短路**之前** → 这两条引擎会 500，
    # validate 必须报（第 11 轮审计 ②：我上一轮把早退挪到最前面时把它们一起跳过了）。
    ('{"$raw": 1, "$sst": 2}', ["unknown_directive"]),
    ('{"$raw": 1, "$repeat": 3}', ["repeat_misplaced"]),
    ('{"$raw": 1, "$sst": 2, "a": 3}', ["unknown_directive", "sibling_key_dropped"]),
    # 反方向：`$raw` 并列时那些**形状类**判据是死判据（引擎根本不看），不许报
    ('{"$raw": 1, "$if": "1 == == 2"}', []),
    ('{"$raw": 1, "$switch": "notalist"}', []),
    ('{"$raw": 1, "$then": 2}', []),
    ('{"$raw": 1, "a": 2}', ["sibling_key_dropped"]),
])
def test_raw_sibling_keeps_own_key_checks_only(tpl: str, codes: list[str]) -> None:
    """`$raw` 并列时：**本节点自己的键**照旧要查，形状类判据才跳过（第 11 轮审计 ②）。"""
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == codes, f"{tpl} -> {[(i.code, i.path) for i in issues]}"


def test_lint_and_validate_agree_on_raw_with_unknown_directive() -> None:
    """`$raw` + 未知指令：lint 与 validate 都要报（引擎 500，不许双双静默）。

    ⚠️ `json_ast.find_unknown_directives` 原来也是 `if "$raw" in node: return found` ——
    把本节点自己的键一起跳过了。第 11 轮改成"只跳过 `$raw` 的值"。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate
    from app.services.ai_assist import lint_template

    tpl = '{"$raw": 1, "$sst": 2}'
    assert lint_template(tpl), "lint 对 `$raw` 旁的未知指令静默了"
    issues: list = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert [i.code for i in issues] == ["unknown_directive"]
    # 反方向：`$raw` 的**值**里是数据，两侧都不许报
    assert lint_template('{"$raw": {"$swtich": 1}}') is None


@pytest.mark.asyncio
async def test_validate_repeat_without_template_element(session):
    """`["${repeat(2)}"]` 缺模板元素：引擎 500，静态必须报（第 15 轮审计 P3-10）。

    原来 `_walk_validate` 对数组只递归，不判这条 → 编辑器一条红线都不画，
    而真跑抛 `repeat_missing_template`。
    """
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"a": ["${repeat(2)}"]}', "mode": "json"},
        )
        ok = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"a": ["${repeat(2)}", 1]}', "mode": "json"},
        )
    assert any(i["code"] == "repeat_missing_template" for i in r.json()["issues"])
    assert not any(
        i["code"] == "repeat_missing_template" for i in ok.json()["issues"]
    )


# ---------------------------------------------------------------------------
# 预览的**进程隔离**（2026-10-17 第 15 轮审计的同一个洞）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_renders_in_subprocess(session, monkeypatch):
    """预览的渲染必须在**子进程**里，不许在进程内调 `render_json`/`render_text`。

    守卫方式：把父进程的两个渲染函数换成一调就炸，预览仍能出结果 ⇒ 走的是子进程。
    （spawn 子进程重新 import 模块，不受 monkeypatch 影响。）
    """
    from app.routers import template_tools as tt

    def _boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("预览在进程内渲染了")

    monkeypatch.setattr(tt, "render_json", _boom)
    monkeypatch.setattr(tt, "render_text", _boom)

    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={"template": '{"x": "${1+1}"}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is True, body
    assert body["output"] == '{"x": 2}'


@pytest.mark.asyncio
async def test_preview_bomb_is_killed_and_does_not_block_event_loop(session, monkeypatch):
    """预览炸弹：到点 kill 子进程，且事件循环全程可响应。

    `${faker.lexify('?'*10000000)}` 实测 6.0 s（全程持 GIL）；`run_render` 的线程池
    只保住事件循环、**杀不掉**线程，只有进程边界能中止。
    """
    import asyncio
    import time

    from app.services import render_isolated as ri

    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 1.0)
    headers = await _auth_headers(session)
    ticks = 0

    async def _heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    async with await _client() as c:
        hb = asyncio.create_task(_heartbeat())
        try:
            t0 = time.perf_counter()
            r = await c.post(
                "/api/v1/template/preview",
                headers=headers,
                json={"template": '{"a": "${faker.lexify(\'?\'*10000000)}"}',
                      "mode": "json"},
            )
            elapsed = time.perf_counter() - t0
        finally:
            hb.cancel()
    body = r.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "render_timeout", body
    assert elapsed < 5.0, f"没有被硬超时中止（{elapsed:.1f}s）"
    assert ticks >= 5, f"事件循环被占住了（1s 内只跳了 {ticks} 次）"


@pytest.mark.asyncio
async def test_try_runs_in_subprocess(session, monkeypatch):
    """`/template/try` 的求值也必须在子进程里（表达式是任意用户输入）。"""
    from app.routers import template_tools as tt

    def _boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("try 在进程内求值了")

    monkeypatch.setattr(tt, "eval_expression", _boom)
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/try",
            headers=headers,
            json={"expression": "1 + 2"},
        )
    body = r.json()
    assert body["ok"] is True, body
    assert body["value"] == 3


@pytest.mark.asyncio
async def test_try_bomb_is_killed_and_does_not_block_event_loop(session, monkeypatch):
    """try 炸弹：到点 kill 子进程，事件循环全程可响应。"""
    import asyncio
    import time

    from app.services import render_isolated as ri

    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 1.0)
    headers = await _auth_headers(session)
    ticks = 0

    async def _heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    async with await _client() as c:
        hb = asyncio.create_task(_heartbeat())
        try:
            t0 = time.perf_counter()
            r = await c.post(
                "/api/v1/template/try",
                headers=headers,
                json={"expression": "faker.lexify('?'*10000000)"},
            )
            elapsed = time.perf_counter() - t0
        finally:
            hb.cancel()
    body = r.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "render_timeout", body
    assert elapsed < 5.0, f"没有被硬超时中止（{elapsed:.1f}s）"
    assert ticks >= 5, f"事件循环被占住了（1s 内只跳了 {ticks} 次）"


def test_preview_ctx_payload_covers_build_default_context_signature():
    """`_ctx_payload` 必须覆盖 `build_default_context` 的**全部** keyword-only 参数。

    单一真源的盲区：`ctx` 从 payload 派生之后，"父/子 ctx 不一致"消失了，但如果
    `build_default_context` 新增一个参数而 `_ctx_payload` 没跟上，**两侧会一起静默
    丢掉它**（预览和真跑都少一个字段，测试全绿）。所以要对**签名**比，而不是对副本比。
    `vars` 例外：它由 `_build_ctx_with_vars` 按需补进 payload。
    """
    import inspect

    from app.routers.template_tools import _RequestCtx, _ctx_payload
    from app.template.context import build_default_context

    sig = inspect.signature(build_default_context)
    expected = {
        name for name, p in sig.parameters.items()
        if p.kind is inspect.Parameter.KEYWORD_ONLY
    }
    keys = set(_ctx_payload(_RequestCtx()))
    missing = expected - keys - {"vars"}
    assert not missing, f"_ctx_payload 漏了 {sorted(missing)}"
    # ⚠️ **反向也要查**（第 89 轮审计 N7-2）：原来只查「漏」（expected - keys），
    # 于是 `_ctx_payload` 多出一个签名里**不存在**的参数时无人发现 ——
    # `build_default_context(**payload)` 会 TypeError → 预览/试跑全 500，
    # 而这条用例仍然绿着放行（实测在 03a7448 上就是如此）。
    extra = keys - expected - {"vars"}
    assert not extra, f"_ctx_payload 多了签名外的参数 {sorted(extra)}（build_default_context 会 TypeError → 500）"


def test_referenced_vars_by_ns_is_linear_on_pathological_template():
    """预览的变量引用提取也不许退化成 O(n²)（第 16 轮审计 P1-1）。

    原实现用 `\\$\\{(.*?)\\}` 正则：64KB 的 `"${"*k` 实测 5.9s，且这段在
    `preview()` / `try_expression()` 的 async 上下文里**同步**跑。
    """
    import time

    from app.routers.template_tools import _referenced_vars_by_ns

    s = "${" * 32000                       # 64KB
    t0 = time.perf_counter()
    out = _referenced_vars_by_ns(s)
    dt = time.perf_counter() - t0
    assert dt < 1.0, f"提取退化了：64KB 用了 {dt:.2f}s（旧实现 5.9s）"
    assert out == {"global": set(), "interface": set()}
    # 反方向：正常模板仍按命名空间分组
    assert _referenced_vars_by_ns(
        '{"a": "${vars.global.x}", "b": "${vars.interface.y}", "c": "${vars.global.x}"}'
    ) == {"global": {"x"}, "interface": {"y"}}


@pytest.mark.asyncio
async def test_validate_bomb_is_killed_and_does_not_block_event_loop(session, monkeypatch):
    """校验炸弹：编译期常量折叠被执行 → 到点 kill 子进程，事件循环全程可响应。

    `${'a' * (10**8 if true else 1)}` 实测 558ms / +350MB；把硬超时压到 0.3s，
    让"被 kill"这条路径可测。端点契约仍是 200 + error 级 issue。
    """
    import asyncio
    import time

    from app.services import render_isolated as ri

    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 0.3)
    headers = await _auth_headers(session)
    ticks = 0

    async def _heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    async with await _client() as c:
        hb = asyncio.create_task(_heartbeat())
        try:
            t0 = time.perf_counter()
            r = await c.post(
                "/api/v1/template/validate",
                headers=headers,
                json={"template": '{"a": "${\'a\' * (10**8 if true else 1)}"}',
                      "mode": "json"},
            )
            elapsed = time.perf_counter() - t0
        finally:
            hb.cancel()
    body = r.json()
    assert r.status_code == 200, body
    assert body["ok"] is False, body
    assert [i["code"] for i in body["issues"]] == ["render_timeout"], body
    assert elapsed < 5.0, f"没有被硬超时中止（{elapsed:.1f}s）"
    assert ticks >= 5, f"事件循环被占住了（0.3s 内只跳了 {ticks} 次）"


@pytest.mark.asyncio
async def test_validate_does_not_false_positive_on_unclosed_dollars(session):
    """大量未闭合 `${` 不该让校验**误报**（第 18 轮审计 P2-3）。

    上一版预算截断时会给 `template_scan_truncated` 并中止 —— 而 10KB 模板里
    5 个字面 `${` 就能触发（误伤）。栈式扫描下它是普通文本，校验正常完成。
    """
    headers = await _auth_headers(session)
    tpl = "${" * 67 + "${1+1}"
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate", headers=headers,
            json={"template": tpl, "mode": "text"},
        )
    body = r.json()
    assert body["ok"] is True, body
    assert not any(i["code"] == "template_scan_truncated" for i in body["issues"])


# ---------------------------------------------------------------------------
# 渲染前必须释放 DB 连接（2026-10-18 并发实测）
# ---------------------------------------------------------------------------
#
# 背景：预览先读库（用户、项目 locale、成员闸、变量表），再 `await run_render`。
# SQLAlchemy 的 autobegin 会把连接占到 session 关闭；而渲染可能排队 3s + 执行
# 15s。连接池只有 5+10，15 个在途预览就能把全站 DB 接口拖住。
#
# 判别力：删掉 preview/try 里的 `await session.close()`，这两条都会红
# （`in_transaction()` 在渲染期间为 True）。

@pytest.mark.asyncio
async def test_preview_releases_db_connection_before_render(session, monkeypatch):
    from app.db import SessionLocal, get_session
    from app.routers import template_tools as tt

    headers = await _auth_headers(session)
    holder: dict[str, object] = {}
    captured: dict[str, bool] = {}

    async def _fake_get_session():
        async with SessionLocal() as s:
            holder["s"] = s
            yield s

    async def _fake_run_render(fn, payload, **kwargs):
        captured["in_transaction"] = holder["s"].in_transaction()
        return ("rendered", "text")

    app.dependency_overrides[get_session] = _fake_get_session
    monkeypatch.setattr(tt, "run_render", _fake_run_render)
    try:
        async with await _client() as c:
            r = await c.post(
                "/api/v1/template/preview",
                headers=headers,
                json={"template": "hello", "mode": "text"},
            )
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert r.status_code == 200, r.text
    assert r.json()["output"] == "rendered"
    assert captured["in_transaction"] is False, "预览在渲染期间仍占着 DB 连接"


@pytest.mark.asyncio
async def test_try_releases_db_connection_before_render(session, monkeypatch):
    from app.db import SessionLocal, get_session
    from app.routers import template_tools as tt

    headers = await _auth_headers(session)
    holder: dict[str, object] = {}
    captured: dict[str, bool] = {}

    async def _fake_get_session():
        async with SessionLocal() as s:
            holder["s"] = s
            yield s

    async def _fake_run_render(fn, payload, **kwargs):
        captured["in_transaction"] = holder["s"].in_transaction()
        return {"ok": True, "value": 2, "type": "int"}

    app.dependency_overrides[get_session] = _fake_get_session
    monkeypatch.setattr(tt, "run_render", _fake_run_render)
    try:
        async with await _client() as c:
            r = await c.post(
                "/api/v1/template/try",
                headers=headers,
                json={"expression": "1+1"},
            )
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert r.status_code == 200, r.text
    assert captured["in_transaction"] is False, "试运行在渲染期间仍占着 DB 连接"


# ---------------------------------------------------------------------------
# 模板工具接口的按用户限流（2026-10-18 并发实测）
# ---------------------------------------------------------------------------
#
# 阈值默认 600/minute：编辑器每次 debounce（400ms）发 preview + validate 两个
# 请求，理论上限约 300/min，留一倍余量。preview / validate / try 共用一个桶，
# 不能靠换端点绕过。

@pytest.mark.asyncio
async def test_template_rate_limit_blocks_after_threshold(monkeypatch):
    from types import SimpleNamespace

    from app import ratelimit
    from app.config import get_settings
    from app.errors import AppError

    monkeypatch.setattr(get_settings(), "template_rate_limit", "2/minute")
    ratelimit._LIMITER.reset()
    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers={})
    user = SimpleNamespace(id=424242)
    try:
        await ratelimit.template_rate_limit(req, user)
        await ratelimit.template_rate_limit(req, user)
        with pytest.raises(AppError) as ei:
            await ratelimit.template_rate_limit(req, user)
        assert ei.value.code == "rate_limited"
        assert ei.value.status == 429
    finally:
        ratelimit._LIMITER.reset()


@pytest.mark.asyncio
async def test_template_tools_share_one_rate_limit_bucket(session, monkeypatch):
    """preview / validate / try 共用一个桶：换端点不能绕过限流。"""
    from app import ratelimit
    from app.config import get_settings

    headers = await _auth_headers(session)
    monkeypatch.setattr(get_settings(), "template_rate_limit", "1/minute")
    ratelimit._LIMITER.reset()
    try:
        async with await _client() as c:
            r1 = await c.post(
                "/api/v1/template/preview",
                headers=headers,
                json={"template": "hello", "mode": "text"},
            )
            # 换到 validate：同一个桶已用完，必须 429
            r2 = await c.post(
                "/api/v1/template/validate",
                headers=headers,
                json={"template": "hello", "mode": "text"},
            )
    finally:
        ratelimit._LIMITER.reset()

    assert r1.status_code == 200, r1.text
    assert r2.status_code == 429, r2.text
    assert r2.json()["error"] == "rate_limited"


@pytest.mark.asyncio
async def test_preview_invalid_session_version_gets_401(session):
    """会话版本不符（单点登录被挤下线）→ 401，不是被中间件吞成别的码。

    实测（2026-10-18）：错误码是 401 unauthorized，文案"登录态已失效"。
    这条钉住它，防止限流依赖或 body 中间件把鉴权失败改写成别的响应。
    """
    from sqlalchemy import update

    from app.models.user import User

    headers = await _auth_headers(session)
    # 库里把会话版本抬到 9，token 里的 sv 仍是 0 → 不匹配
    await session.execute(
        update(User).where(User.username == "tester").values(session_version=9)
    )
    await session.commit()
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={"template": "x", "mode": "text"},
        )
    assert r.status_code == 401, r.text
    assert r.json()["error"] == "unauthorized"


@pytest.mark.asyncio
async def test_template_rate_limit_zero_means_unlimited(monkeypatch):
    """`0/minute` = **关闭限流**，不是 1/minute（同 `template_max_body_mb` 的 0=off 约定）。

    2026-10-18 对抗审计 P1-5：`_parse` 走 `max(1, limit)`，`0/minute` 变成
    1/minute —— 运维想临时关限流，结果全站每分钟只放过 1 个请求，编辑器完全不可用。
    这条钉住"0 = 关闭"这个约定（运维在压测/内网可信环境会这么用）。
    """
    from app import ratelimit
    from app.config import get_settings
    from app.errors import AppError

    monkeypatch.setattr(get_settings(), "template_rate_limit", "0/minute")
    ratelimit._LIMITER.reset()
    # 复用一个与其它测试不同的 key，避免窗口串扰
    key = "template:zero-test"
    try:
        # 0 = 关闭：连打三次都必须放行
        for i in range(3):
            assert ratelimit._check_template_limit(key, "0/minute") is True, f"第 {i+1} 次被拒"
    finally:
        ratelimit._LIMITER.reset()


@pytest.mark.asyncio
async def test_template_rate_limit_invalid_spec_raises_not_silently_degrades(monkeypatch):
    """非法限流表达式必须**响亮失败**，不许静默回落到 10/minute。

    审计实测的静默回落（都不抛错、都不日志）：
        'abc' -> 10/minute      '' -> 10/minute
        '1e3/minute' -> 10/minute   ← 配置写 1000，实际生效 10
        '-5/second' -> 1/second

    `1e3` 这类尤其隐蔽：`int('1e3')` 抛 ValueError → 落回默认 10，
    而运维以为配的是 1000。改为显式抛错，让它在测试/启动期就暴露。
    """
    from app.ratelimit import _parse_template_limit
    import pytest as _pytest

    # ⚠️ `0/minute` **不**在应抛错之列：它是"关闭限流"的合法写法（上一条测的）。
    # 这里只收真正非法的形态。
    for bad in ("abc", "", "-5/second", "1e3/minute", "10/day", "600", "1.5/minute"):
        with _pytest.raises(ValueError):
            _parse_template_limit(bad)
    # 0 合法且语义是"关闭"
    assert _parse_template_limit("0/minute") == (0, 60.0)
    # 合法值原样通过
    assert _parse_template_limit("600/minute") == (600, 60.0)
    assert _parse_template_limit("5/second") == (5, 1.0)
    assert _parse_template_limit("100/hour") == (100, 3600.0)


# ---------------------------------------------------------------------------
# 预览与真跑必须同语义（第 85 轮审计 A，严重）
#
# 真跑 `render_body_with_fallback` 在文本回退时还有「指令键泄漏守卫」，
# 而预览原来直接 `render_text`，少了这道守卫 →
# `{"a": ${1}, "$if": "false", "$then": {...}}` 预览 ok + 输出合法 JSON，
# 真跑 500。前端据此抑制红线 → 用户看到 0 报错、保存后真跑 500。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "template",
    [
        '{"a": ${1}, "$if": "false", "$then": {"secret": 1}}',  # 指令键泄漏
        '\ufeff{"a": 1}',                                        # BOM（Python json 拒绝）
        '{"a": 1 "b": 2}',                                       # 缺逗号
        '{"a": 1,}',                                             # 尾逗号
        '{"a": 1',                                               # 截断
    ],
)
def test_preview_fails_where_real_run_fails(template):
    """这些模板真跑都会 500，预览也必须失败（不能返回 ok 骗前端）。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError):
        _render_preview_sync(template, build_default_context(), "json", "auto")


def test_preview_still_ok_for_bare_placeholder():
    """引号外的普通占位符：预览 ok 且走 JSON 模式（与真跑 200 一致）。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    out, mode = _render_preview_sync('{"a": ${1+1}}', build_default_context(), "json", "auto")
    assert mode == "json"
    assert out == '{"a": 2}'


# ---------------------------------------------------------------------------
# D1（第 86 轮审计，严重）：预览必须按**示例真实格式**判定，而不是内容嗅探
#
# 真跑的 is_json_mode 来自 Content-Type；预览原来用 _detect_mode 嗅探内容。
# 于是「JSON 示例 + body 不以 { 开头」（如前面误粘一个字母）预览走 text、
# 真跑走 JSON+守卫 → 预览 ok 但真跑 500，且 validate 0 条 → 前端 0 红线。
# ---------------------------------------------------------------------------


def test_preview_with_is_json_true_rejects_text_looking_directive_leak():
    """is_json=True（JSON 示例）时，即使 body 不以 { 开头，也必须与真跑同失败。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    tpl = 'x {"a": ${1}, "$if": "true", "$then": {"secret": 1}}'
    with pytest.raises(TemplateRenderError):
        _render_preview_sync(tpl, build_default_context(), "text", "auto", True)


def test_preview_with_is_json_none_keeps_old_sniffing_behavior():
    """不传 is_json（向后兼容）时，仍按内容嗅探：同一条模板走 text 不报错。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    tpl = 'x {"a": ${1}, "$if": "true", "$then": {"secret": 1}}'
    out, mode = _render_preview_sync(tpl, build_default_context(), "text", "auto", None)
    assert mode == "text"
    assert out.startswith("x {")


def test_preview_is_json_false_uses_text_semantics():
    """纯文本示例（is_json=False）：`$if` 就是字面量，不该被守卫拦。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    out, mode = _render_preview_sync('hello ${1+1} {"$if": 1}', build_default_context(), "text", "auto", False)
    assert mode == "text"
    assert "hello 2" in out


# ---------------------------------------------------------------------------
# N1（第 87 轮审计）：asset 格式预览必须与真跑同语义 —— 不渲染、只严格解析
# ---------------------------------------------------------------------------


def test_preview_asset_format_accepts_static_ref():
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    out, mode = _render_preview_sync("asset:12", build_default_context(), "text", "auto", False, "asset")
    assert out == "asset:12"
    assert mode == "asset"


# ⚠️ 空 body **不在**这里（第 88 轮审计 N6-3）：真跑 `if not raw_body` 短路在
# asset 解析之前 → 200 空体；预览也短路。空 body 由
# `test_preview_endpoint_asset_empty_body_is_ok` 单独覆盖。
@pytest.mark.parametrize("body", ["asset:${1+1}", "asset:0", "asset:12 后面还有字", "asset:abc"])
def test_preview_asset_format_rejects_non_static(body):
    """插值/非法引用在真跑会 500，预览也必须失败（否则 0 红线、真跑 500）。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(body, build_default_context(), "text", "auto", False, "asset")
    assert ei.value.code == "invalid_asset_body"


# ---------------------------------------------------------------------------
# N2（第 87 轮审计）：_tree_has_directive_keys 必须有深度守卫
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("depth", [200, 990, 1200])
def test_deep_nesting_reports_friendly_error_not_recursion(depth):
    """超深嵌套要报 `nesting_limit_exceeded`，不能是 RecursionError/render_worker_error。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    tpl = '{"a":' * depth + "${1+1}" + "}" * depth
    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(tpl, build_default_context(), "json", "auto", True)
    assert ei.value.code == "nesting_limit_exceeded", ei.value.code


# ---------------------------------------------------------------------------
# N6-1（第 88 轮审计）：端点层必须把 is_json / format 透传到渲染层
# 之前的新测试都直调 `_render_preview_sync`，删掉端点里的字段传递也全绿。
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_endpoint_passes_format_for_asset(session):
    """端点层传 format=asset 时，`asset:${1+1}` 必须失败（与真跑 500 一致）。"""
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={"template": "asset:${1+1}", "mode": "auto", "format": "asset"},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False, body
    assert body["error"]["code"] == "invalid_asset_body", body


@pytest.mark.asyncio
async def test_preview_endpoint_asset_empty_body_is_ok(session):
    """asset + 空 body：真跑是 200 空体（短路在解析之前），预览也必须 ok。"""
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={"template": "", "mode": "auto", "format": "asset"},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True, body


@pytest.mark.asyncio
async def test_preview_endpoint_is_json_flag_forces_json_semantics(session):
    """端点层传 is_json=true 时，不以 `{` 开头的指令泄漏模板必须失败。"""
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=headers,
            json={
                "template": 'x {"a": ${1}, "$if": "true", "$then": {"s": 1}}',
                "mode": "auto",
                "is_json": True,
            },
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False, body
    assert body["error"]["code"].startswith("json_"), body


# ---------------------------------------------------------------------------
# N7-5（第 89 轮审计）：CT → is_json 必须由后端按真跑规则推算
# 前端自算对不齐「CT 是模板」「CT 空串」「CT 行被禁用」等边界。
# ---------------------------------------------------------------------------


def test_is_json_derived_from_static_response_header():
    from app.routers.template_tools import _is_json_from_response_headers
    from app.template.context import build_default_context

    ctx = build_default_context()
    assert _is_json_from_response_headers(None, {"Content-Type": "text/plain"}, ctx) is False
    assert _is_json_from_response_headers(None, {"content-type": "Application/JSON; charset=utf-8"}, ctx) is True


def test_is_json_derived_skips_disabled_header():
    """`enabled: false` 的 CT 行真跑会跳过 → 回落 JSON。"""
    from app.routers.template_tools import _is_json_from_response_headers
    from app.template.context import build_default_context

    ctx = build_default_context()
    # 全禁用 → 返回 None，由调用方按 `response_format` 派发（不是硬回落 JSON）
    assert _is_json_from_response_headers(
        None, {"Content-Type": {"value": "text/plain", "enabled": False}}, ctx
    ) is None


def test_is_json_derived_from_empty_header_value():
    """空串 CT → 真跑 `str(v) or "application/json"` 回落 JSON。"""
    from app.routers.template_tools import _is_json_from_response_headers
    from app.template.context import build_default_context

    assert _is_json_from_response_headers(None, {"Content-Type": ""}, build_default_context()) is True


def test_is_json_derived_respects_known_gate_for_templates():
    """CT 是模板时**必须走真跑的 known-gate**（第 91 轮审计 N8-1）。

    真跑只渲染「占位符全是已知命名空间/函数」的头；`${"application/json"}` 这种
    字面量表达式被判「不需要渲染」，按**原文**下发 → 不是 json。
    上一版我无条件 render_text，把字面量渲染成了 application/json → 假红回归。
    """
    from app.routers.template_tools import _is_json_from_response_headers
    from app.template.context import build_default_context

    ctx = build_default_context()
    assert _is_json_from_response_headers(None, {"Content-Type": '${"application/json"}'}, ctx) is False
    assert _is_json_from_response_headers(None, {"Content-Type": '${"text/plain"}'}, ctx) is False


def test_is_json_derived_returns_none_without_ct():
    from app.routers.template_tools import _is_json_from_response_headers
    from app.template.context import build_default_context

    assert _is_json_from_response_headers(None, {}, build_default_context()) is None
    assert _is_json_from_response_headers(None, {"X-Other": "1"}, build_default_context()) is None


# ---------------------------------------------------------------------------
# 第 92 轮自查：`_project_global_headers` 必须先过成员闸
# `project_id` 是客户端传的；变量那条路径有 `_may_read_project_vars`，
# 响应头这条同样不能留越权面（哪怕只泄漏 1 bit 的 is_json）。
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_project_global_headers_requires_membership(session):
    from app.models.project import Project
    from app.routers.template_tools import _project_global_headers

    owner = User(username="gh-owner", password_hash=hash_password("p"))
    stranger = User(username="gh-stranger", password_hash=hash_password("p"))
    session.add_all([owner, stranger])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(stranger)

    proj = Project(
        code="gh-proj", name="gh-proj", owner_id=owner.id,
        global_headers={"Content-Type": "text/plain", "X-Secret": "s3cr3t"},
    )
    session.add(proj)
    await session.commit()
    await session.refresh(proj)

    # 非成员 → 拿不到（降级为空 dict，不抛错）
    assert await _project_global_headers(session, stranger, proj.id) == {}
    # 成员（owner）→ 能拿到
    got = await _project_global_headers(session, owner, proj.id)
    assert got.get("Content-Type") == "text/plain"
    # project_id 为 None → 空
    assert await _project_global_headers(session, owner, None) == {}
