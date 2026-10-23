"""M2-C: add api_examples table

Revision ID: 0004
Revises: 0003
Create Date: 2026-06-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mockplat_api_examples",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "api_id",
            sa.Integer,
            sa.ForeignKey("mockplat_apis.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "name", sa.String(100), nullable=False, server_default="默认响应"
        ),
        sa.Column("match_headers", sa.JSON, nullable=True),
        sa.Column("match_query", sa.JSON, nullable=True),
        sa.Column("status_code", sa.Integer, nullable=False, server_default="200"),
        sa.Column("response_headers", sa.JSON, nullable=True),
        sa.Column("response_body", sa.Text, nullable=True),
        sa.Column(
            "response_delay", sa.Integer, nullable=False, server_default="0"
        ),
        sa.Column(
            "is_default", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index("ix_api_examples_api_id", "mockplat_api_examples", ["api_id"])


def downgrade() -> None:
    # api_id 上有 FK（0004 upgrade 建表时内联），MySQL 1553 禁止先单独删它
    # 依赖的索引；直接 drop_table 会连同索引/外键一起清掉。
    op.drop_table("mockplat_api_examples")
