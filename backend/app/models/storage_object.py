"""统一存储对象表：一个文件一行，字节按 source 分发（规格 §4.5）。

- `source` 三值：`local`（本地磁盘，`storage_key` 为相对键）、`s3`
  （S3 协议后端，覆盖 OSS/MinIO，`storage_key` 为对象键）、`db`（字节落
  本表 `content_b64`）。白名单由服务层校验，**模型层不建 CHECK 约束**
  （照 `Asset.kind` 先例：非法值由业务入口挡，DB 只存事实）。
- **不建外键**：`simmock_schema.sql` 明文「本脚本不创建外键约束」，级联
  由应用层保证；迁移与 DDL 脚本必须长得一样。
- `content_b64` 仅 `db` 后端使用：local/s3 行为 NULL，所以它必须可空。
- `(source, sha256)` 建有联合唯一约束 `uq_simmock_storage_objects_source_sha256`
  （服务层遇并发冲突回查复用），同时保留 `sha256` 普通索引；同一内容在不同后端
  各存一行是合法状态。
"""

from datetime import datetime, timezone

from sqlalchemy import BigInteger, Column, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class StorageObject(Base):
    """公共存储对象（资源库与 AI 图片共用）。"""

    __tablename__ = "simmock_storage_objects"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "sha256",
            name="uq_simmock_storage_objects_source_sha256",
        ),
        Index("ix_simmock_storage_objects_thumb_key", "thumb_key", mysql_length=64),
    )

    id = Column(Integer, primary_key=True)
    # local | s3 | db；白名单由服务层校验，模型层刻意不建 CHECK
    source = Column(
        String(8), nullable=False, default="local",
        server_default=text("'local'"),
    )
    # local/s3 的对象键；db 后端为 NULL
    storage_key = Column(String(500), nullable=True)
    thumb_key = Column(String(500), nullable=True)
    # db 后端的字节（base64）；MEDIUMTEXT 上限 16,777,215 B
    content_b64 = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    mime = Column(String(100), nullable=False)
    size_bytes = Column(
        BigInteger, nullable=False, default=0, server_default=text("0"),
    )
    thumb_size_bytes = Column(
        BigInteger, nullable=False, default=0, server_default=text("0"),
    )
    # 去重/完整性键。普通索引：同内容可跨 source 各存一行
    sha256 = Column(String(64), nullable=False, index=True)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<StorageObject(id={self.id}, source={self.source!r}, mime={self.mime!r})>"
