"""系统级数据源预设管理（仅系统管理员写，登录可读）。

与 AI 供应商预设对称：纯模板不存密码，项目实例化时填写密码。

授权（Q1 显式授权）：GET/POST /datasource-presets/{id}/grants、
DELETE .../grants/{project_id}、GET /projects/{id}/granted-datasource-presets。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_admin, require_member
from app.errors import AppError, ErrorCode
from app.models.datasource_preset import DataSourcePreset
from app.models.project import Project
from app.models.user import User
from app.services.step_runner import normalize_db_type

from typing import Any

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_admin)]
UserDep = Annotated[User, Depends(get_current_user)]

DbType = Literal["mysql", "postgres", "sqlite", "redis"]


class DSPresetPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    db_type: DbType = "mysql"
    host: str = Field("127.0.0.1", max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str = Field("", max_length=100)
    username: str = Field("", max_length=100)
    is_enabled: bool = True
    sort_order: int = 0
    remark: str | None = Field(None, max_length=500)


class DSPresetUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    db_type: DbType | None = None
    host: str | None = Field(None, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str | None = Field(None, max_length=100)
    username: str | None = Field(None, max_length=100)
    is_enabled: bool | None = None
    sort_order: int | None = None
    remark: str | None = Field(None, max_length=500)


class DSPresetRead(BaseModel):
    id: int
    name: str
    db_type: str
    host: str
    port: int | None = None
    database_name: str
    username: str
    is_enabled: bool
    sort_order: int
    remark: str | None = None


def _read(p: DataSourcePreset) -> DSPresetRead:
    return DSPresetRead(
        id=p.id, name=p.name, db_type=p.db_type, host=p.host, port=p.port,
        database_name=p.database_name, username=p.username,
        is_enabled=p.is_enabled, sort_order=p.sort_order or 0, remark=p.remark,
    )


@router.get("/datasource-presets", response_model=list[DSPresetRead])
async def list_presets(session: SessionDep, _: UserDep):
    """预设列表：无密码纯模板，登录可见（项目新建数据源时选用）；
    写操作仍仅管理员。"""
    rows = (await session.execute(
        select(DataSourcePreset).order_by(DataSourcePreset.sort_order,
                                          DataSourcePreset.id)
    )).scalars().all()
    return [_read(p) for p in rows]


@router.post("/datasource-presets", response_model=DSPresetRead, status_code=201)
async def create_preset(session: SessionDep, _: AdminDep, payload: DSPresetPayload):
    try:
        db_type = normalize_db_type(payload.db_type)
    except ValueError as e:
        raise AppError(ErrorCode.BAD_REQUEST, str(e))
    p = DataSourcePreset(
        name=payload.name, db_type=db_type, host=payload.host.strip() or "127.0.0.1",
        port=payload.port, database_name=payload.database_name,
        username=payload.username, is_enabled=payload.is_enabled,
        sort_order=payload.sort_order, remark=payload.remark,
    )
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.put("/datasource-presets/{preset_id}", response_model=DSPresetRead)
async def update_preset(session: SessionDep, _: AdminDep,
                        preset_id: int, payload: DSPresetUpdate):
    p = (await session.execute(
        select(DataSourcePreset).where(DataSourcePreset.id == preset_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"数据源预设 {preset_id} 不存在")
    data = payload.model_dump(exclude_unset=True)
    if "db_type" in data and data["db_type"] is not None:
        try:
            data["db_type"] = normalize_db_type(data["db_type"])
        except ValueError as e:
            raise AppError(ErrorCode.BAD_REQUEST, str(e))
    for k, v in data.items():
        setattr(p, k, v)
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.delete("/datasource-presets/{preset_id}", status_code=204)
async def delete_preset(session: SessionDep, _: AdminDep, preset_id: int):
    p = (await session.execute(
        select(DataSourcePreset).where(DataSourcePreset.id == preset_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"数据源预设 {preset_id} 不存在")
    await session.delete(p)
    await session.commit()


# ---- 授权（与 AI 侧对称；Q1 显式授权） ----


class DSGantRead(BaseModel):
    id: int
    preset_id: int
    project_id: int
    project_name: str = ""
    is_enabled: bool


class DSGantBatch(BaseModel):
    project_ids: list[int] = Field(..., min_length=1, max_length=100)


async def _get_preset(session: AsyncSession, preset_id: int) -> DataSourcePreset:
    p = (await session.execute(
        select(DataSourcePreset).where(DataSourcePreset.id == preset_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"数据源预设 {preset_id} 不存在")
    return p


@router.get("/datasource-presets/{preset_id}/grants",
            response_model=list[DSGantRead])
async def list_ds_grants(session: SessionDep, _: AdminDep, preset_id: int):
    """已授权项目列表（仅管理员）。"""
    from app.models.preset_grant import DataSourcePresetGrant

    await _get_preset(session, preset_id)
    rows = (await session.execute(
        select(DataSourcePresetGrant, Project.name)
        .outerjoin(Project, Project.id == DataSourcePresetGrant.project_id)
        .where(DataSourcePresetGrant.preset_id == preset_id)
        .order_by(DataSourcePresetGrant.id)
    )).all()
    return [
        DSGantRead(
            id=g.id, preset_id=g.preset_id, project_id=g.project_id,
            project_name=name or "", is_enabled=g.is_enabled,
        )
        for g, name in rows
    ]


@router.post("/datasource-presets/{preset_id}/grants",
             response_model=list[DSGantRead], status_code=201)
async def grant_ds_preset(session: SessionDep, admin: AdminDep,
                          preset_id: int, payload: DSGantBatch):
    """批量授权：已存在跳过；记审计（ds_grant）。"""
    from app.models.preset_grant import DataSourcePresetGrant
    from app.services.audit_writer import write_audit

    p = await _get_preset(session, preset_id)
    out: list[DSGantRead] = []
    for pid in dict.fromkeys(payload.project_ids):
        proj = (await session.execute(
            select(Project).where(Project.id == pid)
        )).scalar_one_or_none()
        if proj is None:
            raise AppError(ErrorCode.NOT_FOUND, f"项目 {pid} 不存在")
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == preset_id,
                DataSourcePresetGrant.project_id == pid,
            )
        )).scalar_one_or_none()
        if g is None:
            g = DataSourcePresetGrant(
                preset_id=preset_id, project_id=pid,
                is_enabled=True, granted_by=admin.id,
            )
            session.add(g)
            await session.flush()
            await write_audit(
                session, project_id=pid, user=admin, action="create",
                resource_type="ds_grant", resource_id=g.id,
                resource_name=f"授权数据源预设「{p.name}」",
                snapshot_before=None,
                snapshot_after={"preset_id": preset_id, "is_enabled": True},
            )
        out.append(DSGantRead(
            id=g.id, preset_id=g.preset_id, project_id=g.project_id,
            project_name=proj.name, is_enabled=g.is_enabled,
        ))
    await session.commit()
    return out


@router.delete("/datasource-presets/{preset_id}/grants/{project_id}")
async def revoke_ds_grant(session: SessionDep, admin: AdminDep,
                          preset_id: int, project_id: int) -> dict[str, Any]:
    """取消授权：删行；follow 行转快照；返回受影响行数。记审计。"""
    from app.models.data_source import DataSource
    from app.models.preset_grant import DataSourcePresetGrant
    from app.services.audit_writer import write_audit

    p = await _get_preset(session, preset_id)
    g = (await session.execute(
        select(DataSourcePresetGrant).where(
            DataSourcePresetGrant.preset_id == preset_id,
            DataSourcePresetGrant.project_id == project_id,
        )
    )).scalar_one_or_none()
    if g is None:
        raise AppError(ErrorCode.NOT_FOUND, "该授权不存在")
    follow_rows = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == project_id,
            DataSource.preset_id == preset_id,
            DataSource.follow_preset.is_(True),
        )
    )).scalars().all()
    for row in follow_rows:
        row.follow_preset = False
    await session.delete(g)
    await write_audit(
        session, project_id=project_id, user=admin, action="delete",
        resource_type="ds_grant", resource_id=None,
        resource_name=f"取消授权数据源预设「{p.name}」（{len(follow_rows)} 行转快照）",
        snapshot_before={"preset_id": preset_id},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True, "affected_follow_rows": len(follow_rows)}


@router.get("/projects/{project_id}/granted-datasource-presets")
async def list_granted_ds_presets(
    session: SessionDep,
    project: Annotated[Project, Depends(require_member)],
) -> list[dict[str, Any]]:
    """本项目被授数据源预设（启用且授权启用；新建数据源下拉用）。"""
    from app.models.preset_grant import DataSourcePresetGrant

    rows = (await session.execute(
        select(DataSourcePreset)
        .join(DataSourcePresetGrant,
              DataSourcePresetGrant.preset_id == DataSourcePreset.id)
        .where(
            DataSourcePresetGrant.project_id == project.id,
            DataSourcePresetGrant.is_enabled.is_(True),
            DataSourcePreset.is_enabled.is_(True),
        )
        .order_by(DataSourcePreset.sort_order, DataSourcePreset.id)
    )).scalars().all()
    return [_read(p).model_dump() for p in rows]
