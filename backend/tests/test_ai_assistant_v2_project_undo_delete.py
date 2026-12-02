"""V2 项目撤销删除工具：project.undo_delete（B6-02 域 7）。

裁决与契约：
- 只撤销 **AI 发起**的项目删除（删除审计快照带 ``ai_assistant_delete``
  标记）；人工删除走产品审计页还原面，不扩大 AI 工具的还原范围。
- 身份/归属：原项目 owner 或全局管理员（项目行已不存在，无法做成员校验）。
- 恢复范围只是项目骨架：目录 / 接口 / 模板 / 成员；级联删掉的数据源、
  令牌、评论、AI 会话不回来——结果用 ``restored_skeleton_only`` 明示。
- 产品 /audit/{id}/restore 对同一份留痕快照仍必须拒绝：allow_blocked 只
  在 V2 撤销入口按精确标记值放行。
"""
from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.main import app
from app.models.ai_conversation import AIConversation
from app.models.audit_log import AuditLog
from app.models.api import Api
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assistant.v2.catalog import CATALOG
from app.services.ai_assistant.v2.tools import (
    ProjectUndoDeleteInput, build_registry,
)
from app.services.ai_assistant.v2.workflow import WorkflowError
from app.services.audit_writer import write_audit
from app.services.confirm_token import bind_versions as bind_token_versions
from app.services.confirm_token import issue as issue_token
from app.services.recycle import RESTORE_BLOCKED_KEY, dump_project_full
from app.services.ai_assistant.write_actions import (
    build_delete_payload, confirm_and_delete_targets,
    delete_impact_snapshot, delete_payload_digest, delete_target_versions,
)


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, tag: str, *, admin: bool = False) -> User:
    user = User(
        username=f"pu-{tag}-{uuid.uuid4().hex[:6]}",
        password_hash=hash_password("p"), is_admin=admin,
    )
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User) -> Project:
    project = Project(
        code=f"pu-{uuid.uuid4().hex[:8]}", name="撤销项目", owner_id=owner.id,
    )
    session.add(project)
    await session.flush()
    return project


async def _conversation(session, project: Project, user: User) -> AIConversation:
    conv = AIConversation(
        project_id=project.id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


async def _ai_delete_project(session, user: User, project: Project) -> AuditLog:
    """走 C7 真实删除链（与 V2 project.delete 同一个执行函数）。"""
    conv = await _conversation(session, project, user)
    versions = await delete_target_versions(
        session, target_type="project", target_ids=[project.id],
    )
    payload = build_delete_payload(
        target_type="project", target_ids=[project.id],
        project_id=project.id, names=[project.name],
        target_versions=versions,
    )
    snapshot = await delete_impact_snapshot(session, payload)
    token = issue_token(
        delete_payload_digest(payload, snapshot), None,
        {"project_id": project.id, "impact": payload["impact_digest"],
         "versions": versions},
        True,
    )
    await bind_token_versions(session, token, versions)
    ok, err, _action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv.id,
        project_id=project.id, payload=payload, token=token,
    )
    assert ok is True, err
    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "project",
            AuditLog.action == "delete",
            AuditLog.resource_id == project.id,
        ).order_by(AuditLog.id.desc()).limit(1)
    )).scalars().first()
    assert audit is not None
    return audit


async def _undo(session, user: User, deleted_project_id: int, **kwargs):
    tool = build_registry(session, user).get("project.undo_delete")
    assert tool is not None and tool.executor is not None
    return await tool.executor(ProjectUndoDeleteInput(
        deleted_project_id=deleted_project_id, **kwargs,
    ))


# ---------------------------------------------------------------------------
# 注册面 / catalog
# ---------------------------------------------------------------------------


async def test_undo_delete_registered_for_replan_not_initial(session) -> None:
    user = await _user(session, "manifest")
    registry = build_registry(session, user)
    initial = {item["name"] for item in registry.model_manifest()}
    assert "project.undo_delete" not in initial
    replan = {
        item["name"] for item in
        registry.model_manifest(include_replan_only=True)
    }
    assert "project.undo_delete" in replan
    definition = registry.get("project.undo_delete")
    assert definition is not None
    assert definition.requires_impact is False
    assert definition.approval_mode == "per_action"

    spec = next(
        item for item in CATALOG
        if item.capability == "project" and item.action == "undo_delete"
    )
    assert spec.implementation_status == "implemented"
    assert spec.is_write is True


# ---------------------------------------------------------------------------
# 正向：AI 删除 → 撤销恢复骨架
# ---------------------------------------------------------------------------


async def test_undo_restores_project_skeleton_after_ai_delete(session) -> None:
    owner = await _user(session, "owner")
    project = await _project(session, owner)
    member = await _user(session, "member")
    session.add(ProjectMember(
        project_id=project.id, user_id=member.id, role="viewer",
    ))
    directory = Directory(project_id=project.id, parent_id=0, name="d1")
    session.add(directory)
    await session.flush()
    api = Api(
        project_id=project.id, directory_id=0, method="GET",
        path="/undo-a", name="A",
    )
    session.add(api)
    await session.flush()
    session.add(ApiExample(
        api_id=api.id, name="默认响应", status_code=200,
        response_format="json", response_body='{"ok": true}',
    ))
    await session.flush()
    original_id, original_code = project.id, project.code

    delete_audit = await _ai_delete_project(session, owner, project)
    assert await session.get(Project, original_id) is None
    assert delete_audit.snapshot_before[RESTORE_BLOCKED_KEY] == (
        "ai_assistant_delete"
    )

    result = await _undo(session, owner, original_id)

    assert result["id"] != original_id
    # 原 code 已随删除释放：恢复沿用原 code（只有被占用才加 -restored）。
    assert result["code"] == original_code
    assert result["name"] == "撤销项目"
    assert result["restored_from_audit_id"] == delete_audit.id
    assert result["source_project_id"] == original_id
    assert result["restored_skeleton_only"] is True

    restored = await session.get(Project, result["id"])
    assert restored is not None and restored.owner_id == owner.id
    dirs = (await session.execute(
        select(Directory).where(Directory.project_id == restored.id)
    )).scalars().all()
    assert [d.name for d in dirs] == ["d1"]
    apis = (await session.execute(
        select(Api).where(Api.project_id == restored.id)
    )).scalars().all()
    assert [a.path for a in apis] == ["/undo-a"]
    examples = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == apis[0].id)
    )).scalars().all()
    assert [e.name for e in examples] == ["默认响应"]
    members = (await session.execute(
        select(ProjectMember).where(ProjectMember.project_id == restored.id)
    )).scalars().all()
    assert [(m.user_id, m.role) for m in members] == [(member.id, "viewer")]

    # 撤销本身留痕：action=create（产品审计页不支持从 create 还原）。
    restore_audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "project",
            AuditLog.action == "create",
            AuditLog.resource_id == restored.id,
        )
    )).scalars().first()
    assert restore_audit is not None
    assert restore_audit.snapshot_after["restored_from_audit_id"] == (
        delete_audit.id
    )


async def test_admin_can_undo_another_users_ai_delete(session) -> None:
    owner = await _user(session, "owner2")
    project = await _project(session, owner)
    original_id = project.id
    await _ai_delete_project(session, owner, project)

    admin = await _user(session, "admin", admin=True)
    result = await _undo(session, admin, original_id)
    restored = await session.get(Project, result["id"])
    # 快照 owner 用户仍存在 → 恢复回原 owner，而不是接管给操作人。
    assert restored.owner_id == owner.id


async def test_demoted_admin_cannot_undo_with_stale_request_identity(session) -> None:
    """等待期间被降权的管理员不能凭请求期 is_admin 撤销。

    project.undo_delete 的 requires_project=False：authorize_step 没有项目
    锁可持、不会刷新身份。执行器拿到的 user 对象仍带着请求开始的
    is_admin=True，必须自己当前读后才能判权限（Round 6 P1-1）。
    """
    owner = await _user(session, "demote-owner")
    project = await _project(session, owner)
    original_id = project.id
    await _ai_delete_project(session, owner, project)
    admin = await _user(session, "demote-admin", admin=True)

    await session.execute(
        text("UPDATE simmock_users SET is_admin = 0 WHERE id = :uid"),
        {"uid": admin.id},
    )
    assert admin.is_admin is True, "测试前提：内存里仍是请求期快照"

    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, admin, original_id)
    assert excinfo.value.code == "project_write_forbidden"


async def test_undo_targets_the_requested_projects_delete_audit(session) -> None:
    """同一用户先后删 A、B：undo(A) 必须取 A 的审计，不是「最近一条删除」。

    钉住查询谓词 ``AuditLog.resource_id == source_id``；去掉它就会用 B 的
    最近删除审计恢复出一个 B 副本，而调用方要的是 A。
    """
    owner = await _user(session, "multi")
    project_a = await _project(session, owner)
    project_b = await _project(session, owner)
    audit_a = await _ai_delete_project(session, owner, project_a)
    audit_b = await _ai_delete_project(session, owner, project_b)
    assert audit_b.id > audit_a.id, "B 的删除审计更晚，才构成取错的条件"

    result = await _undo(session, owner, project_a.id)

    assert result["restored_from_audit_id"] == audit_a.id
    assert result["source_project_id"] == project_a.id
    restored = await session.get(Project, result["id"])
    assert restored.code == project_a.code
    assert restored.name == project_a.name


