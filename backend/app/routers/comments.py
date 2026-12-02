"""项目协作评论。"""

from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    _is_member,
    get_current_user,
    refresh_actor_current,
    require_member,
    require_member_strict,
)
from app.errors import AppError, ErrorCode
from app.models.api import Api
from app.models.comment import Comment, CommentImage
from app.models.example import ApiExample
from app.models.project import Project
from app.models.storage_object import StorageObject
from app.models.user import User
from app.services.ai_image_pipeline import compress_image
from app.services.comment_images import purge_comment_images
from app.services.project_locks import lock_project_shared
from app.services.storage import delete_object, effective_backend, open_object, save_object

router = APIRouter()

MAX_COMMENT_IMAGES = 4
MAX_COMMENT_IMAGE_BYTES = 5 * 1024 * 1024


class CommentCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
    api_id: int | None = None
    example_id: int | None = None


class CommentRead(BaseModel):
    id: int
    project_id: int
    api_id: int | None
    example_id: int | None
    user_id: int | None
    username: str | None = None
    # 昵称：显示优先用它，NULL（用户没设/已删）时前端回退 username
    display_name: str | None = None
    # 作者头像 URL（/api/v1/users/avatars/{id}）；用户已删或没传头像时 None，
    # 前端回退首字母圆点
    avatar_url: str | None = None
    body: str
    created_at: datetime
    can_delete: bool = False
    # 评论图片：只有 id；读取走受成员校验的
    # /projects/{id}/comment-images/{image_id}[/thumb]。
    image_ids: list[int] = Field(default_factory=list)


async def _validate_and_lock_target(
    session: AsyncSession,
    project: Project,
    api_id: int | None,
    example_id: int | None,
) -> None:
    """评论目标的公共校验（锁序：先 Api 后 ApiExample，与删除路径一致）。"""
    if api_id is None and example_id is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "评论必须挂在 api_id 或 example_id 上",
            key="errors.comment.missingTarget",
        )
    if api_id is not None:
        locked = (await session.execute(
            select(Api.id)
            .where(Api.id == api_id, Api.project_id == project.id)
            .with_for_update()
        )).scalar_one_or_none()
        if locked is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "api_id 不属于当前项目",
                key="errors.comment.apiForeignProject",
            )
    if example_id is not None:
        owner_api = (await session.execute(
            select(ApiExample.api_id)
            .where(ApiExample.id == example_id)
            .with_for_update()
        )).scalar_one_or_none()
        if owner_api is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "example_id 不属于当前项目",
                key="errors.comment.exampleForeignProject",
            )
        if api_id is not None and owner_api != api_id:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "example_id 不属于 api_id",
                key="errors.comment.exampleForeignApi",
            )
        ok = (await session.execute(
            select(ApiExample.id).join(Api, Api.id == ApiExample.api_id).where(
                ApiExample.id == example_id, Api.project_id == project.id
            )
        )).scalar_one_or_none()
        if ok is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "example_id 不属于当前项目",
                key="errors.comment.exampleForeignProject",
            )


async def _image_ids_for_comments(
    session: AsyncSession, comment_ids: list[int],
) -> dict[int, list[int]]:
    """一次查询取回多条评论的图片 id（按评论分组，避免 N+1）。"""
    if not comment_ids:
        return {}
    rows = (await session.execute(
        select(CommentImage.comment_id, CommentImage.id)
        .where(CommentImage.comment_id.in_(comment_ids))
        .order_by(CommentImage.id)
    )).all()
    grouped: dict[int, list[int]] = defaultdict(list)
    for comment_id, image_id in rows:
        grouped[int(comment_id)].append(int(image_id))
    return dict(grouped)


def _comment_read(
    comment: Comment,
    user: User,
    *,
    image_ids: list[int] | None = None,
    can_delete: bool = True,
) -> CommentRead:
    return CommentRead(
        id=comment.id, project_id=comment.project_id, api_id=comment.api_id,
        example_id=comment.example_id, user_id=comment.user_id,
        username=user.username, display_name=user.display_name,
        avatar_url=user.avatar_url, body=comment.body,
        created_at=comment.created_at, can_delete=can_delete,
        image_ids=image_ids or [],
    )


