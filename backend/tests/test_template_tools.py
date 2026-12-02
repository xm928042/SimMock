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
from sqlalchemy import select

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password


async def _auth_headers(session) -> dict[str, str]:
    """造一个 user 并返回 Authorization 头。

    幂等：同一测试里要发多次请求（例如断 `is_json` 覆盖的两个方向）时会重复
    调用，直接 insert 会撞 `ix_simmock_users_username`（唯一索引）。
    """
    u = (
        await session.execute(select(User).where(User.username == "tester"))
    ).scalar_one_or_none()
    if u is None:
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


def test_validate_reports_duplicate_json_keys() -> None:
    """同一对象内重复键 → warning（引擎只保留最后一个，前面的值是死内容）。

    2026-11-08 用户实测：响应体里写了三行 `username`，预览/真跑只剩最后一行的值，
    保存、校验、调用全程 200 且无任何提示。JSON 语法本身合法（RFC 8259 只说对象名
    SHOULD 唯一），所以报 warning 而不是 error —— 不阻断保存/运行。
    """
    from app.routers.template_tools import _validate_sync
    from app.template.json_ast import render_json

    tpl = '{"username": "a", "username": "b", "username": "c"}'
    # 先钉住判据的动机（引擎语义），避免将来引擎行为变了而这条 warning 变成误报
    assert render_json(tpl, {}) == '{"username": "c"}'

    res = _validate_sync(tpl, "json")
    assert res["ok"] is True, res             # warning 不影响 ok
    issues = [i for i in res["issues"] if i["code"] == "json_duplicate_key"]
    assert [i["path"] for i in issues] == ["$.username"]
    assert issues[0]["level"] == "warning"
    assert "username" in issues[0]["message"]
    assert issues[0]["line"] == 1


def test_validate_reports_nested_duplicate_keys_per_object() -> None:
    """嵌套对象各自报一条；同一对象里出现三次也只报一条（别叠 marker）。"""
    from app.routers.template_tools import _validate_sync

    tpl = '{"a": {"x": 1, "x": 2}, "b": {"x": 1, "x": 2, "x": 3}}'
    res = _validate_sync(tpl, "json")
    paths = [
        i["path"] for i in res["issues"] if i["code"] == "json_duplicate_key"
    ]
    assert paths == ["$.a.x", "$.b.x"], paths


def test_validate_reports_duplicate_directive_and_set_keys() -> None:
    """指令键、`$set` 变量名重复走同一判据（都是 json.loads 层的后者覆盖）。"""
    from app.routers.template_tools import _validate_sync

    for tpl, want_path in (
        ('{"$if": "true", "$if": "false", "$then": 1}', "$.$if"),
        ('{"$set": {"v": 1, "v": 2}, "a": "${v}"}', "$.$set.v"),
    ):
        res = _validate_sync(tpl, "json")
        paths = [
            i["path"] for i in res["issues"] if i["code"] == "json_duplicate_key"
        ]
        assert paths == [want_path], f"{tpl} -> {paths}"


def test_validate_duplicate_keys_do_not_flag_different_objects() -> None:
    """反方向：不同对象里的同名键是合法的，不许误伤。"""
    from app.routers.template_tools import _validate_sync

    res = _validate_sync('{"a": {"x": 1}, "b": {"x": 2}}', "json")
    assert [i for i in res["issues"] if i["code"] == "json_duplicate_key"] == []


def test_validate_reports_branches_after_switch_else() -> None:
    """`$switch` 里 `$else` 之后的分支永远不可达（引擎遇到 `$else` 直接返回）。

    与重复键同族：语法合法、引擎 200、后面的分支是死内容。多个 `$else` 由同一
    判据覆盖（第一个 `$else` 之后的全算），只报一条，避免叠 marker。
    """
    from app.routers.template_tools import _validate_sync

    tpl = (
        '{"$switch": [{"$if": "1", "$then": 1}, {"$else": 2},'
        ' {"$if": "3", "$then": 4}, {"$else": 5}]}'
    )
    res = _validate_sync(tpl, "json")
    assert res["ok"] is True, res
    issues = [i for i in res["issues"] if i["code"] == "unreachable_switch_branch"]
    assert len(issues) == 1, issues
    assert issues[0]["level"] == "warning"

    # 反方向：`$else` 在最后（合法写法）不许误报
    ok = _validate_sync(
        '{"$switch": [{"$if": "1", "$then": 1}, {"$else": 2}]}', "json"
    )
    assert [
        i for i in ok["issues"] if i["code"] == "unreachable_switch_branch"
    ] == []


