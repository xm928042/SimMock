"""add audit_logs table

Revision ID: 0007a
Revises: 0007
Create Date: 2026-06-26
"""
from alembic import op
import sqlalchemy as sa

revision: str = "0007a"
down_revision: str = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mockplat_audit_logs",
        # BIGINT AUTO_INCREMENT（原先的 with_variant(SQLITE_INTEGER) 已删，
        # 应用自身存储只支持 MySQL，2026-10-13 裁决）。
        sa.Column(
            "id",
            sa.BigInteger(),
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
    # 裸 op.create_foreign_key 与 batch_alter_table 在 MySQL 上等价：batch 的
    # recreate="auto" 只在方言不支持 ADD CONSTRAINT（SQLite）时才重建表，MySQL
    # 支持，所以两者产出的 DDL 逐字相同（实测见 tests/test_migrations.py 与
    # DDL 归一化比对）。SQLite 分支已随应用自身存储退场（2026-10-13）。
    op.create_foreign_key(
        "audit_logs_project_id_fkey",
        "mockplat_audit_logs",
        "mockplat_projects",
        ["project_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "audit_logs_user_id_fkey",
        "mockplat_audit_logs",
        "mockplat_users",
        ["user_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_table("mockplat_audit_logs")
