"""审计日志模块测试。

覆盖：
- 各资源类型 create/update/delete 时写入审计日志
- 快照内容正确性
- 查询分页和筛选
- 权限校验（非成员 403）
- 用户删除后审计记录保留
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_user(session, username: str = "alice", is_admin: bool = False):
    u = User(
        username=username,
        password_hash=hash_password("p"),
        is_admin=is_admin,
    )
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def _seed_project(session, owner: User, code: str = "demo"):
    p = Project(code=code, name=code, owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


@pytest.mark.asyncio
async def test_project_create_writes_audit(session):
    """创建项目应写入一条 action=create 的审计日志。"""
    u = await _seed_user(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "demo", "name": "Demo"},
        )
    assert r.status_code == 201

    # 验证审计日志已写入
    logs = (await session.execute(select(AuditLog))).scalars().all()
    assert len(logs) == 1
    log = logs[0]
    assert log.action == "create"
    assert log.resource_type == "project"
    assert log.username == "alice"
    assert log.snapshot_before is None
    assert log.snapshot_after is not None
    assert log.snapshot_after["code"] == "demo"
    assert log.snapshot_after["name"] == "Demo"


@pytest.mark.asyncio
async def test_project_update_writes_audit_with_snapshots(session):
    """修改项目应写入 before/after 快照。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}",
            headers=_bearer("alice"),
            json={"name": "Demo Renamed"},
        )
    assert r.status_code == 200

    logs = (await session.execute(select(AuditLog))).scalars().all()
    assert len(logs) == 1
    log = logs[0]
    assert log.action == "update"
    assert log.snapshot_before["name"] == "demo"
    assert log.snapshot_after["name"] == "Demo Renamed"


@pytest.mark.asyncio
async def test_project_delete_writes_audit_and_retains_it(session):
    """删除项目应写入 before 快照（after 为 None），且删除后审计记录保留。

    2026-08-29 修复（0010 迁移）：project_id FK 由 CASCADE 改为 SET NULL，
    审计记录的生命周期独立于被审计对象——"删除项目"这条审计本身必须存活，
    否则追溯链断裂（谁在什么时候删了哪个项目将无从查起）。
    """
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # 先制造一条 create 审计（属于将被删除的项目 p）
        await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "/orders"},
        )
        r = await c.delete(
            f"/api/v1/projects/{p.id}",
            headers=_bearer("alice"),
        )
    assert r.status_code == 204

    # 关键断言：被删项目的审计记录仍在（project_id 已置空），action 覆盖 create+delete
    logs = (await session.execute(select(AuditLog))).scalars().all()
    assert len(logs) >= 1, "删除项目后审计记录不得被级联清除"
    actions = {log.action for log in logs}
    assert "delete" in actions
    assert "create" in actions
    # 本测试里所有审计都发生在项目 p 上（用户在此项目内建了 API 再删项目），
    # 因此全部记录的 project_id 都应为 NULL；若混入其他项目的记录则跳过置空断言
    for log in logs:
        if log.action == "create":
            assert log.project_id is None, (
                "项目删除后其 create 审计的 project_id 应为 NULL（SET NULL）"
            )


@pytest.mark.asyncio
async def test_api_create_writes_audit(session):
    """创建 API 应写入审计日志。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "/orders"},
        )
    assert r.status_code == 201

    logs = (await session.execute(select(AuditLog))).scalars().all()
    assert len(logs) == 1
    log = logs[0]
    assert log.action == "create"
    assert log.resource_type == "api"
    assert log.resource_name == "GET /orders"


@pytest.mark.asyncio
async def test_example_update_writes_audit(session):
    """修改 example 应写入 before/after 快照。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # Create API first
        r = await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "/orders"},
        )
        api_id = r.json()["id"]

        # Create example
        r = await c.post(
            f"/api/v1/apis/{api_id}/examples",
            headers=_bearer("alice"),
            json={"name": "成功", "response_body": '{"ok": true}'},
        )
        example_id = r.json()["id"]

        # Update example
        r = await c.put(
            f"/api/v1/examples/{example_id}",
            headers=_bearer("alice"),
            json={"response_body": '{"ok": false}'},
        )
    assert r.status_code == 200

    logs = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "example")
    )).scalars().all()
    update_logs = [l for l in logs if l.action == "update"]
    assert len(update_logs) == 1
    log = update_logs[0]
    assert log.snapshot_before["response_body"] == '{"ok": true}'
    assert log.snapshot_after["response_body"] == '{"ok": false}'


