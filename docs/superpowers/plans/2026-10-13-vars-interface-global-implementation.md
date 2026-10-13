# 变量体系重设计（interface/global 双层持久变量）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把变量体系从 bank(请求期捕获)/project(落库) 重设计为 interface(接口级持久变量，对标 Postman collection variables)/global(项目级持久变量) 两个一词一义的层级，修复联想/回显/AI 自校验错误，落地接口级变量管理面，退役 capture_cache 快照层。

**Architecture:** bank_variables 单表双 scope（api_id 可空 + generated column api_key 解 MySQL NULL 唯一坑）；落库桶 writes 只收真实捕获（fallback 结构性不落库，执行器签名不变）；mock 渲染管线一次查询读两层持久值、内存合入本次捕获；capture_cache 快照层整体退役，预览/回显改读变量表真值；用户面硬切（未上线，无兼容窗口）。

**Tech Stack:** FastAPI + SQLAlchemy 2.0.36 + alembic 1.13.3（**MySQL 唯一方言**——生产/开发/测试同一引擎，2026-10-13 用户裁决）、Jinja2 模板引擎、Vue 3 + Monaco 编辑器、pytest + node:test（.mts 守卫）。

**Spec:** `docs/superpowers/specs/2026-10-13-vars-interface-global-redesign-design.md`（v3.3 五轮审计定稿，783 行——执行每个 task 前必读对应章节）

## Global Constraints

以下为 spec 的项目级约束，每个 task 的验收都隐含包含：

- **硬切无兼容**：`vars.bank`/`vars.project`/`scope:'bank'|'project'` 一律改新值，不做别名、不留迁移窗口（用户裁决：未上线）。
- **词汇表只有两个词**：`interface`（api_id 非空，scope='interface'）/ `global`（api_id NULL，scope='global'），全链路一词一义。
- **generated column**：`api_key = Column(Integer, Computed("COALESCE(api_id, 0)", persisted=True), nullable=True)`——**STORED，persisted=True 必须显式**；**任何代码禁止显式写/order_by api_key**。
- **`api_id` 无外键**（2026-10-13 执行期裁决）：MySQL 拒绝「STORED 生成列基列 + CASCADE FK」(实测 1215)，而 `create_all` 是测试库的建表路径（该路径当时双引擎、现仅 MySQL）。去 FK 保 STORED——模型/迁移/`mockapi_schema.sql` 三面一致。**api/项目删除的变量清理唯一依赖 `cascade.py` 应用层**——已实现并接线到 5 条删接口路径（`da35494`），有路由级用例 + 变异验证。
- **（已作废 2026-10-13 执行期改判）** ~~SQLite 整表重建必须保留反射到的既有外键~~——该路径（`_sqlite_rebuild`）已于 `2d9776f` 整段删除、0051 转 MySQL-only，本条不再适用。保留此行仅为记录「该风险曾被发现、随路径删除而消解」。
- **ORM 模型是 create_all 唯一真源**：`models/bank_variable.py` 的 `__table_args__` 必须与迁移同构（`UniqueConstraint("project_id","api_key","name", name="uq_bank_variables_project_api_name")`）——不改则**测试库**（`conftest.py` 的 `create_all`）永远带旧约束，同名跨 scope 撞 IntegrityError 被 upsert best-effort 吞成「已写入但没进去」。
- **（已作废 2026-10-13 执行期改判）** ~~SQLite 迁移 = 整表重建~~（`_sqlite_rebuild` 已随 0051 转 MySQL-only 整段删除）。迁移统一走 **MySQL ALTER 路径**；应用自身存储的 SQLite 由 Task 2b/2c 清理，B 类（用户数据源）保留。
- **落库桶 writes 只收真实捕获**（`{name: {"value": v, "scope": s}}`）；fallback 只进 bank 内存桶，结构性不落库；`execute_steps_detailed` 返回三元组签名**不变**。
- **None 滤除三处**：`execute_steps_detailed` 组 writes 时、mock.py 内存合并处（`if v is not None`）、`bank.py::_write_project_vars` 组 writes 时。
- **同名跨 scope 在内存 writes 桶内后写覆盖先写**（dict 以 name 为键）；DB 层两行两值只对不同写入路径成立。
- **「只写变化值」判据**：值不同 **或** source 还不是「自动写入」；返回值 skipped **只有值超限一种原因**——「值没变」绝不进 skipped。
- **每阶段一次 commit**（前置/后置各一次 upsert，非单事务）。
- **读端全部加 scope/api_id 过滤**：mock 装载、list_variables、list_variable_names、create_variable 查重、bank-usage 清单（bank.py:561）、预览回退查询（template_tools.py:264-282）共六处；`list_variables` 不传 scope 默认 `global`；`list_variables` 收 `scope=interface` 不带 `api_id` → 400。
- **变量名裸名正则** `[a-zA-Z_][a-zA-Z0-9_]*` 不变；值上限 65535 字节按字节判不变。
- **测试库 = MySQL（用户 2026-10-13 裁决）**：生产即 MySQL（DEPLOY.md 的唯一 DB 要求；`dev-start.sh` 起的就是 MySQL 容器），**不再跑 SQLite 双份**。本计划所有 `pytest` 一律加前缀
  `MOCKAPI_DB_URL="mysql+aiomysql://root:root@127.0.0.1:13306/<库名>"`（库不存在先 `CREATE DATABASE`；容器 `mockapi-mysql` 由 `dev-start.sh`/`docker start` 拉起）。
  ⚠️ 随之而来的三条，实施者必须知道：① **应用自身存储的 SQLite 全面移除**（用户 2026-10-13 裁决 A 全清，见 Task 2b/2c）——0051 已是 MySQL-only（`_sqlite_rebuild` 已删、非 MySQL 抛 `RuntimeError`），其余迁移的 SQLite 分支与 `with_variant(SQLITE_INTEGER)` 由 Task 2c 清；**B 类（用户数据源功能的 SQLite）保留不动**；② **MySQL 失败基线需重新测量**（已测得 15 failed / 3145 passed），SQLite 的约 50 条基线不适用；③ MySQL 全量套件明显慢于内存 SQLite（实测 7–27 分钟），单次验收门预算按实测给。
  `npx vue-tsc --noEmit` 当前 3 条 error 全在 varTokens.ts（本次必修）；`.vue` 改动必须跑 build。
- **并行会话归属**：工作区有 7 个 M 状态 .mts + 未提交迁移 0049/0050 + 若干未跟踪文件；每个 task 实施前 `git status` 确认归属，`git add` 只加本 task 文件。

## Review Focus

spec 沉默或易被实现者臆测的输入/失败模式，最可能咬到用户的排前，每条测试钉到 owning task：

1. **同名跨 scope 的读写**：global.token 与 api#5 的 interface.token 必须两行两值互不覆盖，建/改/查重/预览/补全名册五条路径都不混 → Task 4/5/8/10 各有守卫。
2. **捕到但为空（None）**：零命中写 None 不得击穿「上次持久值」兜底（渲染出字符串 "None" 比报错更坏），且不得持久化 NULL → Task 5。
3. **MySQL 有存量行数据的迁移**：空库通过不算验（spec 的旧处方就死在空库验证上）；存量行 + 旧约束库 upgrade/downgrade 往返 → Task 2（已达成，见 `test_migration_0051.py` 与 alembic-head 守卫）；SQLite 侧已随 A 全清退出验收。
4. **接口级变量泄漏进 global**：mock 渲染、upsert 谓词、列表/名册/usage、预览四条路径，漏一处就是 §1.1 那种「名单与真实运行不一致」bug 换形式复现 → Task 4/5/8/10。
5. **upsert best-effort 吞异常**：DB 异常只记 warning，「已写入但没进去、界面零提示」——所有写入测试必须**回读验证**，不能只测不报错 → Task 4。

---

## 第一期「止血」：scope 改名 + 迁移 + 落库链路 + 名单修复 + AI 双键前置件

### Task 1: ORM 模型与 schema 层 scope 改名 + 新约束声明

**Files:**
- Modify: `backend/app/models/bank_variable.py`（api_id 列、api_key Computed 列、scope default、__table_args__）
- Modify: `backend/app/schemas/bank.py:33`（CaptureRule.scope Literal+默认）
- Modify: `backend/app/schemas/bank.py:370-393`（VariableBase.scope Literal+默认、VariableUpdate/VariableRead 加 api_id）
- Test: `backend/tests/test_bank_variable_model.py`（新建）

**Interfaces:**
- Produces: `BankVariable.api_id: int | None`、`BankVariable.api_key`（generated，禁写）、
  `BankVariable.scope` default `'global'`；`CaptureRule.scope: Literal["interface","global"] = "interface"`；
  `VariableBase.scope: Literal["global","interface"] = "global"`；`VariableUpdate.api_id: int | None`；
  `VariableRead.api_id/api_name: int | None / str | None`。

- [ ] **Step 1: 写失败测试**（create_all 四例 + 默认值守卫）

```python
# backend/tests/test_bank_variable_model.py
"""ORM 层唯一约束与 scope 语义（create_all 路径 = 测试库唯一真源）。"""
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.bank_variable import BankVariable


@pytest.mark.asyncio
async def test_unique_constraints_across_scopes(session, project):
    """四例：global 同名互斥 / global+interface 同名共存 / 两 api 同名共存 / ORM 不写 api_key。"""
    async def mk(name, api_id=None, scope="global"):
        session.add(BankVariable(project_id=project.id, name=name, value="v",
                                 api_id=api_id, scope=scope))
        await session.commit()
    await mk("tok")                                    # global 第一行
    with pytest.raises(IntegrityError):
        await mk("tok")                                # global 同名 → 互斥
    await session.rollback()
    await mk("tok", api_id=None, scope="interface")    # interface 但 api_id NULL → 也撞 api_key=0
    # ↑ 这行必须失败：scope='interface' 而 api_id NULL 是非法组合（Task 8 加校验），
    #   在模型层表现为撞 api_key=0 唯一槽
    await session.rollback()
```

