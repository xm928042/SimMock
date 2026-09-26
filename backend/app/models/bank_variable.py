"""BankVariable ORM - 对应 mockplat_bank_variables 表。

数据银行的「变量」资产（对标 Postman 变量管理器，2026-08-29 产品澄清）：
- 手动定义的项目级变量，模板里用 ${vars.project.<name>} 引用
- 操作捕获的变量不落库，是请求期上下文 ${vars.bank.<name>}
- 环境分组（dev/test/staging）留待 R2+，MVP scope 固定为 "project"
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class BankVariable(Base):
    """数据银行变量表。"""

    __tablename__ = "mockplat_bank_variables"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False)
    value = Column(Text, nullable=True)
    # MVP 固定 "project"；预留环境分组
    scope = Column(String(20), nullable=False, default="project")
    # 变量来源（0037）："手动"或写回的操作名
    source = Column(String(20), nullable=False, default="手动")
    description = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_bank_variables_project_name"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<BankVariable({self.id}, {self.name!r}, {self.scope})>"
