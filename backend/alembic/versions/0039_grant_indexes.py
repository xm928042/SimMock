"""0039: 给 mockplat_datasource_user_grants 的三元唯一约束具名

Revision ID: 0039
Revises: 0038

起因（AGENTS.md「表结构更新必须同步三处」的自查缺口）：0037 建这张表时
`sa.UniqueConstraint("preset_id", "project_id", "user_id")` 没给 name，
MySQL 自动命名为 `preset_id`，于是**三处 DDL 的约束名分叉**：

| 位置 | 唯一约束名 |
|---|---|
| ORM datasource_user_grant.py:28-32 | uk_datasource_user_grants_triple |
| 迁移 0037 | 无名（MySQL 自动生成 `preset_id`） |
| mockapi_schema.sql:377 | uk_datasource_user_grants_triple |

后果：任何"按 ORM 补约束/改名"的迁移都会找不到预期名字；而
`alembic revision --autogenerate` 拿 DB 实际名和 ORM 声明名比对，会永远
认为有个约束需要 drop/create，形成反复漂移。

**为什么只改约束名、不补那三个索引**（曾被误判为缺索引，实测否掉了）：
先在 MySQL 上把链跑到 0038 再 `SHOW INDEX`，实测 0037 建表后表上已有：

    PRIMARY        (id)
    preset_id      UNIQUE (preset_id, project_id, user_id)   ← 即那条无名唯一
    project_id     INDEX                                  ← MySQL 为 FK 自动建
    user_id        INDEX                                  ← MySQL 为 FK 自动建

MySQL 会为外键列自动建索引，且三元唯一索引本身就能当 preset_id 的 FK 索引用。
而 `check_datasource_access`（step_runner.py）按 (preset_id, project_id, user_id)
三元组查这张表，正好被那条唯一索引完整覆盖 —— **不存在全表扫**，所以补三个
具名索引是纯冗余。ORM 上的 `index=True` 在 MySQL 上已由上述自动索引满足
（这也是为什么 create_all 建的库索引数与 alembic 建的库对得上）。
真要补，反而会撞上 MySQL 的保护：downgrade 阶段
`Cannot drop index ...: needed in a foreign key constraint`（1553）。

所以本迁移只做一件事：把无名唯一约束换成 ORM/schema.sql 约定的名字。
downgrade 换回 MySQL 当年的自动名，不动索引（动了就撞 1553）。
"""

from alembic import op
import sqlalchemy as sa


revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


_TBL = "mockplat_datasource_user_grants"
_TRIPLE = "uk_datasource_user_grants_triple"


def _is_mysql() -> bool:
    return op.get_bind().dialect.name == "mysql"


def _triple_unique_name(conn) -> str | None:
    """查当前 (preset_id, project_id, user_id) 三元唯一索引的真实名字。

    不猜 MySQL 的自动命名（超 64 字符会截断加哈希，规则不易复现；实测本例
    生成的是 `preset_id`），直接读 information_schema 按列序匹配。
    """
    rows = conn.execute(sa.text(
        "SELECT INDEX_NAME FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
        "AND NON_UNIQUE = 0 ORDER BY INDEX_NAME"), {"t": _TBL}).fetchall()
    for (name,) in rows:
        cols = [r[0] for r in conn.execute(sa.text(
            "SELECT COLUMN_NAME FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
            "AND INDEX_NAME = :i ORDER BY SEQ_IN_INDEX"),
            {"t": _TBL, "i": name}).fetchall()]
        if cols == ["preset_id", "project_id", "user_id"]:
            return name
    return None


def _rename(conn, frm: str, to: str) -> None:
    """只改名，不 drop/recreate。

    试过 drop_constraint + create_unique_constraint，会撞 MySQL 1553
    「Cannot drop index 'preset_id': needed in a foreign key constraint」——
    0037 那条无名唯一索引同时就是 MySQL 为 preset_id 外键自动建的索引，
    drop 它等于抽掉外键脚手架。用 RENAME INDEX 原地改名，既不动外键，
    也不存在「drop 与 add 之间短暂失去唯一性」的窗口。
    """
    op.execute(sa.text(
        "ALTER TABLE `" + _TBL + "` RENAME INDEX `"
        + frm + "` TO `" + to + "`"))


def upgrade() -> None:
    if not _is_mysql():
        return
    current = _triple_unique_name(op.get_bind())
    if current is None or current == _TRIPLE:
        return  # 已是目标名（或表不存在），幂等退出
    _rename(op.get_bind(), current, _TRIPLE)


def downgrade() -> None:
    if not _is_mysql():
        return
    current = _triple_unique_name(op.get_bind())
    if current is None or current != _TRIPLE:
        return
    # 换回 MySQL 当年给的无名约束名（沿用现有名字，不重新生成，避免又一处分叉）
    _rename(op.get_bind(), current, "preset_id")
