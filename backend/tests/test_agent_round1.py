"""首轮自治闭环回归：BUG-001/002/004/006 的修复锁定。

- BUG-001：clone_api 必须全量复制 example 匹配/渲染字段
- BUG-002：clone_example 必须复制 pre_steps
- BUG-004：命中测试诊断必须按算子语义报告（contains 命中不再误报）
- BUG-006：ExampleUpdate 必须执行与创建侧相同的延迟策略校验
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.routers.examples import _diagnose_mismatch
from app.schemas.example import ExampleUpdate
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _setup(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="r1", name="r1", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


_FULL = {
    "match_headers": {"X-Tag": "vip"},
    "match_query": {"plan": "pro"},
    "match_body": {"user.id": "1"},
    "match_mode": "any",
    "match_path_params": {"id": "7"},
    "pre_steps": [{"op_id": 1}],
    "response_format": "json",
}


@pytest.mark.asyncio
async def test_clone_api_copies_all_match_fields(session):
    """BUG-001：clone_api 丢 match_body/mode/path/pre_steps/format。"""
    _, _, api = await _setup(session)
    session.add(ApiExample(api_id=api.id, name="src", **_FULL))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"))
    assert r.status_code == 201, r.text
    new_api_id = r.json()["id"]
    rows = (await session.execute(
        __import__("sqlalchemy").select(ApiExample).where(ApiExample.api_id == new_api_id)
    )).scalars().all()
    assert len(rows) == 1
    got = rows[0]
    assert got.match_headers == _FULL["match_headers"]
    assert got.match_query == _FULL["match_query"]
    assert got.match_body == _FULL["match_body"]
    assert got.match_mode == "any"
    assert got.match_path_params == _FULL["match_path_params"]
    assert got.pre_steps == _FULL["pre_steps"]
    assert got.response_format == "json"


@pytest.mark.asyncio
async def test_clone_example_copies_pre_steps(session):
    """BUG-002：clone_example 丢 pre_steps。"""
    _, _, api = await _setup(session)
    src = ApiExample(api_id=api.id, name="src", **_FULL)
    session.add(src)
    await session.commit()
    await session.refresh(src)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/examples/{src.id}/clone", headers=_bearer("alice"))
    assert r.status_code == 201, r.text
    assert r.json()["pre_steps"] == _FULL["pre_steps"]
    assert r.json()["match_mode"] == "any"


def test_diagnose_respects_operator():
    """BUG-004：contains 命中时诊断不再误报期望整个 dict。"""
    ex = ApiExample(
        api_id=1,
        name="e",
        match_headers={"X-Tag": {"operator": "contains", "value": "ZX"}},
        match_query={"plan": {"operator": "exists", "value": ""}},
    )
    # 头命中 + query 存在 → 整体无不匹配，返回兜底句而非误报
    msg = _diagnose_mismatch(ex, {"x-tag": "XYZ"}, {"plan": "pro"})
    assert "operator" not in msg, msg
    # 头不命中 → 报告实际值与期望值（不是 dict 原文）
    msg2 = _diagnose_mismatch(ex, {"x-tag": "ABC"}, {"plan": "pro"})
    assert "'ABC'" in msg2 and "'ZX'" in msg2 and "operator" not in msg2, msg2
    # exists 缺失 → 点名"要求存在"
    ex2 = ApiExample(api_id=1, name="e2", match_query={"debug": {"operator": "exists", "value": ""}})
    assert "存在" in _diagnose_mismatch(ex2, {}, {})


def test_update_rejects_bad_delay_combo():
    """BUG-006：PUT 延迟非法组合必须拒绝（与创建侧一致）。"""
    with pytest.raises(ValidationError):
        ExampleUpdate(delay_strategy="random_range", delay_min=300, delay_max=100)
    with pytest.raises(ValidationError):
        ExampleUpdate(delay_strategy="random_max")
    ok = ExampleUpdate(delay_strategy="random_range", delay_min=100, delay_max=300)
    assert (ok.delay_min, ok.delay_max) == (100, 300)
    # 不碰策略的局部更新不受影响
    assert ExampleUpdate(status_code=201).delay_strategy is None
