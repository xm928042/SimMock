"""0034: 预设托管 Key + 用户级授权表

Revision ID: 0034
Revises: 0033

- mockplat_ai_providers 加 api_key_enc(TEXT, NULL)：托管 Key（secret_box 加密，
  读接口永不回显）。为空=纯模板（项目自填 Key）；非空=托管可用
  （项目活引用免填 Key）。存量行 NULL（纯模板语义不变）。
- 新建 mockplat_ai_provider_user_grants：(provider_id, project_id, user_id)
  三元 UK；三 FK 均 CASCADE；granted_by NOT NULL + FK users。
"""
from alembic import op
import sqlalchemy as sa


revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def _tables() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def upgrade() -> None:
    if "api_key_enc" not in _columns_of("mockplat_ai_providers"):
        op.add_column(
            "mockplat_ai_providers",
            sa.Column("api_key_enc", sa.Text(), nullable=True),
        )
    if "mockplat_ai_provider_user_grants" not in _tables():
        op.create_table(
            "mockplat_ai_provider_user_grants",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "provider_id",
                sa.Integer(),
                sa.ForeignKey(
                    "mockplat_ai_providers.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey(
                    "mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "granted_by",
                sa.Integer(),
                sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "provider_id", "project_id", "user_id",
                name="uk_ai_provider_user_grants_triple",
            ),
        )


def downgrade() -> None:
    if "mockplat_ai_provider_user_grants" in _tables():
        op.drop_table("mockplat_ai_provider_user_grants")
    if "api_key_enc" in _columns_of("mockplat_ai_providers"):
        op.drop_column("mockplat_ai_providers", "api_key_enc")