@router.get("/projects/{project_id}/comments", response_model=list[CommentRead])
async def list_comments(
    project: Annotated[Project, Depends(require_member)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    api_id: int | None = None,
    example_id: int | None = None,
) -> list[CommentRead]:
    stmt = select(Comment, User.username, User.display_name, User.avatar_object_id).outerjoin(
        User, User.id == Comment.user_id
    ).where(
        Comment.project_id == project.id
    )
    if api_id is not None:
        stmt = stmt.where(Comment.api_id == api_id)
    if example_id is not None:
        stmt = stmt.where(Comment.example_id == example_id)
    rows = (await session.execute(stmt.order_by(Comment.id.desc()).limit(200))).all()
    # C2：公开项目对非成员也放行读列表（require_member），
    # 但 DELETE 走成员判据、非成员一律 404。旧判据只看「自己的评论」，被移出的
    # 成员会在列表里看到 can_delete=True，点删除却 404。
    # 成员资格一次性查询（不能按行查，避免 N+1）；admin/owner 短路省掉查询。
    can_delete_any = bool(
        getattr(user, "is_admin", False) or project.owner_id == user.id
    )
    is_project_member = can_delete_any or await _is_member(
        session, project, user.id)
    image_ids = await _image_ids_for_comments(
        session, [int(c.id) for c, _u, _dn, _aid in rows])
    return [
        CommentRead(
            id=c.id, project_id=c.project_id, api_id=c.api_id,
            example_id=c.example_id, user_id=c.user_id, username=u,
            display_name=dn,
            # 与 User.avatar_url 属性同构（models/user.py），这里从 join 列现算
            avatar_url=f"/api/v1/users/avatars/{aid}" if aid is not None else None,
            body=c.body, created_at=c.created_at,
            can_delete=bool(
                can_delete_any or (is_project_member and c.user_id == user.id)
            ),
            image_ids=image_ids.get(int(c.id), []),
        )
        for c, u, dn, aid in rows
    ]


@router.post("/projects/{project_id}/comments", response_model=CommentRead, status_code=201)
async def create_comment(
    body: CommentCreate,
    project: Annotated[Project, Depends(require_member_strict)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CommentRead:
    text = body.body.strip()
    if not text:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "评论正文不能为空",
            key="errors.comment.emptyBody",
        )
    await _validate_and_lock_target(session, project, body.api_id, body.example_id)
    c = Comment(
        project_id=project.id, api_id=body.api_id, example_id=body.example_id,
        user_id=user.id, body=text,
    )
    session.add(c)
    await session.commit()
    await session.refresh(c)
    return _comment_read(c, user)


@router.post(
    "/projects/{project_id}/comments/with-images",
    response_model=CommentRead, status_code=201,
)
async def create_comment_with_images(
    project: Annotated[Project, Depends(require_member_strict)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    body: str = Form(...),
    api_id: int | None = Form(None),
    example_id: int | None = Form(None),
    files: list[UploadFile] = File(default=[]),
) -> CommentRead:
    """带图片的评论：图片与评论同一次请求创建（没有未绑定/过期图片）。

    图片先全部压缩进内存，任何一张不合格都不落盘；保存对象/评论/图片行
    任一步失败，删除本批已写出的对象字节并回滚。
    """
    text = body.strip()
    if not text:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "评论正文不能为空",
            key="errors.comment.emptyBody",
        )
    if len(files) > MAX_COMMENT_IMAGES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"一条评论最多上传 {MAX_COMMENT_IMAGES} 张图片（本次 {len(files)} 张）",
            key="errors.ai.imageCountExceeded",
            params={"p1": str(MAX_COMMENT_IMAGES), "p2": str(len(files))},
        )
    prepared: list[tuple[bytes, bytes, dict]] = []
    for upload in files:
        filename = upload.filename or "image"
        if upload.size is not None and upload.size > MAX_COMMENT_IMAGE_BYTES:
            actual = f"{upload.size / 1024 / 1024:.1f}"
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"{filename} 为 {actual}MB，超过单张图片上限 "
                f"{MAX_COMMENT_IMAGE_BYTES // (1024 * 1024)}MB",
                key="errors.ai.imageTooLarge",
                params={
                    "p1": str(filename), "p2": str(actual),
                    "p3": str(MAX_COMMENT_IMAGE_BYTES // (1024 * 1024)),
                },
            )
        raw = await upload.read()
        await upload.close()
        if len(raw) > MAX_COMMENT_IMAGE_BYTES:
            actual = f"{len(raw) / 1024 / 1024:.1f}"
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"{filename} 为 {actual}MB，超过单张图片上限 "
                f"{MAX_COMMENT_IMAGE_BYTES // (1024 * 1024)}MB",
                key="errors.ai.imageTooLarge",
                params={
                    "p1": str(filename), "p2": str(actual),
                    "p3": str(MAX_COMMENT_IMAGE_BYTES // (1024 * 1024)),
                },
            )
        try:
            original, thumb, meta = await asyncio.to_thread(compress_image, raw)
        except ValueError as exc:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "图片格式不支持或像素超限：仅接受 PNG / JPEG / WebP 静态图，"
                "且不超过 40MP",
                key="errors.ai.imageUnsupported",
            ) from exc
        prepared.append((original, thumb, meta))

    # 目标行锁只在真正落库期间持有：压缩是 CPU 活，不能把 Api/ApiExample
    # 的 FOR UPDATE 拖进去（并发删除/编辑会被无谓阻塞）。
    await _validate_and_lock_target(session, project, api_id, example_id)

    # 去重命中的对象行可能被 AI 图片/资源库/其它评论共享：失败清理只能删
    # 本请求新建的字节，绝不能删已有对象的字节（同 AI 上传的 preexisting_ids）。
    backend = await effective_backend("comment_image", session)
    digests = [hashlib.sha256(original).hexdigest() for original, _, _ in prepared]
    preexisting_ids: set[int] = set()
    if digests:
        preexisting_ids = set((await session.execute(
            select(StorageObject.id).where(
                StorageObject.source == backend,
                StorageObject.sha256.in_(digests),
            )
        )).scalars().all())

    saved: list[StorageObject] = []
    try:
        c = Comment(
            project_id=project.id, api_id=api_id, example_id=example_id,
            user_id=user.id, body=text,
        )
        session.add(c)
        await session.flush()
        for original, thumb, meta in prepared:
            obj = await save_object(
                session,
                data=original,
                mime=meta["mime"],
                kind="comment_image",
                thumb=thumb,
                thumb_mime=meta["mime"],
                width=meta["width"],
                height=meta["height"],
                created_by=user.id,
            )
            saved.append(obj)
            session.add(CommentImage(
                project_id=project.id, comment_id=int(c.id),
                user_id=user.id, object_id=obj.id,
                # 缩略图与父对象共用 StorageObject.thumb_key（表里该列保留未用）
                thumb_object_id=None,
            ))
        await session.commit()
        await session.refresh(c)
    except BaseException:
        for obj in saved:
            if obj.id in preexisting_ids:
                continue
            try:
                await delete_object(session, obj)
            except Exception:  # noqa: BLE001 —— 清理失败不掩盖原始异常
                pass
        await session.rollback()
        raise
    image_ids = await _image_ids_for_comments(session, [int(c.id)])
    return _comment_read(c, user, image_ids=image_ids.get(int(c.id), []))


