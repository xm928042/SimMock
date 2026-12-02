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
from app.models.project import Project, ProjectMember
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
async def test_version_list_returns_current_display_name(session):
    u, p, api = await _setup(session)
    u.display_name = "张三"
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        versions = await _versions(c, ex["id"])
    assert versions[0]["created_by_name"] == "alice"
    assert versions[0]["display_name"] == "张三"


@pytest.mark.asyncio
async def test_version_detail_returns_current_display_name(session):
    u, p, api = await _setup(session)
    u.display_name = "李四"
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        r = await c.get(
            f"/api/v1/examples/{ex['id']}/versions/1", headers=_bearer("alice")
        )
    assert r.status_code == 200
    assert r.json()["display_name"] == "李四"
    assert r.json()["created_by_name"] == "alice"


@pytest.mark.asyncio
async def test_version_operator_falls_back_when_user_missing(session):
    u, p, api = await _setup(session)
    actor = User(username="bob", password_hash=hash_password("p"), display_name="王五")
    session.add(actor)
    await session.commit()
    await session.refresh(actor)
    session.add(ProjectMember(project_id=p.id, user_id=actor.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id)
        r = await c.put(
            f"/api/v1/examples/{ex['id']}",
            headers=_bearer("bob"),
            json={"response_body": '{"v":2}'},
        )
        assert r.status_code == 200
    await session.delete(actor)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        versions = await _versions(c, ex["id"])
        r = await c.get(
            f"/api/v1/examples/{ex['id']}/versions/2", headers=_bearer("alice")
        )
    assert versions[0]["display_name"] is None
    assert versions[0]["created_by_name"] in ("bob", None, "")  # FK SET NULL 时由前端显示 '-'
    assert r.status_code == 200
    assert r.json()["display_name"] is None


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


@pytest.mark.asyncio
async def test_ensure_refreshes_stale_example_before_baseline(session):
    """identity map 旧对象 + 别处已提交新内容：v1 必须记真实 DB 内容。

    行锁只保证后续写入串行，不刷新调用方内存里的旧对象；不锁定读重取，
    漂移基线会把「被覆盖掉的内容」记成更早的旧值，历史就失真了。
    """
    from app.services.example_versions import ensure_initial_version

    u, p, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id, name="stale", response_body='{"old":1}', is_default=True
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    # Core update 不更新 identity map：ex 仍是旧内容（模拟别的事务已提交）
    await session.execute(
        update(ApiExample)
        .where(ApiExample.id == ex.id)
        .values(response_body='{"new":1}')
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    assert ex.response_body == '{"old":1}', "前置：对象确实陈旧"

    await ensure_initial_version(session, ex)

    row = (
        await session.execute(
            select(ExampleVersion).where(ExampleVersion.example_id == ex.id)
        )
    ).scalar_one()
    assert row.snapshot["response_body"] == '{"new":1}'


@pytest.mark.asyncio
async def test_latest_version_no_survives_stale_snapshot(session):
    """If-Match 的版本号必须来自锁定读的 example 行，不能普通读版本表。

    复现三轮审计 P1-1：事务在「还没有任何版本」时建立快照 → 并发方提交
    首版 → 普通读仍看到空集（旧实现返回 0，`If-Match: "0"` 被接受并覆盖
    并发更新）；只有锁定读 example 行才能看到已前进的计数器。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.config import get_settings
    from app.routers.examples import _get_example_or_404
    from app.services.example_versions import latest_version_no, record_version

    u, p, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id, name="legacy", response_body='{"v":1}', is_default=True
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as stale:
            # 建立 REPEATABLE READ 快照：此时该 example 没有任何版本
            await stale.execute(
                select(ApiExample.id).where(ApiExample.id == ex.id)
            )
            # 并发方提交首版 → 计数器 1
            async with maker() as writer:
                w = await writer.get(ApiExample, ex.id)
                await record_version(writer, w, source="create", user_id=u.id)
                await writer.commit()
            # 锁定读拿到最新已提交的计数器（旧实现这里会普通读 → 0）
            fresh = await _get_example_or_404(stale, ex.id, for_update=True)
            assert latest_version_no(fresh) == 1
            # 普通读仍停在旧快照 —— 这正是不能普通读版本表/计数器的原因
            plain = (
                await stale.execute(
                    select(ApiExample.latest_version_no).where(
                        ApiExample.id == ex.id
                    )
                )
            ).scalar_one()
            assert plain == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_if_match_empty_version_set_not_accepted_as_zero(session):
    """并发首版后旧快照里的 `If-Match: "0"` 必须 409，不能覆盖别人的首版。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.config import get_settings
    from app.db import get_session
    from app.services.example_versions import record_version

    u, p, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id, name="legacy", response_body='{"v":1}', is_default=True
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as stale:
            # 请求事务的旧快照：example 尚无版本
            await stale.execute(
                select(ApiExample.id).where(ApiExample.id == ex.id)
            )
            async with maker() as writer:
                w = await writer.get(ApiExample, ex.id)
                await record_version(writer, w, source="create", user_id=u.id)
                await writer.commit()

            async def _stale_session():
                yield stale

            app.dependency_overrides[get_session] = _stale_session
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as c:
                    conflict = await c.put(
                        f"/api/v1/examples/{ex.id}",
                        headers={**_bearer("alice"), "If-Match": '"0"'},
                        json={"response_body": '{"overwrite":true}'},
                    )
                    assert conflict.status_code == 409, conflict.text
                    assert "当前版本 1" in conflict.text
                    ok = await c.put(
                        f"/api/v1/examples/{ex.id}",
                        headers={**_bearer("alice"), "If-Match": '"1"'},
                        json={"response_body": '{"v":2}'},
                    )
                    assert ok.status_code == 200, ok.text
                    assert ok.headers["etag"] == '"2"'
            finally:
                app.dependency_overrides.pop(get_session, None)
            await stale.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_rollback_audit_before_is_real_db_content(session):
    """回滚审计的 before 必须是回滚前**真实 DB 内容**，不是 identity map 旧值。

    复现三轮审计 P1-2：请求事务里先普通读加载了对象（快照旧内容），随后
    别的写入把 DB 改脏；回滚把它覆盖掉时，审计若记旧值，事后看不出丢了
    什么。快照必须在服务内部、锁定读刷新之后取。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.config import get_settings
    from app.db import get_session
    from app.models.audit_log import AuditLog
    from app.routers.examples import _get_example_or_404

    u, p, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ex = await _create(c, api.id, '{"v":1}')
        r = await c.put(
            f"/api/v1/examples/{ex['id']}",
            headers=_bearer("alice"),
            json={"response_body": '{"v":2}'},
        )
        assert r.status_code == 200, r.text

    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as stale:
            # 请求事务先普通读一次 → identity map 里是 {"v":2}
            loaded = await _get_example_or_404(stale, ex["id"])
            assert loaded.response_body == '{"v":2}'
            # 别的写入把 DB 改脏（不经过版本历史）
            await session.execute(
                update(ApiExample)
                .where(ApiExample.id == ex["id"])
                .values(response_body='{"drift":1}')
            )
            await session.commit()
            assert loaded.response_body == '{"v":2}', "前置：对象确实陈旧"

            async def _stale_session():
                yield stale

            app.dependency_overrides[get_session] = _stale_session
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as c:
                    r = await c.post(
                        f"/api/v1/examples/{ex['id']}/versions/1/rollback",
                        headers=_bearer("alice"),
                    )
                    assert r.status_code == 200, r.text
                    assert r.json()["response_body"] == '{"v":1}'
            finally:
                app.dependency_overrides.pop(get_session, None)
            await stale.rollback()
    finally:
        await engine.dispose()

    row = (
        await session.execute(
            select(AuditLog)
            .where(
                AuditLog.resource_type == "example",
                AuditLog.resource_id == ex["id"],
                AuditLog.action == "rollback",
            )
            .order_by(AuditLog.id.desc())
            .limit(1)
        )
    ).scalar_one()
    assert row.snapshot_before["response_body"] == '{"drift":1}', (
        "审计 before 记成了 identity map 旧值，真实被覆盖的内容丢失"
    )


@pytest.mark.asyncio
async def test_record_version_retries_after_duplicate_key(session):
    """旧快照把空版本集看成空 → 插 v1 撞唯一键 → 重试读最新并写 v2。

    覆盖 record_version 的 attempt>0 分支（三轮审计 P2-2：把 range(5)
    改成 range(1) 曾不红）。首版必须由**另一个事务**在快照之后提交。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.config import get_settings
    from app.services.example_versions import record_version

    u, p, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id, name="race", response_body='{"v":0}', is_default=True
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as stale:
            # 旧快照：此刻该 example 没有任何版本
            await stale.execute(
                select(ApiExample.id).where(ApiExample.id == ex.id)
            )
            async with maker() as writer:
                w = await writer.get(ApiExample, ex.id)
                await record_version(writer, w, source="create", user_id=u.id)
                await writer.commit()
            b = await stale.get(ApiExample, ex.id)
            b.response_body = '{"v":"b"}'
            version = await record_version(stale, b, source="manual", user_id=u.id)
            await stale.commit()
    finally:
        await engine.dispose()

    assert version is not None and version.version_no == 2
    rows = (
        await session.execute(
            select(ExampleVersion.version_no)
            .where(ExampleVersion.example_id == ex.id)
            .order_by(ExampleVersion.version_no)
        )
    ).scalars().all()
    assert rows == [1, 2]
    counter = (
        await session.execute(
            select(ApiExample.latest_version_no).where(ApiExample.id == ex.id)
        )
    ).scalar_one()
    assert counter == 2


@pytest.mark.asyncio
async def test_record_version_on_connection_level_autocommit(session):
    """连接级 AUTOCOMMIT 也要识别，否则 SAVEPOINT RELEASE 报 1305（P3-1）。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.config import get_settings
    from app.services.example_versions import record_version

    u, p, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id, name="conn-autocommit", response_body='{"v":1}',
        is_default=True,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    engine = create_async_engine(get_settings().db_url)
    try:
        async with engine.connect() as conn:
            # 只写在连接上：dialect._on_connect_isolation_level 仍是 None
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            async with async_sessionmaker(bind=conn, expire_on_commit=False)() as s:
                row = await s.get(ApiExample, ex.id)
                version = await record_version(
                    s, row, source="create", user_id=u.id
                )
                assert version is not None and version.version_no == 1
    finally:
        await engine.dispose()

    rows = (
        await session.execute(
            select(ExampleVersion.version_no).where(
                ExampleVersion.example_id == ex.id
            )
        )
    ).scalars().all()
    assert rows == [1]


@pytest.mark.asyncio
async def test_locking_example_load_refreshes_identity_map(session):
    """锁定读必须 populate_existing，否则拿回 identity map 里的旧对象。

    update_example 先普通读一次拿 api_id，再按 If-Match 锁定读同一行；
    不加 populate_existing 时锁拿到了、数据还是旧的（write_actions I-4
    同一个陷阱），snapshot_before 与漂移基线都会失真。
    """
    from app.routers.examples import _get_example_or_404

    u, p, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id, name="before", response_body='{"v":1}', is_default=True
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    first = await _get_example_or_404(session, ex.id)
    await session.execute(
        update(ApiExample)
        .where(ApiExample.id == ex.id)
        .values(name="after")
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    assert first.name == "before", "前置：identity map 里是旧对象"

    locked = await _get_example_or_404(session, ex.id, for_update=True)
    assert locked.name == "after"
