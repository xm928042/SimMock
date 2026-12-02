"""Authentication dependency tests."""

import pytest
from app.db import SessionLocal
from app.errors import ErrorCode
from app.models.user import User
from app.security import hash_password, create_access_token


@pytest.mark.asyncio
async def test_get_health_no_auth_works_anyway():
    """Health check doesn't require auth."""
    from httpx import ASGITransport, AsyncClient
    from app.main import app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_get_current_user_behaviors(session):
    """Test all code paths of get_current_user dependency."""
    from app.deps import get_current_user
    from app.errors import AppError

    # Seed user
    user = User(username="deps1", password_hash=hash_password("secret123"))
    session.add(user)
    await session.commit()

    # Missing header
    with pytest.raises(AppError) as exc_info:
        await get_current_user(authorization=None, session=session)
    assert exc_info.value.code_enum == ErrorCode.UNAUTHORIZED

    # Wrong format
    with pytest.raises(AppError):
        await get_current_user(authorization="no_bearer_prefix", session=session)

    # Invalid token
    with pytest.raises(AppError):
        await get_current_user(authorization="Bearer garbage", session=session)

    # Token ok but user deleted
    token = create_access_token("nonexistent_user")
    with pytest.raises(AppError):
        await get_current_user(authorization=f"Bearer {token}", session=session)

    # Happy path: valid token + existing user
    token = create_access_token("deps1")
    result_user = await get_current_user(authorization=f"Bearer {token}", session=session)
    assert result_user.username == "deps1"
