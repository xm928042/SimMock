"""AI 代办动作记录：一次代办从授权到撤销的完整生命周期（P2/P3 Task 2）。

状态机：grant → proposal → confirm_request → applied / error；
applied 之后可 undone 一次（撤销也是动作，消费同一个 action 行）。
每一行的载荷只收白名单字段（``filter_payload``），before/after 快照
供撤销与审计对账（spec §7.6 D15：确认清单与执行清单可对账）。

审计可区分「人做的」与「AI 代做的」（spec §7.5 M2）：业务审计走
``audit_writer``，这里留 action_id 供跳转对账。
"""

from datetime import datetime, timezone

from sqlalchemy import Column, ForeignKey, Index, Integer, JSON, String, text

from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class AIAction(Base):
    """AI 代办动作表。"""

    __tablename__ = "mockplat_ai_actions"

    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer,
        ForeignKey("mockplat_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id = Column(
        Integer,
        # 删项目会连项目内的 AI 会话一起删；审计记录不能跟着消失（同
        # project_id 的理由）。删项目动作为 NULL。
        ForeignKey("mockplat_ai_conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # 账户级动作（创建项目）为 NULL。
    project_id = Column(
        Integer,
        # 审计记录必须比被审计对象活得久：删项目时 SET NULL 而不是 CASCADE
        # （CASCADE 会把「谁删了这个项目」的记录一起删掉）。
        ForeignKey("mockplat_projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    capability = Column(String(50), nullable=False)
    # grant | proposal | confirm_request | applied | undone | error
    # （封闭枚举由 authorize.action_whitelist 钉住）
    action_type = Column(String(30), nullable=False)
    # 状态机当前位：proposal / confirm_request / applied / undone / error
    status = Column(String(20), nullable=False)
    # 目标对象：example / api / project / bank_operation ...
    target_type = Column(String(30), nullable=False)
    target_id = Column(Integer, nullable=True, index=True)
    # 载荷摘要：确认票据绑定的是它，不是原文（TOCTOU → 摘要不等 → 拒执行）
    payload_digest = Column(String(64), nullable=False, default="", index=True)
    # 白名单过滤后的载荷（filter_payload 出来的，未知键进不来）
    payload = Column(JSON, nullable=True)
    # applied 之后才有：撤销依据与对账材料
    snapshot_before = Column(JSON, nullable=True)
    snapshot_after = Column(JSON, nullable=True)
    applied_at = Column(UTCDateTime, nullable=True)
    undone_at = Column(UTCDateTime, nullable=True)
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    __table_args__ = (
        # 会话内按目标对账是热路径（执行前重读、执行后对账）
        Index(
            "ix_mockplat_ai_actions_conv_target",
            "conversation_id", "target_type", "target_id",
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<AIAction({self.id}, {self.action_type}, {self.status}, "
            f"t={self.target_type}/{self.target_id})>"
        )