@pytest.mark.asyncio
async def test_validate_endpoint_returns_duplicate_key_warning(session):
    """端点级：warning 要能穿过子进程 → 序列化 → 前端。

    纯逻辑测试直接调 `_validate_sync`，覆盖不到「隔离子进程返回的 dict 是否
    可序列化、路由是否原样透传 issues」这两段。
    """
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"username": "a", "username": "b"}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is True, body
    issue = next(i for i in body["issues"] if i["code"] == "json_duplicate_key")
    assert issue["level"] == "warning"
    assert issue["path"] == "$.username"
    assert issue["line"] == 1


# ---------------- json-duplicates（数据银行等纯 JSON 场景） ----------------
#
# 数据银行的 Headers / 请求上下文是用户手贴的 JSON，前端 `JSON.parse` 之后
# 重复键已经被「后者覆盖」，信息不可恢复 —— 唯一能看见重复的时机是解析前的
# 原文。前端没有权威 JSON 词法器（自己写一份必然与引擎漂移），所以走这个
# 端点；判据与 `/template/validate` 共用 `DuplicateKeyDict`。

@pytest.mark.asyncio
async def test_json_duplicates_endpoint_reports_last_occurrence_position(session):
    """行号指向**最后**一次出现的位置：解析保留的是它，用户要改的也是它。"""
    headers = await _auth_headers(session)
    text = '{\n  "X-Token": "a",\n  "X-Token": "b"\n}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/json-duplicates",
            headers=headers,
            json={"text": text},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is True
    assert body["duplicates"] == [
        {"key": "X-Token", "path": "$.X-Token", "line": 3, "column": 3},
    ]


@pytest.mark.asyncio
async def test_json_duplicates_endpoint_walks_nested_objects_and_arrays(session):
    headers = await _auth_headers(session)
    text = '{"headers": {"a": "1", "a": "2"}, "rows": [{"id": 1, "id": 2}]}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/json-duplicates",
            headers=headers,
            json={"text": text},
        )
    body = r.json()
    assert body["valid"] is True
    pairs = {(d["key"], d["path"]) for d in body["duplicates"]}
    assert pairs == {("a", "$.headers.a"), ("id", "$.rows[0].id")}


@pytest.mark.asyncio
async def test_json_duplicates_endpoint_ignores_same_key_in_different_objects(session):
    headers = await _auth_headers(session)
    text = '{"a": {"x": 1}, "b": {"x": 2}, "x": 3}'
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/json-duplicates",
            headers=headers,
            json={"text": text},
        )
    body = r.json()
    assert body["valid"] is True
    assert body["duplicates"] == []


@pytest.mark.asyncio
async def test_json_duplicates_endpoint_marks_invalid_json(session):
    """非法 JSON 由前端先拦；走到这里也必须给出 valid=False 而不是 500。"""
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/json-duplicates",
            headers=headers,
            json={"text": '{"a": 1'},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is False
    assert body["duplicates"] == []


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


# ---------------- format ↔ JSON 指令一致性（P0） ----------------


#: 一个「JSON 模板误选非 JSON 格式」的最小样本。放在这里而不是各处重复：
#: 判据要覆盖的就是「看起来是 JSON + 含结构指令」这一个交集。
_JSON_DIRECTIVE_TPL = (
    '{"v": {"$if": "default(request.query.vip, \'\') == \'1\'", "$then": 1}}'
)


