"""项目协作评论：可挂在接口或模板上，按项目隔离。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, ForeignKey, Integer, Text, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class Comment(Base):
    __tablename__ = "simmock_comments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(
        Integer,
        ForeignKey("simmock_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    api_id = Column(
        Integer, ForeignKey("simmock_apis.id", ondelete="CASCADE"), nullable=True
    )
    example_id = Column(
        Integer, ForeignKey("simmock_api_examples.id", ondelete="CASCADE"), nullable=True
    )
    user_id = Column(
        Integer, ForeignKey("simmock_users.id", ondelete="SET NULL"), nullable=True
    )
    body = Column(Text, nullable=False)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, default=_utcnow, nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class CommentImage(Base):
    """评论图片：与评论同一次请求创建，随评论删除。

        零外键：object_id / thumb_object_id 只建 Integer 列（与
        ``simmock_schema.sql`` 口径一致，级联由应用层保证）。图片只在发评论时
        随 multipart 一起落库，因此没有「未绑定」态，也没有 TTL 清理问题。
    """

    __tablename__ = "simmock_comment_images"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, nullable=False, index=True)
    comment_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, nullable=True, index=True)
    object_id = Column(Integer, nullable=False, index=True)
    thumb_object_id = Column(Integer, nullable=True, index=True)
    created_at = Column(
        UTCDateTime, default=_utcnow, nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )
