"""系统数据源生命周期（零外键库的唯一清理入口）。

`preset_id` 是唯一来源判据：非空=系统数据源（连接参数与密码由预设托管），
空=项目自建。生产库 `simmock_schema.sql` 零外键，所有
`bank_operations.datasource_id` / `projects.default_datasource_id` /
个人授权的显式清理只在这里写一次，router 不复制 SQL。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project
from app.services.secret_box import encrypt_secret


@dataclass
class PurgeStats:
    removed_rows: int = 0
    cleared_operations: int = 0
    cleared_project_defaults: int = 0
    removed_user_grants: int = 0


def _sync_row(row: DataSource, preset: DataSourcePreset) -> None:
    row.name = preset.name
    row.db_type = preset.db_type
    row.host = preset.host
    row.port = preset.port
    row.database_name = preset.database_name
    row.username = preset.username
    row.description = preset.remark


async def ensure_system_datasource(
    session: AsyncSession, preset: DataSourcePreset, project_id: int,
) -> DataSource:
    """保证 (project_id, preset_id) 恰有一条系统行；返回该行。

    无行则建（占位空密码密文）；有行取 id 最小者同步连接字段/名称/描述，
    不动 is_enabled 与 password_enc。多行只记保留最小者，不隐式删资产
    （迁移已清理）。
    """
    rows = list((await session.execute(
        select(DataSource)
        .where(
            DataSource.project_id == project_id,
            DataSource.preset_id == preset.id,
        )
        .order_by(DataSource.id)
    )).scalars().all())
    if rows:
        row = rows[0]
        _sync_row(row, preset)
        return row

    row = DataSource(
        project_id=project_id,
        name=preset.name,
        db_type=preset.db_type,
        host=preset.host,
        port=preset.port,
        database_name=preset.database_name,
        username=preset.username,
        password_enc=encrypt_secret(""),
        description=preset.remark,
        is_enabled=True,
        preset_id=preset.id,
    )
    session.add(row)
    await session.flush()
    return row


async def sync_preset_system_rows(
    session: AsyncSession, preset: DataSourcePreset,
) -> int:
    """预设编辑后把所有系统行的展示/连接字段覆盖为预设现行值（不复制密码）。"""
    result = await session.execute(
        update(DataSource)
        .where(DataSource.preset_id == preset.id)
        .values(
            name=preset.name,
            db_type=preset.db_type,
            host=preset.host,
            port=preset.port,
            database_name=preset.database_name,
            username=preset.username,
            description=preset.remark,
        )
    )
    return result.rowcount or 0


async def purge_system_datasources(
    session: AsyncSession, *, preset_id: int, project_id: int | None = None,
) -> PurgeStats:
    """删除系统行并显式清理引用（选项 A：不留快照）。

    project_id 给定时只处理该项目的系统行，并删除该项目的个人授权；
    未给定时处理该预设的全部系统行（删预设路径）。
    """
    stmt = select(DataSource.id).where(DataSource.preset_id == preset_id)
    if project_id is not None:
        stmt = stmt.where(DataSource.project_id == project_id)
    ids = list((await session.execute(stmt)).scalars().all())
    # 个人授权先删：它挂在 (preset, project) 上而不是系统行 id 上。
    # 系统行缺失（迁移异常/外部删除）时也必须清掉，否则重新授权会让
    # 旧个人授权「复活」成编辑权。
    removed_user_grants = 0
    if project_id is not None:
        ug = await session.execute(
            delete(DataSourceUserGrant).where(
                DataSourceUserGrant.preset_id == preset_id,
                DataSourceUserGrant.project_id == project_id,
            )
        )
        removed_user_grants = ug.rowcount or 0
    if not ids:
        return PurgeStats(removed_user_grants=removed_user_grants)

    ops = await session.execute(
        update(BankOperation)
        .where(BankOperation.datasource_id.in_(ids))
        .values(datasource_id=None)
    )
    defaults = await session.execute(
        update(Project)
        .where(Project.default_datasource_id.in_(ids))
        .values(default_datasource_id=None)
    )

    await session.execute(delete(DataSource).where(DataSource.id.in_(ids)))
    return PurgeStats(
        removed_rows=len(ids),
        cleared_operations=ops.rowcount or 0,
        cleared_project_defaults=defaults.rowcount or 0,
        removed_user_grants=removed_user_grants,
    )


async def purge_preset_grants(
    session: AsyncSession, preset_id: int,
) -> tuple[int, int]:
    """删除预设的全部项目授权与个人授权，返回 (grants, user_grants) 计数。"""
    grants = await session.execute(
        delete(DataSourcePresetGrant).where(
            DataSourcePresetGrant.preset_id == preset_id
        )
    )
    user_grants = await session.execute(
        delete(DataSourceUserGrant).where(
            DataSourceUserGrant.preset_id == preset_id
        )
    )
    return grants.rowcount or 0, user_grants.rowcount or 0