async def _validate_with(session, template: str, **extra) -> dict:
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": template, "mode": "auto", **extra},
        )
    assert r.status_code == 200, r.text
    return r.json()


def _has_directive_format_issue(body: dict) -> bool:
    return any(
        i["code"] == "directives_require_json_format" for i in body["issues"]
    )


@pytest.mark.asyncio
async def test_validate_flags_json_directives_in_non_json_format(session):
    """XML/HTML/文本格式不解析 JSON 指令 —— 必须在编辑器里报出来。

    否则 `$if` / `$switch` 会被 render_text 原样输出（静默错值）；这次用户
    看到的「变量未定义」只是 `$then` 里碰巧有占位符的副作用。
    """
    body = await _validate_with(session, _JSON_DIRECTIVE_TPL, format="xml")
    assert body["ok"] is False
    issue = next(
        i for i in body["issues"] if i["code"] == "directives_require_json_format"
    )
    assert issue["level"] == "error"
    assert "JSON" in issue["message"]
    assert issue["message_en"]


@pytest.mark.asyncio
async def test_validate_allows_json_directives_in_json_format(session):
    """反方向：JSON 格式下同一模板合法，不许误报。"""
    body = await _validate_with(session, _JSON_DIRECTIVE_TPL, format="json")
    assert body["ok"] is True, body
    assert not _has_directive_format_issue(body)


@pytest.mark.asyncio
async def test_validate_allows_plain_text_in_non_json_format(session):
    """反方向：真正的 XML/文本模板（无 JSON 指令键）不许误报。"""
    tpl = "<root><name>${default(request.query.name, '')}</name></root>"
    body = await _validate_with(session, tpl, format="xml")
    assert body["ok"] is True, body
    assert not _has_directive_format_issue(body)


@pytest.mark.asyncio
async def test_validate_omitted_format_keeps_legacy_behavior(session):
    """老客户端不传 format：行为必须与改动前一致（不新增任何 issue）。"""
    body = await _validate_with(session, _JSON_DIRECTIVE_TPL)
    assert body["ok"] is True, body
    assert not _has_directive_format_issue(body)


@pytest.mark.asyncio
async def test_validate_asset_format_does_not_flag_directives(session):
    """`asset` 格式真跑**不渲染**（body 是静态引用），不能套这条判据。

    反方向抓的是「判据写成 `fmt != 'json'`」这种粗糙实现：`asset:12` 之类
    的正文本来就不该当模板看，报「指令不会被解析」会把用户引向错误方向，
    而真正的错误是 `invalid_asset_body` / 资源不存在。
    """
    body = await _validate_with(session, _JSON_DIRECTIVE_TPL, format="asset")
    assert not _has_directive_format_issue(body), body


@pytest.mark.asyncio
async def test_validate_is_json_override_wins_over_format(session):
    """显式 Content-Type 会反转真跑模式，守卫必须跟 `is_json` 而不是只看 format。

    两个方向都断：`format=json + is_json=false` → 报；`format=xml + is_json=true`
    → 不报。只断一个方向会让「覆盖值被忽略」的缺陷假绿。
    """
    text_body = await _validate_with(
        session, _JSON_DIRECTIVE_TPL, format="json", is_json=False
    )
    assert text_body["ok"] is False
    assert _has_directive_format_issue(text_body)

    json_body = await _validate_with(
        session, _JSON_DIRECTIVE_TPL, format="xml", is_json=True
    )
    assert json_body["ok"] is True, json_body
    assert not _has_directive_format_issue(json_body)


