"""系统数据源生命周期：授权物化、同步、撤销/删除选项 A（2026-11-16）。

选项 A：撤销授权或删预设时，系统数据源行直接删除，引用它的操作解绑、
项目默认指针与个人授权一并清理；项目自建行不受影响。
"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.main import app
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import decrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    member = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([admin, member])
    await session.commit()
    await session.refresh(admin)
    await session.refresh(member)
    p1 = Project(code="lc1", name="lc1", owner_id=admin.id)
    p2 = Project(code="lc2", name="lc2", owner_id=admin.id)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    return admin, member, p1, p2


async def _mk_preset(c, H, name="P1", **over) -> int:
    body = {
        "name": name, "db_type": "mysql", "host": "db.internal", "port": 3307,
        "database_name": "demo", "username": "svc", "password": "preset-pw",
        "remark": "托管预设",
    }
    body.update(over)
    r = await c.post("/api/v1/datasource-presets", headers=H, json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _grant(c, H, preset_id, project_ids):
    r = await c.post(f"/api/v1/datasource-presets/{preset_id}/grants",
                     headers=H, json={"project_ids": project_ids})
    assert r.status_code == 201, r.text
    return r.json()


async def _rows(session, preset_id, project_id=None) -> list[DataSource]:
    stmt = select(DataSource).where(DataSource.preset_id == preset_id)
    if project_id is not None:
        stmt = stmt.where(DataSource.project_id == project_id)
    return list((await session.execute(stmt.order_by(DataSource.id))).scalars().all())


async def _add_op(session, project_id, ds_id) -> BankOperation:
    op = BankOperation(project_id=project_id, name="op", op_type="db_query",
                       datasource_id=ds_id, sql_text="SELECT 1")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


async def test_grant_materializes_system_row(session):
    """授权即物化系统行：字段取预设、密码为占位密文、描述取 remark。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id])

    rows = await _rows(session, pid, p1.id)
    assert len(rows) == 1
    ds = rows[0]
    assert ds.name == "P1"
    assert (ds.db_type, ds.host, ds.port) == ("mysql", "db.internal", 3307)
    assert (ds.database_name, ds.username) == ("demo", "svc")
    assert ds.description == "托管预设"
    assert ds.is_enabled is True
    assert decrypt_secret(ds.password_enc) == ""


async def test_grant_is_idempotent(session):
    """重复授权不产生第二行，返回既有 grant。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        first = await _grant(c, H, pid, [p1.id])
        rows1 = await _rows(session, pid, p1.id)
        second = await _grant(c, H, pid, [p1.id])
        rows2 = await _rows(session, pid, p1.id)
    assert len(rows1) == len(rows2) == 1
    assert first[0]["id"] == second[0]["id"]


async def test_regrant_reenables_disabled_grant(session):
    """停用的 grant 再授权 → 重新启用并自愈缺失的系统行。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id])
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p1.id)
        )).scalar_one()
        g.is_enabled = False
        for row in await _rows(session, pid, p1.id):
            await session.delete(row)
        await session.commit()

        await _grant(c, H, pid, [p1.id])

    await session.refresh(g)
    assert g.is_enabled is True
    assert len(await _rows(session, pid, p1.id)) == 1


async def test_revoke_removes_rows_and_unbinds(session):
    """撤销项目授权：删系统行 + 解绑操作 + 清默认 + 删个人授权，返回计数。"""
    _, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id])
        ds = (await _rows(session, pid, p1.id))[0]
        op = await _add_op(session, p1.id, ds.id)
        p1.default_datasource_id = ds.id
        session.add(DataSourceUserGrant(
            preset_id=pid, project_id=p1.id, user_id=member.id))
        await session.commit()

        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/grants/{p1.id}", headers=H)
        assert r.status_code == 200, r.text
        body = r.json()

    assert body["revoked"] is True
    assert body["removed_rows"] == 1
    assert body["cleared_operations"] == 1
    assert body["cleared_project_default"] is True
    assert body["removed_user_grants"] == 1
    assert await _rows(session, pid, p1.id) == []
    await session.refresh(op)
    await session.refresh(p1)
    assert op.datasource_id is None
    assert p1.default_datasource_id is None
    assert (await session.execute(
        select(func.count()).select_from(DataSourceUserGrant)
    )).scalar_one() == 0
    assert (await session.execute(
        select(func.count()).select_from(DataSourcePresetGrant)
    )).scalar_one() == 0


