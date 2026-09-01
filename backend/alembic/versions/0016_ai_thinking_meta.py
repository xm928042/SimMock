"""0016: AI 配置思考模式探测结果（thinking_meta JSON）。

用户需求（2026-08-31）：首次使用时自动探测模型是否支持思考开关，
支持则写入结果并展示开关；不支持则不展示。探测失败不影响生成。

Revision ID: 0016
Revises: 0015
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("mockplat_ai_configs")}
    if "thinking_meta" not in cols:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("thinking_meta", sa.JSON(), nullable=True),
        )


def downgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("mockplat_ai_configs")}
    if "thinking_meta" in cols:
        op.drop_column("mockplat_ai_configs", "thinking_meta")