@pytest.mark.asyncio
async def test_validate_oversize_still_reports_format_mismatch(session):
    """超大模板跳过静态校验时，格式一致性判据**不能跟着被跳过**（F5）。

    这条判据只扫一遍字符串（512KB ≈ 114ms），而它挡的是真跑**静默错值**：
    「模板大一点，指令就没人管了」说不通。反方向同时断：format=json 时
    超限模板仍只报模板过大，不许多一条。
    """
    from app.routers.template_tools import VALIDATE_MAX_CHARS

    tpl = '{"a": "' + "x" * (VALIDATE_MAX_CHARS + 1) + '", "$if": "true", "$then": 1}'
    xml_body = await _validate_with(session, tpl, format="xml")
    codes = [i["code"] for i in xml_body["issues"]]
    assert "template_too_large" in codes, xml_body
    assert "directives_require_json_format" in codes, xml_body
    assert xml_body["ok"] is False

    json_body = await _validate_with(session, tpl, format="json")
    codes = [i["code"] for i in json_body["issues"]]
    assert codes == ["template_too_large"], json_body
    assert json_body["ok"] is True


def test_validate_deep_nesting_reports_issue_not_recursion() -> None:
    """1000+ 层嵌套时 `_walk_validate` 会 RecursionError，不能把已有 issue 吞掉（F6）。

    `json.loads` 的 C 解析器能过 1000 层，随后 walker 递归爆掉 —— 原来异常
    裸逃出端点 → 500 / `internal_error`，连「格式不是 JSON」那条刚算出来的
    error 也一起丢。降级成同 code 的 `json_too_deep`，判据与 `json.loads`
    那处一致。
    """
    from app.routers.template_tools import _validate_sync

    for depth in (1200, 3000):
        # 必须是**合法** JSON：带裸 `${1+1}` 的形态在 `json.loads` 就失败了，
        # 根本走不到 walker（那样测的是另一条路，F6 会假绿）。
        tpl = '{"a":' * depth + '"x"' + "}" * depth
        res = _validate_sync(tpl, "json")
        codes = [i["code"] for i in res["issues"]]
        assert "json_too_deep" in codes, (depth, codes)
        assert res["ok"] is False


def test_preview_explicit_is_json_wins_over_format_with_headers():
    """显式 `is_json` 必须压过 `format`，即使走了响应头分支（F7）。

    `project_headers={}` 让 `_render_preview_sync` 进入「有响应头」分支：
    `derived` 为 None 时原来无条件用 `fmt` 覆盖显式 `is_json` →
    `is_json=false + format=json` 预览按 JSON 跑、校验/真跑按文本拒绝，
    同一份请求三个结论。两个方向都断。

    （端点每次都传 `project_headers`（至少是空 dict），所以这条分支是常态。）
    """
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    tpl = '{"v": {"$if": "true", "$then": 1}}'
    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(
            tpl, build_default_context(), "json", "auto", False, "json",
            response_headers={}, project_headers={},
        )
    assert ei.value.code == "directives_require_json_format"

    out, mode = _render_preview_sync(
        tpl, build_default_context(), "text", "auto", True, "text",
        response_headers={}, project_headers={},
    )
    assert (out, mode) == ('{"v": 1}', "json")


