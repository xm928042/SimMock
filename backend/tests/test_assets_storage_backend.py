"""资源库接入统一存储层（Task 4）。

覆盖：
1. 迁移 0077 后 Asset 有 object_id 列（nullable, index, 零外键）。
2. 上传（默认 db 后端）：Asset.object_id 非空、指向的 StorageObject
   source=effective_backend("asset")（默认 db）、Asset.content_b64 为空
   （字节进对象行，业务行不再存 base64 副本）。
3. 图片上传有缩略图（对象行 thumb_key 非空）。
4. 兼容读：手工造的旧格式行（object_id=NULL + content_b64）仍可预览，
   _read_asset_bytes 对两代行都出正确字节。
5. 新格式行经 /raw 预览出正确字节与头。
6. 删除 Asset 行**不碰存储行**（R2-2：业务行删除不调用 delete_object；
   存储行保留成孤儿、字节不动——local 后端文件实测仍在）。
7. make_thumbnail：PNG/JPEG/WebP 产 480px 长边缩略图；非位图返回 None。
"""

from __future__ import annotations

import base64

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.asset import Asset
from app.models.project import Project
from app.models.storage_object import StorageObject
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.asset_store import make_thumbnail
from app.services.storage import effective_backend


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQAB"
    "h6FO1AAAAABJRU5ErkJggg=="
)


