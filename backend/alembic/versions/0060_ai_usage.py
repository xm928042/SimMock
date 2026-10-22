"""AI 用量记账与单价（WP8）

Revision ID: 0060_ai_usage
Revises: 0059_fallback_upstream
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0060_ai_usage"
down_revision = "0059"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0060_ai_usage 只支持 MySQL")


def upgrade() -> None:
    _require_mysql()
    op.add_column("mockplat_ai_configs", sa.Column("input_price_per_1m", sa.Numeric(12, 6), nullable=True))
    op.add_column("mockplat_ai_configs", sa.Column("output_price_per_1m", sa.Numeric(12, 6), nullable=True))
    op.create_table(
        "mockplat_ai_usage",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("mockplat_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("ai_config_id", sa.Integer(), sa.ForeignKey("mockplat_ai_configs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("model", sa.String(100), nullable=False, server_default=""),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_mockplat_ai_usage_project_id", "mockplat_ai_usage", ["project_id"])
    op.create_index("ix_mockplat_ai_usage_created_at", "mockplat_ai_usage", ["created_at"])


def downgrade() -> None:
    _require_mysql()
    op.drop_table("mockplat_ai_usage")
    op.drop_column("mockplat_ai_configs", "output_price_per_1m")
    op.drop_column("mockplat_ai_configs", "input_price_per_1m")
