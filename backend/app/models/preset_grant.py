"""PresetGrant ORM - 系统预设 → 项目的显式授权关系。

授权模型（2026-09-14 spec：docs/superpowers/specs/2026-09-14-ai-datasource-grant-design.md）：
- Q1 显式授权：默认无资格，管理员逐项目授权；未授权项目不可见/不可用此预设
- 取消授权 = 删行（引用行失效）；暂停授权 = is_enabled=False（不断关系）
- AI / 数据源对称两张表
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    UniqueConstraint,
)

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIProviderGrant(Base):
    """系统 AI 供应商预设 → 项目授权表。"""

    __tablename__ = "mockplat_ai_provider_grants"
    __table_args__ = (
        UniqueConstraint(
            "provider_id", "project_id",
            name="uk_mockplat_ai_provider_grants_ref_project",
        ),
    )

    id = Column(Integer, primary_key=True)
    provider_id = Column(
        Integer,
        ForeignKey("mockplat_ai_providers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # False=暂停该项目授权（不断关系）：项目侧不可见/不可用
    is_enabled = Column(Boolean, nullable=False, default=True)
    granted_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)

    def __repr__(self):  # pragma: no cover
        return f"<AIProviderGrant({self.provider_id}->{self.project_id})>"


class DataSourcePresetGrant(Base):
    """系统数据源预设 → 项目授权表（与 AI 侧对称）。"""

    __tablename__ = "mockplat_datasource_preset_grants"
    __table_args__ = (
        UniqueConstraint(
            "preset_id", "project_id",
            name="uk_mockplat_datasource_preset_grants_ref_project",
        ),
    )

    id = Column(Integer, primary_key=True)
    preset_id = Column(
        Integer,
        ForeignKey("mockplat_datasource_presets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_enabled = Column(Boolean, nullable=False, default=True)
    granted_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)

    def __repr__(self):  # pragma: no cover
        return f"<DataSourcePresetGrant({self.preset_id}->{self.project_id})>"
