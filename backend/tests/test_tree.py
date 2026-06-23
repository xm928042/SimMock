"""项目 tree 接口测试。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.directory import Directory
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


@pytest.mark.asyncio
async def test_tree_nested_structure(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)

    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    # 目录树：
    #  - 用户
    #    - VIP
    #  - 订单
    d_user = Directory(project_id=p.id, parent_id=0, name="用户")
    d_order = Directory(project_id=p.id, parent_id=0, name="订单")
    session.add_all([d_user, d_order])
    await session.commit()
    await session.refresh(d_user)
    await session.refresh(d_order)
    d_vip = Directory(project_id=p.id, parent_id=d_user.id, name="VIP")
    session.add(d_vip)
    await session.commit()
    await session.refresh(d_vip)

    # API：根目录一个、用户目录一个、VIP 目录一个
    session.add_all(
        [
            Api(project_id=p.id, directory_id=0, method="POST", path="/login"),
            Api(
                project_id=p.id,
                directory_id=d_user.id,
                method="GET",
                path="/users",
            ),
            Api(
                project_id=p.id,
                directory_id=d_vip.id,
                method="GET",
                path="/users/vip",
            ),
        ]
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/tree", headers=_bearer("alice")
        )
    assert r.status_code == 200, r.text
    body = r.json()

    # 根目录下有 1 个 API
    assert len(body["root_apis"]) == 1
    assert body["root_apis"][0]["path"] == "/login"

    # 顶层有 2 个目录
    top_names = sorted(d["name"] for d in body["directories"])
    assert top_names == ["用户", "订单"]

    user_dir = next(d for d in body["directories"] if d["name"] == "用户")
    # 用户目录下 1 个 API + 1 个子目录
    assert len(user_dir["apis"]) == 1
    assert len(user_dir["children"]) == 1
    assert user_dir["children"][0]["name"] == "VIP"
    assert user_dir["children"][0]["apis"][0]["path"] == "/users/vip"


@pytest.mark.asyncio
async def test_tree_empty_project(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="empty", name="empty", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/tree", headers=_bearer("alice")
        )
    body = r.json()
    assert body["directories"] == []
    assert body["root_apis"] == []
