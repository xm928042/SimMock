"""审计日志模块测试。

覆盖：
- 各资源类型 create/update/delete 时写入审计日志
- 快照内容正确性
- 查询分页和筛选
- 权限校验（非成员 403）
- 用户删除后审计记录保留
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.errors import AppError
from app.main import app
from app.models.audit_log import AuditLog
from app.models.example import ApiExample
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
    实测 LIMIT ≤100 时优化器走 ``ix_simmock_audit_logs_created_at``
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


# ---------------------------------------------------------------------------
# 快照瘦身：超限载荷不进审计表（2026-10-08）
# ---------------------------------------------------------------------------

async def test_oversized_snapshot_field_is_replaced_by_an_explicit_marker(session):
    """超限字段换成**对象**标记，其余字段一个不少。

    标记必须是对象而不是「截断后的字符串」：前端 auditDiff.ts 对 object 走 JSON
    分支、对字符串走短串/长串分支 —— 截断字符串在界面上看起来和真值一样，
    就是本项目吃过两次的「绿灯 + 静默」陷阱。
    """
    from app.services.audit_writer import (
        MAX_SNAPSHOT_FIELD_BYTES,
        shrink_snapshot,
    )

    big = "x" * (MAX_SNAPSHOT_FIELD_BYTES + 1)
    out = shrink_snapshot({
        "id": 1,
        "name": "示例",
        "status_code": 200,
        "response_body": big,
        "response_headers": {"X-A": "1"},
    })

    assert out["response_body"] == {
        "__truncated__": True,
        "original_bytes": MAX_SNAPSHOT_FIELD_BYTES + 1,
        "original_chars": MAX_SNAPSHOT_FIELD_BYTES + 1,
        "limit_bytes": MAX_SNAPSHOT_FIELD_BYTES,
    }
    # 「只保留关键数据」= 配置字段全部保留，不是只留几项
    assert out["id"] == 1
    assert out["name"] == "示例"
    assert out["status_code"] == 200
    assert out["response_headers"] == {"X-A": "1"}


async def test_snapshot_limit_is_measured_in_bytes_not_characters(session):
    """阈值按 **UTF-8 字节**判，不按字符。

    本项目已经吃过字符/字节差的亏（VALUE_MAX_BYTES：21846 个汉字 = 65538 字节，
    过了 60000 字符的线却撞上 MySQL 1406，500 逃逸）。审计表要 bound 的是存储，
    所以必须按字节；用中文做的载荷尤其容易踩。
    """
    from app.services.audit_writer import (
        MAX_SNAPSHOT_FIELD_BYTES,
        shrink_snapshot,
        truncated_fields,
    )

    # 汉字 UTF-8 占 3 字节：字符数远低于阈值，字节数早就超了
    han = "响" * (MAX_SNAPSHOT_FIELD_BYTES // 3 + 10)
    assert len(han) < MAX_SNAPSHOT_FIELD_BYTES, "前提：字符数没超阈值"
    assert len(han.encode("utf-8")) > MAX_SNAPSHOT_FIELD_BYTES, "前提：字节数超了"

    out = shrink_snapshot({"response_body": han})
    assert truncated_fields(out) == ["response_body"], (
        "按字符判会让 3 倍膨胀的中文载荷整个进审计表 —— 就是 id=844 那 15.3MB 的成因"
    )


async def test_nested_oversized_fields_are_truncated_with_dotted_paths(session):
    """嵌套结构里的超限值也要拦，且路径要报到能让人看懂。"""
    from app.services.audit_writer import (
        MAX_SNAPSHOT_FIELD_BYTES,
        shrink_snapshot,
        truncated_fields,
    )

    big = "y" * (MAX_SNAPSHOT_FIELD_BYTES + 1)
    out = shrink_snapshot({
        "response_body": "小",
        "match_body": {"payload": big, "mode": "exact"},
        "pre_steps": [{"note": big}],
        "response_headers": {"X-Big": big},
    })

    got = sorted(truncated_fields(out))
    assert got == [
        "match_body.payload",
        "pre_steps[0].note",
        "response_headers.X-Big",
    ], f"实际：{got}"
    # 小的照旧完整
    assert out["response_body"] == "小"
    assert out["match_body"]["mode"] == "exact"


async def test_example_update_does_not_put_a_giant_body_into_the_audit_row(session):
    """端到端：改一个巨型响应的示例，审计行里**不该**出现那个正文。

    这是实测那15.3MB 审计行（id=844）的直接对应物。
    """
    from app.services.audit_writer import MAX_SNAPSHOT_FIELD_BYTES, truncated_fields

    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/big"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "大", "response_body": "small"})
        ex_id = r.json()["id"]

        giant = "z" * (MAX_SNAPSHOT_FIELD_BYTES * 2 + 7)
        r = await c.put(f"/api/v1/examples/{ex_id}",
                        headers=_bearer("alice"),
                        json={"response_body": giant})
    assert r.status_code == 200

    log = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "example",
                               AuditLog.action == "update")
    )).scalars().one()
    assert log.snapshot_after["response_body"] == {
        "__truncated__": True,
        "original_bytes": len(giant.encode()),
        "original_chars": len(giant),
        "limit_bytes": MAX_SNAPSHOT_FIELD_BYTES,
    }
    assert truncated_fields(log.snapshot_after) == ["response_body"]
    # 关键数据还在
    assert log.snapshot_after["name"] == "大"
    assert log.snapshot_before["response_body"] == "small"


async def test_restore_refuses_a_truncated_snapshot_instead_of_writing_half(session):
    """截断过的快照**拒绝还原**，绝不写回半份正文。

    写回一个被砍掉尾部的响应体是真实的数据损坏，而且界面上完全看不出来。
    """
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/r"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]

    # 手工造一条「改前快照被截断」的 update 审计
    cut_log = AuditLog(
        project_id=p.id, username="alice", action="update",
        resource_type="example", resource_id=ex_id, resource_name="原",
        snapshot_before={"api_id": api_id, "name": "原",
                         "response_body": {"__truncated__": True,
                                            "original_bytes": 16_000_005,
                                            "original_chars": 16_000_005,
                                            "limit_bytes": 262_144}},
        snapshot_after=None,
    )
    session.add(cut_log)
    await session.commit()
    # 按 action 精确定位：**不能**只按 resource_type 取 —— 建示例本身也写了一条
    # example 的 create 审计，`first()` 会拿到那一条，于是测的其实是「create 不支持
    # 还原」这条既有分支，截断守卫根本没被走到（这个坑我自己踩了一次）。
    log_id = (await session.execute(
        select(AuditLog.id).where(AuditLog.resource_type == "example",
                                  AuditLog.action == "update")
    )).scalars().one()

    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/audit-logs/{log_id}/restore",
                         headers=_bearer("alice"))

    assert r.status_code == 400, r.text[:300]
    body = r.json()
    # vendor-neutral：说清是哪个字段、为什么，不透出引擎原文
    assert "response_body" in (body.get("message") or "")
    assert "截断" in (body.get("message") or "")
    for leak in ("Out of sort", "Traceback", "1406", "MySQL"):
        assert leak not in json.dumps(body, ensure_ascii=False), f"透出了 {leak}"

    # 关键：示例正文没被动过
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}', "截断的快照竟然写回了示例"


@pytest.mark.asyncio
async def test_demoted_admin_cannot_restore_project_with_stale_identity(session):
    """项目还原没有 Project 锁可持，但必须当前读身份。

    请求开始后被降权的管理员不能凭请求期 is_admin 还原已删项目
    （Round 6 P1-2）。直接调用端点函数，才能构造「内存里仍是旧管理员」。
    """
    from app.routers.audit import restore_audit_log

    admin = await _seed_user(session, "restore-admin", is_admin=True)
    owner = await _seed_user(session, "restore-owner")
    log = AuditLog(
        project_id=None, user_id=owner.id, username=owner.username,
        action="delete", resource_type="project", resource_name="已删项目",
        snapshot_before={
            "code": "restore-demoted", "name": "已删项目", "owner_id": owner.id,
        },
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)

    await session.execute(
        text("UPDATE simmock_users SET is_admin = 0 WHERE id = :uid"),
        {"uid": admin.id},
    )
    assert admin.is_admin is True, "测试前提：内存里仍是请求期快照"

    with pytest.raises(AppError) as excinfo:
        await restore_audit_log(
            audit_id=log.id, session=session, current_user=admin,
        )
    assert excinfo.value.key == "errors.audit.adminOnlyProjectRestore"


async def test_restore_still_works_for_a_snapshot_that_was_not_truncated(session):
    """没被截断的快照照旧能还原 —— 守卫不能变成「一律拒绝」。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/r2"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]
        r = await c.put(f"/api/v1/examples/{ex_id}", headers=_bearer("alice"),
                        json={"response_body": '{"v":2}'})
    assert r.status_code == 200

    log = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "example",
                               AuditLog.action == "update"))).scalars().one()
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))

    assert r.status_code == 200, r.text[:300]
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}', "没被截断的快照没能还原回去"


