"""M20: 用户禁用状态 - users 表追加 is_disabled 列

Revision ID: 0017
Revises: 0016
Create Date: 2026-09-04

- is_disabled(BOOLEAN, NOT NULL, server_default=0)
    被禁用的账号无法登录（登录接口直接拒绝），已签发的 token 在
    get_current_user 鉴权时失效；与物理删除不同，禁用保留用户及
    关联数据，可随时启用恢复。旧数据默认全部启用。
"""
from alembic import op
import sqlalchemy as sa


revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mockplat_users",
        sa.Column(
            "is_disabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )


def downgrade() -> None:
    op.drop_column("mockplat_users", "is_disabled")
