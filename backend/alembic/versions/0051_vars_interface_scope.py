"""0051: bank_variables 双 scope 化（interface/global）+ 捕获快照表退役。

Revision ID: 0051
Revises: 0050

**双库两套写法**（spec §9.1，v3.3 实证后的最终处方）：
- **MySQL**：add_column(api_id) → add_column(api_key 生成列，必须排在 api_id
  之后) → drop 旧二元唯一约束 → create 三元唯一约束 → create FK
  （ondelete CASCADE）→ alter_column scope server_default='global'。
- **SQLite：整表重建**。两条捷径都实测封死——``ALTER TABLE ADD`` 一个 STORED
  生成列只在**空表**上可行（有行直接报错），``batch_alter_table`` 拷贝
  generated 列被 SQLite 拒。所以反射旧列集 → 建 ``_new`` → 搬行 → DROP →
  RENAME → 重建二级索引。

**约束名与列序必须与 app/models/bank_variable.py 的 __table_args__ 逐字同构**：
``uq_bank_variables_project_api_name`` / ``(project_id, api_key, name)``。
差一个字符，SQLite 侧会静默建出另一套约束，而 ORM 侧仍按模型名报错 ——
这类漂移没有任何运行时会喊。

列集一律**反射**得来，不手抄：0011 建表、0037 加 source，谁哪天再加一列
都不该让本迁移静默丢数据。

downgrade 的两处已知损失（spec §9.4/§9.6，与快照表重建空表同级）：
1. 快照表建成**空表**，历史快照不恢复；
2. 接口级变量退化为项目级变量：旧唯一约束是二元的 (project_id, name)，
   比新的三元严，同名跨 scope 必须二选一（删行规则见
   ``_drop_legacy_name_collisions``）。
**MySQL 侧不建 api_id 外键（本迁移对 brief 骨架的唯一实质偏离，已实证）**：
MySQL 8.0 有一条硬限制——**不能给 STORED 生成列的基列加外键**，
``ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY(api_id)`` 直接报
``ERROR 3192: Cannot add foreign key on the base column of stored column``
（同一条语句在 SQLite 上没问题，双库分歧就在这）。实测三种绕法全部无效：
``SET foreign_key_checks=0``、先建 api_id 索引、把 FK 挪到生成列之前加
（那时 ADD 生成列会反过来报同一个错）。``Base.metadata.create_all`` 在
MySQL 上同样建不出这张表（`test_migration_0051.py` 的同款复现见实施报告），
所以这不是迁移写法问题，是**模型声明本身在 MySQL 上不可建**。

两条出路（需 Task 1 跟进，本迁移不代决）：
1. 模型去掉 api_id 的 ForeignKey，删除清理走应用层 `cascade.py`
   —— 与 mockapi_schema.sql 第 4 行「本脚本不创建外键约束」的既有口径一致；
2. `api_key` 改 VIRTUAL（`persisted=False`）：实测 VIRTUAL 下 FK 与三元
   唯一约束都能建（VIRTUAL 不受 3192 限制）。

在模型改定之前，MySQL 侧的删除清理只能靠 cascade.py，alembic 库与
create_all 库在 MySQL 上**本来就不一致**（后者直接建不出来）。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

_TBL = "mockplat_bank_variables"
_NEW = "mockplat_bank_variables_new"
_SNAP_TBL = "mockplat_bank_operation_capture_cache"
_OPS_TBL = "mockplat_bank_operations"

# 与 models/bank_variable.py 的 __table_args__ 逐字同构（Task 1 reviewer 的
# Cannot-verify 项）：名字 + 列序都不能差。
_UQ_NEW_NAME = "uq_bank_variables_project_api_name"
_UQ_NEW_COLS = ("project_id", "api_key", "name")
_UQ_OLD_NAME = "uq_bank_variables_project_name"
_UQ_OLD_COLS = ("project_id", "name")
# 没有 _FK_NAME 常量：MySQL 侧建不了这个外键（模块 docstring 的 3192），
# SQLite 侧的外键在 _sqlite_rebuild 里随建表 DDL 一起出，且与模型一样**不命名**
# （命名会让 create_all 与迁移建的库在 SQLite 上长得不一样）。

log = logging.getLogger("alembic")


def _is_mysql() -> bool:
    return op.get_bind().dialect.name == "mysql"


# ---------------------------------------------------------------------------
# SQLite 整表重建
# ---------------------------------------------------------------------------


def _sqlite_rebuild(*, with_api: bool, scope_default: str) -> None:
    """SQLite 唯一可行的改表写法，见模块 docstring 的实证记录。

    ``with_api`` = 目标形状带不带 api_id / api_key：upgrade 传 True，
    downgrade 传 False。``scope_default`` 是目标形状里 scope 列的 DB 层
    默认值（upgrade='global' / downgrade='project'）——反射下来的旧默认值
    必须显式换掉，否则 SQLite 会留着 'project'，而 ORM 侧的 Python default
    是 'global'，两边对不上。
    """
    bind = op.get_bind()
    md = sa.MetaData()
    old = sa.Table(_TBL, md, autoload_with=bind)
    old_names = [c.name for c in old.columns]

    cols: list = []
    for c in old.columns:
        if c.name in ("api_id", "api_key"):
            # 生成列 / 归属列由本函数按 with_api 决定加不加，不走反射
            continue
        if c.name == "scope":
            cols.append(
                sa.Column("scope", c.type, nullable=False,
                          server_default=scope_default)
            )
        elif c.primary_key:
            cols.append(
                sa.Column(c.name, c.type, primary_key=True, autoincrement=True,
                          nullable=c.nullable, server_default=c.server_default)
            )
        else:
            cols.append(
                sa.Column(c.name, c.type, nullable=c.nullable,
                          server_default=c.server_default)
            )
        if c.name == "scope" and with_api:
            # 被引用表必须也反射进同一个 MetaData，否则 SQLAlchemy 编译
            # CREATE TABLE 时抛 NoReferencedTableError（实测）。
            sa.Table("mockplat_apis", md, autoload_with=bind)
            # 声明顺序与 models/bank_variable.py 一致：api_id 必须先于 api_key
            # （生成列按名字引用它）。
            cols.append(
                sa.Column("api_id", sa.Integer(),
                          sa.ForeignKey("mockplat_apis.id", ondelete="CASCADE"),
                          nullable=True)
            )
            cols.append(
                sa.Column("api_key", sa.Integer(),
                          sa.Computed("COALESCE(api_id, 0)", persisted=True),
                          nullable=True)
            )
    if with_api:
        cols.append(sa.UniqueConstraint(*_UQ_NEW_COLS, name=_UQ_NEW_NAME))
    else:
        cols.append(sa.UniqueConstraint(*_UQ_OLD_COLS, name=_UQ_OLD_NAME))

    new = sa.Table(_NEW, md, *cols)
    new.create(bind=bind)

    new_names = [c.name for c in new.columns]
    generated = {c.name for c in new.columns if c.computed is not None}
    # 搬行跳过两类列：
    # - 生成列：禁写（SQLite 实测 "cannot INSERT into generated column"）；
    # - 新表有、旧表没有的列（downgrade 方向的 api_id/api_key）：旧表选不出来。
    insert_cols = [n for n in new_names if n not in generated and n in old_names]
    collist = ", ".join(insert_cols)
    log.info("0051 SQLite 重建 %s → %s，搬列 %s", _TBL, _NEW, collist)
    bind.execute(sa.text(
        f"INSERT INTO {_NEW} ({collist}) SELECT {collist} FROM {_TBL}"))
    bind.execute(sa.text(f"DROP TABLE {_TBL}"))
    bind.execute(sa.text(f"ALTER TABLE {_NEW} RENAME TO {_TBL}"))

    # 二级索引随旧表一起被 DROP 掉了，按原名重建。用 _NEW 名字建会在 RENAME
    # 后留下一个 "_new" 后缀的索引，与 create_all 建的不一致。
    # 不硬编码索引名：旧表上有几个就重建几个（现在只有 project_id 一个）。
    for idx in old.indexes:
        if not idx.name:
            continue
        op.create_index(idx.name, _TBL, [c.name for c in idx.columns])


# ---------------------------------------------------------------------------
# 存量 capture_rules JSON 重写
# ---------------------------------------------------------------------------


def _rewrite_capture_rules_json(mapping: dict[str, str]) -> None:
    """逐行重写 ``mockplat_bank_operations.capture_rules`` 里的 scope 取值。

    为什么必须搬存量 JSON：capture_rules 是用户写在操作上的规则，
    「"scope":"bank"」在改名后就是一个谁都不认的值 —— 请求期既不落库也不
    报错，静默失效。本地 mockapi.db 是空库无数据可验（spec §9.3 记录在案），
    所以这段代码只能靠 test_migration_0051.py 里造的 capture_rules 行覆盖。

    脏数据守卫（与 0037 的 pre_steps 同款口径）：解不出 JSON / 不是 list /
    元素不是 dict 的行**跳过并告警**，不中断整库升级 —— 迁移跑到一半崩在
    「DDL 已提交、版本号未推进」的半迁移状态，比留一行脏数据难收拾得多。
    """
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        f"SELECT id, capture_rules FROM {_OPS_TBL}")).fetchall()
    for op_id, raw in rows:
        if raw is None:
            continue
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        if not isinstance(raw, str):
            log.warning("0051 capture_rules 非文本值，操作 %s 跳过", op_id)
            continue
        try:
            rules = json.loads(raw)
        except ValueError:
            log.warning("0051 capture_rules 不是合法 JSON，操作 %s 跳过", op_id)
            continue
        if not isinstance(rules, list):
            log.warning("0051 capture_rules 不是 list，操作 %s 跳过", op_id)
            continue
        changed = False
        for rule in rules:
            if isinstance(rule, dict) and rule.get("scope") in mapping:
                rule["scope"] = mapping[rule["scope"]]
                changed = True
        if changed:
            conn.execute(sa.text(
                f"UPDATE {_OPS_TBL} SET capture_rules=:c WHERE id=:i"),
                {"c": json.dumps(rules, ensure_ascii=False), "i": op_id})


# ---------------------------------------------------------------------------
# downgrade 专用：旧二元约束下的同名撞车
# ---------------------------------------------------------------------------


def _drop_legacy_name_collisions() -> int:
    """downgrade 专用：把 (project_id, name) 上撞车的行删到只剩一行。

    旧唯一约束是二元的 (project_id, name)，比新的三元严 —— 新约束下
    「global 与 interface 同名」「两个接口各自同名」都合法，回到旧约束必须
    二选一。规则按 spec §9.6「行保留为 global 行」定死：同组**有 global 行
    就只留 global 行**（接口级归属信息丢失 = 已知损失），否则留 id 最小的
    interface 行（退化为 project 行）。

    只删 interface 行：新约束已保证同组最多一个 global 行，global 行永不删。

    用 Python 而不是一条 DELETE：MySQL 不许「删一张正在被子查询读的表」，
    包一层派生表能让 SQL 变得很难读；变量表行数上界是 项目数 × 变量名数，
    全读进来算一遍的代价可以忽略。无 interface 行时一行 SQL 都不发。
    """
    conn = op.get_bind()
    iface = conn.execute(sa.text(
        f"SELECT COUNT(*) FROM {_TBL} WHERE api_id IS NOT NULL")).scalar()
    if not iface:
        return 0
    rows = conn.execute(sa.text(
        f"SELECT id, project_id, name, api_id FROM {_TBL}")).fetchall()

    global_keys: set[tuple] = set()
    iface_ids: dict[tuple, list[int]] = defaultdict(list)
    for vid, pid, name, api_id in rows:
        if api_id is None:
            global_keys.add((pid, name))
        else:
            iface_ids[(pid, name)].append(vid)

    drop: list[int] = []
    for key, ids in iface_ids.items():
        if key in global_keys:
            # 同组有 global 行：接口行整组让位
            drop.extend(ids)
        else:
            # 同组只有接口行：留 id 最小的那个
            ids.sort()
            drop.extend(ids[1:])
    if not drop:
        return 0
    log.warning(
        "0051 downgrade：旧唯一约束 (project_id, name) 容不下同名跨 scope，"
        "删除 %d 行接口级变量（spec §9.6 已知损失）", len(drop))
    for start in range(0, len(drop), 500):
        chunk = drop[start:start + 500]
        marks = ", ".join(str(int(i)) for i in chunk)
        conn.execute(sa.text(f"DELETE FROM {_TBL} WHERE id IN ({marks})"))
    return len(drop)


def _recreate_snapshot_table() -> None:
    """downgrade 时把快照表建成**空表**（0042 的建表逐字照抄）。

    历史快照不恢复 —— 已知损失，与「接口级变量退化为项目级」同级
    （spec §9.4）。照抄 0042 而不是反射：此刻表已被 DROP，没有可反射的对象；
    两张表长得不一样就等于 downgrade 后少了一张表的形状。
    """
    op.create_table(
        _SNAP_TBL,
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.Integer(), nullable=False),
        sa.Column("captures", sa.JSON(), nullable=False),
        sa.Column("captured_at", sa.BigInteger(), nullable=False),
        sa.Column("config_fp", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("project_id", "operation_id",
                                name="pk_capture_cache"),
    )


# ---------------------------------------------------------------------------
# upgrade / downgrade
# ---------------------------------------------------------------------------


def upgrade() -> None:
    if _is_mysql():
        op.add_column(_TBL, sa.Column("api_id", sa.Integer(), nullable=True))
        # api_key 必须排在 api_id 之后（生成列按名字引用它）
        op.add_column(_TBL, sa.Column(
            "api_key", sa.Integer(),
            sa.Computed("COALESCE(api_id, 0)", persisted=True), nullable=True))
        op.drop_constraint(_UQ_OLD_NAME, _TBL, type_="unique")
        op.create_unique_constraint(_UQ_NEW_NAME, _TBL, list(_UQ_NEW_COLS))
        # ⚠️ 这里**没有** create_foreign_key(fk_bank_variables_api)：MySQL 8.0
        # 禁止给 STORED 生成列的基列加外键（ERROR 3192），实测无绕法，
        # 详见模块 docstring。SQLite 侧 FK 在整表重建里建上了（SQLite 无此限制）。
        # 删接口时的变量清理在 MySQL 上靠 app/services/cascade.py 应用层完成。
        op.alter_column(_TBL, "scope", existing_type=sa.String(20),
                        server_default="global")
    else:
        _sqlite_rebuild(with_api=True, scope_default="global")
    # 存量 scope 回填（0033 老坑：SQLite 无 ALTER COLUMN，默认值靠整表重建换，
    # 数据靠这条 UPDATE 换 —— 两边都得换，只换一半就是「两种拼写并存」）
    op.execute(sa.text(f"UPDATE {_TBL} SET scope='global' WHERE scope='project'"))
    _rewrite_capture_rules_json({"bank": "interface", "project": "global"})
    # models/__init__.py 的导出已同批删掉（不删则 conftest 的 create_all 会把
    # 这里 DROP 掉的表建回来，测试库与 alembic 库 schema 分叉）
    op.drop_table(_SNAP_TBL)


def downgrade() -> None:
    # 先按旧二元约束删同名撞车行，再动结构 —— 否则 MySQL 侧
    # create_unique_constraint 会直接撞在撞车行上，SQLite 侧搬行也会被拒。
    _drop_legacy_name_collisions()
    if _is_mysql():
        # 没有 fk_bank_variables_api 可 drop（upgrade 时就没建，见那边的说明）
        op.drop_constraint(_UQ_NEW_NAME, _TBL, type_="unique")
        op.create_unique_constraint(_UQ_OLD_NAME, _TBL, list(_UQ_OLD_COLS))
        op.drop_column(_TBL, "api_key")
        op.drop_column(_TBL, "api_id")
        op.alter_column(_TBL, "scope", existing_type=sa.String(20),
                        server_default="project")
    else:
        _sqlite_rebuild(with_api=False, scope_default="project")
    # 反向回填。**两个新值都要回**：'global' 是回填来的、'interface' 是原生
    # 的，只回 'global' 会把接口级行留成旧模型里不存在的 'interface'
    # （spec §9.2 记的 v3.2 漏反向，这里连 interface 一起回）。
    op.execute(sa.text(
        f"UPDATE {_TBL} SET scope='project' WHERE scope IN ('global','interface')"))
    _rewrite_capture_rules_json({"interface": "bank", "global": "project"})
    _recreate_snapshot_table()
