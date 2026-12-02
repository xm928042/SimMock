"""AIConfig ORM - 对应 simmock_ai_configs 表。

两级化（系统 + 个人）：
scope = system 系统配置：仅管理员可改；Key 可空（NULL=纯模板，只作地址/
  模型模板，不可解析）可存（托管 Key，加密落库，被授权用户/默认全员直接用）
scope = personal 个人配置：用户自有，owner_user_id 必填，Key 必填
项目级配置（scope=project / project_id / 项目默认指针 / 项目授权）已删除
系统默认：is_default=True，全局最多一条；由服务层保证唯一
系统可用范围：default_all=True（默认全员）或个人授权表
  （simmock_ai_config_user_grants）
解析顺序：对话选择 > 个人链 > 系统链；环境变量兜底已删除
api_key 加密落库（secret_box），任何接口不回显
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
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
    """AI 供应商配置表（系统域 + 个人域拍平）。"""

    __tablename__ = "simmock_ai_configs"

    id = Column(Integer, primary_key=True)
    # system | personal（历史 public 行由迁移归入 system；project 行已删除）
    scope = Column(
        String(20),
        nullable=False,
        default="system",
        server_default=text("'system'"),
        index=True,
    )
    # 个人配置所有者；system 为 NULL。刻意不建 FK：users.default_ai_config_id
    # 反向指回本表，建 FK 会成环（测试库 create_all 依赖排序失败）。
    owner_user_id = Column(Integer, nullable=True, index=True)
    name = Column(String(100), nullable=False)
    base_url = Column(String(500), nullable=False)
    # 系统域可空（NULL=纯模板）；个人域必填（接口层校验）
    api_key_enc = Column(Text, nullable=True)
    model = Column(String(100), nullable=False)
    timeout_s = Column(Integer, nullable=False, default=180, server_default=text("180"))
    # AI 生成的 token 预算上限。
    # NULL = 不限制（不再回落 4000，也没有动态升档）；非空 = 用户自设上限。
    # 上界 200000，见 routers 的 schema。
    max_tokens = Column(Integer, nullable=True)
    # 模型上下文窗口上限。
    # NULL = 默认 128,000（128k）；非空 = 用户自设（4,096 ~ 2,000,000）。
    context_window = Column(Integer, nullable=True)
    # 连通测试的探测方式开关：auto=先免费 /models 再最小对话探测；
    # models=只 /models（零 token）；chat=只对话探测
    probe_mode = Column(String(10), nullable=False, default="auto", server_default="auto")
    # 协议类型：openai_chat（默认）| anthropic | openai_responses
    api_format = Column(String(20), nullable=False, default="openai_chat", server_default="openai_chat")
    # 配置级出口代理（选填）；为空则走全局默认/环境变量。
    # 个人配置对非管理员禁止设置（接口层校验）。
    proxy_url = Column(String(500), nullable=True)
    # 行开关；False=禁用（解析跳过）
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    # 系统默认标记；仅 system 有意义；全局最多一条（服务层保证）。
    is_default = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    # 默认全员：仅 system 有意义；True=所有用户可用。
    default_all = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    # 该模型是否支持图片输入：False 时带图请求直接 400，
    # 历史图片跳过并注明。默认 False（存量行零迁移成本）。
    supports_vision = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    remark = Column(String(500), nullable=True)
    # 思考模式探测结果：{"supported": bool, "format": ..., "preferred": ...}
    thinking_meta = Column(JSON, nullable=True)
    # 成本记账单价（美元 / 百万 token）；NULL=不计算成本。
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
