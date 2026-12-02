"""OR 路由模式 / 路径参数条件 / 非 JSON Body 匹配单测。

- _parse_body：JSON → 表单 → XML → 纯文本的优先级与边界
- 路径参数：大小写敏感、缺失语义、与 query 组合
- match_mode=any：任一满足、精确度只计命中项、空条件与 default 矩阵
- match-test 端点：path 提取路径参数、body 诊断、path 条件诊断
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.mock_router import (
    _example_match_score,
    _example_matches,
    _parse_body,
    _resolve_json_path,
    select_example,
)


def _ex(name: str, default: bool = False, order: int = 0, **kw) -> ApiExample:
    return ApiExample(api_id=1, name=name, is_default=default, sort_order=order, **kw)


# ================= _parse_body =================

def test_parse_body_json_first():
    data, fmt = _parse_body('{"a": 1}')
    assert fmt == "json" and data == {"a": 1}


def test_parse_body_form():
    data, fmt = _parse_body("user=alice&pass=12+34&empty=&dup=1&dup=2")
    assert fmt == "form"
    assert data["user"] == "alice"
    assert data["pass"] == "12 34"  # + 解码为空格
    assert data["empty"] == ""
    assert data["dup"] == "2"  # 重复 key 取最后一个，与 query 一致


def test_parse_body_form_value_with_equals():
    data, fmt = _parse_body("q=a=b=c")
    assert fmt == "form" and data == {"q": "a=b=c"}


def test_parse_body_xml():
    data, fmt = _parse_body("<order><id>42</id><items><sku>a</sku><sku>b</sku></items></order>")
    assert fmt == "xml"
    assert data == {"order": {"id": "42", "items": {"sku": ["a", "b"]}}}


def test_parse_body_xml_attrs_and_text():
    data, fmt = _parse_body('<user role="admin">bob</user>')
    assert fmt == "xml"
    assert data == {"user": {"@role": "admin", "#text": "bob"}}


def test_parse_body_malformed_xml_falls_to_text():
    data, fmt = _parse_body("<order><id>42</order>")
    assert fmt == "text" and data is None


def test_parse_body_plain_text_and_empty():
    assert _parse_body("just some text") == (None, "text")
    assert _parse_body("") == (None, "empty")
    assert _parse_body(None) == (None, "empty")


# ================= 非 JSON body 匹配 =================

def test_form_body_match():
    ex = _ex("e", match_body={"user": "alice", "pass": "x"})
    assert _example_matches(ex, {}, {}, "user=alice&pass=x") is True
    assert _example_matches(ex, {}, {}, "user=bob&pass=x") is False


def test_xml_body_match():
    ex = _ex("e", match_body={"order.id": "42"})
    assert _example_matches(ex, {}, {}, "<order><id>42</id></order>") is True
    assert _example_matches(ex, {}, {}, "<order><id>43</id></order>") is False
    ex_attr = _ex("e2", match_body={"user.@role": "admin"})
    assert _example_matches(ex_attr, {}, {}, '<user role="admin">x</user>') is True


def test_raw_text_match_via_dollar_raw():
    ex = _ex("e", match_body={"$raw": {"operator": "contains", "value": "ERROR"}})
    assert _example_matches(ex, {}, {}, "line1\nERROR boom") is True
    assert _example_matches(ex, {}, {}, "all good") is False
    # 普通路径在纯文本下无值可比
    ex2 = _ex("e2", match_body={"field": "x"})
    assert _example_matches(ex2, {}, {}, "field=x??") is False


def test_dollar_raw_on_json_body_is_raw_text():
    ex = _ex("e", match_body={"$raw": {"operator": "contains", "value": '"a": 1'}})
    assert _example_matches(ex, {}, {}, '{"a": 1}') is True


def test_resolve_raw_needs_explicit_path():
    assert _resolve_json_path({"a": 1}, "$raw", raw_body="zzz") == "zzz"
    assert _resolve_json_path({"a": 1}, "$raw") is None


# ================= 路径参数条件 =================

def test_path_param_equal():
    ex = _ex("e", match_path_params={"id": "123"})
    assert _example_matches(ex, {}, {}, None, {"id": "123"}) is True
    assert _example_matches(ex, {}, {}, None, {"id": "124"}) is False
    assert _example_matches(ex, {}, {}, None, {}) is False  # 缺失判负
    assert _example_matches(ex, {}, {}, None, None) is False


def test_path_param_key_case_sensitive():
    ex = _ex("e", match_path_params={"ID": "1"})
    assert _example_matches(ex, {}, {}, None, {"id": "1"}) is False
    assert _example_matches(ex, {}, {}, None, {"ID": "1"}) is True


def test_path_param_absent_operator():
    ex = _ex("e", match_path_params={"id": {"operator": "absent", "value": ""}})
    assert _example_matches(ex, {}, {}, None, {}) is True
    assert _example_matches(ex, {}, {}, None, {"id": "1"}) is False


def test_path_combined_with_query_and_selection():
    vip = _ex("vip", match_path_params={"id": "1"})
    other = _ex("other", match_path_params={"id": "2"})
    d = _ex("d", default=True)
    assert select_example([vip, other, d], {}, {}, None, {"id": "2"}) is other
    assert select_example([vip, other, d], {}, {}, None, {"id": "9"}) is d


def test_path_only_condition_qualifies_non_default():
    # 只有路径参数条件的非 default 也必须参与选举（不能被当空条件跳过）
    ex = _ex("e", match_path_params={"id": "1"})
    assert select_example([ex], {}, {}, None, {"id": "1"}) is ex
    assert select_example([ex], {}, {}, None, {"id": "2"}) is None


# ================= OR 模式 =================

def test_any_mode_single_hit():
    ex = _ex("e", match_mode="any", match_query={"a": "1", "b": "2"})
    assert _example_matches(ex, {}, {"a": "1"}) is True
    assert _example_matches(ex, {}, {"b": "2"}) is True
    assert _example_matches(ex, {}, {"a": "9", "b": "9"}) is False
    assert _example_matches(ex, {}, {}) is False


def test_any_mode_cross_group():
    ex = _ex(
        "e",
        match_mode="any",
        match_headers={"X-Tag": "vip"},
        match_query={"plan": "pro"},
        match_body={"level": "9"},
    )
    assert _example_matches(ex, {"x-tag": "vip"}, {}, None) is True
    assert _example_matches(ex, {}, {"plan": "pro"}, None) is True
    assert _example_matches(ex, {}, {}, '{"level": "9"}') is True
    assert _example_matches(ex, {}, {}, None) is False


def test_any_mode_score_counts_hits_only():
    # 精确度只统计命中的条件：命中 2 弱项 > 命中 1 强项
    two_weak = _ex(
        "w",
        match_mode="any",
        match_query={"a": {"operator": "contains", "value": "x"},
                     "b": {"operator": "contains", "value": "y"}},
    )
    one_strong = _ex("s", match_mode="any", match_query={"a": "ax"})
    got = select_example(
        [two_weak, one_strong], {}, {"a": "ax", "b": "by"}
    )
    assert got is two_weak


def test_any_mode_default_matrix():
    cond = _ex("c", default=True, match_mode="any", match_query={"a": "1", "b": "2"})
    pure = _ex("p", default=True)
    assert select_example([cond, pure], {}, {"a": "1"}) is cond
    assert select_example([cond, pure], {}, {"a": "x"}) is pure
    assert select_example([cond], {}, {"a": "x"}) is None


def test_mode_defaults_to_all_for_legacy():
    ex = _ex("e", match_mode=None, match_query={"a": "1", "b": "2"})
    assert _example_matches(ex, {}, {"a": "1"}) is False  # 老数据/NULL 按 all
    assert _example_matches(ex, {}, {"a": "1", "b": "2"}) is True


# ================= match-test 端点 =================

async def _setup(session, path="/orders/{id}", match_type="template"):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="mt", name="mt", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path=path, match_type=match_type)
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return u, p, api


def _bearer() -> dict[str, str]:
    from app.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token('alice')}"}


@pytest.mark.asyncio
async def test_match_test_with_path_params(session):
    """传 path → 提取 id → 路径参数条件命中。"""
    _, _, api = await _setup(session)
    ex = ApiExample(api_id=api.id, name="one", match_path_params={"id": "123"})
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer(),
            json={"path": "/orders/123"},
        )
    body = r.json()
    assert body["matches"] is True
    assert body["would_be_selected"] is True


@pytest.mark.asyncio
async def test_match_test_path_mismatch_diagnosis(session):
    _, _, api = await _setup(session)
    ex = ApiExample(api_id=api.id, name="one", match_path_params={"id": "123"})
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 值不对
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer(),
            json={"path": "/orders/999"},
        )
        assert r.json()["matches"] is False
        assert "123" in r.json()["reason"]
        # 没传 path
        r2 = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer(),
            json={},
        )
        assert r2.json()["matches"] is False
        assert "path" in r2.json()["reason"]


@pytest.mark.asyncio
async def test_match_test_body_diagnosis(session):
    """body 条件不满足时 reason 应指出具体字段。"""
    _, _, api = await _setup(session)
    ex = ApiExample(api_id=api.id, name="b", match_body={"user.id": "1"})
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer(),
            json={"body": '{"user": {"id": "2"}}'},
        )
    body = r.json()
    assert body["matches"] is False
    assert "user.id" in body["reason"]


# ================= any 模式下的「保留但不生效」条件 =================

def _off(op: str = "equalTo", value: str = "x") -> dict:
    return {"operator": op, "value": value, "enabled": False}


def test_any_mode_disabled_cond_not_counted_as_hit():
    """禁用条件即使「值对上了」也不算命中（不计入 any 的命中数）。"""
    ex = _ex(
        "e",
        match_mode="any",
        match_query={"a": "1", "b": _off("equalTo", "2")},
    )
    assert _example_matches(ex, {}, {"a": "1"}) is True
    # b 的值虽然等于 2，但 b 被禁用 → 不算命中
    assert _example_matches(ex, {}, {"a": "9", "b": "2"}) is False
    assert _example_matches(ex, {}, {"a": "9"}) is False


def test_any_mode_single_disabled_across_groups():
    ex = _ex(
        "e",
        match_mode="any",
        match_headers={"X-Tag": _off("equalTo", "vip")},
        match_body={"level": "9"},
    )
    # 只剩 body 一条生效
    assert _example_matches(ex, {"x-tag": "vip"}, {}, None) is False
    assert _example_matches(ex, {}, {}, '{"level": "9"}') is True


def test_any_mode_all_disabled_is_not_never_match():
    """全部禁用 ≠ 永不命中：等价「没有这组条件」，按 (0,0,0) 兜底。"""
    ex = _ex(
        "e",
        match_mode="any",
        match_query={"a": _off("equalTo", "1"), "b": _off("equalTo", "2")},
    )
    assert _example_matches(ex, {}, {}) is True
    assert _example_matches(ex, {}, {"a": "zzz"}) is True
    assert _example_match_score(ex, {}, {}) == (0, 0, 0)
    # default 全禁用 = 纯兜底，参与排序
    d = _ex("d", default=True, match_mode="any", match_query={"a": _off("equalTo", "1")})
    assert select_example([d], {}, {}) is d


def test_any_mode_disabled_not_counted_in_precision():
    """any 模式精确度只数生效命中项：禁用条数再多也不能压过真命中。"""
    padded = _ex(
        "p",
        match_mode="any",
        match_query={
            "a": "1",
            "b": _off("equalTo", "2"),
            "c": _off("equalTo", "3"),
        },
    )
    assert _example_match_score(padded, {}, {"a": "1", "b": "2", "c": "3"}) == (1, 1, 1)
    two = _ex("t", match_mode="any", match_query={"a": "1", "b": "2"})
    assert _example_match_score(two, {}, {"a": "1", "b": "2"}) == (2, 2, 2)
    assert select_example([padded, two], {}, {"a": "1", "b": "2"}) is two