async def _seed_project(session) -> tuple[User, Project]:
    admin = User(username="root4", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    await session.flush()
    project = Project(name="t4proj", code="t4proj", owner_id=admin.id)
    session.add(project)
    await session.commit()
    return admin, project


async def _upload(client: AsyncClient, project_id: int, *, filename="a.png",
                  content=_PNG_1PX, mime="image/png") -> dict:
    r = await client.post(
        f"/api/v1/projects/{project_id}/assets",
        headers=_bearer("root4"),
        files={"files": (filename, content, mime)},
    )
    assert r.status_code == 201, r.text
    return r.json()[0]


# --- 模型与迁移形状 -------------------------------------------------------


async def test_asset_model_has_object_id_column():
    cols = Asset.__table__.columns
    assert "object_id" in cols
    col = cols["object_id"]
    assert col.nullable is True
    assert col.foreign_keys == set(), "零外键约定：object_id 不建 FK"
    assert any(ix.columns.keys() == ["object_id"] for ix in Asset.__table__.indexes), \
        "object_id 需要单列索引"


# --- 上传走存储层 ---------------------------------------------------------


async def test_upload_stores_object_and_links_asset(session):
    _, project = await _seed_project(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _upload(c, project.id)
    asset = (await session.execute(
        select(Asset).where(Asset.id == body["id"])
    )).scalar_one()
    assert asset.object_id is not None
    backend = await effective_backend("asset", session)
    assert backend == "db"  # 默认
    obj = await session.get(StorageObject, asset.object_id)
    assert obj is not None
    assert obj.source == backend
    assert base64.b64decode(obj.content_b64) == _PNG_1PX
    # 业务行不再存字节副本（统一存储层后 content_b64 只用于兼容旧行）
    assert not asset.content_b64
    assert base64.b64decode(obj.content_b64) == _PNG_1PX
    assert obj.mime == "image/png"
    assert obj.size_bytes == len(_PNG_1PX)


async def test_image_upload_has_thumbnail(session):
    _, project = await _seed_project(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _upload(c, project.id)
    asset = (await session.execute(
        select(Asset).where(Asset.id == body["id"])
    )).scalar_one()
    obj = await session.get(StorageObject, asset.object_id)
    assert obj.thumb_key, "位图上传必须有缩略图键"
    assert obj.thumb_size_bytes > 0


# --- 兼容读与 _read_asset_bytes ------------------------------------------


async def test_legacy_row_still_previewable(session):
    """旧格式行（object_id=NULL + content_b64）预览不回归。"""
    _, project = await _seed_project(session)
    legacy = Asset(
        project_id=project.id, kind="upload", name="legacy",
        mime="image/png", filename="legacy.png", size_bytes=len(_PNG_1PX),
        content_b64=base64.b64encode(_PNG_1PX).decode("ascii"),
        delivery="inline", width=1, height=1, created_by=None,
    )
    session.add(legacy)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/assets/{legacy.id}/raw",
            headers=_bearer("root4"),
        )
    assert r.status_code == 200, r.text
    assert r.content == _PNG_1PX
    assert r.headers["content-type"].startswith("image/png")


async def test_new_format_row_preview_via_open_object(session):
    """新格式行（object_id 指向 db 对象）经同一 _read_asset_bytes 预览。"""
    _, project = await _seed_project(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _upload(c, project.id)
        r = await c.get(
            f"/api/v1/projects/{project.id}/assets/{body['id']}/raw",
            headers=_bearer("root4"),
        )
    assert r.status_code == 200, r.text
    assert r.content == _PNG_1PX


async def test_missing_object_bytes_maps_to_400(session):
    """新格式行字节被 GC 清掉（content_b64=NULL）→ 预览 400 不 500。"""
    _, project = await _seed_project(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _upload(c, project.id)
    asset = (await session.execute(
        select(Asset).where(Asset.id == body["id"])
    )).scalar_one()
    obj = await session.get(StorageObject, asset.object_id)
    obj.content_b64 = None  # 模拟 GC 已清字节
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/assets/{body['id']}/raw",
            headers=_bearer("root4"),
        )
    assert r.status_code == 400, r.status_code
    body = r.json()
    assert "资源内容已损坏" in body.get("message", ""), body
    assert body.get("message_key") == "errors.asset.contentCorrupt"


# --- 删除语义（R2-2）-----------------------------------------------------


async def test_delete_asset_keeps_storage_row_and_bytes(session, tmp_path, monkeypatch):
    """删 Asset 行后存储行保留（孤儿）、local 后端字节文件不动。"""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ai_image_local_dir", str(tmp_path / "t4local"))
    # 强制 asset 后端为 local 以实测文件不被删
    from app.services.system_settings import set_setting
    await set_setting(session, "asset_storage_backend", "local", None)

    _, project = await _seed_project(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = await _upload(c, project.id)
        r = await c.delete(
            f"/api/v1/projects/{project.id}/assets/{body['id']}",
            headers=_bearer("root4"),
        )
    assert r.status_code == 204, r.text
    # 业务行已删
    assert (await session.execute(
        select(Asset).where(Asset.id == body["id"])
    )).scalar_one_or_none() is None
    # 存储行保留成孤儿，字节不动
    remaining = (await session.execute(select(StorageObject))).scalars().all()
    assert len(remaining) >= 1
    for obj in remaining:
        if obj.source == "local":
            assert obj.storage_key
            from app.services.storage import _local_path
            path = _local_path(obj.storage_key)
            assert path.exists(), f"删除业务行不应删 local 字节文件：{path}"


# --- make_thumbnail -------------------------------------------------------


def test_make_thumbnail_png_scales_to_480():
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (960, 480), (200, 30, 30)).save(buf, format="PNG")
    raw = buf.getvalue()
    thumb = make_thumbnail(raw, "image/png")
    assert thumb is not None
    with Image.open(io.BytesIO(thumb)) as im:
        assert max(im.size) == 480
        assert im.format == "PNG"


def test_make_thumbnail_non_bitmap_returns_none():
    assert make_thumbnail(b"not an image at all", "text/plain") is None


def test_make_thumbnail_webp_passthrough():
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), (10, 10, 200)).save(buf, format="WEBP")
    thumb = make_thumbnail(buf.getvalue(), "image/webp")
    assert thumb is not None
    with Image.open(io.BytesIO(thumb)) as im:
        assert max(im.size) <= 480


async def test_corrupt_image_upload_still_succeeds_without_thumb(session):
    """嗅探判成位图但 Pillow 打不开（截断 PNG）→ 上传仍成功、无缩略图。

    make_thumbnail 契约「失败返回 None 不阻塞上传」的实数据验证：
    变异 M5（失败上抛）会让本用例 500。
    """
    _, project = await _seed_project(session)
    truncated = _PNG_1PX[:33]  # 合法头 + 截断体：嗅探得出 image/png，Pillow 打不开
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/assets",
            headers=_bearer("root4"),
            files={"files": ("bad.png", truncated, "image/png")},
        )
    assert r.status_code == 201, r.text
    asset = (await session.execute(
        select(Asset).where(Asset.id == r.json()[0]["id"])
    )).scalar_one()
    obj = await session.get(StorageObject, asset.object_id)
    assert obj is not None and not obj.thumb_key, "坏图不得有缩略图"
