"""0010: schema 对齐收敛 + 审计日志与项目解耦

背景（2026-08-29 迭代规划 R0/R1）：
1. 历史 schema 演进存在双轨：alembic 之外，app/main.py 启动时还跑一批
   "影子迁移"（吞异常的 ALTER）。本迁移把影子迁移补过的列全部收敛进
   alembic，使 fresh install 仅靠 `alembic upgrade head` 即可得到与模型
   一致的 schema；影子迁移本身已从 main.py 移除。
2. request_logs 的 request_body/response_body 从 TEXT 升级 MEDIUMTEXT：
   MySQL 的 TEXT 上限 64KB，大响应体会让写入失败（旧代码还会把成功的
   mock 变成 500）。SQLite 无长度概念，测试发现不了该差异。
3. audit_logs.project_id 从 CASCADE 改为 SET NULL 且可空：审计记录的
   生命周期必须独立于被审计对象——删项目要保留"删除项目"这条审计本身。

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMTEXT

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def _fks_of(table: str) -> list[dict]:
    inspector = sa.inspect(op.get_bind())
    return inspector.get_foreign_keys(table)


def upgrade() -> None:
    bind = op.get_bind()
    is_mysql = bind.dialect.name == "mysql"

    # ---- 1) 补齐历史只在"影子迁移"里存在的列（幂等：先查再加） ----
    if "match_body" not in _columns_of("mockplat_api_examples"):
        op.add_column(
            "mockplat_api_examples",
            sa.Column("match_body", sa.JSON(), nullable=True),
        )
    if "sort_order" not in _columns_of("mockplat_apis"):
        op.add_column(
            "mockplat_apis",
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
    if "sort_order" not in _columns_of("mockplat_directories"):
        op.add_column(
            "mockplat_directories",
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
    if "example_name" not in _columns_of("mockplat_request_logs"):
        op.add_column(
            "mockplat_request_logs",
            sa.Column("example_name", sa.String(100), nullable=True),
        )
    if "api_name" not in _columns_of("mockplat_request_logs"):
        op.add_column(
            "mockplat_request_logs",
            sa.Column("api_name", sa.String(200), nullable=True),
        )

    # ---- 2) 大字段升级 MEDIUMTEXT（仅 MySQL；SQLite 的 TEXT 无长度限制） ----
    if is_mysql:
        op.alter_column(
            "mockplat_api_examples",
            "response_body",
            existing_type=sa.Text(),
            type_=MEDIUMTEXT(),
        )
        op.alter_column(
            "mockplat_apis",
            "description",
            existing_type=sa.Text(),
            type_=MEDIUMTEXT(),
        )
        op.alter_column(
            "mockplat_request_logs",
            "request_body",
            existing_type=sa.Text(),
            type_=MEDIUMTEXT(),
        )
        op.alter_column(
            "mockplat_request_logs",
            "response_body",
            existing_type=sa.Text(),
            type_=MEDIUMTEXT(),
        )

    # ---- 3) audit_logs.project_id: CASCADE -> SET NULL（仅 MySQL 支持
    #         在线改 FK；SQLite 走 create_all 的新模型， alembic 路径仅测试用） ----
    if is_mysql:
        fks = [
            fk
            for fk in _fks_of("mockplat_audit_logs")
            if fk.get("referred_table") == "mockplat_projects"
            and "project_id" in (fk.get("constrained_columns") or [])
        ]
        for fk in fks:
            op.drop_constraint(fk["name"], "mockplat_audit_logs", type_="foreignkey")
        op.alter_column(
            "mockplat_audit_logs",
            "project_id",
            existing_type=sa.Integer(),
            nullable=True,
        )
        op.create_foreign_key(
            "fk_audit_logs_project_setnull",
            "mockplat_audit_logs",
            "mockplat_projects",
            ["project_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_mysql = bind.dialect.name == "mysql"
    # 审计 FK 退回 CASCADE + NOT NULL（仅 MySQL）
    if is_mysql:
        op.drop_constraint(
            "fk_audit_logs_project_setnull", "mockplat_audit_logs", type_="foreignkey"
        )
        op.alter_column(
            "mockplat_audit_logs",
            "project_id",
            existing_type=sa.Integer(),
            nullable=False,
        )
        op.create_foreign_key(
            "fk_audit_logs_project_del",
            "mockplat_audit_logs",
            "mockplat_projects",
            ["project_id"],
            ["id"],
            ondelete="CASCADE",
        )
    # 退回 TEXT 不做：MEDIUMTEXT 数据可能已超过 64KB，回缩会截断生产数据
