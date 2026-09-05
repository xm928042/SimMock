"""0020: projects 表加 log_retention_days（REQ-023 日志保留期）

Revision ID: 0020
Revises: 0019
"""
from alembic import op
import sqlalchemy as sa


revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    if "log_retention_days" not in _columns_of("mockplat_projects"):
        op.add_column(
            "mockplat_projects",
            sa.Column("log_retention_days", sa.Integer(), nullable=True),
        )


def downgrade() -> None:
    if "log_retention_days" in _columns_of("mockplat_projects"):
        op.drop_column("mockplat_projects", "log_retention_days")
