"""0012: 数据银行 AI 供应商配置（CC-switch 式多配置 + 激活切换）

AI 助手配置迁入数据库（数据银行 → AI 配置 Tab 管理）：
- mockplat_ai_configs：scope(public/project) + name/base_url/api_key_enc/
  model/timeout_s/is_active/remark
- 生效优先级：项目激活配置 > 公共激活配置 > 环境变量兜底
- api_key 加密落库（secret_box），接口不回显

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    if "mockplat_ai_configs" not in _tables(op.get_bind()):
        op.create_table(
            "mockplat_ai_configs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("scope", sa.String(20), nullable=False, server_default="public", index=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=True,
                index=True,
            ),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("base_url", sa.String(500), nullable=False),
            sa.Column("api_key_enc", sa.Text(), nullable=False),
            sa.Column("model", sa.String(100), nullable=False),
            sa.Column("timeout_s", sa.Integer(), nullable=False, server_default="60"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("remark", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    if "mockplat_ai_configs" in _tables(op.get_bind()):
        op.drop_table("mockplat_ai_configs")