@pytest.mark.asyncio
async def test_restore_placeholder_snapshot_is_rejected_not_fake_success(session):
    """撤销留痕的占位快照不是列字段 → 明确 400，不能 setattr 后返回 200。

    第三轮审计 P1-4：旧实现把快照每个键 setattr，`undone_action_id`/`via`
    不是列，flush 成功、接口 200，实际零修改 —— 用户看到"已还原"被误导。
    """
    from app.services.recycle import RESTORE_BLOCKED_KEY

    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/ph"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]
    log = AuditLog(
        project_id=p.id, username="ai:alice", action="update",
        resource_type="example", resource_id=ex_id, resource_name="原",
        snapshot_before={"undone_action_id": 999, "via": "ai_assistant",
                         RESTORE_BLOCKED_KEY: "ai_undo_marker"},
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}', "占位快照竟然改动了模板"


@pytest.mark.asyncio
async def test_restore_snapshot_with_only_unknown_keys_is_rejected(session):
    """无标记但没有任何列字段的快照（历史占位）也不能假成功。

    与上一条分开：上一条被 RESTORE_BLOCKED_KEY 提前拦下，走不到
    `_apply_snapshot_columns` 的零字段守卫；这里用无标记快照验证守卫本身。
    """
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/unk"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, username="alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"foo": 1, "bar": "baz"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    assert "可还原" in (r.json().get("message") or "")
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}'