```python
def test_scope_defaults_are_deliberately_different():
    """CaptureRule 缺省 interface（规则），VariableBase 缺省 global（手工变量）——故意不同，防混记。"""
    from app.schemas.bank import CaptureRule, VariableCreate
    assert CaptureRule(var="x").scope == "interface"
    assert VariableCreate(name="x").scope == "global"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && python -m pytest tests/test_bank_variable_model.py -x -q`
Expected: FAIL（`api_id`/`api_key` 属性不存在 / UniqueConstraint 未换）

- [ ] **Step 3: 实现**

```python
# models/bank_variable.py —— __init__ 后补列（api_id 必须先于 api_key 声明）
    api_id = Column(Integer, nullable=True)   # 无 FK —— 见 Global Constraints 的执行期裁决
    api_key = Column(Integer, Computed("COALESCE(api_id, 0)", persisted=True), nullable=True)
    scope = Column(String(20), nullable=False, default="global")   # 原 "project"
```
```python
# __table_args__（原 :159 单约束处）
        UniqueConstraint("project_id", "api_key", "name",
                         name="uq_bank_variables_project_api_name"),
```
```python
# schemas/bank.py:33
    scope: Literal["interface", "global"] = Field("interface", description="interface=接口级落库 / global=项目级落库")
# :370 VariableBase
    scope: Literal["global", "interface"] = "global"
    api_id: int | None = None
# VariableUpdate（独立类，不继承 VariableBase）同加 api_id: int | None = None
# VariableRead 加 api_id: int | None = None; api_name: str | None = None
```

- [ ] **Step 4: 运行确认通过 + 全量回归**

Run: `cd backend && python -m pytest tests/test_bank_variable_model.py -q && python -m pytest tests/ -q -x --ignore=tests/test_capture_snapshot.py --ignore=tests/test_capture_snapshot_api.py 2>&1 | tail -5`
Expected: 新测试 PASS；回归失败集与动手前记录的基线一致（按失败函数体归因，不背新锅）

- [ ] **Step 5: Commit**

```bash
git add backend/app/models/bank_variable.py backend/app/schemas/bank.py backend/tests/test_bank_variable_model.py
git commit -m "refactor(vars): bank_variables 加 api_id/api_key 生成列，scope 默认 global，唯一约束三元化"
```

### Task 2: alembic 0051 双库迁移

**Files:**
- Create: `backend/alembic/versions/0051_vars_interface_scope.py`
- Modify: `backend/tests/test_migrations.py`（两条跑 **SQLite 全链**的用例钉到 `0050`：
  `test_alembic_upgrade_head_creates_autoincrement_pk_...` 与 `test_0037_downgrade_gate_json_forms_sqlite`）
- ~~Modify: `backend/app/models/__init__.py:18/:43`（删 BankOperationCaptureCache 导出）~~
  —— **已撤销**（2026-10-13 执行期）：0051 不再 DROP 快照表，删导出的唯一理由
  （防 create_all 复活已 DROP 的表）随之消失，该文件保持不变
- Modify: `backend/app/models/bank_variable.py:145-160`（**去 api_id 的 ForeignKey**——见 Global Constraints 执行期裁决；project_id FK 保留）
- Modify: `backend/app/services/cascade.py`（**补 BankVariable 清理**：删 api → 该 api 的 interface 行；删项目 → 该项目全部行。FK 已去后这是唯一防线）
- Modify: `mockapi_schema.sql:325-340`（同步新形状：api_id + STORED 生成列 + 新唯一约束 + scope default 'global'，不建 FK）
- Test: `backend/tests/test_migration_0051.py`（新建：**MySQL 端到端**，有存量行的
  upgrade/downgrade 往返 + §9.6 撞车的两条分支 + SQLite 明确拒绝的守卫）
- Test: `backend/tests/test_bank_variable_cascade.py`（新建：删 api / 删项目 → 变量行被清）

**Interfaces:**
- Consumes: Task 1 的模型声明（迁移与模型必须同构）
- Produces: 迁移后 `mockplat_bank_variables` 有 api_id + api_key(generated) + 新唯一约束；
  `api_id` 无 FK，删接口 / 删项目的变量清理由 `cascade.py` 负责
  （`purge_interface_variables_for_apis` 已接线进 5 条删接口路径）；
  **快照表不 DROP**（该动作移入 Task 11 的 0052）。

**执行期裁决记录（2026-10-13）**：MySQL 拒绝「STORED 生成列基列 + CASCADE FK」（实测 1215），
create_all 是 SQLite/MySQL 两种测试模式的建表路径 → 去 FK 保 STORED。教训：spec 阶段的
"已验证"若建立在空库/单库上，必须在**两库 + 有存量行**条件下重验（本条已进 §12 DoD）。

**执行期改判 2（同日，用户裁决）：0051 转 MySQL-only**。生产即 MySQL（DEPLOY.md 唯一 DB
要求）→ 删掉整条 SQLite 路径（`_sqlite_rebuild`），dialect 非 mysql 时显式 RuntimeError。
**下方 Step 1/Step 3 里所有 SQLite 处方（整表重建、`_sqlite_rebuild`、
`PRAGMA` 断言）一律作废**，以实际交付的 `0051_vars_interface_scope.py` 为准。

**执行期改判 3（同日）：0051 不 DROP 快照表**。DDL 与"引用它的代码"必须同批进退——0051
DROP 而 `cascade.py` / `capture_cache.py` / capture-snapshot 端点仍在引用，会在 alembic
建的 MySQL 库上造成破损窗口（删项目 1146→500）。**下方 Step 3 骨架里的
`op.drop_table(...)` 与 downgrade 的重建空表均作废**，该动作移入 Task 11（0052）。

- [ ] **Step 1: 写失败测试**（有行数据的 SQLite 库往返——空库通过不算）

```python
# backend/tests/test_migration_0051.py
"""0051 双库行为。SQLite 侧必须整表重建；有存量行是硬要求（空库验证曾导致 spec 处方全错）。"""
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from tests.conftest import _sqlite_tables_present


@pytest.fixture
def alembic_cfg():
    return Config("backend/alembic.ini")


@pytest.mark.asyncio
async def test_sqlite_upgrade_with_existing_rows(alembic_cfg, sqlite_file_engine):
    """造 3 行存量（含同名不同 scope 前身）+ 旧约束库，upgrade 后：列在、约束换、行不丢。"""
    # 1) 建旧形状库（create_all 旧模型不可得——直接用迁移链：upgrade 0049 再手工插行）
    await _run(alembic_cfg, sqlite_file_engine, "upgrade", "0042")
    async with sqlite_file_engine.begin() as c:
        await c.execute(text("INSERT INTO mockplat_bank_variables (project_id,name,value,scope,source) VALUES (1,'a','1','project','手动'),(1,'b','2','project','手动')"))
    await _run(alembic_cfg, sqlite_file_engine, "upgrade", "head")   # 跑到 0051
    async with sqlite_file_engine.begin() as c:
        cols = (await c.execute(text("PRAGMA table_info(mockplat_bank_variables)"))).fetchall()
        names = {r[1] for r in cols}
        assert {"api_id", "api_key", "scope"} <= names
        rows = (await c.execute(text("SELECT name, scope FROM mockplat_bank_variables ORDER BY name"))).fetchall()
        assert rows == [("a", "global"), ("b", "global")]          # scope 回填
        # 新约束生效：global 同名再插必拒
        with pytest.raises(Exception):
            await c.execute(text("INSERT INTO mockplat_bank_variables (project_id,name,value,scope,source) VALUES (1,'a','x','global','手动')"))
    assert not await _sqlite_tables_present(sqlite_file_engine, ["mockplat_bank_operation_capture_cache"])


@pytest.mark.asyncio
async def test_sqlite_downgrade_roundtrip(alembic_cfg, sqlite_file_engine):
    """downgrade 后：列消失、scope 回 'project'、行保留（interface 行退化为 project=已知损失）。"""
    await _run(alembic_cfg, sqlite_file_engine, "upgrade", "head")
    await _run(alembic_cfg, sqlite_file_engine, "downgrade", "0042")
    async with sqlite_file_engine.begin() as c:
        cols = {r[1] for r in (await c.execute(text("PRAGMA table_info(mockplat_bank_variables)"))).fetchall()}
        assert "api_id" not in cols and "api_key" not in cols
        rows = (await c.execute(text("SELECT scope FROM mockplat_bank_variables"))).fetchall()
        assert all(r[0] == "project" for r in rows)
    assert await _sqlite_tables_present(sqlite_file_engine, ["mockplat_bank_operation_capture_cache"])  # 重建空表
```

（`_run` helper：`command.upgrade/downgrade`，engine 用文件库非内存——conftest 已有文件库 fixture 模式可循；MySQL 侧同结构一条，标 `@pytest.mark.mysql`，本地实跑记录命令与结果。）

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_migration_0051.py -x -q` → FAIL（0051 不存在）

- [ ] **Step 3: 实现迁移**（骨架，严格按 spec §9）

```python
"""0051_vars_interface_scope.py — bank_variables 双 scope 化 + 快照表退役。"""
from __future__ import annotations
import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"      # 0050_user_session_version 已是 head；实施前确认归属
branch_labels = None
depends_on = None


