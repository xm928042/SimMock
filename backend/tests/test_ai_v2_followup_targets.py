from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.v2.followup_targets import (
    build_followup_targets,
)


async def _user(session, tag: str) -> User:
    user = User(username=f"followup-{tag}-{uuid.uuid4().hex[:8]}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User, tag: str) -> Project:
    project = Project(code=f"followup-{tag}-{uuid.uuid4().hex[:8]}", name=tag, owner_id=owner.id)
    session.add(project)
    await session.flush()
    return project


async def _conversation(session, user: User) -> AIConversation:
    conversation = AIConversation(
        user_id=user.id, title="followup", scope="global", kind="assistant",
    )
    session.add(conversation)
    await session.flush()
    return conversation


async def _api(session, project: Project, path: str) -> Api:
    api = Api(project_id=project.id, method="GET", path=path, name=path)
    session.add(api)
    await session.flush()
    return api


async def _create_task(
    session, user: User, conversation: AIConversation, project: Project,
    output: dict, *, task_status: str = "completed", step_status: str = "completed",
    tool: str = "api.create",
) -> AIWorkflowTask:
    task = AIWorkflowTask(
        user_id=user.id, conversation_id=conversation.id, project_id=project.id,
        request_text="创建接口", goal="创建接口", summary="", status=task_status,
        plan_json={"plan_version": "2", "goal": "创建接口", "summary": "", "steps": []},
    )
    session.add(task)
    await session.flush()
    session.add(AIWorkflowStep(
        task_id=task.id, step_key=f"create-{uuid.uuid4().hex[:8]}",
        tool_name=tool, input_json={}, dependency_keys=[], status=step_status,
        output_json=output, idempotency_key=f"idem-{uuid.uuid4().hex}",
    ))
    await session.flush()
    return task


@pytest.mark.asyncio
async def test_unique_completed_api_create_is_the_only_usable_followup_target(session):
    user = await _user(session, "unique")
    project = await _project(session, user, "unique")
    conversation = await _conversation(session, user)
    api = await _api(session, project, "/created")
    await _create_task(session, user, conversation, project, {
        "id": api.id, "project_id": project.id,
    })

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id,
        project_id=project.id,
    )

    assert view.api_id == api.id
    assert view.truncated is False
    assert view.ambiguous is False
    assert view.payload()["target"] == {
        "id": api.id, "project_id": project.id, "method": "GET",
        "path": "/created", "name": "/created",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["id", "project_id"])
@pytest.mark.parametrize("value", [True, 0, -1, "as-string", "missing"])
async def test_followup_output_ids_require_strict_positive_integers(
    session, field, value,
):
    user = await _user(session, "strict")
    project = await _project(session, user, "strict")
    conversation = await _conversation(session, user)
    api = await _api(session, project, "/strict")
    output = {"id": api.id, "project_id": project.id}
    if value == "missing":
        del output[field]
    else:
        output[field] = str(output[field]) if value == "as-string" else value
    await _create_task(session, user, conversation, project, output)

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id,
        project_id=project.id,
    )

    assert view.api_id is None
    assert view.payload()["target"] is None


