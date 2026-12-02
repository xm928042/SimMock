"""Round 3 P1-1：项目行栅栏的端到端并发回归。

生产库零外键（``simmock_schema.sql``）：项目删除方采集完 Api id 之后，根级
接口（``directory_id=0``）仍可提交，删除完成后它就是永久孤儿。修复不靠
外键，而是让所有项目域写入先取 ``Project`` 行共享锁、删除方在任何采集/快照
之前取排他锁。

本文件对**阻塞本身**下断言（P2-2）：用 ``performance_schema.data_lock_waits``
确认请求确实停在删除事务的项目行锁上，而不是靠固定 sleep 猜。测试库有
外键，会自己挡住「向已锁父行插入子行」的路径、掩盖缺陷，所以这里把
app 的 ``get_session`` 覆盖为 ``SET FOREIGN_KEY_CHECKS=0`` 的会话，复刻
生产零外键形态。
"""

from __future__ import annotations

import asyncio
import hashlib

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db import get_session
from app.deps import require_member_strict, require_owner, require_project_admin
from app.errors import AppError, ErrorCode
from app.main import app
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.models.project_token import ProjectApiToken
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.reconcile import _actor_can_reconcile
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.write_actions import (
    build_delete_payload, confirm_and_delete_targets,
    delete_impact_snapshot, delete_payload_digest,
)
from app.services.confirm_token import issue as issue_token
from app.services.ai_assistant.v2.workflow import (
    approve_step, create_task, step_digest,
)
from app.services.project_locks import (
    lock_project_exclusive, lock_project_shared,
)
from tests.lock_wait import conn_id as _conn_id
from tests.lock_wait import wait_lock_wait


@pytest_asyncio.fixture
async def tx_maker():
    """真实事务会话工厂（非 AUTOCOMMIT）：锁要持有到显式 commit。"""
    engine = create_async_engine(get_settings().db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def poll_session():
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def zero_fk_app():
    """把 app 的请求会话换成零外键连接（复刻生产库形态）。"""
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _session():
        async with maker() as session:
            await session.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            yield session

    app.dependency_overrides[get_session] = _session
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_session, None)
        await engine.dispose()


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def _no_fk(session) -> None:
    await session.execute(text("SET FOREIGN_KEY_CHECKS=0"))


async def _seed_user_project(session, code: str) -> tuple[User, Project]:
    user = User(username=f"fence-{code}", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return user, project


async def _seed_api(session, project_id: int, path: str) -> Api:
    api = Api(project_id=project_id, directory_id=0, method="GET", path=path,
              match_type="exact", name="before")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _wait_blocked_on(poll, thread_id: int, *, timeout: float = 5.0) -> None:
    """等到 thread_id 成为某个锁等待的阻塞者；超时说明请求没走栅栏。"""
    await wait_lock_wait(poll, blocker_tid=thread_id, timeout=timeout)


async def _api_name(session, api_id: int) -> str | None:
    return (await session.execute(
        select(Api.name).where(Api.id == api_id)
    )).scalar_one_or_none()


def _plan(*steps: dict) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "项目栅栏", "summary": "项目栅栏",
        "steps": list(steps), "clarifications": [],
    })


def _step_def(step_id: str, tool: str, value: dict) -> dict:
    return {
        "step_id": step_id, "tool": tool, "title": step_id,
        "input": value, "depends_on": [],
    }


async def _seed_approved_api_update(session, user: User, project_id: int,
                                    api_id: int) -> AIWorkflowTask:
    await set_permissions(
        session, user.id,
        allow_create=True, allow_update=True,
        allow_delete=False, allow_datasource_query=False,
    )
    conversation = await create_global_conversation(
        session, user_id=user.id, title="项目栅栏",
    )
    task = await create_task(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=project_id,
        plan=_plan(_step_def(
            "s1", "api.update", {"api_id": api_id, "name": "fenced"},
        )),
        request_text="项目栅栏",
    )
    definition = build_registry(session, user).get("api.update")
    assert definition is not None
    if definition.capability and definition.grant_mode != "per_action":
        session.add(AICapabilityGrant(
            user_id=user.id, conversation_id=conversation.id,
            project_id=project_id,
            capability=definition.capability,
            action=definition.grant_action or "create",
        ))
        await session.commit()
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == "s1",
        ).execution_options(populate_existing=True)
    )).scalar_one()
    await approve_step(
        session, task_id=task.id, step_key="s1", user_id=user.id,
        digest=step_digest(task, step), input_patch=None, revision=None,
        registry=build_registry(session, user),
    )
    return task


