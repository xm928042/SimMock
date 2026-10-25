"""项目级 API Token（REQ-058：CI 服务账号）。

- raw 明文只在创建时返回一次，库里只存 sha256。
- scopes："read" 只读（导出），"write" 可写（导入，含读）。
- 审计 actor 记 "token:<name>"，泄漏可单独吊销。
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, ForeignKey, Integer, String, text
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class ProjectApiToken(Base):
    __tablename__ = "mockplat_project_tokens"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    scopes = Column(String(16), nullable=False, default="read", server_default=text("'read'"))
    expires_at = Column(UTCDateTime, nullable=True)
    revoked = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(UTCDateTime, default=_utcnow)

    def is_alive(self) -> bool:
        if self.revoked:
            return False
        if self.expires_at is None:
            return True
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return exp > datetime.now(timezone.utc)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ProjectApiToken({self.id}, project={self.project_id}, {self.name!r})>"