@pytest.mark.asyncio
async def test_followup_candidates_are_scoped_to_completed_task_step_and_request(session):
    user = await _user(session, "scope")
    other_user = await _user(session, "other-user")
    project = await _project(session, user, "scope")
    other_project = await _project(session, user, "other-project")
    conversation = await _conversation(session, user)
    other_conversation = await _conversation(session, user)
    own_api = await _api(session, project, "/own")
    foreign_api = await _api(session, project, "/foreign-fact")

    await _create_task(session, user, conversation, project, {
        "id": own_api.id, "project_id": project.id,
    })
    # 每个反例都携带另一个仍有效的同项目 API；任何单项 where 丢失都将变成歧义。
    foreign = {"id": foreign_api.id, "project_id": project.id}
    for status in ("failed", "cancelled", "queued", "Completed"):
        await _create_task(session, user, conversation, project, foreign, task_status=status)
    for status in ("failed", "Completed"):
        await _create_task(session, user, conversation, project, foreign, step_status=status)
    await _create_task(session, user, conversation, project, foreign, tool="API.create")
    await _create_task(session, user, conversation, other_project, foreign)
    await _create_task(session, other_user, conversation, project, foreign)
    await _create_task(session, user, other_conversation, project, foreign)
    await _create_task(session, user, conversation, project, foreign, tool="api.update")

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id,
        project_id=project.id,
    )

    assert view.api_id == own_api.id
    assert view.ambiguous is False


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["deleted", "moved", "wrong_output_project"])
async def test_followup_requires_current_api_in_same_project(session, change):
    user = await _user(session, "live")
    project = await _project(session, user, "live")
    other = await _project(session, user, "other")
    conversation = await _conversation(session, user)
    api = await _api(session, project, "/live")
    await _create_task(session, user, conversation, project, {
        "id": api.id,
        "project_id": other.id if change == "wrong_output_project" else project.id,
    })
    if change == "deleted":
        await session.delete(api)
    elif change == "moved":
        api.project_id = other.id
    await session.flush()

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id, project_id=project.id,
    )
    assert view.api_id is None
    assert view.payload()["target"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", ["ownership", "admin"])
async def test_followup_rechecks_write_permission_despite_cached_orm_objects(session, revoked):
    owner = await _user(session, "cache-owner")
    other = await _user(session, "cache-other")
    user = owner if revoked == "ownership" else other
    if revoked == "admin":
        user.is_admin = True
    project = await _project(session, owner, "cache")
    conversation = await _conversation(session, user)
    api = await _api(session, project, "/cache")
    await _create_task(session, user, conversation, project, {
        "id": api.id, "project_id": project.id,
    })
    ids = {"conversation_id": conversation.id, "user_id": user.id, "project_id": project.id}
    assert (await build_followup_targets(session, **ids)).api_id == api.id

    # Core 更新只改数据库，保留上次加载的 ORM 对象，模拟请求内旧身份。
    if revoked == "ownership":
        await session.execute(update(Project.__table__).where(Project.id == project.id)
                              .values(owner_id=other.id))
        assert project.owner_id == user.id
    else:
        await session.execute(update(User.__table__).where(User.id == user.id)
                              .values(is_admin=False))
        assert user.is_admin is True

    assert (await build_followup_targets(session, **ids)).api_id is None


@pytest.mark.asyncio
async def test_multiple_followup_targets_are_not_offered_for_model_selection(session):
    user = await _user(session, "ambiguous")
    project = await _project(session, user, "ambiguous")
    conversation = await _conversation(session, user)
    first = await _api(session, project, "/first")
    second = await _api(session, project, "/second")
    await _create_task(session, user, conversation, project, {
        "id": first.id, "project_id": project.id,
    })
    await _create_task(session, user, conversation, project, {
        "id": second.id, "project_id": project.id,
    })

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id,
        project_id=project.id,
    )

    assert view.api_id is None
    assert view.ambiguous is True
    assert view.payload()["target"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("older_distinct_api", [False, True])
async def test_repeated_outputs_do_not_consume_the_distinct_candidate_limit(
    session, older_distinct_api,
):
    user = await _user(session, "duplicates")
    project = await _project(session, user, "duplicates")
    conversation = await _conversation(session, user)
    api = await _api(session, project, "/repeated")
    if older_distinct_api:
        older = await _api(session, project, "/earlier")
        await _create_task(session, user, conversation, project, {
            "id": older.id, "project_id": project.id,
        })
    # 超过原 50 行窗口，但仍在新的原始扫描上限内。
    for _ in range(51):
        await _create_task(session, user, conversation, project, {
            "id": api.id, "project_id": project.id,
        })

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id, project_id=project.id,
    )
    assert view.truncated is False
    assert view.ambiguous is older_distinct_api
    assert view.candidates_total == (2 if older_distinct_api else 1)
    assert view.api_id == (None if older_distinct_api else api.id)


@pytest.mark.asyncio
async def test_no_project_anchor_and_truncated_candidate_query_fail_closed(session, monkeypatch):
    from app.services.ai_assistant.v2 import followup_targets

    user = await _user(session, "truncated")
    project = await _project(session, user, "truncated")
    conversation = await _conversation(session, user)
    api = await _api(session, project, "/truncated")
    output = {"id": api.id, "project_id": project.id}
    monkeypatch.setattr(followup_targets, "MAX_FOLLOWUP_SCAN_ROWS", 2)
    for _ in range(2):
        await _create_task(session, user, conversation, project, output)

    unanchored = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id, project_id=None,
    )
    exact = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id, project_id=project.id,
    )
    assert exact.api_id == api.id
    assert exact.truncated is False

    await _create_task(session, user, conversation, project, output)
    truncated = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=user.id,
        project_id=project.id,
    )

    assert unanchored.api_id is None
    assert truncated.truncated is True
    assert truncated.api_id is None
    assert truncated.payload()["target"] is None


@pytest.mark.asyncio
async def test_distinct_limit_counts_only_live_candidates(session, monkeypatch):
    from app.services.ai_assistant.v2 import followup_targets

    monkeypatch.setattr(followup_targets, "MAX_FOLLOWUP_CANDIDATES", 2)
    user = await _user(session, "distinct")
    project = await _project(session, user, "distinct")
    conversation = await _conversation(session, user)
    apis = [await _api(session, project, f"/distinct/{n}") for n in range(3)]
    for api in apis:
        await _create_task(session, user, conversation, project, {
            "id": api.id, "project_id": project.id,
        })
    await session.delete(apis[-1])
    await session.flush()

    scope = {"conversation_id": conversation.id, "user_id": user.id, "project_id": project.id}
    exact = await build_followup_targets(session, **scope)
    assert exact.ambiguous and not exact.truncated
    assert exact.candidates_total == 2

    new_api = await _api(session, project, "/new-distinct")
    await _create_task(session, user, conversation, project, {
        "id": new_api.id, "project_id": project.id,
    })
    overflow = await build_followup_targets(session, **scope)
    assert overflow.truncated and overflow.api_id is None
    assert overflow.payload()["target"] is None


@pytest.mark.asyncio
async def test_viewer_cannot_receive_followup_target(session):
    owner = await _user(session, "viewer-owner")
    viewer = await _user(session, "viewer")
    project = await _project(session, owner, "viewer")
    session.add(ProjectMember(project_id=project.id, user_id=viewer.id, role="viewer"))
    conversation = await _conversation(session, viewer)
    api = await _api(session, project, "/read-only")
    await _create_task(session, viewer, conversation, project, {
        "id": api.id, "project_id": project.id,
    })

    view = await build_followup_targets(
        session, conversation_id=conversation.id, user_id=viewer.id,
        project_id=project.id,
    )

    assert view.api_id is None
    assert view.payload()["target"] is None
