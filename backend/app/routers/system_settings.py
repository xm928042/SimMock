"""系统设置：全局配置项管理（仅系统管理员）。

- GET /system-settings         全部注册项 + 库值/生效值/来源
- PUT /system-settings/{key}   更新单项（body: {"value": "true"}，bool 也接受 true）
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_admin
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.models.user import User
from app.services.system_settings import (
    SETTING_DEFS,
    get_effective_settings,
    get_stored_value,
    set_setting,
)

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_admin)]


class SystemSettingUpdate(BaseModel):
    value: str | bool | int | float


@router.get("/system-settings")
async def list_settings(session: SessionDep, _: AdminDep):
    return {"settings": await get_effective_settings(session)}


@router.put("/system-settings/{key}")
async def update_setting(key: str, payload: SystemSettingUpdate, session: SessionDep, admin: AdminDep):
    if key not in SETTING_DEFS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"未知的配置项：{key}",
            key="errors.setting.unknownKey",
            params={"p1": str(key)},
        )
    if payload.value is True:
        raw = "true"
    elif payload.value is False:
        raw = "false"
    elif isinstance(payload.value, float) and payload.value.is_integer():
        raw = str(int(payload.value))
    else:
        raw = str(payload.value)
    try:
        old_value = await get_stored_value(session, key)
    except Exception:
        old_value = None
    try:
        item = await set_setting(session, key, raw, admin.id)
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    # 安全类配置变更记审计（best-effort：审计写库失败不挡主流程，参照 REQ-038）
    try:
        from app.services.audit_writer import write_audit

        await write_audit(
            session,
            project_id=None,
            user=admin,
            action="update",
            resource_type="system_setting",
            resource_id=None,
            resource_name=key,
            snapshot_before={"value": old_value},
            snapshot_after={"value": item["value"]},
        )
        await session.commit()
    except Exception:
        await session.rollback()
    return item
