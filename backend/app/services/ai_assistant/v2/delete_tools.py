"""V2 删除工具：只做「V2 输入 → C7 载荷」适配。

删除谓词、票据、执行前重读、级联与对账全部复用
``app.services.ai_assistant.write_actions`` 的 C7 链，不在这里另写一份。
本模块只负责三件事：

1. 把步骤 input（可能含 ``$ref``）解析成确定的目标 id；
2. 审批时生成可展示的影响范围并把摘要写进审批 digest；
3. 执行前重算影响，与审批时不一致就拒绝（零删除）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import assert_member_strict
from app.errors import AppError
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.audit_writer import write_audit
from app.services.resource_delete import (
    DeleteImpactChanged, delete_bank_operation, delete_directory_tree,
    delete_examples,
)
from app.services.step_references import StepReference
from app.services.ai_assistant.v2.body_text import restore_body
from app.services.ai_assistant.v2.contracts import StepOutputReference, StrictContract
from app.services.ai_assistant.v2.workflow import WorkflowError, _resolve_refs
from app.services.ai_assistant.write_actions import (
    TargetVersionConflict,
    build_delete_payload,
    confirm_and_delete_targets,
    delete_impact_binding,
    delete_impact_snapshot,
    delete_payload_digest,
    delete_target_versions,
    deletion_impact_preview,
    target_version_token,
)
from app.services.confirm_token import bind_versions as bind_token_versions
from app.services.confirm_token import issue as issue_token

#: 仅本文件实现影响快照的删除工具（``_prepare`` 与
#: ``_prepare_resource_delete`` 共用这一份，禁止各自手写分支清单）。
_V2_DELETE_TOOL_NAMES = frozenset({
    "directory.delete", "api_example.delete", "bank_operation.delete",
})

#: 走影响链的删除工具。注册表、router 与 workflow 都用这一个清单，
#: 避免「注册了 requires_impact 但执行入口不认识」的两份清单漂移。
#:
#: project/api 复用 V1 C7 链；directory/api_example/bank_operation 走本文件里的
#: V2 影响快照 + ``resource_delete`` 执行（不碰 V1 ``write_actions._DELETE_TYPES``，
#: 那条链在 workbench v2_only 后已无 V1 入口）。
IMPACT_TOOL_NAMES = _V2_DELETE_TOOL_NAMES | frozenset({
    "project.delete", "api.delete",
})

#: 仅本文件实现影响快照的删除类型（target_type → 服务执行分支）。
_V2_RESOURCE_DELETE_TYPES = frozenset({
    "directory", "example", "bank_operation",
})


class ProjectDeleteInput(StrictContract):
    project_id: int | StepOutputReference


class ApiDeleteInput(StrictContract):
    api_id: int | StepOutputReference


class DirectoryDeleteInput(StrictContract):
    directory_id: int | StepOutputReference


class ExampleDeleteInput(StrictContract):
    example_id: int | StepOutputReference


class BankOperationDeleteInput(StrictContract):
    op_id: int | StepOutputReference


_DELETE_INPUT_MODELS = {
    "project.delete": ProjectDeleteInput,
    "api.delete": ApiDeleteInput,
    "directory.delete": DirectoryDeleteInput,
    "api_example.delete": ExampleDeleteInput,
    "bank_operation.delete": BankOperationDeleteInput,
}


def _target_id(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise WorkflowError("delete_target_unresolved")
    return value


async def _resolve_input(
    session: AsyncSession, task: AIWorkflowTask, step: AIWorkflowStep,
    model: type[StrictContract],
) -> Any:
    rows = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().all()
    outputs = {
        row.step_key: row.output_json
        for row in rows if row.status == "completed"
    }
    raw = _resolve_refs(restore_body(step.input_json, step.body_text), outputs)
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise WorkflowError("invalid_delete_input") from exc


async def _member_project(
    session: AsyncSession, user: User, project_id: int,
) -> Project:
    """目录/示例删除的归属门：项目不存在或不可写一律 not_found（不泄露存在性）。"""
    project = await session.get(Project, project_id)
    if project is None:
        raise WorkflowError("delete_target_not_found")
    try:
        await assert_member_strict(session, project, user)
    except AppError as exc:
        raise WorkflowError("delete_target_not_found") from exc
    return project


def _resource_payload(
    *,
    target_type: str,
    target_ids: list[int],
    project_id: int,
    names: list[str],
    counts: dict[str, int],
    cascade_ids: dict[str, tuple[int, ...]],
    api_id: int | None = None,
) -> dict[str, Any]:
    """V2 目录/示例删除载荷：审批与执行比对的就是这份内容。"""
    payload: dict[str, Any] = {
        "target_type": target_type,
        "target_ids": list(target_ids),
        "project_id": project_id,
        "names": list(names),
        "impact": {
            "counts": dict(counts),
            "cascade_ids": {key: list(ids) for key, ids in cascade_ids.items()},
        },
    }
    if api_id is not None:
        payload["api_id"] = api_id
    return payload


def _resource_digest(payload: dict[str, Any]) -> str:
    blob = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _resource_preview(payload: dict[str, Any]) -> dict[str, Any]:
    """把载荷里的影响快照投影成与 C7 预览同形的 targets 列表。"""
    target = {
        "id": (payload["target_ids"] or [0])[0],
        "type": payload["target_type"],
        "name": (payload["names"] or [None])[0]
        or f"{payload['target_type']}:{(payload['target_ids'] or [0])[0]}",
    }
    target.update(payload["impact"]["counts"])
    return {"targets": [target]}


def _references_payload(
    references: tuple[StepReference, ...],
) -> list[dict[str, Any]]:
    """引用位置进 impact（审批可见、执行前比对）；**不是**要删除的行。

    与 ``step_references`` 的字段一一对应，``effective`` 是运行期口径
    （Api 级 pre_steps 非空时模板级引用当前不执行）。
    """
    return [
        {
            "op_id": ref.op_id,
            "api_id": ref.api_id,
            "example_id": ref.example_id,
            "phase": ref.phase,
            "effective": ref.effective,
            "name": ref.name,
        }
        for ref in references
    ]


def _sha256_json(value: Any) -> str:
    """内容指纹：只进摘要，不把敏感值 / 大正文带上审批卡。"""
    blob = json.dumps(
        value, sort_keys=True, ensure_ascii=False, default=str,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


async def _select_rows(
    session: AsyncSession, model: Any, ids: Any, *, lock: bool,
) -> list[Any]:
    ids = sorted({int(i) for i in (ids or ())})
    if not ids:
        return []
    stmt = select(model).where(model.id.in_(ids)).order_by(model.id.asc())
    # 审批与执行两次都从查询结果取值（populate_existing 覆盖 identity map
    # 里的旧对象）：否则「刚 flush 未刷新的内存值」与「DB 值」会在时间戳
    # 精度等处产生假漂移，把正常删除误判成影响变化。
    stmt = stmt.execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    return list((await session.execute(stmt)).scalars().all())


def _api_fact(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "token": target_version_token(row),
        # updated_at 由 onupdate 维护，但改名/移目录等路径未必都触发它；
        # 内容指纹把「接口本身怎么被编辑」也钉进摘要。
        "content": _sha256_json([
            row.method, row.path, row.match_type, row.priority,
            row.directory_id, row.name, row.description, row.sort_order,
            row.pre_steps, row.post_steps,
        ]),
    }


def _example_fact(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "token": target_version_token(row),
        # 版本计数器只在「保存新版本」路径递增；直接改写路径不一定。
        # 状态码/正文/匹配规则/前后置进内容指纹（P2-1 验收：改正文必须
        # 让摘要变）。
        # P3-1：展示/延迟/默认标记同样是被删内容的一部分，
        # 旧清单漏了它们 → 审批后改这些配置不会触发 delete_impact_changed。
        "content": _sha256_json([
            row.status_code, row.response_headers, row.response_body,
            row.response_format,
            row.match_headers, row.match_query, row.match_body,
            row.match_mode, row.match_path_params, row.pre_steps,
            row.response_delay, row.delay_strategy,
            row.delay_min, row.delay_max,
            row.is_default, row.is_recorded, row.asset_delivery,
            row.sort_order, row.upstream_refs,
        ]),
    }


def _operation_fact(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "token": target_version_token(row),
        "sql": _sha256_json(row.sql_text or ""),
        "config": _sha256_json([
            row.op_type, row.datasource_id, row.http_method, row.http_url,
            row.http_headers, row.http_body, row.http_body_format,
            row.http_raw_type, row.http_urlencoded, row.http_form_data,
            row.capture_rules, row.timeout_ms, row.max_rows, row.is_write,
            row.description, row.upstream_refs,
        ]),
    }


async def _impact_facts(
    session: AsyncSession, *, target_type: str,
    cascade_ids: dict[str, list[int]], lock: bool,
    api_id: int | None = None,
) -> dict[str, Any]:
    """审批摘要的「内容事实」段（P2-1）。

    ``cascade_ids`` 只覆盖「哪些行将被删」。审批之后对既有对象的**编辑**
    （示例正文/状态码、银行操作 SQL/配置、目录改名、接口改名/移动、变量值、
    评论正文）不改变 id 集合，旧摘要会放行一次「删掉用户没确认的内容」。
    这里把每一类将删除对象的内容事实绑定进摘要：

    - 目录树：根 + 全部级联目录的 (id, name, parent_id)；
    - 接口：版本 token + 内容指纹（含 method/path/前后置/所属目录）；
    - 示例：版本 token + 内容指纹（状态码/正文/匹配规则/前后置）；
    - 接口变量 / 评论：内容指纹（值/正文可能敏感，只进摘要不上面卡）；
    - 银行操作：版本 token + SQL / 配置指纹。

    历史版本与上游快照只保留 ``cascade_ids`` 的 id 集合：前者是不可变快照行，
    后者是运行期缓存（updated_at 随每次上游调用变化），把内容纳入会把
    「审批后恰好发生一次上游调用」误判成影响变化。

    ``lock=True``（执行路径）用锁定读取当前值：普通快照读看不见本事务快照
    建立之后提交的并发编辑，摘要会与审批值相同而放行。审批路径传 False ——
    预览不该锁住用户正在编辑的行。锁顺序与删除路径一致（目录 → 接口 →
    子表，各自按 id 升序）。
    """
    facts: dict[str, Any] = {}
    if target_type == "directory":
        rows = await _select_rows(
            session, Directory, cascade_ids.get("directories", ()), lock=lock)
        if rows:
            facts["directories"] = [
                {"id": r.id, "name": r.name, "parent_id": r.parent_id,
                 "sort_order": r.sort_order}
                for r in rows
            ]
        rows = await _select_rows(
            session, Api, cascade_ids.get("apis", ()), lock=lock)
        if rows:
            facts["apis"] = [_api_fact(r) for r in rows]
        rows = await _select_rows(
            session, ApiExample, cascade_ids.get("examples", ()), lock=lock)
        if rows:
            facts["examples"] = [_example_fact(r) for r in rows]
        rows = await _select_rows(
            session, BankVariable,
            cascade_ids.get("interface_variables", ()), lock=lock)
        if rows:
            facts["interface_variables"] = [
                {"id": r.id, "content": _sha256_json(
                    [r.name, r.value, r.scope, r.api_id, r.api_key])}
                for r in rows
            ]
        rows = await _select_rows(
            session, Comment, cascade_ids.get("comments", ()), lock=lock)
        if rows:
            facts["comments"] = [
                {"id": r.id, "content": _sha256_json(r.body)} for r in rows
            ]
    elif target_type == "example":
        if lock and api_id is not None:
            # 对齐 Api -> ApiExample -> 子表锁序，避免先锁 ApiExample 再进
            # delete_examples 锁 Api，与并发路径形成 1213 死锁环。
            await _select_rows(session, Api, [api_id], lock=True)
        rows = await _select_rows(
            session, ApiExample, cascade_ids.get("examples", ()), lock=lock)
        if rows:
            facts["examples"] = [_example_fact(r) for r in rows]
    elif target_type == "bank_operation":
        rows = await _select_rows(
            session, BankOperation,
            cascade_ids.get("bank_operations", ()), lock=lock)
        if rows:
            facts["bank_operations"] = [_operation_fact(r) for r in rows]
    return facts


async def _prepare_resource_delete(
    session: AsyncSession, *, user: User, tool_name: str, data: Any,
    lock_facts: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], str, dict[str, Any]]:
    """目录/示例/操作删除的 V2 影响准备：dry_run 与执行共用 resource_delete 采集。"""
    references: list[dict[str, Any]] | None = None
    if tool_name == "directory.delete":
        directory_id = _target_id(getattr(data, "directory_id", None))
        directory = await session.get(Directory, directory_id)
        if directory is None:
            raise WorkflowError("delete_target_not_found")
        await _member_project(session, user, directory.project_id)
        outcome = await delete_directory_tree(
            session, directory_id=directory.id,
            project_id=directory.project_id, dry_run=True,
        )
        if not outcome.root_ids:
            raise WorkflowError("delete_target_not_found")
        payload = _resource_payload(
            target_type="directory", target_ids=[directory.id],
            project_id=directory.project_id, names=list(outcome.names),
            counts=outcome.counts, cascade_ids=outcome.cascade_ids,
        )
    elif tool_name == "api_example.delete":
        example_id = _target_id(getattr(data, "example_id", None))
        example = await session.get(ApiExample, example_id)
        if example is None:
            raise WorkflowError("delete_target_not_found")
        api = await session.get(Api, example.api_id)
        if api is None:
            raise WorkflowError("delete_target_not_found")
        await _member_project(session, user, api.project_id)
        outcome = await delete_examples(
            session, api_id=api.id, project_id=api.project_id,
            example_ids=[example.id], dry_run=True,
        )
        if not outcome.root_ids:
            raise WorkflowError("delete_target_not_found")
        payload = _resource_payload(
            target_type="example", target_ids=[example.id],
            project_id=api.project_id, names=list(outcome.names),
            counts=outcome.counts, cascade_ids=outcome.cascade_ids,
            api_id=api.id,
        )
    elif tool_name == "bank_operation.delete":
        op_id = _target_id(getattr(data, "op_id", None))
        operation = await session.get(BankOperation, op_id)
        if operation is None:
            raise WorkflowError("delete_target_not_found")
        await _member_project(session, user, operation.project_id)
        outcome = await delete_bank_operation(
            session, op_id=operation.id, project_id=operation.project_id,
            dry_run=True,
        )
        if not outcome.root_ids:
            raise WorkflowError("delete_target_not_found")
        payload = _resource_payload(
            target_type="bank_operation", target_ids=[operation.id],
            project_id=operation.project_id, names=list(outcome.names),
            counts=outcome.counts, cascade_ids=outcome.cascade_ids,
        )
        # 三选一裁决：引用**报告**在 impact 里（不清理、不阻断）。它同时进
        # digest：审批后新增/移走引用 = 影响变了，必须重新确认。
        references = _references_payload(outcome.references)
    else:  # pragma: no cover - 清单与分支同步由集合断言兜住
        raise WorkflowError("not_impact_tool")
    payload["impact"] = {
        "counts": dict(payload["impact"]["counts"]),
        "cascade_ids": dict(payload["impact"]["cascade_ids"]),
    }
    if references is not None:
        payload["impact"]["references"] = references
    # P2-1：内容事实进摘要（卡片形状不变——只有 digest 覆盖它）。执行路径
    # 用锁定读取当前值，审批路径用普通读（预览不锁用户正在编辑的行）。
    payload["impact"]["facts"] = await _impact_facts(
        session, target_type=payload["target_type"],
        cascade_ids=payload["impact"]["cascade_ids"],
        lock=lock_facts,
        api_id=payload.get("api_id"),
    )
    return (
        payload, payload["impact"], _resource_digest(payload),
        _resource_preview(payload),
    )


async def _prepare(
    session: AsyncSession, *, user: User, tool_name: str, data: Any,
    lock_facts: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], str, dict[str, Any]]:
    """解析目标 → 权限/归属 → C7 载荷 + 影响快照 + 摘要。"""
    if tool_name in _V2_DELETE_TOOL_NAMES:
        return await _prepare_resource_delete(
            session, user=user, tool_name=tool_name, data=data,
            lock_facts=lock_facts,
        )
    if tool_name == "project.delete":
        project_id = _target_id(getattr(data, "project_id", None))
        # 删项目会级联删 AI 会话，但 cascade 不清理 workflow task（spec 5.6）。
        # 仍被任何任务引用的项目一律拒绝，避免留下悬空任务行。
        referenced = await session.scalar(
            select(AIWorkflowTask.id).where(
                AIWorkflowTask.project_id == project_id,
            ).limit(1)
        )
        if referenced is not None:
            raise WorkflowError("delete_target_has_workflow_tasks")
        target_type = "project"
        payload_project_id = project_id
        target_ids = [project_id]
        try:
            preview = await deletion_impact_preview(
                session, user=user, project_id=project_id,
                target_type="project", target_ids=[project_id],
            )
        except (LookupError, AppError) as exc:
            # 不存在与「不是你的」同码：项目删除的归属语义不在错误里泄露。
            raise WorkflowError("delete_target_not_found") from exc
        names = [target["name"] for target in preview["targets"]]
    elif tool_name == "api.delete":
        api_id = _target_id(getattr(data, "api_id", None))
        api = await session.get(Api, api_id)
        if api is None:
            raise WorkflowError("delete_target_not_found")
        target_type = "api"
        payload_project_id = api.project_id
        target_ids = [api_id]
        try:
            preview = await deletion_impact_preview(
                session, user=user, project_id=api.project_id,
                target_type="api", target_ids=[api_id],
            )
        except (LookupError, AppError) as exc:
            raise WorkflowError("delete_target_not_found") from exc
        names = [target["name"] for target in preview["targets"]]
    else:
        raise WorkflowError("not_impact_tool")

    payload = build_delete_payload(
        target_type=target_type, target_ids=target_ids,
        project_id=payload_project_id, names=names,
        # 版本事实只由服务端读：审批与执行各读一次，
        # 审批值进 impact_digest，执行时比较漂移。
        target_versions=await delete_target_versions(
            session, target_type=target_type, target_ids=target_ids,
        ),
    )
    snapshot = await delete_impact_snapshot(session, payload)
    digest = delete_impact_binding(payload, snapshot)
    return payload, snapshot, digest, preview


def _summary(preview: dict[str, Any]) -> dict[str, int]:
    summary: dict[str, int] = {"target_count": len(preview["targets"])}
    for target in preview["targets"]:
        for key, value in target.items():
            if key in {"id", "type", "name"} or not isinstance(value, int):
                continue
            summary[key] = summary.get(key, 0) + value
    return summary


async def step_delete_impact(
    session: AsyncSession, *, task: AIWorkflowTask, step: AIWorkflowStep,
) -> dict[str, Any]:
    """审批卡展示的影响范围；``impact_digest`` 同时进入审批 digest。"""
    if step.tool_name not in IMPACT_TOOL_NAMES:
        raise WorkflowError("not_impact_tool")
    user = await session.get(User, task.user_id)
    if user is None:
        raise WorkflowError("task_not_found")
    model = _DELETE_INPUT_MODELS[step.tool_name]
    data = await _resolve_input(session, task, step, model)
    payload, snapshot, digest, preview = await _prepare(
        session, user=user, tool_name=step.tool_name, data=data,
    )
    return {
        "target_type": payload["target_type"],
        "target_ids": list(payload["target_ids"]),
        "names": list(payload["names"]),
        "impact_digest": digest,
        "summary": _summary(preview),
        # 删除域三选一裁决：引用位置随影响一起展示（仅 bank_operation 非空）。
        # project/api 走 C7 载荷（没有 V2 impact 块），snapshot 里也没有该键。
        "references": list(
            snapshot.get("references", []) if isinstance(snapshot, dict) else []
        ),
    }


async def _execute_resource_delete(
    session: AsyncSession, *, user: User, payload: dict[str, Any],
) -> dict[str, Any]:
    """目录/示例/操作：影响已比对通过后直接执行（dry_run 与执行同一段采集）。

    目录删除把审批载荷里的 ``impact.cascade_ids`` 作为锁内重算的比对基准
    （P1-3）：``_prepare`` 的 dry_run 采集与真正执行之间还有窗口，锁内集合
    一旦漂移就在这里零删除，要求重新确认。
    """
    try:
        if payload["target_type"] == "directory":
            outcome = await delete_directory_tree(
                session, directory_id=payload["target_ids"][0],
                project_id=payload["project_id"], dry_run=False,
                expected_cascade_ids=payload["impact"]["cascade_ids"],
            )
        elif payload["target_type"] == "bank_operation":
            outcome = await delete_bank_operation(
                session, op_id=payload["target_ids"][0],
                project_id=payload["project_id"], dry_run=False,
                expected_cascade_ids=payload["impact"]["cascade_ids"],
            )
        else:
            outcome = await delete_examples(
                session, api_id=payload["api_id"],
                project_id=payload["project_id"],
                example_ids=payload["target_ids"], dry_run=False,
                expected_cascade_ids=payload["impact"]["cascade_ids"],
            )
    except DeleteImpactChanged as exc:
        raise WorkflowError("delete_impact_changed") from exc
    if not outcome.applied:
        # 审批到执行之间目标已被删除/移走：零删除并要求重新确认。
        raise WorkflowError("delete_target_not_found")
    await write_audit(
        session, project_id=payload["project_id"], user=user,
        action="delete", resource_type=payload["target_type"],
        resource_id=None,
        resource_name=(payload["names"] or [None])[0]
        or f"{payload['target_type']}:{payload['target_ids'][0]}",
        snapshot_before=payload["impact"], snapshot_after=None,
    )
    return {
        "target_type": payload["target_type"],
        "target_ids": list(payload["target_ids"]),
        "deleted_ids": list(outcome.root_ids),
        "deleted": True,
    }


async def execute_delete_step(
    session: AsyncSession, *, task: AIWorkflowTask, user: User,
    step: AIWorkflowStep, input: Any,
) -> dict[str, Any]:
    """执行前重算影响 → 与审批摘要比对 → C7 票据 + 执行 + 对账。"""
    if step.tool_name not in IMPACT_TOOL_NAMES:
        raise WorkflowError("not_impact_tool")
    # 执行路径锁定读取内容事实（P2-1）：普通快照读会漏掉本请求开始后提交
    # 的并发编辑，摘要与审批值相同就会放行删除被改过的目标。
    payload, _snapshot, digest, _preview = await _prepare(
        session, user=user, tool_name=step.tool_name, data=input,
        lock_facts=True,
    )
    if step.impact_digest is None or not hmac.compare_digest(
        digest, step.impact_digest,
    ):
        if payload["target_type"] in _V2_RESOURCE_DELETE_TYPES:
            # 本文件的 64 字符摘要就是单一影响摘要，没有版本段可拆。
            raise WorkflowError("delete_impact_changed")
        # 64 字符绑定串的前 32 位是纯影响摘要：前段相同、后段不同 =
        # 审批后只有目标版本漂移。把这一情形单独报 typed
        # target_version_conflict（验收 62），其余仍是 delete_impact_changed。
        if (
            step.impact_digest is not None
            and len(step.impact_digest) == 64 and len(digest) == 64
            and hmac.compare_digest(digest[:32], step.impact_digest[:32])
        ):
            raise WorkflowError("target_version_conflict")
        raise WorkflowError("delete_impact_changed")
    if payload["target_type"] in _V2_RESOURCE_DELETE_TYPES:
        return await _execute_resource_delete(
            session, user=user, payload=payload,
        )
    # 票据摘要保持「载荷 + 影响快照」的旧口径（版本段在上下文里），
    # 否则 confirm 侧按同一函数重算会对不上。
    token = issue_token(
        delete_payload_digest(payload, _snapshot), None,
        {"project_id": payload["project_id"],
         "impact": payload["impact_digest"],
         "versions": list(payload.get("target_versions") or [])},
        True,
    )
    # 与路由签票同源：单请求内签发即用虽然不需要跨请求分类，但让
    # 「所有删除票都绑定版本」只有一条口径，避免两个入口漂移。
    await bind_token_versions(
        session, token, list(payload.get("target_versions") or []),
    )
    try:
        ok, _why, _action_id = await confirm_and_delete_targets(
            session, user=user, conversation_id=task.conversation_id,
            project_id=payload["project_id"], payload=payload, token=token,
        )
    except TargetVersionConflict as exc:
        # 构建载荷与 confirm 重读之间的竞态：同一机器码，零删除。
        raise WorkflowError("target_version_conflict") from exc
    if not ok:
        # 票据校验/重读/对账任一失败都意味着「确认的影响已不可用」，
        # 唯一正确动作是重新确认，不区分内部原因。
        raise WorkflowError("delete_impact_changed")
    return {
        "target_type": payload["target_type"],
        "target_ids": list(payload["target_ids"]),
        "deleted_ids": list(payload["target_ids"]),
        "deleted": True,
    }
