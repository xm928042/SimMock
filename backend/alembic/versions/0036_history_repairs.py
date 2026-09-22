"""0036: 历史迁移终态归一 + 授权审计收紧（不改写历史）

Revision ID: 0036
Revises: 0035

背景（终审阻塞-1）：0023（system_settings.value 去 TEXT 默认值）与
0033（audit_logs.project_id 可空 + batch 兼容）曾以"直接改写历史迁移文件"
实现——已在真实库跑过的迁移不会重跑，改文件等于改历史，必须回退
（两文件已 git checkout 恢复原版），等效变更挪到本迁移幂等实现：

1. 0023 等效：system_settings.value 去掉 TEXT 列 DEFAULT（MySQL 1101 禁止
   TEXT 设默认值；写路径一律显式传值，读不到视为缺省）。
   仅 MySQL 执行（SQLite 容忍 TEXT DEFAULT，无行为差异，跳过）。
2. 0033 等效：audit_logs.project_id 置可空；指向 projects 且删除规则不是
   SET NULL 的 FK 重建为 SET NULL（与 0033 原版同口径，幂等）。
3. AIConfigGrant.granted_by 收紧非空：存量 NULL 先用项目 owner_id 回填
   （悬空授权退化为管理员账号，仍无则中断报错）；再改 NOT NULL。
   ORM（preset_grant.py）同步 nullable=False。

downgrade（尽力逆转 + 明示单向项）：
- granted_by 回到可空；
- audit project_id 保持可空（已有 NULL 行时收紧会 loudly 失败，不逆转）；
- system_settings.value 不做（MySQL 下重加 TEXT DEFAULT 直接 1101，不逆转）。
"""

from alembic import op
import sqlalchemy as sa


revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns_of(table: str) -> dict[str, dict]:
    return {c["name"]: c for c in sa.inspect(op.get_bind()).get_columns(table)}


def _is_mysql() -> bool:
    return op.get_bind().dialect.name == "mysql"


# ---- 1. 0023 等效：去 TEXT 默认值 ----


def _normalize_system_settings_value() -> None:
    if "mockplat_system_settings" not in _tables():
        return
    if not _is_mysql():
        # SQLite 容忍 TEXT DEFAULT ''，改不改无行为差异；跳过。
        return
    cols = _columns_of("mockplat_system_settings")
    if "value" not in cols:
        return
    # MODIFY 不带 DEFAULT = 去掉默认值（已无则空操作，幂等）。
    op.execute(sa.text(
        "ALTER TABLE `mockplat_system_settings` "
        "MODIFY COLUMN `value` TEXT NOT NULL"
    ))


# ---- 2. 0033 等效：audit project_id 可空 + FK 归一 ----


def _audit_project_id_nullable() -> bool | None:
    if "mockplat_audit_logs" not in _tables():
        return None
    cols = _columns_of("mockplat_audit_logs")
    if "project_id" not in cols:
        return None
    return bool(cols["project_id"].get("nullable", True))


def _audit_project_fks() -> list[dict]:
    try:
        fks = sa.inspect(op.get_bind()).get_foreign_keys("mockplat_audit_logs")
    except Exception:
        return []
    return [
        fk for fk in (fks or [])
        if fk.get("referred_table") == "mockplat_projects"
        and "project_id" in (fk.get("constrained_columns") or [])
    ]


def _normalize_audit_project_nullable() -> None:
    if _audit_project_id_nullable() is False:
        if _is_mysql():
            op.alter_column(
                "mockplat_audit_logs", "project_id",
                existing_type=sa.Integer(), nullable=True,
            )
        else:
            with op.batch_alter_table("mockplat_audit_logs") as batch:
                batch.alter_column(
                    "project_id", existing_type=sa.Integer(), nullable=True)
    for fk in _audit_project_fks():
        options = fk.get("options") or {}
        if str(options.get("ondelete", "")).upper() == "SET NULL":
            continue
        try:
            op.drop_constraint(fk["name"], "mockplat_audit_logs",
                               type_="foreignkey")
        except Exception:
            pass
        try:
            op.create_foreign_key(
                "fk_audit_logs_project_setnull",
                "mockplat_audit_logs", "mockplat_projects",
                ["project_id"], ["id"], ondelete="SET NULL",
            )
        except Exception:
            pass


