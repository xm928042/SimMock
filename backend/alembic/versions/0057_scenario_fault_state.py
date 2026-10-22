"""0057: 场景、故障注入与有状态 Mock。

Revision ID: 0057
Revises: 0056

- projects.active_scenario / scenario_header
- api_examples.scenario / fault_type / fault_config / state_ops
- mockplat_counters（有状态计数器，复合主键）

仅 MySQL；downgrade 可逆（删列/删表）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0057 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决）。"
        )


def upgrade() -> None:
    _require_mysql()
    op.add_column("mockplat_projects", sa.Column("active_scenario", sa.String(50), nullable=True))
    op.add_column(
        "mockplat_projects",
        sa.Column(
            "scenario_header", sa.String(64), nullable=False,
            server_default="X-Mock-Scenario",
        ),
    )
    op.add_column("mockplat_api_examples", sa.Column("scenario", sa.String(50), nullable=True))
    op.add_column(
        "mockplat_api_examples",
        sa.Column(
            "fault_type", sa.String(20), nullable=False, server_default="none",
        ),
    )
    op.add_column("mockplat_api_examples", sa.Column("fault_config", sa.JSON(), nullable=True))
    op.add_column("mockplat_api_examples", sa.Column("state_ops", sa.JSON(), nullable=True))
    op.create_table(
        "mockplat_counters",
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("scenario", sa.String(50), nullable=False, server_default=""),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["mockplat_projects.id"], ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("project_id", "scenario", "name"),
    )


def downgrade() -> None:
    _require_mysql()
    op.drop_table("mockplat_counters")
    op.drop_column("mockplat_api_examples", "state_ops")
    op.drop_column("mockplat_api_examples", "fault_config")
    op.drop_column("mockplat_api_examples", "fault_type")
    op.drop_column("mockplat_api_examples", "scenario")
    op.drop_column("mockplat_projects", "scenario_header")
    op.drop_column("mockplat_projects", "active_scenario")
