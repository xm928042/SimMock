"""个人资料：GET /users/me 新字段 + PATCH /users/me（项目 C）。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session) -> None:
    session.add(User(username="alice", password_hash=hash_password("p"), display_name="Alice"))
    await session.commit()


@pytest.mark.asyncio
async def test_get_me_includes_profile_fields(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/users/me", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] is None
    assert body["avatar_url"] is None
    assert body["locale"] is None
    assert body["updated_at"]


@pytest.mark.asyncio
async def test_patch_me_updates_and_trims_display_name(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.patch(
            "/api/v1/users/me",
            headers=_bearer("alice"),
            json={"display_name": "  新昵称  "},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["display_name"] == "新昵称"
    assert body["username"] == "alice"
    assert body["is_admin"] is False

    found = (await session.execute(select(User).where(User.username == "alice"))).scalar_one()
    await session.refresh(found)
    assert found.display_name == "新昵称"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "   ", "x" * 101, None])
async def test_patch_me_rejects_blank_or_too_long_display_name(session, bad):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.patch(
            "/api/v1/users/me", headers=_bearer("alice"), json={"display_name": bad}
        )
    assert r.status_code == 400, (bad, r.status_code, r.text)


@pytest.mark.asyncio
async def test_patch_me_validates_and_sets_email(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ok = await c.patch(
            "/api/v1/users/me",
            headers=_bearer("alice"),
            json={"email": "  zhou@example.com  "},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["email"] == "zhou@example.com"

        for bad in ("a@", "no-at", "a b@c.d", "x" * 251 + "@a.bc", "a@@b.c", "a@b"):
            r = await c.patch(
                "/api/v1/users/me", headers=_bearer("alice"), json={"email": bad}
            )
            assert r.status_code == 400, (bad, r.status_code, r.text)


@pytest.mark.asyncio
async def test_patch_me_clears_email_with_empty_string_or_null(session):
    await _seed(session)
    session.add(User(username="bob", password_hash=hash_password("p"), email="bob@x.io"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.patch("/api/v1/users/me", headers=_bearer("bob"), json={"email": ""})
        assert r.status_code == 200, r.text
        assert r.json()["email"] is None

        await c.patch(
            "/api/v1/users/me", headers=_bearer("bob"), json={"email": "bob@x.io"}
        )
        r2 = await c.patch("/api/v1/users/me", headers=_bearer("bob"), json={"email": None})
        assert r2.status_code == 200, r2.text
        assert r2.json()["email"] is None


@pytest.mark.asyncio
async def test_patch_me_is_not_shadowed_by_admin_route(session):
    """`/users/me` 必须声明在 `/users/{user_id}` 之前：否则 "me" 被当 int → 422。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.patch(
            "/api/v1/users/me", headers=_bearer("alice"), json={"display_name": "N"}
        )
    assert r.status_code == 200, (r.status_code, r.text)


@pytest.mark.asyncio
async def test_patch_me_updates_and_clears_locale(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r_en = await c.patch(
            "/api/v1/users/me", headers=_bearer("alice"), json={"locale": "en"},
        )
        assert r_en.status_code == 200, r_en.text
        assert r_en.json()["locale"] == "en"

        r_zh = await c.patch(
            "/api/v1/users/me", headers=_bearer("alice"), json={"locale": "  zh-CN  "},
        )
        assert r_zh.status_code == 200, r_zh.text
        assert r_zh.json()["locale"] == "zh-CN"

        for bad in ("fr", "EN", "zh_CN", "ja-JP"):
            r_bad = await c.patch(
                "/api/v1/users/me", headers=_bearer("alice"), json={"locale": bad},
            )
            assert r_bad.status_code == 400, (bad, r_bad.status_code, r_bad.text)
            assert r_bad.json().get("message_key") == "errors.user.localeInvalid"

        r_clear = await c.patch(
            "/api/v1/users/me", headers=_bearer("alice"), json={"locale": None},
        )
        assert r_clear.status_code == 200, r_clear.text
        assert r_clear.json()["locale"] is None

        await c.patch("/api/v1/users/me", headers=_bearer("alice"), json={"locale": "en"})
        r_blank = await c.patch(
            "/api/v1/users/me", headers=_bearer("alice"), json={"locale": "   "},
        )
        assert r_blank.status_code == 200, r_blank.text
        assert r_blank.json()["locale"] is None
