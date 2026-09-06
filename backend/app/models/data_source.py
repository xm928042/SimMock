"""DataSource ORM - 对应 mockplat_data_sources 表。

数据银行的「数据源连接配置」资产（2026-08-29 产品澄清：数据源归数据银行管）。
- 一个项目可登记多个数据源（不同环境/不同库）
- 密码加密落库（secret_box，密钥由 JWT_SECRET 派生），任何读取接口都不回传明文
- 数据库查询操作（BankOperation）通过 datasource_id 引用这里
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)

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
    db_type = Column(String(20), nullable=False, default="mysql")
    host = Column(String(255), nullable=False)
    # sqlite 无端口（None）；mysql 3306 / postgres 5432
    port = Column(Integer, nullable=True, default=None)
    database_name = Column(String(100), nullable=False)
    username = Column(String(100), nullable=False)
    # 加密后的密码（secret_box Fernet 密文）；列表/详情接口永不回传
    password_enc = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False)
    description = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DataSource({self.id}, {self.name!r}, {self.db_type})>"
