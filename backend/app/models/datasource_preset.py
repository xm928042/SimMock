"""DataSourcePreset ORM - 对应 mockplat_datasource_presets 表。

系统级数据源预设（2026-09-14，与 AI 供应商预设对称）：
- 纯模板，不存密码：name/db_type/host/port/database_name/username/启用开关/排序
- 项目从预设实例化时填写密码，落库到 DataSource.password_enc（加密永不回显）
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    Integer,
    String,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class DataSourcePreset(Base):
    """数据源预设表（系统级，仅管理员可改）。"""

    __tablename__ = "mockplat_datasource_presets"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    db_type = Column(String(20), nullable=False, default="mysql", server_default=text("'mysql'"))
    host = Column(
        String(255), nullable=False, default="127.0.0.1",
        server_default=text("'127.0.0.1'"),
    )
    port = Column(Integer, nullable=True, default=None)
    database_name = Column(String(100), nullable=False, default="")
    username = Column(String(100), nullable=False, default="")
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    sort_order = Column(Integer, nullable=False, default=0, server_default=text("0"))
    remark = Column(String(500), nullable=True)
    # 预设联通测试标记（0037）：grant 时要求 last_test_ok=True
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
