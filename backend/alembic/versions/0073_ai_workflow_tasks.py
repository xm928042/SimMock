"""Persist AI Assistant V2 workflow tasks and steps.

Revision ID: 0073
Revises: 0072
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def _db_has_fks() -> bool:
    return bool(op.get_bind().execute(sa.text(
        "SELECT 1 FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME LIKE 'mockplat_%' "
        "AND REFERENCED_TABLE_NAME IS NOT NULL LIMIT 1"
    )).first())


def _col(name, type_, *, fk=None, ondelete=None, **kw):
    args = [type_]
    if _db_has_fks() and fk:
        args.append(sa.ForeignKey(fk, ondelete=ondelete))
    return sa.Column(name, *args, **kw)


def upgrade() -> None:
    op.create_table(
        "mockplat_ai_workflow_tasks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _col("user_id", sa.Integer(), fk="mockplat_users.id",
             ondelete="CASCADE", nullable=False),
        _col("conversation_id", sa.Integer(), fk="mockplat_ai_conversations.id",
             ondelete="SET NULL", nullable=True),
        _col("project_id", sa.Integer(), fk="mockplat_projects.id",
             ondelete="SET NULL", nullable=True),
        sa.Column("goal", sa.String(1000), nullable=False),
        sa.Column("summary", sa.String(1200), nullable=False, server_default=""),
        sa.Column("plan_json", sa.JSON(), nullable=False),
        sa.Column("plan_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
        sa.Column("cancel_requested", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_owner", sa.String(100), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_mockplat_ai_workflow_tasks_user_id",
                    "mockplat_ai_workflow_tasks", ["user_id"])
    op.create_index("ix_mockplat_ai_workflow_tasks_conversation_id",
                    "mockplat_ai_workflow_tasks", ["conversation_id"])
    op.create_index("ix_mockplat_ai_workflow_tasks_project_id",
                    "mockplat_ai_workflow_tasks", ["project_id"])
    op.create_index("ix_mockplat_ai_workflow_tasks_status",
                    "mockplat_ai_workflow_tasks", ["status"])
    op.create_index("ix_ai_workflow_user_status_updated",
                    "mockplat_ai_workflow_tasks", ["user_id", "status", "updated_at"])

    op.create_table(
        "mockplat_ai_workflow_steps",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _col("task_id", sa.Integer(), fk="mockplat_ai_workflow_tasks.id",
             ondelete="CASCADE", nullable=False),
        sa.Column("step_key", sa.String(48), nullable=False),
        sa.Column("tool_name", sa.String(120), nullable=False),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1"),
        sa.Column("input_json", sa.JSON(), nullable=False),
        sa.Column("dependency_keys", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("approval_digest", sa.String(64), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("output_json", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("idempotency_key", sa.String(96), nullable=False),
        sa.Column("lease_owner", sa.String(100), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_mockplat_ai_workflow_steps_task_id",
                    "mockplat_ai_workflow_steps", ["task_id"])
    op.create_index("ix_mockplat_ai_workflow_steps_status",
                    "mockplat_ai_workflow_steps", ["status"])
    op.create_index("uk_ai_workflow_task_step", "mockplat_ai_workflow_steps",
                    ["task_id", "step_key"], unique=True)
    op.create_index("uk_ai_workflow_idempotency",
                    "mockplat_ai_workflow_steps", ["idempotency_key"], unique=True)
    op.create_index("ix_ai_workflow_step_claim", "mockplat_ai_workflow_steps",
                    ["task_id", "status", "lease_expires_at"])


def downgrade() -> None:
    op.drop_table("mockplat_ai_workflow_steps")
    op.drop_table("mockplat_ai_workflow_tasks")
