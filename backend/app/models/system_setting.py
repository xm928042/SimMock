"""SystemSetting ORM - 对应 mockplat_system_settings 表。

全局系统设置（键值存储），只有系统管理员可读写：
- 当前注册项见 app/services/system_settings.py 的 SETTING_DEFS
  （首项：ai_allow_private_urls，AI 出站允许私网/环回地址，自托管 LLM 场景）
- 生效优先级：环境变量显式放行 > 库里本项=true > 默认 false
"""

from datetime import datetime, timezone

from sqlalchemy import Column, Integer, String, Text
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class SystemSetting(Base):
    """系统设置键值表（key 主键）。"""

    __tablename__ = "mockplat_system_settings"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=False, default="")
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(UTCDateTime, default=_utcnow, onupdate=_utcnow)

    def __repr__(self):  # pragma: no cover
        return f"<SystemSetting({self.key!r}={self.value!r})>"
