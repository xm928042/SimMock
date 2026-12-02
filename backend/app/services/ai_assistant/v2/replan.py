"""驳回与异步重规划：单步更新，或整份提案等用户确认。

设计约束：

驳回只重做被驳回的那一步，但评估必须带整个任务上下文；目标步骤已完成、
  或存在传递依赖时，影响可能扩散，改为生成整份提案——live plan 在确认前
  不变（``proposed_plan_json`` / ``awaiting_plan_confirmation``）。
模型超时/配额/非法 JSON 都回到可重试的 ``replanning``，把原因写进
  ``replan_error_json``；不留半状态。
LLM 调用在锁与长事务之外：先短事务落租约与快照，调用后再开短事务校验
  同一租约 + revision，避免「模型思考期间计划被别人改了」还照旧覆盖。
单步结果复用 ``TaskPlan`` 契约解析（恰好一个 step），不新造第二份
  解析器；整份结果同样走 ``parse_task_plan``。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import can_write_project
from app.models.ai_workflow import AIWorkflowStep
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.services.ai_assist import _call_llm, get_last_model, get_last_usage
from app.services.ai_assistant.context_budget import effective_context_window
from app.services.ai_assistant.permissions import (
    UserAIPermissions,
    load_permissions,
    permission_denied_error,
)
from app.services.ai_assistant.v2.body_text import restore_body, restore_plan_bodies, split_body
from app.services.ai_assistant.v2.contracts import (
    TaskPlan, TaskPlanValidationError, parse_task_plan,
)
from app.services.ai_assistant.v2.planner import (
    build_replan_messages, clip_plan_copy, normalize_apply_modes,
    plan_permission_violations, raise_if_prompt_exceeds_context_window,
)
from app.services.ai_assistant.v2.registry import (
    ToolRegistry, ToolValidationIssue,
)
from app.services.ai_assistant.v2.state import require_action
from app.services.ai_assistant.v2.workflow import (
    LEASE_SECONDS,
    WorkflowError,
    _resolve_refs,
    apply_plan_preserving_completed,
    owned_task,
    preflight_step_refs,
    reset_dependents,
    split_plan_bodies,
    task_page_state_hints,
    task_steps,
)
from app.services.ai_usage import effective_max_tokens, record_usage

MAX_FEEDBACK_CHARS = 2000
# 提案里的完整正文（可能 >2000 字符）单独存放，确认时回填；不下发给前端。
PROPOSED_BODIES_KEY = "_bodies"

REJECTABLE_STEP_STATUSES = frozenset({
    "awaiting_approval", "pending", "failed", "blocked",
})


_OMITTED = object()


async def _resolve_permissions(
    session: AsyncSession, user_id: int,
    permissions: UserAIPermissions | None | object,
) -> UserAIPermissions:
    """显式传 ``None`` 一律全关；只有省略入参才回落到唯一 DB loader。

        接线前 router 不传该参数（``_OMITTED``），由 DB 快照决定权限，
        避免所有既有回归被无条件 403；起 router 显式传服务端快照。
    """
    if isinstance(permissions, UserAIPermissions):
        return permissions
    if permissions is None:
        return UserAIPermissions(False, False, False, False)
    return await load_permissions(session, user_id)


def _deny_plan(
    plan: TaskPlan, registry: ToolRegistry,
    permissions: UserAIPermissions,
) -> None:
    """六真写读路径共用的唯一判据：违规即 403，不触碰 live plan/revision。

    读回的 ``denied_actions`` 与每个 ``ToolDefinition.action`` 都过同一函数；
    ``missing_actions`` 只收受控字面量（F3 defer 的不可哈希脏值由
    ``plan_permission_violations`` 过滤），不自行拼第二份动作集合。
    """
    missing, _pruned = plan_permission_violations(plan, registry, permissions)
    if not missing:
        return
    raise permission_denied_error(missing[0])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def transitive_dependents(steps: list[dict[str, Any]], step_key: str) -> set[str]:
    """Return every step that (transitively) depends on ``step_key``."""
    found: set[str] = set()
    frontier = {step_key}
    while frontier:
        next_frontier: set[str] = set()
        for item in steps:
            key = item.get("step_id")
            if key in found or key in frontier:
                continue
            deps = item.get("depends_on") or []
            if isinstance(deps, list) and frontier.intersection(deps):
                next_frontier.add(key)
        found |= next_frontier
        frontier = next_frontier
    return found


def replan_mode(
    steps: list[dict[str, Any]], step_key: str, *,
    completed: set[str] | None = None,
) -> str:
    """``full`` when the target is done or anything downstream depends on it."""
    if completed and step_key in completed:
        return "full"
    return "full" if transitive_dependents(steps, step_key) else "single"


def _release_lease(task) -> None:
    task.lease_owner = None
    task.lease_expires_at = None


def _issue_payload(review: Any) -> list[dict[str, Any]]:
    return [
        {
            "step_id": issue.step_id,
            "code": issue.code,
            "path": list(issue.path),
            "message": issue.full_message,
        }
        for issue in review.blocking_errors[:20]
    ]


async def _record_replan_error(
    session: AsyncSession, *, task_id: int, user_id: int, worker_id: str,
    code: str, message: str, issues: list[dict[str, Any]] | None = None,
):
    """Re-open the short transaction and persist a retryable failure."""
    # 锁后读 status/lease_owner：LLM 思考期间并发 cancel/edit 可能已提交，
    # 必须取锁生效时的行值（route 预读的 identity map 实例是旧的）。
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    if task.status != "replanning" or task.lease_owner != worker_id:
        if task.lease_owner == worker_id:
            _release_lease(task)
            await session.commit()
        await session.refresh(task)
        return task
    task.replan_error_json = {
        "code": code,
        "message": message[:500],
        "issues": issues or [],
    }
    task.last_error_code = code
    _release_lease(task)
    await session.commit()
    await session.refresh(task)
    return task


async def reject_step(
    session: AsyncSession, *, task_id: int, user_id: int,
    step_key: str, feedback: str,
):
    """Record the user's rejection and hand the task to the async replanner.

    Returns immediately: the client polls ``replanning`` and drives
    ``/replan/run`` (LLM calls must not run inside the request's task lock).
    """
    text = (feedback or "").strip()
    if not text:
        raise WorkflowError("replan_feedback_required")
    if len(text) > MAX_FEEDBACK_CHARS:
        raise WorkflowError("replan_feedback_too_long")

    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    require_action(task, "reject")
    step = next(
        (item for item in await task_steps(session, task_id=task.id)
         if item.step_key == step_key),
        None,
    )
    if step is None:
        raise WorkflowError("step_not_found")
    if step.status not in REJECTABLE_STEP_STATUSES:
        raise WorkflowError("step_not_rejectable")

    task.replan_feedback = text
    task.replan_target_key = step_key
    task.replan_error_json = None
    task.last_error_code = None
    # 新的重排会生成新提案；旧提案（含未答问题）不能继续挂在任务上。
    task.proposed_plan_json = None
    task.proposed_revision = None
    # 重排开始即作废任何进行中的执行租约：replanning 期间禁止 run/approve。
    _release_lease(task)
    task.status = "replanning"
    await session.commit()
    await session.refresh(task)
    return task


def _prompt_context(
    task, steps, step_key: str, mode: str,
) -> dict[str, Any]:
    plan = dict(task.plan_json or {})
    plan_steps = [dict(item) for item in plan.get("steps") or [] if isinstance(item, dict)]
    target = next(
        (item for item in plan_steps if item.get("step_id") == step_key), None,
    )
    if target is None:
        raise WorkflowError("replan_target_missing")
    step_row = next(item for item in steps if item.step_key == step_key)
    target_input = restore_body(step_row.input_json, step_row.body_text)
    completed = {
        item.step_key: item for item in steps if item.status == "completed"
    }
    downstream = transitive_dependents(plan_steps, step_key)
    return {
        "mode": mode,
        "feedback": task.replan_feedback or "",
        "goal": plan.get("goal"),
        "summary": plan.get("summary"),
        "current_plan": plan_steps,
        "target": {
            "step_id": step_key,
            "tool": target.get("tool"),
            "title": target.get("title"),
            "input": target_input,
            "status": step_row.status,
        },
        "completed_steps": [
            {
                "step_id": key,
                "tool": row.tool_name,
                # 已完成步骤只回有界摘要；完整正文只给目标步骤。
                "input": row.input_json,
                "output": row.output_json,
            }
            for key, row in completed.items()
        ],
        "downstream_steps": sorted(downstream),
    }


async def run_replan(
    session: AsyncSession, *, task_id: int, user_id: int, worker_id: str,
    settings: Any, registry: ToolRegistry, locale: str = "zh-CN",
    allowed_api_ids: set[int] | None = None,
    example_to_api: dict[int, int] | None = None,
    allowed_example_ids: set[int] | None = None,
    try_send_allowed_api_ids: set[int] | None = None,
    resources: dict[str, Any] | None = None,
    withdrawal_candidates: dict[str, Any] | None = None,
    delete_intent: bool = False,
    permissions: UserAIPermissions | None | object = _OMITTED,
):
    """Drive one replanning attempt; safe to call again after a failure."""
    # P0-1：build_replan_messages 之前取服务端权限；同一对象贯穿本次重排的
    # 提示词、_apply_single / _apply_proposal 与所有写库路径。
    perms = await _resolve_permissions(session, user_id, permissions)
    # 锁后读 status/cancel/lease/revision/plan_json：/replan/run 路由先普通读
    # 预载过实例，并发 cancel 在预读与锁读之间提交时必须读锁生效时的行值。
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    if task.status != "replanning":
        raise WorkflowError("replan_not_ready")
    if task.cancel_requested:
        raise WorkflowError("task_cancelled")
    now = _utcnow()
    if (
        task.lease_owner
        and task.lease_owner != worker_id
        and task.lease_expires_at is not None
        and task.lease_expires_at > now
    ):
        raise WorkflowError("replan_busy")

    steps = await task_steps(session, task_id=task.id)
    step_key = _target_key(task)
    if step_key is None or not any(item.step_key == step_key for item in steps):
        raise WorkflowError("replan_target_missing")
    completed = {item.step_key for item in steps if item.status == "completed"}
    mode = replan_mode(
        [dict(item) for item in (task.plan_json or {}).get("steps") or []],
        step_key, completed=completed,
    )
    context = _prompt_context(task, steps, step_key, mode)
    snapshot_revision = task.revision or 1
    cw = effective_context_window(settings)
    out_limit = effective_max_tokens(settings, None)
    messages = build_replan_messages(
        context=context, registry=registry, locale=locale, resources=resources,
        withdrawal_candidates=withdrawal_candidates,
        delete_intent=delete_intent,
        permissions=perms,
        context_window=cw,
        max_output_tokens=out_limit,
    )
    raise_if_prompt_exceeds_context_window(
        messages, context_window=cw, max_output_tokens=out_limit,
    )

    task.lease_owner = worker_id
    task.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    task.replan_error_json = None
    task.last_error_code = None
    await session.commit()

    project_id_for_usage = getattr(task, "project_id", None)
    try:
        # LLM 调用在所有事务与行锁之外。
        raw = await _call_llm(settings, messages)
    except Exception as exc:  # noqa: BLE001 - every provider failure is retryable
        return await _record_replan_error(
            session, task_id=task_id, user_id=user_id, worker_id=worker_id,
            code="replan_failed", message=str(exc),
        )
    # 记账旁路（独立 session，失败只告警）：重排此前不入账，导致 purpose
    # 统计缺口、无法按用户 max_tokens 判定是否逼近上限。不碰主业务 session，
    # 避免在二锁前隐式开启事务钉住陈旧快照或在异常时泄漏 lease_owner。
    await record_usage(
        session, project_id=project_id_for_usage, user_id=user_id,
        model=get_last_model() or getattr(settings, "model", ""),
        usage=get_last_usage(),
        ai_config_id=getattr(settings, "ai_config_id", None),
        purpose="replan",
        max_tokens=effective_max_tokens(settings, None),
    )

    try:
        plan = parse_task_plan(raw)
    except TaskPlanValidationError as exc:
        return await _record_replan_error(
            session, task_id=task_id, user_id=user_id, worker_id=worker_id,
            code="replan_invalid", message=str(exc),
        )

    # 展示层兜底：提案落库/回读的 summary/preview 也受
    # 2000/500 上限约束。必须在写 proposed_plan_json 之前完成；确认落库
    # 路径不再截断，避免已完成步骤被判为改动。
    plan = clip_plan_copy(plan)

    # 重排生成的也是「新计划」：写提案 / 单步落库前复用与初始 /v2/plan
    # 完全相同的服务端 apply_mode 规范化；没有页面 hints 时按 direct。
    # 已完成步骤必须保持逐字不变，否则确认时会触发「改已完成步骤」拒绝。
    plan = normalize_apply_modes(
        plan, task_page_state_hints(task), skip_step_ids=completed,
    )

    # 二次锁读同样要取锁生效时的行值：模型思考（LLM）期间并发 cancel/edit
    # 可能已提交；旧实例会让 lease/status/revision 三项复核全部失效。
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    if task.lease_owner != worker_id:
        raise WorkflowError("replan_superseded")
    if task.cancel_requested:
        # 思考期间用户已取消：本次结果基于取消前的计划，丢弃并释放租约。
        _release_lease(task)
        await session.commit()
        raise WorkflowError("task_cancelled")
    if task.status != "replanning":
        _release_lease(task)
        await session.commit()
        await session.refresh(task)
        return task
    if (task.revision or 1) != snapshot_revision:
        # 模型思考期间计划被改过：本次结果基于旧快照，丢弃。
        _release_lease(task)
        await session.commit()
        raise WorkflowError("replan_superseded")

    if mode == "single":
        # P0-1：模型结果解析后、任何 row/plan_json 写前，按服务端权限检查。
        _deny_plan(plan, registry, perms)
        return await _apply_single(
            session, task=task, plan=plan, step_key=step_key,
            registry=registry, allowed_api_ids=allowed_api_ids,
            example_to_api=example_to_api,
            allowed_example_ids=allowed_example_ids,
            try_send_allowed_api_ids=try_send_allowed_api_ids,
            permissions=perms,
        )
    # P0-1：proposed_plan_json 写前按同一快照检查整份提案。
    _deny_plan(plan, registry, perms)
    return await _apply_proposal(
        session, task=task, plan=plan, registry=registry,
        allowed_api_ids=allowed_api_ids,
        example_to_api=example_to_api,
        allowed_example_ids=allowed_example_ids,
        try_send_allowed_api_ids=try_send_allowed_api_ids,
        permissions=perms,
    )


def _target_key(task) -> str | None:
    return getattr(task, "replan_target_key", None)


def proposal_plan_payload(task) -> dict[str, Any] | None:
    """Read the stored proposal with full bodies restored (deep copy)."""
    proposal = getattr(task, "proposed_plan_json", None)
    if not isinstance(proposal, dict):
        return None
    payload = copy.deepcopy(proposal)
    bodies = payload.pop(PROPOSED_BODIES_KEY, {}) or {}
    for item in payload.get("steps") or []:
        if not isinstance(item, dict):
            continue
        key = item.get("step_id")
        if isinstance(key, str) and isinstance(bodies.get(key), str):
            item["input"] = restore_body(item.get("input"), bodies[key])
    return payload


def _proposal_status(plan: TaskPlan) -> str:
    """A proposal with answerable questions waits for answers; otherwise confirm."""
    return (
        "needs_clarification" if plan.needs_input
        else "awaiting_plan_confirmation"
    )


async def _store_proposal(
    session: AsyncSession, *, task, plan: TaskPlan, status: str,
    bump_revision: bool = False,
):
    """Persist a proposal without touching the live plan or step rows.

    Every new proposal bumps ``revision``: both answers and confirm_replan use
    it as an If-Match, so a token prepared for an older proposal (even one
    without questions) cannot be applied to a newer proposal.  Updating the
    same proposal with answers keeps the revision stable.
    """
    payload = plan.model_dump(mode="json", by_alias=True)
    body_by_key = split_plan_bodies(payload)
    proposal = dict(payload)
    if body_by_key:
        proposal[PROPOSED_BODIES_KEY] = body_by_key
    task.proposed_plan_json = proposal
    if bump_revision:
        task.revision = (task.revision or 1) + 1
    task.proposed_revision = task.revision or 1
    task.status = status
    task.replan_error_json = None
    task.last_error_code = None
    _release_lease(task)
    await session.commit()
    await session.refresh(task)
    return task


async def _apply_single(
    session: AsyncSession, *, task, plan: TaskPlan, step_key: str,
    registry: ToolRegistry, allowed_api_ids, example_to_api,
    allowed_example_ids=None,
    try_send_allowed_api_ids: set[int] | None = None,
    permissions: UserAIPermissions | None | object = _OMITTED,
):
    """P0-1：candidate = TaskPlan.model_validate 与 row/plan_json 写前判权限。"""
    perms = await _resolve_permissions(session, task.user_id, permissions)
    replacement = next(
        (item for item in plan.steps if item.step_id == step_key), None,
    )
    if replacement is None:
        return await _record_replan_error(
            session, task_id=task.id, user_id=task.user_id,
            worker_id=task.lease_owner, code="replan_invalid",
            message="单步重排结果里缺少被驳回的步骤。",
        )
    if registry.get(replacement.tool) is None:
        return await _record_replan_error(
            session, task_id=task.id, user_id=task.user_id,
            worker_id=task.lease_owner, code="replan_invalid",
            message=f"未知工具：{replacement.tool}",
        )
    current = dict(task.plan_json or {})
    stored_steps = [
        dict(item) for item in current.get("steps") or [] if isinstance(item, dict)
    ]
    target = next(
        (item for item in stored_steps if item.get("step_id") == step_key), None,
    )
    if target is None:
        return await _record_replan_error(
            session, task_id=task.id, user_id=task.user_id,
            worker_id=task.lease_owner, code="replan_invalid",
            message="目标步骤已不在当前计划中。",
        )
    # depends_on 保持服务端原值：单步重排不允许顺手改依赖顺序。
    candidate_steps = []
    for item in stored_steps:
        if item.get("step_id") == step_key:
            item = {
                **item,
                "tool": replacement.tool,
                "title": replacement.title,
                "preview": replacement.preview,
                "rationale": replacement.rationale,
                "input": replacement.input,
            }
        candidate_steps.append(item)
    # 单步重排只改目标步骤，但模型可以同时提出该步骤的澄清项；把问题并入
    # 候选计划，后面的 needs_input 分支才能把它保存成可回答提案。其它步骤
    # 的旧问题保留，目标步骤的旧问题被本次结果替换。
    kept_questions = [
        question for question in current.get("clarifications") or []
        if isinstance(question, dict) and question.get("step_id") != step_key
    ]
    new_questions = [
        question.model_dump(mode="json", by_alias=True)
        for question in plan.clarifications
    ]
    candidate_payload = {
        **current, "steps": candidate_steps,
        "clarifications": [*kept_questions, *new_questions],
    }
    try:
        candidate = TaskPlan.model_validate(candidate_payload)
    except (ValidationError, ValueError, TypeError) as exc:
        # 单步替换可能让整份计划违例（典型：目标步骤原本独立，重排却给了
        # $ref 而未改 depends_on），pydantic 在写库前抛错。这属于模型可修的
        # 输入问题，必须落成可重试的 replan_invalid 并释放租约；漏到路由层
        # 会变成 500，任务卡在 replanning 直到租约超时。
        return await _record_replan_error(
            session, task_id=task.id, user_id=task.user_id,
            worker_id=task.lease_owner, code="replan_invalid",
            message=f"重排结果没有通过计划校验：{exc}"[:500],
        )
    task_rows = await task_steps(session, task_id=task.id)
    completed_keys = {
        step.step_key for step in task_rows if step.status == "completed"
    }
    # 候选由当前计划与替换步骤合并而来，落库前必须与初始/整份重排同一口径
    # 重新规范化 apply_mode。单步重排只允许改目标步骤：已完成步骤和其余
    # 步骤都逐字跳过，避免 plan_json 与未重写的 step 行产生 apply_mode 漂移。
    untouched = completed_keys | {
        step.step_id for step in candidate.steps if step.step_id != step_key
    }
    plan = normalize_apply_modes(
        candidate, task_page_state_hints(task), skip_step_ids=untouched,
    )
    candidate = plan
    # P0-1：读回的 denied_actions 与每个 ToolDefinition.action 都走同一判据。
    # 在写 row（tool_name/input_json/...）与 task.plan_json / revision 之前。
    _deny_plan(candidate, registry, perms)
    if candidate.needs_input:
        # 单步目标本身可能要求补充输入：保存完整候选计划作为可回答提案，
        # 不写入 live plan / step 行；确认仍走 confirm_replan。
        _carry_unchanged_bodies(candidate, task, task_rows)
        review_plan = candidate
    else:
        # 其余步骤保留摘要在 candidate（避免写回 bloated plan_json），仅在 review 副本还原长正文；
        # 必须排除被重排的目标步骤 step_key，避免旧 row.body_text 覆盖新输入或注入非正文工具。
        review_plan = TaskPlan.model_validate(
            restore_plan_bodies(
                candidate.model_dump(mode="python", by_alias=True),
                [row for row in task_rows if row.step_key != step_key],
            )
        )
    review = registry.review(
        review_plan, allowed_api_ids=allowed_api_ids,
        example_to_api=example_to_api,
        allowed_example_ids=allowed_example_ids,
        try_send_allowed_api_ids=try_send_allowed_api_ids,
    )
    if review.blocking_errors:
        return await _record_replan_error(
            session, task_id=task.id, user_id=task.user_id,
            worker_id=task.lease_owner, code="replan_invalid",
            message="重排结果没有通过计划校验。",
            issues=_issue_payload(review),
        )
    if candidate.needs_input:
        return await _store_proposal(
            session, task=task, plan=candidate, status="needs_clarification",
            bump_revision=True,
        )

    row = next(item for item in task_rows if item.step_key == step_key)
    target_step = next(
        item for item in candidate.steps if item.step_id == step_key
    )
    summary, body = split_body(target_step.tool, target_step.input)
    row.tool_name = target_step.tool
    row.input_json = summary
    row.body_text = body
    row.status = "awaiting_approval"
    row.approval_digest = None
    row.approved_at = None
    row.error_code = None
    row.error_detail = None
    row.started_at = None
    row.finished_at = None
    # attempts 一并清零：重试耗尽（attempts >= MAX_ATTEMPTS）的步骤正是最
    # 常见被驳回的对象，不清零的话批准后执行层直接跳过，任务永久卡死。
    row.attempts = 0

    new_steps = []
    for step in candidate.steps:
        item = step.model_dump(mode="json", by_alias=True)
        if item.get("step_id") == step_key:
            item = {**item, "input": summary}
        new_steps.append(item)
    task.plan_json = {
        **current,
        "steps": new_steps,
        "clarifications": [
            question.model_dump(mode="json", by_alias=True)
            for question in candidate.clarifications
        ],
    }
    await reset_dependents(session, task=task, changed_step_key=step_key)
    task.revision = (task.revision or 1) + 1
    task.status = "awaiting_approval"
    task.replan_target_key = None
    task.replan_feedback = None
    task.proposed_plan_json = None
    task.proposed_revision = None
    task.replan_error_json = None
    task.last_error_code = None
    _release_lease(task)
    await session.commit()
    await session.refresh(task)
    return task


def _carry_unchanged_bodies(plan: TaskPlan, task, steps) -> None:
    """Reattach full bodies the model could not see.

    重排 prompt 只发计划里的有界摘要（``response_body`` 截到 2000 字），模型
    抄回的 JSON 因此可能是截断的——直接把摘要交给工具校验会失败，让模型
    重新生成长正文又会丢内容。对未改动的 ``response_body``，服务端从
    step 行的 ``body_text`` 接回全文，再做 review。
    """
    old_by_key = {
        item.get("step_id"): item
        for item in (task.plan_json or {}).get("steps") or []
        if isinstance(item, dict)
    }
    rows = {step.step_key: step for step in steps}
    for step in plan.steps:
        old_entry = old_by_key.get(step.step_id)
        row = rows.get(step.step_id)
        if old_entry is None or row is None or not row.body_text:
            continue
        old_input = old_entry.get("input") or {}
        if step.input.get("response_body") != old_input.get("response_body"):
            continue
        step.input["response_body"] = row.body_text
        step.input.pop("body_truncated", None)


async def _apply_proposal(
    session: AsyncSession, *, task, plan: TaskPlan,
    registry: ToolRegistry, allowed_api_ids, example_to_api,
    allowed_example_ids=None,
    try_send_allowed_api_ids: set[int] | None = None,
    permissions: UserAIPermissions | None | object = _OMITTED,
):
    """P0-1：task.proposed_plan_json 写前判权限；被拒不落任何提案状态。"""
    perms = await _resolve_permissions(session, task.user_id, permissions)
    steps = await task_steps(session, task_id=task.id)
    completed_keys = {
        step.step_key for step in steps if step.status == "completed"
    }
    plan = normalize_apply_modes(
        plan, task_page_state_hints(task), skip_step_ids=completed_keys,
    )
    _carry_unchanged_bodies(plan, task, steps)
    _deny_plan(plan, registry, perms)
    review = registry.review(
        plan, allowed_api_ids=allowed_api_ids, example_to_api=example_to_api,
        allowed_example_ids=allowed_example_ids,
        try_send_allowed_api_ids=try_send_allowed_api_ids,
    )
    if review.blocking_errors:
        return await _record_replan_error(
            session, task_id=task.id, user_id=task.user_id,
            worker_id=task.lease_owner, code="replan_invalid",
            message="重排提案没有通过计划校验。",
            issues=_issue_payload(review),
        )
    return await _store_proposal(
        session, task=task, plan=plan,
        status=_proposal_status(plan), bump_revision=True,
    )


@dataclass(frozen=True)
class _DeleteTarget:
    """本计划将删除的一个实体（含识别重建所需的业务键）。

    ``entity`` 是删除目标的 id；``delete_step`` 是发起删除的步骤。业务键
    （api: project_id+method+path；project: code）读不到时保持 None——此时
    无法识别「同资源重建」，该目标不进入 exclude 集合，宁可让 preflight
    照常报冲突。
    """

    delete_step: str
    kind: str  # "api" | "project"
    entity: int
    project_id: int | None = None
    method: str | None = None
    path: str | None = None
    code: str | None = None


async def _resolve_delete_targets(
    session: AsyncSession, plan: TaskPlan, outputs: dict[str, Any],
) -> tuple[list[_DeleteTarget], list[_DeleteTarget]]:
    """解析提案里的删除目标，按实体类型分成 api / project 两组。

        分开的原因：``Api.id`` 与 ``Project.id`` 是两套自增序列，把两个
        set 合成一个 set[int] 会让「删除 project id=N」顺带排除 Api.id=N
        的路径冲突检查。
    """
    api_targets: list[_DeleteTarget] = []
    project_targets: list[_DeleteTarget] = []
    for step in plan.steps:
        if step.tool not in {"api.delete", "project.delete"}:
            continue
        field = "api_id" if step.tool == "api.delete" else "project_id"
        entity = _resolved_int((step.input or {}).get(field), outputs)
        if entity is None:
            # 目标值解析不出来 → 保守处理：不排除、也不识别重建。
            continue
        if step.tool == "api.delete":
            row = await session.get(Api, entity)
            api_targets.append(_DeleteTarget(
                delete_step=step.step_id, kind="api", entity=entity,
                project_id=row.project_id if row is not None else None,
                method=str(row.method).upper() if row is not None else None,
                path=row.path if row is not None else None,
            ))
        else:
            row = await session.get(Project, entity)
            project_targets.append(_DeleteTarget(
                delete_step=step.step_id, kind="project", entity=entity,
                code=row.code if row is not None else None,
            ))
    return api_targets, project_targets


def _transitive_dependencies(plan: TaskPlan) -> dict[str, set[str]]:
    """每个步骤的传递依赖集合（``depends_on`` 闭包）。

        重建步骤必须「在删除步骤之后执行」——只查直接依赖会漏掉
        create → helper → delete 这类链。
    """
    direct = {step.step_id: set(step.depends_on or []) for step in plan.steps}
    closure: dict[str, set[str]] = {}

    def collect(step_id: str) -> set[str]:
        if step_id in closure:
            return closure[step_id]
        acc: set[str] = set()
        for dep in direct.get(step_id, ()):
            acc.add(dep)
            acc |= collect(dep)
        closure[step_id] = acc
        return acc

    for step_id in direct:
        collect(step_id)
    return closure


def _unique_candidates(candidates: dict[int, list[str]]) -> dict[int, str]:
    """只接受「实体唯一对应一个步骤、且该步骤也只服务这个实体」的映射。"""
    claims: dict[str, int] = {}
    for step_ids in candidates.values():
        for step_id in step_ids:
            claims[step_id] = claims.get(step_id, 0) + 1
    return {
        entity: step_ids[0]
        for entity, step_ids in candidates.items()
        if len(step_ids) == 1 and claims[step_ids[0]] == 1
    }


def _rebuild_maps(
    plan: TaskPlan, completed: dict[str, Any],
    api_targets: list[_DeleteTarget], project_targets: list[_DeleteTarget],
    outputs: dict[str, Any],
) -> tuple[dict[int, str], dict[int, str]]:
    """识别「删除某实体后按同一业务身份重建」的步骤映射。

        重建判定：不能只看同项目 + 依赖删除步骤——同项目下
        不同 method/path 的 create 会被误当成重建，下游 ``$ref`` 被静默
        改指到错误的接口。api 必须 method+path+project_id 全部匹配，
        project 必须 code 匹配；业务键读不到就不算重建。
    """
    closure = _transitive_dependencies(plan)
    api_candidates: dict[int, list[str]] = {}
    project_candidates: dict[int, list[str]] = {}

    for step in plan.steps:
        if step.step_id in completed:
            continue
        data = step.input or {}
        if step.tool == "api.create":
            method = data.get("method")
            path = data.get("path")
            if not isinstance(method, str) or not isinstance(path, str):
                continue
            project_id = _resolved_int(data.get("project_id"), outputs)
            deps = closure.get(step.step_id, set())
            for target in api_targets:
                if (
                    target.project_id is None
                    or target.method is None
                    or target.path is None
                ):
                    continue
                if target.delete_step not in deps:
                    continue
                if str(method).upper() != target.method or path != target.path:
                    continue
                if project_id != target.project_id:
                    continue
                api_candidates.setdefault(target.entity, []).append(step.step_id)
        elif step.tool == "project.create":
            code = data.get("code")
            if not isinstance(code, str):
                continue
            deps = closure.get(step.step_id, set())
            for target in project_targets:
                if target.code is None or target.delete_step not in deps:
                    continue
                if code != target.code:
                    continue
                project_candidates.setdefault(target.entity, []).append(step.step_id)

    return _unique_candidates(api_candidates), _unique_candidates(project_candidates)


def _ref_entity_kind(tool_name: str | None, path: Any) -> str | None:
    """``$ref`` 指向的实体类型。

        ``/id`` 取产生步骤自身的实体类型；``/project_id`` 与 ``/api_id``
        按字段语义判定。按值判类型会误杀：Project.id 与 Api.id 是两套序列，
        合法 project 引用恰好等于被删 api id 时不得算 dangling。
    """
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    head = path.lstrip("/").split("/")[0]
    if head == "project_id":
        return "project"
    if head == "api_id":
        return "api"
    if head == "id":
        for prefix, kind in (
            ("api_example.", "example"), ("api.", "api"), ("project.", "project"),
        ):
            if tool_name and tool_name.startswith(prefix):
                return kind
    return None


def _rewrite_pending_refs_to_rebuild(
    plan: TaskPlan, completed: dict[str, Any], outputs: dict[str, Any],
    rebuild_api: dict[int, str], rebuild_project: dict[int, str],
) -> bool:
    """删除重建的 ``$ref`` 衔接。

        未执行步骤里指向「被删旧产物」的 ``$ref`` 重写到重建步骤，否则执行
        到一半才因旧 id 失效而失败。只改写 ``/id`` 单段路径——多段路径
        （``/project_id/x``）在新步骤输出里未必存在，改写等于把错误推迟到
        执行层；这类引用留给 dangling 检查拒绝。

        删除步骤自身的引用**必须跳过**：它引用的就是待删目标，把它改指
        重建步骤会形成「删除依赖重建、重建依赖删除」的环。重建步骤自身也跳过，避免自指。
    """
    if not rebuild_api and not rebuild_project:
        return False
    delete_steps = {
        step.step_id for step in plan.steps
        if step.tool in {"api.delete", "project.delete"}
    }
    rebuild_steps = set(rebuild_api.values()) | set(rebuild_project.values())
    rewritten = False

    for step in plan.steps:
        if (
            step.step_id in completed
            or step.step_id in delete_steps
            or step.step_id in rebuild_steps
        ):
            continue
        source = step.input
        if not isinstance(source, dict):
            continue
        changed = False
        used_targets: set[str] = set()

        def walk(value: Any) -> Any:
            nonlocal changed
            if isinstance(value, dict):
                if value.get("$ref") == "step_output":
                    target = value.get("step_id")
                    path = value.get("path")
                    producer = (
                        completed.get(target) if isinstance(target, str) else None
                    )
                    if producer is not None and path == "/id":
                        entity = _entity_at_path(
                            producer.output_json or {}, path,
                        )
                        kind = _ref_entity_kind(producer.tool_name, path)
                        new_target: str | None = None
                        if kind == "api" and entity is not None:
                            new_target = rebuild_api.get(entity)
                        elif kind == "project" and entity is not None:
                            new_target = rebuild_project.get(entity)
                        if new_target is not None and new_target != step.step_id:
                            changed = True
                            used_targets.add(new_target)
                            return {
                                "$ref": "step_output", "step_id": new_target,
                                "path": "/id",
                            }
                return {key: walk(child) for key, child in value.items()}
            if isinstance(value, list):
                return [walk(child) for child in value]
            return value

        new_input = walk(source)
        if changed:
            step.input = new_input
            new_deps = list(step.depends_on or [])
            for target in sorted(used_targets):
                if target != step.step_id and target not in new_deps:
                    new_deps.append(target)
            step.depends_on = new_deps
            rewritten = True
    return rewritten


def _entity_at_path(output: dict[str, Any], path: Any) -> int | None:
    """从已完成步骤输出里取出 ``$ref`` path 指向的实体 id（只认顶层字段）。"""
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    head = path.lstrip("/").split("/")[0]
    value = output.get(head) if head else None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _pending_refs_to_deleted_entities(
    plan: TaskPlan, completed: dict[str, Any],
    api_targets: list[_DeleteTarget], project_targets: list[_DeleteTarget],
) -> list[tuple[str, str]]:
    """未执行步骤中仍指向「将被删除实体」的 ``$ref``（step_id, 目标步骤）。

        删除步骤自己的引用不算：它引用的正是待删目标。实体类型按
        ``$ref`` 语义判定，不按原始值。
    """
    from app.services.ai_assistant.v2.workflow import _iter_step_refs

    api_ids = {target.entity for target in api_targets}
    project_ids = {target.entity for target in project_targets}
    delete_steps = {
        step.step_id for step in plan.steps
        if step.tool in {"api.delete", "project.delete"}
    }
    found: list[tuple[str, str]] = []
    for step in plan.steps:
        if step.step_id in completed or step.step_id in delete_steps:
            continue
        for ref, _path in _iter_step_refs(step.input):
            target = ref.get("step_id")
            producer = (
                completed.get(target) if isinstance(target, str) else None
            )
            if producer is None:
                continue
            kind = _ref_entity_kind(producer.tool_name, ref.get("path"))
            if kind is None:
                continue
            entity = _entity_at_path(
                producer.output_json or {}, ref.get("path"),
            )
            if entity is None:
                continue
            if kind == "api" and entity in api_ids:
                found.append((step.step_id, target))
            elif kind == "project" and entity in project_ids:
                found.append((step.step_id, target))
    return found


def _resolved_int(value: Any, outputs: dict[str, Any]) -> int | None:
    """Resolve a literal or a *completed* ``$ref`` to an int.

    A reference to a not-yet-executed step has no value yet; it is valid in
    the plan (execution resolves it later), so the DB preflight must defer
    rather than report a missing target.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, dict) and value.get("$ref") == "step_output":
        target = value.get("step_id")
        if not isinstance(target, str) or target not in outputs:
            return None
    try:
        resolved = _resolve_refs(value, outputs)
    except (WorkflowError, KeyError, TypeError, IndexError):
        return None
    if isinstance(resolved, int) and not isinstance(resolved, bool):
        return resolved
    return None


