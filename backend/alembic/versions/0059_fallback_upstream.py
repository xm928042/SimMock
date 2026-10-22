"""0059: 未命中透传与录制（WP7）。

Revision ID: 0059
Revises: 0058

- projects.fallback_upstream JSON / record_misses BOOL
- api_examples.is_recorded BOOL

仅 MySQL；downgrade 可逆。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0059 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决）。"
        )


def upgrade() -> None:
    _require_mysql()
    op.add_column("mockplat_projects", sa.Column("fallback_upstream", sa.JSON(), nullable=True))
    op.add_column(
        "mockplat_projects",
        sa.Column("record_misses", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mockplat_api_examples",
        sa.Column("is_recorded", sa.Boolean(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    _require_mysql()
    op.drop_column("mockplat_api_examples", "is_recorded")
    op.drop_column("mockplat_projects", "record_misses")
    op.drop_column("mockplat_projects", "fallback_upstream")
