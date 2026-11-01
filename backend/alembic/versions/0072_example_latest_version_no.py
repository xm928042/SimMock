"""api_examples 增加最新版本号计数器（ETag / If-Match 的唯一真源）

Revision ID: 0072
Revises: 0071
Create Date: 2026-11-01

为什么把版本号冗余到 example 行（2026-11-01 三轮审计 P1-1）：

* If-Match 必须在持有 example 行锁时读到**最新已提交**的版本号。
  REPEATABLE READ 下普通 ``SELECT MAX(version_no)`` 会沿用事务旧快照：
  空版本集返回 0 → ``If-Match: "0"`` 被接受并覆盖并发更新；正确的 ETag
  反而被 409。
* 对版本表 ``(example_id, version_no)`` 做锁定读可以读最新已提交，但在
  「还没有任何版本」的空范围上会取 supremum gap 锁：两个不同 example
  并发首版时互相死锁（实测 1213，10/10）。
* 计数器与 example 行同锁前进，锁定读 example 行即可拿到当前值，既不踩
  旧快照，也不碰版本索引的 gap。

升级要回填存量数据：只加列不回填的话，已有版本的 example 计数器是 0，
ETag 会从 0 重新开始 —— 旧编辑器的 If-Match 会全部误判。回填只前进
（``< MAX(version_no)``），重复执行不会把已经前进的计数器拉回去。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None

EXAMPLES = "mockplat_api_examples"
VERSIONS = "mockplat_example_versions"


def _column_exists(table: str, column: str) -> bool:
    return bool(
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND COLUMN_NAME=:c"
            ),
            {"t": table, "c": column},
        )
        .first()
    )


def upgrade() -> None:
    if not _column_exists(EXAMPLES, "latest_version_no"):
        op.add_column(
            EXAMPLES,
            sa.Column(
                "latest_version_no",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
                comment="最新版本号（ETag/If-Match 真源；只前进不回退）",
            ),
        )
    # 回填：已有版本行的 example 取 MAX(version_no)。只前进，可重入。
    op.execute(
        sa.text(
            f"UPDATE {EXAMPLES} e JOIN ("
            f"  SELECT example_id, MAX(version_no) AS max_no"
            f"  FROM {VERSIONS} GROUP BY example_id"
            f") v ON v.example_id = e.id "
            f"SET e.latest_version_no = v.max_no "
            f"WHERE e.latest_version_no < v.max_no"
        )
    )


def downgrade() -> None:
    if _column_exists(EXAMPLES, "latest_version_no"):
        op.drop_column(EXAMPLES, "latest_version_no")
