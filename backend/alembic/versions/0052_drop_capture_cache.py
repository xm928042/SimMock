"""0052: 捕获快照表整体退役（capture_cache 快照层）。

Revision ID: 0052
Revises: 0051

**本迁移仅支持 MySQL**（与 0051 同一裁决）：生产即 MySQL（DEPLOY.md 的唯一 DB
要求），SQLite 已不是受支持的迁移目标。dialect 不是 mysql 时**显式抛
RuntimeError**，不静默跳过 —— 静默跳过会留下 schema 漂移（版本号推进到 0052、
表却还在），那比直接失败难查得多。写法照抄 0051 的 ``_require_mysql``。

## 为什么单独一条迁移，而不是并进 0051

0051 曾 DROP 过这张表又撤回（2026-10-13 裁决，spec §9.4 改判）。教训是
**DDL 与「碰这张表的代码」必须同一批进退**：0051 DROP 时，``cascade.py`` 的
``delete(BankOperationCaptureCache)``、``capture_cache.record_capture``、
capture-snapshot 端点都还在引用它 —— 于是在 **alembic 建出来的 MySQL 库**上
出现破损窗口（删项目 1146 → 500、端点 500），而 ``create_all`` 建的测试库
全绿（模型还在 metadata 里，表照样被建回来）。最危险的一类：DDL 先行、代码滞后。

所以本迁移与三期 Task 11 的代码层删除**同一批同一 commit**：表 DROP 与
`models/bank_operation_capture.py` / `services/capture_cache.py` 删除、
`models/__init__.py` 导出、`cascade.py` 清理行、capture-snapshot 端点、
`template_tools.py` 的快照 schema 族与读快照路径、前端快照类型链一起进退。
`mockapi_schema.sql` 里那张表的 CREATE/DROP 也同批删掉（它是部署产物，
不删的话全新部署仍会建一张没有任何代码读写的死表）。

## downgrade：**重建表**（裁决，理由如下）

选择重建（空表）而不是「显式抛错」或静默 no-op：

- **静默 no-op 绝对不行** —— 版本号退回 0051 而表不在，就是 0051 那次事故的
  镜像，只是方向相反。
- **抛错也不行**：本仓的迁移回归用例大量以「升到 head 再 downgrade 到某个旧版本」
  为形态（``tests/test_migrations.py`` 与 ``test_migration_0051.py``），
  alembic 的 downgrade 会**逐级**执行，从 head 退到 0050 及以下必然路过 0052。
  0052 的 downgrade 一抛错，这些用例整片变红 —— 而它们要验的根本不是 0052。
  更本质的是：迁移链的可逆性是这个仓库的既有契约（0042 自己的用例就断言
  upgrade → downgrade → upgrade 三轮结构逐字一致），一条只能升不能退的迁移
  会把这个契约打出一个洞。
- **重建的代价说清**：历史快照数据**不恢复**（spec §9.4 已记为已知损失）。
  downgrade 出来的是一张**空表**，形状与 0042 建出来的逐字一致 —— 表回来了、
  数据没回来。这正是「表退役」这件事在 downgrade 方向上的正确语义：代码回到
  0051 那一版时会重新需要这张表，但没有任何办法凭空造回它的内容。

DDL 与 0042 的 ``create_table`` 逐字同构（列名/类型/可空性/复合主键名
``pk_capture_cache``），**不 import 0042 的实现**：迁移是历史快照，两条 revision
互相耦合会让「单独回放某一段」变得不可能（0042 的用例只升到 0042、本仓的
``test_0042_capture_cache_table_reversible_mysql`` 就是这么钉的）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None

# 表名以 models/bank_operation_capture.py 的 __tablename__ 为准（该模型已随本
# 迁移同批删除，名字留在这里作为历史锚点）。
_TBL = "mockplat_bank_operation_capture_cache"


def _require_mysql() -> None:
    """不是 MySQL 就明确报错（与 0051 同款）。

    为什么要抛而不是 return：本迁移只在 MySQL 上实现。静默 return 会让 alembic
    把版本号推进到 0052 却什么都不改 —— 库看起来升完了、表却还在，等到「谁在读
    这张不该存在的表」才发现。
    """
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0052 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是受"
            "支持的迁移目标（2026-10-13 裁决，生产即 MySQL / DEPLOY.md）。"
            "在 SQLite 上跑全链迁移请钉在 0050；0052 没有 SQLite 分支。"
        )


def upgrade() -> None:
    _require_mysql()
    # 表退役：代码侧对它的全部读写已在同一 commit 里删除（见模块 docstring）。
    # 用 op.drop_table 而不是裸 DROP：让 alembic 知道这条 DDL（离线模式可生成 SQL）。
    op.drop_table(_TBL)


def downgrade() -> None:
    _require_mysql()
    # 形状与 0042 的 create_table 逐字同构（列序 / 类型 / 可空性 / 复合主键名）。
    # 数据不恢复 —— 见模块 docstring「downgrade：重建表」。
    op.create_table(
        _TBL,
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.Integer(), nullable=False),
        sa.Column("captures", sa.JSON(), nullable=False),
        sa.Column("captured_at", sa.BigInteger(), nullable=False),
        sa.Column("config_fp", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("project_id", "operation_id",
                                name="pk_capture_cache"),
    )
