"""0015: 响应模板历史版本（查看/回滚，防修改丢数据）

产品需求（2026-08-31）：
- 模板每次变更记录快照（内容相同跳过），可查看与回滚
- 回滚也记版本（时间线完整），每模板保留最近 50 版

表：
- mockplat_example_versions  版本快照（example 级，version_no 每 example 自增）

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    if "mockplat_example_versions" not in _tables(op.get_bind()):
        op.create_table(
            "mockplat_example_versions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "example_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_api_examples.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("version_no", sa.Integer(), nullable=False),
            sa.Column("snapshot", sa.JSON(), nullable=False),
            sa.Column("source", sa.String(20), nullable=False, server_default="manual"),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("mockplat_users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "example_id", "version_no", name="uq_example_version_no"
            ),
        )


def downgrade() -> None:
    op.drop_table("mockplat_example_versions")