# ---------------------------------------------------------------------------
# 负向：来源 / 身份 / 快照
# ---------------------------------------------------------------------------


async def test_human_delete_audit_is_not_undoable_via_tool(session) -> None:
    owner = await _user(session, "human")
    project = await _project(session, owner)
    snapshot = await dump_project_full(session, project)
    await write_audit(
        session, project_id=None, user="ai:human", action="delete",
        resource_type="project", resource_id=project.id,
        resource_name=project.name, snapshot_before=snapshot,
        snapshot_after=None,
    )
    await session.delete(project)
    await session.flush()

    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, owner, project.id)
    assert excinfo.value.code == "undo_source_not_ai_delete"


async def test_undo_marker_audit_is_not_undoable(session) -> None:
    """撤销留痕（ai_undo_marker）快照没有项目结构，不能被当删除来源。"""
    owner = await _user(session, "marker")
    project = await _project(session, owner)
    snapshot = await dump_project_full(session, project)
    snapshot[RESTORE_BLOCKED_KEY] = "ai_undo_marker"
    await write_audit(
        session, project_id=None, user="ai:marker", action="delete",
        resource_type="project", resource_id=project.id,
        resource_name=project.name, snapshot_before=snapshot,
        snapshot_after=None,
    )
    await session.delete(project)
    await session.flush()

    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, owner, project.id)
    assert excinfo.value.code == "undo_source_not_ai_delete"


async def test_superset_marker_is_not_treated_as_ai_delete(session) -> None:
    """来源判据是精确值：``ai_assistant_delete_v2`` 不是可撤销标记。

    当前实现用 ``!=`` 精确比较；若改成 startswith/包含判断，这条必须红。
    """
    owner = await _user(session, "superset")
    project = await _project(session, owner)
    snapshot = await dump_project_full(session, project)
    snapshot[RESTORE_BLOCKED_KEY] = "ai_assistant_delete_v2"
    await write_audit(
        session, project_id=None, user="ai:superset", action="delete",
        resource_type="project", resource_id=project.id,
        resource_name=project.name, snapshot_before=snapshot,
        snapshot_after=None,
    )
    await session.delete(project)
    await session.flush()

    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, owner, project.id)
    assert excinfo.value.code == "undo_source_not_ai_delete"
    assert await session.get(Project, project.id) is None


async def test_missing_delete_audit_is_rejected(session) -> None:
    owner = await _user(session, "missing")
    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, owner, 999_999_999)
    assert excinfo.value.code == "undo_source_not_found"


async def test_non_owner_non_admin_is_rejected(session) -> None:
    owner = await _user(session, "owner3")
    project = await _project(session, owner)
    member = await _user(session, "member3")
    session.add(ProjectMember(
        project_id=project.id, user_id=member.id, role="admin",
    ))
    await session.flush()
    original_id = project.id
    await _ai_delete_project(session, owner, project)

    # 项目管理员角色也不放开：项目行已不存在，唯一有效判据是快照 owner。
    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, member, original_id)
    assert excinfo.value.code == "project_write_forbidden"
    assert await session.get(Project, original_id) is None


async def test_expected_name_mismatch_is_rejected(session) -> None:
    owner = await _user(session, "name")
    project = await _project(session, owner)
    original_id = project.id
    await _ai_delete_project(session, owner, project)

    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, owner, original_id, expected_name="另一个项目")
    assert excinfo.value.code == "undo_target_mismatch"
    assert await session.get(Project, original_id) is None


async def test_incomplete_snapshot_is_rejected(session) -> None:
    owner = await _user(session, "incomplete")
    project = await _project(session, owner)
    snapshot = await dump_project_full(session, project)
    snapshot.pop("code", None)
    snapshot[RESTORE_BLOCKED_KEY] = "ai_assistant_delete"
    await write_audit(
        session, project_id=None, user="ai:incomplete", action="delete",
        resource_type="project", resource_id=project.id,
        resource_name=project.name, snapshot_before=snapshot,
        snapshot_after=None,
    )
    await session.delete(project)
    await session.flush()

    with pytest.raises(WorkflowError) as excinfo:
        await _undo(session, owner, project.id)
    assert excinfo.value.code == "undo_snapshot_incomplete"


# ---------------------------------------------------------------------------
# blocked 标记判据本身（产品路由还有一道前置检查，端到端断言测不到这里）
# ---------------------------------------------------------------------------


