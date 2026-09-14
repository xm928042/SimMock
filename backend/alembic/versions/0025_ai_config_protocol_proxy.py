"""0025: AI 配置新增协议类型（api_format）与配置级出口代理（proxy_url）

Revision ID: 0025
Revises: 0024
"""
from alembic import op
import sqlalchemy as sa


revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = [c["name"] for c in inspector.get_columns("mockplat_ai_configs")]
    if "api_format" not in cols:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("api_format", sa.String(20), nullable=False,
                      server_default="openai_chat"),
        )
    if "proxy_url" not in cols:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("proxy_url", sa.String(500), nullable=True),
        )


def downgrade() -> None:
    op.drop_column("mockplat_ai_configs", "proxy_url")
    op.drop_column("mockplat_ai_configs", "api_format")
