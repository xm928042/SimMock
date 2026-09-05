"""审计日志写入器。

与 log_writer 不同，write_audit 不自行 commit —— 调用方在业务操作的
同一事务中 commit，保证「业务操作成功 = 审计记录落库」的原子性。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog
from app.models.user import User


async def write_audit(
    session: AsyncSession,
    *,
    project_id: int,
    user: User | str,
    action: str,
    resource_type: str,
    resource_id: int | None,
    resource_name: str,
    snapshot_before: dict[str, Any] | None,
    snapshot_after: dict[str, Any] | None,
) -> AuditLog:
    """写入一条审计日志（不 commit，由调用方提交事务）。

    Args:
        session: 当前数据库会话
        project_id: 所属项目 ID
        user: 当前操作用户 ORM 对象，或 "token:<name>"（API Token 调用，user_id 记空）
        action: create / update / delete
        resource_type: project / api / example / directory / member
        resource_id: 资源主键（删除后可设为 None）
        resource_name: 资源可读名称
        snapshot_before: 变更前完整 JSON（create 时为 None）
        snapshot_after: 变更后完整 JSON（delete 时为 None）
    """
    if isinstance(user, str):
        user_id, username = None, user[:50]
    else:
        user_id, username = user.id, user.username
    log = AuditLog(
        project_id=project_id,
        user_id=user_id,
        username=username,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        snapshot_before=snapshot_before,
        snapshot_after=snapshot_after,
    )
    session.add(log)
    return log