# ---------------------------------------------------------------------------
# 1. 根级接口创建（require_member_strict 的 Project S）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_root_api_create_waits_for_project_delete(
    session, tx_maker, poll_session, zero_fk_app,
):
    user, project = await _seed_user_project(session, "fence-root")
    async with tx_maker() as deleter:
        await _no_fk(deleter)
        assert await lock_project_exclusive(deleter, project.id)
        tid = await _conn_id(deleter)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/projects/{project.id}/apis",
                headers=_bearer(user.username),
                json={"method": "POST", "path": "/fence-root",
                      "directory_id": 0},
            ))
            await _wait_blocked_on(poll_session, tid)
            assert not request.done()
            # 删除方持有 X 时提交根级接口：没有栅栏它会插进去并成为孤儿。
            await deleter.execute(delete(Project).where(Project.id == project.id))
            await deleter.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 404, response.text
    orphan = (await session.execute(
        select(func.count()).select_from(Api).where(Api.path == "/fence-root")
    )).scalar_one()
    assert orphan == 0


# ---------------------------------------------------------------------------
# 2. 资源 ID 写（assert_member_strict 的 Project S）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_update_waits_for_project_delete(
    session, tx_maker, poll_session, zero_fk_app,
):
    user, project = await _seed_user_project(session, "fence-api")
    api = await _seed_api(session, project.id, "/fence-api")
    async with tx_maker() as deleter:
        await _no_fk(deleter)
        assert await lock_project_exclusive(deleter, project.id)
        tid = await _conn_id(deleter)
        async with _client() as client:
            request = asyncio.create_task(client.put(
                f"/api/v1/apis/{api.id}",
                headers=_bearer(user.username),
                json={"name": "fenced"},
            ))
            await _wait_blocked_on(poll_session, tid)
            assert not request.done()
            await deleter.execute(delete(Project).where(Project.id == project.id))
            await deleter.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 404, response.text
    assert await _api_name(session, api.id) == "before"


# ---------------------------------------------------------------------------
# 3. V2 平台写工具（authorize 的 Project S；写工具不一定带 project_id）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_v2_api_update_step_waits_for_project_delete(
    session, tx_maker, poll_session, zero_fk_app,
):
    user, project = await _seed_user_project(session, "fence-v2")
    api = await _seed_api(session, project.id, "/fence-v2")
    task = await _seed_approved_api_update(session, user, project.id, api.id)
    async with tx_maker() as deleter:
        await _no_fk(deleter)
        assert await lock_project_exclusive(deleter, project.id)
        tid = await _conn_id(deleter)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/run",
                headers=_bearer(user.username),
            ))
            await _wait_blocked_on(poll_session, tid)
            assert not request.done()
            await deleter.execute(delete(Project).where(Project.id == project.id))
            await deleter.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["steps"][0]["error_code"] == "project_write_forbidden", body
    assert await _api_name(session, api.id) == "before"


# ---------------------------------------------------------------------------
# 4. 项目删除方的 X 必须早于子项采集（人工删除入口）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_project_delete_locks_before_collecting_child_rows(
    session, tx_maker, poll_session, zero_fk_app,
):
    user, project = await _seed_user_project(session, "fence-del")
    await _seed_api(session, project.id, "/fence-existing")
    async with tx_maker() as writer:
        await _no_fk(writer)
        # 模拟一个已抵达栅栏的写入方：持 Project S 的事务。
        assert await lock_project_shared(writer, project.id)
        tid = await _conn_id(writer)
        async with _client() as client:
            request = asyncio.create_task(client.delete(
                f"/api/v1/projects/{project.id}",
                headers=_bearer(user.username),
            ))
            # 删除方必须先取 Project X 再采集；没有栅栏它会先采集再卡在删行上。
            await _wait_blocked_on(poll_session, tid)
            assert not request.done()
            writer.add(Api(project_id=project.id, directory_id=0,
                           method="GET", path="/fence-late", match_type="exact"))
            await writer.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 204, response.text
    # 删除方在拿到 X 后采集：后提交的根级接口也必须一并删掉。
    left = (await session.execute(
        select(func.count()).select_from(Api).where(Api.path == "/fence-late")
    )).scalar_one()
    assert left == 0


