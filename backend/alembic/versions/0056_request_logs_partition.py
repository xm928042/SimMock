"""0056: 请求日志按月分区 + created_at NOT NULL + 复合主键。

Revision ID: 0056
Revises: 0055

为什么必须改主键：MySQL 的 RANGE 分区要求分区表达式里的列出现在**每一个**
唯一键（含主键）中，否则 `ALTER TABLE ... PARTITION BY` 直接报
`A PRIMARY KEY must include all columns in the table's partitioning function`。
因此主键从 `(id)` 改为 `(id, created_at)`；id 仍是 AUTO_INCREMENT 且位于
主键首列，自增语义不变。

`created_at` 原先可空：NULL 行会落到最小分区，且 `created_at < cutoff`
对 NULL 恒为 false，日志清理永远删不到。迁移先回填 NULL（用当前 UTC 时间，
并打印条数），再 MODIFY NOT NULL，最后分区。

分区范围：2025-01 ~ 2028-12 共 48 个月 + pmax。pmax 兜底未来日期，避免
插入直接失败；超出 2028-12 的日志会落 pmax，需要时用 REORGANIZE PARTITION
追加月份。维护窗口内执行（分区变更不是 INPLACE）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

_TABLE = "mockplat_request_logs"
_START_YEAR = 2025
_MONTHS = 48


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0056 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决）。"
        )


def _month_start(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}-01"


def _partition_clauses() -> str:
    """生成 2025-01 ~ 2028-12 的月分区 + pmax。"""
    clauses: list[str] = []
    year, month = _START_YEAR, 1
    for _ in range(_MONTHS):
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        clauses.append(
            f"  PARTITION p{year:04d}{month:02d} VALUES LESS THAN "
            f"(TO_DAYS('{_month_start(next_year, next_month)}'))"
        )
        year, month = next_year, next_month
    clauses.append("  PARTITION pmax VALUES LESS THAN MAXVALUE")
    return ",\n".join(clauses)


def _existing_indexes() -> set[str]:
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(_TABLE)}


def _pk_columns() -> list[str]:
    return list(
        sa.inspect(op.get_bind()).get_pk_constraint(_TABLE).get("constrained_columns") or []
    )


def _is_partitioned() -> bool:
    return bool(
        op.get_bind().execute(
            sa.text(
                "SELECT COUNT(*) FROM information_schema.partitions "
                "WHERE table_schema = DATABASE() AND table_name = :t "
                "AND partition_name IS NOT NULL"
            ),
            {"t": _TABLE},
        ).scalar_one()
    )


def upgrade() -> None:
    _require_mysql()

    # 1) 回填 NULL created_at。用 UTC_TIMESTAMP() 与模型写入口径一致（UTC）。
    null_count = op.get_bind().execute(
        sa.text(f"SELECT COUNT(*) FROM {_TABLE} WHERE created_at IS NULL")
    ).scalar_one()
    if null_count:
        print(f"[0056] 回填 {null_count} 条 created_at IS NULL 的请求日志")
        op.execute(
            sa.text(f"UPDATE {_TABLE} SET created_at = UTC_TIMESTAMP() "
                    "WHERE created_at IS NULL")
        )

    # 2) NOT NULL。DEFAULT 保留，兼容绕过 ORM 的裸 INSERT。
    op.execute(
        sa.text(f"ALTER TABLE {_TABLE} MODIFY created_at DATETIME(6) NOT NULL "
                "DEFAULT CURRENT_TIMESTAMP(6)")
    )

    # 3) 补齐模型/全量 DDL 里有、但迁移链漏掉的单列索引：
    #    - example_id：WP5 的 never_hit 统计按它过滤；
    #    - project_id/api_id/created_at：模型 index=True，schema.sql 也有，
    #      迁移链此前只有 0005 的两个复合索引。
    existing = _existing_indexes()
    for name, col in (
        ("ix_mockplat_request_logs_project_id", "project_id"),
        ("ix_mockplat_request_logs_api_id", "api_id"),
        ("ix_mockplat_request_logs_created_at", "created_at"),
        ("ix_mockplat_request_logs_example_id", "example_id"),
    ):
        # 存量库可能已有同名索引（schema.sql/历史手工迁移），重复创建会
        # 报 MySQL 1061；迁移必须可重入。
        if name not in existing:
            op.create_index(name, _TABLE, [col], unique=False)

    # 4) 复合主键（分区前置条件）。已复合时跳过，兼容上次失败后重跑。
    # 注意"无主键"是上次升级在 DROP 后失败留下的中间态：此时不能再
    # DROP PRIMARY KEY（MySQL 1091），必须直接 ADD。
    pk = _pk_columns()
    if pk != ["id", "created_at"]:
        if not pk:
            op.execute(
                sa.text(f"ALTER TABLE {_TABLE} ADD PRIMARY KEY (id, created_at)")
            )
        else:
            op.execute(
                sa.text(f"ALTER TABLE {_TABLE} DROP PRIMARY KEY, "
                        "ADD PRIMARY KEY (id, created_at)")
            )

    # 5) 月分区。分区表达式用 TO_DAYS(created_at)，MySQL 可对
    #    `created_at < cutoff` 做分区裁剪。
    if not _is_partitioned():
        op.execute(
            sa.text(
                f"ALTER TABLE {_TABLE} PARTITION BY RANGE (TO_DAYS(created_at)) (\n"
                f"{_partition_clauses()}\n)"
            )
        )


def downgrade() -> None:
    _require_mysql()

    # 先去掉分区，再恢复单列主键；顺序反了会因为「主键不含分区列」失败。
    if _is_partitioned():
        op.execute(sa.text(f"ALTER TABLE {_TABLE} REMOVE PARTITIONING"))
    # 只删 0056 新增的 example_id 索引；project/api/created_at 在部分存量库
    # 的 0055 阶段就已存在（schema.sql 漂移），删掉会改变降级后的基线。
    if "ix_mockplat_request_logs_example_id" in _existing_indexes():
        op.drop_index("ix_mockplat_request_logs_example_id", table_name=_TABLE)
    if _pk_columns() == ["id", "created_at"]:
        op.execute(
            sa.text(f"ALTER TABLE {_TABLE} DROP PRIMARY KEY, ADD PRIMARY KEY (id)")
        )
    # 保留回填后的数据，只恢复可空性；不反向清空 created_at。
    op.execute(
        sa.text(f"ALTER TABLE {_TABLE} MODIFY created_at DATETIME(6) NULL "
                "DEFAULT CURRENT_TIMESTAMP(6)")
    )
