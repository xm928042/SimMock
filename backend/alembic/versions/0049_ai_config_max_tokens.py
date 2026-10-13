"""AI 配置增加 max_tokens 列（生成 token 预算，用户可配）。

Revision ID: 0049
Revises: 0048
Create Date: 2026-10-13

⚠️ 为什么是 NULL 默认而不是 server_default：这列的语义是「用户没配就用后端默认
   4000」，而 server_default 会把语义扭成「库里存着一个值」。两种做法在读取侧
   的行为差异是真实的（`settings.max_tokens or 4000` vs `settings.max_tokens`），
   所以这里刻意不设 server_default，存量行一律 NULL。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"


def upgrade() -> None:
    op.add_column(
        "mockplat_ai_configs",
        sa.Column("max_tokens", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("mockplat_ai_configs", "max_tokens")
