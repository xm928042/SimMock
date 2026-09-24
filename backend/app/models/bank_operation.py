"""BankOperation ORM - 对应 mockplat_bank_operations 表。

数据银行的「操作」资产（2026-08-29 产品澄清）：
- op_type = db_query      数据库查询（引用 datasource_id；MVP 只读 SELECT）
- op_type = http_request  接口请求（复用 mock 引擎的 SSRF 防护）
操作产出 JSON 后按 capture_rules 用 JSONPath 提取值存入银行变量
（请求期上下文 ${vars.bank.*}；试运行接口可直接调试）。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)

from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class BankOperation(Base):
    """数据银行操作资产表。"""

    __tablename__ = "mockplat_bank_operations"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False)
    # db_query | http_request
    op_type = Column(String(20), nullable=False)

    # ---- db_query 专用 ----
    # FK 为 SET NULL（0014）：删数据源不级联删除操作资产，操作保留可重绑；
    # 执行时 datasource_id 为 None 报「缺少数据源」
    datasource_id = Column(
        Integer,
        ForeignKey("mockplat_data_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sql_text = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)  # 仅 SELECT；执行层强校验

    # ---- http_request 专用 ----
    http_method = Column(String(10), nullable=True)
    http_url = Column(String(500), nullable=True)
    http_headers = Column(JSON, nullable=True)
    http_body = Column(Text, nullable=True)

    # 公共
    # JSONPath 捕获规则：[{"var": "token", "path": "$.data.token"}, ...]
    capture_rules = Column(JSON, nullable=True)
    timeout_ms = Column(Integer, nullable=False, default=5000)
    max_rows = Column(Integer, nullable=False, default=100)
    # 写入标志（0037）：False=只读 SELECT；True=允许写入但仅自建源
    is_write = Column(Boolean, nullable=False, default=False)
    description = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<BankOperation({self.id}, {self.name!r}, {self.op_type})>"
