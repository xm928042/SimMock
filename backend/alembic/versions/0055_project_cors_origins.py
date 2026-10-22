"""0055: 项目级 CORS 来源白名单。

Revision ID: 0055
Revises: 0054

仅 MySQL。`mockplat_projects.cors_origins` 存 JSON 数组（list[str] | NULL），
由 `ProjectCorsMiddleware` 在全局 CORSMiddleware 之前读取并处理 `/mock/*` 的
预检与简单请求。NULL/空数组 = 关闭（同源部署默认）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0055 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决）。"
        )


def upgrade() -> None:
    _require_mysql()
    op.add_column(
        "mockplat_projects",
        sa.Column("cors_origins", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    _require_mysql()
    op.drop_column("mockplat_projects", "cors_origins")