@pytest.mark.asyncio
async def test_directory_operations_write_audit(session):
    """目录创建/重命名/删除都应写入审计日志。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # Create
        r = await c.post(
            f"/api/v1/projects/{p.id}/directories",
            headers=_bearer("alice"),
            json={"name": "orders", "parent_id": 0},
        )
        assert r.status_code == 201
        dir_id = r.json()["id"]

        # Update
        r = await c.put(
            f"/api/v1/directories/{dir_id}",
            headers=_bearer("alice"),
            json={"name": "orders-v2"},
        )
        assert r.status_code == 200

        # Delete
        r = await c.delete(
            f"/api/v1/directories/{dir_id}",
            headers=_bearer("alice"),
        )
        assert r.status_code == 204

    logs = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "directory")
    )).scalars().all()
    assert len(logs) == 3
    actions = [l.action for l in logs]
    assert "create" in actions
    assert "update" in actions
    assert "delete" in actions


@pytest.mark.asyncio
async def test_member_add_remove_writes_audit(session):
    """添加/移除成员应写入审计日志。"""
    owner = await _seed_user(session, "owner")
    member = await _seed_user(session, "member")
    p = await _seed_project(session, owner)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # Add member
        r = await c.post(
            f"/api/v1/projects/{p.id}/members",
            headers=_bearer("owner"),
            json={"username": "member"},
        )
        assert r.status_code == 201

        # Remove member
        r = await c.delete(
            f"/api/v1/projects/{p.id}/members/{member.id}",
            headers=_bearer("owner"),
        )
        assert r.status_code == 204

    logs = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "member")
    )).scalars().all()
    assert len(logs) == 2
    assert logs[0].action == "create"
    assert logs[1].action == "delete"


@pytest.mark.asyncio
async def test_list_audit_logs_pagination_and_filter(session):
    """审计日志查询：分页 + 按 resource_type/action 筛选。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # Create an API and an example to generate two audit records
        r = await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "/a"},
        )
        api_id = r.json()["id"]
        await c.post(
            f"/api/v1/apis/{api_id}/examples",
            headers=_bearer("alice"),
            json={"name": "ex1"},
        )

        # List all
        r = await c.get(
            f"/api/v1/projects/{p.id}/audit-logs",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2

    # Filter by resource_type
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/audit-logs",
            headers=_bearer("alice"),
            params={"resource_type": "api"},
        )
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["resource_type"] == "api"


@pytest.mark.asyncio
async def test_audit_logs_require_membership(session):
    """非成员不能查看审计日志。"""
    owner = await _seed_user(session, "owner")
    outsider = await _seed_user(session, "outsider")
    p = await _seed_project(session, owner)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/audit-logs",
            headers=_bearer("outsider"),
        )
    # Private project, outsider is not a member → 403
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_audit_log_survives_user_deletion(session):
    """用户被删除后，其审计记录应保留（user_id=NULL, username 保留）。

    注意：actor 不能是 project owner，否则 owner 删除 → 项目 CASCADE 删除
    → 审计日志也 CASCADE 清除。用 owner 创建项目，actor 作为成员操作。
    """
    owner = await _seed_user(session, "owner")
    actor = await _seed_user(session, "actor")
    p = await _seed_project(session, owner)
    # 把 actor 加为成员，使其有权限操作
    session.add(ProjectMember(project_id=p.id, user_id=actor.id))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("actor"),
            json={"method": "GET", "path": "/x"},
        )

    # 删除 actor 用户（不影响 project，因为 owner 是另一个人）
    await session.delete(actor)
    await session.commit()

    logs = (await session.execute(select(AuditLog))).scalars().all()
    assert len(logs) == 1
    log = logs[0]
    assert log.user_id is None
    assert log.username == "actor"


