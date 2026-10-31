"""REQ-008 回收站：批量删除写审计 → 审计还原整树重建。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _setup_tree(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="rc", name="rc", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    d = Directory(project_id=p.id, parent_id=0, name="d")
    session.add(d)
    await session.commit()
    await session.refresh(d)
    sub = Directory(project_id=p.id, parent_id=d.id, name="sub")
    session.add(sub)
    await session.commit()
    await session.refresh(sub)
    a1 = Api(project_id=p.id, directory_id=sub.id, method="POST", path="/pay", name="支付")
    session.add(a1)
    await session.commit()
    await session.refresh(a1)
    session.add(ApiExample(
        api_id=a1.id, name="ok", is_default=True,
        match_body={"amt": "1"}, match_mode="any", pre_steps=[{"op_id": 9}],
        response_format="json", response_body='{"r":1}',
        asset_delivery="attachment",
    ))
    session.add(ApiExample(api_id=a1.id, name="err", status_code=500))
    a2 = Api(project_id=p.id, directory_id=0, method="GET", path="/ping", name="心跳")
    session.add(a2)
    await session.commit()
    await session.refresh(a2)
    session.add(ApiExample(api_id=a2.id, name="pong", is_default=True))
    await session.commit()
    return p, d, sub, a1, a2


async def _audit_ids(c, pid, action="delete"):
    r = await c.get(f"/api/v1/projects/{pid}/audit-logs?action={action}&page_size=50",
                    headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    return {i["resource_type"]: i["id"] for i in r.json()["items"]}


@pytest.mark.asyncio
async def test_batch_delete_then_restore_full_tree(session):
    p, d, sub, a1, a2 = await _setup_tree(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/batch-delete",
            headers=_bearer("alice"),
            json={"api_ids": [a2.id], "directory_ids": [d.id]},
        )
        assert r.status_code == 204, r.text

    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        left_a = (await s2.execute(select(Api).where(Api.project_id == p.id))).scalars().all()
        assert left_a == []
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            ids = await _audit_ids(c, p.id)
            assert ids.get("api") and ids.get("directory")
            # 先还原目录子树
            rd = await c.post(f"/api/v1/audit-logs/{ids['directory']}/restore",
                              headers=_bearer("alice"))
            assert rd.status_code == 200, rd.text
        async with _SL() as s3:
            apis = (await s3.execute(select(Api).where(Api.project_id == p.id))).scalars().all()
            by_path = {a.path: a for a in apis}
            assert "/pay" in by_path  # 子树接口回来
            exs = (await s3.execute(
                select(ApiExample).where(ApiExample.api_id == by_path["/pay"].id)
            )).scalars().all()
            assert len(exs) == 2
            ok = next(e for e in exs if e.name == "ok")
            assert ok.is_default is True  # 默认原样恢复
            assert ok.match_body == {"amt": "1"} and ok.match_mode == "any"
            assert ok.pre_steps == [{"op_id": 9}] and ok.response_format == "json"
            dirs = (await s3.execute(
                select(Directory).where(Directory.project_id == p.id)
            )).scalars().all()
            assert {x.name for x in dirs} == {"d", "sub"}
            sub2 = next(x for x in dirs if x.name == "sub")
            d2 = next(x for x in dirs if x.name == "d")
            assert sub2.parent_id == d2.id  # 父子关系回来
        # 再还原根接口
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            ra = await c.post(f"/api/v1/audit-logs/{ids['api']}/restore",
                              headers=_bearer("alice"))
            assert ra.status_code == 200, ra.text
        async with _SL() as s4:
            apis2 = (await s4.execute(select(Api).where(Api.project_id == p.id))).scalars().all()
            assert {a.path for a in apis2} == {"/pay", "/ping"}


@pytest.mark.asyncio
async def test_single_example_restore_keeps_all_fields(session):
    """单模板删除 → 还原，字段全 parity（含 BUG-002 类遗漏）。"""
    p, d, sub, a1, a2 = await _setup_tree(session)
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == a1.id, ApiExample.name == "ok")
    )).scalars().one()
    ex_id = ex.id
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.delete(f"/api/v1/examples/{ex_id}", headers=_bearer("alice"))
        assert r.status_code == 204, r.text
        logs = await c.get(
            f"/api/v1/projects/{p.id}/audit-logs?action=delete&resource_type=example&page_size=10",
            headers=_bearer("alice"))
        eid = logs.json()["items"][0]["id"]
        rr = await c.post(f"/api/v1/audit-logs/{eid}/restore", headers=_bearer("alice"))
        assert rr.status_code == 200, rr.text
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        back = (await s2.execute(
            select(ApiExample).where(ApiExample.api_id == a1.id, ApiExample.name == "ok")
        )).scalars().all()
        assert len(back) == 1
        b = back[0]
        assert b.match_body == {"amt": "1"} and b.match_mode == "any"
        assert b.pre_steps == [{"op_id": 9}] and b.response_format == "json"
        assert b.asset_delivery == "attachment"
        assert b.is_default is False  # 单条还原强制非默认，防顶掉


@pytest.mark.asyncio
async def test_project_delete_then_admin_restore(session):
    """REQ-030：删项目全量快照 → admin 还原整项目（含目录/接口/模板/成员）。"""
    admin = User(username="admin", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    u = User(username="mem", password_hash=hash_password("p"))
    session.add(u)
    u2 = User(username="mgr", password_hash=hash_password("p"))
    session.add(u2)
    await session.commit()
    await session.refresh(u)
    await session.refresh(u2)
    from app.models.project import ProjectMember

    p = Project(code="delme", name="删我", owner_id=admin.id, base_path="/b",
                global_headers={"X-G": "1"}, log_retention_days=45,
                faker_locale="en")
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=u.id, role="viewer"))
    session.add(ProjectMember(project_id=p.id, user_id=u2.id, role="admin"))
    d = Directory(project_id=p.id, parent_id=0, name="d")
    session.add(d)
    await session.commit()
    await session.refresh(d)
    a = Api(project_id=p.id, directory_id=d.id, method="GET", path="/x", name="X")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    session.add(ApiExample(api_id=a.id, name="ok", is_default=True,
                           match_query={"q": "1"}, response_body='{"r":1}'))
    await session.commit()
    pid = p.id

    def _bearer2(name: str) -> dict:
        return {"Authorization": f"Bearer {create_access_token(name)}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.delete(f"/api/v1/projects/{pid}", headers=_bearer2("admin"))
        assert r.status_code == 204, r.text
        gone = (await session.execute(select(Project).where(Project.id == pid))).scalars().all()
        # 注意：测试会话快照，用新会话确认删除
        await session.close()
        from app.db import SessionLocal as _SL
        async with _SL() as s2:
            assert (await s2.execute(select(Project).where(Project.id == pid))).scalars().all() == []
            logs = await c.get("/api/v1/audit-logs?action=delete&resource_type=project&page_size=10",
                               headers=_bearer2("admin"))
            assert logs.status_code == 200, logs.text
            items = [i for i in logs.json()["items"] if (i.get("resource_name") or "") == "删我"]
            assert items, logs.text[:300]
            lid = items[0]["id"]
            # 非 admin 不能还原已删项目
            rf = await c.post(f"/api/v1/audit-logs/{lid}/restore", headers=_bearer2("mem"))
            assert rf.status_code == 403, rf.text
            rr = await c.post(f"/api/v1/audit-logs/{lid}/restore", headers=_bearer2("admin"))
            assert rr.status_code == 200, rr.text
        async with _SL() as s3:
            back = (await s3.execute(select(Project).where(Project.code == "delme"))).scalars().all()
            assert len(back) == 1 and back[0].base_path == "/b"
            assert back[0].global_headers == {"X-G": "1"}
            # 日志保留期必须跟着还原回来（否则「删了再还原」顺手清了保留策略）
            assert back[0].log_retention_days == 45
            # 假数据语言同理（D22 相邻）：英文项目删了再还原不能变回 zh_CN
            assert back[0].faker_locale == "en"
            apis = (await s3.execute(select(Api).where(Api.project_id == back[0].id))).scalars().all()
            assert [x.path for x in apis] == ["/x"]
            exs = (await s3.execute(select(ApiExample).where(ApiExample.api_id == apis[0].id))).scalars().all()
            assert len(exs) == 1 and exs[0].match_query == {"q": "1"} and exs[0].is_default is True
            mems = (await s3.execute(
                select(ProjectMember).where(ProjectMember.project_id == back[0].id))).scalars().all()
            assert {m.user_id: m.role for m in mems} == {
                u.id: "viewer", u2.id: "admin"}
            # 角色必须原样还原（第三轮审计 P1-2）：缺角色会落默认 member，
            # 把只读成员静默提升为可写；两条不同角色防「fallback 掩盖」。


async def test_restore_legacy_snapshot_without_role_falls_back_to_viewer(session):
    """老快照没有 role：未知权限按 viewer 恢复，绝不默认 member 提权。"""
    from app.models.project import ProjectMember
    from app.services.recycle import restore_project_from_snapshot

    admin = User(username="ladmin", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    member = User(username="lmem", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(admin)
    await session.refresh(member)
    restored = await restore_project_from_snapshot(
        session,
        {"code": "legacy-role", "name": "老快照",
         "members": [{"user_id": member.id}]},
        fallback_owner_id=admin.id,
    )
    await session.flush()
    rows = (await session.execute(
        select(ProjectMember).where(ProjectMember.project_id == restored.id)
    )).scalars().all()
    assert [(m.user_id, m.role) for m in rows] == [(member.id, "viewer")]


async def test_restore_old_snapshot_without_faker_locale_falls_back(session):
    """老快照缺 faker_locale / 值是脏数据 → 还原落默认 zh_CN，不能 500。

    2026-10-31 审计 P3：`snapshot.get("faker_locale")` 原样落库时，非字符串
    触发 TypeError（500），超长或已下线的 locale 触发 MySQL 1406（500）。
    快照是历史数据，还原路径必须自己收敛，不能假设它永远干净。
    """
    from app.db import SessionLocal as _SL
    from app.models.audit_log import AuditLog

    admin = User(username="admin", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    await session.commit()
    await session.refresh(admin)

    async def _delete_and_get_log(code: str) -> int:
        p = Project(code=code, name=code, owner_id=admin.id, faker_locale="en")
        session.add(p)
        await session.commit()
        await session.refresh(p)
        pid = p.id
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.delete(f"/api/v1/projects/{pid}", headers=_bearer("admin"))
            assert r.status_code == 204, r.text
            logs = await c.get(
                "/api/v1/audit-logs?action=delete&resource_type=project&page_size=50",
                headers=_bearer("admin"),
            )
            assert logs.status_code == 200, logs.text
        items = [i for i in logs.json()["items"] if (i.get("resource_name") or "") == code]
        assert items, logs.text[:300]
        return items[0]["id"]

    async def _rewrite_snapshot(lid: int, mutate) -> None:
        async with _SL() as s:
            log = (
                await s.execute(select(AuditLog).where(AuditLog.id == lid))
            ).scalar_one()
            snap = dict(log.snapshot_before or {})
            mutate(snap)
            log.snapshot_before = snap
            await s.commit()

    async def _restore(lid: int, code: str) -> Project:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.post(f"/api/v1/audit-logs/{lid}/restore", headers=_bearer("admin"))
            assert r.status_code == 200, r.text
        async with _SL() as s:
            rows = (
                await s.execute(select(Project).where(Project.code == code))
            ).scalars().all()
            assert len(rows) == 1, [x.code for x in rows]
            return rows[0]

    cases = [
        ("old-nokey", lambda s: s.pop("faker_locale", None), "zh_CN"),
        ("old-null", lambda s: s.__setitem__("faker_locale", None), "zh_CN"),
        ("old-bogus", lambda s: s.__setitem__("faker_locale", "xx_YY"), "zh_CN"),
        ("old-long", lambda s: s.__setitem__("faker_locale", "x" * 40), "zh_CN"),
        ("old-int", lambda s: s.__setitem__("faker_locale", 42), "zh_CN"),
        # 非字符串容器：`is_supported` 对 dict/list 会 TypeError，必须被
        # isinstance 挡住（第三轮审计：去掉 isinstance 时原 5 个 case 仍绿）
        ("old-dict", lambda s: s.__setitem__("faker_locale", {"x": 1}), "zh_CN"),
        ("old-list", lambda s: s.__setitem__("faker_locale", [1, 2]), "zh_CN"),
        # 正样本：合法值必须原样保留（否则「一律返回默认」也能全绿）
        ("old-keep-en", lambda s: s.__setitem__("faker_locale", "en"), "en"),
        # 旧快照带空白：strip 后仍是合法值，不能被当成非法丢掉
        ("old-space", lambda s: s.__setitem__("faker_locale", "  en  "), "en"),
    ]
    for code, mutate, expected in cases:
        lid = await _delete_and_get_log(code)
        await _rewrite_snapshot(lid, mutate)
        row = await _restore(lid, code)
        # 用字面量钉住默认值：常量改名/改值不能带着断言一起漂
        assert row.faker_locale == expected, (code, row.faker_locale)


def test_restored_faker_locale_caps_at_db_column_length(monkeypatch):
    """未来 Faker 新增超过列宽（String(10)）的 locale 时，还原仍不能 500。

    第三轮审计实测：monkeypatch 出一个 11 字符的「受支持」locale 后，
    直接落库触发 MySQL 1406。长度上限必须从列定义取，和 DB 同口径。
    """
    from app.services import recycle
    from app.template import faker_locales

    max_len = Project.__table__.c.faker_locale.type.length
    monkeypatch.setattr(faker_locales, "is_supported", lambda v: True)
    assert recycle._restored_faker_locale("x" * max_len) == "x" * max_len
    assert recycle._restored_faker_locale("x" * (max_len + 1)) == "zh_CN"
    assert recycle._restored_faker_locale({"x": 1}) == "zh_CN"
