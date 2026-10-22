"""项目协作评论（WP10）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_member
from app.errors import AppError, ErrorCode
from app.models.comment import Comment
from app.models.project import Project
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


@router.get("/projects/{project_id}/comments", response_model=list[CommentRead])
async def list_comments(
    project: Annotated[Project, Depends(require_member)],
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
        )
        for c, u in rows
    ]


@router.post("/projects/{project_id}/comments", response_model=CommentRead, status_code=201)
async def create_comment(
    body: CommentCreate,
    project: Annotated[Project, Depends(require_member)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CommentRead:
    if body.api_id is None and body.example_id is None:
        raise AppError(ErrorCode.BAD_REQUEST, "评论必须挂在 api_id 或 example_id 上")
    c = Comment(
        project_id=project.id, api_id=body.api_id, example_id=body.example_id,
        user_id=user.id, body=body.body.strip(),
    )
    session.add(c)
    await session.commit()
    await session.refresh(c)
    return CommentRead(
        id=c.id, project_id=c.project_id, api_id=c.api_id, example_id=c.example_id,
        user_id=c.user_id, username=user.username, body=c.body, created_at=c.created_at,
    )


@router.delete("/comments/{comment_id}", status_code=204, response_model=None)
async def delete_comment(
    comment_id: int,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    c = (await session.execute(select(Comment).where(Comment.id == comment_id))).scalar_one_or_none()
    if c is None:
        raise AppError(ErrorCode.NOT_FOUND, "评论不存在")
    project = (await session.execute(select(Project).where(Project.id == c.project_id))).scalar_one()
    if not user.is_admin and project.owner_id != user.id and c.user_id != user.id:
        raise AppError(ErrorCode.FORBIDDEN, "只能删除自己的评论")
    await session.delete(c)
    await session.commit()
