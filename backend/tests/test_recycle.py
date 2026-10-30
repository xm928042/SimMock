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
    await session.commit()
    await session.refresh(u)
    from app.models.project import ProjectMember

    p = Project(code="delme", name="删我", owner_id=admin.id, base_path="/b",
                global_headers={"X-G": "1"}, log_retention_days=45,
                faker_locale="en")
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=u.id))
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
            assert [m.user_id for m in mems] == [u.id]
