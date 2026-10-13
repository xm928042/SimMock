"""users 增加 session_version 列（单点登录会话版本号）。

Revision ID: 0050
Revises: 0049

server_default="0" 而不是纯 NULL：这列 NOT NULL，存量行必须有个确定值；
且语义上「没被单点登录踢过」的版本就是 0，与 JWT 里 sv 缺失按 0 同口径。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision = "0049"


def upgrade() -> None:
    op.add_column(
        "mockplat_users",
        sa.Column("session_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("mockplat_users", "session_version")
