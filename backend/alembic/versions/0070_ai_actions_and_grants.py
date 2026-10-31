"""AI 助手统一入口 P2/P3：代办授权表 + 代办动作表。

Revision ID: 0070
Revises: 0069
Create Date: 2026-10-30

设计：docs/superpowers/specs/2026-10-29-ai-assistant-unified-entry-design.md §7
计划：docs/superpowers/plans/2026-10-30-ai-assistant-p2-p3-implementation.md Task 2

- mockplat_ai_capability_grants（§7.2）：user × conversation × project ×
  capability × action 的授权记录；delete 不落库（D8），会话删除即失效（M5）。
- mockplat_ai_actions：一次代办的完整生命周期（状态机 grant → proposal →
  confirm_request → applied / error，applied 可 undone 一次）；载荷摘要 +
  白名单载荷 + before/after 快照供撤销与审计对账（§7.3/§7.6）。

两表的级联 FK **按建库路径决定**：alembic 库（既有表已有外键）建出同构
FK；schema.sql 建的生产库是零外键契约（共享库账号可能没有 REFERENCES
权限），不建 FK，由应用层 cascade 保证——与全库其余表一致。判据见
``_db_has_fks``。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None


def _db_has_fks() -> bool:
    """按建库路径决定是否建外键。

    schema.sql 建的生产库是**零外键契约**（共享库账号可能没有 REFERENCES
    权限）；alembic 建的库有外键。看既有 ``mockplat_*`` 表是否已有任意外键
    即可区分，比 ``SHOW GRANTS`` 可移植。0068/0069 不建外键，所以旧脚本库
    走到这里仍然是零外键。
    """
    return bool(op.get_bind().execute(sa.text(
        "SELECT 1 FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME LIKE 'mockplat_%' "
        "AND REFERENCED_TABLE_NAME IS NOT NULL LIMIT 1")).first())


def upgrade() -> None:
    has_fks = _db_has_fks()

    def _col(name, type_, *, fk=None, ondelete=None, **kw):
        """零外键部署上不把 ForeignKey 挂到列上（否则 CREATE TABLE 1142）。"""
        args = [type_]
        if has_fks and fk:
            args.append(sa.ForeignKey(fk, ondelete=ondelete))
        return sa.Column(name, *args, **kw)

    op.create_table(
        "mockplat_ai_capability_grants",
        sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
        _col("user_id", sa.Integer(),
             fk="mockplat_users.id", ondelete="CASCADE", nullable=False),
        _col("conversation_id", sa.Integer(),
             fk="mockplat_ai_conversations.id", ondelete="CASCADE",
             nullable=False),
        _col("project_id", sa.Integer(),
             fk="mockplat_projects.id", ondelete="CASCADE", nullable=True),
        sa.Column("capability", sa.String(50), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_mockplat_ai_capability_grants_user_id",
        "mockplat_ai_capability_grants", ["user_id"],
    )
    op.create_index(
        "ix_mockplat_ai_capability_grants_conversation_id",
        "mockplat_ai_capability_grants", ["conversation_id"],
    )
    op.create_index(
        "ix_mockplat_ai_capability_grants_project_id",
        "mockplat_ai_capability_grants", ["project_id"],
    )

    op.create_table(
        "mockplat_ai_actions",
        sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
        _col("user_id", sa.Integer(),
             fk="mockplat_users.id", ondelete="CASCADE", nullable=False),
        _col("conversation_id", sa.Integer(),
             fk="mockplat_ai_conversations.id", ondelete="CASCADE",
             nullable=False),
        _col("project_id", sa.Integer(),
             fk="mockplat_projects.id", ondelete="CASCADE", nullable=True),
        sa.Column("capability", sa.String(50), nullable=False),
        sa.Column("action_type", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("target_type", sa.String(30), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.Column("payload_digest", sa.String(64), nullable=False, server_default=""),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("snapshot_before", sa.JSON(), nullable=True),
        sa.Column("snapshot_after", sa.JSON(), nullable=True),
        sa.Column(
            "applied_at", sa.DateTime(timezone=True), nullable=True,
        ),
        sa.Column(
            "undone_at", sa.DateTime(timezone=True), nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_mockplat_ai_actions_user_id", "mockplat_ai_actions", ["user_id"],
    )
    op.create_index(
        "ix_mockplat_ai_actions_conversation_id",
        "mockplat_ai_actions", ["conversation_id"],
    )
    op.create_index(
        "ix_mockplat_ai_actions_project_id", "mockplat_ai_actions", ["project_id"],
    )
    op.create_index(
        "ix_mockplat_ai_actions_target_id", "mockplat_ai_actions", ["target_id"],
    )
    op.create_index(
        "ix_mockplat_ai_actions_payload_digest",
        "mockplat_ai_actions", ["payload_digest"],
    )
    op.create_index(
        "ix_mockplat_ai_actions_conv_target",
        "mockplat_ai_actions",
        ["conversation_id", "target_type", "target_id"],
    )


def downgrade() -> None:
    # 降级即收回 P2/P3 的授权与动作记录——授权没了会话重新问即可（安全侧
    # 保守：宁可多问一次，不残留旧授权）。
    # 直接 drop_table：MySQL 的 FK 依赖单列索引（1553），先 drop 索引会撞
    # 「needed in a foreign key constraint」——drop 表时 FK 与索引一起消。
    op.drop_table("mockplat_ai_actions")
    op.drop_table("mockplat_ai_capability_grants")
