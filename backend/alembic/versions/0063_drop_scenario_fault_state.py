"""移除场景/故障/有状态 Mock（WP6 回退）

Revision ID: 0063_drop_scenario
Revises: 0062
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0063 只支持 MySQL")


def upgrade() -> None:
    _require_mysql()
    op.drop_table("mockplat_counters")
    op.drop_column("mockplat_api_examples", "state_ops")
    op.drop_column("mockplat_api_examples", "fault_config")
    op.drop_column("mockplat_api_examples", "fault_type")
    op.drop_column("mockplat_api_examples", "scenario")
    op.drop_column("mockplat_projects", "scenario_header")
    op.drop_column("mockplat_projects", "active_scenario")


def downgrade() -> None:
    _require_mysql()
    op.add_column("mockplat_projects", sa.Column("active_scenario", sa.String(50), nullable=True))
    op.add_column(
        "mockplat_projects",
        sa.Column("scenario_header", sa.String(64), nullable=False, server_default="X-Mock-Scenario"),
    )
    op.add_column("mockplat_api_examples", sa.Column("scenario", sa.String(50), nullable=True))
    op.add_column(
        "mockplat_api_examples",
        sa.Column("fault_type", sa.String(20), nullable=False, server_default="none"),
    )
    op.add_column("mockplat_api_examples", sa.Column("fault_config", sa.JSON(), nullable=True))
    op.add_column("mockplat_api_examples", sa.Column("state_ops", sa.JSON(), nullable=True))
    op.create_table(
        "mockplat_counters",
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scenario", sa.String(50), nullable=False, server_default=""),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("project_id", "scenario", "name"),
    )
