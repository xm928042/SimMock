"""0058: 模板断言与校验请求（WP9）。

Revision ID: 0058
Revises: 0057

- api_examples.assertions JSON：契约校验断言列表
- api_examples.test_request JSON：校验请求模板

仅 MySQL；downgrade 可逆（删列）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0058 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决）。"
        )


def upgrade() -> None:
    _require_mysql()
    op.add_column("mockplat_api_examples", sa.Column("assertions", sa.JSON(), nullable=True))
    op.add_column("mockplat_api_examples", sa.Column("test_request", sa.JSON(), nullable=True))


def downgrade() -> None:
    _require_mysql()
    op.drop_column("mockplat_api_examples", "test_request")
    op.drop_column("mockplat_api_examples", "assertions")
