"""AIConfig ORM - 对应 mockplat_ai_configs 表。

「数据银行」的 AI 供应商配置（CC-switch 式多配置 + 激活切换，2026-08-30）：
- scope = public   公共配置：所有项目可用；所有人可见可用（key 不回显），管理员编辑
- scope = project  项目配置：绑定单项目，项目内共用，项目成员可管理
- 生效优先级：项目激活配置 > 公共激活配置 > 环境变量兜底（MOCKAPI_AI_*）
- is_active 在同一 scope 维度内唯一激活（切换时由服务层清同维度）
- api_key 加密落库（secret_box），任何接口不回显
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    JSON,
)

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConfig(Base):
    """AI 供应商配置表。"""

    __tablename__ = "mockplat_ai_configs"

    id = Column(Integer, primary_key=True)
    # public | project
    scope = Column(String(20), nullable=False, default="public", index=True)
    # scope=project 时必填；public 为 NULL
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    name = Column(String(100), nullable=False)
    base_url = Column(String(500), nullable=False)
    api_key_enc = Column(Text, nullable=False)
    model = Column(String(100), nullable=False)
    timeout_s = Column(Integer, nullable=False, default=60)
    # 同一 scope 维度内的"当前激活"标记；解析时取维度内 is_active 行
    is_active = Column(Boolean, nullable=False, default=False)
    remark = Column(String(500), nullable=True)
    # 思考模式探测结果（0016，2026-08-31）：
    # {"supported": bool, "format": "zhipu"|"qwen"|..., "preferred": "off"|"on"|null}
    # 由首次使用时的自动探测写入；探测失败不影响生成
    thinking_meta = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AIConfig({self.id}, {self.name!r}, {self.scope})>"