def _is_mysql() -> bool:
    return op.get_bind().dialect.name == "mysql"


def upgrade() -> None:
    if _is_mysql():
        op.add_column("mockplat_bank_variables", sa.Column("api_id", sa.Integer(), nullable=True))
        op.add_column("mockplat_bank_variables", sa.Column(
            "api_key", sa.Integer(), sa.Computed("COALESCE(api_id, 0)", persisted=True), nullable=True))
        op.drop_constraint("uq_bank_variables_project_name", "mockplat_bank_variables", type_="unique")
        op.create_unique_constraint("uq_bank_variables_project_api_name", "mockplat_bank_variables",
                                    ["project_id", "api_key", "name"])
        op.create_foreign_key("fk_bank_variables_api", "mockplat_bank_variables",
                              "mockplat_apis", ["api_id"], ["id"], ondelete="CASCADE")
        op.alter_column("mockplat_bank_variables", "scope", existing_type=sa.String(20),
                        server_default="global")   # 0033 老坑：SQLite 无 ALTER COLUMN
    else:
        _sqlite_rebuild(with_api=True)
    op.execute("UPDATE mockplat_bank_variables SET scope='global' WHERE scope='project'")
    _rewrite_capture_rules_json({"bank": "interface", "project": "global"})
    op.drop_table("mockplat_bank_operation_capture_cache")


def downgrade() -> None:
    if _is_mysql():
        op.drop_constraint("fk_bank_variables_api", "mockplat_bank_variables", type_="foreignkey")
        op.drop_constraint("uq_bank_variables_project_api_name", "mockplat_bank_variables", type_="unique")
        op.create_unique_constraint("uq_bank_variables_project_name", "mockplat_bank_variables",
                                    ["project_id", "name"])
        op.drop_column("mockplat_bank_variables", "api_key")
        op.drop_column("mockplat_bank_variables", "api_id")
        op.alter_column("mockplat_bank_variables", "scope", existing_type=sa.String(20),
                        server_default="project")
    else:
        _sqlite_rebuild(with_api=False)     # 整表重建，裸 drop_column 实测失败
    op.execute("UPDATE mockplat_bank_variables SET scope='project' WHERE scope='global'")
    _rewrite_capture_rules_json({"interface": "bank", "global": "project"})
    op.create_table("mockplat_bank_operation_capture_cache", ...)   # 抄 0042 的建表，空表
```

`_sqlite_rebuild(with_api)`：`sa.Table("mockplat_bank_variables", sa.MetaData(), autoload_with=op.get_bind())` 反射旧列集（**勿手抄——0011 建表 + 0037 加 source**）→ 建 `mockplat_bank_variables_new`（全列 + 条件含 api_id/api_key Computed + 新/旧约束 + scope default）→ `INSERT INTO _new（除 api_key 外全列）SELECT ... FROM 旧` → DROP 旧 → RENAME → 重建 project_id 二级索引。**测试必须覆盖：表有行 + 有旧约束（create_all 建的库）两条路径。**

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && python -m pytest tests/test_migration_0051.py tests/test_migrations.py -q`
Expected: PASS；test_migrations.py:1098 改 upgrade("0042") 后绿。MySQL 侧本地实跑：
`MOCKAPI_DB_URL=mysql+aiomysql://root:<pwd>@127.0.0.1:13306/<库> python -m pytest tests/test_migration_0051.py -q -k mysql`，命令与结果记入实施报告。

- [ ] **Step 5: Commit**

```bash
git add backend/alembic/versions/0051_vars_interface_scope.py backend/tests/test_migration_0051.py backend/tests/test_migrations.py backend/app/models/__init__.py
git commit -m "feat(vars): 迁移 0051——bank_variables 双 scope 化（SQLite 整表重建）+ 快照表退役"
```

### Task 3: split_captures 三桶 + capture_rules 存量 JSON 改名落地

**Files:**
- Modify: `backend/app/services/step_runner.py:1384-1388`（split_captures 三桶 + default）
- Modify: `backend/tests/test_bank_capture_regex.py:680-689`（二元拆包→三元 + 断言重写）
- Modify: `backend/tests/test_bank.py:563-564`（同上）
- Test: 同 Step 1 新增守卫（缺 scope 走 interface）

**Interfaces:**
- Produces: `split_captures(rules, result_json) -> tuple[dict, dict, dict]`（bank, interface_writes, global_writes，三者裸值 dict；bank==interface_writes 同内容不同消费）。

- [ ] **Step 1: 写失败测试**

```python
# 追加进 tests/test_step_captures.py（或复用 test_bank_capture_regex.py）
def test_split_captures_three_buckets_and_default():
    rules = [{"var": "a"},                                   # 缺 scope → interface
             {"var": "b", "scope": "interface"},
             {"var": "c", "scope": "global"}]
    bank, iface, glob = split_captures(rules, {"a": 1, "b": 2, "c": 3})
    assert bank == {"a": 1, "b": 2} and iface == bank and glob == {"c": 3}

def test_missing_scope_never_falls_out_of_all_buckets():
    """default 漏改的守卫：缺 scope 的规则掉出所有桶 = 模板 200 + 静默 undefined。"""
    bank, iface, glob = split_captures([{"var": "x", "path": "$.x"}], {"x": 9})
    assert bank.get("x") == 9 and iface.get("x") == 9
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_bank_capture_regex.py tests/test_bank.py -q -k "capture or split"` → FAIL（二元拆包 ValueError）

- [ ] **Step 3: 实现**

```python
# step_runner.py:1384-1388
def split_captures(rules: list[dict] | None, result_json: Any) -> tuple[dict, dict, dict]:
    """按 scope 拆成 (bank, interface_writes, global_writes)；三者都是裸值 dict。
    bank 与 interface_writes 同内容（内存桶 vs 落库桶），global 单列。"""
    iface_rules = [r for r in (rules or []) if isinstance(r, dict) and r.get("scope", "interface") == "interface"]
    global_rules = [r for r in (rules or []) if isinstance(r, dict) and r.get("scope") == "global"]
    bank = capture_values(result_json, iface_rules)
    return bank, dict(bank), capture_values(result_json, global_rules)
```

同步重写 test_bank_capture_regex.py:680-689（`bank, iface, glob = split_captures(...)`；`assert bank == {"bank_only": "3"}` 保留——缺 scope 走 interface 落 bank 桶）与 test_bank.py:563-564（`bank, iface, glob = ...`；`assert bank == {"uid": 1}` 保留）。

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && python -m pytest tests/test_bank_capture_regex.py tests/test_bank.py tests/test_post_steps.py -q`
Expected: PASS（test_post_steps 的 split_captures 相关断言随三桶重写后绿）

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/step_runner.py backend/tests/test_bank_capture_regex.py backend/tests/test_bank.py
git commit -m "refactor(vars): split_captures 三桶（bank/interface/global），缺 scope 缺省 interface"
```


### Task 4: upsert_project_writes 泛化（scope 随 item + api_id 限定）

**Files:**
- Modify: `backend/app/services/project_var_writeback.py:59-135`（签名 + WHERE 谓词 + insert scope）
- Test: `backend/tests/test_project_var_writeback_scopes.py`（新建）

**Interfaces:**
- Consumes: Task 1 的模型（api_id/api_key/scope）
- Produces: `upsert_project_writes(session, project_id, writes, details=None, *, api_id: int | None = None) -> list[tuple[str,str]]`；writes item `{value, scope?}`，scope 缺省 `'global'`（19 个存量调用点 0 红）；WHERE 按 scope 分：interface→`api_id == api_id`，global→`api_id IS NULL`；只写变化值（值不同或 source 非 AUTO）；skipped 只有值超限一种原因。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_project_var_writeback_scopes.py
"""泛化 upsert 的跨 scope 隔离（P0：谓词漏 api 维度 = 接口捕获覆盖同名 global 行）。"""
import pytest
from app.services.project_var_writeback import upsert_project_writes
from app.models.bank_variable import BankVariable, SOURCE_AUTO, SOURCE_MANUAL
from sqlalchemy import select


@pytest.mark.asyncio
async def test_interface_write_never_touches_global_row(session, project):
    session.add(BankVariable(project_id=project.id, name="tok", value="gv", scope="global", source=SOURCE_MANUAL))
    await session.commit()
    skipped = await upsert_project_writes(session, project.id, {"tok": {"value": "iv", "scope": "interface"}}, api_id=5)
    assert skipped == []
    rows = (await session.execute(select(BankVariable).where(BankVariable.project_id == project.id))).scalars().all()
    assert {(r.name, r.api_id, r.value, r.source) for r in rows} == {("tok", None, "gv", SOURCE_MANUAL), ("tok", 5, "iv", SOURCE_AUTO)}


@pytest.mark.asyncio
async def test_unchanged_value_not_in_skipped_and_source_flips(session, project):
    """值没变绝不进 skipped（否则被报成'值过大'）；手动行被同名捕获命中 source 转自动。"""
    session.add(BankVariable(project_id=project.id, name="x", value="same", scope="interface", api_id=5, source=SOURCE_MANUAL))
    await session.commit()
    assert await upsert_project_writes(session, project.id, {"x": {"value": "same", "scope": "interface"}}, api_id=5) == []
    row = (await session.execute(select(BankVariable).where(BankVariable.name == "x"))).scalar_one()
    assert row.source == SOURCE_AUTO          # 值同但 source 未自动 → 仍写（判据含 source）


