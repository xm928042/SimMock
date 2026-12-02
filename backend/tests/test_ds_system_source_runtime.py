"""系统数据源运行时：`preset_id` 是唯一来源判据（2026-11-16 凭据托管）。

- 系统行（preset_id 非空）：连接字段与密码活读预设；项目侧只读、不可删。
- 项目行（preset_id 为空）：照旧可改可删；删除清默认指针与操作引用。
- AI 生成 SQL 的建连入口必须先 resolve，否则会拿系统行占位空密码连库。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.errors import AppError
from app.main import app
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services import ai_assist, step_runner
from app.services.secret_box import decrypt_secret, encrypt_secret
from app.services.step_runner import resolve_datasource


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    p = Project(code="sys1", name="sys1", owner_id=admin.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return admin, p


async def _preset(session, **over) -> DataSourcePreset:
    fields = {
        "name": "DSP", "db_type": "mysql", "host": "db.internal", "port": 3307,
        "database_name": "demo", "username": "svc",
        "password_enc": encrypt_secret("preset-pw"), "is_enabled": True,
    }
    fields.update(over)
    p = DataSourcePreset(**fields)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _system_ds(session, project, preset, **over) -> DataSource:
    fields = {
        "project_id": project.id, "name": "system-ds", "db_type": "mysql",
        "host": "stale-host", "port": 9999, "database_name": "stale",
        "username": "stale", "password_enc": encrypt_secret(""),
        "preset_id": preset.id,
    }
    fields.update(over)
    ds = DataSource(**fields)
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return ds


async def test_resolve_system_uses_preset_fields_and_password(session):
    """系统行执行时用预设现行连接参数与预设密码，忽略行内存照。"""
    _, p = await _seed(session)
    preset = await _preset(session)
    ds = await _system_ds(session, p, preset)

    eff = await resolve_datasource(session, ds)

    assert eff.host == "db.internal"
    assert eff.port == 3307
    assert eff.database_name == "demo"
    assert eff.username == "svc"
    assert decrypt_secret(eff.password_enc) == "preset-pw"


async def test_resolve_missing_preset_forbidden(session):
    """preset_id 指向已删预设 → 403（零外键库没有 SET NULL 兜底）。"""
    _, p = await _seed(session)
    ds = DataSource(
        project_id=p.id, name="dangling", db_type="mysql", host="h", port=3306,
        database_name="d", username="u", password_enc=encrypt_secret(""),
        preset_id=999999,
    )
    with pytest.raises(AppError) as ei:
        await resolve_datasource(session, ds)
    assert ei.value.status == 403
    assert ei.value.key == "errors.step.presetMissing"


async def test_resolve_mysql_preset_without_password_bad_request(session):
    """mysql/postgres 预设未配密码 → 400 fail-closed。"""
    _, p = await _seed(session)
    preset = await _preset(session, password_enc=None)
    ds = await _system_ds(session, p, preset)

    with pytest.raises(AppError) as ei:
        await resolve_datasource(session, ds)
    assert ei.value.status == 400
    assert ei.value.key == "errors.datasourcePreset.passwordRequired"


async def test_resolve_sqlite_preset_without_password_ok(session):
    """sqlite 无密码合法：用空串密文，不抛错。"""
    _, p = await _seed(session)
    preset = await _preset(
        session, db_type="sqlite", host="", port=None,
        database_name="/tmp/x.db", username="-", password_enc=None,
    )
    ds = await _system_ds(session, p, preset, db_type="sqlite")

    eff = await resolve_datasource(session, ds)
    assert decrypt_secret(eff.password_enc) == ""
    assert eff.database_name == "/tmp/x.db"


async def test_list_datasources_source_fields(session):
    """列表带来源判据：项目行 source=project；系统行 source=system + 预设状态。"""
    _, p = await _seed(session)
    preset = await _preset(session)
    system_ds = await _system_ds(session, p, preset)
    project_ds = DataSource(
        project_id=p.id, name="mine", db_type="sqlite", host="127.0.0.1",
        port=None, database_name=":memory:", username="-",
        password_enc=encrypt_secret(""),
    )
    session.add(project_ds)
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p.id}/datasources", headers=_bearer("root"))
    assert r.status_code == 200, r.text
    rows = {d["id"]: d for d in r.json()}
    mine = rows[project_ds.id]
    assert mine["source"] == "project"
    assert mine["preset_enabled"] is None
    assert mine["preset_has_password"] is None
    sysrow = rows[system_ds.id]
    assert sysrow["source"] == "system"
    assert sysrow["preset_enabled"] is True
    assert sysrow["preset_has_password"] is True
    # 系统行展示预设现行连接字段，而非行内 stale 快照
    assert sysrow["host"] == "db.internal"
    assert sysrow["port"] == 3307
    assert "follow_preset" not in sysrow


async def test_create_datasource_rejects_preset_fields(session):
    """项目侧建源不再接受 preset_id/follow_preset（schema forbid → 422）。"""
    _, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        for extra in ({"preset_id": 1}, {"follow_preset": True}):
            body = {
                "name": "x", "db_type": "sqlite", "host": "127.0.0.1",
                "database_name": ":memory:", "username": "-", "password": "",
            }
            body.update(extra)
            r = await c.post(f"/api/v1/projects/{p.id}/datasources",
                             headers=H, json=body)
            assert r.status_code == 422, r.text


async def test_system_row_update_only_enabled(session):
    """系统行只允许改 is_enabled，其它字段 400。"""
    _, p = await _seed(session)
    preset = await _preset(session)
    ds = await _system_ds(session, p, preset)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        assert r.json()["is_enabled"] is False
        r = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                        headers=H, json={"host": "x"})
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.bankVar.systemFollowReadOnly"


async def test_delete_system_row_rejected(session):
    """系统行由预设授权托管，项目侧不可删除（撤权请找管理员）。"""
    _, p = await _seed(session)
    preset = await _preset(session)
    ds = await _system_ds(session, p, preset)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                           headers=_bearer("root"))
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.datasource.systemManaged"


async def test_delete_project_row_clears_default(session):
    """项目行删除：清项目默认指针 + 解绑操作引用（零外键库无 DB 兜底）。"""
    _, p = await _seed(session)
    ds = DataSource(
        project_id=p.id, name="mine", db_type="sqlite", host="127.0.0.1",
        port=None, database_name=":memory:", username="-",
        password_enc=encrypt_secret(""),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    p.default_datasource_id = ds.id
    op = BankOperation(project_id=p.id, name="op", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT 1")
    session.add(op)
    await session.commit()
    await session.refresh(op)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.delete(f"/api/v1/projects/{p.id}/datasources/{ds.id}",
                           headers=_bearer("root"))
    assert r.status_code == 204, r.text
    await session.refresh(p)
    await session.refresh(op)
    assert p.default_datasource_id is None
    assert op.datasource_id is None


async def test_default_datasource_requires_enabled_preset(session):
    """系统行作默认源：预设停用 → 400（与授权门同口径）。"""
    _, p = await _seed(session)
    preset = await _preset(session, is_enabled=False)
    ds = await _system_ds(session, p, preset)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.put(f"/api/v1/projects/{p.id}", headers=_bearer("root"),
                        json={"default_datasource_id": ds.id})
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.datasource.presetUnauthorized"


async def test_generate_sql_resolves_system_source(session, monkeypatch):
    """AI 生成 SQL 的表结构探测与试跑都用 resolve 后的预设密码建连。"""
    _, p = await _seed(session)
    preset = await _preset(session)
    ds = await _system_ds(session, p, preset)
    captured: dict = {}

    async def fake_settings(*args, **kwargs):
        return SimpleNamespace(name="cfg")

    async def fake_digest(sess, datasource):
        captured["digest_ds"] = datasource
        return "TABLE t(v TEXT)"

    async def fake_llm(*args, **kwargs):
        return '{"sql": "SELECT 1", "explain": "", "capture_suggestions": []}'

    async def fake_run(datasource, sql, **kwargs):
        captured["run_ds"] = datasource
        return {"rows": [], "row_count": 0}

    monkeypatch.setattr(ai_assist, "resolve_ai_settings", fake_settings)
    monkeypatch.setattr(ai_assist, "_fetch_schema_digest", fake_digest)
    monkeypatch.setattr(ai_assist, "_call_llm", fake_llm)
    monkeypatch.setattr(step_runner, "run_db_query", fake_run)

    result = await ai_assist.generate_sql(session, ds, "数一下")

    assert result["run_ok"] is True
    for key in ("digest_ds", "run_ds"):
        eff = captured[key]
        assert eff.host == "db.internal"
        assert decrypt_secret(eff.password_enc) == "preset-pw"
