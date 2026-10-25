"""DataSource ORM - 对应 mockplat_data_sources 表。

数据银行的「数据源连接配置」资产（2026-08-29 产品澄清：数据源归数据银行管）。
- 一个项目可登记多个数据源（不同环境/不同库）
- 密码加密落库（secret_box，密钥由 JWT_SECRET 派生），任何读取接口都不回传明文
- 数据库查询操作（BankOperation）通过 datasource_id 引用这里
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    String,
    Text,
    text,
)
from app.models.types import UTCDateTime

from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class DataSource(Base):
    """数据源连接配置表。"""

    __tablename__ = "mockplat_data_sources"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False)
    # 多类型（任务 B）：mysql/postgres/sqlite 白名单由 schema 层校验
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    db_type = Column(String(20), nullable=False, default="mysql", server_default=text("'mysql'"))
    host = Column(String(255), nullable=False)
    # sqlite 无端口（None）；mysql 3306 / postgres 5432
    port = Column(Integer, nullable=True, default=None)
    database_name = Column(String(100), nullable=False)
    username = Column(String(100), nullable=False)
    # 加密后的密码（secret_box Fernet 密文）；列表/详情接口永不回传
    password_enc = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False)
    # 授权模型（0031）：引用的系统预设（SET NULL 后自动转快照）；
    # follow_preset=True=连接参数跟随预设（密码仍本行独存，写一次）；
    # is_enabled=False=自建源停用（解析/切换器跳过）
    preset_id = Column(
        Integer,
        ForeignKey("mockplat_datasource_presets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    follow_preset = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    description = Column(String(500), nullable=True)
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
        return f"<DataSource({self.id}, {self.name!r}, {self.db_type})>"
