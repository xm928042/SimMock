"""AIConfigUserGrant ORM - 系统配置 → 用户的个人授权关系。

两级化：
授权对象只有个人；不再有 project_id / 项目授权。
新增项目成员不会自动获得；退出项目不会自动收回（授权跟着人走）。
granted_by 可空：授权人被删除后保留授权行（删管理员不集体失权）。
仅当「系统行启用 + Key 可解」时生效；管理员隐式拥有全部系统行使用权。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConfigUserGrant(Base):
    """系统 AI 配置 → 用户个人授权表。"""

    __tablename__ = "simmock_ai_config_user_grants"
    __table_args__ = (
        UniqueConstraint(
            "system_config_id", "user_id",
            name="uk_ai_config_user_grants_pair",
        ),
    )

    id = Column(Integer, primary_key=True)
    system_config_id = Column(
        Integer,
        ForeignKey("simmock_ai_configs.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(
        Integer,
        ForeignKey("simmock_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 授权人被删除时置 NULL；零外键库由应用层清理。
    granted_by = Column(
        Integer,
        ForeignKey("simmock_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(
        UTCDateTime, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<AIConfigUserGrant({self.system_config_id}->{self.user_id})>"
        )
