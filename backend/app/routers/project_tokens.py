"""项目级 API Token 管理。

列表 / 创建 / 吊销：owner、项目管理员或平台管理员（require_project_admin）。
raw 明文只在创建响应里出现一次；库里只存 sha256。
scopes：read（导出）/ write（导入，含读）。
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_project_admin
from app.errors import AppError, ErrorCode
from app.models.project import Project
from app.models.project_token import ProjectApiToken

router = APIRouter()

TOKEN_PREFIX = "smp_"


class TokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: Literal["read", "write"] = "read"
    expires_days: int | None = Field(default=None, ge=1, le=3650)


class TokenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    scopes: str
    expires_at: datetime | None
    revoked: bool
    created_at: datetime


class TokenCreated(TokenRead):
    raw: str = Field(description="明文 token，仅此一次返回，请立即保存")


def _actor(project: Project) -> str:
    return f"token-of-project-{project.id}"


@router.get(
    "/projects/{project_id}/tokens",
    response_model=list[TokenRead],
)
async def list_tokens(
    project: Annotated[Project, Depends(require_project_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[TokenRead]:
    rows = (
        (await session.execute(
            select(ProjectApiToken)
            .where(ProjectApiToken.project_id == project.id)
            .order_by(ProjectApiToken.id.desc())
        ))
        .scalars()
        .all()
    )
    return [TokenRead.model_validate(r) for r in rows]


@router.post(
    "/projects/{project_id}/tokens",
    response_model=TokenCreated,
)
async def create_token(
    body: TokenCreate,
    project: Annotated[Project, Depends(require_project_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenCreated:
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    expires_at = None
    if body.expires_days:
        expires_at = datetime.now(timezone.utc) + timedelta(days=body.expires_days)
    tok = ProjectApiToken(
        project_id=project.id,
        name=body.name,
        token_hash=digest,
        scopes="read,write" if body.scopes == "write" else "read",
        expires_at=expires_at,
    )
    session.add(tok)
    await session.commit()
    await session.refresh(tok)
    return TokenCreated(
        **TokenRead.model_validate(tok).model_dump(mode="json"), raw=raw
    )


@router.delete(
    "/projects/{project_id}/tokens/{token_id}",
    status_code=204,
    response_model=None,
)
async def revoke_token(
    project: Annotated[Project, Depends(require_project_admin)],
    token_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """吊销。"""
    tok = (
        await session.execute(
            select(ProjectApiToken).where(
                ProjectApiToken.id == token_id,
                ProjectApiToken.project_id == project.id,
            )
        )
    ).scalar_one_or_none()
    if tok is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"Token {token_id} 不存在",
            key="errors.token.notFound",
            params={"p1": str(token_id)},
        )
    tok.revoked = True
    await session.commit()
