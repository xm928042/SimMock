"""0051: bank_variables 双 scope 化（interface/global）+ 捕获快照表退役。

Revision ID: 0051
Revises: 0050

**本迁移仅支持 MySQL**（2026-10-13 裁决）：生产即 MySQL（DEPLOY.md 的唯一 DB
要求），SQLite 已不是受支持的迁移目标，所以这里**没有** SQLite 分支。dialect
不是 mysql 时**显式抛 RuntimeError**，不静默跳过 —— 静默跳过会留下 schema
漂移（版本号推进到 0051、结构却没改），那比直接失败难查得多。

⚠️ 连带影响：任何「SQLite 全链 0→head」的用例都会在这里炸。`tests/
test_migrations.py` 里跑 SQLite 全链的那几条已**钉在 0050**（最后一个支持
SQLite 的版本）：test_alembic_upgrade_head_creates_autoincrement_pk_... 与
test_0037_downgrade_gate_json_forms_sqlite。以后再写全链 SQLite 用例，
同样钉 0050。

MySQL 路径（本迁移的全部实现）：
add_column(api_id) → add_column(api_key 生成列，必须排在 api_id 之后)
→ drop 旧二元唯一约束 → create 三元唯一约束 → alter_column scope
server_default='global'。**不建 api_id 外键**（见下）。

**约束名与列序必须与 app/models/bank_variable.py 的 __table_args__ 逐字同构**：
``uq_bank_variables_project_api_name`` / ``(project_id, api_key, name)``。
差一个字符，ORM 侧就按另一个名字找约束 —— 这类漂移没有任何运行时会喊。
tests/test_migration_0051.py 直接从 information_schema 读列序比对。

downgrade 的两处已知损失（spec §9.4/§9.6，与快照表重建空表同级）：
1. 快照表建成**空表**，历史快照不恢复；
2. 接口级变量退化为项目级变量：旧唯一约束是二元的 (project_id, name)，
   比新的三元严，同名跨 scope 必须二选一（删行规则见
   ``_drop_legacy_name_collisions``；同名撞车时**删 interface 行、留 global
   行**，spec §9.6 已补记该分支语义）。

**api_id 无外键 —— 已裁决：去 FK 保 STORED**（2026-10-13 spec §4.1）：
MySQL 8.0 的实测规则是「**STORED 生成列的基列上不能加带 CASCADE / SET NULL /
SET DEFAULT 的外键**」——裸 FK 与 RESTRICT 可以通过，带级联动作的不行。
``ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY(api_id) ... ON DELETE CASCADE``
报 ``(1215, 'Cannot add foreign key constraint')``（实测；早期记录的
``ERROR 3192`` 未能复现，标记为未验证）。这不是迁移写法问题：只要模型声明里
``api_id`` 带 CASCADE 外键，``Base.metadata.create_all``（``conftest.py`` 的
autouse ``_init_db`` 用它建表）在 MySQL 上就会整条 error —— 实测 93 errors，
CI 的 MySQL 门禁（ci.yml:30，现 ``if: false``、R1 启用）一开即红。

两条出路（改 VIRTUAL 保 FK / 去 FK 保 STORED）里**取后者**：
``mockapi_schema.sql`` 第 3-4 行本就全项目不建外键，去掉 FK 后
模型 / 迁移 / DDL 脚本三面一致，且保住了 spec §4.1 围绕 STORED 的既有实证
（VIRTUAL 会推翻它）。**代价说清**：删接口时的 interface 行清理从
「FK 兜底 + 应用层」变成「唯一依赖应用层」—— 由
``app/services/cascade.py`` 的 ``cascade_delete_apis`` / ``cascade_delete_projects``
负责（``tests/test_bank_variable_cascade.py`` 守着，空头支票即数据完整性缺陷）。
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
_SNAP_TBL = "mockplat_bank_operation_capture_cache"
_OPS_TBL = "mockplat_bank_operations"

# 与 models/bank_variable.py 的 __table_args__ 逐字同构（Task 1 reviewer 的
# Cannot-verify 项）：名字 + 列序都不能差。
_UQ_NEW_NAME = "uq_bank_variables_project_api_name"
_UQ_NEW_COLS = ("project_id", "api_key", "name")
_UQ_OLD_NAME = "uq_bank_variables_project_name"
_UQ_OLD_COLS = ("project_id", "name")
# 没有 _FK_NAME 常量：**api_id 三面一致地不建外键**（模型 / 迁移 /
# mockapi_schema.sql，2026-10-13 裁决，见模块 docstring）。
# project_id → mockplat_projects 的外键不在本迁移职责内：它是 0011 建表时带的，
# MySQL 的 add_column / drop_column / 改唯一约束都**不重建表**，所以它原地不动。

log = logging.getLogger("alembic")


def _require_mysql() -> None:
    """不是 MySQL 就明确报错。

    为什么要抛而不是 return：本迁移只在 MySQL 上实现（2026-10-13 裁决）。
    静默 return 会让 alembic 把版本号推进到 0051 却什么都不改 —— 库看起来
    升完了，实际 api_id/api_key/新唯一约束一个都没有，等到请求期才发现。
    报错至少指向明确（"0051 不支持 SQLite"），而不是一堆奇怪的列缺失。
    """
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0051 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是受"
            "支持的迁移目标（2026-10-13 裁决，生产即 MySQL / DEPLOY.md）。"
            "在 SQLite 上跑全链迁移请钉在 0050；0051 的 SQLite 分支已删除。"
        )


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
    _require_mysql()
    op.add_column(_TBL, sa.Column("api_id", sa.Integer(), nullable=True))
    # api_key 必须排在 api_id 之后（生成列按名字引用它）
    op.add_column(_TBL, sa.Column(
        "api_key", sa.Integer(),
        sa.Computed("COALESCE(api_id, 0)", persisted=True), nullable=True))
    op.drop_constraint(_UQ_OLD_NAME, _TBL, type_="unique")
    op.create_unique_constraint(_UQ_NEW_NAME, _TBL, list(_UQ_NEW_COLS))
    # ⚠️ 这里**没有** create_foreign_key(fk_bank_variables_api)：**api_id 三面
    # 一致地无外键**（模型 / 迁移 / mockapi_schema.sql，2026-10-13 裁决）。
    # 不是"绕法"——是 MySQL 拒绝「STORED 生成列基列 + CASCADE 外键」(1215)，
    # 而 conftest 的 create_all 在 MySQL 上用同一份模型建表，声明 FK 就等于让
    # MySQL 测试路径整条 error。删接口时的 interface 行清理因此**唯一依赖
    # 应用层**：app/services/cascade.py 的 cascade_delete_apis（删项目走
    # cascade_delete_projects），测试见 tests/test_bank_variable_cascade.py。
    op.alter_column(_TBL, "scope", existing_type=sa.String(20),
                    server_default="global")
    # 存量 scope 回填。默认值（上面的 server_default）只管**新行**，已有行的
    # 'project' 得靠这条 UPDATE 换 —— 只换一半就是「一个库两种拼写并存」。
    op.execute(sa.text(f"UPDATE {_TBL} SET scope='global' WHERE scope='project'"))
    _rewrite_capture_rules_json({"bank": "interface", "project": "global"})
    # models/__init__.py 的导出已同批删掉（不删则 conftest 的 create_all 会把
    # 这里 DROP 掉的表建回来，测试库与 alembic 库 schema 分叉）
    op.drop_table(_SNAP_TBL)


def downgrade() -> None:
    _require_mysql()
    # 先按旧二元约束删同名撞车行，再动结构 —— 否则 create_unique_constraint
    # 会直接撞在撞车行上。
    _drop_legacy_name_collisions()
    # 没有 fk_bank_variables_api 可 drop：api_id 无外键是裁决后的稳态，
    # upgrade 那边就没建（见那边的说明），不是漏写。
    op.drop_constraint(_UQ_NEW_NAME, _TBL, type_="unique")
    op.create_unique_constraint(_UQ_OLD_NAME, _TBL, list(_UQ_OLD_COLS))
    op.drop_column(_TBL, "api_key")
    op.drop_column(_TBL, "api_id")
    op.alter_column(_TBL, "scope", existing_type=sa.String(20),
                    server_default="project")
    # 反向回填。**两个新值都要回**：'global' 是回填来的、'interface' 是原生
    # 的，只回 'global' 会把接口级行留成旧模型里不存在的 'interface'
    # （spec §9.2 记的 v3.2 漏反向，这里连 interface 一起回）。
    op.execute(sa.text(
        f"UPDATE {_TBL} SET scope='project' WHERE scope IN ('global','interface')"))
    _rewrite_capture_rules_json({"interface": "bank", "global": "project"})
    _recreate_snapshot_table()
