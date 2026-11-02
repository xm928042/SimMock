"""Durable AI Assistant V2 task and step records.

Task ownership is explicit and every query must scope by user_id. The database
stores only validated plans and server-produced outputs; model-authored values
remain proposals until reviewed by the registry and authorized at execution.
"""
from datetime import datetime, timezone

from sqlalchemy import Column, ForeignKey, Index, Integer, JSON, String, Text, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


class AIWorkflowTask(Base):
    __tablename__ = "mockplat_ai_workflow_tasks"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("mockplat_users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    conversation_id = Column(Integer, ForeignKey("mockplat_ai_conversations.id",
                         ondelete="SET NULL"), nullable=True, index=True)
    project_id = Column(Integer, ForeignKey("mockplat_projects.id", ondelete="SET NULL"),
                        nullable=True, index=True)
    request_text = Column(Text, nullable=False)
    context_json = Column(JSON, nullable=True)
    goal = Column(String(1000), nullable=False)
    summary = Column(String(1200), nullable=False, default="", server_default="")
    plan_json = Column(JSON, nullable=False)
    plan_version = Column(Integer, nullable=False, default=1, server_default="1")
    status = Column(String(32), nullable=False, default="draft", server_default="draft",
                     index=True)
    cancel_requested = Column(Integer, nullable=False, default=0, server_default="0")
    pause_requested = Column(Integer, nullable=False, default=0, server_default="0")
    lease_owner = Column(String(100), nullable=True)
    lease_expires_at = Column(UTCDateTime, nullable=True)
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
    __tablename__ = "mockplat_ai_workflow_steps"

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, ForeignKey("mockplat_ai_workflow_tasks.id",
                     ondelete="CASCADE"), nullable=False, index=True)
    step_key = Column(String(48), nullable=False)
    tool_name = Column(String(120), nullable=False)
    schema_version = Column(String(16), nullable=False, default="1", server_default="1")
    input_json = Column(JSON, nullable=False)
    dependency_keys = Column(JSON, nullable=False, default=list)
    status = Column(String(32), nullable=False, default="pending", server_default="pending",
                    index=True)
    approval_digest = Column(String(64), nullable=True)
    approved_at = Column(UTCDateTime, nullable=True)
    output_json = Column(JSON, nullable=True)
    error_code = Column(String(80), nullable=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    idempotency_key = Column(String(96), nullable=False, unique=True)
    lease_owner = Column(String(100), nullable=True)
    lease_expires_at = Column(UTCDateTime, nullable=True)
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
