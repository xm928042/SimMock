"""项目协作评论（WP10）

Revision ID: 0061_comments
Revises: 0060_ai_usage
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision = "0060_ai_usage"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0061 只支持 MySQL")


def upgrade() -> None:
    _require_mysql()
    op.create_table(
        "mockplat_comments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("api_id", sa.Integer(), sa.ForeignKey("mockplat_apis.id", ondelete="CASCADE"), nullable=True),
        sa.Column("example_id", sa.Integer(), sa.ForeignKey("mockplat_api_examples.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("mockplat_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_mockplat_comments_project_id", "mockplat_comments", ["project_id"])


def downgrade() -> None:
    _require_mysql()
    op.drop_table("mockplat_comments")