@pytest.mark.asyncio
async def test_legacy_callers_unchanged(session, project):
    """老调用方不传 scope → global；不传 api_id → 与今天逐字等价（19 点 0 红的守卫）。"""
    await upsert_project_writes(session, project.id, {"old": {"value": "1"}})
    row = (await session.execute(select(BankVariable).where(BankVariable.name == "old"))).scalar_one()
    assert row.scope == "global" and row.api_id is None
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_project_var_writeback_scopes.py -q` → FAIL（无 scope 分派/无 api_id 参数）

- [ ] **Step 3: 实现**

```python
# project_var_writeback.py
async def upsert_project_writes(
    session, project_id: int, project_writes: dict,
    details: list | None = None,
    *,
    api_id: int | None = None,        # interface 目标 api；None = global
) -> list[tuple[str, str]]:
    async def _apply() -> None:
        skipped.clear()
        for name, item in (project_writes or {}).items():
            value = serialize_write_value((item or {}).get("value"))
            scope = (item or {}).get("scope", "global")
            if isinstance(value, str) and not value_fits_column(value):
                skipped.append((name, value)); logger.warning(...); continue
            cond = (BankVariable.project_id == project_id) & (BankVariable.name == name)
            cond &= BankVariable.api_id == api_id if scope == "interface" else BankVariable.api_id.is_(None)
            row = (await session.execute(select(BankVariable).where(cond))).scalar_one_or_none()
            if row is None:
                session.add(BankVariable(project_id=project_id, name=name, value=value,
                                         scope=scope, source=SOURCE_AUTO,
                                         api_id=api_id if scope == "interface" else None))
            elif row.value != value or row.source != SOURCE_AUTO:   # 只写变化值（判据含 source）
                row.value = value
                row.source = SOURCE_AUTO
    ...  # 重试/回滚/details 逻辑原样保留
```

- [ ] **Step 4: 运行确认通过 + 全量回归**

Run: `cd backend && python -m pytest tests/test_project_var_writeback_scopes.py tests/test_post_steps.py tests/test_bank_run_write_project_vars.py tests/test_bank_variable_size.py tests/test_bank_variable_source.py -q`
Expected: PASS（存量调用点不传 scope/api_id 行为不变；test_bank_variable_size:74/:83 与 test_bank_variable_source:70/:79 的 fixture 若在前期已按新 scope 改过则绿——fixture 改法见 Task 8 Step 1）

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/project_var_writeback.py backend/tests/test_project_var_writeback_scopes.py
git commit -m "feat(vars): upsert 泛化——scope 随 item + api_id 谓词隔离，只写变化值"
```

### Task 5: mock 渲染管线兜底链路（§5.1 核心）

> **附带认领（2026-10-14 裁决）**：两条既有红在本计划各 task 的文件清单里**无归属**，本 task 收口——
> `tests/test_bank.py::test_pre_steps_real_mysql_injects_bank_vars` 与
> `tests/test_datasource_authz_split.py::test_mock_call_preset_follow_row_allowed_without_user_grant`。
> 根因（Task 3 复审定性）：夹具的捕获规则**不带 scope** → 按新缺省落 interface 内存桶，而用例模板写
> `${vars.global.*}` → undefined。**修法是给这两处夹具的规则显式加 `"scope": "global"`**
> （`_set_capture` 与 `test_bank.py:247` 一带，约 2 行），不是改产品代码。

**Files:**
- Modify: `backend/app/routers/mock.py:290-297`（_load_bank_vars 合并查询）、:559-613/:781-791（vars_ctx 装载/upsert/死代码删除）、:322（_HEADER_KNOWN_NS）、:541-551（bank-usage 正则）
- Modify: `backend/app/template/context.py:143`（保证集合）
- Modify: `backend/app/services/step_runner.py:2709-2723`（execute_steps_detailed 组 writes 三桶 + None 滤除）
- Test: `backend/tests/test_vars_fallback_chain.py`（新建：三层优先级 + None + 隔离）

**Interfaces:**
- Consumes: Task 3（split_captures 三桶）、Task 4（upsert 泛化）
- Produces: `_load_bank_vars(session, project_id, api_id) -> tuple[dict, dict]`（global, interface 两桶均过 coercion）；mock 管线 `vars_ctx = {"interface": {...}, "global": {...}}`；`_HEADER_KNOWN_NS = ("request.","faker.","path.","vars.interface.","vars.global.")`；usage 正则 `vars\.(?:global|interface)\.`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_vars_fallback_chain.py
"""兜底三层优先级 + 隔离（spec §5.1/§3.1 的运行时守卫）。"""
import pytest
from app.template.context import build_default_context
from app.template.engine import render_text


@pytest.mark.asyncio
async def test_fallback_three_layers(client, project, api, example_with_interface_var):
    """上次持久值兜底：本次没捕到 → 渲染出上次值，不是 undefined 也不是 'None'。"""
    # 造持久值：api 的 interface 变量 tok=persisted
    ...
    out = await _mock_render(example_with_interface_var, template='{"t": "${vars.interface.tok}"}',
                             pre_steps=[])                    # 本次不捕
    assert out == '{"t": "persisted"}'


@pytest.mark.asyncio
async def test_none_capture_does_not_break_fallback(client, project, api, example_with_interface_var):
    """捕到但为空（None）不击穿兜底。"""
    ...  # pre_steps 捕到 tok=None（零命中）
    assert '"t": "persisted"' in out


@pytest.mark.asyncio
async def test_interface_var_not_in_global_namespace(client, project, api, example_with_both_vars):
    """接口级变量绝不出现在 vars.global（P0：四条泄漏路径的总守卫）。"""
    ...  # interface tok=i_v；global 无 tok
    out = await _mock_render(..., template='{"g": "${vars.global.tok}"}')
    assert "变量未定义" in out["error"] or out == ...   # global.tok 必须 undefined


@pytest.mark.asyncio
async def test_fallback_never_persisted(client, project, api, example_with_optional_step):
    """fallback 只进内存：步骤失败 fallback tk=fb → 模板渲染出 fb；接口变量表无 tk 行。"""
    ...
    assert '"t": "fb"' in out
    assert (await session.execute(select(BankVariable).where(BankVariable.name == "tk"))).scalar_one_or_none() is None
```

（`_mock_render` helper：走现有 mock 测试客户端模式，pre_steps 挂真实/替身操作；`example_with_interface_var` 等 fixture 造 api + example + BankVariable 行。）

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_vars_fallback_chain.py -q` → FAIL

- [ ] **Step 3: 实现**（按 spec §5.1 顺序）

```python
# mock.py —— 装载（原 :290-297 两函数合并为一个）
async def _load_bank_vars(session, project_id: int, api_id: int | None) -> tuple[dict, dict]:
    rows = (await session.execute(select(BankVariable).where(
        BankVariable.project_id == project_id,
        (BankVariable.api_id.is_(None)) | (BankVariable.api_id == api_id),
    ))).scalars().all()
    g = {v.name: _coerce_var_value(v.value) for v in rows if v.api_id is None}
    i = {v.name: _coerce_var_value(v.value) for v in rows if v.api_id == api_id}
    return g, i

# :559-560 装载点
vars_ctx: dict = {"interface": {}, "global": {}}
vars_ctx["global"], vars_ctx["interface"] = await _load_bank_vars(session, project.id, result.api.id)

# :607 前置内存合并（None 不击穿）
vars_ctx["interface"] = {**vars_ctx["interface"],
                         **{k: v for k, v in _localize_captures(pre_bank).items() if v is not None}}

# :609 前置 upsert（泛化后一次调用，api_id 关键字参）
await _upsert_project_writes(session, project.id, pre_writes, details=pre_details, api_id=result.api.id)
vars_ctx["global"] = await _load_global_vars(session, project.id)   # global 重载（interface 走内存不重载）

# :788-791 后置：upsert 加 api_id；删 :791 死代码（后置重载 global——渲染已结束无人消费）
await _upsert_project_writes(session, project.id, post_writes, details=post_details, api_id=result.api.id)

# :322 白名单与 :541-551 usage 正则/排除元组加 interface
_HEADER_KNOWN_NS = ("request.", "faker.", "path.", "vars.interface.", "vars.global.")
```

```python
# context.py:143
for _ns in ("interface", "global"):
```

```python
# step_runner.py:2709-2723（execute_steps_detailed 组 writes：三桶 + None 滤除）
bank_part, iface_part, global_part = split_captures(op.capture_rules, result)
bank.update(bank_part)
for _name, _value in iface_part.items():
    if _value is None: continue
    project_writes[_name] = {"value": _value, "scope": "interface"}
for _name, _value in global_part.items():
    if _value is None: continue
    project_writes[_name] = {"value": _value, "scope": "global"}
entry["captured_vars"] = list(bank_part) + [n for n in (*iface_part, *global_part) if n not in bank_part]
entry["captured"] = {n: mask_step_value(bank_part.get(n, iface_part.get(n, global_part.get(n))))
                     for n in entry["captured_vars"]}
```

- [ ] **Step 4: 运行确认通过 + 回归**

