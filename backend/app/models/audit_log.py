"""AuditLog ORM 模型 - 对应 audit_logs 表。

记录项目维度所有配置变更：谁 + 什么时候 + 对什么资源 + 做了什么操作 +
变更前后的完整快照。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Integer,
    JSON,
    String,
)
from app.models.types import UTCDateTime
from sqlalchemy.dialects.sqlite import INTEGER as SQLITE_INTEGER

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AuditLog(Base):
    """审计日志表。

    user_id 在用户被删除时 SET NULL，username 冗余保留以便辨识。
    resource_id 在资源被删除后设为 NULL。
    project_id 在项目被删除时 SET NULL——审计记录的生命周期独立于被审计
    对象：删项目必须保留"删除项目"这条审计本身（0010 迁移起 FK 为 SET NULL）。
    """

    __tablename__ = "mockplat_audit_logs"

    id = Column(
        BigInteger().with_variant(SQLITE_INTEGER(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("mockplat_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    username = Column(String(50), nullable=False)
    action = Column(String(20), nullable=False)
    resource_type = Column(String(20), nullable=False)
    resource_id = Column(Integer, nullable=True)
    resource_name = Column(String(200), nullable=True)
    snapshot_before = Column(JSON, nullable=True)
    snapshot_after = Column(JSON, nullable=True)
    created_at = Column(UTCDateTime, default=_utcnow, index=True)

    def __repr__(self) -> str:
        return (
            f"<AuditLog({self.id}, project={self.project_id}, "
            f"{self.action} {self.resource_type} by {self.username})>"
        )
