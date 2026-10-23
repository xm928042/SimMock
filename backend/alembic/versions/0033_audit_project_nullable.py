"""0033: audit_logs.project_id 可空修复（0010 漂移补齐）

Revision ID: 0033
Revises: 0032

- 背景：模型层（nullable=True + ondelete SET NULL）与 0010 意图一致，但部分
  存量库（含 dev 库 mockapi）该列仍为 NOT NULL——0010 的 MySQL 分支在这些库
  上未生效。删项目时 cascade 显式把审计行 project_id 置空，触发 MySQL 1048
  → DELETE /projects/{id} 稳定 500（凡有审计行的项目都删不掉）。
- 本迁移幂等补齐：列为 NOT NULL 则改可空；若存在指向 projects 且删除规则
  不是 SET NULL 的 FK，则重建为 SET NULL；无 FK 时不新建（遵循“DDL 不建外键”
  惯例，见 cascade.py 头注与 mockapi_schema.sql 第 4 行）。
- mockapi_schema.sql 同步为 INT NULL（模型唯一真源已是可空，无需动模型）。
"""
from alembic import op
import sqlalchemy as sa


revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def _is_nullable(table: str, column: str) -> bool | None:
    inspector = sa.inspect(op.get_bind())
    for c in inspector.get_columns(table):
        if c["name"] == column:
            return bool(c.get("nullable", True))
    return None


def _project_fks(table: str) -> list[dict]:
    inspector = sa.inspect(op.get_bind())
    try:
        fks = inspector.get_foreign_keys(table)
    except Exception:
        return []
    return [
        fk for fk in (fks or [])
        if fk.get("referred_table") == "mockplat_projects"
        and "project_id" in (fk.get("constrained_columns") or [])
    ]


def upgrade() -> None:
    if _is_nullable("mockplat_audit_logs", "project_id") is False:
        op.alter_column(
            "mockplat_audit_logs",
            "project_id",
            existing_type=sa.Integer(),
            nullable=True,
        )
    for fk in _project_fks("mockplat_audit_logs"):
        options = fk.get("options") or {}
        if str(options.get("ondelete", "")).upper() == "SET NULL":
            continue
        try:
            op.drop_constraint(fk["name"], "mockplat_audit_logs", type_="foreignkey")
        except Exception:
            pass
        # FK 重建失败不挡迁移（无 REFERENCES 权限的库走应用层级联，惯例见 0026）
        try:
            op.create_foreign_key(
                "fk_audit_logs_project_setnull",
                "mockplat_audit_logs",
                "mockplat_projects",
                ["project_id"],
                ["id"],
                ondelete="SET NULL",
            )
        except Exception:
            pass


def downgrade() -> None:
    # 退回 NOT NULL：先 best-effort 拆掉该列上的 FK（MySQL 1830 禁止 SET NULL
    # 约束下改 NOT NULL；与 upgrade 的 FK 归一对称），再改可空性。
    # 若已有 NULL 行会失败并 loudly 报错（预期内，不静默丢数据）。
    for fk in _project_fks("mockplat_audit_logs"):
        try:
            op.drop_constraint(fk["name"], "mockplat_audit_logs", type_="foreignkey")
        except Exception:
            pass
    if _is_nullable("mockplat_audit_logs", "project_id") is True:
        op.alter_column(
            "mockplat_audit_logs",
            "project_id",
            existing_type=sa.Integer(),
            nullable=False,
        )
    # 回到 0032 的结构：project_id 非空且带普通 FK。不重建的话，0010
    # downgrade 会按名字 DROP 一个不存在的约束（MySQL 1091），`downgrade base`
    # 直接断在 0010→0009（R2 测试 D2）。
    try:
        op.create_foreign_key(
            "fk_audit_logs_project_setnull",
            "mockplat_audit_logs",
            "mockplat_projects",
            ["project_id"],
            ["id"],
        )
    except Exception:
        pass
