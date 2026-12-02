"""AI 图片上传 / 读取路由。

四条硬性口径：

1. **总开关在路由自己的闸门前判**：`ai_image_enabled=false` 直接在
   大小/配额闸门之前返回 403（multipart 解析在进端点前已完成；这里避免
   的是继续做无意义的校验、压缩与落盘）。
2. **配额按用户已用字节**：`SUM(storage_objects.size_bytes)` 通过
   `simmock_ai_images.object_id` JOIN 聚合（零外键，JOIN 由应用层写）；
   本次上传按 `len(raw)` 预估，超限不落任何对象。
3. **上传两阶段，批次原子**：第一阶段纯内存压缩（任何一张失败都零写入），
   第二阶段才 `save_object`；第二阶段任一失败时对已创建对象
   `delete_object`（只删字节，不删行）后重新抛出。
4. **GET 先预读首块再进 StreamingResponse**（R2-5）：`open_object` 是
   async generator，缺键/缺字节延迟到首次迭代才抛。不预读的话响应头
   已发出，客户端拿到 200 + 空 body。缺字节 → 404，数据损坏 → 400，
   上游暂不可用 → 502，不允许裸异常逃成 500。

上传成功时写 `expires_at = now(UTC) + ai_image_retention_days`；`created_at` 交给模型 default。
"""

from __future__ import annotations

import asyncio
import binascii
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, AsyncIterator

import httpx
from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.errors import AppError, ErrorCode
from app.models.ai_image import AIImage
from app.models.storage_object import StorageObject
from app.models.user import User
from app.services.ai_image_pipeline import compress_image
from app.services.storage import (
    StorageConfigError,
    delete_object,
    effective_backend,
    open_object,
    save_object,
)
from app.services.ai_image_gate import image_enabled
from app.services.system_settings import (
    DEFAULT_IMAGE_PER_MESSAGE_MAX, get_int_setting,
)

router = APIRouter(prefix="/ai/images", tags=["ai-images"])

logger = logging.getLogger(__name__)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(get_current_user)]

# 单张图片硬上限（brief 未给设置键，固定 10MB）
MAX_IMAGE_BYTES = 10 * 1024 * 1024

# 读取时统一映射错误：缺字节 → 404；损坏 → 400；上游暂不可用 → 502
_MISSING_MSG = "资源不存在"
_CORRUPT_MSG = "资源内容已损坏，无法预览，请重新上传"
_UNAVAILABLE_MSG = "图片暂时无法读取，请稍后重试"


def _missing() -> AppError:
    """非 owner / 不存在 / 字节缺失共用同一条 404（不泄漏存在性）。"""
    return AppError(ErrorCode.NOT_FOUND, _MISSING_MSG, key="errors.asset.notFound")


def _corrupt() -> AppError:
    """库里的对象字节取不出来（坏 base64 / 未知 source / local IO 错）。"""
    return AppError(
        ErrorCode.BAD_REQUEST, _CORRUPT_MSG, key="errors.asset.contentCorrupt"
    )


def _unavailable() -> AppError:
    """S3 上游返回非 404/410 或网络错误：字节暂时取不到，502 而不是 500。"""
    return AppError(
        ErrorCode.UPSTREAM, _UNAVAILABLE_MSG, key="errors.ai.imageUnavailable"
    )


def _too_large(filename: str, size: int) -> AppError:
    limit_mb = MAX_IMAGE_BYTES // (1024 * 1024)
    actual_mb = f"{size / 1024 / 1024:.1f}"
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"{filename} 为 {actual_mb}MB，超过单张图片上限 {limit_mb}MB",
        key="errors.ai.imageTooLarge",
        params={"p1": str(filename), "p2": str(actual_mb), "p3": str(limit_mb)},
    )


async def _owned_image(
    session: AsyncSession, image_id: int, user_id: int
) -> AIImage:
    """取图片行；不存在与「别人的图片」返回逐字相同的 404。"""
    row = await session.get(AIImage, image_id)
    if row is None or row.user_id != user_id:
        raise _missing()
    return row


async def _object_or_404(
    session: AsyncSession, object_id: int | None
) -> StorageObject:
    if object_id is None:
        raise _missing()
    obj = await session.get(StorageObject, object_id)
    if obj is None:
        raise _missing()
    return obj


