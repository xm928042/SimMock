"""AIConfig ORM - 对应 mockplat_ai_configs 表。

拍平后（0035，一张表两种域，两边字段完全一样）：
- scope = system   系统配置：仅管理员可改；Key 可空（NULL=纯模板，只作地址/模型
  模板，不可解析）可存（托管 Key，加密落库，被授项目直接用）
- scope = project  项目配置：绑定单项目，项目内共用，项目成员可管理；Key 必填
- 授权即用：系统配好 → 授权到项目 → 被授即列出，不建影子行
  （授权关系见 mockplat_ai_config_grants / mockplat_ai_config_user_grants）
- 生效优先级：默认指针 > 本项目启用行（priority）> 被授系统行（priority）
  > 环境变量兜底（MOCKAPI_AI_*）
- api_key 加密落库（secret_box），任何接口不回显
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    JSON,
    text,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class AIConfig(Base):
    """AI 供应商配置表（系统域 + 项目域拍平）。"""

    __tablename__ = "mockplat_ai_configs"

    id = Column(Integer, primary_key=True)
    # system | project（历史 public 行由 0035 转为 system）
    # 默认值按目标值 'project' 声明（DB 侧由 0068 迁移同步）
    scope = Column(
        String(20),
        nullable=False,
        default="project",
        server_default=text("'project'"),
        index=True,
    )
    # scope=project 时必填；system 为 NULL
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    name = Column(String(100), nullable=False)
    base_url = Column(String(500), nullable=False)
    # 系统域可空（NULL=纯模板）；项目域必填（接口层校验）
    api_key_enc = Column(Text, nullable=True)
    model = Column(String(100), nullable=False)
    timeout_s = Column(Integer, nullable=False, default=180, server_default=text("180"))
    # AI 生成的 token 预算上限（2026-10-13 新增，0049 迁移）。
    # NULL = 用后端默认 4000（保持存量行为不变）；非空 = 用户自设基准，
    # 截断时仍会按 8000 → 16000 逐级升档（见 services/ai_assist.py）。
    # 上界 200000：足够覆盖带思考的长输出，又不至于把明显写错的数字发上游。
    max_tokens = Column(Integer, nullable=True)
    # 连通测试的探测方式开关（AI 配置页"连通测试"下拉框）：
    # auto=先免费 /models 再最小对话探测；models=只 /models（零 token）；chat=只对话探测
    probe_mode = Column(String(10), nullable=False, default="auto", server_default="auto")
    # 协议类型：openai_chat（默认，OpenAI 兼容）| anthropic（原生 /messages）|
    # openai_responses（原生 /responses）。0025 新增，存量默认 openai_chat。
    api_format = Column(String(20), nullable=False, default="openai_chat", server_default="openai_chat")
    # 配置级出口代理（选填，如 http://127.0.0.1:7890）；为空则走全局默认/环境变量
    proxy_url = Column(String(500), nullable=True)
    # 旧单行激活时代残留（public 兼容）；拍平后解析走 is_enabled + priority，
    # 本列保留防旧库 NOT NULL 冲突，新行默认 False
    is_active = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    # 启用行队列排序（故障转移顺序，越小越优先）；NULL=未参与队列（排最后）
    priority = Column(Integer, nullable=True)
    # 行开关；False=禁用（解析跳过，不参与故障转移）
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    remark = Column(String(500), nullable=True)
    # 管理员标记：这份系统配置允许个人动作使用（设计 D20/M17）。
    # 仅对 scope=system 有意义；项目动作不看这一列。
    allow_personal_use = Column(
        Boolean, nullable=False, default=False, server_default=text("0"),
    )
    # 思考模式探测结果（0016，2026-08-31）：
    # {"supported": bool, "format": "zhipu"|"qwen"|..., "preferred": "off"|"on"|null}
    # 由首次使用时的自动探测写入；探测失败不影响生成
    thinking_meta = Column(JSON, nullable=True)
    # WP8：成本记账单价（美元 / 百万 token）；NULL=不计算成本。
    input_price_per_1m = Column(Numeric(12, 6), nullable=True)
    output_price_per_1m = Column(Numeric(12, 6), nullable=True)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AIConfig({self.id}, {self.name!r}, {self.scope})>"
