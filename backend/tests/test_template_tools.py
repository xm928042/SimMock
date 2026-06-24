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
    # 关键字段必须出现，避免手册被改残
    assert "MockPlant 模板用户手册" in body["content"]
    assert "$repeat" in body["content"]


@pytest.mark.asyncio
async def test_manual_requires_auth():
    async with await _client() as c:
        r = await c.get("/api/v1/template/manual")
    assert r.status_code in (401, 403)
