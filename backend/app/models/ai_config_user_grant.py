"""AIConfigUserGrant ORM - 系统配置 → 项目 → 用户的三元授权关系。

用户级授权（0034 建表，0035 改名搬运）：
- 仅当「被授系统行启用 + 项目授权有效 + 系统行托管 Key 非空」时生效：
  普通项目成员需持有本表行才能使用托管 Key 行；owner/admin 代码短路默认可用。
- 取消用户授权 = 删行（系统行按不可用跳过，不断服务）；
  取消项目授权 = 删 AIConfigGrant 行（同上，系统行整体不可用）。
- granted_by NOT NULL + FK users：记录授权操作人（删用户时级联删其授权行）。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    UniqueConstraint,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConfigUserGrant(Base):
    """系统 AI 配置 → 项目 → 用户授权表。"""

    __tablename__ = "mockplat_ai_config_user_grants"
    __table_args__ = (
        UniqueConstraint(
            "system_config_id", "project_id", "user_id",
            name="uk_ai_config_user_grants_triple",
        ),
    )

    id = Column(Integer, primary_key=True)
    system_config_id = Column(
        Integer,
        ForeignKey("mockplat_ai_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("mockplat_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    granted_by = Column(
        Integer,
        ForeignKey("mockplat_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at = Column(UTCDateTime, default=_utcnow)

    def __repr__(self):  # pragma: no cover
        return (
            f"<AIConfigUserGrant({self.system_config_id}->{self.project_id}"
            f"->{self.user_id})>"
        )
