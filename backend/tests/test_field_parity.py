"""字段 parity 门禁：新增 ApiExample 字段时，克隆/导出/版本快照必须同步跟进。

背景：BUG-001/002 都是"加了模型字段，clone/port/version 四处人肉漏同步"。
本文件用行为断言锁住三条链路，新增字段只改 EXPECTED_COPY_FIELDS 一处即可。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.routers.port import _serialize_example
from app.security import create_access_token, hash_password
from app.services.example_versions import SNAPSHOT_FIELDS

# 必须随 example 走的业务字段（id/api_id/name/is_default/sort_order/created_at
# 因语义原因被各链路有意排除，不在此列）。
EXPECTED_COPY_FIELDS = {
    "match_headers",
    "match_query",
    "match_body",
    "match_mode",
    "match_path_params",
    "pre_steps",
    "status_code",
    "response_headers",
    "response_body",
    "response_format",
    "response_delay",
    "delay_strategy",
    "delay_min",
    "delay_max",
    "asset_delivery",
}

_FULL = {
    "match_headers": {"X-Tag": "vip"},
    "match_query": {"plan": "pro"},
    "match_body": {"user.id": "1"},
    "match_mode": "any",
    "match_path_params": {"id": "7"},
    "pre_steps": [{"op_id": 1}],
    "status_code": 201,
    "response_headers": {"X-R": "1"},
    "response_body": '{"a": 1}',
    "response_format": "json",
    "response_delay": 0,
    "delay_strategy": "fixed",
    "delay_min": 50,
    "delay_max": 50,
    "asset_delivery": "attachment",
}


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _setup(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="par", name="par", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


def test_snapshot_fields_cover_all():
    assert EXPECTED_COPY_FIELDS <= set(SNAPSHOT_FIELDS)


def test_export_serialize_covers_all():
    ex = ApiExample(api_id=1, name="e", **_FULL)
    assert EXPECTED_COPY_FIELDS <= set(_serialize_example(ex).keys())


@pytest.mark.asyncio
async def test_clone_example_covers_all(session):
    _, _, api = await _setup(session)
    src = ApiExample(api_id=api.id, name="src", **_FULL)
    session.add(src)
    await session.commit()
    await session.refresh(src)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/examples/{src.id}/clone", headers=_bearer("alice"))
    assert r.status_code == 201, r.text
    got = r.json()
    for f in EXPECTED_COPY_FIELDS:
        assert got[f] == _FULL[f], f


@pytest.mark.asyncio
async def test_clone_api_covers_all(session):
    _, _, api = await _setup(session)
    session.add(ApiExample(api_id=api.id, name="src", **_FULL))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"))
    assert r.status_code == 201, r.text
    rows = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == r.json()["id"])
    )).scalars().all()
    assert len(rows) == 1
    for f in EXPECTED_COPY_FIELDS:
        assert getattr(rows[0], f) == _FULL[f], f


def test_recycle_kwargs_cover_all():
    """recycle 重建参数集必须覆盖全部业务字段（防还原丢字段）。"""
    from app.services.recycle import example_kwargs

    got = set(example_kwargs({}, api_id=1, force_non_default=True).keys())
    assert EXPECTED_COPY_FIELDS <= (got | {"is_default"})


@pytest.mark.asyncio
async def test_clone_api_preserves_sort_order(session):
    """clone_api 必须原样保留 Api 及 examples 的 sort_order（拖拽顺序）。

    回归：曾全部塌成 0，导致克隆后匹配兜底顺序与原接口不一致。
    """
    _, _, api = await _setup(session)
    api.sort_order = 7
    session.add_all([
        ApiExample(api_id=api.id, name="e1", sort_order=3, **_FULL),
        ApiExample(api_id=api.id, name="e2", sort_order=9, **_FULL),
    ])
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"))
    assert r.status_code == 201, r.text
    assert r.json()["sort_order"] == 7
    rows = (await session.execute(
        select(ApiExample)
        .where(ApiExample.api_id == r.json()["id"])
        .order_by(ApiExample.sort_order)
    )).scalars().all()
    assert [x.sort_order for x in rows] == [3, 9]


@pytest.mark.asyncio
async def test_create_example_preserves_response_format(session):
    """POST 创建 example 必须保留 response_format（曾丢失，格式页签重置）。"""
    _, _, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            json={"name": "xml", "response_format": "xml",
                  "response_body": "<a/>", "status_code": 200},
            headers=_bearer("alice"),
        )
    assert r.status_code == 201, r.text
    assert r.json()["response_format"] == "xml"


@pytest.mark.asyncio
async def test_recycle_roundtrip_preserves_sort_order(session):
    """dump/restore 必须保留 Api 及 examples 的 sort_order。"""
    from app.services.recycle import dump_api_full, restore_api_from_snapshot

    _, p, api = await _setup(session)
    api.sort_order = 5
    session.add_all([
        ApiExample(api_id=api.id, name="e1", sort_order=4, **_FULL),
        ApiExample(api_id=api.id, name="e2", sort_order=8, **_FULL),
    ])
    await session.commit()
    snap = await dump_api_full(session, api)
    assert snap["sort_order"] == 5
    restored = await restore_api_from_snapshot(session, p.id, snap, directory_id=0)
    assert restored.sort_order == 5
    rows = (await session.execute(
        select(ApiExample)
        .where(ApiExample.api_id == restored.id)
        .order_by(ApiExample.sort_order)
    )).scalars().all()
    assert [x.sort_order for x in rows] == [4, 8]
    await session.rollback()
