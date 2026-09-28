"""ai_conversations 加 op_id（草稿试运行/AI 面板需要按操作查会话）

Revision ID: 0040
Revises: 0039
"""
from alembic import op
import sqlalchemy as sa

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

_FK_NAME = "fk_ai_conversations_op_id"


def upgrade() -> None:
    # 可空列：MySQL 8.0.12+ 走 ALGORITHM=INSTANT（近乎无锁）；
    # 但 ADD INDEX 是 INPLACE，会拿短暂的元数据排他锁。本表行数极小可接受。
    op.add_column("mockplat_ai_conversations", sa.Column(
        "op_id", sa.Integer(), nullable=True))
    op.create_index("ix_mockplat_ai_conversations_op_id",
                    "mockplat_ai_conversations", ["op_id"])
    # FK 约束（以模型 ForeignKey(ondelete=CASCADE) 为准；SQLite 不强制，
    # 失败不挡迁移；惯例见 0031）。
    try:
        op.create_foreign_key(
            _FK_NAME,
            "mockplat_ai_conversations", "mockplat_bank_operations",
            ["op_id"], ["id"], ondelete="CASCADE",
        )
    except Exception:
        pass


def downgrade() -> None:
    # MySQL 要求先删 FK 约束再删列；约束不存在（如 SQLite 路径）则跳过。
    try:
        op.drop_constraint(_FK_NAME, "mockplat_ai_conversations",
                           type_="foreignkey")
    except Exception:
        pass
    op.drop_index("ix_mockplat_ai_conversations_op_id",
                  table_name="mockplat_ai_conversations")
    op.drop_column("mockplat_ai_conversations", "op_id")
