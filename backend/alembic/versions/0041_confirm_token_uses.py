"""确认票据消费记录表（一次性消费跨 worker / 跨副本）

Revision ID: 0041
Revises: 0040
"""
from alembic import op
import sqlalchemy as sa

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

_TBL = "mockplat_confirm_token_uses"
_UQ = "uq_mockplat_confirm_token_uses_token"


def upgrade() -> None:
    # 全新表：建表 + 建唯一索引是 INPLACE 起步，本表行数恒为个位数
    # （TTL 600s，GC 窗口 660s），锁表代价可忽略。
    #
    # **不建外键**：票据不属于任何项目/用户（见模型 docstring），
    # 且 mockapi_schema.sql 第 4 行明文「本脚本不创建外键约束」，
    # 两侧口径必须一致 —— 迁移建的表与 DDL 脚本建的表要长得一样。
    op.create_table(
        _TBL,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        # 票据原文 <sql摘要>.<上下文摘要>.<过期秒>.<nonce>.<sig> 约 140 字符
        sa.Column("token", sa.String(length=200), nullable=False),
        # epoch 秒（整数）而非 DATETIME：GC 只做按时间窗批量删，
        # 整数比较在 MySQL / SQLite 上逐字一致，避开双库 datetime 方言差异
        sa.Column("consumed_at", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    # 唯一索引 = 「一次性消费」的全部实现：并发/多 worker 下第二个插入者
    # 拿到 IntegrityError → 409，而不是静默双写
    op.create_index(_UQ, _TBL, ["token"], unique=True)
    op.create_index(
        "ix_mockplat_confirm_token_uses_consumed_at", _TBL, ["consumed_at"])


def downgrade() -> None:
    op.drop_index("ix_mockplat_confirm_token_uses_consumed_at", table_name=_TBL)
    op.drop_index(_UQ, table_name=_TBL)
    op.drop_table(_TBL)
