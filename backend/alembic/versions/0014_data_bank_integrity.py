"""0014: 数据银行完整性加固（评审第一轮修复）

- mockplat_bank_variables 加 (project_id, name) 唯一约束：
  并发同名创建曾产生重复名，mock 取值不确定（TOCTOU）
- mockplat_bank_operations.datasource_id FK 改 SET NULL：
  删数据源不再级联物理删除操作资产（用户预期"失效"而非"消失"），
  执行时报「缺少数据源」可重绑
- mockplat_ai_configs 存量双 active 自愈（防御纵深，代码已 limit(1) 容错）

Revision ID: 0014
Revises: 0013
"""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def _fk_names(table: str) -> list[dict]:
    return sa.inspect(op.get_bind()).get_foreign_keys(table)


def upgrade() -> None:
    bind = op.get_bind()
    is_mysql = bind.dialect.name == "mysql"

    # 1) 银行变量唯一约束（查重后建索引）
    dup = bind.execute(
        sa.text(
            "SELECT project_id, name, COUNT(*) c FROM mockplat_bank_variables "
            "GROUP BY project_id, name HAVING c > 1"
        )
    ).fetchall()
    if dup:
        # 保留每组最小 id，删除重复
        bind.execute(
            sa.text(
                "DELETE FROM mockplat_bank_variables WHERE id NOT IN ("
                "SELECT MIN(id) FROM mockplat_bank_variables GROUP BY project_id, name)"
            )
        )
    # SQLite 的 ALTER 不支持加约束（模型侧 create_all 已含该约束），
    # 唯一约束迁移仅 MySQL 执行
    if is_mysql:
        op.create_unique_constraint(
            "uq_bank_variables_project_name",
            "mockplat_bank_variables",
            ["project_id", "name"],
        )

    # 2) bank_operations.datasource_id FK: CASCADE → SET NULL（仅 MySQL 改 FK；
    #    SQLite 走 create_all 新模型）
    if is_mysql:
        fks = [
            fk
            for fk in _fk_names("mockplat_bank_operations")
            if fk.get("referred_table") == "mockplat_data_sources"
            and "datasource_id" in (fk.get("constrained_columns") or [])
        ]
        for fk in fks:
            op.drop_constraint(fk["name"], "mockplat_bank_operations", type_="foreignkey")
        op.create_foreign_key(
            "fk_bank_ops_datasource_setnull",
            "mockplat_bank_operations",
            "mockplat_data_sources",
            ["datasource_id"],
            ["id"],
            ondelete="SET NULL",
        )

    # 3) AI 配置存量双 active 自愈（每个 scope 维度只保留最小 id 的 active）
    bind.execute(
        sa.text(
            "UPDATE mockplat_ai_configs SET is_active = 0 WHERE is_active = 1 AND id NOT IN ("
            "SELECT MIN(id) FROM (SELECT id, scope, project_id FROM mockplat_ai_configs "
            "WHERE is_active = 1) t GROUP BY scope, IFNULL(project_id, 0))"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        op.drop_constraint(
            "uq_bank_variables_project_name", "mockplat_bank_variables", type_="unique"
        )
    if bind.dialect.name == "mysql":
        fks = [
            fk
            for fk in _fk_names("mockplat_bank_operations")
            if fk.get("referred_table") == "mockplat_data_sources"
        ]
        for fk in fks:
            op.drop_constraint(fk["name"], "mockplat_bank_operations", type_="foreignkey")
        op.create_foreign_key(
            "fk_bank_ops_datasource_del",
            "mockplat_bank_operations",
            "mockplat_data_sources",
            ["datasource_id"],
            ["id"],
            ondelete="CASCADE",
        )
