"""0013: AI 助手会话化（历史记录 + 会话式修复）

产品需求（2026-08-30）：
- 每次 AI 辅助请求落历史，方便回看与继续使用
- AI 回复带语法解释（为什么这么写），帮助用户判断正确性
- 会话可继续：AI 给的语法错了，用户在同一会话里反馈让 AI 修复

表：
- mockplat_ai_conversations  会话（项目级，kind=template/sql）
- mockplat_ai_messages       消息（role=user/assistant；meta 存校验结果与语法解释）

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMTEXT

_MT = sa.Text().with_variant(MEDIUMTEXT(), "mysql")

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    tables = _tables(op.get_bind())
    if "mockplat_ai_conversations" not in tables:
        op.create_table(
            "mockplat_ai_conversations",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("kind", sa.String(20), nullable=False, server_default="template"),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "mockplat_ai_messages" not in tables:
        op.create_table(
            "mockplat_ai_messages",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "conversation_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_ai_conversations.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("role", sa.String(20), nullable=False),
            sa.Column("content", _MT, nullable=False),
            sa.Column("meta", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    tables = _tables(op.get_bind())
    if "mockplat_ai_messages" in tables:
        op.drop_table("mockplat_ai_messages")
    if "mockplat_ai_conversations" in tables:
        op.drop_table("mockplat_ai_conversations")
