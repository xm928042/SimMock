"""M2-B: add apis table

Revision ID: 0003
Revises: 0002
Create Date: 2026-06-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mockplat_apis",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer,
            sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "directory_id", sa.Integer, nullable=False, server_default="0"
        ),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("path", sa.String(255), nullable=False),
        sa.Column(
            "match_type", sa.String(20), nullable=False, server_default="exact"
        ),
        sa.Column("priority", sa.Integer, nullable=False, server_default="0"),
        sa.Column("name", sa.String(100), nullable=True),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index("ix_apis_project_id", "mockplat_apis", ["project_id"])
    op.create_index("ix_apis_directory_id", "mockplat_apis", ["directory_id"])
    op.create_index(
        "idx_project_method_path", "mockplat_apis", ["project_id", "method", "path"]
    )


def downgrade() -> None:
    op.drop_index("idx_project_method_path", table_name="mockplat_apis")
    op.drop_index("ix_apis_directory_id", table_name="mockplat_apis")
    op.drop_index("ix_apis_project_id", table_name="mockplat_apis")
    op.drop_table("mockplat_apis")
