"""DataSourceUserGrant ORM - 数据源预设 → 项目 → 用户的三元授权关系。

个人授权（0037 建表，与 AI 侧 AIConfigUserGrant 对称）：
- 普通项目成员需持有本表行才能使用被授预设的跟随源；owner/admin 短路默认可用。
- 取消个人授权 = 删行。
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


class DataSourceUserGrant(Base):
    """数据源预设 → 项目 → 用户授权表。"""

    __tablename__ = "mockplat_datasource_user_grants"
    __table_args__ = (
        UniqueConstraint(
            "preset_id", "project_id", "user_id",
            name="uk_datasource_user_grants_triple",
        ),
    )

    id = Column(Integer, primary_key=True)
    preset_id = Column(
        Integer,
        ForeignKey("mockplat_datasource_presets.id", ondelete="CASCADE"),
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
    created_at = Column(UTCDateTime, default=_utcnow)

    def __repr__(self):  # pragma: no cover
        return (
            f"<DataSourceUserGrant({self.preset_id}->{self.project_id}"
            f"->{self.user_id})>"
        )
