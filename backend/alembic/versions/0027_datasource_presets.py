"""0027: 数据源预设表（与 AI 供应商预设对称，不存密码）

Revision ID: 0027
Revises: 0026
"""
from alembic import op
import sqlalchemy as sa


revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = inspector.get_table_names()
    if "mockplat_datasource_presets" not in tables:
        op.create_table(
            "mockplat_datasource_presets",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("db_type", sa.String(20), nullable=False,
                      server_default="mysql"),
            sa.Column("host", sa.String(255), nullable=False,
                      server_default="127.0.0.1"),
            sa.Column("port", sa.Integer(), nullable=True),
            sa.Column("database_name", sa.String(100), nullable=False,
                      server_default=""),
            sa.Column("username", sa.String(100), nullable=False,
                      server_default=""),
            sa.Column("is_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("remark", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    op.drop_table("mockplat_datasource_presets")
