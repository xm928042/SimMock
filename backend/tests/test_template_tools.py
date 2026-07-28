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
    assert any(i["code"] == "json_parse_error" for i in body["issues"])
    # M9-A：JSON 解析错误必须带 1-based 行 / 列，前端用它在 Monaco 编辑器
    # 上 setMarkers 高亮错误位置。这里只校验存在性和数据类型，
    # 不强求具体值（Python json 模块在不同小版本上列号可能差 1）。
    bad = next(i for i in body["issues"] if i["code"] == "json_parse_error")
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
    bad = next(i for i in body["issues"] if i["code"] == "json_parse_error")
    assert "引号" in bad["message"]
    assert "原始类型" in bad["message"]


@pytest.mark.asyncio
async def test_validate_if_must_be_str(session):
    headers = await _auth_headers(session)
    async with await _client() as c:
        r = await c.post(
            "/api/v1/template/validate",
            headers=headers,
            json={"template": '{"v": {"$if": 1, "x": 1}}', "mode": "json"},
        )
    body = r.json()
    assert body["ok"] is False
    assert any(i["code"] == "if_must_be_str" for i in body["issues"])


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
    assert body["ok"] is False
    bad = next(i for i in body["issues"] if i["code"] == "if_must_be_str")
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
    assert body["ok"] is False
    # 至少有一个 if_must_be_str；path 应该提及 $set 子树
    bad = next(i for i in body["issues"] if i["code"] == "if_must_be_str")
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
    assert "Mock API Platform" in body["content"]
    assert "$repeat" in body["content"]


@pytest.mark.asyncio
async def test_manual_is_public():
    """手册是公开帮助文档，无需登录即可访问；防止有人误给 manual 加上认证依赖。"""
    async with await _client() as c:
        r = await c.get("/api/v1/template/manual")
    assert r.status_code == 200
