"""0030: ai_configs 加 follow_preset（活引用开关）

Revision ID: 0030
Revises: 0029

- follow_preset(BOOLEAN, NOT NULL, server_default=0)：True=活引用
  （地址/模型/协议/超时/代理跟随预设当前值，Key 仍用本行独存）；
  False=实例化快照（现状行为）。
- 存量行默认 False（快照语义不变）；新建默认 True 由接口层定（Q2），
  此处只保证列默认安全。
"""
from alembic import op
import sqlalchemy as sa


revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    if "follow_preset" not in _columns_of("mockplat_ai_configs"):
        op.add_column(
            "mockplat_ai_configs",
            sa.Column(
                "follow_preset",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )


def downgrade() -> None:
    if "follow_preset" in _columns_of("mockplat_ai_configs"):
        op.drop_column("mockplat_ai_configs", "follow_preset")