@router.get("/projects/{project_id}/comment-images/{image_id}")
async def get_comment_image(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
    image_id: int,
    thumb: bool = False,
) -> StreamingResponse:
    """读取评论图片（/thumb 读缩略图）。与评论列表同口径：项目可读即可读。"""
    row = await session.get(CommentImage, image_id)
    if row is None or int(row.project_id) != int(project.id):
        raise AppError(
            ErrorCode.NOT_FOUND, "图片不存在", key="errors.asset.notFound")
    use_thumb = bool(thumb)
    obj = await session.get(StorageObject, row.object_id)
    if obj is None:
        raise AppError(
            ErrorCode.NOT_FOUND, "图片不存在", key="errors.asset.notFound")
    agen = open_object(session, obj, thumb=use_thumb)
    try:
        first = await agen.__anext__()
    except StopAsyncIteration:
        await agen.aclose()
        raise AppError(
            ErrorCode.NOT_FOUND, "图片不存在", key="errors.asset.notFound")
    except FileNotFoundError:
        await agen.aclose()
        raise AppError(
            ErrorCode.NOT_FOUND, "图片不存在", key="errors.asset.notFound")
    except Exception:  # noqa: BLE001 —— 上游/存储读取故障统一 502
        await agen.aclose()
        raise AppError(
            ErrorCode.UPSTREAM, "图片暂时无法读取，请稍后重试",
            key="errors.ai.imageUnavailable")

    async def body():
        try:
            yield first
            async for chunk in agen:
                yield chunk
        finally:
            await agen.aclose()

    media_type = obj.mime or "application/octet-stream"
    return StreamingResponse(
        body(), media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.delete("/comments/{comment_id}", status_code=204, response_model=None)
async def delete_comment(
    comment_id: int,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    # 锁序 Project S → User S → ProjectMember S → Comment X：先快照读评论拿
    # project_id（不加锁），再取 Project 共享锁、刷新请求身份、当前读成员，
    # 最后当前读评论。若成员判据留在普通读，RR 快照会读回等待锁之前已提交的
    # 成员行——被移出的成员仍能删自己的评论。
    #
    # A2-1：成员当前读必须在 Comment X **之前**。删用户路径
    # ``users._purge_user_references`` 先删 ProjectMember（X）再改 Comment（X）；
    # 若这里先持 Comment X 再等 ProjectMember S，两条路径成环 → 1213 → 500。
    snapshot = (await session.execute(
        select(Comment).where(Comment.id == comment_id)
    )).scalar_one_or_none()
    if snapshot is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "评论不存在",
            key="errors.comment.notFound",
        )
    project_id = int(snapshot.project_id)

    project_exists = await lock_project_shared(session, project_id)
    fresh = await refresh_actor_current(session, user)
    if fresh is None:
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "用户已不存在",
            key="errors.auth.userGone",
        )
    user = fresh

    # A2-1：成员判据（ProjectMember FOR SHARE）必须在 Comment X
    # 之前完成。admin 跳过；孤儿项目/非成员统一 404，口径不变。
    is_admin = getattr(user, "is_admin", False)
    project: Project | None = None
    if not is_admin:
        if not project_exists:
            # 孤儿评论：所属项目已不存在（生产库零外键，删项目时若有历史遗漏，
            # 或有人直连库删了项目，都会留下这种行）。此时没有 owner 可作权限
            # 依据 —— 只允许管理员清理，普通用户一律 404（与下面"非成员与不存在
            # 统一 404"同一口径，避免按 id 枚举）。
            # 早先这里用 scalar_one()，孤儿行会让 DELETE /comments/{id} 直接 500。
            raise AppError(
                ErrorCode.NOT_FOUND,
                "评论不存在",
                key="errors.comment.notFound",
            )
        # lock_project_shared 的 populate_existing 已把 Project 行刷新进
        # identity map；session.get 不会退回事务快照里的旧值。
        project = await session.get(Project, project_id)
        if project is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "评论不存在",
                key="errors.comment.notFound",
            )
        # 成员判据必须当前读（FOR SHARE）：等待 Project 锁之前的快照可能
        # 早于「被移出项目」的提交。位置必须在 Comment X 之前（A2-1）。
        if not await _is_member(session, project, user.id, current=True):
            # 非成员与不存在统一 404，避免按 id 枚举评论
            raise AppError(
                ErrorCode.NOT_FOUND,
                "评论不存在",
                key="errors.comment.notFound",
            )

    # 当前读评论：等待 Project/成员锁期间评论可能已被并发删除；项目归属也必须
    # 与快照一致（评论没有改项目的路径，这里是防御性谓词）。
    #
    # C1：这里必须**直接取排他锁**（FOR UPDATE）。
    # 旧实现用 FOR SHARE 当前读，随后 session.delete(c) 隐式升级为 X：
    # 两个并发删除都会先持 S、再互相等待升级，InnoDB 判 1213 死锁，
    # 未处理异常 → 500。锁序：Project S → User S → ProjectMember S → Comment X。
    c = (await session.execute(
        select(Comment).where(
            Comment.id == comment_id,
            Comment.project_id == project_id,
        ).with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if c is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "评论不存在",
            key="errors.comment.notFound",
        )

    if not is_admin and project is not None:
        if project.owner_id != user.id and c.user_id != user.id:
            raise AppError(
                ErrorCode.FORBIDDEN,
                "只能删除自己的评论",
                key="errors.comment.deleteOthers",
            )
    # 评论图片随评论删除：先删图片行与对象字节（零外键库不靠 DB 级联）。
    await purge_comment_images(session, [int(c.id)])
    await session.delete(c)
    await session.commit()
