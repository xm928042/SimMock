"""ApiExample ORM 模型 - 对应 api_examples 表。

一个 API 下可以挂多个响应样本（example）：
- match_headers / match_query：可选的"路由到该 example"的条件
- is_default：未命中条件 example 时回退到 default
- response_body：模板字符串，M3 接入 Jinja2/JSON 模板引擎执行
- response_delay：毫秒级人工延迟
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

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class ApiExample(Base):
    """API 响应样本表。"""

    __tablename__ = "api_examples"

    id = Column(Integer, primary_key=True)
    api_id = Column(
        Integer,
        ForeignKey("apis.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False, default="默认响应")
    # 匹配条件；字典存储，比较时大小写处理在路由引擎里做
    match_headers = Column(JSON, nullable=True)
    match_query = Column(JSON, nullable=True)

    status_code = Column(Integer, nullable=False, default=200)
    response_headers = Column(JSON, nullable=True)
    response_body = Column(Text, nullable=True)
    response_delay = Column(Integer, nullable=False, default=0)
    is_default = Column(Boolean, nullable=False, default=False)

    created_at = Column(DateTime(timezone=True), default=_utcnow)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ApiExample({self.id}, api={self.api_id}, name={self.name!r})>"
