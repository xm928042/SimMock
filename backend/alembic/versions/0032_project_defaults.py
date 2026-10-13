"""0032: projects 加默认源（AI 队列行 / 数据源）

Revision ID: 0032
Revises: 0031

- default_ai_binding_id(FK mockplat_ai_configs.id SET NULL, nullable)：
  项目默认 AI 源；助手源切换器默认选中位；失效回落队列
- default_datasource_id(FK mockplat_data_sources.id SET NULL, nullable)：
  项目默认数据源；SQL 助手默认选中位
- 仅 owner 可改（接口层校验，此处只加列）
"""
from alembic import op
import sqlalchemy as sa


revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    cols = _columns_of("mockplat_projects")
    if "default_ai_binding_id" not in cols:
        op.add_column(
            "mockplat_projects",
            sa.Column("default_ai_binding_id", sa.Integer(), nullable=True),
        )
        # FK 约束（失败不挡迁移：无 REFERENCES 权限的库会抛，走应用层级联；惯例见 0026）
        try:
            op.create_foreign_key(
                "fk_projects_default_ai_binding_id",
                "mockplat_projects", "mockplat_ai_configs",
                ["default_ai_binding_id"], ["id"], ondelete="SET NULL",
            )
        except Exception:
            pass
    cols = _columns_of("mockplat_projects")
    if "default_datasource_id" not in cols:
        op.add_column(
            "mockplat_projects",
            sa.Column("default_datasource_id", sa.Integer(), nullable=True),
        )
        try:
            op.create_foreign_key(
                "fk_projects_default_datasource_id",
                "mockplat_projects", "mockplat_data_sources",
                ["default_datasource_id"], ["id"], ondelete="SET NULL",
            )
        except Exception:
            pass


def downgrade() -> None:
    cols = _columns_of("mockplat_projects")
    if "default_datasource_id" in cols:
        # 先删 FK 再删列（惯例见 0026；MySQL 1828 否则卡住）
        try:
            op.drop_constraint("fk_projects_default_datasource_id",
                               "mockplat_projects", type_="foreignkey")
        except Exception:
            pass
        op.drop_column("mockplat_projects", "default_datasource_id")
    if "default_ai_binding_id" in cols:
        try:
            op.drop_constraint("fk_projects_default_ai_binding_id",
                               "mockplat_projects", type_="foreignkey")
        except Exception:
            pass
        op.drop_column("mockplat_projects", "default_ai_binding_id")
