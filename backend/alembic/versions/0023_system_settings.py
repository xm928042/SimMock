"""0023: 系统设置键值表（管理员可配全局开关，首项 AI 私网放行）

Revision ID: 0023
Revises: 0022
"""
from alembic import op
import sqlalchemy as sa


revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "mockplat_system_settings" in inspector.get_table_names():
        return
    op.create_table(
        "mockplat_system_settings",
        sa.Column("key", sa.String(100), primary_key=True),
        # 不能给 sa.Text() 加 server_default：MySQL 报 1101
        # 「BLOB, TEXT, GEOMETRY or JSON column 'value' can't have a default value」，
        # 整条迁移链在 MySQL 上从 0023 就断了（当年 SQLite 基线不校验这条，故长期没被发现）。
        # 与 ORM（models/system_setting.py:26 的 default=""，Python 侧默认值）和
        # mockapi_schema.sql（`value` text NOT NULL，无 DEFAULT）对齐。
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("mockplat_system_settings")
