"""项目 Webhook 管理（WP10）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import assert_member_strict, get_current_user, require_member
from app.errors import AppError, ErrorCode
from app.models.project import Project
from app.models.user import User
from app.models.webhook import Webhook
from app.services.secret_box import encrypt_secret
from app.services.webhooks import EVENTS, validate_url

router = APIRouter()


class WebhookCreate(BaseModel):
    url: str = Field(..., max_length=1000)
    secret: str | None = Field(None, max_length=200)
    events: list[str] = Field(default_factory=lambda: ["example.updated"])
    is_enabled: bool = True


class WebhookUpdate(BaseModel):
    url: str | None = Field(None, max_length=1000)
    secret: str | None = Field(None, max_length=200)
    events: list[str] | None = None
    is_enabled: bool | None = None


class WebhookRead(BaseModel):
    id: int
    url: str
    events: list[str]
    is_enabled: bool
    has_secret: bool
    created_at: datetime


def _check(body: WebhookCreate | WebhookUpdate) -> None:
    if body.url is not None and not validate_url(body.url):
        raise AppError(ErrorCode.BAD_REQUEST, "Webhook URL 必须是公网 http(s) 地址")
    if body.events is not None:
        bad = [e for e in body.events if e not in EVENTS]
        if bad:
            raise AppError(ErrorCode.BAD_REQUEST, f"不支持的事件：{', '.join(bad)}")
        if not body.events:
            raise AppError(ErrorCode.BAD_REQUEST, "至少订阅一个事件")


def _read(w: Webhook) -> WebhookRead:
    return WebhookRead(
        id=w.id, url=w.url, events=list(w.events or []), is_enabled=w.is_enabled,
        has_secret=bool(w.secret_enc), created_at=w.created_at,
    )


@router.get("/projects/{project_id}/webhooks", response_model=list[WebhookRead])
async def list_webhooks(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[WebhookRead]:
    rows = (
        await session.execute(
            select(Webhook).where(Webhook.project_id == project.id).order_by(Webhook.id)
        )
    ).scalars().all()
    return [_read(w) for w in rows]


@router.post("/projects/{project_id}/webhooks", response_model=WebhookRead, status_code=201)
async def create_webhook(
    body: WebhookCreate,
    project: Annotated[Project, Depends(require_member)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WebhookRead:
    await assert_member_strict(session, project, user)
    _check(body)
    w = Webhook(
        project_id=project.id, url=body.url,
        secret_enc=encrypt_secret(body.secret) if body.secret else None,
        events=body.events, is_enabled=body.is_enabled,
    )
    session.add(w)
    await session.commit()
    await session.refresh(w)
    return _read(w)


@router.put("/projects/{project_id}/webhooks/{webhook_id}", response_model=WebhookRead)
async def update_webhook(
    webhook_id: int,
    body: WebhookUpdate,
    project: Annotated[Project, Depends(require_member)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WebhookRead:
    await assert_member_strict(session, project, user)
    _check(body)
    w = (
        await session.execute(
            select(Webhook).where(Webhook.id == webhook_id, Webhook.project_id == project.id)
        )
    ).scalar_one_or_none()
    if w is None:
        raise AppError(ErrorCode.NOT_FOUND, "Webhook 不存在")
    data = body.model_dump(exclude_unset=True)
    if "secret" in data:
        w.secret_enc = encrypt_secret(data.pop("secret")) if data["secret"] else None
    for k, v in data.items():
        setattr(w, k, v)
    await session.commit()
    await session.refresh(w)
    return _read(w)


@router.delete("/projects/{project_id}/webhooks/{webhook_id}", status_code=204, response_model=None)
async def delete_webhook(
    webhook_id: int,
    project: Annotated[Project, Depends(require_member)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await assert_member_strict(session, project, user)
    w = (
        await session.execute(
            select(Webhook).where(Webhook.id == webhook_id, Webhook.project_id == project.id)
        )
    ).scalar_one_or_none()
    if w is None:
        raise AppError(ErrorCode.NOT_FOUND, "Webhook 不存在")
    await session.delete(w)
    await session.commit()
