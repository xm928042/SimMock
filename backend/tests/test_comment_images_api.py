"""评论图片：与评论同请求创建 / 读取 / 删除 / 去重字节写回。

必须带 conftest 跑（session 来自 MySQL 测试库）。local 存储目录按 AI 图片
测试的现成模式钉到 tmp_path，避免写入仓库。
"""

from __future__ import annotations

from io import BytesIO

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select

from app.config import get_settings
from app.main import app
from app.models.api import Api
from app.models.comment import Comment, CommentImage
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


def _png(color="red") -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 24), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def local_dir(tmp_path, monkeypatch):
    target = tmp_path / "comment-images"
    monkeypatch.setattr(get_settings(), "ai_image_local_dir", str(target))
    return target


async def _seed(session):
    u = User(username="ci-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="ci-p", name="ci-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/ci")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


async def _post_comment_with_image(c, user, project_id, api_id, body, image):
    return await c.post(
        f"/api/v1/projects/{project_id}/comments/with-images",
        headers=_bearer(user.username),
        data={"body": body, "api_id": str(api_id)},
        files={"files": ("shot.png", image, "image/png")},
    )


@pytest.mark.asyncio
async def test_comment_with_images_roundtrip_and_dedupe_rewrite(session):
    u, p, a = await _seed(session)
    png = _png("red")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _post_comment_with_image(c, u, p.id, a.id, "带图评论", png)
        assert r.status_code == 201, r.text
        created = r.json()
        cid = created["id"]
        assert len(created["image_ids"]) == 1
        iid = created["image_ids"][0]

        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}",
            headers=_bearer(u.username),
        )).json()
        assert rows[0]["image_ids"] == [iid]

        img = await c.get(
            f"/api/v1/projects/{p.id}/comment-images/{iid}",
            headers=_bearer(u.username),
        )
        assert img.status_code == 200
        assert img.headers["content-type"].startswith("image/")
        thumb = await c.get(
            f"/api/v1/projects/{p.id}/comment-images/{iid}?thumb=true",
            headers=_bearer(u.username),
        )
        assert thumb.status_code == 200

        # 删除评论 → 图片行清空、字节删除（读取 404）。
        d = await c.delete(f"/api/v1/comments/{cid}", headers=_bearer(u.username))
        assert d.status_code == 204
        remaining = (await session.execute(
            select(CommentImage).where(CommentImage.comment_id == cid)
        )).scalars().all()
        assert remaining == []
        gone = await c.get(
            f"/api/v1/projects/{p.id}/comment-images/{iid}",
            headers=_bearer(u.username),
        )
        assert gone.status_code == 404

        # 同内容再传：去重命中一条字节已被删的对象行，save_object 必须写回，
        # 否则新评论的图片读取 404（本缺陷的回归用例）。
        r2 = await _post_comment_with_image(c, u, p.id, a.id, "同图再传", png)
        assert r2.status_code == 201, r2.text
        iid2 = r2.json()["image_ids"][0]
        again = await c.get(
            f"/api/v1/projects/{p.id}/comment-images/{iid2}",
            headers=_bearer(u.username),
        )
        assert again.status_code == 200

        d2 = await c.delete(
            f"/api/v1/comments/{r2.json()['id']}", headers=_bearer(u.username)
        )
        assert d2.status_code == 204


@pytest.mark.asyncio
async def test_comment_delete_keeps_shared_ai_image_bytes(session):
    """评论与 AI 图片可能 sha256 去重共享同一对象：删评论不能删掉共享字节。"""
    u, p, a = await _seed(session)
    png = _png("purple")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        ai = await c.post(
            "/api/v1/ai/images",
            headers=_bearer(u.username),
            files={"files": ("shared.png", png, "image/png")},
        )
        assert ai.status_code == 200, ai.text
        ai_id = ai.json()["images"][0]["id"]

        r = await _post_comment_with_image(c, u, p.id, a.id, "共享对象", png)
        assert r.status_code == 201, r.text
        d = await c.delete(
            f"/api/v1/comments/{r.json()['id']}", headers=_bearer(u.username)
        )
        assert d.status_code == 204

        still = await c.get(
            f"/api/v1/ai/images/{ai_id}", headers=_bearer(u.username)
        )
        assert still.status_code == 200, "删评论误删了 AI 图片共享的对象字节"


@pytest.mark.asyncio
async def test_comment_images_count_and_format_limits(session):
    u, p, a = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        too_many = await c.post(
            f"/api/v1/projects/{p.id}/comments/with-images",
            headers=_bearer(u.username),
            data={"body": "太多图", "api_id": str(a.id)},
            files=[
                ("files", (f"{i}.png", _png("blue"), "image/png"))
                for i in range(5)
            ],
        )
        assert too_many.status_code == 400
        assert too_many.json()["message_key"] == "errors.ai.imageCountExceeded"

        bad = await c.post(
            f"/api/v1/projects/{p.id}/comments/with-images",
            headers=_bearer(u.username),
            data={"body": "坏图", "api_id": str(a.id)},
            files={"files": ("x.txt", b"not an image", "text/plain")},
        )
        assert bad.status_code == 400
        assert bad.json()["message_key"] == "errors.ai.imageUnsupported"
        # 失败请求不留下评论/图片行。
        assert (await session.execute(select(Comment))).scalars().all() == []
        assert (await session.execute(select(CommentImage))).scalars().all() == []


@pytest.mark.asyncio
async def test_comment_images_are_purged_with_api_cascade(session):
    from app.services.cascade import purge_comments_for_apis

    u, p, a = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _post_comment_with_image(c, u, p.id, a.id, "级联删", _png("green"))
        assert r.status_code == 201, r.text
        iid = r.json()["image_ids"][0]

    await purge_comments_for_apis(session, [a.id])
    await session.commit()
    assert (await session.execute(select(Comment))).scalars().all() == []
    assert (await session.execute(select(CommentImage))).scalars().all() == []
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        gone = await c.get(
            f"/api/v1/projects/{p.id}/comment-images/{iid}",
            headers=_bearer(u.username),
        )
        assert gone.status_code == 404