@pytest.mark.asyncio
async def test_audit_filters_and_export(session):
    """REQ-040：时间/关键字筛选 + CSV 导出。"""
    from datetime import datetime, timedelta, timezone
    from httpx import ASGITransport as _T, AsyncClient as _C
    from app.main import app as _app
    from app.models.audit_log import AuditLog

    u = User(username="admin", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(AuditLog(project_id=None, user_id=u.id, username="admin",
                         action="delete", resource_type="project",
                         resource_name="旧项目", snapshot_before={"code": "oldproj"},
                         created_at=now - timedelta(days=10)))
    session.add(AuditLog(project_id=None, user_id=u.id, username="admin",
                         action="create", resource_type="api",
                         resource_name="新接口", snapshot_before=None,
                         created_at=now))
    await session.commit()
    h = {"Authorization": f"Bearer {create_access_token('admin')}"}
    async with _C(transport=_T(app=_app), base_url="http://test") as c:
        r = await c.get("/api/v1/audit-logs", headers=h, params={"keyword": "oldproj"})
        assert r.status_code == 200, r.text
        assert r.json()["total"] == 1
        r2 = await c.get("/api/v1/audit-logs", headers=h,
                         params={"since": (now - timedelta(days=1)).isoformat()})
        assert r2.json()["total"] == 1
        r3 = await c.get("/api/v1/audit-logs/export", headers=h,
                         params={"resource_type": "project"})
        assert r3.status_code == 200, r3.text
        assert "旧项目" in r3.text


@pytest.mark.asyncio
async def test_clean_expired_keeps_deletes(session):
    """REQ-041：超期清理保留 delete 动作。"""
    from datetime import datetime, timedelta
    from httpx import ASGITransport as _T, AsyncClient as _C
    from app.main import app as _app
    from app.models.audit_log import AuditLog

    u = User(username="admin", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    old = datetime.utcnow() - timedelta(days=200)
    session.add(AuditLog(project_id=None, user_id=None, username="admin",
                         action="delete", resource_type="project",
                         resource_name="X", created_at=old))
    session.add(AuditLog(project_id=None, user_id=None, username="admin",
                         action="update", resource_type="api",
                         resource_name="Y", created_at=old))
    await session.commit()
    h = {"Authorization": f"Bearer {create_access_token('admin')}"}
    async with _C(transport=_T(app=_app), base_url="http://test") as c:
        r = await c.post("/api/v1/audit-logs/clean-expired?days=180", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == 1
        # 非 admin 403
        session.add(User(username="bob", password_hash=hash_password("p")))
        await session.commit()
        h2 = {"Authorization": f"Bearer {create_access_token('bob')}"}
        r2 = await c.post("/api/v1/audit-logs/clean-expired", headers=h2)
        assert r2.status_code == 403


@pytest.mark.asyncio
async def test_list_audit_logs_page_size_upper_limit_is_200(session):
    """两个审计列表的 page_size 上限都是 200（前端 page-sizes 的最大档），不是 100。

    两个端点一起钉：
    - GET /projects/{id}/audit-logs  ← ProjectSettingsView.vue 的审计列表
    - GET /audit-logs                 ← AuditLogsView.vue

    判别力：任一处 le=200 改回 le=100，对应那条 200 断言立刻红。
    """
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    # 205 条审计：足够证明 page_size=200 时真取回 200 条
    for i in range(205):
        session.add(AuditLog(project_id=p.id, user_id=u.id, username="alice",
                             action="update", resource_type="api",
                             resource_name=f"api-{i:03d}"))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        for url in (f"/api/v1/projects/{p.id}/audit-logs", "/api/v1/audit-logs"):
            ok = await c.get(url, params={"page_size": 200}, headers=_bearer("alice"))
            assert ok.status_code == 200, f"{url}: {ok.text}"
            body = ok.json()
            assert body["page_size"] == 200, url
            assert body["total"] == 205, url
            assert len(body["items"]) == 200, url

            over = await c.get(url, params={"page_size": 201}, headers=_bearer("alice"))
            # 上限还在（不是被改成无上限）
            assert over.status_code == 422, f"{url}: {over.text}"
            err = over.json()["detail"][0]
            assert err["loc"] == ["query", "page_size"], url
            assert err["type"] == "less_than_equal", url


# ---------------------------------------------------------------------------
# 分页不得对宽载荷列排序（不变式，非症状）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_audit_list_never_sorts_the_wide_snapshot_columns(session):
    """审计列表分页**绝不允许**对 snapshot_before/after 排序。

    为什么钉不变式而不是钉症状（2026-10-08 实测得出的教训）
    ------------------------------------------------------
    症状是 ``ERROR 1038 Out of sort memory`` → 冒泡成通用 500
    「服务器内部错误，请稍后再试」。但**造一行大 JSON 复现不了它**：
    实测 LIMIT ≤100 时优化器走 ``ix_mockplat_audit_logs_created_at``
    （``Backward index scan``，无 filesort）；只有 LIMIT 够大（生产库 729 行时
    切换点在 97/98 之间，406 行的表上在 100/200 之间）才会退化成
    ``type: ALL`` + ``Using filesort``，而 filesort 把整行塞进
    ``sort_buffer_size``（本机 262144 = 256KB），一条 15.3MB 的快照行直接爆掉。
    也就是说：**触发条件是 planner 启发式 + 页大小**，写成「插几行大 JSON」的
    用例必然脆（我第一版就这么写的，6 行的表上恒绿）。

    所以这里直接断言根因不变式：分页只允许对**窄**查询排序，宽行一律按主键回表
    取。这条在任何数据量、任何 planner 决策下都成立，也正是修复后应满足的形状。
    """
    from sqlalchemy import event

    from app.db import engine as app_engine

    u = await _seed_user(session, "wideq", is_admin=True)
    p = await _seed_project(session, u)
    for i in range(3):
        session.add(AuditLog(
            project_id=p.id, username=u.username, action="update",
            resource_type="example", resource_id=i, resource_name=f"e{i}",
            snapshot_after={"response_body": "x" * 2048},
        ))
    await session.commit()

    seen: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(app_engine.sync_engine, "before_cursor_execute", _capture)
    try:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            # 两个列表端点走同一个 _fetch_page()，缺一个覆盖就等于只守了半边
            for url in ("/api/v1/audit-logs",
                        f"/api/v1/projects/{p.id}/audit-logs"):
                seen.clear()
                r = await c.get(url, headers=_bearer("wideq"),
                                params={"page_size": 200})
                assert r.status_code == 200, f"{url} → {r.text[:200]}"

                _norm = lambda s: " ".join(s.split()).upper()  # noqa: E731

                ordered = [s for s in seen if "ORDER BY" in _norm(s)]
                offending = [s for s in ordered
                             if "SNAPSHOT_BEFORE" in _norm(s)
                             or "SNAPSHOT_AFTER" in _norm(s)]
                assert not offending, (
                    f"{url} 把整份前后快照拖进排序了 —— 这正是 1038 的成因：\n"
                    + "\n---\n".join(offending)
                )

                # 分页必须有一条「只按 created_at/id 排序」的窄查询（索引扫描，免排序）
                narrow = [s for s in ordered
                          if "SNAPSHOT_BEFORE" not in _norm(s)
                          and "SNAPSHOT_AFTER" not in _norm(s)]
                assert narrow, (
                    f"{url} 没有窄的分页查询：分页仍在直接对宽行排序。\n实际语句：\n"
                    + "\n---\n".join(seen)
                )

                # 排序必须有 id 兜底：created_at 大量并列（实测同一秒有多条），
                # 缺兜底会让翻页漏行/重行
                for s in narrow:
                    if "AUDIT_LOGS" in _norm(s) and "LIMIT" in _norm(s):
                        assert "ID" in _norm(s).split("ORDER BY", 1)[1], (
                            f"{url} 分页排序缺 id 兜底，"
                            f"并列 created_at 会导致翻页漏行/重行：\n{s}"
                        )
    finally:
        event.remove(app_engine.sync_engine, "before_cursor_execute", _capture)