def _deferred_ref(value: Any, outputs: dict[str, Any]) -> bool:
    """True when a ``$ref`` target has not executed yet (value unknowable now)."""
    return (
        isinstance(value, dict)
        and value.get("$ref") == "step_output"
        and value.get("step_id") not in outputs
    )


async def _db_preflight(
    session: AsyncSession, plan: TaskPlan, *,
    outputs: dict[str, Any], user_id: int,
    exclude_api_ids: set[int] | None = None,
    exclude_project_ids: set[int] | None = None,
) -> list[ToolValidationIssue]:
    """Deterministic DB checks before a proposal becomes executable.

        计划 review 只懂 schema 与引用形态，不懂数据库现状。这里补上确认前的
        确定性校验：项目 code 全局唯一、api method+path 不撞车、目标实体存在且
        当前用户有写权限。已完成步骤不再检查——它们已经执行过。

        ``exclude_*_ids``：提案自身「删除后按同一业务身份重建」的实体 id。
        这些行在 preflight 时点仍然存在，但确认后、执行到重建步骤前会被
        本计划的删除步骤清掉——把它们算作冲突会误杀同路径删除重建。
        必须按 api / project 分开：两表 id 是独立序列，混用会让
        「删除 project id=N」放行 Api.id=N 的路径冲突。
    """
    issues: list[ToolValidationIssue] = []
    user = await session.get(User, user_id)
    excluded_apis = exclude_api_ids or set()
    excluded_projects = exclude_project_ids or set()

    def add(step_id: str, code: str, message: str, detail: str = "") -> None:
        issues.append(ToolValidationIssue(
            step_id=step_id, code=code, message=message, detail=detail,
        ))

    for step in plan.steps:
        if step.step_id in outputs:
            continue
        data = step.input or {}
        if step.tool == "project.create":
            code = data.get("code")
            if isinstance(code, str):
                exists = (await session.execute(
                    select(Project.id).where(Project.code == code)
                )).scalar_one_or_none()
                if exists is not None and exists not in excluded_projects:
                    add(
                        step.step_id, "project_code_taken",
                        "项目编码已被占用，请换一个。",
                        f"project code {code!r} already exists",
                    )
            continue
        if step.tool == "api.create":
            if _deferred_ref(data.get("project_id"), outputs):
                continue
            project_id = _resolved_int(data.get("project_id"), outputs)
            project = (
                await session.get(Project, project_id)
                if project_id is not None else None
            )
            if project is None:
                add(
                    step.step_id, "step_target_missing",
                    "目标项目不存在。", "referenced project does not exist",
                )
                continue
            if user is None or not await can_write_project(session, project, user):
                add(
                    step.step_id, "step_target_forbidden",
                    "没有目标项目的写权限。",
                    "current user cannot write the target project",
                )
            method = str(data.get("method") or "").upper()
            path = data.get("path")
            if method and isinstance(path, str):
                duplicate = (await session.execute(
                    select(Api.id).where(
                        Api.project_id == project.id,
                        Api.method == method,
                        Api.path == path,
                    )
                )).scalar_one_or_none()
                if duplicate is not None and duplicate not in excluded_apis:
                    add(
                        step.step_id, "api_path_taken",
                        "该项目下已有相同方法和路径的接口。",
                        f"{method} {path} already exists in project {project.code}",
                    )
            continue
        if step.tool in {"api_example.create", "api_example.update"}:
            if _deferred_ref(data.get("api_id"), outputs):
                continue
            api_id = _resolved_int(data.get("api_id"), outputs)
            api = await session.get(Api, api_id) if api_id is not None else None
            if api is None:
                add(
                    step.step_id, "step_target_missing",
                    "目标接口不存在。", "referenced api does not exist",
                )
                continue
            project = await session.get(Project, api.project_id)
            if (
                project is None or user is None
                or not await can_write_project(session, project, user)
            ):
                add(
                    step.step_id, "step_target_forbidden",
                    "没有目标接口所在项目的写权限。",
                    "current user cannot write the api's project",
                )
    return issues


