"""PresetGrant ORM - 系统预设 → 项目的显式授权关系。

授权模型：
Q1 显式授权：默认无资格，管理员逐项目授权；未授权项目不可见/不可用此预设
取消授权 = 删行（引用行失效）；暂停授权 = is_enabled=False（不断关系）
数据源与 AI 曾对称两张表；AI 侧项目授权已于 两级化删除，
  这里只保留数据源授权。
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


class DataSourcePresetGrant(Base):
    """系统数据源预设 → 项目授权表。"""

    __tablename__ = "simmock_datasource_preset_grants"
    __table_args__ = (
        UniqueConstraint(
            "preset_id", "project_id",
            name="uk_simmock_datasource_preset_grants_ref_project",
        ),
    )

    id = Column(Integer, primary_key=True)
    preset_id = Column(
        Integer,
        ForeignKey("simmock_datasource_presets.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id = Column(
        Integer,
        ForeignKey("simmock_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    granted_by = Column(Integer, nullable=True)
    created_at = Column(UTCDateTime, default=_utcnow)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DataSourcePresetGrant({self.preset_id}->{self.project_id})>"
