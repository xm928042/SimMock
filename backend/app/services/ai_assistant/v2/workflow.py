"""Durable V2 workflow lifecycle and guarded step execution."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_workflow import AIWorkflowTask, AIWorkflowStep
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolRegistry


LEASE_SECONDS = 90
MAX_ATTEMPTS = 3


class WorkflowError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _resolve_refs(value: Any, outputs: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if value.get("$ref") == "step_output":
            step_id = value.get("step_id")
            if step_id not in outputs:
                raise WorkflowError("dependency_output_missing")
            current = outputs[step_id]
            for segment in value.get("path", "").lstrip("/").split("/"):
                if isinstance(current, dict) and segment in current:
                    current = current[segment]
                elif isinstance(current, list) and segment.isdigit() and int(segment) < len(current):
                    current = current[int(segment)]
                else:
                    raise WorkflowError("dependency_output_path_missing")
            return current
        return {key: _resolve_refs(child, outputs) for key, child in value.items()}
    if isinstance(value, list):
        return [_resolve_refs(child, outputs) for child in value]
    return value


async def create_task(
    session: AsyncSession, *, user_id: int, conversation_id: int | None,
    project_id: int | None, plan: TaskPlan, request_text: str,
    context: dict[str, Any] | None = None,
) -> AIWorkflowTask:
    payload = plan.model_dump(mode="json", by_alias=True)
    task = AIWorkflowTask(
        user_id=user_id, conversation_id=conversation_id, project_id=project_id,
        request_text=request_text, context_json=context or {},
        goal=plan.goal, summary=plan.summary, plan_json=payload,
        status="needs_clarification" if plan.needs_input else "awaiting_approval",
    )
    session.add(task)
    await session.flush()
    for step in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            input_json=step.input,
            dependency_keys=step.depends_on,
            status="awaiting_approval",
            idempotency_key=hashlib.sha256(
                f"ai-v2:{user_id}:{task.id}:{step.step_id}".encode()
            ).hexdigest(),
        ))
    await session.commit()
    await session.refresh(task)
    return task


async def replace_plan(
    session: AsyncSession, *, task_id: int, user_id: int, plan: TaskPlan,
) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.status in {"running", "cancelling", "completed", "cancelled"}:
        raise WorkflowError("plan_not_editable")
    existing = await task_steps(session, task_id=task.id)
    if any(step.status == "running" for step in existing):
        raise WorkflowError("plan_has_running_step")
    if any(step.status == "completed" for step in existing):
        raise WorkflowError("plan_has_completed_steps")
    payload = plan.model_dump(mode="json", by_alias=True)
    await session.execute(delete(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id))
    task.plan_json = payload
    task.goal = plan.goal
    task.summary = plan.summary
    task.plan_version += 1
    task.status = "needs_clarification" if plan.needs_input else "awaiting_approval"
    task.pause_requested = 0
    task.cancel_requested = 0
    await session.flush()
    for step in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            input_json=step.input, dependency_keys=step.depends_on,
            status="awaiting_approval",
            idempotency_key=hashlib.sha256(
                f"ai-v2:{user_id}:{task.id}:{task.plan_version}:{step.step_id}".encode()
            ).hexdigest(),
        ))
    await session.commit()
    await session.refresh(task)
    return task


async def owned_task(session: AsyncSession, *, task_id: int, user_id: int,
                     lock: bool = False) -> AIWorkflowTask:
    query = select(AIWorkflowTask).where(
        AIWorkflowTask.id == task_id, AIWorkflowTask.user_id == user_id
    )
    if lock:
        query = query.with_for_update()
    task = (await session.execute(query)).scalar_one_or_none()
    if task is None:
        raise WorkflowError("task_not_found")
    return task


async def list_tasks(session: AsyncSession, *, user_id: int,
                     conversation_id: int | None = None,
                     limit: int = 50) -> list[AIWorkflowTask]:
    query = select(AIWorkflowTask).where(AIWorkflowTask.user_id == user_id)
    if conversation_id is not None:
        query = query.where(AIWorkflowTask.conversation_id == conversation_id)
    result = await session.execute(
        query.order_by(AIWorkflowTask.updated_at.desc()).limit(max(1, min(limit, 100)))
    )
    return list(result.scalars().all())


async def task_steps(session: AsyncSession, *, task_id: int) -> list[AIWorkflowStep]:
    result = await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task_id)
        .order_by(AIWorkflowStep.id)
    )
    return list(result.scalars().all())


async def request_cancel(session: AsyncSession, *, task_id: int,
                         user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.status in {"completed", "cancelled"}:
        raise WorkflowError("task_not_cancellable")
    task.cancel_requested = 1
    steps = await task_steps(session, task_id=task.id)
    running = False
    for step in steps:
        if step.status == "running":
            running = True
        elif step.status in {"pending", "awaiting_approval", "failed", "blocked"}:
            step.status = "cancelled"
            step.finished_at = _utcnow()
    task.status = "cancelling" if running else "cancelled"
    if not running:
        task.completed_at = _utcnow()
    await session.commit()
    await session.refresh(task)
    return task


async def approve_step(session: AsyncSession, *, task_id: int, step_key: str,
                       user_id: int, digest: str) -> AIWorkflowStep:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.cancel_requested:
        raise WorkflowError("task_cancelled")
    if TaskPlan.model_validate(task.plan_json).needs_input:
        raise WorkflowError("task_needs_clarification")
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update()
    )).scalar_one_or_none()
    if step is None:
        raise WorkflowError("step_not_found")
    if step.status not in {"awaiting_approval", "pending"}:
        raise WorkflowError("step_not_approvable")
    expected = _digest({
        "task_id": task.id, "step": step.step_key, "tool": step.tool_name,
        "input": step.input_json, "schema_version": step.schema_version,
    })
    if not hmac.compare_digest(expected, digest):
        raise WorkflowError("approval_digest_mismatch")
    step.approval_digest = expected
    step.approved_at = _utcnow()
    step.status = "pending"
    task.status = "queued"
    await session.commit()
    await session.refresh(step)
    return step



async def pause_task(session: AsyncSession, *, task_id: int,
                     user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.status in {"completed", "cancelled", "failed"}:
        raise WorkflowError("task_not_pausable")
    task.pause_requested = 1
    task.status = "paused"
    await session.commit()
    await session.refresh(task)
    return task


async def resume_task(session: AsyncSession, *, task_id: int,
                      user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.status != "paused":
        raise WorkflowError("task_not_paused")
    task.pause_requested = 0
    steps = await task_steps(session, task_id=task.id)
    task.status = "awaiting_approval" if any(
        step.status == "awaiting_approval" for step in steps
    ) else "queued"
    await session.commit()
    await session.refresh(task)
    return task


async def retry_failed_step(session: AsyncSession, *, task_id: int,
                            step_key: str, user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.cancel_requested or task.status in {"completed", "cancelled", "cancelling"}:
        raise WorkflowError("task_not_retryable")
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update()
    )).scalar_one_or_none()
    if step is None:
        raise WorkflowError("step_not_found")
    if step.status != "failed" or step.attempts >= MAX_ATTEMPTS:
        raise WorkflowError("step_not_retryable")
    step.status = "awaiting_approval"
    step.error_code = None
    step.approval_digest = None
    step.approved_at = None
    step.started_at = None
    step.finished_at = None
    task.status = "awaiting_approval"
    await session.commit()
    await session.refresh(task)
    return task

async def execute_next_step(
    session: AsyncSession, *, task_id: int, user_id: int, worker_id: str,
    registry: ToolRegistry,
    authorize: Callable[[AIWorkflowTask, AIWorkflowStep, Any], Awaitable[None]],
) -> AIWorkflowTask:
    """Execute one ready step. Authorization is rechecked immediately before call."""
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if task.status in {"completed", "cancelled", "failed"}:
        raise WorkflowError("task_not_runnable")
    if TaskPlan.model_validate(task.plan_json).needs_input:
        raise WorkflowError("task_needs_clarification")
    if task.pause_requested:
        task.status = "paused"
        await session.commit()
        return task
    if task.cancel_requested:
        for pending in (await task_steps(session, task_id=task.id)):
            if pending.status in {"pending", "awaiting_approval"}:
                pending.status = "cancelled"
        task.status = "cancelled"
        task.completed_at = _utcnow()
        await session.commit()
        return task

    steps = await task_steps(session, task_id=task.id)
    # A worker may disappear after claiming a step. Since all current V2 executors
    # perform their writes in this same DB transaction, an expired lease can be
    # safely reclaimed: an uncommitted tool write is rolled back with the worker.
    now = _utcnow()
    for stale in steps:
        if stale.status != "running":
            continue
        if stale.lease_expires_at is not None and stale.lease_expires_at > now:
            continue
        stale.lease_owner = None
        stale.lease_expires_at = None
        stale.error_code = "worker_lease_expired"
        if stale.attempts >= MAX_ATTEMPTS:
            stale.status = "failed"
            stale.finished_at = now
        else:
            stale.status = "pending"
    outputs = {step.step_key: step.output_json for step in steps
               if step.status == "completed"}
    plan = TaskPlan.model_validate(task.plan_json)
    definitions = {step.step_id: step for step in plan.steps}
    ready = None
    for step in steps:
        if step.status != "pending" or step.attempts >= MAX_ATTEMPTS:
            continue
        planned = definitions.get(step.step_key)
        if planned is None or any(dep not in outputs for dep in (step.dependency_keys or [])):
            continue
        definition = registry.get(step.tool_name)
        if definition is None or not definition.available:
            step.status = "blocked"
            step.error_code = "tool_unavailable"
            continue
        if definition.action != "read":
            expected = _digest({
                "task_id": task.id, "step": step.step_key, "tool": step.tool_name,
                "input": step.input_json, "schema_version": step.schema_version,
            })
            if not step.approved_at or not step.approval_digest or not hmac.compare_digest(
                expected, step.approval_digest
            ):
                step.status = "awaiting_approval"
                continue
        ready = (step, definition)
        break

    if ready is None:
        if any(s.status == "awaiting_approval" for s in steps):
            task.status = "awaiting_approval"
        elif any(s.status == "failed" for s in steps):
            task.status = "failed"
        elif all(s.status == "completed" for s in steps):
            task.status = "completed"
            task.completed_at = _utcnow()
        elif any(s.status == "running" for s in steps):
            task.status = "running"
        elif any(s.status in {"pending", "blocked"} for s in steps):
            task.status = "blocked"
        await session.commit()
        await session.refresh(task)
        return task

    step, definition = ready
    if step.lease_expires_at and step.lease_expires_at > _utcnow() and step.lease_owner != worker_id:
        raise WorkflowError("step_already_leased")
    step.status = "running"
    step.attempts += 1
    step.started_at = step.started_at or _utcnow()
    step.lease_owner = worker_id
    step.lease_expires_at = _utcnow() + timedelta(seconds=LEASE_SECONDS)
    task.status = "running"
    await session.commit()

    current_step_key = step.step_key
    try:
        validated = definition.input_model.model_validate(
            _resolve_refs(step.input_json, outputs)
        )
        await authorize(task, step, validated)
        result = await definition.executor(validated)
        if not isinstance(result, dict):
            raise WorkflowError("invalid_tool_result")
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except WorkflowError as exc:
        await session.rollback()
        task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
        step = (await session.execute(
            select(AIWorkflowStep).where(
                AIWorkflowStep.task_id == task.id,
                AIWorkflowStep.step_key == current_step_key,
            ).with_for_update()
        )).scalar_one()
        step.status = "failed"
        step.error_code = exc.code
        step.finished_at = _utcnow()
        step.lease_owner = None
        step.lease_expires_at = None
        await session.commit()
    except Exception:
        await session.rollback()
        task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
        step = (await session.execute(
            select(AIWorkflowStep).where(
                AIWorkflowStep.task_id == task.id,
                AIWorkflowStep.step_key == current_step_key,
            ).with_for_update()
        )).scalar_one()
        step.status = "failed"
        step.error_code = "tool_execution_failed"
        step.finished_at = _utcnow()
        step.lease_owner = None
        step.lease_expires_at = None
        await session.commit()
    else:
        step.output_json = result
        step.status = "completed"
        step.error_code = None
        step.finished_at = _utcnow()
        step.lease_owner = None
        step.lease_expires_at = None
        await session.commit()

    refreshed_steps = await task_steps(session, task_id=task.id)
    await session.refresh(task)
    if task.cancel_requested:
        for item in refreshed_steps:
            if item.status in {"pending", "awaiting_approval", "failed", "blocked"}:
                item.status = "cancelled"
                item.finished_at = _utcnow()
        task.status = "cancelled"
        task.completed_at = _utcnow()
    elif task.pause_requested:
        task.status = "paused"
    elif all(item.status == "completed" for item in refreshed_steps):
        task.status = "completed"
        task.completed_at = _utcnow()
    elif any(item.status == "awaiting_approval" for item in refreshed_steps):
        task.status = "awaiting_approval"
    elif any(item.status in {"failed", "blocked"} for item in refreshed_steps):
        task.status = "failed"
    else:
        task.status = "queued"
    await session.commit()
    await session.refresh(task)
    return task


def step_approval_digest(task: AIWorkflowTask, step: AIWorkflowStep) -> str:
    return _digest({
        "task_id": task.id, "step": step.step_key, "tool": step.tool_name,
        "input": step.input_json, "schema_version": step.schema_version,
    })