def test_preview_falls_back_on_json_subcodes_like_real_run():
    """JSON 解析失败的子 code 也要走文本回退，不能只认 `json_parse_error`（F8）。

    `json_ast` 把解析失败细分成 `json_expecting_value` 等 10 个 code；真跑
    （`render_body_with_fallback`）用前缀判据回退，预览原来用等值 → 同一段
    `tru` 预览报错、真跑 200。
    """
    from app.routers.mock import render_body_with_fallback
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    ctx = build_default_context()
    expected = render_body_with_fallback("tru", ctx, is_json_mode=True)
    out, mode = _render_preview_sync("tru", ctx, "text", "auto", True)
    assert (out, mode) == (expected, "text")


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
        r_zh = await c.get(
            "/api/v1/template/manual",
            headers={**headers, "Accept-Language": "zh-CN"},
        )
        r_en = await c.get(
            "/api/v1/template/manual",
            headers={**headers, "Accept-Language": "en"},
        )
    assert r_zh.status_code == 200
    body = r_zh.json()
    assert body["format"] == "markdown"
    # 手册标题与正文标识必须出现，避免手册被改残（标题由 46738fb 手册重写）
    assert "# 用户手册" in body["content"]
    assert "SimMock" in body["content"]
    assert "$repeat" in body["content"]
    assert r_en.status_code == 200
    assert "# User manual" in r_en.json()["content"]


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

    守卫方式：把父进程的渲染入口换成一调就炸，预览仍能出结果 ⇒ 走的是子进程。
    （spawn 子进程重新 import 模块，不受 monkeypatch 影响。）

    ⚠️ 文本分支已改走 `render_body_with_fallback`（2026-11-03），本模块不再
    import `render_text` —— 只桩 `render_json`；若有人把渲染搬回进程内，
    至少 JSON 分支会立刻炸。
    """
    from app.routers import template_tools as tt

    def _boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("预览在进程内渲染了")

    monkeypatch.setattr(tt, "render_json", _boom)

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


def test_preview_text_mode_rejects_json_directive_template():
    """预览的文本分支必须与真跑同一条守卫（不能预览绿、真跑 500）。

    用户实测：JSON 模板选 XML → 预览先报一个**误导性**的
    「变量未定义：request.query.redirect」（`$then` 里的占位符被 render_text
    无条件求值）。改成同一守卫后，预览直接说清「格式不是 JSON，指令不会被解析」。
    """
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(
            '{"v": {"$if": "true", "$then": 1}}',
            build_default_context(),
            "auto",
            "auto",
            False,          # is_json=False：与真跑 CT 非 JSON 同口径
            "xml",
        )
    assert ei.value.code == "directives_require_json_format"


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


# ---------------------------------------------------------------------------
# P2/P3（2026-11-04 对抗审计）：is_json=None 且 fmt 可派发为非 JSON 时，
# 预览必须与真跑同语义 —— 真跑按 CT 派发走文本（指令守卫拦），预览原来
# 仍走 mode=="json" 渲染 → 预览绿、真跑 500（三入口矛盾）。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tpl", [
    '[{"$if": "false", "$then": 1}]',           # 数组形状（嗅探也认 JSON）
    '{"v": {"${k}": 1}}',                        # 占位符键（scan 判 uncertain）
    '{"v": {"\\u0024if": "false", "\\u0024then": 1}}',  # JSON 转义指令键
])
def test_preview_is_json_none_non_json_format_matches_real_run(tpl):
    """is_json=None + fmt=xml：预览必须按文本走（指令守卫拦），不能渲染成 OK。

    真跑对 fmt=xml 派发 application/xml → 文本模式 → 指令守卫 ERR；预览原来
    只看 mode=="json" 的嗅探结果渲染成合法 JSON 返回 OK —— 同一份请求两个
    结论（P2/P3）。
    """
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(tpl, build_default_context(), "json", "auto", None, "xml")
    assert ei.value.code == "directives_require_json_format"


def test_preview_is_json_none_json_format_still_renders():
    """反方向：is_json=None + fmt=json 时照旧 JSON 渲染，不许被 P2 修法误杀。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    out, mode = _render_preview_sync(
        '{"v": {"$if": "true", "$then": 1}}', build_default_context(), "json", "auto", None, "json"
    )
    assert (out, mode) == ('{"v": 1}', "json")


def test_preview_is_json_none_without_fmt_keeps_sniffing():
    """fmt 也没传（老客户端）：保持内容嗅探的旧行为，不许新增拒绝。"""
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    out, mode = _render_preview_sync(
        '[{"$if": "false", "$then": 1}]', build_default_context(), "json", "auto", None
    )
    assert mode == "json"


