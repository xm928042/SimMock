"""Durable AI Assistant V2 task and step records.

Task ownership is explicit and every query must scope by user_id. The database
stores only validated plans and server-produced outputs; model-authored values
remain proposals until reviewed by the registry and authorized at execution.
"""
from datetime import datetime, timezone

from sqlalchemy import Column, Index, Integer, JSON, String, Text, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class AIWorkflowTask(Base):
    __tablename__ = "simmock_ai_workflow_tasks"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False)
    conversation_id = Column(Integer, nullable=True, index=True)
    project_id = Column(Integer, nullable=True, index=True)
    request_text = Column(Text, nullable=False)
    context_json = Column(JSON, nullable=True)
    goal = Column(String(1000), nullable=False)
    summary = Column(String(2000), nullable=False, default="", server_default="")
    plan_json = Column(JSON, nullable=False)
    plan_version = Column(Integer, nullable=False, default=1, server_default="1")
    # 乐观并发令牌：每次 PATCH/approve/replan 变更都递增。plan_version 只在
    # 整份计划替换时变，无法发现「确认重排前别人执行了一步」。
    revision = Column(Integer, nullable=False, default=1, server_default="1")
    # AI 提出的重排方案；确认前 live plan 不变，刷新页面也不丢。
    proposed_plan_json = Column(JSON, nullable=True)
    proposed_revision = Column(Integer, nullable=True)
    replan_feedback = Column(Text, nullable=True)
    # 被驳回的步骤键：异步重排是后续请求，必须显式记住目标。
    replan_target_key = Column(String(48), nullable=True)
    replan_error_json = Column(JSON, nullable=True)
    status = Column(String(32), nullable=False, default="draft", server_default="draft",
                     index=True)
    # 协议版本：NULL = 早期旧任务（协议 1）；新代码显式写 2。
    # 刻意不给 server_default —— 默认值会把旧 worker 建的任务错标成新协议。
    # 领取/执行时必须声明 supported 版本，见 workflow.claim_step。
    protocol_version = Column(Integer, nullable=True)
    cancel_requested = Column(Integer, nullable=False, default=0, server_default="0")
    pause_requested = Column(Integer, nullable=False, default=0, server_default="0")
    lease_owner = Column(String(100), nullable=True)
    lease_expires_at = Column(UTCDateTime, nullable=True)
    # 租约 fencing：worker 每次领取/接管时轮换 token；旧 token 的条件更新
    # 必须 0 行。任务级 token 目前用于 replanning 接管扫描，步级 token 用于
    # execute_next_step 的提交栅栏。
    lease_token = Column(String(64), nullable=True)
    # 与语义 attempts 独立：worker 崩溃/租约回收只加 crash_count，不消耗重试。
    crash_count = Column(Integer, nullable=False, default=0, server_default="0")
    last_error_code = Column(String(80), nullable=True)
    created_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))
    completed_at = Column(UTCDateTime, nullable=True)

    __table_args__ = (
        Index("ix_ai_workflow_user_status_updated", "user_id", "status", "updated_at"),
    )


class AIWorkflowStep(Base):
    __tablename__ = "simmock_ai_workflow_steps"

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, nullable=False)
    step_key = Column(String(48), nullable=False)
    tool_name = Column(String(120), nullable=False)
    schema_version = Column(String(16), nullable=False, default="1", server_default="1")
    input_json = Column(JSON, nullable=False)
    # 模板正文完整值。plan_json / 轮询只带前 2000 字符，执行与编辑时回填。
    body_text = Column(Text, nullable=True)
    dependency_keys = Column(JSON, nullable=False, default=list)
    status = Column(String(32), nullable=False, default="pending", server_default="pending",
                    index=True)
    approval_digest = Column(String(64), nullable=True)
    # 删除步骤审批时看到的影响快照摘要；执行前重算不一致即拒绝。
    impact_digest = Column(String(64), nullable=True)
    approved_at = Column(UTCDateTime, nullable=True)
    output_json = Column(JSON, nullable=True)
    error_code = Column(String(80), nullable=True)
    # 计划校验失败的结构化原因：{code, message, message_en?, path, severity}。
    # 只存 error_code 会让任务卡只能显示兜底码；message 是给用户/模型看的可读原因。
    error_detail = Column(JSON, nullable=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    idempotency_key = Column(String(96), nullable=False, unique=True)
    lease_owner = Column(String(100), nullable=True)
    lease_expires_at = Column(UTCDateTime, nullable=True)
    # 领取时轮换；commit_step / heartbeat_step 以它做条件更新（fencing）。
    lease_token = Column(String(64), nullable=True)
    # worker 崩溃导致的回收次数；与 attempts 独立递增。
    crash_count = Column(Integer, nullable=False, default=0, server_default="0")
    started_at = Column(UTCDateTime, nullable=True)
    finished_at = Column(UTCDateTime, nullable=True)
    created_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))

    __table_args__ = (
        Index("uk_ai_workflow_task_step", "task_id", "step_key", unique=True),
        Index("ix_ai_workflow_step_claim", "task_id", "status", "lease_expires_at"),
    )


class AIWorkflowPlanHistory(Base):
    """Append-only plan snapshots; enough to audit a replan, not to roll back."""

    __tablename__ = "simmock_ai_workflow_plan_history"

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, nullable=False, index=True)
    plan_version = Column(Integer, nullable=False)
    revision = Column(Integer, nullable=False)
    plan_json = Column(JSON, nullable=False)
    reason = Column(Text, nullable=True)
    created_at = Column(UTCDateTime, nullable=False, default=_utcnow,
                        server_default=text("CURRENT_TIMESTAMP"))

    __table_args__ = (
        Index("ix_ai_workflow_plan_history_task", "task_id"),
    )


class AIWorkflowApprovalRecord(Base):
    """一次 approve 对一个未消费 effect ordinal 的审批快照。

        唯一创建点是 :func:`workflow.approve_step` 的事务：执行路径（auto /
        retry / 对账 / confirm_retry）一律不得补建，auto 也不得伪造成
        ``approved_by``。快照列不可更新。

        ``task_id`` 可空且无外键：删任务时债务保留，孤儿行由运营入口按
        ``(user_id, effect_scope_key)`` 枚举。
        索引 ``(task_id, step_key, effect_ordinal)`` **非唯一**：同 ordinal 多次
        approve 各留一条，用于「用户到底批了几次」。
    """

    __tablename__ = "simmock_ai_workflow_approval_records"

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, nullable=True)
    step_key = Column(String(48), nullable=False)
    effect_ordinal = Column(Integer, nullable=False, default=0,
                            server_default="0")
    # 用户确认的 step_digest（v3）与该 ordinal 的输入/展示/目标/权限快照摘要。
    approval_digest = Column(String(64), nullable=False)
    input_digest = Column(String(64), nullable=False)
    preview_digest = Column(String(64), nullable=False)
    target_snapshot_digest = Column(String(64), nullable=False)
    permission_snapshot_digest = Column(String(64), nullable=False)
    plan_revision = Column(Integer, nullable=False)
    approved_by = Column(Integer, nullable=False)
    approved_at = Column(UTCDateTime, nullable=False)

    __table_args__ = (
        Index("ix_ai_approval_record_slot",
              "task_id", "step_key", "effect_ordinal"),
    )
