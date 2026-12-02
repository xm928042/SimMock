"""Wave 2A 后端性能优化回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, select, text, update

from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.request_log import RequestLog
from app.models.system_setting import SystemSetting
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services import mock_cache, outbound_guard, scheduler, system_settings, upstream_snapshots


@pytest.mark.asyncio
async def test_mock_cache_ignores_unrelated_bulk_write_and_unrelated_rollback(session):
    """无关表批量写与未加载缓存会话的回滚不清空 mock_cache；目标表批量写仍失效。"""
    u = User(username="w2-mc", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)

    p = Project(code="w2-mc", name="w2-mc", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    api = Api(project_id=p.id, method="GET", path="/ping", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    ex = ApiExample(api_id=api.id, is_default=True, status_code=200, response_body='{"v":1}')
    session.add(ex)
    await session.commit()

    from app.db import SessionLocal

    mock_cache.clear()
    async with SessionLocal() as s_loader:
        assert await mock_cache.get_project(s_loader, "w2-mc") is not None
        assert await mock_cache.get_examples(s_loader, api.id)
        entries_before = mock_cache.stats()["entries"]
        assert entries_before >= 2

        # 1. 无关表批量 delete/update 不清缓存
        async with SessionLocal() as s_other:
            await s_other.execute(
                delete(UpstreamSnapshot).where(UpstreamSnapshot.project_id == p.id)
            )
            await s_other.commit()
            assert mock_cache.stats()["entries"] == entries_before

            # 2. 未加载过 mock 缓存、未改监控表的会话回滚不清缓存
            await s_other.execute(select(User.id).limit(1))
            await s_other.rollback()
            assert mock_cache.stats()["entries"] == entries_before

        # 3. 监控表批量 update 立即失效
        async with SessionLocal() as s_mut:
            await s_mut.execute(
                update(ApiExample)
                .where(ApiExample.id == ex.id)
                .values(response_body='{"v":2}')
            )
            await s_mut.commit()
        assert mock_cache.stats()["entries"] == 0

        # 4. 加载过缓存的会话回滚必须清空缓存
        async with SessionLocal() as s_rb:
            assert await mock_cache.get_project(s_rb, "w2-mc") is not None
            assert mock_cache.stats()["entries"] >= 1
            await s_rb.rollback()
            assert mock_cache.stats()["entries"] == 0


@pytest.mark.asyncio
async def test_system_settings_cache_hits_and_invalidation(session):
    """system_settings 缓存降低查询次数；写失效与未提交事务隔离正确。"""
    from app.db import SessionLocal, engine

    system_settings.clear_cache()
    await system_settings.set_setting(session, "jwt_expires_min", "90", None)

    sql_count = 0

    def _count_queries(conn, cursor, statement, parameters, context, executemany):
        nonlocal sql_count
        if "simmock_system_settings" in statement:
            sql_count += 1

    sync_engine = engine.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _count_queries)
    try:
        system_settings.clear_cache()
        async with SessionLocal() as s1:
            items = await system_settings.get_effective_settings(s1)
            assert any(i["key"] == "jwt_expires_min" and i["effective"] == 90 for i in items)
            assert sql_count == 1  # 冷启动一次全表查（而非 35+ 次）

            # 热命中 0 次 DB 查询
            v = await system_settings.get_int_setting(s1, "jwt_expires_min", 60)
            items2 = await system_settings.get_effective_settings(s1)
            assert v == 90
            assert len(items2) == len(items)
            assert sql_count == 1

        # 未提交写：同会话读到未提交新值，但不能污染其他并发会话缓存
        async with SessionLocal() as s_uncommitted:
            row = (
                await s_uncommitted.execute(
                    select(SystemSetting).where(SystemSetting.key == "jwt_expires_min")
                )
            ).scalar_one()
            row.value = "120"
            await s_uncommitted.flush()
            assert await system_settings.get_stored_value(s_uncommitted, "jwt_expires_min") == "120"

            async with SessionLocal() as s_other:
                # 提交前并发会话仍看到已提交值 90
                assert await system_settings.get_stored_value(s_other, "jwt_expires_min") == "90"

            await s_uncommitted.rollback()

        # ORM 批量 update 触发缓存失效
        await session.execute(
            update(SystemSetting)
            .where(SystemSetting.key == "jwt_expires_min")
            .values(value="45")
        )
        await session.commit()
        async with SessionLocal() as s_after:
            assert await system_settings.get_stored_value(s_after, "jwt_expires_min") == "45"
    finally:
        event.remove(sync_engine, "before_cursor_execute", _count_queries)


@pytest.mark.asyncio
async def test_outbound_guard_tightens_without_stale_cache(session, monkeypatch):
    """outbound_guard 直查 DB，即使绕过本地清缓存，收紧 SSRF 策略也能立即生效（无多 worker 延迟）。"""
    for var in ("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "SIMMOCK_OUTBOUND_ALLOWLIST"):
        monkeypatch.delenv(var, raising=False)
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        system_settings.clear_cache()
        await system_settings.set_setting(session, "outbound_allow_private", "true", None)
        p1 = await outbound_guard.get_outbound_policy_async()
        assert p1.allow_private is True
        assert outbound_guard.is_http_private_allowed() is True

        # 模拟其他 worker 直接改库收紧策略：先写入本地缓存，再直接绕过 Session 事件用原生连接改库
        await system_settings.load_all_stored_values(session)
        from app.db import engine

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE simmock_system_settings SET `value`='false' WHERE `key`='outbound_allow_private'"
                )
            )
        p2 = await outbound_guard.get_outbound_policy_async()
        assert p2.allow_private is False
        assert outbound_guard.is_http_private_allowed() is False
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_mock_cache_dirty_session_and_epoch_race_protection(session):
    """F1 回归：dirty session 跳过全局缓存；epoch 变化阻止并发读回填旧快照。"""
    u = User(username="w2-f1", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="w2-f1", name="orig-name", owner_id=u.id)
    session.add(p)
    await session.commit()

    from app.db import SessionLocal

    mock_cache.clear()
    # 1. epoch 不匹配拒绝写入
    ep = mock_cache.current_epoch()
    mock_cache.clear()
    mock_cache._put(("project", "w2-f1"), p, size=64, expected_epoch=ep)
    assert mock_cache.stats()["entries"] == 0

    # 2. 同会话 flush 后读写不污染其他会话全局缓存
    async with SessionLocal() as s_dirty:
        proj_dirty = (
            await s_dirty.execute(select(Project).where(Project.code == "w2-f1"))
        ).scalar_one()
        proj_dirty.name = "uncommitted-name"
        await s_dirty.flush()
        got_dirty = await mock_cache.get_project(s_dirty, "w2-f1")
        assert got_dirty is not None and got_dirty.name == "uncommitted-name"

        async with SessionLocal() as s_clean:
            got_clean = await mock_cache.get_project(s_clean, "w2-f1")
            assert got_clean is not None and got_clean.name == "orig-name"
        await s_dirty.rollback()


@pytest.mark.asyncio
async def test_system_settings_unflushed_orm_edit_is_visible_and_isolated(session):
    """F3 回归：同会话未显式 flush 的 ORM 修改可被 get_stored_value 读到且不污染其他会话。"""
    from app.db import SessionLocal

    system_settings.clear_cache()
    await system_settings.set_setting(session, "jwt_expires_min", "75", None)
    await system_settings.load_all_stored_values(session)

    async with SessionLocal() as s1:
        row = (
            await s1.execute(select(SystemSetting).where(SystemSetting.key == "jwt_expires_min"))
        ).scalar_one()
        row.value = "135"
        # 未调 s1.flush()，直接读必须看到未提交值 135
        assert await system_settings.get_stored_value(s1, "jwt_expires_min") == "135"
        async with SessionLocal() as s2:
            assert await system_settings.get_stored_value(s2, "jwt_expires_min") == "75"
        await s1.rollback()


@pytest.mark.asyncio
async def test_narrow_projections_preserve_contract(session):
    """窄列投影接口（logs list/export/last-request, assets list, search, tree）字段完整。"""
    owner = User(username="w2-proj", password_hash=hash_password("p"))
    session.add(owner)
    await session.commit()
    await session.refresh(owner)

    proj = Project(code="w2-proj", name="Wave2 Proj", owner_id=owner.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)

    d = Directory(project_id=proj.id, name="users-dir", parent_id=0, sort_order=1)
    session.add(d)
    await session.commit()
    await session.refresh(d)

    api = Api(
        project_id=proj.id,
        directory_id=d.id,
        method="POST",
        path="/orders",
        name="CreateOrder",
        description="long desc",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)

    ex = ApiExample(api_id=api.id, name="ex-ok", is_default=True, status_code=201, response_body='{"ok":1}')
    session.add(ex)
    await session.commit()

    log = RequestLog(
        project_id=proj.id,
        api_id=api.id,
        api_name="CreateOrder",
        example_id=ex.id,
        example_name="ex-ok",
        request_method="POST",
        request_path="/orders?token=secret",
        request_headers={"x-req": "1"},
        request_query={"token": "secret"},
        request_body='{"item":"book"}',
        response_status=201,
        response_body='{"big":"x"}',
        response_body_raw='{"big":"raw"}',
        latency_ms=12,
        delay_ms=0,
        total_ms=12,
        client_ip="127.0.0.1",
        matched_rule="exact",
    )
    session.add(log)
    asset = Asset(
        project_id=proj.id,
        kind="url",
        name="doc-url",
        mime="text/plain",
        filename="doc.txt",
        size_bytes=0,
        url="https://example.com/a.txt",
        delivery="attachment",
    )
    session.add(asset)
    await session.commit()
    await session.refresh(log)

    headers = {"Authorization": f"Bearer {create_access_token('w2-proj')}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r_tree = await c.get(f"/api/v1/projects/{proj.id}/tree", headers=headers)
        assert r_tree.status_code == 200
        tree = r_tree.json()
        assert tree["directories"][0]["apis"][0]["name"] == "CreateOrder"

        r_logs = await c.get(f"/api/v1/projects/{proj.id}/logs", headers=headers)
        assert r_logs.status_code == 200
        assert r_logs.json()["items"][0]["api_name"] == "CreateOrder"
        assert "secret" not in (r_logs.json()["items"][0]["request_path"] or "")

        r_last = await c.get(
            f"/api/v1/projects/{proj.id}/logs/last-request?api_id={api.id}",
            headers=headers,
        )
        assert r_last.status_code == 200
        assert r_last.json()["request_body"] == '{"item":"book"}'

        r_csv = await c.get(f"/api/v1/projects/{proj.id}/logs/export?format=csv", headers=headers)
        assert r_csv.status_code == 200
        assert "CreateOrder" in r_csv.text

        r_json = await c.get(f"/api/v1/projects/{proj.id}/logs/export?format=json", headers=headers)
        assert r_json.status_code == 200
        assert r_json.json()[0]["example_name"] == "ex-ok"

        r_assets = await c.get(f"/api/v1/projects/{proj.id}/assets", headers=headers)
        assert r_assets.status_code == 200
        assert r_assets.json()["items"][0]["name"] == "doc-url"
        assert "content_b64" not in r_assets.json()["items"][0]

        r_search = await c.get("/api/v1/search?q=CreateOrder", headers=headers)
        assert r_search.status_code == 200
        assert r_search.json()["apis"][0]["name"] == "CreateOrder"

        r_search_log = await c.get(f"/api/v1/search?q={log.id}", headers=headers)
        assert r_search_log.status_code == 200
        assert r_search_log.json()["logs"][0]["id"] == log.id


@pytest.mark.asyncio
async def test_audit_readonly_authz_and_batched_clean_expired(session, monkeypatch):
    """审计列表拒绝 viewer 与公开项目访客；clean-expired 分批删除且保留 delete。"""
    from app.routers import audit as audit_router

    owner = User(username="w2-aud-owner", password_hash=hash_password("p"))
    viewer = User(username="w2-aud-viewer", password_hash=hash_password("p"))
    visitor = User(username="w2-aud-visitor", password_hash=hash_password("p"))
    admin = User(username="w2-aud-admin", password_hash=hash_password("p"), is_admin=True)
    session.add_all([owner, viewer, visitor, admin])
    await session.commit()
    for u in (owner, viewer, visitor, admin):
        await session.refresh(u)

    proj = Project(code="w2-aud", name="w2-aud", owner_id=owner.id, is_public=True)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)

    session.add(ProjectMember(project_id=proj.id, user_id=viewer.id, role="viewer"))
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=200)
    for i in range(5):
        session.add(
            AuditLog(
                project_id=proj.id,
                user_id=owner.id,
                username="w2-aud-owner",
                action="update",
                resource_type="api",
                resource_name=f"api-{i}",
                created_at=old,
            )
        )
    session.add(
        AuditLog(
            project_id=proj.id,
            user_id=owner.id,
            username="w2-aud-owner",
            action="delete",
            resource_type="api",
            resource_name="keep-delete",
            created_at=old,
        )
    )
    await session.commit()

    monkeypatch.setattr(audit_router, "_AUDIT_CLEAN_BATCH", 2)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        h_viewer = {"Authorization": f"Bearer {create_access_token('w2-aud-viewer')}"}
        h_visitor = {"Authorization": f"Bearer {create_access_token('w2-aud-visitor')}"}
        h_owner = {"Authorization": f"Bearer {create_access_token('w2-aud-owner')}"}
        h_admin = {"Authorization": f"Bearer {create_access_token('w2-aud-admin')}"}

        assert (await c.get(f"/api/v1/projects/{proj.id}/audit-logs", headers=h_viewer)).status_code == 403
        assert (await c.get(f"/api/v1/projects/{proj.id}/audit-logs", headers=h_visitor)).status_code == 403
        r_owner = await c.get(f"/api/v1/projects/{proj.id}/audit-logs", headers=h_owner)
        assert r_owner.status_code == 200 and r_owner.json()["total"] == 6

        r_clean = await c.post("/api/v1/audit-logs/clean-expired?days=180", headers=h_admin)
        assert r_clean.status_code == 200
        assert r_clean.json()["deleted"] == 5

    left = (await session.execute(select(AuditLog).where(AuditLog.project_id == proj.id))).scalars().all()
    assert len(left) == 1 and left[0].action == "delete"


@pytest.mark.asyncio
async def test_upstream_snapshot_cleanup_offloaded_when_scheduler_running(session, monkeypatch):
    """scheduler 运行时 record_snapshot 不走内联清理；cleanup_all_projects 能后台清理。"""
    u = User(username="w2-us", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="w2-us", name="w2-us", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    expired_at = datetime.now(timezone.utc) - timedelta(hours=2)
    session.add(
        UpstreamSnapshot(
            project_id=p.id,
            session_key="old-sess",
            api_id=99,
            example_id=99,
            status_code=200,
            body='{"old":1}',
            updated_at=expired_at,
        )
    )
    await session.commit()

    called = 0

    async def spy_maybe_cleanup(sess, pid):
        nonlocal called
        called += 1
        return False

    monkeypatch.setattr(upstream_snapshots, "_maybe_cleanup", spy_maybe_cleanup)
    monkeypatch.setattr(scheduler, "is_upstream_cleanup_running", lambda: True)
    await upstream_snapshots.record_snapshot(
        session,
        project_id=p.id,
        session_key="s1",
        api_id=100,
        example_id=100,
        status_code=200,
        body_text='{"ok":1}',
        return_snapshot=False,
    )
    assert called == 0

    # F4 回归：当仅其他调度任务存活、上游清理任务退出时（is_running=True 但 is_upstream_cleanup_running=False），必须走兜底清理
    monkeypatch.setattr(scheduler, "is_running", lambda: True)
    monkeypatch.setattr(scheduler, "is_upstream_cleanup_running", lambda: False)
    await upstream_snapshots.record_snapshot(
        session,
        project_id=p.id,
        session_key="s2",
        api_id=101,
        example_id=101,
        status_code=200,
        body_text='{"ok":2}',
        return_snapshot=False,
    )
    assert called == 1

    res = await upstream_snapshots.cleanup_all_projects()
    assert res["locked"] is False
    assert res["deleted"] == 1
