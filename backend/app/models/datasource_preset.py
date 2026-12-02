"""DataSourcePreset ORM - 对应 simmock_datasource_presets 表。

系统级数据源预设：
预设托管连接参数 + 加密密码（password_enc，Fernet，永不回显）
授权项目时物化一条系统数据源行；运行时活读预设连接字段与密码
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class DataSourcePreset(Base):
    """数据源预设表（系统级，仅管理员可改）。"""

    __tablename__ = "simmock_datasource_presets"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    db_type = Column(String(20), nullable=False, default="mysql", server_default=text("'mysql'"))
    host = Column(
        String(255), nullable=False, default="127.0.0.1",
        server_default=text("'127.0.0.1'"),
    )
    port = Column(Integer, nullable=True, default=None)
    database_name = Column(
        String(100), nullable=False, default="",
        server_default=text("''"),
    )
    username = Column(
        String(100), nullable=False, default="",
        server_default=text("''"),
    )
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    sort_order = Column(Integer, nullable=False, default=0, server_default=text("0"))
    remark = Column(String(500), nullable=True)
    # 预设托管密码：Fernet 密文，永不回显。MEDIUMTEXT 与
    # DataSource.password_enc 同型，避免 MySQL 下 TEXT 长度不足。
    password_enc = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    # 预设联通测试标记：grant 时要求 last_test_ok=True
    last_test_ok = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    last_test_at = Column(UTCDateTime, nullable=True)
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
        return f"<DataSourcePreset({self.id}, {self.name!r}, {self.db_type})>"
