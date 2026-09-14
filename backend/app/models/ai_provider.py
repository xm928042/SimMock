"""AIProvider ORM - 对应 mockplat_ai_providers 表。

系统级 AI 供应商预设（2026-09-13 三级设置体系 Phase 1）：
- 纯模板，不存 Key：name/api_format/base_url/model/默认超时/默认代理/启用开关/排序
- Key 只存项目级行（AIConfig.api_key_enc），项目从预设实例化时填写
- 防系统级 Key 泄露爆炸半径、多项目配额隔离、复用 secret_box
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    String,
)

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIProvider(Base):
    """AI 供应商预设表（系统级，仅管理员可改）。"""

    __tablename__ = "mockplat_ai_providers"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    # 协议类型：openai_chat | anthropic | openai_responses（与 AIConfig.api_format 同口径）
    api_format = Column(String(20), nullable=False, default="openai_chat",
                        server_default="openai_chat")
    base_url = Column(String(500), nullable=False)
    model = Column(String(100), nullable=False)
    default_timeout_s = Column(Integer, nullable=False, default=60)
    default_proxy_url = Column(String(500), nullable=True)
    is_enabled = Column(Boolean, nullable=False, default=True)
    sort_order = Column(Integer, nullable=False, default=0)
    remark = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AIProvider({self.id}, {self.name!r}, {self.api_format})>"
