"""ExampleVersion ORM 模型 - 响应模板历史版本（2026-08-31）。

产品需求：修改模板后可查看/回滚历史版本，避免修改导致数据丢失。

设计：
- 每次 example 内容变更记一条快照（内容与上一版相同则跳过）
- 回滚本身也记一条 source=rollback 的版本（时间线完整，可再回滚到更早）
- 每 example 保留最近 MAX_VERSIONS 条，超出删最旧
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class ExampleVersion(Base):
    """响应模板版本快照表。"""

    __tablename__ = "mockplat_example_versions"

    id = Column(Integer, primary_key=True)
    example_id = Column(
        Integer,
        ForeignKey("mockplat_api_examples.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # example 内自增序号（1,2,3...），展示用
    version_no = Column(Integer, nullable=False)
    # 可回滚字段快照（name/status_code/response_body/headers/match_*/delay/...）
    snapshot = Column(JSON, nullable=False)
    # 版本来源：create=初始创建 / manual=手动保存 / ai_apply=AI 应用 / rollback=版本回滚
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    source = Column(String(20), nullable=False, default="manual", server_default=text("'manual'"))
    created_by = Column(
        Integer,
        ForeignKey("mockplat_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    __table_args__ = (
        UniqueConstraint("example_id", "version_no", name="uq_example_version_no"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ExampleVersion({self.id}, example={self.example_id}, v{self.version_no})>"
