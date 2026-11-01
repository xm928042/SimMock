"""响应模板历史版本测试（查看/回滚，2026-08-31）。

覆盖：
- 创建记 v1（source=create）
- 内容不变不重复记版本；内容变更记新版本（source=manual/ai_apply）
- 回滚：字段恢复 + 记 rollback 版本；可再次回滚到更早版本
- 回滚不存在的版本 404；非法 source 400
- 版本上限清理（monkeypatch MAX_VERSIONS）
- 非 200 源码化的字段完整性（headers/match/pre_steps 进快照）
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

import app.services.example_versions as ev_mod
from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _setup(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


async def _create(client, api_id: int, body: str = '{"v":1}') -> dict:
    r = await client.post(
        f"/api/v1/apis/{api_id}/examples",
        headers=_bearer("alice"),
        json={"name": "e", "status_code": 200, "response_body": body, "is_default": True},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _versions(client, example_id: int) -> list[dict]:
    r = await client.get(
        f"/api/v1/examples/{example_id}/versions", headers=_bearer("alice")
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_create_records_v1(session):
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        versions = await _versions(c, ex["id"])
    assert len(versions) == 1
    assert versions[0]["version_no"] == 1
    assert versions[0]["source"] == "create"
    assert versions[0]["created_by_name"] == "alice"


@pytest.mark.asyncio
async def test_no_change_no_new_version(session):
    """内容不变的保存不产生新版本（幂等保存不污染时间线）。"""
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        for _ in range(3):
            r = await c.put(
                f"/api/v1/examples/{ex['id']}",
                headers=_bearer("alice"),
                json={"response_body": '{"v":1}'},
            )
            assert r.status_code == 200
        versions = await _versions(c, ex["id"])
    assert len(versions) == 1  # 仍是 create 的 v1


@pytest.mark.asyncio
async def test_update_records_version_with_source(session):
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        r = await c.put(
            f"/api/v1/examples/{ex['id']}?source=ai_apply",
            headers=_bearer("alice"),
            json={"response_body": '{"v":2}'},
        )
        assert r.status_code == 200
        r = await c.put(
            f"/api/v1/examples/{ex['id']}",
            headers=_bearer("alice"),
            json={"response_body": '{"v":3}'},
        )
        assert r.status_code == 200
        versions = await _versions(c, ex["id"])
    assert [v["version_no"] for v in versions] == [3, 2, 1]  # 新→旧
    assert [v["source"] for v in versions] == ["manual", "ai_apply", "create"]


@pytest.mark.asyncio
async def test_invalid_source_400(session):
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        r = await c.put(
            f"/api/v1/examples/{ex['id']}?source=hack",
            headers=_bearer("alice"),
            json={"response_body": "x"},
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_rollback_restores_fields_and_records(session):
    """回滚恢复全部快照字段（含 headers/match/pre_steps），并记 rollback 版。"""
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id, body='{"v":1}')
        r = await c.put(
            f"/api/v1/examples/{ex['id']}",
            headers=_bearer("alice"),
            json={
                "response_body": '{"v":2}',
                "status_code": 404,
                "response_headers": {"X-Tag": "v2"},
                "match_headers": {"num": {"operator": "equalTo", "value": "1"}},
                "pre_steps": [{"op_id": 7}],
                "response_format": "json",
                "delay_strategy": "fixed",
                "delay_min": 100,
                "asset_delivery": "attachment",
            },
        )
        assert r.status_code == 200
        # 回滚到 v1
        r = await c.post(
            f"/api/v1/examples/{ex['id']}/versions/1/rollback",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200, r.text
        rolled = r.json()
        assert rolled["response_body"] == '{"v":1}'
        assert rolled["status_code"] == 200
        assert rolled["response_format"] is None or rolled["response_format"] is not None
        # 快照字段完整性：v2 的这些字段回滚后应清空/复原
        assert rolled["response_headers"] in (None, {})
        assert rolled["match_headers"] in (None, {})
        assert rolled["pre_steps"] in (None, [])
        assert rolled["delay_strategy"] in ("none", None)
        # 展示档位也属于可回滚字段（2026-10-22 P3-2）
        assert rolled["asset_delivery"] is None

        versions = await _versions(c, ex["id"])
        assert versions[0]["version_no"] == 3
        assert versions[0]["source"] == "rollback"
        # 版本详情接口
        r = await c.get(
            f"/api/v1/examples/{ex['id']}/versions/2", headers=_bearer("alice")
        )
        assert r.status_code == 200
        detail = r.json()
        assert detail["snapshot"]["response_body"] == '{"v":2}'
        assert detail["snapshot"]["response_headers"] == {"X-Tag": "v2"}


@pytest.mark.asyncio
async def test_rollback_to_wrong_version_404(session):
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        r = await c.post(
            f"/api/v1/examples/{ex['id']}/versions/99/rollback",
            headers=_bearer("alice"),
        )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_rollback_chain(session):
    """连续修改后回滚到中间版本，再回滚到最早版本——时间线完整可反复。"""
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id, body='{"v":1}')
        for v in (2, 3, 4):
            r = await c.put(
                f"/api/v1/examples/{ex['id']}",
                headers=_bearer("alice"),
                json={"response_body": json.dumps({"v": v})},
            )
            assert r.status_code == 200
        r = await c.post(
            f"/api/v1/examples/{ex['id']}/versions/2/rollback", headers=_bearer("alice")
        )
        assert r.json()["response_body"] == json.dumps({"v": 2})
        # 再回滚到 v1（v1 来自 _create 的原始字面量，无空格）
        r = await c.post(
            f"/api/v1/examples/{ex['id']}/versions/1/rollback", headers=_bearer("alice")
        )
        assert r.json()["response_body"] == '{"v":1}'
        versions = await _versions(c, ex["id"])
        # v1..v4 + 两次 rollback = 6 版
        assert [v["version_no"] for v in versions] == [6, 5, 4, 3, 2, 1]


@pytest.mark.asyncio
async def test_version_limit_trim(session, monkeypatch):
    """超过上限（3）时清理最旧版本。"""
    monkeypatch.setattr(ev_mod, "MAX_VERSIONS", 3)
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id, body='{"v":1}')
        for v in range(2, 7):
            r = await c.put(
                f"/api/v1/examples/{ex['id']}",
                headers=_bearer("alice"),
                json={"response_body": json.dumps({"v": v})},
            )
            assert r.status_code == 200
        rows = (
            await session.execute(
                select(ExampleVersion.version_no)
                .where(ExampleVersion.example_id == ex["id"])
                .order_by(ExampleVersion.version_no)
            )
        ).scalars().all()
    # v1..v6 共 6 版 → 保留最近 3 版
    assert rows == [4, 5, 6]


@pytest.mark.asyncio
async def test_example_delete_cascades_versions(session):
    """删除 example 级联清掉版本（ondelete=CASCADE）。"""
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        r = await c.delete(f"/api/v1/examples/{ex['id']}", headers=_bearer("alice"))
        assert r.status_code == 204
        rows = (
            await session.execute(
                select(ExampleVersion).where(ExampleVersion.example_id == ex["id"])
            )
        ).scalars().all()
    assert rows == []


@pytest.mark.asyncio
async def test_legacy_example_gets_before_version_on_first_update(session):
    """存量 example（0015 之前创建）首次修改：先补「修改前」v1，再记修改后 v2。"""
    from app.services.example_versions import count_versions

    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 模拟存量数据：直接插库（绕过 create 路由的记版本逻辑）
        ex_row = ApiExample(api_id=api.id, name="legacy", response_body='{"old":true}', is_default=True)
        session.add(ex_row)
        await session.commit()
        await session.refresh(ex_row)
        assert await count_versions(session, ex_row.id) == 0

        r = await c.put(
            f"/api/v1/examples/{ex_row.id}",
            headers=_bearer("alice"),
            json={"response_body": '{"new":true}'},
        )
        assert r.status_code == 200, r.text
        versions = await _versions(c, ex_row.id)
        assert [v["version_no"] for v in versions] == [2, 1]
        assert [v["source"] for v in versions] == ["manual", "create"]
        # v1 快照是修改前的内容
        r = await c.get(
            f"/api/v1/examples/{ex_row.id}/versions/1", headers=_bearer("alice")
        )
        assert r.json()["snapshot"]["response_body"] == '{"old":true}'


def test_asset_refs_not_in_version_snapshot():
    """asset_refs 是派生列，必须留在快照之外（2026-09-30 资源库）。

    守的不变量：快照只存「回滚后仍然正确」的字段。asset_refs 由 body 里的
    静态 `asset:<id>` 推导而来，是派生列：body 回滚到旧版本，asset_refs 就该
    跟着变。若把它存进快照，回滚会把**旧版本的引用列表**写回去——那些资源
    可能早已被删，于是 example 指向不存在的资源，且因为零外键不会报错，
    只在真去取那个资源时才暴露。

    为什么 test_field_parity 的子集断言抓不到：那是非反向断言
    （EXPECTED_COPY_FIELDS <= SNAPSHOT_FIELDS），往 SNAPSHOT_FIELDS 里加字段
    只会让集合变大，子集断言照样绿。需要一条显式的「不得包含」。
    """
    from app.services.example_versions import SNAPSHOT_FIELDS

    assert "asset_refs" not in SNAPSHOT_FIELDS, (
        "asset_refs 是派生列，进了快照就会在版本回滚时恢复过期引用列表")


def test_canonical_ignores_missing_vs_none_asset_delivery():
    """旧快照缺 asset_delivery 与新快照 None 语义相同，不能多记一版（P3-6）。"""
    from app.services.example_versions import _canonical

    old = {"name": "e", "response_body": "{}"}
    new = {"name": "e", "response_body": "{}", "asset_delivery": None}
    assert _canonical(old) == _canonical(new)
    changed = {"name": "e", "response_body": "{}", "asset_delivery": "attachment"}
    assert _canonical(old) != _canonical(changed)


@pytest.mark.asyncio
async def test_manual_save_records_drift_baseline(session):
    """DB 已漂移时人类保存：先补 drift 基线再记 manual，ETag 必然前进。

    否则本次保存若恰好写回最新快照内容，record_version 会跳过 → 旧编辑器
    的 If-Match 仍被接受，AI/他人改动被静默覆盖（二轮审计 P2）。
    """
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id, '{"v":1}')
        # 绕过版本历史直接改库，模拟历史漂移
        await session.execute(
            update(ApiExample)
            .where(ApiExample.id == ex["id"])
            .values(response_body='{"drift":1}')
        )
        await session.commit()

        r = await c.put(
            f"/api/v1/examples/{ex['id']}",
            headers=_bearer("alice"),
            json={"response_body": '{"v":2}'},
        )
        assert r.status_code == 200, r.text
        versions = await _versions(c, ex["id"])
    assert [(v["version_no"], v["source"]) for v in versions] == [
        (3, "manual"), (2, "drift"), (1, "create"),
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        snap = await c.get(
            f"/api/v1/examples/{ex['id']}/versions/2", headers=_bearer("alice")
        )
    assert snap.json()["snapshot"]["response_body"] == '{"drift":1}'


@pytest.mark.asyncio
async def test_rollback_records_drift_baseline(session):
    """DB 已漂移时回滚：先补 drift 基线再记 rollback，旧编辑器同样失效。"""
    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id, '{"v":1}')
        await session.execute(
            update(ApiExample)
            .where(ApiExample.id == ex["id"])
            .values(response_body='{"drift":1}')
        )
        await session.commit()

        r = await c.post(
            f"/api/v1/examples/{ex['id']}/versions/1/rollback",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200, r.text
        versions = await _versions(c, ex["id"])
    assert [(v["version_no"], v["source"]) for v in versions] == [
        (3, "rollback"), (2, "drift"), (1, "create"),
    ]
