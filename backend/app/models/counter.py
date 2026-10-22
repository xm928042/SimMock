"""有状态 Mock 的计数器表（0057，WP6）。

一条记录 = 某项目/场景下的一个命名计数器。`scenario` 用空串表示默认场景，
避免 NULL 进入复合主键（MySQL 主键列不允许 NULL）。计数器只由命中模板的
`state_ops` 原子更新（INSERT ... ON DUPLICATE KEY UPDATE），不暴露公开写接口。
"""

from datetime import datetime, timezone

from sqlalchemy import BigInteger, Column, ForeignKey, Integer, PrimaryKeyConstraint, String
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class MockCounter(Base):
    __tablename__ = "mockplat_counters"
    __table_args__ = (
        PrimaryKeyConstraint("project_id", "scenario", "name", name="pk_mockplat_counters"),
    )

    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    scenario = Column(String(50), nullable=False, default="", server_default="")
    name = Column(String(64), nullable=False)
    value = Column(BigInteger, nullable=False, default=0, server_default="0")
    updated_at = Column(UTCDateTime, default=_utcnow, onupdate=_utcnow, nullable=False)
