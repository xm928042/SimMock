"""add audit_logs table

Revision ID: 0007a
Revises: 0007
Create Date: 2026-06-26
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import INTEGER as SQLITE_INTEGER

revision: str = "0007a"
down_revision: str = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mockplat_audit_logs",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(SQLITE_INTEGER(), "sqlite"),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(50), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("resource_type", sa.String(20), nullable=False),
        sa.Column("resource_id", sa.Integer(), nullable=True),
        sa.Column("resource_name", sa.String(200), nullable=True),
        sa.Column("snapshot_before", sa.JSON(), nullable=True),
        sa.Column("snapshot_after", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_project_id", "mockplat_audit_logs", ["project_id"])
    op.create_index("ix_audit_logs_created_at", "mockplat_audit_logs", ["created_at"])
    with op.batch_alter_table("mockplat_audit_logs") as batch_op:
        batch_op.create_foreign_key(
            "audit_logs_project_id_fkey",
            "mockplat_projects",
            ["project_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "audit_logs_user_id_fkey",
            "mockplat_users",
            ["user_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    op.drop_table("mockplat_audit_logs")
