"""手动级联删除工具。

部署到无 REFERENCES 权限的共享 MySQL 时，DDL 不创建外键约束，
数据库不会自动 ON DELETE CASCADE。本模块在应用层补齐级联删除，
保证删项目 / 删用户时子表数据被正确清理，行为与有外键时一致。
"""

from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog  # noqa: F401  (0010 起审计不随项目删除；保留 import 供类型参考)
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember


async def cascade_delete_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """级联删除一组项目及其全部子表记录。

    删除顺序（子表在前，避免残留引用）：
    assets → api_examples → apis → directories → project_members → audit_logs → projects
    其中 assets 与 api_examples 两段彼此独立：无外键互引、谓词互不引用，
    最终行集与先后无关，此处顺序只是阅读一致性（父表排在被引用子表之后），
    不承载功能约束。若将来引入跨表校验（如删除前检查是否仍被引用），
    需重新评估该顺序。
    request_logs 不带外键、不级联，保留原行为（project_id 留空指向已删项目）。
    """
    if not project_ids:
        return

    api_ids = [
        aid
        for (aid,) in (
            await session.execute(
                select(Api.id).where(Api.project_id.in_(project_ids))
            )
        ).all()
    ]
    # 见 docstring：此顺序仅为阅读一致性，非功能约束
    await session.execute(
        delete(Asset).where(Asset.project_id.in_(project_ids))
    )
    if api_ids:
        await session.execute(
            delete(ApiExample).where(ApiExample.api_id.in_(api_ids))
        )
    await session.execute(delete(Api).where(Api.project_id.in_(project_ids)))
    await session.execute(
        delete(Directory).where(Directory.project_id.in_(project_ids))
    )
    await session.execute(
        delete(ProjectMember).where(ProjectMember.project_id.in_(project_ids))
    )
    # 审计日志不随项目删除（0010 迁移把 FK 改为 SET NULL）。这里再显式置空
    # project_id 一次：SQLite 连接未开外键时 DB 层 SET NULL 不生效，显式
    # update 保证两种方言行为一致——审计记录必须比被审计对象活得久。
    await session.execute(
        update(AuditLog)
        .where(AuditLog.project_id.in_(project_ids))
        .values(project_id=None)
    )
    await session.execute(delete(Project).where(Project.id.in_(project_ids)))
