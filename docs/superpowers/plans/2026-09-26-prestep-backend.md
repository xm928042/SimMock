# 前置/后置重设计·后端实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 后端实现 Api 级前后置、变量写回、后置执行与错误码、数据源三级授权活读、写入安全。

**架构：** 新增列/表一次迁移到位；执行语义集中在 `step_runner.py` + `mock.py`；新接口全部挂 `/api/v1` 既有前缀；前端契约见本计划末尾“交接”节。

**技术栈：** FastAPI + SQLAlchemy async + aiomysql；测试统一 MySQL。

---

## 文件结构

- 修改：`backend/app/models/api.py`（加 `pre_steps/post_steps` JSON 列）
- 修改：`backend/app/models/request_log.py`（加 `steps_detail` JSON 列）
- 修改：`backend/app/models/bank_variable.py`（加 `source` 列）
- 修改：`backend/app/models/bank_operation.py`（加 `is_write` 列）
- 创建：`backend/app/models/datasource_user_grant.py`（三元授权表，对标 `ai_config_user_grant.py` 结构）
- 创建：`backend/alembic/versions/0038_*.py`（head 是 0037；先 `ls backend/alembic/versions | tail -2` 确认，不符则顺延编号但保持单文件单链）
- 修改：`mockapi_schema.sql`（5 处 DDL 同步）
- 修改：`backend/app/schemas/bank.py`（`CaptureRule` 加 scope；`VariableRead` 加 masked；update 收紧）
- 修改：`backend/app/services/step_runner.py`（capture 拆分、写库路径、活读解析、写校验、COUNT 预览函数）
- 修改：`backend/app/routers/mock.py`（Api 级读取+回落、post 执行、post_steps_failed、一行合记）
- 修改：`backend/app/routers/bank.py`（授权校验、COUNT 端点、masked 参数）
- 修改：`backend/app/routers/datasource_presets.py`（test 端点、授权阻塞、个人授权 CRUD）
- 修改：`backend/app/routers/apis.py`、`examples.py`、`port.py`、`recycle.py`（新字段透传/快照/导入导出）
- 测试：`backend/tests/test_bank.py`、`test_grants.py`、`test_migrations.py`（head 断言顺延）、新建 `test_post_steps.py`
- 文档：`docs/user-manual.md`（前后置/授权/写入安全章节）

---

### 任务 1：迁移 0038（DDL + 回填 + 三处同步）

**文件：**
- 创建：`backend/alembic/versions/0038_prestep_poststep.py`
- 修改：`mockapi_schema.sql`
- 测试：`backend/tests/test_migrations.py`（head 断言 `0037`→`0038`，照抄已有 head 断言行改数字）

- [ ] **步骤 1：写迁移文件**

```python
"""0038: 前后置上移Api + 日志步骤段 + 数据源个人授权 + 变量来源 + 写标志"""
revision = "0038"
down_revision = "0037"

def upgrade():
    op.add_column("mockplat_apis", sa.Column("pre_steps", sa.JSON(), nullable=True))
    op.add_column("mockplat_apis", sa.Column("post_steps", sa.JSON(), nullable=True))
    op.add_column("mockplat_request_logs", sa.Column("steps_detail", sa.JSON(), nullable=True))
    op.add_column("mockplat_bank_variables", sa.Column("source", sa.String(20), nullable=False, server_default="手动"))
    op.add_column("mockplat_bank_operations", sa.Column("is_write", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("mockplat_datasource_presets", sa.Column("last_test_ok", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("mockplat_datasource_presets", sa.Column("last_test_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table("mockplat_datasource_user_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("preset_id", sa.Integer(), sa.ForeignKey("mockplat_datasource_presets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("preset_id", "project_id", "user_id"),
    )
    # 存量搬迁：同api下各模板pre_steps按sort_order合并去重，上限10，超限截断+warning
    conn = op.get_bind()
    for (api_id,) in conn.execute(sa.text("SELECT id FROM mockplat_apis")).fetchall():
        rows = conn.execute(sa.text("SELECT pre_steps FROM mockplat_api_examples WHERE api_id=:a ORDER BY sort_order, id"), {"a": api_id}).fetchall()
        merged, seen = [], set()
        import json as _j
        for (raw,) in rows:
            for st in (_j.loads(raw) if raw else []):
                oid = (st or {}).get("op_id")
                if oid and oid not in seen:
                    seen.add(oid); merged.append({"op_id": oid})
        if len(merged) > 10:
            logging.getLogger("alembic").warning("api %s pre_steps并集超限截断 %s->10", api_id, len(merged))
            merged = merged[:10]
        if merged:
            conn.execute(sa.text("UPDATE mockplat_apis SET pre_steps=:p WHERE id=:a"), {"p": _j.dumps(merged), "a": api_id})

def downgrade():
    op.drop_column("mockplat_datasource_presets", "last_test_at")
    op.drop_column("mockplat_datasource_presets", "last_test_ok")
    op.drop_table("mockplat_datasource_user_grants")
    op.drop_column("mockplat_bank_operations", "is_write")
    op.drop_column("mockplat_bank_variables", "source")
    op.drop_column("mockplat_request_logs", "steps_detail")
    op.drop_column("mockplat_apis", "post_steps")
    op.drop_column("mockplat_apis", "pre_steps")
```