# ---------------------------------------------------------------------------
# 5. 守卫必须先锁后查：撤销/转让在等待期间提交时，旧权限不得继续生效
# ---------------------------------------------------------------------------


class _Req:
    def __init__(self, method: str = "DELETE") -> None:
        self.method = method


async def _seed_member(
    session, code: str, *, role: str = "member",
) -> tuple[User, User, Project]:
    owner, project = await _seed_user_project(session, f"{code}-o")
    member = User(username=f"fence-{code}-m", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    session.add(ProjectMember(
        project_id=project.id, user_id=member.id, role=role,
    ))
    await session.commit()
    return owner, member, project


@pytest.mark.asyncio
async def test_member_revoked_while_waiting_for_shared_lock(
    session, tx_maker, poll_session,
):
    """成员在写入方等 S 期间被移除：锁后必须重新查成员，不能凭旧快照放行。"""
    _owner, member, project = await _seed_member(session, "revoke-member")
    async with tx_maker() as remover, tx_maker() as writer:
        assert await lock_project_exclusive(remover, project.id)
        await remover.execute(delete(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == member.id,
        ))
        remover_tid = await _conn_id(remover)
        proj = await writer.get(Project, project.id)
        usr = await writer.get(User, member.id)
        writer_tid = await _conn_id(writer)
        task = asyncio.create_task(require_member_strict(proj, usr, writer))
        await wait_lock_wait(
            poll_session, blocker_tid=remover_tid, waiter_tid=writer_tid)
        assert not task.done(), "守卫应先取 S 再查成员"
        await remover.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.code == ErrorCode.FORBIDDEN.value


@pytest.mark.asyncio
async def test_owner_transferred_while_waiting_for_exclusive_lock(
    session, tx_maker, poll_session,
):
    """转让在删除方等 X 期间提交：锁后必须按新 owner 拒绝原 owner。"""
    owner, member, project = await _seed_member(session, "transfer-owner")
    async with tx_maker() as transfer, tx_maker() as deleter:
        assert await lock_project_exclusive(transfer, project.id)
        await transfer.execute(
            update(Project).where(Project.id == project.id)
            .values(owner_id=member.id))
        transfer_tid = await _conn_id(transfer)
        proj = await deleter.get(Project, project.id)
        usr = await deleter.get(User, owner.id)
        deleter_tid = await _conn_id(deleter)
        task = asyncio.create_task(require_owner(_Req("DELETE"), proj, usr, deleter))
        await wait_lock_wait(
            poll_session, blocker_tid=transfer_tid, waiter_tid=deleter_tid)
        assert not task.done(), "守卫应先取 X 再判 owner"
        await transfer.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.code == ErrorCode.FORBIDDEN.value


@pytest.mark.asyncio
async def test_admin_role_revoked_while_waiting_for_exclusive_lock(
    session, tx_maker, poll_session,
):
    """管理员在成员管理请求等 X 期间被降级：锁后必须按新角色拒绝。"""
    _owner, admin, project = await _seed_member(
        session, "revoke-admin", role="admin")
    async with tx_maker() as demoter, tx_maker() as actor:
        assert await lock_project_exclusive(demoter, project.id)
        await demoter.execute(
            update(ProjectMember)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == admin.id,
            )
            .values(role="member"))
        demoter_tid = await _conn_id(demoter)
        proj = await actor.get(Project, project.id)
        usr = await actor.get(User, admin.id)
        actor_tid = await _conn_id(actor)
        task = asyncio.create_task(
            require_project_admin(_Req("POST"), proj, usr, actor))
        await wait_lock_wait(
            poll_session, blocker_tid=demoter_tid, waiter_tid=actor_tid)
        assert not task.done(), "守卫应先取 X 再判角色"
        await demoter.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.code == ErrorCode.FORBIDDEN.value


