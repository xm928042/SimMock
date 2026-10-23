"""移除模板断言/校验请求（WP9 回退）

Revision ID: 0064_drop_assertions
Revises: 0063
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0064 只支持 MySQL")


def upgrade() -> None:
    _require_mysql()
    op.drop_column("mockplat_api_examples", "test_request")
    op.drop_column("mockplat_api_examples", "assertions")


def downgrade() -> None:
    _require_mysql()
    op.add_column("mockplat_api_examples", sa.Column("assertions", sa.JSON(), nullable=True))
    op.add_column("mockplat_api_examples", sa.Column("test_request", sa.JSON(), nullable=True))