Run: `cd backend && python -m pytest tests/test_vars_fallback_chain.py tests/test_post_steps.py tests/test_mock_matching.py tests/test_header_var_render.py -q`
Expected: PASS；test_header_var_render 补一条 `vars.interface` 白名单用例（响应头 `X-T: ${vars.interface.tok}` 渲染）；既有失败与基线一致。

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/mock.py backend/app/template/context.py backend/app/services/step_runner.py backend/tests/test_vars_fallback_chain.py backend/tests/test_header_var_render.py
git commit -m "feat(vars): mock 管线两层持久值一次查询装载 + interface upsert + 兜底三层优先级"
```

### Task 6: 前端名单修复 + varTokens CI 红修复 + **opCaptureRules scope 改名（自 Task 9 前移）**

> **前移理由（2026-10-14 执行期裁决）**：Task 1 已把后端 `CaptureRule.scope` 收成 `Literal["interface","global"]`，
> 而前端 `utils/opCaptureRules.ts:119` 仍发 `'project'|'bank'` → **保存捕获规则必 422**（Task 3 实测确认）。
> 这是功能性断裂，且与本 task 同类（前端 scope 口径），故前移；不修则整个一期的交付物都处于
> "前端无法保存捕获规则"的状态。Task 9 因此只剩试运行 api_id 透传那部分。
>
> ⚠️ **必须同时改"读方向"，否则引入静默降级**（Task 3 复审指出，这是它的独立发现）：
> `utils/opCaptureRules.ts:71` 的 `global: r.scope === 'project'` —— 后端现在存 `'global'`，
> 不改这行则**已有规则回显成"未勾选全局"**，用户一旦"打开再保存"就会把 global 规则**静默降级成 interface**
> （正是本计划要消灭的静默 undefined 类）。**Task 6 的验收必须包含"打开一个已存 global 规则的操作 →
> 复选框仍是勾选态 → 保存后 scope 不变"这条往返用例。**
> 另两处计划文件清单未列的陈旧字面量，一并纳入本 task：`frontend/src/api/bank.ts:46-58`（`CaptureRule.scope` 类型联合）、
> `frontend/src/utils/tplCompletion.ts:55`（`VARS_NAMESPACES = ['bank','global']`）。
> 守卫：`frontend/scripts/op-capture-rules.test.mts` 现把旧字面量钉死（:63-64/:75/:115-124/:131-133/:330），
> 实测"守卫全绿而契约已断"——改代码时必须同步改守卫并做变异验证。


**Files:**
- Modify: `frontend/src/utils/varTokens.ts:3/33/40-44/48/70`（VarKind 加 interface/interface-missing 成员、ClassifyCtx.bankVars→interfaceVars、shouldRender）
- Modify: `frontend/src/components/workbench/ExampleEditor.vue:943-959`（captureVarNames/bankVarSources 按 scope 拆）
- Modify: `frontend/src/components/workbench/VarInput.vue:249-256`（hover 新增 interface 分支——现存 bug：bank 掉进 unknown）
- Modify: `frontend/src/components/workbench/KvEditor.vue:37/41/72-74`、`MatchCondRow.vue:55/118-119`、`VarInput.vue` prop 名（bankVars→interfaceVars）
- Modify: `frontend/src/utils/tplCompletionProvider.ts:70-74/309-319`（bankCaps 槽→interfaceCaps）
- Test: `frontend/scripts/tpl-completion-provider.test.mts`、`tpl-vars-completion-wiring.test.mts`、`op-capture-rules.test.mts` 更新 + 变异验证

**Interfaces:**
- Produces: `VarKind` 含 `'interface'|'interface-missing'`；`ClassifyCtx.interfaceVars`；
  名单规则：接口级名单 = 当前接口引用操作的 `scope==='interface'` 规则 var；`scope==='global'` 不进。

- [ ] **Step 1: 写失败测试**

```ts
// frontend/scripts/tpl-vars-completion-wiring.test.mts 追加
test("vars.interface 补全只含 interface scope 的捕获名", async () => {
  // captureVars 传入 ["tok_i"]（ExampleEditor 已按 scope 拆过）；vars.global 名单来自表
  const items = completeAt("vars.int", { interfaceCaps: ["tok_i"], bankVars: ["gv"] })
  assert.ok(items.some(i => i.label === "tok_i"))
  assert.ok(!items.some(i => i.label === "gv"))      // global 名不进 interface 成员级
})
```
```ts
// 变异验证（守卫腐烂防护）：把 ExampleEditor captureVarNames 的 scope 过滤删掉 → 上面测试必须红
```

- [ ] **Step 2: 运行确认失败**：`cd frontend && node --test scripts/tpl-vars-completion-wiring.test.mts scripts/tpl-completion-provider.test.mts 2>&1 | tail -5` → FAIL

- [ ] **Step 3: 实现**（varTokens 补成员修 CI 红 + 名单拆分 + hover 分支）

```ts
// varTokens.ts:3
export type VarKind = 'function' | 'global' | 'interface' | 'interface-missing' | 'request' | 'faker' | 'path' | 'plain' | 'unknown' | 'unclosed';
// :48
if (s.startsWith('vars.interface.')) return ctx.interfaceVars.has(s.slice('vars.interface.'.length)) ? 'interface' : 'interface-missing';
// :70 shouldRender 加 'interface'（interface-missing 故意不入列，对齐 bank-missing 旧例）
```
```ts
// ExampleEditor.vue:943-952
const captureVarNames = computed(() => {
  const ids = [...(form.pre_steps || []), ...(props.apiPreSteps || []), ...(props.apiPostSteps || [])].map((s) => s.op_id)
  const names: string[] = []
  for (const op of bankOps.value) {
    if (ids.includes(op.id)) {
      for (const r of op.capture_rules || []) {
        if ((r as {scope?: string}).scope !== 'global') names.push(r.var)   // 只收 interface
      }
    }
  }
  return names
})
// bankVarSources（:954-959）同样只收 interface scope 的来源映射
```
```vue
// VarInput.vue hover：k === 'interface' 分支（含 interfaceVarSources 来源显示），
// 与原 'global' 分支同构；prop :bank-vars → :interface-vars 三组件同步
```

- [ ] **Step 4: 运行确认通过 + vue-tsc 修复验证 + build**

Run: `cd frontend && node --test scripts/tpl-vars-completion-wiring.test.mts scripts/tpl-completion-provider.test.mts scripts/op-capture-rules.test.mts && npx vue-tsc --noEmit && npm run build`
Expected: 守卫 PASS（含变异验证红→绿）；**vue-tsc 3 条既有 error 消除**；build 干净。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/utils/varTokens.ts frontend/src/components/workbench/ExampleEditor.vue frontend/src/components/workbench/VarInput.vue frontend/src/components/workbench/KvEditor.vue frontend/src/components/workbench/MatchCondRow.vue frontend/src/utils/tplCompletionProvider.ts frontend/scripts/
git commit -m "fix(vars): 名单按 scope 拆分修联想/回显错，varTokens 补 interface 成员修 vue-tsc 红"
```

### Task 7: AI 自校验双键（一期前置件）

**Files:**
- Modify: `frontend/src/api/bank.ts:398-447`（VariableListQuery/listVariables/listBankVarNames 加 scope/api_id）
- Modify: `frontend/src/components/workbench/AiAssistDrawer.vue`（:420 captureVars 拆两名单、:248 模板重写为两个分组翻页、:865 sampleVars 双键结构、:821-845 prefillSampleVars 两次拉取、:1230 sample_vars 双键、新增 apiId prop、:246 label）
- Modify: `backend/app/services/ai_assist.py:765`（system prompt 手写变量条加 interface）+ `:992-1008`（_build_validation_context 兼容双键——已透传无需改则加守卫测试）
- Test: `backend/tests/test_ai_assist_sample_vars.py`（新建）

**Interfaces:**
- Consumes: Task 1（VariableRead.api_id）、Task 6（名单拆分思路）
- Produces: `listVariables(projectId, {scope?, api_id?, ...})`；`sample_vars = {interface: {...}, global: {...}}` 契约；AiAssistDrawer props += `apiId?: number|null`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assist_sample_vars.py
"""AI 自校验双键：只发 global 键会把正确模板判 undefined 然后'修'坏（P0）。"""
import pytest

@pytest.mark.asyncio
async def test_interface_sample_value_participates_in_validation(client, project, api):
    resp = await client.post(f"/api/v1/projects/{project.id}/ai-assist/validate-template", json={
        "template": '{"t": "${vars.interface.tok}"}',
        "sample_vars": {"interface": {"tok": "iv"}, "global": {}},
    })
    assert resp.json()["ok"] is True                    # interface 样例值参与渲染，不报 undefined

@pytest.mark.asyncio
async def test_global_only_sample_vars_flags_interface_undefined(client, project):
    """反证：只发 global 键时 interface 引用判未定义（今日行为的守卫）。"""
    resp = await client.post(f"/api/v1/projects/{project.id}/ai-assist/validate-template", json={
        "template": '{"t": "${vars.interface.tok}"}',
        "sample_vars": {"global": {}},
    })
    assert "未定义" in resp.json()["error"]["message"]
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_ai_assist_sample_vars.py -q` → FAIL（第一条 undefined）

- [ ] **Step 3: 实现**

```python
# services/ai_assist.py:765（system prompt「模板语法速查」第 5 条）
5. 变量：${vars.global.xxx} 数据银行全局变量（项目级，跨接口共享）；
   ${vars.interface.xxx} 接口级变量（当前接口前置/后置步骤捕获或手动维护，本次捕到优先、上次值兜底）
