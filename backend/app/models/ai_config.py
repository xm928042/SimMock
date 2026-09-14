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
    # 连通测试的探测方式开关（AI 配置页"连通测试"下拉框）：
    # auto=先免费 /models 再最小对话探测；models=只 /models（零 token）；chat=只对话探测
    probe_mode = Column(String(10), nullable=False, default="auto", server_default="auto")
    # 协议类型：openai_chat（默认，OpenAI 兼容）| anthropic（原生 /messages）|
    # openai_responses（原生 /responses）。0025 新增，存量默认 openai_chat。
    api_format = Column(String(20), nullable=False, default="openai_chat", server_default="openai_chat")
    # 配置级出口代理（选填，如 http://127.0.0.1:7890）；为空则走全局默认/环境变量
    proxy_url = Column(String(500), nullable=True)
    # 同一 scope 维度内的"当前激活"标记；解析时取维度内 is_active 行
    # （三级体系后 project 维度改走 is_enabled+priority，is_active 仅 public 兼容保留）
    is_active = Column(Boolean, nullable=False, default=False)
    # 三级设置体系（0026）：项目队列行引用的系统预设；NULL=独立配置（未引用预设）
    # provider 删除时 SET NULL，行保留、可独立覆盖 base_url/model
    provider_id = Column(
        Integer,
        ForeignKey("mockplat_ai_providers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # 项目队列排序（故障转移顺序，越小越优先）；NULL=未参与队列
    priority = Column(Integer, nullable=True)
    # 项目队列开关；False=禁用（跳过，不参与故障转移）
    is_enabled = Column(Boolean, nullable=False, default=True)
    # 授权模型（0030）：True=活引用（地址/模型/协议/超时/代理跟随预设当前值，
    # Key 仍本行独存）；False=实例化快照（现状）。预设删除 SET NULL 后自动转快照。
    follow_preset = Column(Boolean, nullable=False, default=False)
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
