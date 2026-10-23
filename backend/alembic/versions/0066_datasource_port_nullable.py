"""数据源 port 允许 NULL（SQLite 无端口语义）

Revision ID: 0066_datasource_port_nullable
Revises: 0065
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0066 只支持 MySQL")


def upgrade() -> None:
    _require_mysql()
    # 0011 建表时 port NOT NULL DEFAULT 3306，但模型与 mockapi_schema.sql 都是
    # nullable：SQLite 数据源按语义不填 port，ORM 显式写 NULL 会撞 1048 → 500。
    # 统一到模型口径；MySQL/PG/Redis 仍有应用层默认值，不受影响。
    op.alter_column(
        "mockplat_data_sources",
        "port",
        existing_type=sa.Integer(),
        nullable=True,
        server_default=None,
    )


def downgrade() -> None:
    _require_mysql()
    # 回退到 NOT NULL 前先给 SQLite 行补一个端口，否则 ALTER 会失败。
    op.execute(
        "UPDATE mockplat_data_sources SET port = 3306 WHERE port IS NULL"
    )
    op.alter_column(
        "mockplat_data_sources",
        "port",
        existing_type=sa.Integer(),
        nullable=False,
        server_default="3306",
    )
