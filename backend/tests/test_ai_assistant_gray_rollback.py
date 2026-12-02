"""B6-01 灰度/回滚协议与版本前置（验收 60/61/62）。

覆盖三块：

- 验收 61（未知状态 → 拒绝而非默认处理）：``require_action`` 对未登记
  状态一律拒绝；新增状态忘了登记时行为是「什么都不许做」。
- 验收 62（迁移期双入口一致性）：V1 删除链路与 V2 ``api.delete`` 工具
  共用同一份服务端版本事实（``delete_target_versions`` / 同一序列化），
  版本漂移返回同一机器码 ``target_version_conflict`` 且零删除。
- 验收 60（协议版本领取过滤）：``claim_step`` 声明 supported 版本，
  旧声明不得领取新协议任务、含 effect 行或协议 2 新状态的任务；
  ``execute_next_step`` 在写任何状态之前 typed 拒绝。

版本事实**只由服务端读取**（载荷构建时 + confirm 重读），请求体 / step
input 里的版本字段不参与——客户端能伪造匹配值等于没校验。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.models.ai_conversation import AIConversation
from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.delete_tools import (
    ApiDeleteInput,
    _prepare,
    execute_delete_step,
)
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS, require_action
from app.services.ai_assistant.v2.workflow import (
    CURRENT_PROTOCOL_VERSION,
    WorkflowError,
    claim_step,
    create_task,
    execute_next_step,
)
from app.services.ai_assistant.write_actions import (
    TargetVersionConflict,
    assert_target_version,
    build_delete_payload,
    confirm_and_delete_targets,
    delete_impact_snapshot,
    delete_payload_digest,
    delete_target_versions,
)
from app.services.confirm_token import issue as issue_token

EXPECTED_CODE = "target_version_conflict"


async def _seed_api(session, username: str | None = None):
    user = User(username=username or f"b601_{uuid.uuid4().hex[:8]}",
                password_hash="x")
    session.add(user)
    await session.flush()
    project = Project(code=f"b601-{uuid.uuid4().hex[:8]}", name="灰度项目",
                      owner_id=user.id)
    session.add(project)
    await session.flush()
    api = Api(project_id=project.id, directory_id=0, method="GET", path="/a")
    session.add(api)
    await session.flush()
    conv = AIConversation(
        project_id=project.id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return user, project, api, conv


def _bump(api: Api) -> None:
    """模拟审批/预览之后目标被改：只动 updated_at，不碰名称/归属。"""
    api.updated_at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 验收 61：未知状态拒绝，而不是按默认处理
# ---------------------------------------------------------------------------


class _TaskStub:
    def __init__(self, status: str) -> None:
        self.status = status


def test_unknown_status_is_rejected_not_defaulted():
    unknown = "future_protocol_state"
    assert unknown not in ALLOWED_ACTIONS, "未登记状态不能进动作表"
    for action in ("approve", "run", "retry", "cancel", "edit", "reconcile"):
        with pytest.raises(WorkflowError) as exc:
            require_action(_TaskStub(unknown), action)
        assert exc.value.code == "action_not_allowed"
    # 对照：不是「一切拒绝」——已登记状态的动作照常放行。
    require_action(_TaskStub("awaiting_approval"), "approve")
    with pytest.raises(WorkflowError) as exc:
        require_action(_TaskStub("completed"), "run")
    assert exc.value.code == "action_not_allowed"


# ---------------------------------------------------------------------------
# 版本判据本身：None = 旧调用点不声明；数字/字符串同口径
# ---------------------------------------------------------------------------


def test_assert_target_version_shared_contract():
    assert_target_version(None, 9)
    assert_target_version(None, None)
    assert_target_version(9, 9)
    assert_target_version(9, "9")
    with pytest.raises(TargetVersionConflict) as exc:
        assert_target_version(8, 9)
    assert exc.value.code == EXPECTED_CODE
    assert (exc.value.expected, exc.value.actual) == (8, 9)
    with pytest.raises(TargetVersionConflict):
        assert_target_version(0, None)


def test_target_version_token_uses_counter_then_identity_columns():
    """版本事实口径（peer 约束 2）：能映射 ``latest_version_no`` 的优先用它；
    没有的用 ``updated_at + 关键列``——改名/改路径也必须让版本失效。"""
    from app.models.example import ApiExample
    from app.services.ai_assistant.write_actions import target_version_token

    example = ApiExample(latest_version_no=7)
    assert target_version_token(example) == "v:7"

    api = Api(method="GET", path="/a")
    api.updated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    before = target_version_token(api)
    api.path = "/b"
    assert target_version_token(api) != before, "改路径必须换版本"
    api.path = "/a"
    assert target_version_token(api) == before, "同口径必须稳定（可重复比对）"

    project = Project(code="p1", name="名字", owner_id=1)
    project.updated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    token = target_version_token(project)
    project.name = "新名字"
    assert target_version_token(project) != token, "改名必须换版本"
    project.name = "名字"
    project.code = "p2"
    assert target_version_token(project) != token, "改编码必须换版本"


# ---------------------------------------------------------------------------
# 验收 62（V1）：预览后目标版本漂移 → 同码拒绝、零删除
# ---------------------------------------------------------------------------


async def test_v1_delete_version_drift_is_typed_and_writes_nothing(session):
    user, project, api, conv = await _seed_api(session)
    preview_versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    preview_payload = build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=preview_versions,
    )
    token = issue_token(
        delete_payload_digest(
            preview_payload,
            await delete_impact_snapshot(session, preview_payload),
        ),
        None,
        {
            "project_id": project.id,
            "impact": preview_payload["impact_digest"],
            "versions": preview_versions,
        },
        True,
    )

    # 预览之后目标被改：confirm 重读到新版本 —— 载荷仍是确认时那份
    # （服务端构建、未经客户端改写），版本前置在票据校验之前触发。
    _bump(api)
    await session.flush()
    current_versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    assert current_versions != preview_versions

    with pytest.raises(TargetVersionConflict) as exc:
        await confirm_and_delete_targets(
            session, user=user, conversation_id=conv.id,
            project_id=project.id, payload=preview_payload, token=token,
        )
    assert exc.value.code == EXPECTED_CODE
    assert exc.value.reason == "version_drift"
    assert exc.value.expected == preview_versions
    assert exc.value.actual == current_versions
    assert (await session.execute(
        select(Api).where(Api.id == api.id)
    )).scalar_one_or_none() is not None, "冲突必须零删除"


async def test_v1_version_guard_rejects_before_token_consumption(session):
    """版本前置必须发生在票据消费**之前**。

    观察点：``verify`` 的消费记录写库即代表票已用过。若重读比较晚于
    票据校验，冲突时票已被消费——用户重试只能重新走预览，而这张票
    实际上一次都没执行过。这里钉住拒绝顺序（实现里有两处重读：校验前
    与持锁后；后者是校验期间窗口的兜底，前者保证票据不被白白消费）。
    """
    from app.models.confirm_token_use import ConfirmTokenUse

    user, project, api, conv = await _seed_api(session)
    versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    payload = build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=versions,
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": project.id, "impact": payload["impact_digest"],
         "versions": versions},
        True,
    )
    _bump(api)
    await session.flush()

    with pytest.raises(TargetVersionConflict):
        await confirm_and_delete_targets(
            session, user=user, conversation_id=conv.id,
            project_id=project.id, payload=payload, token=token,
        )
    used = (await session.execute(
        select(ConfirmTokenUse).where(ConfirmTokenUse.token == token)
    )).scalars().all()
    assert used == [], "版本冲突不得消费票据"


async def test_v1_legacy_ticket_without_version_context_is_typed(session):
    """灰色迁移：旧协议签的票（上下文无版本段）在新代码下 → 同码拒绝。

    上下文摘要是整体哈希，反解不出「变的是版本还是内容」；旧票的上下文
    形状**已知**，用旧形状重算能通过就说明缺的只是版本绑定。这条分支在
    灰度窗口内是唯一可达的 typed 路径，必须钉住。
    """
    user, project, api, conv = await _seed_api(session)
    versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    payload = build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=versions,
    )
    legacy_token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": project.id, "impact": payload["impact_digest"]},
        True,
    )

    with pytest.raises(TargetVersionConflict) as exc:
        await confirm_and_delete_targets(
            session, user=user, conversation_id=conv.id,
            project_id=project.id, payload=payload, token=legacy_token,
        )
    assert exc.value.code == EXPECTED_CODE
    assert exc.value.reason == "ticket_not_version_bound"
    assert (await session.execute(
        select(Api).where(Api.id == api.id)
    )).scalar_one_or_none() is not None, "冲突必须零删除"


async def test_v1_content_change_still_uses_generic_rejection(session):
    """对照：内容真变了（名称）→ 仍是通用拒绝，不能都报版本冲突。"""
    user, project, api, conv = await _seed_api(session)
    versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    payload = build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=versions,
    )
    legacy_token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": project.id, "impact": payload["impact_digest"]},
        True,
    )
    api.path = "/changed-after-preview"
    await session.flush()

    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv.id,
        project_id=project.id, payload=payload, token=legacy_token,
    )
    assert ok is False
    assert err and action_id is None
    assert (await session.execute(
        select(Api).where(Api.id == api.id)
    )).scalar_one_or_none() is not None


async def test_v1_delete_matching_version_still_deletes(session):
    """正向对照：版本一致时链路不被新判据挡住。"""
    user, project, api, conv = await _seed_api(session)
    versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    payload = build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=versions,
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {
            "project_id": project.id,
            "impact": payload["impact_digest"],
            "versions": versions,
        },
        True,
    )
    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv.id,
        project_id=project.id, payload=payload, token=token,
    )
    assert ok is True, err
    assert action_id is not None
    assert (await session.execute(
        select(Api).where(Api.id == api.id)
    )).scalar_one_or_none() is None


# ---------------------------------------------------------------------------
# 验收 62（V2）：审批后版本漂移 → target_version_conflict、零删除
# ---------------------------------------------------------------------------


async def test_v2_delete_version_drift_uses_the_same_code(session):
    user, project, api, conv = await _seed_api(session)
    task = AIWorkflowTask(
        user_id=user.id, conversation_id=conv.id, project_id=project.id,
        request_text="删接口", goal="删除测试", plan_json={},
        status="awaiting_approval",
    )
    session.add(task)
    await session.flush()
    step = AIWorkflowStep(
        task_id=task.id, step_key="s1", tool_name="api.delete",
        input_json={"api_id": api.id}, status="pending",
        idempotency_key=f"b601-{uuid.uuid4().hex}",
    )
    session.add(step)
    await session.flush()

    # 审批时：服务端计算影响绑定（含版本段）。
    _payload, _snapshot, approval_digest, _preview = await _prepare(
        session, user=user, tool_name="api.delete",
        data=ApiDeleteInput(api_id=api.id),
    )
    step.impact_digest = approval_digest
    await session.flush()

    # 审批之后目标被改：执行前重算只剩版本段不同。
    _bump(api)
    await session.flush()

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=ApiDeleteInput(api_id=api.id),
        )
    assert exc.value.code == EXPECTED_CODE, "V2 必须与 V1 同一机器码"
    assert (await session.execute(
        select(Api).where(Api.id == api.id)
    )).scalar_one_or_none() is not None, "冲突必须零删除"


# ---------------------------------------------------------------------------
# 验收 60：协议版本领取过滤（0094）
# ---------------------------------------------------------------------------


def _plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建测试项目",
        "summary": "创建一个测试项目",
        "steps": [{
            "step_id": "create_project",
            "tool": "project.create",
            "title": "创建项目",
            "input": {"code": "p1", "name": "项目"},
            "depends_on": [],
        }],
    })


async def _seed_task(session, *, protocol_version, status):
    """直接建任务（不经 create_task），以便显式构造存量 NULL 协议行。"""
    user = User(username=f"b601p_{uuid.uuid4().hex[:8]}", password_hash="x")
    session.add(user)
    await session.flush()
    task = AIWorkflowTask(
        user_id=user.id, conversation_id=None, project_id=None,
        request_text="推进任务", goal="测试", summary="",
        plan_json=_plan().model_dump(mode="json", by_alias=True),
        status=status, protocol_version=protocol_version,
    )
    session.add(task)
    await session.flush()
    step = AIWorkflowStep(
        task_id=task.id, step_key="create_project",
        tool_name="project.create", input_json={"code": "p1", "name": "项目"},
        status="pending", idempotency_key=f"b601p-{uuid.uuid4().hex}",
    )
    session.add(step)
    await session.flush()
    return user, task, step


async def _add_effect(session, task, step):
    session.add(AIWorkflowEffect(
        effect_identity=uuid.uuid4().hex + uuid.uuid4().hex,
        task_id=task.id, step_key=step.step_key,
        input_digest="d" * 64, effect_scope_key=uuid.uuid4().hex,
    ))
    await session.flush()


async def _assert_claim_fenced_by_old_worker(session, task, step):
    with pytest.raises(WorkflowError) as exc:
        await claim_step(
            session, task_id=task.id, step_key=step.step_key,
            worker_id="old-worker", supported_protocol_version=1,
        )
    assert exc.value.code == "step_already_leased", "领取必须 0 行"
    await session.refresh(step)
    assert step.status == "pending", "旧声明的领取不得留下执行痕迹"
    assert step.lease_token is None
    assert step.attempts == 0


async def test_create_task_stamps_current_protocol_version(session):
    """新任务显式写当前协议版本；存量行由模型层 NULL 表示协议 1。"""
    user = User(username=f"b601p_{uuid.uuid4().hex[:8]}", password_hash="x")
    session.add(user)
    await session.flush()
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(), request_text="创建项目",
    )
    assert CURRENT_PROTOCOL_VERSION == 2
    assert task.protocol_version == CURRENT_PROTOCOL_VERSION


async def test_old_worker_cannot_claim_new_protocol_task(session):
    _user, task, step = await _seed_task(
        session, protocol_version=2, status="queued",
    )
    await _assert_claim_fenced_by_old_worker(session, task, step)
    # 对照：声明当前版本的 worker 照常领取（不是「一律拒绝」）。
    token = await claim_step(
        session, task_id=task.id, step_key=step.step_key,
        worker_id="new-worker", supported_protocol_version=2,
    )
    await session.refresh(step)
    assert token and step.status == "running"


async def test_old_worker_cannot_claim_legacy_task_with_effect_rows(session):
    """存量 NULL 任务一旦有账本行，旧二进制就无法正确提交/对账。"""
    _user, task, step = await _seed_task(
        session, protocol_version=None, status="queued",
    )
    await _add_effect(session, task, step)
    await _assert_claim_fenced_by_old_worker(session, task, step)
    token = await claim_step(
        session, task_id=task.id, step_key=step.step_key,
        worker_id="new-worker", supported_protocol_version=2,
    )
    assert token


async def test_old_worker_cannot_claim_task_in_protocol_v2_status(session):
    _user, task, step = await _seed_task(
        session, protocol_version=None, status="awaiting_reconciliation",
    )
    await _assert_claim_fenced_by_old_worker(session, task, step)


async def test_old_worker_can_still_claim_plain_legacy_task(session):
    """回滚期存量任务必须仍可推进：NULL 协议 + 无账本行 + 旧状态。"""
    _user, task, step = await _seed_task(
        session, protocol_version=None, status="queued",
    )
    token = await claim_step(
        session, task_id=task.id, step_key=step.step_key,
        worker_id="old-worker", supported_protocol_version=1,
    )
    await session.refresh(step)
    assert token and step.status == "running"


async def test_execute_refuses_unsupported_protocol_before_any_write(session):
    user, task, step = await _seed_task(
        session, protocol_version=2, status="queued",
    )
    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task.id, user_id=user.id, worker_id="old-worker",
            registry=None, authorize=None, supported_protocol_version=1,
        )
    assert exc.value.code == "protocol_version_unsupported"
    await session.refresh(step)
    await session.refresh(task)
    assert step.status == "pending" and step.attempts == 0
    assert task.status == "queued", "拒绝必须发生在任何状态落库之前"


async def test_execute_refuses_legacy_task_with_effects_for_old_worker(session):
    user, task, step = await _seed_task(
        session, protocol_version=None, status="queued",
    )
    await _add_effect(session, task, step)
    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task.id, user_id=user.id, worker_id="old-worker",
            registry=None, authorize=None, supported_protocol_version=1,
        )
    assert exc.value.code == "protocol_version_unsupported"
    await session.refresh(step)
    assert step.status == "pending" and step.attempts == 0
