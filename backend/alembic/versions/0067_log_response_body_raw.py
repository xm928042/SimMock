"""request_logs 增加未脱敏响应体副本，供「一键录成 Stub」使用。

Revision ID: 0067
Revises: 0066
Create Date: 2026-10-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mockplat_request_logs",
        sa.Column(
            "response_body_raw",
            sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql"),
            nullable=True,
            comment="未脱敏响应体，仅供服务端录制 Stub；API 不返回该列",
        ),
    )


def downgrade() -> None:
    op.drop_column("mockplat_request_logs", "response_body_raw")