async def answer_replan_clarifications(
    session: AsyncSession, *, task_id: int, user_id: int,
    plan: TaskPlan, expected_revision: int,
):
    """Apply answers to the stored replan proposal, never to the live plan.

    The proposal revision is bumped when it is first stored; an answer prepared
    for an older proposal therefore fails the If-Match check instead of
    overwriting the newer questions.  Updating the same proposal with answers
    does not bump the revision, so a multi-question form can be submitted in
    batches with the same token.
    """
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    if task.status != "needs_clarification" or not isinstance(
        task.proposed_plan_json, dict
    ):
        raise WorkflowError("replan_not_ready")
    if (
        expected_revision != (task.revision or 1)
        or task.proposed_revision != (task.revision or 1)
    ):
        raise WorkflowError("revision_conflict")
    steps = await task_steps(session, task_id=task.id)
    completed_keys = {
        step.step_key for step in steps if step.status == "completed"
    }
    plan = normalize_apply_modes(
        plan, task_page_state_hints(task), skip_step_ids=completed_keys,
    )
    return await _store_proposal(
        session, task=task, plan=plan, status=_proposal_status(plan),
    )


async def confirm_replan(
    session: AsyncSession, *, task_id: int, user_id: int, revision: int,
    registry: ToolRegistry, allowed_api_ids: set[int] | None = None,
    example_to_api: dict[int, int] | None = None,
    allowed_example_ids: set[int] | None = None,
    try_send_allowed_api_ids: set[int] | None = None,
    permissions: UserAIPermissions | None | object = _OMITTED,
):
    """Apply the stored proposal after the user confirms it.

        ``revision`` 是 If-Match 令牌：提案生成后 live plan 只要变过，revision 就
    """
    perms = await _resolve_permissions(session, user_id, permissions)
    # Task X 是当前读；populate_existing 让 revision If-Match 读到锁生效时
    # 的行值，而不是路由预载后 identity map 里的旧实例。
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    require_action(task, "replan_confirm")
    if (
        revision != (task.revision or 1)
        or task.proposed_revision != (task.revision or 1)
    ):
        raise WorkflowError("revision_conflict")
    payload = proposal_plan_payload(task)
    if payload is None:
        raise WorkflowError("replan_not_ready")
    try:
        plan = TaskPlan.model_validate(payload)
    except (ValidationError, ValueError, TypeError) as exc:
        raise WorkflowError("replan_invalid") from exc
    steps = await task_steps(session, task_id=task.id)
    completed = {
        step.step_key: step for step in steps if step.status == "completed"
    }
    # 提案可能是旧版本/旧实例写入的，确认落库前再按同一入口规范化一次。
    # 已完成步骤必须逐字跳过：apply_plan_preserving_completed 会把它们与
    # 旧计划输入逐字段比较，多一个 apply_mode 就会被判成「改了已完成步骤」。
    plan = normalize_apply_modes(
        plan, task_page_state_hints(task), skip_step_ids=set(completed),
    )
    # P0-1：proposal 读回 + TaskPlan.model_validate 之后、apply_plan_preserving_completed
    # 和任何 live plan/revision 写入之前。denied_actions 与工具动作同判据。
    _deny_plan(plan, registry, perms)

    review = registry.review(
        plan, allowed_api_ids=allowed_api_ids, example_to_api=example_to_api,
        allowed_example_ids=allowed_example_ids,
        try_send_allowed_api_ids=try_send_allowed_api_ids,
    )
    if review.blocking_errors:
        raise WorkflowError("replan_invalid")

    outputs = {
        key: (step.output_json or {}) for key, step in completed.items()
    }
    # 删除重建衔接：提案删除已完成产物并重建时，先把下游
    # $ref 重写到重建步骤；重写不了且仍有引用指向被删实体 → 整份拒绝，
    # 不放行一份执行到一半必然失败的计划。
    api_targets, project_targets = await _resolve_delete_targets(
        session, plan, outputs,
    )
    rebuild_api, rebuild_project = _rebuild_maps(
        plan, completed, api_targets, project_targets, outputs,
    )
    if _rewrite_pending_refs_to_rebuild(
        plan, completed, outputs, rebuild_api, rebuild_project,
    ):
        # 重写改变了计划形状（新增 depends_on）：必须重新过契约与 review，
        # 否则成环/非法引用会拖到 apply 或执行层才炸。
        try:
            plan = TaskPlan.model_validate(
                plan.model_dump(mode="json", by_alias=True)
            )
        except (ValidationError, ValueError, TypeError) as exc:
            raise WorkflowError("replan_invalid") from exc
        review = registry.review(
            plan, allowed_api_ids=allowed_api_ids, example_to_api=example_to_api,
            allowed_example_ids=allowed_example_ids,
            try_send_allowed_api_ids=try_send_allowed_api_ids,
        )
        if review.blocking_errors:
            raise WorkflowError("replan_invalid")
    dangling = _pending_refs_to_deleted_entities(
        plan, completed, api_targets, project_targets,
    )
    if dangling:
        raise WorkflowError("replan_invalid")
    transient = [
        AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            input_json=step.input, dependency_keys=step.depends_on,
            status="awaiting_approval",
        )
        for step in plan.steps if step.step_id not in completed
    ]
    ref_issues = preflight_step_refs(
        SimpleNamespace(plan_json=plan.model_dump(mode="json", by_alias=True)),
        transient, registry,
    )
    if ref_issues:
        raise WorkflowError("replan_invalid")
    db_issues = await _db_preflight(
        session, plan,
        outputs=outputs,
        user_id=user_id,
        # 只有「本计划删除后按同一业务身份重建」的实体才排除：单纯删除
        # 不能给同键 create 豁免（顺序不保证，旧行还在就会撞唯一键）。
        exclude_api_ids=set(rebuild_api),
        exclude_project_ids=set(rebuild_project),
    )
    if db_issues:
        raise WorkflowError("replan_invalid")

    reason = task.replan_feedback
    # P0-1：唯一的权限门禁在 proposal 读回 + TaskPlan.model_validate 之后；
    # 重写只补 depends_on / $ref，不改 tool 或 denied_actions，此处不重复判定。
    await apply_plan_preserving_completed(
        session, task, plan, reason=reason,
    )
    await session.commit()
    await session.refresh(task)
    return task


async def reject_replan(
    session: AsyncSession, *, task_id: int, user_id: int,
):
    """Discard the proposal and return to the untouched live plan.

        拒绝」；下一次驳回会覆盖它。
    """
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    require_action(task, "replan_reject")
    task.proposed_plan_json = None
    task.proposed_revision = None
    task.replan_target_key = None
    task.replan_error_json = None
    task.last_error_code = None
    steps = await task_steps(session, task_id=task.id)
    try:
        plan = TaskPlan.model_validate(task.plan_json)
    except (ValidationError, ValueError, TypeError):
        plan = None
    if plan is not None and plan.needs_input:
        task.status = "needs_clarification"
    elif any(step.status == "awaiting_approval" for step in steps):
        task.status = "awaiting_approval"
    else:
        task.status = "queued"
    # 放弃提案也是状态变更：推进 revision，旧答案/旧确认令牌不能落到
    # 恢复后的 live plan 上，前端也会据此清掉提案期间的澄清草稿。
    task.revision = (getattr(task, "revision", 1) or 1) + 1
    await session.commit()
    await session.refresh(task)
    return task