@pytest.mark.asyncio
async def test_restore_project_requires_delete_action_and_full_snapshot(session):
    """项目 update/空快照不得被"还原"成同名空项目（第三轮审计 P1-4）。"""
    await _seed_user(session, "root", is_admin=True)
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # update 审计：快照是 ProjectRead，不含结构 → 拒绝
        upd = AuditLog(
            project_id=p.id, username="alice", action="update",
            resource_type="project", resource_id=p.id, resource_name="demo",
            snapshot_before={"code": "demo", "name": "demo"},
        )
        # delete 审计但快照为空 → 拒绝（防建出名为 restored 的空壳）
        empty = AuditLog(
            project_id=None, username="ai:alice", action="delete",
            resource_type="project", resource_id=10_000, resource_name="x",
            snapshot_before={},
        )
        session.add_all([upd, empty])
        await session.commit()
        await session.refresh(upd)
        await session.refresh(empty)
        r1 = await c.post(f"/api/v1/audit-logs/{upd.id}/restore",
                          headers=_bearer("root"))
        r2 = await c.post(f"/api/v1/audit-logs/{empty.id}/restore",
                          headers=_bearer("root"))
    assert r1.status_code == 400, r1.text[:300]
    assert r2.status_code == 400, r2.text[:300]
    # 没有多出任何项目（包括 name="restored" 的空壳）
    rows = (await session.execute(select(Project))).scalars().all()
    assert [row.code for row in rows] == ["demo"]


@pytest.mark.asyncio
async def test_restore_rejects_legacy_ai_snapshot_without_marker(session):
    """升级前已落库的 AI 删除审计没有 marker，也必须拒绝（第四轮审计 P1）。

    快照结构本身是完整的 dump 形状，截断检查也过；只靠 marker 的话存量行
    仍会"返回 200 但只还原骨架"（dev 库 audit 386 实证）。读时按 username
    前缀兜底，不依赖回填迁移。
    """
    await _seed_user(session, "root", is_admin=True)
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    legacy = AuditLog(
        project_id=None, username="ai:admin", action="delete",
        resource_type="project", resource_id=999, resource_name="旧项目",
        snapshot_before={"code": "legacy-ai", "name": "旧项目",
                         "directories": [], "root_apis": []},
    )
    session.add(legacy)
    await session.commit()
    await session.refresh(legacy)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/audit-logs/{legacy.id}/restore",
                         headers=_bearer("root"))
    assert r.status_code == 400, r.text[:300]
    codes = (await session.execute(select(Project.code))).scalars().all()
    assert codes == ["demo"], "存量 AI 快照竟然建出了项目"