```
```ts
// AiAssistDrawer.vue:1230
sample_vars: { interface: ifaceSampleVars.value, global: globalSampleVars.value }
// :821-845 prefillSampleVars：两次 listVariables——global 键拉 scope=global，
// interface 键拉 scope=interface&api_id=props.apiId（表里没有 → 空 dict，AI 判 undefined 是正确的）
// :248 v-model="sampleVars[v]" → 两个分组各自 v-for（接口组分页翻页循环，与服务端分页一致）
// props += apiId?: number | null；ExampleEditor:655 挂载点传 :api-id="props.modelValue?.api_id"
```

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && python -m pytest tests/test_ai_assist_sample_vars.py tests/test_manual_consistency.py -q && cd ../frontend && npx vue-tsc --noEmit && npm run build`
Expected: PASS + 类型干净 + build 干净

- [ ] **Step 5: Commit**

```bash
git add frontend/src/api/bank.ts frontend/src/components/workbench/AiAssistDrawer.vue frontend/src/components/workbench/ExampleEditor.vue backend/app/services/ai_assist.py backend/tests/test_ai_assist_sample_vars.py
git commit -m "feat(vars): AI 自校验 sample_vars 双键（interface+global），prompt 补 interface 条"
```

**一期验收门（Task 1-7 完成后）**

> ⚠️ **判据前提订正（2026-10-14 对抗验收实测）**：原文写「`${vars.interface.` 补全/**着色**/**hover** 只含接口级捕获名」——
> 但**着色与 hover 在前端没有活载体**：`VarInput.vue:3` 的 Monaco 分支条件是 `monacoOk && !plain`，而全仓**每一处**
> `<VarInput>` 都传了 `plain`（自 `39595e1`「key/value 输入框改浅色」，**早于本次改造**）→ `varTokens`/`classifyInner`/
> `shouldRender` 与 VarInput 的 hover markdown **全站不可达**。故：
> - **「补全」是活载体**（`tplCompletionProvider`），一期判据对它成立且已验（`${vars.interface.` 只列接口级名）；
> - **「着色/hover」判据无法在用户可达界面上达成**——Task 6 对它们的改动**对用户零效果**（但其修掉的 `varTokens`
>   类型红是真实 CI 红，仍有效）。**这不是本期引入的缺陷**，是**计划前提错误**（原 §6.1 写"生产消费者只有 VarInput"）。
> - 真实验收改用：**实时预览面板的错误文案/渲染结果** + **补全列表内容** + **AI 抽屉区块**（这三者在浏览器里可达）。
> - 若产品希望恢复变量着色/hover，那是**独立立项**（需要先把某个 `<VarInput>` 切到 Monaco 模式）。
**一期验收门执行判据**：`cd backend && MOCKAPI_DB_URL="mysql+aiomysql://root:root@127.0.0.1:13306/<库>" python -m pytest tests/ -q`（**MySQL 基线**归因一致；库每次重建）；`cd frontend && npm test && npx vue-tsc --noEmit && npm run build`（36 段守卫绿、vue-tsc 零 error）；MySQL 迁移本地实跑记录在案。**用户可见修复确认**：响应模板 `${vars.interface.` 补全/着色/hover 只含接口级捕获名；`${vars.global.` 行为不变；AI 校验不再把正确 interface 模板判死。


## 第二期「管理面」：接口变量 Tab + 试运行矩阵 + 预览读表

### Task 8: 接口变量 Tab 落地（后端 + 前端）

**Files:**
- Modify: `backend/app/routers/bank.py:1255`（list_variables scope 过滤+api_id 参数+outerjoin api_name）、`:1318-1324`（list_variable_names 只出 global）、`:1343-1355`（create 查重+scope↔api_id 校验）、`:1374-1395`（update 显式查重+允许集合）、`:1175-1188`（_variable_read api_name 注入）
- Modify: `frontend/src/api/bank.ts:108-116/518-536`（BankVariable 加 api_id/api_name；listInterfaceVariables 删 stub 改走 listVariables(scope=interface)）
- Modify: `frontend/src/components/workbench/DataBankDrawer.vue:280-311/549-577`（接口 Tab 服务端分页+查询栏+表格列）
- Modify: `frontend/scripts/data-bank-drawer-filters.test.mts:133-136`（前端筛→服务端守卫重写）
- Test: `backend/tests/test_bank_variables_scope_api.py`（新建：六读端隔离+400+改绑）

**Interfaces:**
- Consumes: Task 1（schema api_id）、Task 4（upsert）
- Produces: `GET /bank-variables?scope=global|interface&api_id=&keyword=&page=`（不传 scope 默认 global；scope=interface 不带 api_id → 400）；`_variable_read(var, api_name=None)`；前端 `listVariables` 全参数透传。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_bank_variables_scope_api.py
@pytest.mark.asyncio
async def test_list_variables_default_global(client, project):
    """不传 scope 默认 global（硬契约）：ProjectVarsView/AiAssist/e2e 四个不传调的守卫。"""
    ...  # 造 global x + interface(api=5) y
    items = (await client.get(f"/api/v1/projects/{project.id}/bank-variables")).json()["items"]
    assert [i["name"] for i in items] == ["x"]

@pytest.mark.asyncio
async def test_list_interface_without_api_id_400(client, project):
    resp = await client.get(f"/api/v1/projects/{project.id}/bank-variables?scope=interface")
    assert resp.status_code == 400

@pytest.mark.asyncio
async def test_create_interface_requires_project_api(client, project, other_project_api):
    """interface 必须带本项目 api；绑别的项目 → 400/404。"""
    resp = await client.post(f"/api/v1/projects/{project.id}/bank-variables",
                             json={"name": "t", "scope": "interface", "api_id": other_project_api.id})
    assert resp.status_code in (400, 404)

@pytest.mark.asyncio
async def test_names_endpoint_only_global(client, project):
    """补全名册只出 global 名（接口名混入 = §1.1 bug 反向复现）。"""
    ...
    assert "y" not in (await client.get(f"/api/v1/projects/{project.id}/bank-variables/names")).json()["items"]

@pytest.mark.asyncio
async def test_update_rebind_api_and_scope_change(client, project, api_a, api_b):
    """允许集合：interface 改绑 api_id；interface→global（api_id 置空）；同 scope 改名撞名 409。"""
    ...
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_bank_variables_scope_api.py -q` → FAIL

- [ ] **Step 3: 实现**

```python
# bank.py list_variables（:1255 附近）
scope = (query.scope or "global")
if scope == "interface" and not query.api_id:
    raise AppError(ErrorCode.BAD_REQUEST, "scope=interface 必须显式传 api_id")
where = [BankVariable.project_id == project.id,
         BankVariable.api_id == query.api_id if scope == "interface" else BankVariable.api_id.is_(None)]
# interface 查询 outerjoin(Api) 带 api_name（避免 N+1）
```
```python
# create_variable（:1343-1355）
if payload.scope == "interface":
    if not payload.api_id: raise AppError(ErrorCode.BAD_REQUEST, "接口级变量必须指定 api_id")
    api = await session.get(Api, payload.api_id)
    if api is None or api.project_id != project.id: raise AppError(ErrorCode.NOT_FOUND, "接口不存在或不属于本项目")
# 查重 where(project_id, api_id, name) 按 scope 分；盲 setattr update（:1391-1395）前加显式同 scope 查重 → 409 文案带 scope
```
```ts
// DataBankDrawer.vue 接口 Tab（:280-311 + :549-577）
// 服务端分页：ifacePage/ifacePageSize/ifaceTotal + onQueryIfaceVars 显式查询 + el-pagination
// 表格列：变量名/值/来源/新鲜度(updated_at)/接口名(api_name)/操作(改值/删除)
// api/bank.ts：删 listInterfaceVariables stub，接口 Tab 直接 listVariables(scope:'interface', api_id: filter)
```

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && python -m pytest tests/test_bank_variables_scope_api.py tests/test_bank_variable_names.py tests/test_bank_variable_source.py tests/test_bank_variable_size.py tests/test_grants.py -q && cd ../frontend && node --test scripts/data-bank-drawer-filters.test.mts scripts/project-vars.test.mts && npm run build`
Expected: PASS + build 干净（fixture `_make_var`/`_var_map`/`_select_var` 的 scope 谓词改法在本 task 落地）

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/bank.py frontend/src/api/bank.ts frontend/src/components/workbench/DataBankDrawer.vue frontend/scripts/data-bank-drawer-filters.test.mts backend/tests/test_bank_variables_scope_api.py
git commit -m "feat(vars): 接口变量 Tab 落地——六读端 scope 隔离 + 服务端分页 + create/update 校验"
```

### Task 9: 试运行 api_id 透传（4 路径矩阵）

> ⚠️ **硬约束（2026-10-14 Task 4 复审提出，不遵守则接线即炸）**：`_write_project_vars` **在
> `api_id is None` 时必须滤掉 interface 项**。原因：Task 4 给 `upsert_project_writes` 加了 loud 守卫
> ——`scope='interface'` 且 `api_id=None` 直接 `ValueError`（防静默写 global 槽）。而 interface 捕获规则
> 现在是**缺省**，所以"不勾写入当前接口 + 操作有 interface 规则"这一常见组合会让 `/run` 500。
> 计划里那条 `test_write_project_vars_still_global_only` 正是这个组合，接线时必须同时改。

**Files:**
- Modify: `backend/app/routers/bank.py:685`（OpRunRequest 加 api_id）、`:731-795`（run_operation 分支+归属校验）、`:798-832`（_write_project_vars write_global+4 元组）
- Modify: `frontend/src/api/bank.ts:95-106/222-231`（OperationRunResult 两字段 + runOperation options 签名）
- Modify: `frontend/src/components/workbench/BankOpDialog.vue`（:932-951 props+apiId、:1500-1520 onRunAndWrite、变量行说明两版）
- Modify: `frontend/src/components/workbench/DataBankDrawer.vue:326-333/659-680`（apiId prop + onRunOp 透传）
- Modify: `frontend/src/components/workbench/ExampleEditor.vue:659/669-675/1017-1035`（两挂载点 :api-id + onTestStep）
- ~~`frontend/src/utils/opCaptureRules.ts`~~（**已前移到 Task 6**，见该 task 说明）
- Test: `backend/tests/test_bank_run_write_interface_vars.py`（新建：4 路径各一条）

**Interfaces:**
- Produces: `runOperation(projectId, opId, options?: {request_ctx?, write_project_vars?, api_id?})`（api_id null/undefined 都不发键）；响应 `interface_written_vars`/`interface_skipped_vars`；BankOpDialog/DataBankDrawer props `apiId?: number|null`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_bank_run_write_interface_vars.py
@pytest.mark.asyncio
async def test_run_with_api_id_writes_interface(client, project, api, op_with_both_scopes):
    """带 api_id 即写 interface（无需 write_project_vars——矩阵第 2/3 行解耦）。"""
    resp = await client.post(f"/api/v1/projects/{project.id}/bank-operations/{op.id}/run",
                             json={"api_id": api.id})
    body = resp.json()
    assert body["interface_written_vars"]            # interface 桶有写入
    assert body["written_vars"] == {}                # write_project_vars=false → global 不写

@pytest.mark.asyncio
async def test_run_without_api_id_writes_nothing_interface(client, project, op):
    """全局入口降级：不带 api_id 不写 interface（WorkbenchView 路径）。"""
    body = (await client.post(f".../run", json={})).json()
    assert body["interface_written_vars"] == {}

@pytest.mark.asyncio
async def test_run_api_id_foreign_project_404(client, project, other_api):
    resp = await client.post(f".../run", json={"api_id": other_api.id})
    assert resp.status_code == 404

@pytest.mark.asyncio
async def test_write_project_vars_still_global_only(client, project, api, op):
    """勾 write_project_vars 不带 api_id：只写 global（原语义保持）。"""
    ...
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_bank_run_write_interface_vars.py -q` → FAIL

