"""系统级数据源预设管理（仅系统管理员写，登录可读）。

起预设托管连接参数 + 加密密码（`password_enc`）：读接口只回
`has_password`，密文永不回显；授权项目时物化系统数据源行，运行时活读
预设连接字段与密码。

授权（Q1 显式授权）：GET/POST /datasource-presets/{id}/grants、
DELETE .../grants/{project_id}、GET /projects/{id}/granted-datasource-presets。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_admin
from app.errors import (
    AppError,
    ErrorCode,
    app_error_from_value_error,
)
from app.models.datasource_preset import DataSourcePreset
from app.models.project import Project
from app.models.user import User
from app.schemas.credentials import PasswordCipherFields
from app.services.datasource_lifecycle import (
    ensure_system_datasource,
    purge_preset_grants,
    purge_system_datasources,
    sync_preset_system_rows,
)
from app.services.step_runner import normalize_db_type, test_connection

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_admin)]
UserDep = Annotated[User, Depends(get_current_user)]

DbType = Literal["mysql", "postgres", "sqlite", "redis"]


class DSPresetPayload(PasswordCipherFields):
    name: str = Field(..., min_length=1, max_length=100)
    db_type: DbType = "mysql"
    host: str = Field("127.0.0.1", max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str = Field("", max_length=100)
    username: str = Field("", max_length=100)
    password: str = Field("", max_length=500)
    is_enabled: bool = True
    sort_order: int = 0
    remark: str | None = Field(None, max_length=500)


class DSPresetUpdate(PasswordCipherFields):
    name: str | None = Field(None, min_length=1, max_length=100)
    db_type: DbType | None = None
    host: str | None = Field(None, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str | None = Field(None, max_length=100)
    username: str | None = Field(None, max_length=100)
    # 非空=轮换；空串/缺省=保持；clear_password=True 且 password 非空 → 400
    password: str | None = Field(None, max_length=500)
    clear_password: bool = False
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
    has_password: bool = False
    last_test_ok: bool = False
    last_test_at: datetime | None = None


def _read(p: DataSourcePreset) -> DSPresetRead:
    return DSPresetRead(
        id=p.id, name=p.name, db_type=p.db_type, host=p.host, port=p.port,
        database_name=p.database_name, username=p.username,
        is_enabled=p.is_enabled, sort_order=p.sort_order or 0, remark=p.remark,
        has_password=bool(p.password_enc),
        last_test_ok=bool(p.last_test_ok),
        last_test_at=p.last_test_at,
    )


def _audit_snapshot(p: DataSourcePreset) -> dict[str, Any]:
    """快照：只含连接字段与密码存在性，绝不包含明文/密文。"""
    return {
        "name": p.name, "db_type": p.db_type, "host": p.host, "port": p.port,
        "database_name": p.database_name, "username": p.username,
        "is_enabled": bool(p.is_enabled), "sort_order": p.sort_order or 0,
        "remark": p.remark, "has_password": bool(p.password_enc),
    }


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
async def create_preset(session: SessionDep, admin: AdminDep, payload: DSPresetPayload):
    from app.services.audit_writer import write_audit
    from app.services.secret_box import encrypt_secret

    try:
        db_type = normalize_db_type(payload.db_type)
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    password = payload.password or ""
    p = DataSourcePreset(
        name=payload.name, db_type=db_type, host=payload.host.strip() or "127.0.0.1",
        port=payload.port, database_name=payload.database_name,
        username=payload.username, is_enabled=payload.is_enabled,
        sort_order=payload.sort_order, remark=payload.remark,
        password_enc=(
            None if db_type == "sqlite" or not password
            else encrypt_secret(password)
        ),
    )
    session.add(p)
    await session.flush()
    await write_audit(
        session, project_id=None, user=admin, action="create",
        resource_type="ds_preset", resource_id=p.id, resource_name=p.name,
        snapshot_before=None, snapshot_after=_audit_snapshot(p),
    )
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.put("/datasource-presets/{preset_id}", response_model=DSPresetRead)
async def update_preset(session: SessionDep, admin: AdminDep,
                        preset_id: int, payload: DSPresetUpdate):
    from app.services.audit_writer import write_audit
    from app.services.secret_box import encrypt_secret

    p = await _get_preset_locked(session, preset_id)
    before = _audit_snapshot(p)
    data = payload.model_dump(exclude_unset=True)
    # cipher 字段只用于传输解密，不落 ORM（属性不存在，也不该被 setattr）
    data.pop("password_cipher", None)
    data.pop("key_id", None)
    clear_password = bool(data.pop("clear_password", False))
    password = data.pop("password", None)
    if clear_password and password:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能同时清除密码与设置新密码",
            key="errors.datasourcePreset.passwordConflict",
        )
    if "db_type" in data and data["db_type"] is not None:
        try:
            data["db_type"] = normalize_db_type(data["db_type"])
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    for k, v in data.items():
        setattr(p, k, v)

    password_changed = False
    if password:
        # 非空轮换；sqlite 不存密码（与项目侧同口径）
        p.password_enc = None if p.db_type == "sqlite" else encrypt_secret(password)
        password_changed = True
    elif clear_password:
        p.password_enc = None
        password_changed = True
    elif p.db_type == "sqlite" and p.password_enc is not None:
        p.password_enc = None
        password_changed = True

    connection_changed = any(
        k in data for k in ("db_type", "host", "port", "database_name", "username")
    )
    if connection_changed or password_changed:
        # 联通标记保鲜：连接参数或密码变更后旧测试结论失效，个人授权门重新
        # 关闭，直到再次测通（执行链不受影响——执行期只看授权有效性）。
        p.last_test_ok = False
        p.last_test_at = None
    # 系统行同步（设计 6.6）：连接字段/名称/描述一律覆盖，不复制密码。
    await sync_preset_system_rows(session, p)
    if data.get("is_enabled") is True:
        # 重新启用：对启用中的项目授权自愈缺失的系统行。
        from app.models.preset_grant import DataSourcePresetGrant

        grants = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == preset_id,
                DataSourcePresetGrant.is_enabled.is_(True),
            )
        )).scalars().all()
        for g in grants:
            await ensure_system_datasource(session, p, g.project_id)
    await write_audit(
        session, project_id=None, user=admin, action="update",
        resource_type="ds_preset", resource_id=p.id, resource_name=p.name,
        snapshot_before=before, snapshot_after=_audit_snapshot(p),
    )
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.delete("/datasource-presets/{preset_id}")
async def delete_preset(session: SessionDep, admin: AdminDep,
                        preset_id: int) -> dict[str, Any]:
    """删除预设（选项 A）：系统行直接删除，引用清理后不留快照。

        返回 200 计数对象；项目自建行不受影响。每个受影响项目一条 +
        一条系统级汇总（快照只含计数，不含密码）。
    """
    from app.models.data_source import DataSource
    from app.models.preset_grant import DataSourcePresetGrant
    from app.services.audit_writer import write_audit

    p = await _get_preset_locked(session, preset_id)
    affected_projects = set((await session.execute(
        select(DataSource.project_id).where(DataSource.preset_id == preset_id)
    )).scalars().all())
    affected_projects |= set((await session.execute(
        select(DataSourcePresetGrant.project_id).where(
            DataSourcePresetGrant.preset_id == preset_id)
    )).scalars().all())

    stats = await purge_system_datasources(session, preset_id=preset_id)
    removed_grants, removed_user_grants = await purge_preset_grants(
        session, preset_id)
    name = p.name
    await session.delete(p)
    counts = {
        "removed_rows": stats.removed_rows,
        "cleared_operations": stats.cleared_operations,
        "cleared_project_defaults": stats.cleared_project_defaults,
        "removed_grants": removed_grants,
        "removed_user_grants": removed_user_grants,
    }
    for pid in sorted(affected_projects):
        await write_audit(
            session, project_id=pid, user=admin, action="delete",
            resource_type="ds_preset", resource_id=preset_id,
            resource_name=f"删除数据源预设「{name}」",
            snapshot_before={"preset_id": preset_id, "name": name, **counts},
            snapshot_after=None,
        )
    await write_audit(
        session, project_id=None, user=admin, action="delete",
        resource_type="ds_preset", resource_id=preset_id,
        resource_name=f"删除数据源预设「{name}」",
        snapshot_before={"preset_id": preset_id, "name": name, **counts},
        snapshot_after=None,
    )
    await session.commit()
    return counts


# ---- 预设联通测试（个人授权门的前提；与项目侧 test 共用 test_connection） ----


class DSPresetTestPayload(PasswordCipherFields):
    password: str = Field("", max_length=500)


@router.post("/datasource-presets/{preset_id}/test")
async def test_preset(session: SessionDep, _: AdminDep, preset_id: int,
                      payload: DSPresetTestPayload) -> dict[str, Any]:
    """预设联通测试（仅管理员）：用预设连接参数真实探一次活。

    密码优先级：本次临时传入 → 预设托管密文 → 空串（sqlite 无密码）。
    临时密码只用于本次探测，绝不写回预设。

    探测语句按 db_type 分派（SQL 系三类用 SELECT 1，redis 用只读白名单内的
    EXISTS——见 step_runner.test_connection），别按"统一跑 SELECT 1"理解。

    成功置 last_test_ok=True/last_test_at=now；失败置 False+now
    （fail-closed：未测通的预设不可用于个人授权）。"""
    from app.models.data_source import DataSource
    from app.services.secret_box import decrypt_secret, encrypt_secret

    p = await _get_preset(session, preset_id)
    if payload.password:
        password = payload.password
    elif p.db_type == "sqlite" or not p.password_enc:
        password = ""
    else:
        password = decrypt_secret(p.password_enc)
    probe = DataSource(
        project_id=0,
        name=p.name,
        db_type=p.db_type,
        host=p.host,
        port=p.port,
        database_name=p.database_name,
        username=p.username,
        password_enc=encrypt_secret(password),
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


async def _get_preset_locked(session: AsyncSession,
                             preset_id: int) -> DataSourcePreset:
    """锁预设行（授权/撤销/删除/编辑的并发口径，设计 6.10）。"""
    p = (await session.execute(
        select(DataSourcePreset)
        .where(DataSourcePreset.id == preset_id)
        .with_for_update()
    )).scalar_one_or_none()
    if p is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"数据源预设 {preset_id} 不存在",
            key="errors.datasourcePreset.notFound",
            params={"p1": str(preset_id)},
        )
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
    """批量授权：锁预设、创建/重启用 grant 并物化系统数据源行；记。"""
    from app.models.preset_grant import DataSourcePresetGrant
    from app.services.audit_writer import write_audit

    p = await _get_preset_locked(session, preset_id)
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
        created = False
        if g is None:
            g = DataSourcePresetGrant(
                preset_id=preset_id, project_id=pid,
                is_enabled=True, granted_by=admin.id,
            )
            session.add(g)
            await session.flush()
            created = True
        elif not g.is_enabled:
            g.is_enabled = True
            created = True
        ds = await ensure_system_datasource(session, p, pid)
        if created:
            await write_audit(
                session, project_id=pid, user=admin, action="create",
                resource_type="ds_grant", resource_id=g.id,
                resource_name=f"授权数据源预设「{p.name}」",
                snapshot_before=None,
                snapshot_after={"preset_id": preset_id, "is_enabled": True,
                                "datasource_id": ds.id},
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
    """取消项目授权（选项 A）：删除系统行并清理操作/默认/个人授权引用。

        项目自建行与其它项目的系统行不受影响；个人 revoke 只删授权行。
        记。
    """
    from app.models.preset_grant import DataSourcePresetGrant
    from app.services.audit_writer import write_audit

    p = await _get_preset_locked(session, preset_id)
    g = (await session.execute(
        select(DataSourcePresetGrant).where(
            DataSourcePresetGrant.preset_id == preset_id,
            DataSourcePresetGrant.project_id == project_id,
        ).with_for_update()
    )).scalar_one_or_none()
    if g is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该授权不存在",
            key="errors.grant.notFound",
        )
    stats = await purge_system_datasources(
        session, preset_id=preset_id, project_id=project_id)
    await session.delete(g)
    await write_audit(
        session, project_id=project_id, user=admin, action="delete",
        resource_type="ds_grant", resource_id=None,
        resource_name=(
            f"取消授权数据源预设「{p.name}」（删除 {stats.removed_rows} 行、"
            f"解绑 {stats.cleared_operations} 个操作）"
        ),
        snapshot_before={"preset_id": preset_id},
        snapshot_after=None,
    )
    await session.commit()
    return {
        "revoked": True,
        "removed_rows": stats.removed_rows,
        "cleared_operations": stats.cleared_operations,
        "cleared_project_default": stats.cleared_project_defaults > 0,
        "removed_user_grants": stats.removed_user_grants,
    }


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
    """批量授权个人：user_ids 去重后逐个建行（已存在跳过）；记。

        门控：预设须已通过联通测试（last_test_ok），否则 400。
        并发撞唯一约束转幂等读已存在行，不走 500（与 AI 侧同口径）。
    """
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
        删预设时产生）。记。
    """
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
