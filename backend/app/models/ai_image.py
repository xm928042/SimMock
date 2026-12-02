"""AI 图片表：业务行只引用统一存储对象（规格 §4.5）。

字节不写本表：`object_id` / `thumb_object_id` 指向
  `simmock_storage_objects`（kind="ai_image"）；缩略图在 local/s3 后端与
  原图同一对象行（`thumb_key`），因此 `thumb_object_id` 通常为 NULL，
  只有将来显式拆行时才填。
**零外键**：与 `simmock_schema.sql` 口径一致（级联由应用层保证），
  迁移与 DDL 脚本必须长得一样。
`expires_at` 是 TTL 清理的唯一依据：上传成功时写
  `now(UTC) + ai_image_retention_days`。
四个查询列（user_id / conversation_id / message_id / expires_at）各建
  普通索引；`created_at` 由模型 default 负责，业务代码不手写。
"""

from datetime import datetime, timezone

from sqlalchemy import Column, Integer, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class AIImage(Base):
    """用户上传的 AI 图片（未绑定 / 已绑定到会话消息）。"""

    __tablename__ = "simmock_ai_images"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    # 未绑定态为 NULL；绑定时写入
    conversation_id = Column(Integer, nullable=True, index=True)
    message_id = Column(Integer, nullable=True, index=True)
    # 指向 simmock_storage_objects.id（零外键，应用层 purge）
    object_id = Column(Integer, nullable=False, index=True)
    thumb_object_id = Column(Integer, nullable=True, index=True)
    # 的 TTL 清理依据
    expires_at = Column(UTCDateTime, nullable=True, index=True)
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AIImage(id={self.id}, user_id={self.user_id}, object_id={self.object_id})>"