# ---- 3. granted_by 回填 + 收紧 ----


def _backfill_grant_granted_by() -> None:
    """存量 NULL 回填：项目 owner_id → 管理员最小 id → 用户最小 id。

    三层都取不到（无用户表/空用户表）则中断报错，不静默。
    """
    if "mockplat_ai_config_grants" not in _tables():
        return
    conn = op.get_bind()
    n = conn.execute(sa.text(
        "SELECT COUNT(*) FROM mockplat_ai_config_grants "
        "WHERE granted_by IS NULL"
    )).scalar() or 0
    if not n:
        return
    if "mockplat_projects" in _tables():
        conn.execute(sa.text(
            "UPDATE mockplat_ai_config_grants SET granted_by = ("
            "SELECT owner_id FROM mockplat_projects "
            "WHERE mockplat_projects.id = mockplat_ai_config_grants.project_id"
            ") WHERE granted_by IS NULL"
        ))
    if "mockplat_users" in _tables():
        conn.execute(sa.text(
            "UPDATE mockplat_ai_config_grants SET granted_by = ("
            "SELECT MIN(id) FROM mockplat_users WHERE is_admin = 1"
            ") WHERE granted_by IS NULL"
        ))
        conn.execute(sa.text(
            "UPDATE mockplat_ai_config_grants SET granted_by = ("
            "SELECT MIN(id) FROM mockplat_users"
            ") WHERE granted_by IS NULL"
        ))
    left = conn.execute(sa.text(
        "SELECT COUNT(*) FROM mockplat_ai_config_grants "
        "WHERE granted_by IS NULL"
    )).scalar() or 0
    if left:
        raise RuntimeError(
            f"0036 中断：仍有 {left} 行 ai_config_grants.granted_by 无法回填 "
            "（找不到项目 owner/管理员/用户），请管理员先补授权审计人再升。"
        )


def _tighten_grant_granted_by() -> None:
    if "mockplat_ai_config_grants" not in _tables():
        return
    cols = _columns_of("mockplat_ai_config_grants")
    if "granted_by" not in cols or not cols["granted_by"].get("nullable", True):
        return
    if _is_mysql():
        op.alter_column(
            "mockplat_ai_config_grants", "granted_by",
            existing_type=sa.Integer(), nullable=False,
        )
    else:
        with op.batch_alter_table("mockplat_ai_config_grants") as batch:
            batch.alter_column(
                "granted_by", existing_type=sa.Integer(), nullable=False)


def upgrade() -> None:
    _normalize_system_settings_value()
    _normalize_audit_project_nullable()
    _backfill_grant_granted_by()
    _tighten_grant_granted_by()


def downgrade() -> None:
    # granted_by 回到可空（安全逆转）。
    if "mockplat_ai_config_grants" in _tables():
        cols = _columns_of("mockplat_ai_config_grants")
        if "granted_by" in cols and not cols["granted_by"].get("nullable", True):
            if _is_mysql():
                op.alter_column(
                    "mockplat_ai_config_grants", "granted_by",
                    existing_type=sa.Integer(), nullable=True,
                )
            else:
                with op.batch_alter_table("mockplat_ai_config_grants") as batch:
                    batch.alter_column(
                        "granted_by", existing_type=sa.Integer(), nullable=True)
    # 以下两项单向，不逆转（见模块 docstring）：
    # - audit_logs.project_id 保持可空；
    # - system_settings.value 不重加 TEXT DEFAULT（MySQL 1101）。
