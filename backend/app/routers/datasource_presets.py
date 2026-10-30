"""系统级数据源预设管理（仅系统管理员写，登录可读）。

与 AI 供应商预设对称：纯模板不存密码，项目实例化时填写密码。

授权（Q1 显式授权）：GET/POST /datasource-presets/{id}/grants、
DELETE .../grants/{project_id}、GET /projects/{id}/granted-datasource-presets。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_admin, require_member
from app.errors import (
    AppError,
    ErrorCode,
    app_error_from_value_error,
)
from app.models.datasource_preset import DataSourcePreset
from app.models.project import Project
from app.models.user import User
from app.services.step_runner import normalize_db_type, test_connection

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
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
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
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"数据源预设 {preset_id} 不存在",
            key="errors.datasourcePreset.notFound",
            params={"p1": str(preset_id)},
        )
    data = payload.model_dump(exclude_unset=True)
    if "db_type" in data and data["db_type"] is not None:
        try:
            data["db_type"] = normalize_db_type(data["db_type"])
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    for k, v in data.items():
        setattr(p, k, v)
    if any(k in data for k in ("db_type", "host", "port", "database_name", "username")):
        # 联通标记保鲜：连接参数变更后旧测试结论失效，个人授权门重新关闭，
        # 直到再次测通（执行链不受影响——执行期只看授权有效性）。
        p.last_test_ok = False
        p.last_test_at = None
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.delete("/datasource-presets/{preset_id}", status_code=204)
async def delete_preset(session: SessionDep, _: AdminDep, preset_id: int):
    p = (await session.execute(
        select(DataSourcePreset).where(DataSourcePreset.id == preset_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"数据源预设 {preset_id} 不存在",
            key="errors.datasourcePreset.notFound",
            params={"p1": str(preset_id)},
        )
    # 删预设时生成快照：引用行先冻结预设现行参数并脱离跟随，再删预设；
    # 各行成为独立自建源（不断服务）。
    #
    # preset_id 必须**显式**置空：模型上是 ON DELETE SET NULL，但生产库
    # （mockapi_schema.sql 零外键）没有 DB 兜底 —— 只 freeze 不置空的话，
    # 行里会留一个指向已删预设的 preset_id（resolve_datasource 会去查预设、
    # 查不到再回落，等于每次取连接都白跑一趟 + 语义上"跟随一个不存在的预设"）。
    from app.models.data_source import DataSource
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.models.preset_grant import DataSourcePresetGrant

    linked = (await session.execute(
        select(DataSource).where(DataSource.preset_id == preset_id)
    )).scalars().all()
    for row in linked:
        _freeze_row_to_preset(row, p)
        row.preset_id = None
    # 授权行（项目授权 + 个人授权）对 preset_id 是 ON DELETE CASCADE：
    # 生产库零外键，同样要显式删，否则删预设后授权表里留着指向不存在预设的行。
    await session.execute(
        delete(DataSourcePresetGrant).where(
            DataSourcePresetGrant.preset_id == preset_id
        )
    )
    await session.execute(
        delete(DataSourceUserGrant).where(
            DataSourceUserGrant.preset_id == preset_id
        )
    )
    await session.delete(p)
    await session.commit()


# ---- 预设联通测试（个人授权门的前提；与项目侧 test 共用 test_connection） ----


class DSPresetTestPayload(BaseModel):
    password: str = Field("", max_length=500)


@router.post("/datasource-presets/{preset_id}/test")
async def test_preset(session: SessionDep, _: AdminDep, preset_id: int,
                      payload: DSPresetTestPayload) -> dict[str, Any]:
    """预设联通测试（仅管理员）：用预设连接参数 + 本次传入密码真实探一次活。

    探测语句按 db_type 分派（SQL 系三类用 SELECT 1，redis 用只读白名单内的
    EXISTS——见 step_runner.test_connection），别按"统一跑 SELECT 1"理解。

    成功置 last_test_ok=True/last_test_at=now；失败置 False+now
    （fail-closed：未测通的预设不可用于个人授权）。"""
    from app.models.data_source import DataSource
    from app.services.secret_box import encrypt_secret

    p = await _get_preset(session, preset_id)
    probe = DataSource(
        project_id=0,
        name=p.name,
        db_type=p.db_type,
        host=p.host,
        port=p.port,
        database_name=p.database_name,
        username=p.username,
        password_enc=encrypt_secret(payload.password or ""),
        description=None,
    )
    result = await test_connection(probe)
    p.last_test_ok = bool(result["ok"])
    p.last_test_at = datetime.now(timezone.utc)
    await session.commit()
    return result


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
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"数据源预设 {preset_id} 不存在",
            key="errors.datasourcePreset.notFound",
            params={"p1": str(preset_id)},
        )
    return p


def _freeze_row_to_preset(row, p) -> None:
    """快照冻结（第 1 轮修复三/四）：把预设现行连接五件套拷贝进行，再脱离跟随。

    调用方：项目 revoke、删预设。冻结后行内参数即预设现行值（活读已证明行内存照
    可 stale，不拷贝则快照沿用旧值）；密码仍本行独存（预设永不存密码）。
    """
    row.db_type = p.db_type
    row.host = p.host
    row.port = p.port
    row.database_name = p.database_name
    row.username = p.username
    row.follow_preset = False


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
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"项目 {pid} 不存在",
                key="errors.project.notFound",
                params={"p1": str(pid)},
            )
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
    """取消项目授权：删行；跟随行转快照（冻结预设现行参数，不断服务）；返回受影响行数。

    个人 revoke（DELETE user-grants/{grant_id}）只删授权行，不碰 DataSource 行。
    记审计。"""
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
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该授权不存在",
            key="errors.grant.notFound",
        )
    follow_rows = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == project_id,
            DataSource.preset_id == preset_id,
            DataSource.follow_preset.is_(True),
        )
    )).scalars().all()
    for row in follow_rows:
        _freeze_row_to_preset(row, p)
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


# ---- 个人授权（与 AI 侧 user-grants 对称；普通成员需持行才可用被授预设源） ----


class DSUserGrantRead(BaseModel):
    id: int
    preset_id: int
    project_id: int
    project_name: str = ""
    user_id: int
    username: str = ""


class DSUserGrantBatch(BaseModel):
    project_id: int
    user_ids: list[int] = Field(..., min_length=1, max_length=100)


def _ds_user_grant_read(g: Any, project_name: str = "",
                        username: str = "") -> DSUserGrantRead:
    return DSUserGrantRead(
        id=g.id, preset_id=g.preset_id, project_id=g.project_id,
        project_name=project_name or "", user_id=g.user_id,
        username=username or "",
    )


@router.get("/datasource-presets/{preset_id}/user-grants",
            response_model=list[DSUserGrantRead])
async def list_ds_user_grants(session: SessionDep, _: AdminDep,
                              preset_id: int, project_id: int | None = None):
    """个人授权列表（仅管理员；可按 project_id 过滤）。"""
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.models.project import Project as _Project
    from app.models.user import User as _User

    await _get_preset(session, preset_id)
    stmt = (
        select(DataSourceUserGrant, _Project.name, _User.username)
        .outerjoin(_Project, _Project.id == DataSourceUserGrant.project_id)
        .outerjoin(_User, _User.id == DataSourceUserGrant.user_id)
        .where(DataSourceUserGrant.preset_id == preset_id)
        .order_by(DataSourceUserGrant.id)
    )
    if project_id is not None:
        stmt = stmt.where(DataSourceUserGrant.project_id == project_id)
    rows = (await session.execute(stmt)).all()
    return [_ds_user_grant_read(g, pname or "", uname or "")
            for g, pname, uname in rows]


@router.post("/datasource-presets/{preset_id}/user-grants",
             response_model=list[DSUserGrantRead], status_code=201)
async def grant_ds_users(session: SessionDep, admin: AdminDep,
                         preset_id: int, payload: DSUserGrantBatch):
    """批量授权个人：user_ids 去重后逐个建行（已存在跳过）；记审计。

    门控：预设须已通过联通测试（last_test_ok），否则 400。
    并发撞唯一约束转幂等读已存在行，不走 500（与 AI 侧同口径）。"""
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.models.project import Project as _Project
    from app.models.user import User as _User
    from app.services.audit_writer import write_audit

    p = await _get_preset(session, preset_id)
    if not p.last_test_ok:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"预设「{p.name}」尚未通过联通测试，通过后再授权个人",
            key="errors.datasourcePreset.notTested",
            params={"p1": str(p.name)},
        )
    proj = (await session.execute(
        select(_Project).where(_Project.id == payload.project_id)
    )).scalar_one_or_none()
    if proj is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"项目 {payload.project_id} 不存在",
            key="errors.project.notFound",
            params={"p1": str(payload.project_id)},
        )
    out: list[DSUserGrantRead] = []
    for uid in dict.fromkeys(payload.user_ids):
        u = (await session.execute(
            select(_User).where(_User.id == uid)
        )).scalar_one_or_none()
        if u is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"用户 {uid} 不存在",
                key="errors.user.notFound",
                params={"p1": str(uid)},
            )
        g = (await session.execute(
            select(DataSourceUserGrant).where(
                DataSourceUserGrant.preset_id == preset_id,
                DataSourceUserGrant.project_id == payload.project_id,
                DataSourceUserGrant.user_id == uid,
            )
        )).scalar_one_or_none()
        if g is None:
            candidate = DataSourceUserGrant(
                preset_id=preset_id, project_id=payload.project_id,
                user_id=uid,
            )
            try:
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                    await write_audit(
                        session, project_id=payload.project_id, user=admin,
                        action="create",
                        resource_type="ds_user_grant",
                        resource_id=candidate.id,
                        resource_name=f"授权用户「{u.username}」使用数据源预设「{p.name}」",
                        snapshot_before=None,
                        snapshot_after={"preset_id": preset_id,
                                        "user_id": uid},
                    )
            except IntegrityError:
                g = (await session.execute(
                    select(DataSourceUserGrant).where(
                        DataSourceUserGrant.preset_id == preset_id,
                        DataSourceUserGrant.project_id == payload.project_id,
                        DataSourceUserGrant.user_id == uid,
                    )
                )).scalar_one_or_none()
                if g is None:
                    raise AppError(
                        ErrorCode.CONFLICT,
                        "授权写入冲突，请刷新后重试",
                        key="errors.grant.writeConflict",
                    )
            else:
                g = candidate
        out.append(_ds_user_grant_read(g, proj.name, u.username))
    await session.commit()
    return out


@router.delete("/datasource-presets/{preset_id}/user-grants/{grant_id}")
async def revoke_ds_user_grant(session: SessionDep, admin: AdminDep,
                               preset_id: int, grant_id: int) -> dict[str, Any]:
    """取消单条个人授权：只删授权行，不碰 DataSource 行（快照只在项目 revoke /
    删预设时产生）。记审计。"""
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.services.audit_writer import write_audit

    p = await _get_preset(session, preset_id)
    g = (await session.execute(
        select(DataSourceUserGrant).where(
            DataSourceUserGrant.id == grant_id,
            DataSourceUserGrant.preset_id == preset_id,
        )
    )).scalar_one_or_none()
    if g is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该个人授权不存在",
            key="errors.grant.personalGrantMissing",
        )
    pid, uid = g.project_id, g.user_id
    await session.delete(g)
    await write_audit(
        session, project_id=pid, user=admin, action="delete",
        resource_type="ds_user_grant", resource_id=None,
        resource_name=f"取消用户 {uid} 使用数据源预设「{p.name}」的授权",
        snapshot_before={"preset_id": preset_id, "user_id": uid},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True}