@pytest.mark.asyncio
async def test_restore_legacy_ai_api_placeholder_is_400_not_500(session):
    """更早的 C7 API 占位快照（无 method/path）不得 500（第四轮审计 P2-1）。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    legacy = AuditLog(
        project_id=p.id, username="ai:alice", action="delete",
        resource_type="api", resource_id=999, resource_name="旧接口",
        snapshot_before={"via": "ai_assistant", "confirm": True},
    )
    session.add(legacy)
    await session.commit()
    await session.refresh(legacy)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/audit-logs/{legacy.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    assert "AI 助手" in (r.json().get("message") or "")


@pytest.mark.asyncio
async def test_restore_allows_ai_update_audit(session):
    """不能一刀切拦掉所有 AI 审计：C4/C5 apply 的 update 快照含真实列字段，
    此前可还原，收窄守卫后必须保持（第五轮审计 P2-1）。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/ai-upd"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":2}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=None, username="ai:alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"response_body": '{"v":1}', "via": "ai_assistant"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 200, r.text[:300]
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}'


@pytest.mark.asyncio
async def test_restore_rejects_untrusted_legacy_ai_update_snapshot(session):
    """M-2 修复前的 AI update 审计 before==after，都是应用后的新值。

    还原它等于把 AI 新值当"改前值"覆盖当前人工内容（第六轮审计 P2-A）。
    """
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/m2"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":3}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=None, username="ai:alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"response_body": '{"v":2}', "via": "ai_assistant"},
            snapshot_after={"response_body": '{"v":2}', "via": "ai_assistant"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    assert r.json().get("message_key") == "errors.audit.aiSnapshotUntrusted"
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":3}', "假 before 覆盖了当前内容"


@pytest.mark.asyncio
async def test_restore_not_blocked_for_human_ai_user_update_same_snapshot(session):
    """人类 ai: 用户、user_id 非空：即使 before==after 也必须放行。

    锁定守卫的 user_id is None 负向条件，防"一刀切拦 AI 审计"回归。
    """
    u = await _seed_user(session, "ai:bar")
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("ai:bar"),
                         json={"method": "GET", "path": "/human-upd"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("ai:bar"),
                         json={"name": "原", "response_body": '{"v":3}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=u.id, username="ai:bar", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"response_body": '{"v":1}'},
            snapshot_after={"response_body": '{"v":1}'},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("ai:bar"))
    assert r.status_code == 200, r.text[:300]
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}'


@pytest.mark.asyncio
async def test_restore_ai_update_ignores_via_when_comparing(session):
    """before/after 只有 via 不同 → 仍视为失真快照（锁定 via 过滤）。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/via"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":3}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=None, username="ai:alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"response_body": '{"v":2}', "via": "ai_assistant"},
            snapshot_after={"response_body": '{"v":2}', "via": "ai_undo"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    assert r.json().get("message_key") == "errors.audit.aiSnapshotUntrusted"


@pytest.mark.asyncio
async def test_restore_legacy_undo_snapshot_blocked_by_its_own_guard(session):
    """无 marker 的旧撤销占位快照：命中 undone_action_id 守卫，而非零字段兜底。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/undo-old"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=u.id, username="alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"undone_action_id": 7, "via": "ai_assistant"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    # 零字段兜底的文案不同：必须命中"AI 助手"守卫，证明 undone_action_id
    # 分支独立生效（去掉它测试仍然 400 但消息不同）。
    assert "AI 助手" in (r.json().get("message") or "")


@pytest.mark.asyncio
async def test_restore_ai_update_can_restore_pre_steps(session):
    """C5（pre_steps）的 AI update 审计同样可还原（第五轮 P2-1 的 C5 侧）。"""
    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/pre"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=None, username="ai:alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"pre_steps": [{"op_id": 1}], "via": "ai_assistant"},
            snapshot_after={"pre_steps": [{"op_id": 2}], "via": "ai_assistant"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 200, r.text[:300]
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.pre_steps == [{"op_id": 1}]


@pytest.mark.asyncio
async def test_restore_not_blocked_for_human_ai_prefixed_user(session):
    """真实人类用户名以 ai: 开头时不能被误拦（第五轮审计 P2-2）。

    只按 username 前缀判断会把这个人所有删除审计都锁死；AI 审计的
    特征是 user_id 为空（write_audit 传字符串用户）。
    """
    u = await _seed_user(session, "ai:foo")
    p = await _seed_project(session, u)
    log = AuditLog(
        project_id=p.id, user_id=u.id, username="ai:foo", action="delete",
        resource_type="api", resource_id=999, resource_name="GET /human",
        snapshot_before={"method": "GET", "path": "/human", "examples": []},
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("ai:foo"))
    assert r.status_code == 200, r.text[:300]
    from app.models.api import Api

    paths = (await session.execute(
        select(Api.path).where(Api.project_id == p.id))).scalars().all()
    assert "/human" in paths


@pytest.mark.asyncio
async def test_restore_marker_blocks_even_human_username(session):
    """marker 分支独立于 username 生效（第五轮审计 P2-4）。"""
    from app.services.recycle import RESTORE_BLOCKED_KEY

    u = await _seed_user(session)
    p = await _seed_project(session, u)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/apis",
                         headers=_bearer("alice"),
                         json={"method": "GET", "path": "/mk"})
        api_id = r.json()["id"]
        r = await c.post(f"/api/v1/apis/{api_id}/examples",
                         headers=_bearer("alice"),
                         json={"name": "原", "response_body": '{"v":1}'})
        ex_id = r.json()["id"]
        log = AuditLog(
            project_id=p.id, user_id=u.id, username="alice", action="update",
            resource_type="example", resource_id=ex_id, resource_name="原",
            snapshot_before={"response_body": '{"v":9}',
                             RESTORE_BLOCKED_KEY: "ai_undo_marker"},
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)
        r = await c.post(f"/api/v1/audit-logs/{log.id}/restore",
                         headers=_bearer("alice"))
    assert r.status_code == 400, r.text[:300]
    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == ex_id))).scalar_one()
    assert row.response_body == '{"v":1}'