# ---------------------------------------------------------------------------
# P4（2026-11-04 对抗审计）：fmt 大小写归一化 —— 真跑 `.lower()` 后查派发表，
# 预览/校验必须同口径（fmt="XML" 三入口原来各说各话）。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["XML", "Xml", " text", "TEXT"])
def test_format_normalization_matches_real_run(fmt):
    """大写/带空白的 fmt：真跑 lower 后按非 JSON 派发，预览与校验必须一致拒绝。"""
    from app.routers.template_tools import _render_preview_sync, _validate_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    tpl = '{"v": {"$if": "true", "$then": 1}}'

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(tpl, build_default_context(), "json", "auto", None, fmt)
    assert ei.value.code == "directives_require_json_format"

    res = _validate_sync(tpl, "json", fmt, None)
    assert [i["code"] for i in res["issues"]] == ["directives_require_json_format"], (fmt, res)

    # 有响应头（空 dict）但派发不出 CT → 走「fmt 回落」分支（M13 变异验证暴露
    # 的路径盲区：不传 headers 时那条分支根本不执行，变异全绿）
    with pytest.raises(TemplateRenderError) as ei2:
        _render_preview_sync(
            tpl, build_default_context(), "json", "auto", None, fmt,
            response_headers={}, project_headers={},
        )
    assert ei2.value.code == "directives_require_json_format"


@pytest.mark.parametrize("fmt", ["JSON", "Json"])
def test_format_normalization_json_case_still_allowed(fmt):
    """反方向：大写 JSON 真跑回落 application/json，三入口都必须放行。"""
    from app.routers.template_tools import _render_preview_sync, _validate_sync
    from app.template.context import build_default_context

    tpl = '{"v": {"$if": "true", "$then": 1}}'
    out, mode = _render_preview_sync(tpl, build_default_context(), "json", "auto", None, fmt)
    assert (out, mode) == ('{"v": 1}', "json")
    res = _validate_sync(tpl, "json", fmt, None)
    assert res["ok"] is True, res


# ---------------------------------------------------------------------------
# N2（2026-11-04 第三轮对抗审计）：真跑侧 fmt 归一化必须 strip —— 原来只
# `.lower()`，`fmt=" xml "` 查表 miss → 兜底 JSON → JSON 模式渲染 → 指令
# 正常生效（200），而预览/校验 strip 后命中 xml → 文本模式 → 守卫拦。
# 同一份请求三个结论（**反向**：预览拒、真跑 200）。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", [" xml ", "XML", " Xml\t", "text "])
def test_real_run_resp_format_dispatch_matches_preview(fmt):
    """真跑侧派发（M18）与预览/校验侧对同一脏 fmt 必须同结论。"""
    from app.routers.mock import _normalized_resp_format as norm_real
    from app.routers.mock import _RESPONSE_FORMAT_TO_CT
    from app.routers.template_tools import _normalized_resp_format as norm_preview
    from app.routers.template_tools import _PREVIEW_RESP_FORMAT_TO_CT

    # ① 两份归一化函数逐字同行为
    assert norm_real(fmt) == norm_preview(fmt)

    # ② 归一化后两侧查**同一张表**（预览表是真跑表的别名同值表）
    ct_real = _RESPONSE_FORMAT_TO_CT.get(norm_real(fmt), "application/json")
    ct_preview = _PREVIEW_RESP_FORMAT_TO_CT.get(norm_preview(fmt))
    assert ct_real == ct_preview, (fmt, ct_real, ct_preview)

    # ③ 脏 fmt 在真跑侧必须命中非 JSON CT（派发进文本模式 → 守卫拦），
    #    而不是查表 miss 回落 application/json（→ JSON 模式 → 指令生效 200）
    normalized = norm_real(fmt)
    if normalized in ("xml", "html", "text"):
        assert ct_real != "application/json"


