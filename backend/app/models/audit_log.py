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
    text,
)
from app.models.types import UTCDateTime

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

    # BIGINT AUTO_INCREMENT：应用自身存储只支持 MySQL（2026-10-13），
    # 原先给 SQLite 退回 INTEGER 的类型变体已删。
    id = Column(BigInteger(), primary_key=True, autoincrement=True)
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
    # 2026-10-25：DB 侧原本是 NOT NULL 但无默认值，与 mockapi_schema.sql
    # （NOT NULL DEFAULT CURRENT_TIMESTAMP）不一致。0068 迁移已把默认值补上，
    # 这里同步声明 server_default，否则 autogenerate 会反复生成 alter。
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
