"""前置步骤捕获值快照表（一操作一行，B 方案只存结构）

Revision ID: 0042
Revises: 0041
"""
from alembic import op
import sqlalchemy as sa

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

_TBL = "mockplat_bank_operation_capture_cache"


def upgrade() -> None:
    # 全新表：建表即可，行数上界 = 项目数 × 操作数（一个操作一行，做 update），
    # 稳态下不增长，INPLACE 起手，锁表代价可忽略。
    #
    # **不建外键**：`mockapi_schema.sql` 第 4 行明文「本脚本不创建外键约束」，
    # 迁移建的表与 DDL 脚本建的表必须长得一样。删项目 / 删操作的清理由应用层
    # 保证（app/services/cascade.py）。
    op.create_table(
        _TBL,
        # 复合主键即「一个变量存一次」这条要求的落点：不是每次调用插一行，
        # 而是 upsert 同一行。所以既没有自增 id，也没有唯一索引。
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.Integer(), nullable=False),
        # [{"var": str, "type": str, "sample": str}, ...]
        # B 方案：只有名字 / 类型 / 截断掩码样例，**没有真实值**。
        sa.Column("captures", sa.JSON(), nullable=False),
        # epoch 秒（BIGINT 而非 DATETIME）：节流窗口要做整数比较，
        # 与 mockplat_confirm_token_uses.consumed_at 同一口径，
        # 避开 datetime 在 MySQL / SQLite 下的 tz 与方言差异。
        sa.Column("captured_at", sa.BigInteger(), nullable=False),
        # 配置指纹（sql_text / http_url / capture_rules 的 sha256）
        sa.Column("config_fp", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("project_id", "operation_id",
                                name="pk_capture_cache"),
    )


def downgrade() -> None:
    op.drop_table(_TBL)