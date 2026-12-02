"""Effect Ledger：跨进程副作用、scope 互斥与代次分配。

三张表全部**零外键**：删任务/删用户时债务与不能丢。``task_id`` 可空，
删任务时由应用层显式置 NULL，不依赖 FK 的
``ON DELETE SET NULL``——全仓零外键契约不因本组表破例。

``AIWorkflowEffect`` 的身份列与快照列 append-only：身份决定「同一次外部
副作用」，改动它等于伪造历史。这里用 SQLAlchemy 的 ``before_update``
守一次；业务层的状态迁移一律走 ``effects.py`` 里的 CAS UPDATE，不整行更新。
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Column, Index, Integer, String, event, inspect, text,
)

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class AIWorkflowEffect(Base):
    """一条外部副作用（external_* / file_write）的账本行。"""

    __tablename__ = "simmock_ai_workflow_effects"

    id = Column(Integer, primary_key=True)
    # sha256("task:{task_id}|step:{step_key}|ordinal:{n}|gen:{generation}")
    effect_identity = Column(String(64), nullable=False)
    # 删任务后保留债务：显式置 NULL，不建外键。
    task_id = Column(Integer, nullable=True)
    step_key = Column(String(48), nullable=False)
    effect_ordinal = Column(Integer, nullable=False, default=0,
                            server_default="0")
    # 代次：初始 0；confirm_retry 分配新代（generation 行是唯一分配入口）。
    generation = Column(Integer, nullable=False, default=0, server_default="0")
    tool_name = Column(String(120), nullable=True)
    input_digest = Column(String(64), nullable=False)
    state = Column(String(32), nullable=False, default="prepared",
                   server_default="prepared", index=True)
    attempt_no = Column(Integer, nullable=False, default=0, server_default="0")
    scope_epoch = Column(Integer, nullable=False, default=0, server_default="0")
    # T1 生成的 owner token；T2 CAS 成功后轮换。旧 token 的 commit 必须 0 行
    dispatch_owner_token = Column(String(64), nullable=True)
    external_deadline_at = Column(UTCDateTime, nullable=True, index=True)
    reconcile_kind = Column(String(32), nullable=True)
    approval_record_id = Column(Integer, nullable=True)
    # 同一外部目标 + 同一写意图的稳定键（§13：hash 输入含 user_id + 目标）。
    effect_scope_key = Column(String(64), nullable=False, index=True)
    user_id = Column(Integer, nullable=True)
    conversation_id = Column(Integer, nullable=True)
    dispatched_at = Column(UTCDateTime, nullable=True)
    finished_at = Column(UTCDateTime, nullable=True)
    created_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        onupdate=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))

    __table_args__ = (
        Index("uk_ai_effect_identity", "effect_identity", unique=True),
        Index(
            "ix_ai_effect_scope_state",
            "user_id", "effect_scope_key", "state",
        ),
        Index(
            "ix_ai_effect_slot",
            "task_id", "step_key", "effect_ordinal", "generation",
        ),
    )


#: 身份/快照列 append-only。``task_id`` 不在其中：删任务要显式置 NULL。
_IMMUTABLE_EFFECT_COLUMNS = (
    "effect_identity", "step_key", "effect_ordinal", "generation",
    "input_digest", "effect_scope_key", "user_id", "conversation_id",
)


@event.listens_for(AIWorkflowEffect, "before_update")
def _reject_identity_mutation(_mapper, _connection, target) -> None:
    changed = [
        name for name in _IMMUTABLE_EFFECT_COLUMNS
        if inspect(target).attrs[name].history.has_changes()
    ]
    if changed:
        raise ValueError(
            "AIWorkflowEffect identity/snapshot columns are append-only: "
            + ", ".join(changed)
        )


class AIWorkflowEffectScope(Base):
    """同一外部目标的互斥 scope；``active_effect_id`` 是当前占位。"""

    __tablename__ = "simmock_ai_workflow_effect_scopes"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False)
    effect_scope_key = Column(String(64), nullable=False)
    active_effect_id = Column(Integer, nullable=True)
    epoch = Column(Integer, nullable=False, default=0, server_default="0")
    state_version = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        onupdate=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))

    __table_args__ = (
        Index(
            "uk_ai_effect_scope", "user_id", "effect_scope_key", unique=True,
        ),
    )


class AIWorkflowEffectGeneration(Base):
    """confirm_retry 的代次分配行（只分配，不插 effect 行）。

    ``UNIQUE(token)`` 保证确认令牌一次性；``UNIQUE(task,step,ordinal,
    from_generation)`` 保证同一代只能被分配一次（并发 confirm_retry 的
    输家撞唯一键而不是写出第二个新代）。
    """

    __tablename__ = "simmock_ai_workflow_effect_generations"

    id = Column(Integer, primary_key=True)
    # 删任务时置 NULL（零外键契约），代次行仍保留供。
    task_id = Column(Integer, nullable=True)
    step_key = Column(String(48), nullable=False)
    effect_ordinal = Column(Integer, nullable=False, default=0,
                            server_default="0")
    from_generation = Column(Integer, nullable=False)
    token = Column(String(64), nullable=False)
    approval_record_id = Column(Integer, nullable=True)
    confirmation_digest = Column(String(64), nullable=False)
    reason = Column(String(32), nullable=False)
    created_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))

    __table_args__ = (
        Index("uk_ai_effect_generation_token", "token", unique=True),
        Index(
            "uk_ai_effect_generation_slot",
            "task_id", "step_key", "effect_ordinal", "from_generation",
            unique=True,
        ),
    )


__all__ = [
    "AIWorkflowEffect",
    "AIWorkflowEffectGeneration",
    "AIWorkflowEffectScope",
]
