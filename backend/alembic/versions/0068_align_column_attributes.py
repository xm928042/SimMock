"""列属性三方对齐：ai_configs.scope 默认值、14 列收紧为 NOT NULL、10 列补 ON UPDATE。

三条差异都是「alembic 建出来的库」与「mockapi_schema.sql 建出来的库」不一致，
而 ORM 模型站在 schema.sql 一侧（NOT NULL、scope='project'）：

1. ``mockplat_ai_configs.scope`` 的 server_default 是 0012 写下的废弃域值
   ``'public'``（正确域值是 ``system`` / ``project``），后续没有任何迁移修正。
2. 14 个 created_at / updated_at 列在 alembic 侧是 NULL，schema.sql 侧是
   ``NOT NULL DEFAULT CURRENT_TIMESTAMP`` —— 同一份代码，两条建库路径可空性不同。
3. 10 张表的 ``updated_at`` 在 schema.sql 侧带 ``ON UPDATE CURRENT_TIMESTAMP``，
   alembic 侧没有 —— 裸 SQL UPDATE 漏写 updated_at 时，两边行为不同。

收紧方向是安全的一侧：应用每个 INSERT 都显式带值（模型有 default=_utcnow），
NOT NULL 只是把「不该发生」的 NULL 变成显式失败。

Revision ID: 0068
Revises: 0067
Create Date: 2026-10-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None

# 需要从 NULL 收紧为 NOT NULL 的列（升级前会先把存量 NULL 回填成当前时间）。
_NOT_NULL_COLUMNS: dict[str, tuple[str, ...]] = {
    "mockplat_ai_configs": ("created_at", "updated_at"),
    "mockplat_ai_conversations": ("created_at", "updated_at"),
    "mockplat_ai_messages": ("created_at",),
    "mockplat_bank_operations": ("created_at", "updated_at"),
    "mockplat_bank_variables": ("created_at", "updated_at"),
    "mockplat_data_sources": ("created_at", "updated_at"),
    "mockplat_datasource_presets": ("created_at", "updated_at"),
    "mockplat_example_versions": ("created_at",),
}

# schema.sql 里这 10 张表的 updated_at 带 ON UPDATE CURRENT_TIMESTAMP。
# 模型不声明它（SQLAlchemy 没有干净的声明方式，声明了 autogenerate 会反复
# churn），所以这里直接写 DDL 对齐两条建库路径。
_ON_UPDATE_TABLES: tuple[str, ...] = (
    "mockplat_users",
    "mockplat_projects",
    "mockplat_apis",
    "mockplat_data_sources",
    "mockplat_datasource_presets",
    "mockplat_bank_operations",
    "mockplat_assets",
    "mockplat_bank_variables",
    "mockplat_ai_configs",
    "mockplat_ai_conversations",
)


def upgrade() -> None:
    # 1) scope 默认值：'public' 是 0012 的废弃域值。0035 已把历史 public 行
    #    转成 system（授权后可用），这里再兜一次底，然后改默认值。
    op.execute(
        "UPDATE mockplat_ai_configs SET scope = 'system' WHERE scope = 'public'"
    )
    op.alter_column(
        "mockplat_ai_configs",
        "scope",
        existing_type=sa.String(20),
        existing_nullable=False,
        server_default=sa.text("'project'"),
    )

    # 2) 14 列 NULL → NOT NULL（先回填，否则 ALTER 会因存量 NULL 失败）
    for table, columns in _NOT_NULL_COLUMNS.items():
        for column in columns:
            op.execute(
                f"UPDATE {table} SET {column} = CURRENT_TIMESTAMP "
                f"WHERE {column} IS NULL"
            )
            op.alter_column(
                table,
                column,
                existing_type=sa.DateTime(),
                existing_nullable=True,
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )

    # 3) updated_at 补 ON UPDATE CURRENT_TIMESTAMP
    for table in _ON_UPDATE_TABLES:
        op.execute(
            f"ALTER TABLE {table} MODIFY COLUMN updated_at DATETIME NOT NULL "
            "DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
        )

    # 4) audit_logs.created_at 反向差异：alembic 侧 NOT NULL 无默认值，
    #    schema.sql 侧「可空但有默认值」——两边都不完整。统一成
    #    NOT NULL DEFAULT CURRENT_TIMESTAMP（应用始终显式写值，默认值只兜底）。
    op.execute(
        "ALTER TABLE mockplat_audit_logs MODIFY COLUMN created_at DATETIME "
        "NOT NULL DEFAULT CURRENT_TIMESTAMP"
    )


def downgrade() -> None:
    """反向：去掉 ON UPDATE、放开可空性、scope 默认值回到 'public'。

    注意：升级时回填的 NULL 无法还原成 NULL（原值已丢失），降级只改列属性。
    """
    op.execute(
        "ALTER TABLE mockplat_audit_logs MODIFY COLUMN created_at DATETIME NOT NULL"
    )

    for table in _ON_UPDATE_TABLES:
        op.execute(
            f"ALTER TABLE {table} MODIFY COLUMN updated_at DATETIME NOT NULL "
            "DEFAULT CURRENT_TIMESTAMP"
        )

    for table, columns in _NOT_NULL_COLUMNS.items():
        for column in columns:
            op.alter_column(
                table,
                column,
                existing_type=sa.DateTime(),
                nullable=True,
                server_default=None,
            )

    op.alter_column(
        "mockplat_ai_configs",
        "scope",
        existing_type=sa.String(20),
        existing_nullable=False,
        server_default=sa.text("'public'"),
    )
