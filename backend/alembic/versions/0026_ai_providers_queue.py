"""0026: 三级设置体系 - AI 供应商预设表 + 项目队列字段

Revision ID: 0026
Revises: 0025
"""
from alembic import op
import sqlalchemy as sa


revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = inspector.get_table_names()

    # 1. 新建供应商预设表（纯模板，不存 Key）
    if "mockplat_ai_providers" not in tables:
        op.create_table(
            "mockplat_ai_providers",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("api_format", sa.String(20), nullable=False,
                      server_default="openai_chat"),
            sa.Column("base_url", sa.String(500), nullable=False),
            sa.Column("model", sa.String(100), nullable=False),
            sa.Column("default_timeout_s", sa.Integer(), nullable=False,
                      server_default="60"),
            sa.Column("default_proxy_url", sa.String(500), nullable=True),
            sa.Column("is_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("remark", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    # 2. AI 配置加队列字段
    cols = [c["name"] for c in inspector.get_columns("mockplat_ai_configs")]
    if "provider_id" not in cols:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("provider_id", sa.Integer(), nullable=True),
        )
        # FK 约束（失败不挡迁移：无 REFERENCES 权限的库会抛，走应用层级联）
        try:
            op.create_foreign_key(
                "fk_ai_configs_provider_id",
                "mockplat_ai_configs", "mockplat_ai_providers",
                ["provider_id"], ["id"], ondelete="SET NULL",
            )
        except Exception:
            pass
        op.create_index("ix_mockplat_ai_configs_provider_id",
                        "mockplat_ai_configs", ["provider_id"])
    if "priority" not in cols:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("priority", sa.Integer(), nullable=True),
        )
    if "is_enabled" not in cols:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("is_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
        )

    # 3. 数据迁移：public 去重插预设；project 回填 provider_id + 队列字段
    conn = op.get_bind()
    # 先计数（审计要求：先 SELECT 计数再写）
    n_public = conn.execute(sa.text(
        "SELECT COUNT(*) FROM mockplat_ai_configs WHERE scope='public'"
    )).scalar() or 0
    n_project = conn.execute(sa.text(
        "SELECT COUNT(*) FROM mockplat_ai_configs WHERE scope='project'"
    )).scalar() or 0

    # public 按 base_url+model+api_format 去重 → 预设
    conn.execute(sa.text(
        """INSERT INTO mockplat_ai_providers
           (name, api_format, base_url, model, default_timeout_s,
            default_proxy_url, is_enabled, sort_order, remark)
           SELECT MIN(name), api_format, base_url, model,
                  COALESCE(MIN(timeout_s), 60), MIN(proxy_url),
                  1, 0, '由 0026 迁移自公共配置'
           FROM mockplat_ai_configs WHERE scope='public'
           GROUP BY base_url, model, api_format"""
    ))
    # project 行：provider_id 回填最相似预设（同三元组优先，否则 NULL 独立配置）
    conn.execute(sa.text(
        """UPDATE mockplat_ai_configs AS c
           SET provider_id = (
               SELECT p.id FROM mockplat_ai_providers AS p
               WHERE p.base_url = c.base_url
                 AND p.model = c.model
                 AND p.api_format = c.api_format
               LIMIT 1)
           WHERE c.scope='project'"""
    ))
    # 激活态 → 队列首位启用；非激活 → 禁用
    conn.execute(sa.text(
        "UPDATE mockplat_ai_configs SET is_enabled=1, priority=0 "
        "WHERE scope='project' AND is_active=1"
    ))
    conn.execute(sa.text(
        "UPDATE mockplat_ai_configs SET is_enabled=0 "
        "WHERE scope='project' AND (is_active=0 OR is_active IS NULL)"
    ))
    # project 行无 priority 的（is_active 非 1/0 异常值）兜底
    conn.execute(sa.text(
        "UPDATE mockplat_ai_configs SET priority=0 "
        "WHERE scope='project' AND priority IS NULL AND is_enabled=1"
    ))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = []
    try:
        cols = [c["name"] for c in inspector.get_columns("mockplat_ai_configs")]
    except Exception:
        pass
    if "provider_id" in cols:
        try:
            op.drop_constraint("fk_ai_configs_provider_id",
                               "mockplat_ai_configs", type_="foreignkey")
        except Exception:
            pass
        try:
            op.drop_index("ix_mockplat_ai_configs_provider_id",
                          table_name="mockplat_ai_configs")
        except Exception:
            pass
        op.drop_column("mockplat_ai_configs", "provider_id")
    if "priority" in cols:
        op.drop_column("mockplat_ai_configs", "priority")
    if "is_enabled" in cols:
        op.drop_column("mockplat_ai_configs", "is_enabled")
    op.drop_table("mockplat_ai_providers")