@pytest.mark.asyncio
async def test_v2_write_step_rechecks_member_after_waiting_for_lock(
    session, tx_maker, poll_session, zero_fk_app,
):
    """AI 写步骤也在锁后当前读鉴权：等 S 期间被移除的成员不得执行。"""
    _owner, member, project = await _seed_member(session, "race-v2")
    api = await _seed_api(session, project.id, "/race-v2")
    task = await _seed_approved_api_update(session, member, project.id, api.id)
    async with tx_maker() as remover:
        assert await lock_project_exclusive(remover, project.id)
        await remover.execute(delete(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == member.id,
        ))
        remover_tid = await _conn_id(remover)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/run",
                headers=_bearer(member.username),
            ))
            await wait_lock_wait(poll_session, blocker_tid=remover_tid)
            assert not request.done(), "写步骤应先取 S 再鉴权"
            await remover.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["steps"][0]["error_code"] == "project_write_forbidden", body
    assert await _api_name(session, api.id) == "before"


# ---------------------------------------------------------------------------
# 6. 导出审计与项目删除的「审计解绑」共用项目栅栏（Round 4 第二条线索）
# ---------------------------------------------------------------------------


async def _seed_read_token(session, project_id: int) -> str:
    raw = "smp_" + hashlib.sha256(b"fence-export").hexdigest()
    session.add(ProjectApiToken(
        project_id=project_id, name="export-read",
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        scopes="read",
    ))
    await session.commit()
    return raw


@pytest.mark.parametrize("method,path", [
    ("POST", "/export"),
    ("GET", "/openapi.json"),
])
@pytest.mark.asyncio
async def test_export_token_does_not_write_dangling_audit(
    session, tx_maker, poll_session, zero_fk_app, method, path,
):
    """读权限导出写审计前必须先取 Project S：删除方已解绑/删项目时
    导出应 404，而不是在解绑之后插回一条悬空 project_id 的审计。"""
    _owner, project = await _seed_user_project(session, f"race-export-{method.lower()}")
    raw = await _seed_read_token(session, project.id)
    async with tx_maker() as remover:
        await _no_fk(remover)
        assert await lock_project_exclusive(remover, project.id)
        # 复刻 cascade_delete_projects 的解绑 + 删项目（零外键形态）。
        await remover.execute(update(AuditLog).where(
            AuditLog.project_id == project.id).values(project_id=None))
        await remover.execute(delete(Project).where(Project.id == project.id))
        remover_tid = await _conn_id(remover)
        async with _client() as client:
            request = asyncio.create_task(client.request(
                method, f"/api/v1/projects/{project.id}{path}",
                headers={"Authorization": f"Bearer {raw}"},
            ))
            await wait_lock_wait(poll_session, blocker_tid=remover_tid)
            assert not request.done(), "导出应先取项目 S"
            await remover.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 404, response.text
    dangling = (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.project_id == project.id,
            AuditLog.action.in_(("export", "export_openapi")),
        )
    )).scalar_one()
    assert dangling == 0


# ---------------------------------------------------------------------------
# 7. 读/写入口的最终身份必须在 Project S 之后复核（Round 5 P0-1）
# ---------------------------------------------------------------------------


async def _seed_write_token(session, project_id: int) -> str:
    raw = "smp_" + hashlib.sha256(b"fence-write").hexdigest()
    session.add(ProjectApiToken(
        project_id=project_id, name="import-write",
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        scopes="read,write",
    ))
    await session.commit()
    return raw


@pytest.mark.parametrize("method,path", [
    ("POST", "/export"),
    ("GET", "/openapi.json"),
])
@pytest.mark.asyncio
async def test_read_token_revoked_while_waiting_for_project_lock(
    session, tx_maker, poll_session, zero_fk_app, method, path,
):
    """Token 在导出等 S 期间被吊销：锁后必须当前读复核，不能凭旧快照放行。"""
    _owner, project = await _seed_user_project(
        session, f"race-token-{method.lower()}")
    raw = await _seed_read_token(session, project.id)
    async with tx_maker() as revoker:
        assert await lock_project_exclusive(revoker, project.id)
        await revoker.execute(update(ProjectApiToken).where(
            ProjectApiToken.project_id == project.id).values(revoked=True))
        revoker_tid = await _conn_id(revoker)
        async with _client() as client:
            request = asyncio.create_task(client.request(
                method, f"/api/v1/projects/{project.id}{path}",
                headers={"Authorization": f"Bearer {raw}"},
            ))
            await wait_lock_wait(
                poll_session, blocker_tid=revoker_tid,
                object_name="simmock_projects", index_name="PRIMARY",
            )
            assert not request.done(), "导出应先取项目 S 再校验身份"
            await revoker.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 401, response.text
    audits = (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.project_id == project.id,
            AuditLog.action.in_(("export", "export_openapi")),
        )
    )).scalar_one()
    assert audits == 0


