"""AI 代办动作归属外键改 SET NULL（审计记录要比被审计对象活得久）

Revision ID: 0071_ai_action_fk_set_null
Revises: 0070

删项目/会话时，动作行不能跟着消失：它是「谁在什么时候删了什么」的唯一
证据（spec §7.5 M2）。FK CASCADE 会在同一事务里把审计行一起清掉；改为
SET NULL 后由代码把归属键置空、从 payload 追溯。``conversation_id`` 同时
改为可空：删项目动作发生时项目内会话已被级联删除，没有会话可归属。

两条建库路径都要照顾（见 DEPLOY.md）：

* **alembic 建的库**有外键。0070 的约束名是 MySQL 自动生成的（``ibfk_N``），
  不能写死，按 information_schema 发现后重建为 SET NULL。
* **mockapi_schema.sql 建的库是零外键契约**（共享库账号可能没有 REFERENCES
  权限）。这种库只改可空性，**不新建外键**——否则升级会因 1142 半途失败，
  也违背「生产库零外键、删除级联全靠应用层」的部署约定。
* **部分外键的库**（迁移中途失败 / 手工改过）：按列判断，只重建确实存在的
  那条；缺失的不补建。不要用「表上有没有任意外键」当部署判据（审计 P2-3）。

迁移可重入：重复执行只会再 ALTER 一次可空性 / 重建同名规则，不会叠出第二
组外键。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None

ACTIONS = "mockplat_ai_actions"

_CONV_FK = "fk_mockplat_ai_actions_conversation_setnull"
_PROJ_FK = "fk_mockplat_ai_actions_project_setnull"
_CONV_FK_OLD = "fk_mockplat_ai_actions_conversation_cascade"
_PROJ_FK_OLD = "fk_mockplat_ai_actions_project_cascade"


def _require_mysql() -> None:
    if op.get_bind().dialect.name != "mysql":
        raise RuntimeError("0071 只支持 MySQL")


def _fk_by_column(table: str) -> dict[str, str]:
    """按列找外键名：0070 的约束名是 MySQL 自动生成的，不能写死。"""
    rows = op.get_bind().execute(sa.text(
        "SELECT CONSTRAINT_NAME, COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "AND REFERENCED_TABLE_NAME IS NOT NULL"), {"t": table}).fetchall()
    return {r[1]: r[0] for r in rows}


def upgrade() -> None:
    _require_mysql()
    # 可空性是代码路径的硬要求（删项目动作写 NULL），两种库都必须改。
    op.alter_column(
        ACTIONS, "conversation_id",
        existing_type=sa.Integer(), nullable=True,
    )
    # 逐列判断，而不是「表上有没有任意外键」（审计 P2-3）：
    #   - 零外键库：两列都没有 FK → 一个都不建（保持零外键契约）；
    #   - alembic 库：两列都有 → 重建为 SET NULL；
    #   - 半失败库：只有一列有 → 只重建那一列，缺失的不补建
    #     （无 REFERENCES 权限的账号补建会 1142 半迁移）。
    names = _fk_by_column(ACTIONS)
    for col, fk_name, ref_table in (
        ("conversation_id", _CONV_FK, "mockplat_ai_conversations"),
        ("project_id", _PROJ_FK, "mockplat_projects"),
    ):
        old_name = names.get(col)
        if not old_name:
            continue
        op.drop_constraint(old_name, ACTIONS, type_="foreignkey")
        op.create_foreign_key(
            fk_name, ACTIONS, ref_table, [col], ["id"], ondelete="SET NULL",
        )


def downgrade() -> None:
    _require_mysql()
    # 旧 schema 的 conversation_id NOT NULL + CASCADE：删项目留下的孤儿审计
    # 在旧语义下本来就会随会话级联消失，回退时一并清掉，语义一致。
    op.execute(f"DELETE FROM `{ACTIONS}` WHERE conversation_id IS NULL")
    # 升级前该列有外键的，回退时才恢复；没有的保持没有（零外键契约）。
    names = _fk_by_column(ACTIONS)
    for col in ("conversation_id", "project_id"):
        old_name = names.get(col)
        if old_name:
            op.drop_constraint(old_name, ACTIONS, type_="foreignkey")
    op.alter_column(
        ACTIONS, "conversation_id",
        existing_type=sa.Integer(), nullable=False,
    )
    for col, fk_name, ref_table in (
        ("conversation_id", _CONV_FK_OLD, "mockplat_ai_conversations"),
        ("project_id", _PROJ_FK_OLD, "mockplat_projects"),
    ):
        if col not in names:
            continue
        op.create_foreign_key(
            fk_name, ACTIONS, ref_table, [col], ["id"], ondelete="CASCADE",
        )
