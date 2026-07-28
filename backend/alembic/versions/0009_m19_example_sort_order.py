"""M19: example 增加 sort_order 字段（Stub 拖拽排序）

Revision ID: 0009
Revises: 0008
Create Date: 2026-07-09

背景：
- Stub 列表之前按 created_at 排序，无法支持用户自定义拖拽排序。
- 新增 sort_order 整数字段，值越小越靠前。
- 老数据 sort_order 默认 0，首次加载时前端会按 created_at 显示；
  用户拖拽一次后后端会批量写入 sort_order，之后即按 sort_order 排序。

字段：
- sort_order INT NOT NULL DEFAULT 0
"""
from alembic import op
import sqlalchemy as sa


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mockplat_api_examples",
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("mockplat_api_examples", "sort_order")