@pytest.mark.asyncio
async def test_reader_member_revoked_while_waiting_for_project_lock(
    session, tx_maker, poll_session, zero_fk_app,
):
    """JWT reader（viewer）在等 S 期间被移除：锁后当前读成员必须拒绝。"""
    _owner, member, project = await _seed_member(
        session, "race-reader", role="viewer")
    async with tx_maker() as remover:
        assert await lock_project_exclusive(remover, project.id)
        await remover.execute(delete(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == member.id,
        ))
        remover_tid = await _conn_id(remover)
        async with _client() as client:
            request = asyncio.create_task(client.get(
                f"/api/v1/projects/{project.id}/openapi.json",
                headers=_bearer(member.username),
            ))
            await wait_lock_wait(
                poll_session, blocker_tid=remover_tid,
                object_name="simmock_projects", index_name="PRIMARY",
            )
            assert not request.done(), "reader 应先取项目 S 再校验成员"
            await remover.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_write_token_revoked_while_waiting_for_project_lock_on_import(
    session, tx_maker, poll_session, zero_fk_app,
):
    """写 Token 在导入等 S 期间被吊销：锁后当前读必须拒绝且不落库。"""
    _owner, project = await _seed_user_project(session, "race-token-import")
    raw = await _seed_write_token(session, project.id)
    data = {
        "schema_version": 2,
        "project": {"code": project.code, "name": project.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/race-import",
            "match_type": "exact", "priority": 0, "name": "race",
            "description": None, "sort_order": 0, "examples": [],
        }],
    }
    async with tx_maker() as revoker:
        assert await lock_project_exclusive(revoker, project.id)
        await revoker.execute(update(ProjectApiToken).where(
            ProjectApiToken.project_id == project.id).values(revoked=True))
        revoker_tid = await _conn_id(revoker)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/projects/{project.id}/import",
                headers={"Authorization": f"Bearer {raw}"},
                json={"data": data},
            ))
            await wait_lock_wait(
                poll_session, blocker_tid=revoker_tid,
                object_name="simmock_projects", index_name="PRIMARY",
            )
            assert not request.done(), "导入应先取项目 S 再校验 Token"
            await revoker.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 401, response.text
    imported = (await session.execute(
        select(func.count()).select_from(Api).where(
            Api.project_id == project.id, Api.path == "/race-import")
    )).scalar_one()
    assert imported == 0


# ---------------------------------------------------------------------------
# 8. 全局管理员身份必须在 Project 锁之后当前读（Round 5 P0-2）
# ---------------------------------------------------------------------------


async def _seed_admin(session, code: str) -> User:
    admin = User(username=f"fence-{code}", password_hash=hash_password("p"),
                 is_admin=True)
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    return admin


@pytest.mark.asyncio
async def test_admin_demoted_while_waiting_for_owner_guard_lock(
    session, tx_maker, poll_session,
):
    """非 owner 管理员在等 X 期间被降权：锁后必须按新身份拒绝删除。"""
    owner, project = await _seed_user_project(session, "race-owner-admin")
    admin = await _seed_admin(session, "race-owner-admin-a")
    async with tx_maker() as demoter, tx_maker() as actor:
        assert await lock_project_exclusive(demoter, project.id)
        await demoter.execute(update(User).where(User.id == admin.id)
                              .values(is_admin=False))
        demoter_tid = await _conn_id(demoter)
        proj = await actor.get(Project, project.id)
        usr = await actor.get(User, admin.id)
        task = asyncio.create_task(require_owner(_Req("DELETE"), proj, usr, actor))
        await wait_lock_wait(
            poll_session, blocker_tid=demoter_tid,
            object_name="simmock_projects", index_name="PRIMARY")
        assert not task.done(), "守卫应先取 X 再判全局管理员身份"
        await demoter.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.code == ErrorCode.FORBIDDEN.value


