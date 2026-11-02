"""Persist the selected personal AI config per assistant conversation.

Revision ID: 0074
Revises: 0073
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mockplat_ai_conversations",
        sa.Column("selected_config_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("mockplat_ai_conversations", "selected_config_id")
