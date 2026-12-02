import pytest
from sqlalchemy import select
from app.models.user import User
from app.security import hash_password, verify_password


@pytest.mark.asyncio
async def test_user_create_and_query(session):
    hashed = hash_password("test123")
    user = User(username="alice", password_hash=hashed)
    session.add(user)
    await session.commit()

    result = await session.execute(select(User).where(User.username == "alice"))
    found = result.scalar_one()
    assert found.id is not None
    assert found.username == "alice"


def test_hash_and_verify():
    h = hash_password("secret")
    assert verify_password("secret", h) is True
    assert verify_password("wrong", h) is False