@pytest.mark.asyncio
async def test_admin_demoted_while_waiting_for_project_admin_lock(
    session, tx_maker, poll_session,
):
    """非成员管理员在等 X 期间被降权：项目管理员守卫同样必须拒绝。"""
    owner, project = await _seed_user_project(session, "race-padmin")
    admin = await _seed_admin(session, "race-padmin-a")
    async with tx_maker() as demoter, tx_maker() as actor:
        assert await lock_project_exclusive(demoter, project.id)
        await demoter.execute(update(User).where(User.id == admin.id)
                              .values(is_admin=False))
        demoter_tid = await _conn_id(demoter)
        proj = await actor.get(Project, project.id)
        usr = await actor.get(User, admin.id)
        task = asyncio.create_task(
            require_project_admin(_Req("POST"), proj, usr, actor))
        await wait_lock_wait(
            poll_session, blocker_tid=demoter_tid,
            object_name="simmock_projects", index_name="PRIMARY")
        assert not task.done(), "守卫应先取 X 再判全局管理员身份"
        await demoter.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.code == ErrorCode.FORBIDDEN.value


@pytest.mark.asyncio
async def test_admin_demoted_before_project_delete_executor_lock(
    session, tx_maker, poll_session,
):
    """AI 删除执行器不能再用锁前缓存的 is_admin 省略 owner 条件。"""
    owner, project = await _seed_user_project(session, "race-exec-admin")
    api = await _seed_api(session, project.id, "/race-exec-admin")
    admin = await _seed_admin(session, "race-exec-admin-a")
    conv = AIConversation(
        project_id=project.id, user_id=owner.id, scope="global",
        kind="assistant", title="race-exec",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    payload = build_delete_payload(
        target_type="project", target_ids=[project.id], project_id=project.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": project.id, "impact": payload["impact_digest"]}, True,
    )
    async with tx_maker() as demoter, tx_maker() as actor:
        assert await lock_project_exclusive(demoter, project.id)
        await demoter.execute(update(User).where(User.id == admin.id)
                              .values(is_admin=False))
        demoter_tid = await _conn_id(demoter)
        usr = await actor.get(User, admin.id)
        task = asyncio.create_task(confirm_and_delete_targets(
            actor, user=usr, conversation_id=conv.id,
            project_id=project.id, payload=payload, token=token,
        ))
        await wait_lock_wait(
            poll_session, blocker_tid=demoter_tid,
            object_name="simmock_projects", index_name="PRIMARY")
        assert not task.done(), "执行器应先取 Project X 再复核身份"
        await demoter.commit()
        ok, _err, _action_id = await asyncio.wait_for(task, timeout=10)

    assert ok is False
    left = (await session.execute(
        select(func.count()).select_from(Project).where(Project.id == project.id)
    )).scalar_one()
    assert left == 1
    assert api.id is not None


@pytest.mark.asyncio
async def test_v2_admin_demoted_while_waiting_for_project_lock(
    session, tx_maker, poll_session, zero_fk_app,
):
    """V2 写步骤同样要在锁后刷新全局管理员身份（P0-2 第三面）。"""
    _owner, project = await _seed_user_project(session, "race-v2-admin")
    api = await _seed_api(session, project.id, "/race-v2-admin")
    admin = await _seed_admin(session, "race-v2-admin-a")
    task = await _seed_approved_api_update(session, admin, project.id, api.id)
    async with tx_maker() as demoter:
        assert await lock_project_exclusive(demoter, project.id)
        await demoter.execute(update(User).where(User.id == admin.id)
                              .values(is_admin=False))
        demoter_tid = await _conn_id(demoter)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/run",
                headers=_bearer(admin.username),
            ))
            await wait_lock_wait(
                poll_session, blocker_tid=demoter_tid,
                object_name="simmock_projects", index_name="PRIMARY")
            assert not request.done(), "写步骤应先取 S 再复核管理员身份"
            await demoter.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["steps"][0]["error_code"] == "project_write_forbidden", body
    assert await _api_name(session, api.id) == "before"


