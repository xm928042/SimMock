"""0019: users 表加 must_change_password（REQ-035 首登强制改密）

Revision ID: 0019
Revises: 0018
"""
from alembic import op
import sqlalchemy as sa


revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    if "must_change_password" not in _columns_of("mockplat_users"):
        op.add_column(
            "mockplat_users",
            sa.Column(
                "must_change_password",
                sa.Boolean(),
                nullable=False,
                server_default="0",
            ),
        )


def downgrade() -> None:
    if "must_change_password" in _columns_of("mockplat_users"):
        op.drop_column("mockplat_users", "must_change_password")
