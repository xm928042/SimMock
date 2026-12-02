"""凭证加密（RSA-OAEP）测试：公钥接口 + 加密登录 + 明文兼容。"""
import base64

import pytest
from httpx import ASGITransport, AsyncClient
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app.main import app
from app.models.user import User
from app.security import hash_password


def _encrypt(pubkey_b64: str, plaintext: str) -> str:
    der = base64.b64decode(pubkey_b64)
    pub = serialization.load_der_public_key(der)
    ct = pub.encrypt(
        plaintext.encode(),
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return base64.b64encode(ct).decode()


@pytest.mark.asyncio
async def test_pubkey_endpoint():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/auth/pubkey")
    assert r.status_code == 200
    body = r.json()
    assert body["key_id"]
    assert body["public_key"]
    assert body["alg"] == "RSA-OAEP"
    assert body["hash"] == "SHA-256"


@pytest.mark.asyncio
async def test_encrypted_login_success(session):
    session.add(User(username="carol", password_hash=hash_password("Secret123")))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        pub = (await c.get("/api/v1/auth/pubkey")).json()
        cipher = _encrypt(pub["public_key"], "Secret123")
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "carol", "password_cipher": cipher, "key_id": pub["key_id"]},
        )
    assert r.status_code == 200
    assert "access_token" in r.json()


@pytest.mark.asyncio
async def test_encrypted_login_wrong_password(session):
    session.add(User(username="dave", password_hash=hash_password("Secret123")))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        pub = (await c.get("/api/v1/auth/pubkey")).json()
        cipher = _encrypt(pub["public_key"], "WrongPass1")
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "dave", "password_cipher": cipher, "key_id": pub["key_id"]},
        )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_plaintext_login_still_works(session):
    """向后兼容：明文 password 仍可用（API 客户端 / 测试场景）。"""
    session.add(User(username="erin", password_hash=hash_password("Secret123")))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/auth/login", json={"username": "erin", "password": "Secret123"})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_encrypted_change_password(session):
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.security import create_access_token, verify_password
    session.add(User(username="frank", password_hash=hash_password("OldPass123")))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        pub = (await c.get("/api/v1/auth/pubkey")).json()
        token = create_access_token(subject="frank")
        r = await c.put(
            "/api/v1/users/me/password",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "old_password_cipher": _encrypt(pub["public_key"], "OldPass123"),
                "new_password_cipher": _encrypt(pub["public_key"], "NewPass456"),
                "key_id": pub["key_id"],
            },
        )
    assert r.status_code == 200
    new_token = r.json()["access_token"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {token}"})).status_code == 401
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {new_token}"})).status_code == 200
    # 用全新 session 读取，避免测试 session 的对象缓存读到旧 hash
    async with SessionLocal() as s:
        user = (await s.execute(select(User).where(User.username == "frank"))).scalar_one()
    assert verify_password("NewPass456", user.password_hash)
