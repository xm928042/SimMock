"""系统设置：全局配置项管理（仅系统管理员）。

- GET /system-settings         全部注册项 + 库值/生效值/来源
- PUT /system-settings/{key}   更新单项（body: {"value": "true"}，bool 也接受 true）
- GET /admin/storage-credentials    S3 凭据是否已配置（has_credentials，永不回显密文）
- PUT /admin/storage-credentials    写入/清空 S3 access/secret（Fernet 加密落库）
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_admin
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.services.secret_box import encrypt_secret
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


class StorageCredentialsUpdate(BaseModel):
    access_key: str
    secret_key: str


_STORAGE_CREDENTIAL_KEYS = ("storage_s3_access_key_enc", "storage_s3_secret_key_enc")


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
    # 安全类配置变更记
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


@router.get("/admin/storage-credentials")
async def get_storage_credentials(session: SessionDep, _: AdminDep):
    """S3 凭据是否已配置。只回 has_credentials，密文永不出接口。"""
    rows = (await session.execute(
        select(SystemSetting).where(SystemSetting.key.in_(_STORAGE_CREDENTIAL_KEYS))
    )).scalars().all()
    return {"has_credentials": len(rows) == 2}


@router.put("/admin/storage-credentials")
async def update_storage_credentials(
    payload: StorageCredentialsUpdate, session: SessionDep, admin: AdminDep
):
    """写入（加密）或清空（空串）S3 凭据。两项必须同时非空或同时为空。"""
    access = payload.access_key.strip()
    secret = payload.secret_key.strip()
    if bool(access) != bool(secret):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "Access Key 与 Secret Key 必须同时填写或同时清空",
            key="errors.setting.credentialsPairRequired",
        )
    try:
        if not access:
            await session.execute(
                delete(SystemSetting).where(SystemSetting.key.in_(_STORAGE_CREDENTIAL_KEYS))
            )
            await session.commit()
            return {"has_credentials": False}
        rows = (await session.execute(
            select(SystemSetting).where(SystemSetting.key.in_(_STORAGE_CREDENTIAL_KEYS))
        )).scalars().all()
        by_key = {row.key: row for row in rows}
        values = {
            "storage_s3_access_key_enc": encrypt_secret(access),
            "storage_s3_secret_key_enc": encrypt_secret(secret),
        }
        for key, value in values.items():
            row = by_key.get(key)
            if row is None:
                session.add(SystemSetting(key=key, value=value, updated_by=admin.id))
            else:
                row.value = value
                row.updated_by = admin.id
        await session.commit()
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    # 只记「变更发生」，不记任何密钥形态（明文/密文都不进日志）
    try:
        from app.services.audit_writer import write_audit

        await write_audit(
            session,
            project_id=None,
            user=admin,
            action="update",
            resource_type="system_setting",
            resource_id=None,
            resource_name="storage_s3_credentials",
            snapshot_before=None,
            snapshot_after={"changed": True},
        )
        await session.commit()
    except Exception:
        await session.rollback()
    return {"has_credentials": True}