# ---------------------------------------------------------------------------
# 9. 委托对账/重试的项目角色授权必须与 effect 提交串行化（Round 5 P1-1）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delegate_member_revoked_while_waiting_for_project_lock(
    session, tx_maker, poll_session,
):
    """非创建者的项目成员代办对账：等 S 期间被移除后不得继续授权。"""
    owner, member, project = await _seed_member(
        session, "race-reconcile", role="member")
    api = await _seed_api(session, project.id, "/race-reconcile")
    task = await _seed_approved_api_update(session, owner, project.id, api.id)
    async with tx_maker() as remover, tx_maker() as actor_s:
        assert await lock_project_exclusive(remover, project.id)
        await remover.execute(delete(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == member.id,
        ))
        remover_tid = await _conn_id(remover)
        task_obj = await actor_s.get(AIWorkflowTask, task.id)
        actor_obj = await actor_s.get(User, member.id)
        probe = asyncio.create_task(
            _actor_can_reconcile(actor_s, task=task_obj, actor=actor_obj))
        await wait_lock_wait(
            poll_session, blocker_tid=remover_tid,
            object_name="simmock_projects", index_name="PRIMARY")
        assert not probe.done(), "项目角色授权应先取 Project S"
        await remover.commit()
        assert await asyncio.wait_for(probe, timeout=5) is False


# ---------------------------------------------------------------------------
# 10. 会话级授权签发也必须在 Project S 之后当前读身份（Round 5 P2-1）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_grant_rechecks_member_after_waiting_for_project_lock(
    session, tx_maker, poll_session, zero_fk_app,
):
    """成员在等 S 期间被移除：不得再签发会话级 AICapabilityGrant。"""
    _owner, member, project = await _seed_member(
        session, "race-grant", role="member")
    api = await _seed_api(session, project.id, "/race-grant")
    task = await _seed_approved_api_update(session, member, project.id, api.id)
    async with tx_maker() as remover:
        assert await lock_project_exclusive(remover, project.id)
        await remover.execute(delete(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == member.id,
        ))
        remover_tid = await _conn_id(remover)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/grant",
                headers=_bearer(member.username),
            ))
            await wait_lock_wait(
                poll_session, blocker_tid=remover_tid,
                object_name="simmock_projects", index_name="PRIMARY")
            assert not request.done(), "授权签发应先取项目 S"
            await remover.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_member_guard_blocks_on_project_lock_only(
    session, tx_maker, poll_session,
):
    """只持 Project X、不改成员行：守卫仍必须停在 Project 锁上（P2-3）。

    这条用例把等待对象钉在 ``simmock_projects.PRIMARY``：若被测代码没有
    Project S（只靠成员行锁等待），这里不会出现等待。
    """
    _owner, member, project = await _seed_member(
        session, "race-sync-only", role="member")
    async with tx_maker() as holder, tx_maker() as actor:
        assert await lock_project_exclusive(holder, project.id)
        holder_tid = await _conn_id(holder)
        proj = await actor.get(Project, project.id)
        usr = await actor.get(User, member.id)
        task = asyncio.create_task(require_member_strict(proj, usr, actor))
        await wait_lock_wait(
            poll_session, blocker_tid=holder_tid,
            object_name="simmock_projects", index_name="PRIMARY")
        assert not task.done(), "守卫应先取 Project S"
        await holder.commit()
        await asyncio.wait_for(task, timeout=5)


# ---------------------------------------------------------------------------
# 8. 导出内容必须在持 Project S 期间物化（Round 5 P2-2）
# ---------------------------------------------------------------------------


class _CommitThenDelete:
    """代理 session：真实 commit 返回后、控制权交回路由前插入删除方提交。

    旧实现「commit → 查内容」在这一刻之后读，必然看到已被删空的数据，
    稳定复现「200 + 空导出」窗口，而不靠 sleep 猜时序。
    """

    def __init__(self, session, delete_after) -> None:
        self._session = session
        self._delete_after = delete_after

    def __getattr__(self, name):
        return getattr(self._session, name)

    async def commit(self) -> None:
        await self._session.commit()
        await self._delete_after()


