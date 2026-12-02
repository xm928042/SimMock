"""AI 调用用量：按项目/用户/模型记账，供成本看板聚合。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Column, ForeignKey, Integer, Numeric, String, text

from datetime import datetime, timezone

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class AIUsage(Base):
    __tablename__ = "simmock_ai_usage"

    id = Column(BigInteger(), primary_key=True, autoincrement=True)
    # 全局动作（问手册、建项目）没有项目归属 → 可空（设计 D21/M18）
    project_id = Column(
        Integer,
        ForeignKey("simmock_projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    user_id = Column(
        Integer, ForeignKey("simmock_users.id", ondelete="SET NULL"), nullable=True
    )
    ai_config_id = Column(
        Integer,
        ForeignKey("simmock_ai_configs.id", ondelete="SET NULL"),
        nullable=True,
    )
    model = Column(
        String(100), nullable=False, default="",
        server_default=text("''"),
    )
    # 归因标签：router|planner|answer|generation|summary。
    # 旧行没有可靠来源，保持 NULL，不 backfill 假值。
    purpose = Column(String(32), nullable=True)
    prompt_tokens = Column(Integer, nullable=False, default=0, server_default=text("0"))
    completion_tokens = Column(Integer, nullable=False, default=0, server_default=text("0"))
    total_tokens = Column(Integer, nullable=False, default=0, server_default=text("0"))
    # 单价按「每百万 token」配置，成本保留 6 位小数；未配置单价时为空。
    cost_usd = Column(Numeric(12, 6), nullable=True)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, default=_utcnow, nullable=False, index=True,
        server_default=text("CURRENT_TIMESTAMP"),
    )