@pytest.mark.asyncio
async def test_write_audit_truncates_long_resource_name(session):
    """审计名称统一截到列宽，长 API path 不再把业务请求打成 1406。"""
    from app.services.audit_writer import write_audit

    u = await _seed_user(session)
    p = await _seed_project(session, u)
    long_name = "/" + "x" * 300
    log = await write_audit(
        session, project_id=p.id, user=u, action="create",
        resource_type="api", resource_id=None, resource_name=long_name,
        snapshot_before=None, snapshot_after=None,
    )
    await session.commit()
    await session.refresh(log)
    max_len = AuditLog.__table__.c.resource_name.type.length or 0
    assert log.resource_name == long_name[:max_len]
    assert log.resource_name.startswith("/xxx"), "截断必须保留前缀，不能留尾部"


@pytest.mark.asyncio
async def test_audit_export_never_selects_the_wide_snapshot_columns(session):
    """导出 CSV **不得**把两个快照 JSON 列拉进 SELECT。

    CSV 只写 7 个窄字段（id/project_id/username/action/resource_type/
    resource_name/created_at），而 ``select(AuditLog)`` 会把整份快照实例化进内存
    —— 实测库里一条快照就是 15.3MB，``limit 20000`` 意味着这可以是几十 GB 的
    无用分配。live 实测：改前 0.196s，改后 0.042s。
    """
    from sqlalchemy import event

    from app.db import engine as app_engine

    u = await _seed_user(session, "expq", is_admin=True)
    await _seed_project(session, u)

    seen: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(app_engine.sync_engine, "before_cursor_execute", _capture)
    try:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/api/v1/audit-logs/export", headers=_bearer("expq"))
    finally:
        event.remove(app_engine.sync_engine, "before_cursor_execute", _capture)

    assert r.status_code == 200, r.text[:200]
    # 表头必须还是那 7 列（别把投影改窄到丢字段）
    assert r.text.splitlines()[0].lstrip("﻿") == (
        "id,project_id,username,action,resource_type,resource_name,created_at"
    )
    norm = lambda s: " ".join(s.split()).upper()  # noqa: E731
    selects = [s for s in seen if "AUDIT_LOGS" in norm(s) and "ORDER BY" in norm(s)]
    assert selects, f"没抓到导出的 SELECT：\n" + "\n---\n".join(seen)
    for s in selects:
        assert "SNAPSHOT_BEFORE" not in norm(s) and "SNAPSHOT_AFTER" not in norm(s), (
            "导出把宽快照列拉进 SELECT 了（CSV 并不写它们）：\n" + s
        )


