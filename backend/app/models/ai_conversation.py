"""AI 会话模型（会话式助手：历史记录 + 继续修复）。

一次 AI 辅助请求 = 往会话里追加一条 user 消息（意图/修复反馈）和一条
assistant 消息（生成的模板/SQL + 校验结果 + 语法解释）。
继续使用时，最近的历史会作为对话上下文带给模型。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    text,
)
from app.models.types import UTCDateTime

from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConversation(Base):
    """AI 会话表。"""

    __tablename__ = "mockplat_ai_conversations"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # template | sql
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    kind = Column(
        String(20),
        nullable=False,
        default="template",
        server_default=text("'template'"),
    )
    # 默认取首条意图前 50 字，便于历史列表辨认
    title = Column(String(200), nullable=False)
    # 2026-09-29：关联到操作资产，让「该操作的上一次执行记录」可查。
    # 可空：新建操作在保存前没有 id；非本项目的操作由路由层显式查 project_id
    # 校验（两者之间没有 ORM relationship，纯 FK 挡不住跨项目绑定）。
    op_id = Column(
        Integer,
        ForeignKey("mockplat_bank_operations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AIConversation({self.id}, {self.kind}, {self.title!r})>"


class AIMessage(Base):
    """AI 会话消息表。"""

    __tablename__ = "mockplat_ai_messages"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(
        Integer,
        ForeignKey("mockplat_ai_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # user | assistant
    role = Column(String(20), nullable=False)
    # user=意图/修复反馈；assistant=完整回复 JSON（template+explain+syntax_notes）
    content = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False)
    # assistant 消息附带的校验结果：render_ok / error / sample_output / attempts
    meta = Column(JSON, nullable=True)
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AIMessage({self.id}, {self.role})>"
