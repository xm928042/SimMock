"""0031: data_sources 加预设引用 + 跟随开关 + 启用开关

Revision ID: 0031
Revises: 0030

- preset_id(FK mockplat_datasource_presets.id SET NULL, nullable)：
  引用的系统预设；NULL=自建/已脱离
- follow_preset(BOOLEAN, NOT NULL, server_default=0)：True=活引用
  （连接参数跟随预设，密码仍本行独存且写一次）
- is_enabled(BOOLEAN, NOT NULL, server_default=1)：自建源启停；
  存量默认启用
"""
from alembic import op
import sqlalchemy as sa


revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    cols = _columns_of("mockplat_data_sources")
    if "preset_id" not in cols:
        op.add_column(
            "mockplat_data_sources",
            sa.Column("preset_id", sa.Integer(), nullable=True),
        )
        # FK 约束（失败不挡迁移：无 REFERENCES 权限的库会抛，走应用层级联；惯例见 0026）
        try:
            op.create_foreign_key(
                "fk_data_sources_preset_id",
                "mockplat_data_sources", "mockplat_datasource_presets",
                ["preset_id"], ["id"], ondelete="SET NULL",
            )
        except Exception:
            pass
        op.create_index("ix_mockplat_data_sources_preset_id",
                        "mockplat_data_sources", ["preset_id"])
    cols = _columns_of("mockplat_data_sources")
    if "follow_preset" not in cols:
        op.add_column(
            "mockplat_data_sources",
            sa.Column(
                "follow_preset",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )
    if "is_enabled" not in cols:
        op.add_column(
            "mockplat_data_sources",
            sa.Column(
                "is_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            ),
        )


def downgrade() -> None:
    cols = _columns_of("mockplat_data_sources")
    if "is_enabled" in cols:
        op.drop_column("mockplat_data_sources", "is_enabled")
    if "follow_preset" in cols:
        op.drop_column("mockplat_data_sources", "follow_preset")
    if "preset_id" in cols:
        # 先删 FK + 索引再删列（惯例见 0026；MySQL 1828 否则卡住）
        try:
            op.drop_constraint("fk_data_sources_preset_id",
                               "mockplat_data_sources", type_="foreignkey")
        except Exception:
            pass
        try:
            op.drop_index("ix_mockplat_data_sources_preset_id",
                          table_name="mockplat_data_sources")
        except Exception:
            pass
        op.drop_column("mockplat_data_sources", "preset_id")