@pytest.mark.asyncio
async def test_audit_list_hidden_from_viewer_and_public_guest(session):
    """审计快照可能含透传 Authorization：viewer 与公开访客不得读。"""
    owner = await _seed_user(session, "owner")
    viewer = await _seed_user(session, "viewer")
    guest = await _seed_user(session, "guest")
    p = await _seed_project(session, owner, code="audit-private")
    p.is_public = True
    session.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer"))
    session.add(AuditLog(
        project_id=p.id, user_id=owner.id, username="owner",
        action="update", resource_type="project", resource_id=p.id,
        resource_name=p.name,
        snapshot_after={"fallback_upstream": {"headers": {"Authorization": "Bearer secret"}}},
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        url = f"/api/v1/projects/{p.id}/audit-logs"
        assert (await c.get(url, headers=_bearer("viewer"))).status_code == 403
        assert (await c.get(url, headers=_bearer("guest"))).status_code == 403
        ok = await c.get(url, headers=_bearer("owner"))
        assert ok.status_code == 200, ok.text

        # 全局聚合列表同样不能把公开项目的审计快照带给 viewer/访客
        for name in ("viewer", "guest"):
            r = await c.get("/api/v1/audit-logs", headers=_bearer(name))
            assert r.status_code == 200
            assert r.json()["total"] == 0, (name, r.text)
        owner_all = await c.get("/api/v1/audit-logs", headers=_bearer("owner"))
        assert owner_all.json()["total"] >= 1

        # 导出也必须同口径：viewer/访客的 CSV 不能出现该项目资源名
        for name in ("viewer", "guest"):
            r = await c.get("/api/v1/audit-logs/export", headers=_bearer(name))
            assert r.status_code == 200
            assert p.name not in r.text, (name, r.text)
        owner_csv = await c.get("/api/v1/audit-logs/export", headers=_bearer("owner"))
        assert p.name in owner_csv.text


@pytest.mark.asyncio
async def test_audit_export_escapes_csv_formula_injection(session):
    """R6 P3-1：项目名等成员可控字段进 CSV 前要加 ' 前缀。"""
    from httpx import ASGITransport as _T, AsyncClient as _C
    from app.main import app as _app
    from app.models.audit_log import AuditLog

    u = User(username="admin", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    session.add(AuditLog(
        project_id=None, user_id=u.id, username="admin", action="update",
        resource_type="project", resource_name="=cmd|' /C calc'!A1",
    ))
    await session.commit()
    h = {"Authorization": f"Bearer {create_access_token('admin')}"}
    async with _C(transport=_T(app=_app), base_url="http://test") as c:
        r = await c.get("/api/v1/audit-logs/export", headers=h)
    assert r.status_code == 200, r.text
    assert "'=cmd|' /C calc'!A1" in r.text


# ----------------------------------------------------------------------
# 昵称显示（2026-11-13）：审计列表应返回操作者当前昵称 display_name；
# 用户被删除后回退 None（前端退回 username 快照）
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_audit_list_returns_current_display_name(session):
    owner = await _seed_user(session, "nick-owner")
    actor = User(username="nick-actor", display_name="昵称甲",
                 password_hash=hash_password("p"))
    session.add(actor)
    await session.commit()
    await session.refresh(actor)
    p = await _seed_project(session, owner, code="nick-p")
    session.add(ProjectMember(project_id=p.id, user_id=actor.id))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # actor 建接口 → 写一条 create 审计
        r = await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("nick-actor"),
            json={"method": "GET", "path": "/nick"},
        )
        assert r.status_code == 201, r.text

        # 项目级入口：返回作者当前昵称
        r = await c.get(f"/api/v1/projects/{p.id}/audit-logs", headers=_bearer("nick-owner"))
        assert r.status_code == 200, r.text
        item = r.json()["items"][0]
        assert item["username"] == "nick-actor"
        assert item["display_name"] == "昵称甲"

        # 改昵称后历史日志实时跟随（2026-11-13 裁决：显示当前昵称）
        actor.display_name = "昵称乙"
        await session.commit()
        r = await c.get(f"/api/v1/projects/{p.id}/audit-logs", headers=_bearer("nick-owner"))
        assert r.json()["items"][0]["display_name"] == "昵称乙"

        # 全局入口（/audit-logs）同口径
        r = await c.get("/api/v1/audit-logs", headers=_bearer("nick-owner"))
        assert r.status_code == 200, r.text
        assert r.json()["items"][0]["display_name"] == "昵称乙"

        # 用户被删除 → user_id SET NULL，display_name 回退 None，username 快照保留
        await session.delete(actor)
        await session.commit()
        r = await c.get(f"/api/v1/projects/{p.id}/audit-logs", headers=_bearer("nick-owner"))
        item = r.json()["items"][0]
        assert item["display_name"] is None
        assert item["username"] == "nick-actor"
