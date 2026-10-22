"""项目 Webhook（WP10）：版本/模板变更事件推送到企微/飞书/自建服务。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, ForeignKey, Integer, JSON, String, Text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class Webhook(Base):
    __tablename__ = "mockplat_webhooks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    url = Column(String(1000), nullable=False)
    secret_enc = Column(Text, nullable=True)
    events = Column(JSON, nullable=False)
    is_enabled = Column(Boolean, nullable=False, default=True, server_default="1")
    created_at = Column(UTCDateTime, default=_utcnow, nullable=False)
