"""资源库表 + example.asset_refs 列

Revision ID: 0042
Revises: 0041
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMTEXT

# 迁移要在 MySQL 与 SQLite 双方言跑（test_migrations.py 里有跑
# `upgrade head` 的 SQLite 用例）：MEDIUMTEXT 是 MySQL 专用类型，
# 统一用 Text + with_variant 声明，SQLite 编译为 TEXT。裸
# mysql.MEDIUMTEXT() 会让那条 SQLite 用例在 CREATE TABLE 处直接炸。
_MT = sa.Text().with_variant(MEDIUMTEXT(), "mysql")

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

_TBL = "mockplat_assets"
_EXAMPLES = "mockplat_api_examples"


def upgrade() -> None:
    # 全新表，行数与项目数同量级，CREATE TABLE 代价可忽略。
    #
    # **不建外键**：mockapi_schema.sql 第 3-4 行明文「本脚本不创建外键约束；
    # 级联清理由应用层保证（见 app/services/cascade.py）」，两侧必须一致。
    op.create_table(
        _TBL,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False,
                  server_default="upload"),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        # base64 存 MEDIUMTEXT：原文件 ≤11MB 时 base64 ≤15,379,116 字节，
        # 留 1.4MB 余量（规格 §4 算过 12MB 恰好超限 1 字节）
        sa.Column("content_b64", _MT, nullable=True),
        sa.Column("url", sa.String(length=2048), nullable=True),
        sa.Column("delivery", sa.String(length=10), nullable=False,
                  server_default="attachment"),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        # server_default 与 mockapi_schema.sql 的 DEFAULT CURRENT_TIMESTAMP 对齐：
        # 不带时序列裸插（运维脚本、数据修复 SQL）在 alembic 建出的库上会失败，
        # 而在 schema.sql 建出的库上能跑——同项目两种建库路径行为分叉。
        # （ON UPDATE CURRENT_TIMESTAMP 同理无法用方言中立的方式表达，
        # 全库 21 张表一律如此，模型侧 onupdate=_utcnow 兜住应用层写入。）
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
    )
    # 项目内名字唯一：撞名给 409 而不是静默覆盖
    op.create_index("uq_mockplat_assets_project_name", _TBL,
                    ["project_id", "name"], unique=True)
    op.create_index("ix_mockplat_assets_project_id", _TBL, ["project_id"])
    # 派生列：body 里静态 asset:<id> 的列表，服务端维护。
    # 不进 example_versions.SNAPSHOT_FIELDS，回滚时重新推导。
    op.add_column(_EXAMPLES, sa.Column("asset_refs", sa.JSON(), nullable=True))


def downgrade() -> None:
    # 先删派生列再删表：api_examples 留着，列删掉即回到 0041 结构
    op.drop_column(_EXAMPLES, "asset_refs")
    op.drop_index("ix_mockplat_assets_project_id", _TBL)
    op.drop_index("uq_mockplat_assets_project_name", _TBL)
    op.drop_table(_TBL)