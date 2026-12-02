"""存储后端系统设置与加密凭据（Task 3）。

覆盖：
1. SETTING_DEFS 注册 7 个存储键（backend 枚举有范围校验，str 键默认值正确）。
2. GET /system-settings 响应不含 access_key/secret_key 任何形态
   （明文/密文/「storage_s3_access_key」等键名都不出现）。
3. PUT 非法 backend 值 400；合法值 db/local/s3 落库生效。
4. 凭据端点：PUT 加密落库（库值 != 明文，decrypt_secret 可解）、
   GET 只回 has_credentials 不回任何密文；member 403。
5. 凭据清除：PUT 空串清空两个键（has_credentials 变 false）。
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import decrypt_secret
from app.services.system_settings import SETTING_DEFS

_STORAGE_STR_KEYS = (
    "avatar_storage_backend",
    "asset_storage_backend",
    "ai_image_storage_backend",
    "storage_s3_endpoint",
    "storage_s3_bucket",
    "storage_s3_region",
    "storage_s3_path_prefix",
)

_CREDENTIAL_KEYS = ("storage_s3_access_key_enc", "storage_s3_secret_key_enc")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    member = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([admin, member])
    await session.commit()
    return admin, member


async def test_storage_keys_registered():
    for key in _STORAGE_STR_KEYS:
        assert key in SETTING_DEFS, f"缺少注册项 {key}"
    for key in _CREDENTIAL_KEYS:
        assert key not in SETTING_DEFS, f"加密键不得进 SETTING_DEFS：{key}"
    assert SETTING_DEFS["avatar_storage_backend"]["default"] == "db"
    assert SETTING_DEFS["asset_storage_backend"]["default"] == "db"
    assert SETTING_DEFS["ai_image_storage_backend"]["default"] == "local"
    assert SETTING_DEFS["storage_s3_endpoint"]["default"] == ""
    assert SETTING_DEFS["storage_s3_bucket"]["default"] == ""
    assert SETTING_DEFS["storage_s3_region"]["default"] == ""
    assert SETTING_DEFS["storage_s3_path_prefix"]["default"] == ""


async def test_backend_enum_rejects_invalid_and_accepts_known(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        for bad in ("minio", "DB", "oss", "", "db;s3"):
            r = await c.put(
                "/api/v1/system-settings/asset_storage_backend",
                headers=_bearer("root"),
                json={"value": bad},
            )
            assert r.status_code == 400, (bad, r.status_code, r.text)
        for good in ("db", "local", "s3"):
            r = await c.put(
                "/api/v1/system-settings/asset_storage_backend",
                headers=_bearer("root"),
                json={"value": good},
            )
            assert r.status_code == 200, (good, r.text)
            assert r.json()["effective"] == good
        r = await c.put(
            "/api/v1/system-settings/ai_image_storage_backend",
            headers=_bearer("root"),
            json={"value": "s3"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] == "s3"


async def test_get_settings_never_leaks_credential_keys_or_values(session):
    await _seed(session)
    # 先写入一条密文，保证「泄漏」断言对真实数据成立而非空库巧合
    session.add(SystemSetting(
        key="storage_s3_access_key_enc",
        value="gAAAAABmleak-ciphertext-marker",
    ))
    await session.commit()
    stored = (await session.execute(
        select(SystemSetting).where(SystemSetting.key == "storage_s3_access_key_enc")
    )).scalar_one()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        body = r.text
        for key in _CREDENTIAL_KEYS:
            assert key not in body, f"GET 响应泄漏键名 {key}"
        assert "gAAAAABmleak-ciphertext-marker" not in body, "GET 响应泄漏密文"
        assert stored.value not in body
        keys = [item["key"] for item in r.json()["settings"]]
        for key in _CREDENTIAL_KEYS:
            assert key not in keys


async def test_credentials_encrypted_write_and_has_credentials_read(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            "/api/v1/admin/storage-credentials", headers=_bearer("root")
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"has_credentials": False}

        r = await c.put(
            "/api/v1/admin/storage-credentials",
            headers=_bearer("root"),
            json={"access_key": "AKID-example", "secret_key": "secret-plain"},
        )
        assert r.status_code == 200, r.text
        assert "has_credentials" in r.json()

        rows = {
            row.key: row.value
            for row in (await session.execute(select(SystemSetting))).scalars()
            if row.key in _CREDENTIAL_KEYS
        }
        assert set(rows) == set(_CREDENTIAL_KEYS), rows
        assert rows["storage_s3_access_key_enc"] != "AKID-example"
        assert rows["storage_s3_secret_key_enc"] != "secret-plain"
        assert decrypt_secret(rows["storage_s3_access_key_enc"]) == "AKID-example"
        assert decrypt_secret(rows["storage_s3_secret_key_enc"]) == "secret-plain"

        r = await c.get(
            "/api/v1/admin/storage-credentials", headers=_bearer("root")
        )
        assert r.status_code == 200
        body = r.json()
        # 响应形状钉死：只允许 has_credentials 一个键（密文/键名任何形态都不许出现）
        assert set(body) == {"has_credentials"}
        assert body["has_credentials"] is True
        assert "AKID-example" not in r.text and "secret-plain" not in r.text
        for leak in (*_CREDENTIAL_KEYS, "gAAAAA"):
            assert leak not in r.text, f"GET 响应泄漏 {leak}"


async def test_credentials_clear_on_empty_put(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.put(
            "/api/v1/admin/storage-credentials",
            headers=_bearer("root"),
            json={"access_key": "AK", "secret_key": "SK"},
        )
        assert r.status_code == 200
        r = await c.put(
            "/api/v1/admin/storage-credentials",
            headers=_bearer("root"),
            json={"access_key": "", "secret_key": ""},
        )
        assert r.status_code == 200, r.text
        r = await c.get(
            "/api/v1/admin/storage-credentials", headers=_bearer("root")
        )
        assert r.json()["has_credentials"] is False
        rows = (await session.execute(
            select(SystemSetting).where(SystemSetting.key.in_(_CREDENTIAL_KEYS))
        )).scalars().all()
        assert rows == [], "清空后凭据行应删除"


async def test_credentials_member_forbidden(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            "/api/v1/admin/storage-credentials", headers=_bearer("bob")
        )
        assert r.status_code == 403, r.text
        r = await c.put(
            "/api/v1/admin/storage-credentials",
            headers=_bearer("bob"),
            json={"access_key": "A", "secret_key": "S"},
        )
        assert r.status_code == 403, r.text