def test_reject_blocked_allows_only_exact_marker() -> None:
    """allow 只认精确值：默认拒绝、错值拒绝、空快照放行。

    产品 /audit-logs restore 在路由层就拒了 AI 快照，端到端用例证伪不了
    本判据的默认分支——这里直接钉判据本身（纵深第二道）。
    """
    from app.errors import AppError
    from app.services.recycle import _reject_blocked

    snapshot = {RESTORE_BLOCKED_KEY: "ai_assistant_delete"}
    with pytest.raises(AppError):
        _reject_blocked(snapshot)
    _reject_blocked(snapshot, allow=("ai_assistant_delete",))
    with pytest.raises(AppError):
        _reject_blocked(snapshot, allow=("ai_undo_marker",))
    # 超串不算同一个标记：判据是精确值比较，不是前缀/包含关系。
    with pytest.raises(AppError):
        _reject_blocked(
            {RESTORE_BLOCKED_KEY: "ai_assistant_delete_v2"},
            allow=("ai_assistant_delete",),
        )
    _reject_blocked({})
    _reject_blocked({"code": "x"}, allow=("ai_assistant_delete",))


# ---------------------------------------------------------------------------
# 工作流接线：批准即授权（授权键 project_id=None）+ 通用执行分派
# ---------------------------------------------------------------------------


async def test_undo_executes_through_workflow_with_null_project_grant(
    session,
) -> None:
    """撤销是 create 能力：输入字段叫 deleted_project_id，授权键必须是 NULL。

    若输入字段叫 project_id，router 的 authorize_step 会拿被删项目 id 去查
    会话授权，与 C6 建项目落的 project_id=None 五元组失配——用户批准了也
    执行不了。本条同时钉住批准即授权与通用执行分派两条路径。
    """
    from app.models.ai_conversation import AIConversation
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.permissions import UserAIPermissions
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.workflow import (
        approve_step, create_task, execute_next_step, step_digest, task_steps,
    )

    owner = await _user(session, "workflow")
    project = await _project(session, owner)
    original_id = project.id
    await _ai_delete_project(session, owner, project)

    conv = AIConversation(
        project_id=None, user_id=owner.id, scope="global",
        kind="assistant", title="undo",
    )
    session.add(conv)
    await session.flush()
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "撤销项目删除",
        "summary": "恢复刚才删掉的项目",
        "steps": [{
            "step_id": "undo", "tool": "project.undo_delete",
            "title": "撤销删除", "input": {"deleted_project_id": original_id},
            "depends_on": [],
        }],
    })
    task = await create_task(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=None, plan=plan, request_text="恢复项目",
    )
    step = (await task_steps(session, task_id=task.id))[0]
    registry = build_registry(session, owner)
    await approve_step(
        session, task_id=task.id, step_key=step.step_key,
        user_id=owner.id, digest=step_digest(task, step), registry=registry,
    )
    assert await check_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    ) is True

    async def authorize_step(task_row, step_row, validated):
        definition = registry.get(step_row.tool_name)
        project_id = getattr(validated, "project_id", None)
        if definition.grant_mode != "per_action" and not await check_grant(
            session, user_id=owner.id,
            conversation_id=task_row.conversation_id,
            project_id=project_id, capability=definition.capability,
            action=definition.grant_action or "create",
        ):
            raise WorkflowError("capability_grant_required")

    task = await execute_next_step(
        session, task_id=task.id, user_id=owner.id,
        worker_id="test-worker-undo", registry=registry,
        authorize=authorize_step,
        permissions=UserAIPermissions(True, True, True, True),
    )
    assert task.status == "completed"
    step = (await task_steps(session, task_id=task.id))[0]
    assert step.status == "completed"
    assert step.output_json["source_project_id"] == original_id
    assert await session.get(Project, step.output_json["id"]) is not None


# ---------------------------------------------------------------------------
# 守卫：产品审计页仍拒绝 AI 删除快照（allow_blocked 不放宽产品路径）
# ---------------------------------------------------------------------------


async def test_product_audit_restore_still_rejects_ai_delete(session) -> None:
    owner = await _user(session, "product-owner")
    project = await _project(session, owner)
    delete_audit = await _ai_delete_project(session, owner, project)

    admin = await _user(session, "product-admin", admin=True)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        r = await c.post(
            f"/api/v1/audit-logs/{delete_audit.id}/restore",
            headers=_bearer(admin.username),
        )
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["message_key"] == "errors.audit.aiDeleteNotRestorable"
    assert await session.get(Project, project.id) is None
