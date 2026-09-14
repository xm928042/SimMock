"""0028: projects 表加 is_disabled（项目禁用开关）

Revision ID: 0028
Revises: 0027

- is_disabled(BOOLEAN, NOT NULL, server_default=0)
    禁用后 Mock 引擎返回 503（管理端照常可用，随时可重新启用）；
    与物理删除不同，禁用保留全部数据。旧数据默认全部启用。
"""
from alembic import op
import sqlalchemy as sa


revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    if "is_disabled" not in _columns_of("mockplat_projects"):
        op.add_column(
            "mockplat_projects",
            sa.Column(
                "is_disabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )


def downgrade() -> None:
    if "is_disabled" in _columns_of("mockplat_projects"):
        op.drop_column("mockplat_projects", "is_disabled")
