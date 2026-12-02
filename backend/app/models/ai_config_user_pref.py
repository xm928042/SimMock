"""AIConfigUserPref ORM - 用户对「系统 AI 配置」的个人启停偏好。

个人中心 AI 配置把系统授权配置与个人配置合并为一个列表后，
系统行也需要「启用/停用」——它只影响**本人**，不改系统配置行本身
（AIConfig.is_enabled 仍由管理员统一控制）。

没有偏好行 = 默认启用；
is_enabled=False 时：本人解析链、模型下拉、设为默认都不再使用该配置，
  但 granted-ai-configs 列表仍返回它（带 user_enabled=False），否则关了
  就再也无法从界面打开；
刻意不建外键：生产库 simmock_schema.sql 零外键，删用户 / 删系统配置
  由 ai_chain_cleanup 与 ai_providers 删除路径显式清理。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    Integer,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConfigUserPref(Base):
    """用户 × 系统配置的个人启停偏好。"""

    __tablename__ = "simmock_ai_config_user_prefs"
    __table_args__ = (
        UniqueConstraint(
            "system_config_id", "user_id",
            name="uk_ai_config_user_prefs_pair",
        ),
    )

    id = Column(Integer, primary_key=True)
    system_config_id = Column(Integer, nullable=False)
    user_id = Column(Integer, nullable=False, index=True)
    # False = 本人停用该条系统配置（不影响其他用户）。
    is_enabled = Column(
        Boolean, nullable=False, default=True, server_default=text("1"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<AIConfigUserPref(user={self.user_id}, "
            f"config={self.system_config_id}, enabled={self.is_enabled})>"
        )
