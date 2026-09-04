"""0018: example 路由模式 + 路径参数匹配条件

- match_mode：all=全部条件同时满足（默认），any=任一条件满足。
  NOT NULL + server_default='all'，老数据自动为 all，行为不变。
- match_path_params：{"id": {"operator": "equalTo", "value": "123"}}，
  仅 template/regex 接口能提取 path_params，其它接口下恒为空。

Revision ID: 0018
Revises: 0017
"""
from alembic import op
import sqlalchemy as sa


revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    cols = _columns_of("mockplat_api_examples")
    if "match_mode" not in cols:
        op.add_column(
            "mockplat_api_examples",
            sa.Column(
                "match_mode",
                sa.String(8),
                nullable=False,
                server_default="all",
            ),
        )
    if "match_path_params" not in cols:
        op.add_column(
            "mockplat_api_examples",
            sa.Column("match_path_params", sa.JSON(), nullable=True),
        )


def downgrade() -> None:
    cols = _columns_of("mockplat_api_examples")
    if "match_path_params" in cols:
        op.drop_column("mockplat_api_examples", "match_path_params")
    if "match_mode" in cols:
        op.drop_column("mockplat_api_examples", "match_mode")
