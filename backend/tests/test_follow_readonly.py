"""系统数据源（项目侧）只读守卫（2026-11-16 凭据托管后）。

`preset_id` 非空即系统行：连接参数与密码由系统预设托管，项目侧只能启停，
不能改字段、不能删除（撤销授权由管理员在系统设置执行）。项目行照旧可改可删。
"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    p = Project(code="fr1", name="fr1", owner_id=admin.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return admin, p


async def _mk_system_ds(session, p, name="DSF"):
    """直接落库系统行：项目侧建源不再接受 preset_id（系统行由授权物化）。"""
    from app.models.datasource_preset import DataSourcePreset

    preset = DataSourcePreset(
        name="dsp-fr", db_type="mysql", host="127.0.0.1", port=3306,
        database_name="d", username="u",
    )
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    ds = DataSource(
        project_id=p.id, name=name, db_type="mysql", host="127.0.0.1",
        port=3306, database_name="d", username="u",
        password_enc=encrypt_secret(""), preset_id=preset.id,
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return ds


async def test_ds_system_row_readonly(session):
    _, p = await _seed(session)
    ds = await _mk_system_ds(session, p)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        for payload in ({"name": "new"}, {"description": "x"},
                        {"host": "10.0.0.9"}):
            r = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                            headers=H, json=payload)
            assert r.status_code == 400, r.text
            assert "系统数据源只读" in r.text
        # preset_id/follow_preset 已不在 schema 里：带则 422
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                        headers=H, json={"follow_preset": False})
        assert r.status_code == 422, r.text
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        assert r.json()["is_enabled"] is False
        # 系统行由预设授权托管：项目侧不可删（撤销授权走管理员）
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                           headers=H)
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.datasource.systemManaged"
        r = await c.get(f"/api/v1/projects/{p.id}/datasources", headers=H)
        assert any(d["id"] == ds.id for d in r.json()), r.text


async def test_project_row_still_writable(session):
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post(f"/api/v1/projects/{p.id}/datasources", headers=H, json={
            "name": "mine", "db_type": "mysql", "host": "127.0.0.1",
            "database_name": "d", "username": "u", "password": "pw"})
        assert r.status_code == 201, r.text
        dsid = r.json()["id"]
        assert r.json()["source"] == "project"
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{dsid}",
                        headers=H, json={"description": "hi"})
        assert r.status_code == 200, r.text
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{dsid}", headers=H)
        assert r.status_code == 204, r.text