async def _prefetched_stream(
    session: AsyncSession, obj: StorageObject, *, thumb: bool
) -> AsyncIterator[bytes]:
    """先取首个 chunk，把 open_object 的延迟校验提前到响应头之前。

    跨后端异常类型不一致（local/db → FileNotFoundError，s3 →
    httpx.HTTPStatusError，db 坏 base64 → binascii.Error），这里统一成
    AppError；其余未知异常也收敛，绝不漏成 500。
    """
    agen = open_object(session, obj, thumb=thumb)
    try:
        first = await agen.__anext__()
    except BaseException as exc:
        # 失败即关：open_object 在首次迭代才开文件/建连接，异常路径也要释放
        await agen.aclose()
        if isinstance(exc, StopAsyncIteration):
            raise _missing() from None
        if isinstance(exc, FileNotFoundError):
            raise _missing() from exc
        if isinstance(exc, httpx.HTTPStatusError):
            # S3 明确回 404/410 = 字节没了；其它状态码 = 上游故障（502）
            status = exc.response.status_code if exc.response is not None else None
            if status in (404, 410):
                raise _missing() from exc
            raise _unavailable() from exc
        if isinstance(exc, httpx.HTTPError):
            # 网络错误 / 超时：字节暂时取不到，同样按上游故障收敛
            raise _unavailable() from exc
        if isinstance(exc, OSError):
            # local 读盘失败（权限/IO）：按数据不可读处理，不裸奔成 500
            raise _corrupt() from exc
        if isinstance(exc, (binascii.Error, StorageConfigError, ValueError)):
            # 未知 source / 非法 local 键 / 坏 base64 / 其它脏数据
            raise _corrupt() from exc
        raise

    async def _body() -> AsyncIterator[bytes]:
        try:
            yield first
            async for chunk in agen:
                yield chunk
        finally:
            await agen.aclose()

    return _body()