- [ ] **Step 3: 实现**

```python
# bank.py:685 OpRunRequest
    api_id: int | None = None          # 顶层，与 request_ctx 并列
# run_operation 内（原 :788 if 块替换）
api_id = getattr(body, "api_id", None)
if api_id is not None:
    api_row = (await session.execute(select(Api).where(Api.id == api_id, Api.project_id == project.id))).scalar_one_or_none()
    if api_row is None: raise AppError(ErrorCode.NOT_FOUND, "接口不存在或不属于该项目")
if api_id is not None or bool(getattr(body, "write_project_vars", False)):
    iface_w, iface_s, written, skipped_vars = await _write_project_vars(
        session, project.id, op, result, api_id=api_id,
        write_global=bool(getattr(body, "write_project_vars", False)))
return OperationRunResult(..., written_vars=written, skipped_vars=skipped_vars,
                          interface_written_vars=iface_w, interface_skipped_vars=iface_s)

# _write_project_vars（:798-832）重写
async def _write_project_vars(session, project_id, op, result, *, api_id=None, write_global=False):
    _, iface_values, global_values = split_captures(op.capture_rules, result)
    writes = {n: {"value": v, "scope": "interface"} for n, v in iface_values.items() if v is not None}
    if write_global:
        writes.update({n: {"value": v, "scope": "global"} for n, v in global_values.items() if v is not None})
    if not writes: return {}, [], {}, []
    skipped = await upsert_project_writes(session, project_id, writes, api_id=api_id)
    skipped_names = {n for n, _ in skipped}
    iface_w = {n: serialize_write_value(v) for n, v in iface_values.items()
               if v is not None and n not in skipped_names}
    global_w = ({n: serialize_write_value(v) for n, v in global_values.items()
                 if v is not None and n not in skipped_names} if write_global else {})
    return iface_w, [...], global_w, [...]      # 4 元组
```
```ts
// 前端：runOperation options 签名 + 三调用点（BankOpDialog props.apiId / DataBankDrawer props.apiId /
// ExampleEditor props.modelValue?.api_id）+ ExampleEditor:659 与 :669 两挂载点都传 :api-id
// 文案两版：有 apiId「不勾=写入当前接口的接口级变量（立即落库）｜勾=写项目级」；无 apiId 只渲染 global 半句
// approveOperationRun 不透传 api_id（闸门不用它——最小改动）
// opCaptureRules 九处：:53/:57/:62/:98/:116 类型联合 + :71/:119 功能转换 + :141/:149 指路 + :18-20/:51 文档
```

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && python -m pytest tests/test_bank_run_write_interface_vars.py tests/test_bank_run_write_project_vars.py tests/test_bank.py -q && cd ../frontend && node --test scripts/op-capture-rules.test.mts scripts/bank-op-http-tabs.test.mts scripts/capture-targets.test.mts && npm run build`
Expected: PASS + build 干净（两个 grid 守卫若因按钮区改版红，随本 task 更新其选择器）

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/bank.py frontend/src/api/bank.ts frontend/src/components/workbench/BankOpDialog.vue frontend/src/components/workbench/DataBankDrawer.vue frontend/src/components/workbench/ExampleEditor.vue frontend/src/utils/opCaptureRules.ts backend/tests/test_bank_run_write_interface_vars.py
git commit -m "feat(vars): 试运行 api_id 透传 4 路径矩阵 + opCaptureRules 九处 scope 改名"
```

### Task 10: 预览与 hover 改读表（真值）

**Files:**
- Modify: `backend/app/routers/template_tools.py:87/152`（PreviewRequest/TryRequest 加 api_id 顶层——不是 _RequestCtx）、`:205-300`（_build_ctx_with_snapshot→_build_ctx_with_vars + referenced_bank_vars 拆 ns + fallback 字段族删除 + :264-282 读表按 ns 拆）
- Modify: `frontend/src/api/template.ts:10-18/110-123/134-149`（previewTemplate/tryExpression 带 api_id）
- Modify: `frontend/src/components/workbench/ExampleEditor.vue:2049-2058`（runPreview 传 apiId）
- Modify: `frontend/src/components/workbench/VarInput.vue:165`、`FunctionLibrary.vue:274-277`（tryExpression 两调用方带 api_id）
- Test: `backend/tests/test_preview_vars_read_table.py`（新建）

**Interfaces:**
- Produces: `referenced_bank_vars(template) -> dict[str, set[str]]`（template_tools 内部私有）；预览 `vars.interface`=接口级持久值、`vars.global`=项目级值，均过 coercion；`_may_read_snapshots`→`_may_read_project_vars`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_preview_vars_read_table.py
@pytest.mark.asyncio
async def test_preview_interface_uses_persisted_value(client, project, api):
    """预览即真值：${vars.interface.tok} 用接口级变量表的持久值（不再靠快照掩码）。"""
    ...  # BankVariable(project, name=tok, api_id=api.id, value="pv")
    resp = await client.post("/api/v1/template/preview", json={
        "project_id": project.id, "api_id": api.id, "template": '{"t": "${vars.interface.tok}"}', ...})
    assert resp.json()["ok"] and '"t": "pv"' in resp.json()["output"]

@pytest.mark.asyncio
async def test_preview_global_not_polluted_by_interface(client, project, api):
    """预览 global 不含接口级行（第五读端守卫）。"""
    ...  # 只有 interface tok=pv，global 无 tok
    resp = ...（模板 ${vars.global.tok}）
    assert resp.json()["ok"] is False and "未定义" in resp.json()["error"]["message"]

