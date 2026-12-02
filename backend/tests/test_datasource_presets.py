"""数据源预设 CRUD 权限与凭据托管（从旧 test_ai_bindings.py 抽出的保留用例）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.audit_log import AuditLog
from app.models.datasource_preset import DataSourcePreset
from app.models.user import User
from app.security import create_access_token
from app.services.secret_box import decrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash="x", is_admin=True)
    member = User(username="bob", password_hash="x", is_admin=False)
    session.add_all([admin, member])
    await session.commit()


async def test_ds_presets_crud_and_permissions(session):
    """数据源预设：读放行登录用户，写仅管理员；非法类型 400。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "bad", "db_type": "oracle", "host": "h"})
        assert r.status_code in (400, 422), r.text
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "D1", "db_type": "mysql", "host": "10.0.0.1",
            "port": 3306, "database_name": "db1", "username": "u1"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        # 只回密码存在性，绝不回明文/密文（语义随 2026-11-16 凭据托管变更）
        assert not (set(r.json()) & {"password", "password_enc", "password_cipher"})
        assert r.json()["has_password"] is False
        r = await c.get("/api/v1/datasource-presets", headers=_bearer("bob"))
        assert r.status_code == 200 and any(i["id"] == pid for i in r.json())
        r = await c.post("/api/v1/datasource-presets", headers=_bearer("bob"), json={
            "name": "x", "host": "h"})
        assert r.status_code == 403, r.text
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=_bearer("bob"),
                        json={"host": "y"})
        assert r.status_code == 403, r.text
        r = await c.delete(f"/api/v1/datasource-presets/{pid}", headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"host": "10.0.0.2"})
        assert r.status_code == 200 and r.json()["host"] == "10.0.0.2", r.text
        r = await c.put("/api/v1/datasource-presets/999999", headers=H, json={"host": "y"})
        assert r.status_code == 404, r.text
        r = await c.delete(f"/api/v1/datasource-presets/{pid}", headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["removed_rows"] == 0, r.text
        r = await c.delete("/api/v1/datasource-presets/999999", headers=H)
        assert r.status_code == 404, r.text


async def _create_preset(c, headers, **over) -> dict:
    payload = {
        "name": "P1", "db_type": "mysql", "host": "10.0.0.1",
        "port": 3306, "database_name": "db1", "username": "u1",
    }
    payload.update(over)
    r = await c.post("/api/v1/datasource-presets", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _preset_row(session, preset_id: int) -> DataSourcePreset:
    row = (await session.execute(
        select(DataSourcePreset).where(DataSourcePreset.id == preset_id)
    )).scalar_one()
    # 会话 identity map 会返回更新前的陈旧属性；测试要读 app 提交后的真值。
    await session.refresh(row)
    return row


async def test_create_preset_with_password_has_password(session):
    """创建预设可带密码：落库为密文，响应只回 has_password，绝不回显密码。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _create_preset(c, _bearer("root"), password="s3cret")
        assert body["has_password"] is True
        assert not (set(body) & {"password", "password_enc", "password_cipher"})
        assert "s3cret" not in json.dumps(body)
        row = await _preset_row(session, body["id"])
        assert row.password_enc
        assert decrypt_secret(row.password_enc) == "s3cret"


async def test_create_preset_without_password(session):
    """不带密码时 has_password=False，列存 NULL。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _create_preset(c, _bearer("root"))
        assert body["has_password"] is False
        row = await _preset_row(session, body["id"])
        assert row.password_enc is None


async def test_update_preset_password_rotate_and_keep(session):
    """非空 password 轮换密文；空串保持旧密文；密码变化使联通标记失效。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        body = await _create_preset(c, H, password="old")
        pid = body["id"]
        row = await _preset_row(session, pid)
        row.last_test_ok = True
        row.last_test_at = datetime.now(timezone.utc)
        await session.commit()

        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"password": "new"})
        assert r.status_code == 200, r.text
        assert r.json()["last_test_ok"] is False
        row = await _preset_row(session, pid)
        assert decrypt_secret(row.password_enc) == "new"

        row.last_test_ok = True
        row.last_test_at = datetime.now(timezone.utc)
        await session.commit()
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"password": ""})
        assert r.status_code == 200, r.text
        assert r.json()["last_test_ok"] is True
        row = await _preset_row(session, pid)
        assert decrypt_secret(row.password_enc) == "new"


async def test_update_preset_clear_password(session):
    """clear_password 置空；clear_password 与 password 同时给出 400。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = (await _create_preset(c, H, password="old"))["id"]

        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"clear_password": True})
        assert r.status_code == 200, r.text
        assert r.json()["has_password"] is False
        row = await _preset_row(session, pid)
        assert row.password_enc is None

        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"clear_password": True, "password": "x"})
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.datasourcePreset.passwordConflict"


