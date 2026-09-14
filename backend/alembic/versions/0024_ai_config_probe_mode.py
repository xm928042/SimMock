"""0024: AI 配置新增连通测试探测方式开关（probe_mode，默认 auto）

Revision ID: 0024
Revises: 0023
"""
from alembic import op
import sqlalchemy as sa


revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = [c["name"] for c in inspector.get_columns("mockplat_ai_configs")]
    if "probe_mode" in cols:
        return
    op.add_column(
        "mockplat_ai_configs",
        sa.Column("probe_mode", sa.String(10), nullable=False, server_default="auto"),
    )


def downgrade() -> None:
    op.drop_column("mockplat_ai_configs", "probe_mode")
