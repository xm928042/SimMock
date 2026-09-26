"""0038: AI 超时默认 60→180 秒（思考模型首 token 慢）

Revision ID: 0038
Revises: 0037

只改 mockplat_ai_configs.timeout_s 列 DEFAULT（60→180），不碰存量行值：
- ORM（ai_config.py）、SETTING_DEFS、config、建载荷默认值同步改为 180。
- ai_default_provider_id 功能删除：SETTING_DEFS 去项 + 解析链去层；
  库内残留行保留（读路径按注册表渲染，未知 key 自动忽略），不删用户数据。

downgrade：列 DEFAULT 回 60（存量行值不动；残留行同样不动）。
"""

from alembic import op
import sqlalchemy as sa


revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def _is_mysql() -> bool:
    return op.get_bind().dialect.name == "mysql"


def upgrade() -> None:
    if not _is_mysql():
        return
    op.alter_column(
        "mockplat_ai_configs",
        "timeout_s",
        server_default="180",
        existing_type=sa.Integer(),
        existing_nullable=False,
    )


def downgrade() -> None:
    if not _is_mysql():
        return
    op.alter_column(
        "mockplat_ai_configs",
        "timeout_s",
        server_default="60",
        existing_type=sa.Integer(),
        existing_nullable=False,
    )
