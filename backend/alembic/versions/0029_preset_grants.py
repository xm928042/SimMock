"""0029: 预设授权关系表（AI 供应商 / 数据源对称）

Revision ID: 0029
Revises: 0028

- mockplat_ai_provider_grants：系统 AI 预设 → 项目的显式授权
  （Q1 显式授权：默认无资格，管理员逐项目授权）
- mockplat_datasource_preset_grants：系统数据源预设 → 项目授权（同构）
- is_enabled：暂停该项目授权（不断关系）；取消授权 = 删行
"""
from alembic import op
import sqlalchemy as sa


revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def _create_grant_table(table: str, ref_col: str, ref_table: str) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            ref_col,
            sa.Integer(),
            sa.ForeignKey(f"{ref_table}.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        # 暂停该项目的授权（不断关系）；False=该项目不可见/不可用此预设
        sa.Column(
            "is_enabled", sa.Boolean(), nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("granted_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            ref_col, "project_id",
            name=f"uk_{table}_ref_project",
        ),
    )


def upgrade() -> None:
    tables = _tables()
    if "mockplat_ai_provider_grants" not in tables:
        _create_grant_table(
            "mockplat_ai_provider_grants",
            "provider_id", "mockplat_ai_providers",
        )
    if "mockplat_datasource_preset_grants" not in tables:
        _create_grant_table(
            "mockplat_datasource_preset_grants",
            "preset_id", "mockplat_datasource_presets",
        )


def downgrade() -> None:
    tables = _tables()
    if "mockplat_datasource_preset_grants" in tables:
        op.drop_table("mockplat_datasource_preset_grants")
    if "mockplat_ai_provider_grants" in tables:
        op.drop_table("mockplat_ai_provider_grants")