def test_resp_format_normalization_wiring_is_structural():
    """结构性守卫（N2 变异验证暴露的盲区）：行为测试钉不住「调用点真的用了归一化」。

    - mock_entry 的 M18 派发必须调 `_normalized_resp_format`（而不是裸 `.lower()`）；
    - template_tools 的 `_normalized_resp_format` 必须委托 mock 的实现（单一真源），
      不能退回独立 `.strip().lower()`（两份实现必然漂移——P4/N2 两轮都是这么漏的）；
    - 派发查表必须用模块级 `_RESPONSE_FORMAT_TO_CT`（导得出、有测试守着的那份），
      不能退回函数内局部表。
    """
    import inspect

    import app.routers.mock as mock_mod
    import app.routers.template_tools as tt_mod

    mock_src = inspect.getsource(mock_mod)

    # ① M18 派发调用点：归一化调用存在，裸 `.lower()` 派发不存在
    assert "_normalized_resp_format(getattr(example, \"response_format\", None))" in mock_src
    assert "(getattr(example, \"response_format\", None) or \"\").lower()" not in mock_src

    # ② template_tools 委托 mock（体内是 `return _norm(fmt)`，不是独立实现）
    tt_body = inspect.getsource(tt_mod._normalized_resp_format)
    assert "from app.routers.mock import _normalized_resp_format" in tt_body
    assert "return _norm(fmt)" in tt_body
    assert '.strip().lower()' not in tt_body.replace(" ", "") or "return _norm(fmt)" in tt_body

    # ③ mock 侧函数体只有一份、且实现是 strip+lower（防孤儿行复发：
    #    本轮实修时曾因 Edit 锚点错位在 render_body_with_fallback 尾部多插一份 return）
    src = inspect.getsource(mock_mod._normalized_resp_format)
    assert 'return (fmt or "").strip().lower()' in src
    assert mock_src.count('return (fmt or "").strip().lower()') == 1


@pytest.mark.parametrize("fmt", [" xml ", " XML "])
def test_dirty_fmt_directives_blocked_consistently(fmt):
    """端到端同口径：脏 fmt（带空白）+ 指令模板，预览与校验都拦（真跑派发同判据）。"""
    from app.routers.template_tools import _render_preview_sync, _validate_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    tpl = '{"v": {"$if": "true", "$then": 1}}'

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(tpl, build_default_context(), "json", "auto", None, fmt)
    assert ei.value.code == "directives_require_json_format"

    res = _validate_sync(tpl, "json", fmt, None)
    assert [i["code"] for i in res["issues"]] == ["directives_require_json_format"], (fmt, res)


def test_three_entry_matrix_is_consistent():
    """三入口一致性矩阵固化（2026-11-04 自查）：所有可达状态下同结论。

    定性备注（写测试时逐行实测过）：
    - `fmt=xml + 显式 CT=application/json`：真跑 JSON 模式 200、预览 OK；
      validate 报错是**既有契约**——它没有响应头参数，显式 CT 的原料是
      `is_json`（前端传 `effectiveIsJson`，含显式 CT 推导 → 不报）。
    - `fmt=yaml`：不在 `_RESP_FORMAT_TO_CT`，真跑回落 application/json
      → 三入口一致放行（不可能状态：`RESPONSE_FORMATS` 五值之外进不来）。
    - ⚠️ `_render_preview_sync` 的 `mode` 参数是**端点嗅探后**的值，
      传 "auto" 等于声明文本 —— 直接调它做实验必须先过 `_detect_mode`。
    """
    from app.routers.template_tools import (
        _detect_mode,
        _render_preview_sync,
        _validate_sync,
    )
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    ctx = build_default_context()
    tpl = '{"v": {"$if": "true", "$then": 1}}'
    GUARD = "directives_require_json_format"

    def preview(is_json, fmt, headers=None):
        kw = {"response_headers": headers, "project_headers": {}} if headers is not None else {}
        mode = _detect_mode(tpl, "auto")
        try:
            _out, _m = _render_preview_sync(tpl, ctx, mode, "auto", is_json, fmt, **kw)
            return "OK"
        except TemplateRenderError as e:
            return e.code

    def validate(is_json, fmt):
        codes = [i["code"] for i in _validate_sync(tpl, "json", fmt, is_json)["issues"]]
        return GUARD if GUARD in codes else "OK"

    matrix = [
        # (说明, is_json, fmt, headers, 预览期望, 校验期望)
        ("fmt=json 缺省",      None,  "json", None,                                 "OK",   "OK"),
        ("fmt=xml 缺省",       None,  "xml",  None,                                 GUARD,  GUARD),
        # validate 没有 headers 参数：显式 CT 的原料是 is_json（前端传
        # effectiveIsJson）→ 校验期望与预览差一列，这正是矩阵要钉住的差异。
        # 同理 fmt=json+CT头text：validate 拿不到 CT 头、没传 is_json → 不报；
        # 真跑/预览按 CT 走文本被守卫拦。调用方必须传 is_json 才能让校验看到。
        ("fmt=xml+CT头json",   None,  "xml",  {"Content-Type": "application/json"}, "OK",   GUARD),
        ("fmt=json+CT头text",  None,  "json", {"Content-Type": "text/plain"},       GUARD,  "OK"),
        ("fmt=yaml 未知回落",  None,  "yaml", None,                                 "OK",   "OK"),
        # fmt=asset：预览对「asset 引用 + 指令模板」报 invalid_asset_body（body
        # 不是合法静态引用），这不是格式守卫 —— 单独的 asset 解析门。三入口对
        # asset 的共同结论是「不许渲染出指令」，拒绝形式各按各的规矩。
        ("fmt=asset 不渲染",   None,  "asset", None,                                "ERR",  "OK"),
        ("is_json=False 反转", False, "json", None,                                 GUARD,  GUARD),
        ("is_json=True 反转",  True,  "xml",  None,                                 "OK",   "OK"),
    ]
    for label, is_json, fmt, headers, p_exp, v_exp in matrix:
        p_actual = preview(is_json, fmt, headers)
        if p_exp == "ERR":
            # asset 行：任何 TemplateRenderError 都算「拒绝」（这里是
            # invalid_asset_body，不是格式守卫的 GUARD）。
            assert p_actual != "OK", f"preview: {label}"
        else:
            assert p_actual == p_exp, f"preview: {label} (got {p_actual})"
        assert validate(is_json, fmt) == v_exp, f"validate: {label}"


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