- [ ] **步骤 2：同步 `mockapi_schema.sql`**（`mockplat_apis` 加两列 JSON NULL；`request_logs` 加 `steps_detail` JSON NULL；新表建表语句；`bank_variables` 加 `source`；`bank_operations` 加 `is_write`；`datasource_presets` 加 `last_test_ok`/`last_test_at`），逐字段与模型核对。
- [ ] **步骤 3：临时库试跑**：建空库 → `alembic upgrade head` → `downgrade -1` → `upgrade head`，全程只碰临时库；记录命令与输出。
- [ ] **步骤 4：跑 `test_migrations.py`**：`MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_migrations.py -q`，预期 PASS（含 head 断言更新）。
- [ ] **步骤 5：Commit**：`git add backend/alembic/versions/0038_*.py mockapi_schema.sql backend/tests/test_migrations.py && git commit -m "feat(db): 0038前后置上移与授权表"`

### 任务 2：变量写回（scope 字段 + 执行器写库）

**文件：**
- 修改：`backend/app/schemas/bank.py:14-16`、`backend/app/services/step_runner.py:277-316`、`backend/app/routers/mock.py:380-386`
- 测试：`backend/tests/test_bank.py`

- [ ] **步骤 1：先写失败测试**（`test_bank.py` 追加）：

```python
async def test_capture_scope_project(session):
    from app.services.step_runner import split_captures
    bank, proj = split_captures([{"var": "uid", "path": "$.a", "scope": "bank"}, {"var": "token", "path": "$.a", "scope": "project"}], {"a": 1})
    assert bank == {"uid": 1} and proj == {"token": 1}
```

运行：`MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_bank.py::test_capture_scope_project -q`，预期 FAIL（`split_captures` 不存在）。

- [ ] **步骤 2：加 `scope` 字段**（`schemas/bank.py`）：

```python
class CaptureRule(BaseModel):
    var: str = Field(..., pattern=_VAR_NAME_PATTERN, description="银行变量名（裸名，点号走scope）")
    path: str = Field(..., description="JSONPath，如 $.data.token")
    scope: Literal["bank", "project"] = Field("bank", description="bank=本次调用；project=写回项目")
```

含点 var 照旧 422（正则不动）。

- [ ] **步骤 3：拆分函数**（`step_runner.py`，紧贴 `capture_values` 下方）：

```python
def split_captures(rules: list[dict] | None, result_json: Any) -> tuple[dict, dict]:
    """按 scope 拆成 (bank, project_writes)；提取逻辑复用 capture_values."""
    bank_rules = [r for r in (rules or []) if isinstance(r, dict) and r.get("scope", "bank") == "bank"]
    proj_rules = [r for r in (rules or []) if isinstance(r, dict) and r.get("scope") == "project"]
    return capture_values(bank_rules, result_json), capture_values(proj_rules, result_json)
```

调用方（mock.py 及试运行链）拿到 `project_writes` 后统一落库 `bank_variables`（`source`=操作名，后写覆盖先写）。

- [ ] **步骤 4：跑测试**：`test_bank.py -q` 全过；`test_ai_cov_boost.py -q` 全过（capture 共用）。
- [ ] **步骤 5：Commit**。

### 任务 3：pre 上移 + post 执行 + 错误码 + 日志

**文件：**
- 修改：`backend/app/models/api.py`、`backend/app/routers/mock.py`（86-138、389、500-539）、`backend/app/routers/apis.py`、`examples.py`、`port.py`、`recycle.py`、`bank.py:336`
- 测试：新建 `backend/tests/test_post_steps.py`

- [ ] **步骤 1：先写失败测试**：

```python
async def test_post_failure_code(session):
    """后置失败返回 post_steps_failed 500 + 脱敏 body + 日志一行合记。"""
    ...建api挂post_steps（引用必失败操作）...
    r = await c.get(f"/mock/{project_code}/...")
    assert r.status_code == 500
    assert r.json()["error"] == "post_steps_failed"
```

预期 FAIL（无 post 链路）。

- [ ] **步骤 2：模型与读取**：`Api` 加两列（`pre_steps = Column(JSON, nullable=True)`，注释写明上限 10）；mock.py 读取改 `api.pre_steps/api.post_steps`，api 列为空且 example 有值时回落 example + `logger.warning`；`bank_usage`、`recycle`、`port` 同步新字段。
- [ ] **步骤 3：post 执行与错误体**（照抄 `mock.py:503-513` 的 pre 体裁）：