@pytest.mark.parametrize("route", ["export", "openapi"])
@pytest.mark.asyncio
async def test_export_snapshots_content_before_releasing_project_lock(
    session, tx_maker, route,
):
    """commit 释放 S 后立刻删除 API：导出仍须返回删除前的内容。

    旧实现先写审计 commit、再查 Api/example，删除方插进这个窗口就得到
    200 + 空导出；新实现把读取与序列化放在 commit 之前。
    """
    from app.routers.port import export_openapi, export_project

    owner, project = await _seed_user_project(session, f"race-p22-{route}")
    await _seed_api(session, project.id, "/race-p22")

    async def delete_api() -> None:
        async with tx_maker() as remover:
            await remover.execute(delete(Api).where(Api.project_id == project.id))
            await remover.commit()

    proxy = _CommitThenDelete(session, delete_api)
    auth = (project, owner, ("read",))
    if route == "export":
        payload = await export_project(auth, proxy)
        assert [a["path"] for a in payload["apis"]] == ["/race-p22"]
    else:
        response = await export_openapi(auth, proxy, download=True)
        # 带引号匹配 paths 的键，避免项目名 race-p22-openapi 的子串误命中。
        assert '"/race-p22"' in response.body.decode()

    remaining = (await session.execute(
        select(func.count()).select_from(Api).where(Api.project_id == project.id)
    )).scalar_one()
    assert remaining == 0, "删除方应已生效（证明读取发生在提交前）"


@pytest.mark.asyncio
async def test_demoted_admin_cannot_update_project_settings_on_import(
    session, tx_maker, poll_session, zero_fk_app,
):
    """降权管理员在导入等待 S 期间失去平台管理员身份：

    他仍是项目成员（导入本身应继续），但项目级 ``global_headers`` 属于
    「仅 owner / 项目管理员可改」的设置面，必须用锁后刷新的身份判定
    （Round 5 P0-2 的导入面）。
    """
    import json

    _owner, project = await _seed_user_project(session, "race-import-gh")
    admin = await _seed_admin(session, "import-gh")
    session.add(ProjectMember(project_id=project.id, user_id=admin.id,
                              role="member"))
    await session.commit()

    data = {
        "schema_version": 2,
        "project": {"code": project.code, "name": project.name},
        "global_headers": {"X-Should-Not-Land": "1"},
        "directories": [],
        "apis": [],
    }
    async with tx_maker() as demoter:
        assert await lock_project_exclusive(demoter, project.id)
        await demoter.execute(update(User).where(
            User.id == admin.id).values(is_admin=False))
        demoter_tid = await _conn_id(demoter)
        async with _client() as client:
            request = asyncio.create_task(client.post(
                f"/api/v1/projects/{project.id}/import",
                headers={"Authorization": f"Bearer {create_access_token(admin.username)}"},
                json={"data": data},
            ))
            await wait_lock_wait(
                poll_session, blocker_tid=demoter_tid,
                object_name="simmock_projects", index_name="PRIMARY",
            )
            assert not request.done(), "导入应先取项目 S"
            await demoter.commit()
            response = await asyncio.wait_for(request, timeout=10)

    assert response.status_code == 200, response.text
    await session.refresh(project)
    assert project.global_headers in (None, {}), (
        f"降权管理员不应改项目设置，实际 {project.global_headers!r}")
    assert any("全局响应头" in w for w in response.json()["warnings"]), (
        json.dumps(response.json()["warnings"], ensure_ascii=False))


# ---------------------------------------------------------------------------
# Round 6：收口入口自身的异常路径
# ---------------------------------------------------------------------------


async def test_refresh_actor_current_returns_none_for_deleted_user(session):
    from app.deps import refresh_actor_current

    user, _project = await _seed_user_project(session, "gone-user")
    await session.execute(
        text("DELETE FROM simmock_users WHERE id = :uid"), {"uid": user.id},
    )
    assert await refresh_actor_current(session, user) is None


async def test_lock_project_and_refresh_actor_raises_404_for_deleted_project(session):
    from app.deps import lock_project_and_refresh_actor

    user, project = await _seed_user_project(session, "gone-project")
    await session.execute(
        text("DELETE FROM simmock_projects WHERE id = :pid"),
        {"pid": project.id},
    )
    with pytest.raises(AppError) as excinfo:
        await lock_project_and_refresh_actor(session, project.id, user)
    assert excinfo.value.code == ErrorCode.NOT_FOUND.value
    assert excinfo.value.key == "errors.project.notFound"
