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
    ForeignKey,
    Integer,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConfigGrant(Base):
    """系统 AI 配置 → 项目授权表（0035 由 AIProviderGrant 改名搬运，只改名）。"""

    __tablename__ = "mockplat_ai_config_grants"
    __table_args__ = (
        UniqueConstraint(
            "system_config_id", "project_id",
            name="uk_mockplat_ai_config_grants_ref_project",
        ),
    )

    id = Column(Integer, primary_key=True)
    system_config_id = Column(
        Integer,
        ForeignKey("mockplat_ai_configs.id", ondelete="CASCADE"),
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
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    # 审计人非空：谁授的必须可查。0036 把存量 NULL 用项目 owner_id 回填后
    # 收紧；新授权由 grant_provider 写入 admin.id。
    granted_by = Column(Integer, nullable=False)
    created_at = Column(UTCDateTime, default=_utcnow)

    def __repr__(self):  # pragma: no cover
        return f"<AIConfigGrant({self.system_config_id}->{self.project_id})>"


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
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    granted_by = Column(Integer, nullable=True)
    created_at = Column(UTCDateTime, default=_utcnow)

    def __repr__(self):  # pragma: no cover
        return f"<DataSourcePresetGrant({self.preset_id}->{self.project_id})>"