async def test_delete_preset_removes_all_projects(session):
    """删除预设：所有项目系统行删除、操作解绑、授权清空，返回 200 计数。"""
    _, member, p1, p2 = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id, p2.id])
        ops = {}
        for proj in (p1, p2):
            ds = (await _rows(session, pid, proj.id))[0]
            ops[proj.id] = await _add_op(session, proj.id, ds.id)
        p1.default_datasource_id = (await _rows(session, pid, p1.id))[0].id
        session.add(DataSourceUserGrant(
            preset_id=pid, project_id=p1.id, user_id=member.id))
        await session.commit()

        r = await c.delete(f"/api/v1/datasource-presets/{pid}", headers=H)
        assert r.status_code == 200, r.text
        body = r.json()

    assert body["removed_rows"] == 2
    assert body["cleared_operations"] == 2
    assert body["cleared_project_defaults"] == 1
    assert body["removed_grants"] == 2
    assert body["removed_user_grants"] == 1
    assert await session.get(DataSourcePreset, pid) is None
    assert await _rows(session, pid) == []
    for proj in (p1, p2):
        await session.refresh(ops[proj.id])
        assert ops[proj.id].datasource_id is None
    await session.refresh(p1)
    assert p1.default_datasource_id is None
    assert (await session.execute(
        select(func.count()).select_from(DataSourcePresetGrant)
    )).scalar_one() == 0
    assert (await session.execute(
        select(func.count()).select_from(DataSourceUserGrant)
    )).scalar_one() == 0


async def test_preset_update_syncs_system_rows(session):
    """预设改连接字段/名称/备注 → 系统行同步；密码仍为占位密文。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id])
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H, json={
            "name": "P1-renamed", "host": "db2.internal", "port": 3308,
            "remark": "新备注",
        })
        assert r.status_code == 200, r.text

    ds = (await _rows(session, pid, p1.id))[0]
    await session.refresh(ds)
    assert (ds.name, ds.host, ds.port) == ("P1-renamed", "db2.internal", 3308)
    assert ds.description == "新备注"
    assert decrypt_secret(ds.password_enc) == ""


async def test_preset_enable_self_heals_missing_row(session):
    """预设重新启用：对启用中的授权自愈缺失的系统行。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id])
        preset = await session.get(DataSourcePreset, pid)
        preset.is_enabled = False
        for row in await _rows(session, pid, p1.id):
            await session.delete(row)
        await session.commit()

        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"is_enabled": True})
        assert r.status_code == 200, r.text

    assert len(await _rows(session, pid, p1.id)) == 1


async def test_revoke_clears_user_grants_even_without_system_row(session):
    """系统行缺失时撤销仍要删个人授权（零外键清理不能短路）。"""
    _, member, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_preset(c, H)
        await _grant(c, H, pid, [p1.id])
        ds = (await _rows(session, pid, p1.id))[0]
        session.add(DataSourceUserGrant(
            preset_id=pid, project_id=p1.id, user_id=member.id))
        await session.commit()
        await session.delete(ds)
        await session.commit()

        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/grants/{p1.id}", headers=H)
        assert r.status_code == 200, r.text
        body = r.json()

    assert body["removed_rows"] == 0
    assert body["removed_user_grants"] == 1
    assert (await session.execute(
        select(func.count()).select_from(DataSourceUserGrant)
    )).scalar_one() == 0
