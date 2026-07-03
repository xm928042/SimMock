"""M2-A: add directories table

Revision ID: 0002
Revises: 0001
Create Date: 2026-06-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mockplat_directories",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer,
            sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_id", sa.Integer, nullable=False, server_default="0"),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_directories_project_id", "mockplat_directories", ["project_id"]
    )
    op.create_index(
        "ix_directories_parent_id", "mockplat_directories", ["parent_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_directories_parent_id", table_name="mockplat_directories")
    op.drop_index("ix_directories_project_id", table_name="mockplat_directories")
    op.drop_table("mockplat_directories")
