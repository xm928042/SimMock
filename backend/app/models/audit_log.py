"""AuditLog ORM 模型 - 对应 audit_logs 表。

记录项目维度所有配置变更：谁 + 什么时候 + 对什么资源 + 做了什么操作 +
变更前后的完整快照。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AuditLog(Base):
    """日志表。

        user_id 在用户被删除时 SET NULL，username 冗余保留以便辨识。
        resource_id 在资源被删除后设为 NULL。
        project_id 在项目被删除时 SET NULL——记录的生命周期独立于被
        对象：删项目必须保留"删除项目"这条本身（删除项目时 project_id 置为 NULL）。
    """

    __tablename__ = "simmock_audit_logs"
    __table_args__ = (
        Index("idx_audit_project_created_id", "project_id", "created_at", "id"),
    )

    # BIGINT AUTO_INCREMENT：应用自身存储只支持 MySQL，
    # 原先给 SQLite 退回 INTEGER 的类型变体已删。
    id = Column(BigInteger(), primary_key=True, autoincrement=True)
    project_id = Column(
        Integer,
        ForeignKey("simmock_projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("simmock_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    username = Column(String(50), nullable=False)
    action = Column(String(20), nullable=False)
    resource_type = Column(String(20), nullable=False)
    resource_id = Column(Integer, nullable=True)
    resource_name = Column(String(200), nullable=True)
    # 平台写的 AI 步骤关联：auto 档没有 approval record，
    # 用该列把行挂回步骤行。无外键（零外键契约）。
    ai_step_id = Column(Integer, nullable=True, index=True)
    snapshot_before = Column(JSON, nullable=True)
    snapshot_after = Column(JSON, nullable=True)
    # DB 侧为 NOT NULL DEFAULT CURRENT_TIMESTAMP，与 simmock_schema.sql 对齐。
    created_at = Column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        index=True,
    )

    def __repr__(self) -> str:
        return (
            f"<AuditLog({self.id}, project={self.project_id}, "
            f"{self.action} {self.resource_type} by {self.username})>"
        )
