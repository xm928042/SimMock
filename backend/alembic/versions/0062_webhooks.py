"""项目 Webhook（WP10）

Revision ID: 0062_webhooks
Revises: 0061_comments
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0062 只支持 MySQL")


def upgrade() -> None:
    _require_mysql()
    op.create_table(
        "mockplat_webhooks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=True),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_mockplat_webhooks_project_id", "mockplat_webhooks", ["project_id"])


def downgrade() -> None:
    _require_mysql()
    op.drop_table("mockplat_webhooks")
