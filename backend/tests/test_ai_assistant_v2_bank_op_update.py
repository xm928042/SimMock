"""V2 写工具：bank_operation.update（direct / prefill）与资源键 fail-closed。

覆盖：
- direct 更新字段并写 update 审计（before/after）；
- prefill 只校验并回显完整表单，不写库、不写审计；
- 跨项目 operation_id / datasource_id 不构成存在性 oracle；
- 只读 SQL / 捕获规则与 create 共用同一道闸；
- ``prefill_resource_key`` 是「能否判定目标资源」的唯一判据源：
  ``$ref`` / 非正整数 id → None → 不可 prefill（normalize 与 registry 同口径）；
- 反向保护：字面正整数 id 的单条 create/update 仍可 prefill，
  ``skip_step_ids`` 的已完成步骤逐字不变。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.models.ai_workflow import AIWorkflowStep
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.bank import MAX_CAPTURE_RULES
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2.apply_mode import prefill_resource_key
from app.services.ai_assistant.v2.contracts import (
    TaskPlan, iter_step_output_references,
)
from app.services.ai_assistant.v2.planner import normalize_apply_modes
from app.services.ai_assistant.v2.tools import (
    BankOperationCreateInput, BankOperationUpdateInput, build_registry,
)
from app.services.ai_assistant.v2.workflow import (
    WorkflowError, approve_step, create_task, execute_next_step, step_digest,
)


async def _seed(session, *, code: str = "v2opupdate"):
    user = User(username=f"u-{code}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.flush()
    ds = DataSource(
        project_id=project.id, name="本地开发库", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(ds)
    await session.flush()
    return user, project, ds


async def _make_op(
    session, project, ds, *, name="查用户", sql="SELECT 1", **kwargs,
) -> BankOperation:
    op = BankOperation(
        project_id=project.id, name=name, op_type="db_query",
        datasource_id=ds.id, sql_text=sql, is_write=False, **kwargs,
    )
    session.add(op)
    await session.flush()
    return op


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


async def _audit_count(session) -> int:
    return await session.scalar(select(func.count(AuditLog.id)))

# ---------------------------------------------------------------------------
# registry 接线
# ---------------------------------------------------------------------------


def test_registry_declares_bank_operation_update():
    registry = build_registry(None, None)
    definition = _definition(registry, "bank_operation.update")
    assert definition.action == "update"
    assert definition.capability == "pre_steps"
    assert definition.grant_action == "update"
    assert definition.approval == "per_step"
    assert definition.requires_project is True

# ---------------------------------------------------------------------------
# direct
# ---------------------------------------------------------------------------


async def test_update_bank_operation_changes_fields_and_writes_audit(session):
    user, project, ds = await _seed(session)
    op = await _make_op(session, project, ds, sql="SELECT 1")
    definition = _definition(build_registry(session, user), "bank_operation.update")

    result = await definition.executor(BankOperationUpdateInput(
        project_id=project.id, operation_id=op.id, name="改名",
        sql_text="SELECT 2", timeout_ms=6000,
    ))

    await session.refresh(op)
    assert op.name == "改名"
    assert op.sql_text == "SELECT 2"
    assert op.timeout_ms == 6000
    assert result["id"] == op.id
    assert result["name"] == "改名"
    assert result["project_id"] == project.id

    audits = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "bank_operation",
            AuditLog.resource_id == op.id,
        )
    )).scalars().all()
    assert len(audits) == 1
    assert audits[0].action == "update"
    assert audits[0].snapshot_before["name"] == "查用户"
    assert audits[0].snapshot_after["name"] == "改名"
    assert audits[0].snapshot_before["sql_text"] == "SELECT 1"
    assert audits[0].snapshot_after["sql_text"] == "SELECT 2"


async def test_update_bank_operation_keeps_omitted_fields(session):
    user, project, ds = await _seed(session, code="v2opkeep")
    op = await _make_op(
        session, project, ds, name="旧名", sql="SELECT 1",
        max_rows=321, description="旧描述",
        capture_rules=[{"var": "x", "path": "$.x", "scope": "interface"}],
    )
    definition = _definition(build_registry(session, user), "bank_operation.update")

    await definition.executor(BankOperationUpdateInput(
        project_id=project.id, operation_id=op.id, name="新名",
    ))

    await session.refresh(op)
    assert op.name == "新名"
    assert op.sql_text == "SELECT 1"
    assert op.datasource_id == ds.id
    assert op.max_rows == 321
    assert op.description == "旧描述"
    assert op.capture_rules == [
        {"var": "x", "path": "$.x", "scope": "interface"},
    ]

# ---------------------------------------------------------------------------
# prefill：只校验、不落库，回显完整表单
# ---------------------------------------------------------------------------


async def test_update_bank_operation_prefill_writes_nothing(session):
    user, project, ds = await _seed(session, code="v2opprefill")
    op = await _make_op(
        session, project, ds, name="旧名", sql="SELECT 1",
        max_rows=100, description="旧描述",
        capture_rules=[{"var": "x", "path": "$.x", "scope": "interface"}],
    )
    definition = _definition(build_registry(session, user), "bank_operation.update")
    before_audits = await _audit_count(session)
    before_ops = await session.scalar(select(func.count(BankOperation.id)))

    result = await definition.executor(BankOperationUpdateInput(
        project_id=project.id, operation_id=op.id,
        name="新名", sql_text="SELECT 2", apply_mode="prefill",
    ))

    # 不要先 refresh：refresh 会 expire + autoflush，把「只 setattr 没 flush」
    # 的实现缺陷掩盖掉。先用 dirty 断言钉住「prefill 没有挂起修改」，
    # commit 后再用全新查询核对真实落库值。
    assert op not in session.dirty
    assert op.name == "旧名"
    assert op.sql_text == "SELECT 1"
    assert op.timeout_ms == 5000
    assert op.capture_rules == [
        {"var": "x", "path": "$.x", "scope": "interface"},
    ]
    assert await _audit_count(session) == before_audits
    assert await session.scalar(
        select(func.count(BankOperation.id))
    ) == before_ops
    await session.commit()
    fresh = (await session.execute(
        select(BankOperation).where(BankOperation.id == op.id)
    )).scalars().one()
    assert fresh.name == "旧名"
    assert fresh.sql_text == "SELECT 1"
    assert fresh.timeout_ms == 5000
    assert fresh.capture_rules == [
        {"var": "x", "path": "$.x", "scope": "interface"},
    ]

    prefill = result["prefill"]
    assert prefill["kind"] == "bank_op"
    assert prefill["identity"] == {
        "project_id": project.id, "operation_id": op.id,
    }
    assert prefill["display"] == {"name": "新名", "datasource": ds.name}
    fields = prefill["fields"]
    assert fields == {
        "name": "新名",
        "datasource_id": ds.id,
        "sql_text": "SELECT 2",
        # 未传字段回显操作现值，保证前端拿到的是完整表单。
        "timeout_ms": 5000,
        "max_rows": 100,
        "description": "旧描述",
        "capture_rules": [
            {"var": "x", "path": "$.x", "scope": "interface"},
        ],
    }

# ---------------------------------------------------------------------------
# 归属与载荷校验（prefill 与 direct 同一条路径）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("apply_mode", ["direct", "prefill"])
async def test_update_bank_operation_rejects_cross_project_targets(
    session, apply_mode,
):
    user, project, ds = await _seed(session, code=f"v2opcross-{apply_mode}")
    op = await _make_op(session, project, ds)
    other = Project(code=f"other-{apply_mode}", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    other_ds = DataSource(
        project_id=other.id, name="other-ds", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(other_ds)
    await session.flush()
    other_op = await _make_op(session, other, other_ds, name="other-op")
    definition = _definition(build_registry(session, user), "bank_operation.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationUpdateInput(
            project_id=project.id, operation_id=other_op.id, name="跨项目",
            apply_mode=apply_mode,
        ))
    assert exc.value.code == "operation_not_in_project"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationUpdateInput(
            project_id=project.id, operation_id=op.id,
            datasource_id=other_ds.id, apply_mode=apply_mode,
        ))
    assert exc.value.code == "datasource_not_in_project"


@pytest.mark.parametrize("apply_mode", ["direct", "prefill"])
async def test_update_bank_operation_rejects_write_sql_and_bad_capture(
    session, apply_mode,
):
    user, project, ds = await _seed(session, code=f"v2opbad-{apply_mode}")
    op = await _make_op(session, project, ds)
    definition = _definition(build_registry(session, user), "bank_operation.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationUpdateInput(
            project_id=project.id, operation_id=op.id,
            sql_text="UPDATE users SET name = 'x'", apply_mode=apply_mode,
        ))
    assert exc.value.code == "invalid_operation"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationUpdateInput(
            project_id=project.id, operation_id=op.id,
            capture_rules=[{"var": "x", "path": "$.["}],
            apply_mode=apply_mode,
        ))
    assert exc.value.code == "invalid_operation"


def test_update_input_requires_an_editable_field():
    with pytest.raises(ValidationError):
        BankOperationUpdateInput(project_id=1, operation_id=2)
    assert BankOperationUpdateInput(
        project_id=1, operation_id=2, name="x",
    ).apply_mode == "direct"


async def test_create_bank_operation_requires_project_write(session):
    """executor 可被直接调用，不能只依赖 execute_next_step 的授权。"""
    user, project, ds = await _seed(session, code="v2opdenycreate")
    outsider = User(
        username="u-outsider-create", password_hash="x", is_admin=False,
    )
    session.add(outsider)
    await session.flush()
    definition = _definition(
        build_registry(session, outsider), "bank_operation.create",
    )

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="越权建", datasource_id=ds.id,
            sql_text="SELECT 1",
        ))
    assert exc.value.code == "project_write_forbidden"
    assert await session.scalar(
        select(func.count(BankOperation.id))
    ) == 0


async def test_update_bank_operation_denies_before_operation_lookup(session):
    """权限先于存在性/归属判断，避免用错误码探测别的项目操作 id。"""
    owner, project, ds = await _seed(session, code="v2opdenyupdate")
    op = await _make_op(session, project, ds)
    other_project = Project(
        code="other-deny", name="other", owner_id=owner.id,
    )
    session.add(other_project)
    await session.flush()
    other_ds = DataSource(
        project_id=other_project.id, name="other-ds", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(other_ds)
    await session.flush()
    other_op = await _make_op(session, other_project, other_ds)
    outsider = User(
        username="u-outsider-update", password_hash="x", is_admin=False,
    )
    session.add(outsider)
    await session.flush()
    definition = _definition(
        build_registry(session, outsider), "bank_operation.update",
    )

    for operation_id in (op.id, other_op.id, 999_999):
        with pytest.raises(WorkflowError) as exc:
            await definition.executor(BankOperationUpdateInput(
                project_id=project.id, operation_id=operation_id,
                name="越权改",
            ))
        assert exc.value.code == "project_write_forbidden"
    await session.refresh(op)
    assert op.name == "查用户"


async def test_bank_operation_write_gate_allows_project_member(session):
    """防误杀：非 admin 的项目成员（editor）仍可建/改操作。"""
    owner, project, ds = await _seed(session, code="v2opmember")
    member = User(
        username="u-bank-member", password_hash="x", is_admin=False,
    )
    session.add(member)
    await session.flush()
    session.add(ProjectMember(
        project_id=project.id, user_id=member.id, role="editor",
    ))
    await session.flush()
    registry = build_registry(session, member)

    created = await _definition(
        registry, "bank_operation.create",
    ).executor(BankOperationCreateInput(
        project_id=project.id, name="成员建", datasource_id=ds.id,
        sql_text="SELECT 1",
    ))
    await _definition(registry, "bank_operation.update").executor(
        BankOperationUpdateInput(
            project_id=project.id, operation_id=created["id"], name="成员改",
        )
    )
    op = await session.get(BankOperation, created["id"])
    assert op is not None and op.name == "成员改"


def test_update_input_caps_capture_rules_at_schema_limit():
    """201 条必须在 input 层就被拒；200 条与 UI/API schema 同上限。"""
    rule = {"var": "v", "path": "$.v"}
    accepted = BankOperationUpdateInput(
        project_id=1, operation_id=2,
        capture_rules=[rule] * MAX_CAPTURE_RULES,
    )
    assert len(accepted.capture_rules) == MAX_CAPTURE_RULES
    with pytest.raises(ValidationError):
        BankOperationUpdateInput(
            project_id=1, operation_id=2,
            capture_rules=[rule] * (MAX_CAPTURE_RULES + 1),
        )


@pytest.mark.parametrize("apply_mode", ["direct", "prefill"])
async def test_update_bank_operation_skips_legacy_capture_rule_validation(
    session, apply_mode,
):
    """capture_rules 缺省时不要重校验库里的存量规则。

    存量脏规则（历史数据/旧版本写入）不应让「只改名」在 AI 路径失败，
    否则与 UI「不提交规则」路径不同口径。
    """
    user, project, ds = await _seed(session, code=f"v2opdirty-{apply_mode}")
    dirty = [{"var": "x", "path": "$.["}]
    op = await _make_op(session, project, ds, capture_rules=dirty)
    definition = _definition(build_registry(session, user), "bank_operation.update")

    result = await definition.executor(BankOperationUpdateInput(
        project_id=project.id, operation_id=op.id, name="改名",
        apply_mode=apply_mode,
    ))

    if apply_mode == "prefill":
        assert result["prefill"]["fields"]["capture_rules"] == dirty
    else:
        await session.refresh(op)
        assert op.name == "改名"
        assert op.capture_rules == dirty


async def test_update_bank_operation_rejects_non_db_query_with_reason(session):
    user, project, ds = await _seed(session, code="v2ophttp")
    http_op = BankOperation(
        project_id=project.id, name="请求", op_type="http_request",
        http_method="GET", http_url="https://example.com", is_write=False,
    )
    session.add(http_op)
    await session.flush()
    definition = _definition(build_registry(session, user), "bank_operation.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationUpdateInput(
            project_id=project.id, operation_id=http_op.id, name="改名",
        ))
    assert exc.value.code == "invalid_operation"
    assert "db_query" in (exc.value.detail or "")


async def test_non_db_query_update_persists_reason_on_step(session):
    """执行期失败时 detail 必须落到 step.error_detail（任务卡可诊断）。"""
    user, project, ds = await _seed(session, code="v2ophttpflow")
    http_op = BankOperation(
        project_id=project.id, name="请求", op_type="http_request",
        http_method="GET", http_url="https://example.com", is_write=False,
    )
    session.add(http_op)
    await session.flush()
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "改名",
        "summary": "改一个请求操作的名字",
        "steps": [{
            "step_id": "s1", "tool": "bank_operation.update", "title": "改名",
            "input": {
                "project_id": project.id, "operation_id": http_op.id,
                "name": "新名",
            },
            "depends_on": [],
        }],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project.id, plan=plan, request_text="改个名",
    )
    registry = build_registry(session, user)
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalar_one()
    await approve_step(
        session, task_id=task.id, step_key="s1", user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )

    async def _allow(*_args) -> None:
        return None

    await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="t3-http",
        registry=registry, authorize=_allow,
        permissions=UserAIPermissions(True, True, True, True),
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalar_one()
    assert step.status == "failed"
    assert step.error_code == "invalid_operation"
    assert step.error_detail == {
        "message": "该操作不是数据库查询（db_query），本工具只能修改只读 SQL 操作。",
    }


# ---------------------------------------------------------------------------
# 资源键：None = 无法判定目标资源 → 不可 prefill（判据源唯一）
# ---------------------------------------------------------------------------


def _ref(step_id: str, path: str = "/id") -> dict:
    return {"$ref": "step_output", "step_id": step_id, "path": path}


def test_prefill_resource_key_none_means_target_unresolvable():
    assert prefill_resource_key(
        "bank_operation.create", {"project_id": 7},
    ) == ("bank_operation", 7)
    assert prefill_resource_key(
        "bank_operation.update", {"project_id": 7, "operation_id": 9},
    ) == ("bank_operation.update", 9)
    # update 只看 operation_id：拿不到就不能退化成「同项目新建表单」。
    assert prefill_resource_key(
        "bank_operation.update", {"project_id": 7, "operation_id": _ref("s1")},
    ) is None
    assert prefill_resource_key(
        "bank_operation.create", {"project_id": _ref("s1")},
    ) is None
    assert prefill_resource_key(
        "bank_operation.create", {"project_id": 0},
    ) is None


def make_plan(steps: list[tuple[str, dict]]) -> TaskPlan:
    built = []
    for index, (tool, data) in enumerate(steps, start=1):
        input_payload = dict(data)
        refs = sorted({
            ref.step_id for ref in iter_step_output_references(input_payload)
        })
        built.append({
            "step_id": f"s{index}",
            "tool": tool,
            "title": f"步骤 {index}",
            "preview": "",
            "rationale": "",
            "input": input_payload,
            "depends_on": refs,
        })
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "goal",
        "summary": "summary",
        "steps": built,
        "clarifications": [],
    })


def _producer() -> tuple[str, dict]:
    return ("project.create", {"code": "prefill-producer", "name": "生产者"})


# ---------------------------------------------------------------------------
# normalize：$ref / 非法 id → direct
# ---------------------------------------------------------------------------


def test_normalize_forces_direct_for_update_with_ref_operation_id():
    plan = make_plan([
        _producer(),
        ("bank_operation.update", {
            "project_id": 7, "name": "改",
            "operation_id": _ref("s1"), "apply_mode": "prefill",
        }),
    ])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert out.steps[1].input["apply_mode"] == "direct"


def test_normalize_forces_direct_for_two_updates_sharing_ref_operation():
    """两个 update 都经 $ref 指向同一 operation 时不能双双 prefill。"""
    plan = make_plan([
        _producer(),
        ("bank_operation.update", {
            "project_id": 7, "name": "改一",
            "operation_id": _ref("s1"), "apply_mode": "prefill",
        }),
        ("bank_operation.update", {
            "project_id": 7, "name": "改二",
            "operation_id": _ref("s1"), "apply_mode": "prefill",
        }),
    ])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert [step.input["apply_mode"] for step in out.steps[1:]] == [
        "direct", "direct",
    ]


def test_normalize_forces_direct_for_create_with_ref_project_id():
    plan = make_plan([
        _producer(),
        ("bank_operation.create", {
            "project_id": _ref("s1"), "name": "查",
            "datasource_id": 4, "sql_text": "SELECT 1",
            "apply_mode": "prefill",
        }),
    ])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert out.steps[1].input["apply_mode"] == "direct"


# ---------------------------------------------------------------------------
# normalize：字面正整数 id 的判定不变（防止 fail-closed 误杀）
# ---------------------------------------------------------------------------


def test_normalize_keeps_prefill_for_single_create_with_literal_project_id():
    plan = make_plan([("bank_operation.create", {
        "project_id": 7, "name": "查", "datasource_id": 4,
        "sql_text": "SELECT 1",
    })])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert out.steps[0].input["apply_mode"] == "prefill"


def test_normalize_keeps_prefill_for_single_update_with_literal_operation_id():
    plan = make_plan([("bank_operation.update", {
        "project_id": 7, "operation_id": 9, "name": "改",
    })])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": 9},
    )
    assert out.steps[0].input["apply_mode"] == "prefill"


def test_normalize_does_not_add_apply_mode_to_skipped_steps():
    plan = make_plan([("bank_operation.update", {
        "project_id": 7, "operation_id": 9, "name": "改",
    })])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": 9},
        skip_step_ids={"s1"},
    )
    assert out.steps[0].input == {
        "project_id": 7, "operation_id": 9, "name": "改",
    }


# ---------------------------------------------------------------------------
# 两入口同形状同结论：normalize 过的计划不再触发 registry 的 prefill 拦截
# ---------------------------------------------------------------------------


def test_review_blocks_prefill_when_update_operation_is_ref():
    registry = build_registry(None, None)
    plan = make_plan([
        _producer(),
        ("bank_operation.update", {
            "project_id": 7, "name": "改",
            "operation_id": _ref("s1"), "apply_mode": "prefill",
        }),
    ])
    review = registry.review(plan)
    issues = [
        issue for issue in review.issues if issue.code == "prefill_not_allowed"
    ]
    assert len(issues) == 1
    assert issues[0].step_id == "s2"
    assert "无法判定目标资源" in issues[0].detail


def test_review_blocks_prefill_when_create_project_is_ref():
    registry = build_registry(None, None)
    plan = make_plan([
        _producer(),
        ("bank_operation.create", {
            "project_id": _ref("s1"), "name": "查",
            "datasource_id": 4, "sql_text": "SELECT 1",
            "apply_mode": "prefill",
        }),
    ])
    review = registry.review(plan)
    assert [
        issue.step_id for issue in review.issues
        if issue.code == "prefill_not_allowed"
    ] == ["s2"]


def test_review_allows_prefill_for_single_update_with_literal_operation_id():
    registry = build_registry(None, None)
    plan = make_plan([("bank_operation.update", {
        "project_id": 7, "operation_id": 9, "name": "改",
        "apply_mode": "prefill",
    })])
    review = registry.review(plan)
    assert not any(
        issue.code == "prefill_not_allowed" for issue in review.issues
    )


def test_normalized_plan_no_longer_trips_prefill_guard():
    """同一计划：未规范化被拦，规范化后 registry 放行（两入口同口径）。"""
    registry = build_registry(None, None)
    plan = make_plan([
        _producer(),
        ("bank_operation.update", {
            "project_id": 7, "name": "改",
            "operation_id": _ref("s1"), "apply_mode": "prefill",
        }),
    ])
    normalized = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert normalized.steps[1].input["apply_mode"] == "direct"
    assert registry.review(normalized).issues == ()
