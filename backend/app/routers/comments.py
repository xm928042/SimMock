"""项目协作评论（WP10）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_member, require_member_strict
from app.errors import AppError, ErrorCode
from app.models.api import Api
from app.models.comment import Comment
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User

router = APIRouter()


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
    body: str
    created_at: datetime
    can_delete: bool = False


@router.get("/projects/{project_id}/comments", response_model=list[CommentRead])
async def list_comments(
    project: Annotated[Project, Depends(require_member)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    api_id: int | None = None,
    example_id: int | None = None,
) -> list[CommentRead]:
    stmt = select(Comment, User.username).outerjoin(User, User.id == Comment.user_id).where(
        Comment.project_id == project.id
    )
    if api_id is not None:
        stmt = stmt.where(Comment.api_id == api_id)
    if example_id is not None:
        stmt = stmt.where(Comment.example_id == example_id)
    rows = (await session.execute(stmt.order_by(Comment.id.desc()).limit(200))).all()
    return [
        CommentRead(
            id=c.id, project_id=c.project_id, api_id=c.api_id,
            example_id=c.example_id, user_id=c.user_id, username=u,
            body=c.body, created_at=c.created_at,
            can_delete=bool(
                getattr(user, "is_admin", False)
                or project.owner_id == user.id
                or c.user_id == user.id
            ),
        )
        for c, u in rows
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
    if body.api_id is None and body.example_id is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "评论必须挂在 api_id 或 example_id 上",
            key="errors.comment.missingTarget",
        )
    # 校验父行存在的同时**锁住它们**（FOR UPDATE）：否则「校验通过 → 别人删掉
    # 这个接口/模板 → 我们插入评论」这个窗口里，评论会挂到一个已经不存在的父行
    # 上。生产库零外键（见 mockapi_schema.sql 文件头），没人会来兜底，这条评论
    # 就是永久孤儿。
    #
    # 锁序固定「先 Api 后 ApiExample」，与删除路径 lock_apis_for_delete
    # （按 id 升序锁 Api，再删 example）一致，避免 1213。
    if body.api_id is not None:
        locked = (await session.execute(
            select(Api.id)
            .where(Api.id == body.api_id, Api.project_id == project.id)
            .with_for_update()
        )).scalar_one_or_none()
        if locked is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "api_id 不属于当前项目",
                key="errors.comment.apiForeignProject",
            )
    if body.example_id is not None:
        # 单表锁模板行：删模板走 examples.py 的 delete(ApiExample)，会撞同一行。
        owner_api = (await session.execute(
            select(ApiExample.api_id)
            .where(ApiExample.id == body.example_id)
            .with_for_update()
        )).scalar_one_or_none()
        if owner_api is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "example_id 不属于当前项目",
                key="errors.comment.exampleForeignProject",
            )
        if body.api_id is not None and owner_api != body.api_id:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "example_id 不属于 api_id",
                key="errors.comment.exampleForeignApi",
            )
        # 项目归属另查一次（不加锁，锁已经拿在上一条语句上）
        ok = (await session.execute(
            select(ApiExample.id).join(Api, Api.id == ApiExample.api_id).where(
                ApiExample.id == body.example_id, Api.project_id == project.id
            )
        )).scalar_one_or_none()
        if ok is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "example_id 不属于当前项目",
                key="errors.comment.exampleForeignProject",
            )
    c = Comment(
        project_id=project.id, api_id=body.api_id, example_id=body.example_id,
        user_id=user.id, body=text,
    )
    session.add(c)
    await session.commit()
    await session.refresh(c)
    return CommentRead(
        id=c.id, project_id=c.project_id, api_id=c.api_id, example_id=c.example_id,
        user_id=c.user_id, username=user.username, body=c.body, created_at=c.created_at,
        can_delete=True,
    )


@router.delete("/comments/{comment_id}", status_code=204, response_model=None)
async def delete_comment(
    comment_id: int,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    c = (await session.execute(select(Comment).where(Comment.id == comment_id))).scalar_one_or_none()
    if c is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "评论不存在",
            key="errors.comment.notFound",
        )
    project = (await session.execute(
        select(Project).where(Project.id == c.project_id)
    )).scalar_one_or_none()
    if project is None:
        # 孤儿评论：所属项目已不存在（生产库零外键，删项目时若有历史遗漏，
        # 或有人直连库删了项目，都会留下这种行）。此时没有 owner 可作权限
        # 依据 —— 只允许管理员清理，普通用户一律 404（与下面"非成员与不存在
        # 统一 404"同一口径，避免按 id 枚举）。
        # 早先这里用 scalar_one()，孤儿行会让 DELETE /comments/{id} 直接 500。
        if not getattr(user, "is_admin", False):
            raise AppError(
                ErrorCode.NOT_FOUND,
                "评论不存在",
                key="errors.comment.notFound",
            )
    elif not getattr(user, "is_admin", False):
        member = (await session.execute(
            select(ProjectMember.id).where(
                ProjectMember.project_id == c.project_id,
                ProjectMember.user_id == user.id,
            )
        )).scalar_one_or_none()
        # 非成员与不存在统一 404，避免按 id 枚举评论
        if member is None and project.owner_id != user.id:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "评论不存在",
                key="errors.comment.notFound",
            )
        if project.owner_id != user.id and c.user_id != user.id:
            raise AppError(
                ErrorCode.FORBIDDEN,
                "只能删除自己的评论",
                key="errors.comment.deleteOthers",
            )
    await session.delete(c)
    await session.commit()