```python
error_payload = {
    "error": "post_steps_failed",
    "message": "后置步骤执行失败，详情见调用日志",
    "code": post_steps_error.code,
}
```

post 输入=响应 status/body（截断 4KB）+ bank；禁改 body（检测到改写企图 400）；独立预算默认 5000ms，超时按失败走；合计 pre+post+render 超 8000ms 打 warning 日志（不拦）。
- [ ] **步骤 4：project_writes 落库**：mock.py 拿到 `split_captures` 的第二元后，逐项 upsert `bank_variables`（同项目同名 update 并置 `source`=操作名；`vars.project` 上下文在落库后重载，保证同请求后续模板可见）。
- [ ] **步骤 5：`steps_detail` 一行合记**：单步 `{op_name, ms, status, error?, captured_vars:[名], sql_trunc, url}`；口令/Key/headers 永不进；SQL 超 500 截断；变量值记掩码。
- [ ] **步骤 6：跑测试**：`test_post_steps.py` + `test_mock_template.py` + `test_bank.py` 全过。
- [ ] **步骤 7：Commit**。

### 任务 4：数据源三级授权 + 活读 + 只读收紧

**文件：**
- 修改：`backend/app/models/datasource_preset.py`（加 `last_test_ok`/`last_test_at` 列）、`backend/app/routers/datasource_presets.py`、`backend/app/routers/bank.py`（123-201）、`backend/app/services/step_runner.py`（新增活读解析）、`backend/app/schemas/bank.py:63-80`
- 测试：`backend/tests/test_grants.py` 追加

- [ ] **步骤 1：先写失败测试**：未授权个人执行引用被授预设跟随源的操作 → 403；预设改 host 后跟随源执行连新地址（活读）。
- [ ] **步骤 2：个人授权 CRUD**：`POST/DELETE /api/v1/datasource-presets/{id}/user-grants`（Admin），表见任务 1；执行/test/COUNT 链统一校验（项目授权有效 + 个人授权或 owner/admin 短路）。
- [ ] **步骤 3：预设联通测试**：模型先加两列（`last_test_ok = Column(Boolean, nullable=False, default=False)`、`last_test_at = Column(DateTime(timezone=True), nullable=True)`）；`POST /api/v1/datasource-presets/{preset_id}/test`（AdminDep，复用项目侧 test 逻辑抽公共函数，成功置 `last_test_ok=True/last_test_at=now`）；grant 时校验该标记，未通过 400。
- [ ] **步骤 4：活读解析**：新增 `resolve_datasource(session, ds)`——跟随行执行时按 `preset_id` 取预设现行 host/db（密码仍本行）；快照仅 revoke/删预设时生成。
- [ ] **步骤 5：收紧与自锁修复**：跟随行 update 仅 `is_enabled`；快照行禁换 `preset_id`；放行跟随行删除（先转快照，复用 revoke 逻辑）。
- [ ] **步骤 6：变量掩码参数**：`GET bank-variables` 加 `masked: bool = False`；True 时 `value` 返掩码（前3+***），需项目成员权限否则 403。
- [ ] **步骤 7：跑测试**：`test_grants.py` + `test_bank.py` 全过。
- [ ] **步骤 8：Commit**。

### 任务 5：写入安全 + 测试收尾 + 手册

**文件：**
- 修改：`backend/app/services/step_runner.py`、`backend/app/routers/bank.py`（新 COUNT 端点）、`backend/tests/test_bank.py`、`docs/user-manual.md`

- [ ] **步骤 1：先写失败测试**：`is_write` 未开的操作提交 UPDATE → 400；无 WHERE 的 COUNT 预览返回全表行数。
- [ ] **步骤 2：写校验**：`is_write` 为 false 拒非 SELECT（复用只读校验反向）；`is_write` 操作仅允许自建源（`preset_id` 非空拒掉，文案“写入操作仅允许自建源”）；单语句。
- [ ] **步骤 3：COUNT 端点**：`POST /projects/{id}/bank-op-count`（body 同执行参数，守卫与写执行一致），返回 `{count}`；多语句/无权限 400/403。
- [ ] **步骤 4：跑全量相关测试**：`test_bank.py test_grants.py test_post_steps.py test_migrations.py test_ai_cov_boost.py` 全过。
- [ ] **步骤 5：手册同步**（前后置/授权/写入安全/命名对照表章节）。
- [ ] **步骤 6：Commit**。

---

## 交接（给前端计划的 API 契约）

- `Api` 读写含 `pre_steps/post_steps: [{op_id, required?, fallback?}]`（apis/examples/port 接口透传）。
- `CaptureRule` 新增 `scope: bank|project`；含点 var 422。
- `POST bank-op-count` → `{count}`；写执行守卫收紧。
- sources/usage 不变；`VariableRead` 加 `value_masked`（`GET bank-variables?masked=true` 返回掩码值）。
- 错误体新增 `post_steps_failed`（500，同 pre 体裁）；`steps_detail` 仅日志可见。
