"""用户级 AI 操作权限表。

零外键：用户删除的级联由应用层负责；缺行语义为四项默认全关。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, Integer, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UserAIPermission(Base):
    """一用户一行；四项开关全部 NOT NULL、数据库默认 0。"""

    __tablename__ = "simmock_user_ai_permissions"

    user_id = Column(Integer, primary_key=True, autoincrement=False)
    allow_create = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    allow_update = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    allow_delete = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    allow_datasource_query = Column(
        Boolean, nullable=False, default=False, server_default=text("0"),
    )
    updated_at = Column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<UserAIPermission({self.user_id})>"
