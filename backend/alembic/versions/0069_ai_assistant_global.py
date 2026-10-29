"""AI 助手统一入口 P1：全局会话、消息上下文、个人可用 AI 配置、用量项目可空。

Revision ID: 0069
Revises: 0068
Create Date: 2026-10-29

设计：docs/superpowers/specs/2026-10-29-ai-assistant-unified-entry-design.md
- AIConversation.project_id 可空 + user_id + scope（M8）
- AIMessage.context / ai_config_id（D19：每条消息记录实际使用的配置）
- users.default_ai_config_id（M16；纯 Integer 指针，不建 FK —— 否则
  users → ai_configs → projects → users 成环）
- ai_configs.allow_personal_use（M17）
- ai_usage.project_id 可空（M18）
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "mockplat_ai_conversations", "project_id",
        existing_type=sa.Integer(), existing_nullable=False, nullable=True,
    )
    op.add_column(
        "mockplat_ai_conversations",
        sa.Column("user_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_mockplat_ai_conversations_user_id",
        "mockplat_ai_conversations", ["user_id"],
    )
    op.add_column(
        "mockplat_ai_conversations",
        sa.Column(
            "scope", sa.String(20), nullable=False,
            server_default=sa.text("'project'"),
        ),
    )
    op.add_column(
        "mockplat_ai_messages", sa.Column("context", sa.JSON(), nullable=True),
    )
    op.add_column(
        "mockplat_ai_messages", sa.Column("ai_config_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "mockplat_users", sa.Column("default_ai_config_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "mockplat_ai_configs",
        sa.Column(
            "allow_personal_use", sa.Boolean(), nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.alter_column(
        "mockplat_ai_usage", "project_id",
        existing_type=sa.Integer(), existing_nullable=False, nullable=True,
    )


def downgrade() -> None:
    # 降级会丢全局会话与无项目用量——这是收回「全局动作」能力的代价，
    # 不先清掉就无法把 project_id 收紧回 NOT NULL。
    op.execute(
        "DELETE FROM mockplat_ai_messages WHERE conversation_id IN "
        "(SELECT id FROM mockplat_ai_conversations WHERE scope = 'global')"
    )
    op.execute("DELETE FROM mockplat_ai_conversations WHERE scope = 'global'")
    op.execute("DELETE FROM mockplat_ai_usage WHERE project_id IS NULL")
    op.alter_column(
        "mockplat_ai_usage", "project_id",
        existing_type=sa.Integer(), existing_nullable=True, nullable=False,
    )
    op.drop_column("mockplat_ai_configs", "allow_personal_use")
    op.drop_column("mockplat_users", "default_ai_config_id")
    op.drop_column("mockplat_ai_messages", "ai_config_id")
    op.drop_column("mockplat_ai_messages", "context")
    op.drop_column("mockplat_ai_conversations", "scope")
    op.drop_index(
        "ix_mockplat_ai_conversations_user_id",
        table_name="mockplat_ai_conversations",
    )
    op.drop_column("mockplat_ai_conversations", "user_id")
    op.alter_column(
        "mockplat_ai_conversations", "project_id",
        existing_type=sa.Integer(), existing_nullable=True, nullable=False,
    )
