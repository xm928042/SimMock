"""Api ORM 模型 - 对应 apis 表。

一个 API 代表项目内一个 mock 接口定义：method + path + 匹配规则。
一个 API 下挂多个 ApiExample（具体的响应样本）。

match_type 取值：
- exact:    严格字符串相等
- template: 形如 /orders/{id}，运行时提取命名参数
- contains: api.path 作为子串出现在请求 path 即命中（不抽取参数）
- regex:    用户自定义正则，必须能编译成功

priority：候选 API 排序用；多个 API 命中同一请求时数值大的优先。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    text,
)
from app.models.types import UTCDateTime
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base

ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
ALLOWED_MATCH_TYPES = {"exact", "template", "regex"}


def _utcnow():
    return datetime.now(timezone.utc)


class Api(Base):
    """API 定义表。"""

    __tablename__ = "simmock_apis"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("simmock_projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    # directory_id=0 表示挂在项目根目录下；正数指向 directories.id
    directory_id = Column(
        Integer, nullable=False, default=0,
        server_default=text("0"),
        index=True,
    )
    method = Column(String(10), nullable=False)
    path = Column(String(255), nullable=False)
    match_type = Column(String(20), nullable=False, default="exact", server_default=text("'exact'"))
    priority = Column(Integer, nullable=False, default=0, server_default=text("0"))
    sort_order = Column(Integer, nullable=False, default=0, server_default=text("0"))
    name = Column(String(100), nullable=True)
    description = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    # 前后置步骤配置：[{op_id, ...}]，上限 10 由执行层保证；NULL=未配置
    pre_steps = Column(JSON, nullable=True)
    post_steps = Column(JSON, nullable=True)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    __table_args__ = (
        Index("idx_project_method_path", "project_id", "method", "path"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Api({self.id}, {self.method} {self.path})>"