@pytest.mark.parametrize("fmt", [" ASSET ", "Asset", "ASSET"])
def test_preview_asset_format_normalized(fmt):
    """脏 fmt（大小写/空白）的 asset 早退必须与真跑同口径（第四轮审计发现 2）。

    真跑 M18 把 fmt 归一化后才判 asset（`" ASSET "` → 命中 → `asset:${…}`
    解析失败 500）；预览原来拿**原始** fmt 比较 → 早退不触发 → 占位符被
    渲染（绿）——同一请求预览假绿、真跑 500。
    """
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync("asset:${1+1}", build_default_context(), "text", "auto", False, fmt)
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


def test_preview_mode_json_uses_prefix_fallback():
    """mode=json + 默认 format/is_json：细分 `json_*` 也要走真跑回退链（第八轮 P1）。

    `_render_preview_sync(..., "json", "auto")` 以前只对**等值**
    `json_parse_error` 回退；`render_json` 抛的是 `json_missing_comma` 等细分
    code → 预览直接抛错，而真跑 `render_body_with_fallback` 回退文本插值后是
    合法 JSON → 200（`{"a": 1${''}}` 实测）。同一模板预览红、真跑绿会让前端
    抑制红线，用户保存后跑成功却不知道为什么。判据与 `mock.py` 的前缀口径一致。
    """
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context

    out, mode = _render_preview_sync('{"a": 1${\'\'}}', build_default_context(), "json", "auto")
    assert out == '{"a": 1}'
    assert mode == "text"


def test_preview_text_mode_rejects_fullwidth_directive_template():
    """全角引号/容器的 JSON 指令模板：预览文本分支必须与真跑同判（第八轮 P0）。

    真跑（`render_body_with_fallback(is_json_mode=False)`）在第八轮修复后抛
    `directives_require_json_format`；预览走同一函数，必须同样报错——
    修前是「预览绿 + 真跑 200 + secret 明文出站」。
    """
    from app.routers.template_tools import _render_preview_sync
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        _render_preview_sync(
            '｛＂$if＂: ＂false＂, ＂$then＂: ｛＂secret＂: 1｝｝',
            build_default_context(),
            "auto",
            "auto",
            False,          # is_json=False：与真跑 CT 非 JSON 同口径
            "xml",
        )
    assert ei.value.code == "directives_require_json_format"