async def test_preset_test_uses_stored_password(session, monkeypatch):
    """联通测试未传密码时使用已托管密文；成功后写 last_test_ok/at。"""
    from app.routers import datasource_presets as router_mod

    captured: dict = {}

    async def fake_test_connection(ds):
        captured["plain"] = decrypt_secret(ds.password_enc) if ds.password_enc else ""
        return {"ok": True, "detail": "ok"}

    monkeypatch.setattr(router_mod, "test_connection", fake_test_connection)
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = (await _create_preset(c, H, password="stored"))["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test", headers=H, json={})
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
        assert captured["plain"] == "stored"
        row = await _preset_row(session, pid)
        assert row.last_test_ok is True
        assert row.last_test_at is not None


async def test_preset_test_temporary_password_not_persisted(session, monkeypatch):
    """联通测试可临时传密码，但绝不写回预设。"""
    from app.routers import datasource_presets as router_mod

    captured: dict = {}

    async def fake_test_connection(ds):
        captured["plain"] = decrypt_secret(ds.password_enc) if ds.password_enc else ""
        return {"ok": True, "detail": "ok"}

    monkeypatch.setattr(router_mod, "test_connection", fake_test_connection)
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = (await _create_preset(c, H, password="old"))["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test", headers=H,
                         json={"password": "temp"})
        assert r.status_code == 200, r.text
        assert captured["plain"] == "temp"
        row = await _preset_row(session, pid)
        assert decrypt_secret(row.password_enc) == "old"


async def test_sqlite_preset_password_forced_null(session):
    """sqlite 预设不保留密码（与项目侧同口径）。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _create_preset(c, _bearer("root"), db_type="sqlite",
                                   host="", database_name="/tmp/x.db",
                                   password="x")
        assert body["has_password"] is False
        row = await _preset_row(session, body["id"])
        assert row.password_enc is None


async def test_preset_audit_never_contains_password(session):
    """预设 create/update 写审计，快照绝不含密码或密文。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = (await _create_preset(c, H, password="s3cret"))["id"]
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"password": "s3cret2", "remark": "rotated"})
        assert r.status_code == 200, r.text
    rows = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "ds_preset")
    )).scalars().all()
    assert rows, "预设 create/update 必须写审计"
    blob = json.dumps([{"b": a.snapshot_before, "a": a.snapshot_after}
                       for a in rows], ensure_ascii=False)
    assert "s3cret" not in blob
    assert "password_enc" not in blob
    assert "password_cipher" not in blob


async def test_validation_error_redacts_password(session):
    """422 校验错误不得回显超长密码明文（密码永不出现在错误文案）。"""
    await _seed(session)
    secret = "a" * 501
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/datasource-presets", headers=_bearer("root"),
                         json={"name": "redact", "db_type": "mysql",
                               "host": "h", "username": "u", "password": secret})
    assert r.status_code == 422, r.text
    assert secret not in r.text
    assert "***" in r.text


async def test_model_level_validation_redacts_password_fields(session):
    """模型级 422（before-validator 解密失败）的 input body 也不能带密码/密文。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/datasource-presets", headers=_bearer("root"),
                         json={"name": "redact2", "db_type": "mysql",
                               "host": "h", "username": "u",
                               "password_cipher": "SUPERSECRETCIPHER",
                               "key_id": "wrong-key"})
    assert r.status_code == 422, r.text
    assert "SUPERSECRETCIPHER" not in r.text
    assert "***" in r.text
