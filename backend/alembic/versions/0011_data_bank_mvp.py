"""0011: 数据银行 MVP（数据源 / 操作资产 / 变量）+ example 前置步骤

数据银行 = Postman 变量管理器的增强版（2026-08-29 产品裁决 B12）：
- mockplat_data_sources      数据源连接配置（密码加密落库）
- mockplat_bank_operations   操作资产（db_query 只读 / http_request）
- mockplat_bank_variables    项目级手动变量（${vars.project.*}）
- mockplat_api_examples.pre_steps   渲染前按序引用银行操作的步骤列表

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMTEXT

# MEDIUMTEXT 是 MySQL 专用类型：声明处统一写 Text + with_variant(MEDIUMTEXT(),
# "mysql")（与 app/models 的写法逐字同形），MySQL 上编译为 MEDIUMTEXT。
# 2026-10-13 起应用自身存储只跑 MySQL，早先"双方言跑"的动因已消失。
_MT = sa.Text().with_variant(MEDIUMTEXT(), "mysql")

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    if "mockplat_data_sources" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "mockplat_data_sources",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("db_type", sa.String(20), nullable=False, server_default="mysql"),
            sa.Column("host", sa.String(255), nullable=False),
            sa.Column("port", sa.Integer(), nullable=False, server_default="3306"),
            sa.Column("database_name", sa.String(100), nullable=False),
            sa.Column("username", sa.String(100), nullable=False),
            sa.Column("password_enc", _MT, nullable=False),
            sa.Column("description", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "mockplat_bank_operations" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "mockplat_bank_operations",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("op_type", sa.String(20), nullable=False),
            sa.Column(
                "datasource_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_data_sources.id", ondelete="CASCADE"),
                nullable=True,
                index=True,
            ),
            sa.Column("sql_text", _MT, nullable=True),
            sa.Column("http_method", sa.String(10), nullable=True),
            sa.Column("http_url", sa.String(500), nullable=True),
            sa.Column("http_headers", sa.JSON(), nullable=True),
            sa.Column("http_body", sa.Text(), nullable=True),
            sa.Column("capture_rules", sa.JSON(), nullable=True),
            sa.Column("timeout_ms", sa.Integer(), nullable=False, server_default="5000"),
            sa.Column("max_rows", sa.Integer(), nullable=False, server_default="100"),
            sa.Column("description", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "mockplat_bank_variables" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "mockplat_bank_variables",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("value", sa.Text(), nullable=True),
            sa.Column("scope", sa.String(20), nullable=False, server_default="project"),
            sa.Column("description", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "pre_steps" not in _columns_of("mockplat_api_examples"):
        op.add_column(
            "mockplat_api_examples",
            sa.Column("pre_steps", sa.JSON(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "pre_steps" in _columns_of("mockplat_api_examples"):
        op.drop_column("mockplat_api_examples", "pre_steps")
    for table in (
        "mockplat_bank_variables",
        "mockplat_bank_operations",
        "mockplat_data_sources",
    ):
        if table in sa.inspect(bind).get_table_names():
            op.drop_table(table)