@pytest.mark.asyncio
async def test_referenced_vars_grouped_by_namespace():
    from app.routers.template_tools import referenced_bank_vars
    got = referenced_bank_vars('${vars.interface.a} ${vars.global.b} ${vars.interface.a}')
    assert got == {"interface": {"a"}, "global": {"b"}}
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_preview_vars_read_table.py -q` → FAIL

- [ ] **Step 3: 实现**（按 spec §5.3：api_id 进 PreviewRequest/TryRequest 顶层；referenced 返回 dict[ns,set]；两 ns 各自读表带 coercion；删 snapshot 字段族与新鲜度逻辑——字段族随 Task 11 整删，本 task 先改读取路径）

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && python -m pytest tests/test_preview_vars_read_table.py tests/test_template_vars_namespace.py -q && cd ../frontend && npx vue-tsc --noEmit && npm run build`
Expected: PASS + 类型/build 干净

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/template_tools.py frontend/src/api/template.ts frontend/src/components/workbench/ExampleEditor.vue frontend/src/components/workbench/VarInput.vue frontend/src/components/workbench/FunctionLibrary.vue backend/tests/test_preview_vars_read_table.py
git commit -m "feat(vars): 预览与 hover 改读变量表真值（referenced 按 ns 分组，api_id 顶层透传）"
```

**二期验收门**：数据银行「接口变量」Tab 可按接口筛选/分页/改值/删除；BankOpDialog 三个入口的写入口径与矩阵一致；预览 `${vars.interface.x}` 出真值。`cd backend && MOCKAPI_DB_URL="mysql+aiomysql://root:root@127.0.0.1:13306/<库>" python -m pytest tests/ -q` 基线归因；`cd frontend && npm test && npm run build`。

## 第三期「收尾」：快照层退役 + legacy 删除 + 手册全量

### Task 11: capture_cache 整体退役（§4.2 全爆炸半径）

**Files:**
- ⚠️ **本 task 的两件事必须同批落地**（2026-10-13 执行期裁决）：新增 0052 DROP 表 **+ 同批**删
  `capture_cache.py` / capture-snapshot 端点 / `cascade.py` 的清理行 / 两个 capture-snapshot 测试文件
  （`models/__init__.py` 的导出随模型一起删）。**落单任何一半就重现"删项目 1146→500"的破损窗口**
  （Task 2 修复轮实测过）。
- Create: `backend/alembic/versions/0052_drop_capture_cache.py`（**快照表的 DROP 在这一批**，与代码层同步进退——0051 不再 DROP，见 spec §9.4 执行期裁决；含 downgrade 重建空表）
- Delete: `backend/app/services/capture_cache.py`、`backend/tests/test_capture_snapshot.py`、`backend/tests/test_capture_snapshot_api.py`、`frontend/src/utils/captureSnapshot.ts`、`frontend/scripts/capture-snapshot.test.mts`
- Modify: `backend/app/routers/bank.py:844-883`（删 capture-snapshot 端点 + CaptureSnapshotRead）
- Modify: `backend/app/routers/template_tools.py`（删 PreviewSnapshotOp/PreviewSnapshot/PreviewResponse.snapshot 字段族 + fallback 名单构建 + _may_read_snapshots 残留）
- Modify: `frontend/src/api/bank.ts:341-350`（getCaptureSnapshot/CaptureSnapshotResult）、`frontend/src/api/template.ts:21-54`（快照类型链）
- Modify: `frontend/src/components/workbench/ExampleEditor.vue:719/2069/491-493/816/2033/2252/2478-2491`（snapshotNote UI + 死样式）
- Modify: `frontend/src/components/workbench/BankOpDialog.vue:3687-3700/3164-3175`（.op-snapshot 死样式 + loadSnapshotNote）
- Modify: `backend/app/services/cascade.py:16/63-67`（BankOperationCaptureCache 清理行）
- Modify: `frontend/scripts/README.md:15/87-90`（脚本数/断言计数表整表重算）
- Test: 删除即测试（无新增）；`npm test` 段数 36→35 核对

**Interfaces:**
- Consumes: Task 2（变量表结构/无 FK 已就位；**表尚未 DROP**——DROP 在本 task 的 0052）、
  Task 10（预览已读表）
- Produces: 代码库无 capture_cache/snapshot 残留；`grep -rn "capture_cache\|snapshotLabel\|getCaptureSnapshot" backend/app frontend/src` 零命中（预验收证命令除外）。

- [ ] **Step 1: 确认无残留消费者**

Run: `grep -rn "record_capture\|load_snapshots\|bank_vars_from_snapshots\|referenced_bank_vars\|snapshotLabel\|getCaptureSnapshot\|PreviewSnapshot" backend/app frontend/src | grep -v "referenced_bank_vars" | wc -l`
Expected: 0（referenced_bank_vars 是 Task 10 的新私有函数，除外）

- [ ] **Step 2: 执行删除**（按上面 Files 清单逐项；`models/__init__.py` 对该模型的导出
  **仍需一并删**——Task 2 曾删过、后因 DROP 移出而回退，现由本 task 随模型一起处理）

- [ ] **Step 3: 全量验证**

Run: `cd backend && python -m pytest tests/ -q && cd ../frontend && npm test && npx vue-tsc --noEmit && npm run build`
Expected: pytest 基线归因一致；npm test 35 段绿；类型/build 干净。README 计数表按实际重算。

- [ ] **Step 4: Commit**

```bash
git add -A backend/app frontend/src frontend/scripts backend/tests docs 2>/dev/null || true
git commit -m "refactor(vars): capture_cache 快照层整体退役（表/模块/端点/前端类型链/死代码）"
```

### Task 12: legacy 删除 + 手册全量口径

**Files:**
- Modify: `backend/app/template/errors.py`（`_VARS_ROOTS=("interface","global")`；**`_LEGACY_ROOTS=("bank","project")` 保留**，legacy 文案改为从 `_LEGACY_ROOTS → 新名` **映射表生成**（bank→interface、project→global）——见 spec §3.3/§7，**不是清空**；本 task 只做 hard cut 后的"一版指路"，一版后另立 task 删除 + :176/:179-182/:194-200 文案更新）
- Modify: `backend/app/template/manual.py:156-166`（_CONTEXT_ENTRIES interface/global 新文案）
- Modify: `backend/app/services/ai_knowledge.py:94-96`（知识条语义重写）
- Modify: `docs/user-manual.md`（15 处：442-450/530-542/715-725/780-800+1125-1160 快照 FAQ 重写/789/1038/1093-1106/1139/1149/1202/1203/1279-1281/2123/1168-1169）
- Modify: `backend/tests/test_manual_consistency.py:50-54`（_ctx() vars 样本加 interface 键）+ forbidden 列表加 `vars.bank`/`vars.project`/`scope=bank`/`scope=project`
- Modify: `backend/tests/test_template_vars_namespace.py`（:1-13 docstring 重写 + :188-199/:201-207/:223-232 更新）
- Test: `test_manual_consistency.py` 全绿 + `test_template_vars_namespace.py` 全绿

**Interfaces:**
- Produces: `_VARS_ROOTS = ("interface","global")`；**`_LEGACY_ROOTS = ("bank","project")` 带映射**（spec §3.3 裁决：不改用户的旧写法，但**指路**到新名，一版后删）；手册无 `vars.bank`/`vars.project`/`scope=bank`/`scope=project` 正文（forbidden 守卫）。

- [ ] **Step 1: 写失败测试**

```python
# test_manual_consistency.py 追加进 test_manual_forbids_legacy_syntax 的 forbidden 列表
for pat in ("vars.bank", "vars.project", "scope=bank", "scope=project"):
    forbidden.append(pat)
```

- [ ] **Step 2: 运行确认失败**：`cd backend && python -m pytest tests/test_manual_consistency.py tests/test_template_vars_namespace.py -q` → FAIL（手册命中 forbidden / docstring 旧口径）

- [ ] **Step 3: 实现**（errors.py 映射表删除改通用文案；manual.py 两条目新文案；手册 15 处逐节重写——快照 FAQ 整节改为“预览=接口级/项目级变量表当前真值”；test_manual_consistency 的 `_ctx()` 加 `interface` 样本键）

- [ ] **Step 4: 运行确认通过 + 全量终验**

Run: `cd backend && python -m pytest tests/ -q && cd ../frontend && npm test && npx vue-tsc --noEmit && npm run build`
Expected: 全绿（pytest 基线归因后）；npm test 35 段；types/build 干净。`grep -rn "vars\.bank\|vars\.project" docs/user-manual.md backend/app frontend/src` 仅剩 forbidden 守卫自身。

- [ ] **Step 5: Commit**

```bash
git add backend/app/template backend/app/services/ai_knowledge.py docs/user-manual.md backend/tests/test_manual_consistency.py backend/tests/test_template_vars_namespace.py
git commit -m "docs(vars): legacy 命名空间删除 + 手册 15 处口径全量更新（interface/global）"
```

**三期验收门（全部完成）**：`grep -rn "capture_cache\|vars\.bank\|vars\.project\|scope=bank\|scope=project" backend/app frontend/src docs/user-manual.md` 零业务命中；pytest(MySQL)/npm test/vue-tsc/build 四绿；MySQL 迁移端到端实跑记录归档。

---

## 执行方式（用户指定）

- **实施**：subagent 逐个 task 执行（superpowers:subagent-driven-development）——每个 task 一个 fresh subagent，按本计划 Steps 顺序执行，TDD 红→绿，独立 commit。
- **审计**：每期完成后派审计 subagent 对照 spec 章节验收（一期验 §3/§5.1/§6.1/§5.3-AI 部分；二期验 §6.2/§5.2/§5.3；三期验 §4.2/§7）。
- **测试**：各 task 自带测试外，每期验收门跑全量——**pytest 一律在 MySQL 上跑**（用户裁决，不再跑 SQLite 双份；MySQL 基线需先测量）+ npm test + vue-tsc + build + MySQL 迁移端到端实跑。
- **对抗性实战论证**：每期验收门加一轮对抗 subagent——以“真实用户/调用方”身份攻击当期交付（例：一期攻击联想/着色/hover 与兜底渲染的各种边界；二期攻击接口 Tab 的筛选分页与试运行四路径；三期攻击“有没有一处教了却 undefined”），输出攻击报告，P0 修复后才进下一期。

## Self-Review 记录

- **Spec 覆盖**：§3 契约→Task 4/5；§4.1→Task 1/2；§4.2→Task 11；§5.1→Task 3/4/5；§5.2→Task 9；§5.3→Task 7/10；§6.1→Task 6；§6.2→Task 8；§6.3→Task 9；§6.4→各 task 改名清单；§7→Task 12；§8→各 task 测试；§9→Task 2；§10 三期→本计划三期划分。无遗漏章节。
- **类型/签名一致性**：`upsert_project_writes(..., *, api_id=None)`（Task 4 定义，Task 5/9 消费）；`split_captures` 三桶（Task 3 定义，Task 5/9 消费）；`_load_bank_vars`（Task 5）；`runOperation(options)`（Task 9）；`referenced_bank_vars -> dict[ns,set]`（Task 10）；`_write_project_vars(..., *, api_id, write_global)` 4 元组（Task 9）。前后 task 签名一致。
- **Review Focus 对应**：同名跨 scope→Task 4/5/8/10 测试；None 不击穿→Task 5；SQLite 有存量行迁移→Task 2；接口行不泄漏→Task 4/5/8/10；upsert 吞异常→Task 4 回读断言。