@router.post("")
async def upload_images(
    session: SessionDep,
    current_user: UserDep,
    files: list[UploadFile] = File(...),
) -> dict:
    """multipart 上传（字段名 `files`）。单请求数量/单张大小/用户配额三道闸。"""
    # 闸门 0：总开关。先于本路由自己的大小/配额闸门（见模块 docstring 第 1 条）。
    if not await image_enabled(session):
        raise AppError(
            ErrorCode.FORBIDDEN,
            "AI 图片功能已关闭，请联系管理员开启",
            key="errors.ai.imageDisabled",
        )

    max_files = await get_int_setting(
        session, "ai_image_per_message_max", DEFAULT_IMAGE_PER_MESSAGE_MAX,
    )
    if len(files) > max_files:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"一次最多上传 {max_files} 张图片（本次 {len(files)} 张）",
            key="errors.ai.imageCountExceeded",
            # 占位按模板槽位编号：p1=上限、p2=本次张数（渲染出的中英文
            # 语序都是「上限在前、本次在后」；仓库守卫要求两语占位顺序一致）
            params={"p1": str(max_files), "p2": str(len(files))},
        )

    # 闸门 1：读前按 UploadFile.size 拒（省内存）；读后按实际 len(raw) 复判
    # （.size 是解析器的账，配额/对象行都按实际字节记）。取严的一边。
    raws: list[bytes] = []
    incoming = 0
    for f in files:
        filename = f.filename or "image"
        if f.size is not None and f.size > MAX_IMAGE_BYTES:
            raise _too_large(filename, f.size)
        raw = await f.read()
        await f.close()
        if len(raw) > MAX_IMAGE_BYTES:
            raise _too_large(filename, len(raw))
        raws.append(raw)
        incoming += len(raw)

    # 闸门 2：用户配额（按已入库对象字节聚合；本次按原始输入长度预估）
    quota_mb = await get_int_setting(session, "ai_image_user_quota_mb", 500)
    used_bytes = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(StorageObject.size_bytes), 0))
                .select_from(AIImage)
                .join(StorageObject, StorageObject.id == AIImage.object_id)
                .where(AIImage.user_id == current_user.id)
            )
        ).scalar_one()
    )
    if used_bytes + incoming > quota_mb * 1024 * 1024:
        used_mb = f"{used_bytes / 1024 / 1024:.1f}"
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"图片存储已用 {used_mb}MB，本次上传后将超过个人配额 {quota_mb}MB",
            key="errors.ai.imageQuotaExceeded",
            params={"p1": str(used_mb), "p2": str(quota_mb)},
        )

    # 闸门全过才压缩/落库：任何一张不合格都整批拒绝，不留半批对象。
    retention_days = await get_int_setting(session, "ai_image_retention_days", 7)
    expires_at = datetime.now(timezone.utc) + timedelta(days=retention_days)

    # 第一阶段：全部压缩放内存。任何一张解码/像素/动画失败 → 400，
    # 此时一个字节都没落盘（这是批次原子性的第一道保证）。
    prepared: list[tuple[bytes, bytes, dict]] = []
    for raw in raws:
        try:
            # Pillow 解码/编码是同步阻塞调用，放线程池避免卡事件循环
            original, thumb, meta = await asyncio.to_thread(compress_image, raw)
        except ValueError as e:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "图片格式不支持或像素超限：仅接受 PNG / JPEG / WebP 静态图，"
                "且不超过 40MP",
                key="errors.ai.imageUnsupported",
            ) from e
        prepared.append((original, thumb, meta))

    # 第二阶段：落对象/业务行。任一张失败 → 删掉本批次已写出的字节，
    # 再 rollback 掉未提交的行；否则失败请求会在 local/S3 留下孤儿文件。
    # 注意：save_object 会按 sha256 去重到**本批次之前**的已有行，那些行
    # 不属于本次请求，绝不能删（否则把别的会话在用的字节删掉）。
    backend = await effective_backend("ai_image", session)
    digests = [hashlib.sha256(original).hexdigest() for original, _, _ in prepared]
    preexisting_ids = set(
        (
            await session.execute(
                select(StorageObject.id).where(
                    StorageObject.source == backend,
                    StorageObject.sha256.in_(digests),
                )
            )
        ).scalars()
    )

    created: list[tuple[AIImage, StorageObject]] = []
    cleanup: dict[int, StorageObject] = {}
    try:
        for original, thumb, meta in prepared:
            obj = await save_object(
                session,
                data=original,
                mime=meta["mime"],
                kind="ai_image",
                thumb=thumb,
                thumb_mime=meta["mime"],
                width=meta["width"],
                height=meta["height"],
                created_by=current_user.id,
            )
            if obj.id not in preexisting_ids:
                cleanup[obj.id] = obj
            # sha256 去重可能复用一条没有宽高的旧对象行（同字节，尺寸本该相同）：
            # 补齐后再返回，保证响应元数据齐全，也让库里的对象行成为真源。
            if obj.width is None:
                obj.width = meta["width"]
            if obj.height is None:
                obj.height = meta["height"]
            row = AIImage(
                user_id=current_user.id,
                object_id=obj.id,
                expires_at=expires_at,
            )
            session.add(row)
            created.append((row, obj))

        await session.commit()
    except BaseException:
        for obj in cleanup.values():
            try:
                # 只删字节不删行（delete_object 的既有契约）；行由 rollback 清掉
                await delete_object(session, obj)
            except Exception:
                logger.exception(
                    "AI 图片批次失败后清理残留字节失败：object_id=%s", obj.id
                )
        await session.rollback()
        raise

    return {
        "images": [
            {
                "id": row.id,
                "width": obj.width,
                "height": obj.height,
                # 实际入库字节（压缩后的 WebP），不是压缩前输入大小
                "size_bytes": obj.size_bytes,
                "thumb_size_bytes": obj.thumb_size_bytes,
            }
            for row, obj in created
        ]
    }


@router.get("/{image_id}")
async def get_image(
    image_id: int,
    session: SessionDep,
    current_user: UserDep,
) -> StreamingResponse:
    row = await _owned_image(session, image_id, current_user.id)
    obj = await _object_or_404(session, row.object_id)
    body = await _prefetched_stream(session, obj, thumb=False)
    return StreamingResponse(
        body,
        media_type=obj.mime,
        headers={
            "Cache-Control": "private",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{image_id}/thumb")
async def get_image_thumb(
    image_id: int,
    session: SessionDep,
    current_user: UserDep,
) -> StreamingResponse:
    row = await _owned_image(session, image_id, current_user.id)
    if row.thumb_object_id is not None:
        # 显式拆出的缩略图对象行（db 后端将来若把 thumb 行 id 写进来）
        obj = await _object_or_404(session, row.thumb_object_id)
        body = await _prefetched_stream(session, obj, thumb=False)
    else:
        obj = await _object_or_404(session, row.object_id)
        body = await _prefetched_stream(session, obj, thumb=True)
    return StreamingResponse(
        body,
        media_type=obj.mime,
        headers={
            "Cache-Control": "private",
            "X-Content-Type-Options": "nosniff",
        },
    )
