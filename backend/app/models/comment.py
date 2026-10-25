"""项目协作评论（WP10）：可挂在接口或模板上，按项目隔离。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, ForeignKey, Integer, Text, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class Comment(Base):
    __tablename__ = "mockplat_comments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    api_id = Column(
        Integer, ForeignKey("mockplat_apis.id", ondelete="CASCADE"), nullable=True
    )
    example_id = Column(
        Integer, ForeignKey("mockplat_api_examples.id", ondelete="CASCADE"), nullable=True
    )
    user_id = Column(
        Integer, ForeignKey("mockplat_users.id", ondelete="SET NULL"), nullable=True
    )
    body = Column(Text, nullable=False)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, default=_utcnow, nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )
