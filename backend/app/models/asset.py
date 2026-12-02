"""资源库：上传一次、多处引用的图片/文件素材（规格 §3.1）。

- base64 存 MEDIUMTEXT：自包含、零新增基础设施（不引磁盘/对象存储），
  代价是 DB 占用 = 原件 ×1.33，单行上限 16,777,215 B 反推出原文件 ≤11MB
  （规格 §4 算过：12MB 恰好超 1 字节）。
- **不建外键**：simmock_schema.sql 第 3-4 行明文「本脚本不创建外键约束」，
  级联由 app/services/cascade.py 保证。迁移与 DDL 脚本必须长得一样。
- url 型不存字节（size_bytes=0）：服务端不代抓，大小未知且不该猜。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Asset(Base):
    """项目级资源（图片/文件/外部 URL）。"""

    __tablename__ = "simmock_assets"

    id = Column(Integer, primary_key=True)
    # 不建 ForeignKey：与 simmock_schema.sql 第 3-4 行口径一致，
    # 删项目时由 app/services/cascade.py 显式级联删本表
    project_id = Column(Integer, nullable=False)
    # upload = 存字节；url = 只存地址，运行时 302 跳转（不代抓）
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    kind = Column(String(8), nullable=False, default="upload", server_default=text("'upload'"))
    name = Column(String(100), nullable=False)
    # 由 magic number 嗅探得出，不采信扩展名与客户端 Content-Type
    mime = Column(String(100), nullable=False)
    # 进 Content-Disposition，保存前必须净化（引号/CRLF 即响应头注入）
    filename = Column(String(255), nullable=False)
    size_bytes = Column(BigInteger, nullable=False, default=0, server_default=text("0"))
    content_b64 = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    # 统一存储层：新上传字节进 simmock_storage_objects，
    # 本列指向对象行 id；旧行为 NULL（/raw 兼容读旧 content_b64）。
    # 不建 ForeignKey：与 simmock_schema.sql 口径一致，级联由应用层保证——
    # 业务行删除不碰存储行（R2-2），孤儿行归 GC。
    object_id = Column(Integer, nullable=True, index=True)
    url = Column(String(2048), nullable=True)
    # inline = 浏览器直接渲染；attachment = 强制下载（安全默认）
    delivery = Column(
        String(10), nullable=False, default="attachment",
        server_default=text("'attachment'"),
    )
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    created_by = Column(Integer, nullable=True)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    # 项目内名字唯一：撞名给 409 而不是静默覆盖。
    # 必须在这里声明（不能只靠手工 DDL）：conftest 走
    # Base.metadata.create_all 建表，不声明的话测试库与开发库就少了这个
    # 唯一约束，唯一索引退化成普通索引 → 重名静默覆盖。命名与
    # bank_variables 的同名约束一致。
    __table_args__ = (
        UniqueConstraint(
            "project_id", "name", name="uq_simmock_assets_project_name"
        ),
        Index("idx_assets_project_created_id", "project_id", "created_at", "id"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Asset(id={self.id}, name={self.name!r}, kind={self.kind!r})>"