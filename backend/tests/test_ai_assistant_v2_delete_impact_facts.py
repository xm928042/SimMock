"""P2-1：删除审批摘要必须绑定「将删除对象的内容事实」。

缺陷形态：审批时只把 ``target_ids/counts/cascade_ids`` 算进摘要。审批之后
用户（或另一个会话）改了示例正文/状态码、银行操作 SQL/配置、子目录名——
id 集合没变，摘要不变，执行端照样放行，删掉的是**用户没确认过的内容**。

本文件钉住两件事：
- 内容变了 → ``delete_impact_changed`` 且零删除（每个删除域各一条）；
- 内容没变 → 正常删除（facts 不能制造假漂移）；
- 审批卡的公开形状不变（facts 只进 digest，不上面卡）。
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import update
from sqlalchemy.ext.asyncio import (
    async_sessionmaker, create_async_engine,
)

from app.config import get_settings

from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.delete_tools import (
    BankOperationDeleteInput,
    DirectoryDeleteInput,
    ExampleDeleteInput,
    _api_fact,
    _example_fact,
    execute_delete_step,
    step_delete_impact,
)
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    step_digest,
    task_steps,
)
from tests.lock_wait import conn_id, wait_lock_wait


async def _user(session, tag: str) -> User:
    user = User(username=f"facts-{tag}-{uuid.uuid4().hex[:6]}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User) -> Project:
    project = Project(
        code=f"facts-{uuid.uuid4().hex[:8]}", name="事实项目",
        owner_id=owner.id,
    )
    session.add(project)
    await session.flush()
    return project


async def _directory(
    session, project: Project, *, name: str = "d", parent_id: int = 0,
) -> Directory:
    row = Directory(project_id=project.id, parent_id=parent_id, name=name)
    session.add(row)
    await session.flush()
    return row


async def _api(session, project: Project, *, directory_id: int = 0) -> Api:
    row = Api(
        project_id=project.id, directory_id=directory_id,
        method="GET", path=f"/f-{uuid.uuid4().hex[:6]}", name="F",
    )
    session.add(row)
    await session.flush()
    return row


async def _example(session, api: Api) -> ApiExample:
    row = ApiExample(
        api_id=api.id, name="ex", status_code=200,
        response_format="json", response_body='{"ok": true}',
    )
    session.add(row)
    await session.flush()
    return row


async def _operation(session, project: Project) -> BankOperation:
    row = BankOperation(
        project_id=project.id, name="op", op_type="db_query",
        sql_text="SELECT 1",
    )
    session.add(row)
    await session.flush()
    return row


async def _variable(session, project: Project, api: Api) -> BankVariable:
    row = BankVariable(
        project_id=project.id, api_id=api.id, name="v",
        value="1", scope="interface", source="手动",
    )
    session.add(row)
    await session.flush()
    return row


async def _comment(session, project: Project, api: Api) -> Comment:
    row = Comment(project_id=project.id, api_id=api.id, body="原文")
    session.add(row)
    await session.flush()
    return row


def _delete_plan(tool: str, input: dict) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "删除目标",
        "summary": "删除一个目标",
        "steps": [{
            "step_id": "del", "tool": tool, "title": "删除",
            "input": input, "depends_on": [],
        }],
    })


async def _task_with_delete(
    session, user: User, *, tool: str, input: dict, project_id: int,
):
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=project_id,
        plan=_delete_plan(tool, input), request_text="删掉它",
    )
    steps = await task_steps(session, task_id=task.id)
    return task, steps[0]


async def _approve_delete(session, user: User, task, step):
    impact = await step_delete_impact(session, task=task, step=step)
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step, impact_digest=impact["impact_digest"]),
        registry=build_registry(session, user),
    )
    await session.refresh(step)
    return impact


async def _assert_drift(session, user, task, step, *, input) -> None:
    """审批后内容被改：执行必须报 delete_impact_changed。"""
    with pytest.raises(WorkflowError) as excinfo:
        await execute_delete_step(
            session, task=task, user=user, step=step, input=input,
        )
    assert excinfo.value.code == "delete_impact_changed"


# ---------------------------------------------------------------------------
# 审批卡形状：facts 只进 digest
# ---------------------------------------------------------------------------


async def test_impact_card_shape_unchanged_by_facts(session):
    """公开影响形状保持 target_type/target_ids/names/digest/summary/references。

    P2-1 明确要求「版本/名称集合只进 digest，不必全量上卡片」——内容事实
    若漏到这一步，前端摘要会被几十条 hash 撑爆。
    """
    user = await _user(session, "shape")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)
    await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    impact = await step_delete_impact(session, task=task, step=step)

    assert set(impact) == {
        "target_type", "target_ids", "names", "impact_digest",
        "summary", "references",
    }
    # 摘要本体必须覆盖到内容事实：任何事实段被删掉，摘要都会变。
    assert len(impact["impact_digest"]) == 64


# ---------------------------------------------------------------------------
# directory.delete：示例正文 / 子目录名 / 接口改名
# ---------------------------------------------------------------------------


async def test_directory_delete_rejects_example_body_edit_after_approval(
    session,
):
    """审批后改示例正文 → delete_impact_changed，目录树零删除。"""
    user = await _user(session, "ex-body")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    child = await _directory(session, project, name="child", parent_id=root.id)
    api = await _api(session, project, directory_id=child.id)
    example = await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    example.response_body = '{"changed": true}'
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=DirectoryDeleteInput(directory_id=root.id))
    for model, pk in ((Directory, root.id), (Directory, child.id),
                      (Api, api.id), (ApiExample, example.id)):
        assert await session.get(model, pk) is not None


async def test_directory_delete_rejects_subdirectory_rename_after_approval(
    session,
):
    """审批后改子目录名（id 集合不变）→ delete_impact_changed，零删除。"""
    user = await _user(session, "dir-rename")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    child = await _directory(session, project, name="child", parent_id=root.id)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    child.name = "renamed"
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(Directory, root.id) is not None
    assert await session.get(Directory, child.id) is not None


async def test_directory_delete_rejects_api_rename_after_approval(session):
    """审批后改接口名（version token 之外的内容）同样使摘要变化。"""
    user = await _user(session, "api-rename")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    api.name = "renamed-api"
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(Api, api.id) is not None


async def test_directory_delete_rejects_interface_variable_edit_after_approval(
    session,
):
    """审批后改变量值（id 集合不变）→ delete_impact_changed，变量零删除。

    Round 3 P2-3：``_impact_facts`` 的 ``interface_variables`` 分支此前没有
    独立行为用例，删掉该分支也不会红。
    """
    user = await _user(session, "var-edit")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)
    variable = await _variable(session, project, api)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    variable.value = "changed"
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(BankVariable, variable.id) is not None


async def test_directory_delete_rejects_comment_body_edit_after_approval(
    session,
):
    """审批后改评论正文 → delete_impact_changed，评论零删除（Round 3 P2-3）。"""
    user = await _user(session, "comment-edit")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)
    comment = await _comment(session, project, api)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    comment.body = "改过的正文"
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(Comment, comment.id) is not None


#: ``_api_fact`` 的 content 指纹逐字段抽查（Round 3 P2-3）：只留 name /
#: sort_order 两条旧用例时，删掉 method/path/前后置等字段仍会全绿。
_API_CONTENT_CASES = [
    ("method", "POST"),
    ("path", "/f-changed"),
    ("match_type", "regex"),
    ("priority", 9),
    ("description", "changed"),
    ("pre_steps", [{"op_id": 1}]),
    ("post_steps", [{"op_id": 2}]),
    # 移到另一目录：new_value 在用例内替换为新建目录 id
    ("directory_id", None),
]


@pytest.mark.parametrize("field,new_value", _API_CONTENT_CASES)
async def test_directory_delete_rejects_api_content_edit(
    session, field, new_value,
):
    """审批后编辑任一 API 字段（含移目录）→ delete_impact_changed。

    端到端只证明「拒绝」；content 指纹是否逐字段承重由
    ``test_api_fact_content_pins_each_field`` 直接钉住——method/path 同时
    进版本 token、name 另在 fact 顶层，端到端拒绝会被这些冗余守卫掩蔽。
    """
    user = await _user(session, f"api-{field}")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    if field == "directory_id":
        other = await _directory(
            session, project, name=f"other-{field}", parent_id=0)
        new_value = other.id
    setattr(api, field, new_value)
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(Api, api.id) is not None


_API_FINGERPRINT_FIELDS = [
    ("method", "GET", "POST"),
    ("path", "/a", "/b"),
    ("match_type", "exact", "regex"),
    ("priority", 0, 9),
    ("directory_id", 0, 1),
    ("name", "F", "renamed"),
    ("description", None, "changed"),
    ("sort_order", 0, 7),
    ("pre_steps", None, [{"op_id": 1}]),
    ("post_steps", None, [{"op_id": 2}]),
]


@pytest.mark.parametrize("field,base,changed", _API_FINGERPRINT_FIELDS)
def test_api_fact_content_pins_each_field(field, base, changed):
    """API content 指纹逐字段承重（Round 3 P2-3）。

    直接比对 ``_api_fact`` 的 content：删掉任一字段，本用例立刻红。走
    端到端做不到这一点——method/path 同时进版本 token、name 另在 fact
    顶层、移目录会改变级联 id 集合，移除 content 里的字段后仍有别的
    守卫拒绝，变异存活。
    """
    row = Api(project_id=1, directory_id=0, method="GET", path="/f", name="F")
    setattr(row, field, base)
    before = _api_fact(row)["content"]
    setattr(row, field, changed)
    assert _api_fact(row)["content"] != before


_EXAMPLE_FINGERPRINT_FIELDS = [
    ("status_code", 200, 201),
    ("response_headers", None, {"X-A": "1"}),
    ("response_body", '{"ok": true}', '{"race": true}'),
    ("response_format", "json", "xml"),
    ("match_headers", None, {"X-Match": "v"}),
    ("match_query", None, {"q": "1"}),
    ("match_body", None, {"a": 1}),
    ("match_mode", "all", "any"),
    ("match_path_params", None, {"id": "1"}),
    ("pre_steps", None, [{"op_id": 1}]),
    ("response_delay", 0, 1500),
    ("delay_strategy", "fixed", "random"),
    ("delay_min", 0, 100),
    ("delay_max", 0, 900),
    ("is_default", False, True),
    ("is_recorded", False, True),
    ("asset_delivery", "embedded", "url"),
    ("sort_order", 0, 7),
    ("upstream_refs", None, {"api_id": 1}),
]


@pytest.mark.parametrize("field,base,changed", _EXAMPLE_FINGERPRINT_FIELDS)
def test_example_fact_content_pins_each_field(field, base, changed):
    """示例 content 指纹逐字段承重（Round 3 P2-3 的变异保护）。"""
    row = ApiExample(api_id=1, name="ex")
    setattr(row, field, base)
    before = _example_fact(row)["content"]
    setattr(row, field, changed)
    assert _example_fact(row)["content"] != before


async def test_directory_delete_without_changes_still_succeeds(session):
    """内容不变 → facts 两次一致，正常删除（不制造假漂移）。"""
    user = await _user(session, "dir-ok")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    child = await _directory(session, project, name="child", parent_id=root.id)
    api = await _api(session, project, directory_id=child.id)
    example = await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=DirectoryDeleteInput(directory_id=root.id),
    )
    assert result["deleted"] is True
    for model, pk in ((Directory, root.id), (Directory, child.id),
                      (Api, api.id), (ApiExample, example.id)):
        assert await session.get(model, pk) is None


# ---------------------------------------------------------------------------
# api_example.delete / bank_operation.delete
# ---------------------------------------------------------------------------


async def test_example_delete_rejects_body_edit_after_approval(session):
    """审批后改目标示例正文 → delete_impact_changed，示例零删除。"""
    user = await _user(session, "ex-del")
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="api_example.delete",
        input={"example_id": example.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    example.status_code = 500
    await session.flush()

    await _assert_drift(
        session, user, task, step, input=ExampleDeleteInput(example_id=example.id))
    assert await session.get(ApiExample, example.id) is not None


async def test_example_delete_without_changes_still_succeeds(session):
    user = await _user(session, "ex-ok")
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="api_example.delete",
        input={"example_id": example.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=ExampleDeleteInput(example_id=example.id),
    )
    assert result["deleted"] is True
    assert await session.get(ApiExample, example.id) is None


async def test_bank_operation_delete_rejects_sql_edit_after_approval(session):
    """审批后改银行操作 SQL → delete_impact_changed，操作行零删除。"""
    user = await _user(session, "op-sql")
    project = await _project(session, user)
    operation = await _operation(session, project)

    task, step = await _task_with_delete(
        session, user, tool="bank_operation.delete",
        input={"op_id": operation.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    operation.sql_text = "DELETE FROM users"
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=BankOperationDeleteInput(op_id=operation.id))
    assert await session.get(BankOperation, operation.id) is not None


async def test_bank_operation_delete_rejects_config_edit_after_approval(
    session,
):
    """审批后改银行操作执行配置（不改 SQL）同样触发漂移。"""
    user = await _user(session, "op-config")
    project = await _project(session, user)
    operation = await _operation(session, project)

    task, step = await _task_with_delete(
        session, user, tool="bank_operation.delete",
        input={"op_id": operation.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    operation.max_rows = 999999
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=BankOperationDeleteInput(op_id=operation.id))
    assert await session.get(BankOperation, operation.id) is not None


async def test_bank_operation_delete_without_changes_still_succeeds(session):
    user = await _user(session, "op-ok")
    project = await _project(session, user)
    operation = await _operation(session, project)

    task, step = await _task_with_delete(
        session, user, tool="bank_operation.delete",
        input={"op_id": operation.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=BankOperationDeleteInput(op_id=operation.id),
    )
    assert result["deleted"] is True
    assert await session.get(BankOperation, operation.id) is None


# ---------------------------------------------------------------------------
# 执行路径 facts 的锁定读（并发窗口）
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def poll_session():
    """AUTOCOMMIT 会话：轮询 performance_schema 的锁等待视图。"""
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def tx_session_maker():
    """非 AUTOCOMMIT 的会话工厂：用于持有未提交的编辑事务。"""
    engine = create_async_engine(get_settings().db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_execute_facts_locked_read_blocks_then_rejects_race_edit(
    session, tx_session_maker, poll_session,
):
    """审批后并发编辑未提交：执行路径 facts 必须用锁定读撞上这把行锁。

    场景（P2-1 的真实窗口）：审批完成 → 另一事务把示例正文改掉但**未提交**
    → 执行事务开始，先做若干普通读（建立 REPEATABLE READ 快照，看不到未提交
    修改）→ facts 段若用普通读，会拿到旧正文，摘要与审批值相同而放行删除。

    锁定读（``lock_facts=True``）会阻塞在这把未提交行锁上；提交后当前读看到
    新正文 → 摘要漂移 → ``delete_impact_changed``，零删除。

    同步用 ``data_lock_waits`` 证明执行方**已抵达**锁定读（Round 3 P2-2），
    而不是靠固定 sleep 猜。

    变异口径：把 ``execute_delete_step`` 的 ``lock_facts`` 改成 ``False``，
    本用例必须变红（执行不再阻塞、摘要相同、删除成功）。
    """
    user = await _user(session, "locked-facts")
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="api_example.delete",
        input={"example_id": example.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    example_id = example.id
    editor = tx_session_maker()
    exec_s = tx_session_maker()
    try:
        # 编辑方：改正文并持有行锁，不提交。
        result = await editor.execute(
            update(ApiExample)
            .where(ApiExample.id == example_id)
            .values(response_body='{"race": true}')
        )
        assert result.rowcount == 1, "并发编辑没命中行：锁不存在，断言会假绿"
        editor_tid = await conn_id(editor)
        exec_tid = await conn_id(exec_s)
        exec_task = asyncio.create_task(execute_delete_step(
            exec_s, task=task, user=user, step=step,
            input=ExampleDeleteInput(example_id=example_id),
        ))
        # 执行方必须停在 facts 的锁定读上（真实锁等待，不是 sleep 猜测）。
        await wait_lock_wait(
            poll_session, blocker_tid=editor_tid, waiter_tid=exec_tid,
        )
        assert not exec_task.done()
        await editor.commit()

        with pytest.raises(WorkflowError) as excinfo:
            await asyncio.wait_for(exec_task, timeout=5)
        assert excinfo.value.code == "delete_impact_changed"
    finally:
        for sess in (editor, exec_s):
            await sess.rollback()
            await sess.close()

    # 零删除：示例仍在（正文已是并发编辑后的值）。session 是 AUTOCOMMIT
    # 且 identity map 里还缓存着审批时加载的旧对象，必须 refresh 才能读到
    # 编辑方已提交的新正文。
    survivor = await session.get(ApiExample, example_id)
    assert survivor is not None
    await session.refresh(survivor)
    assert survivor.response_body == '{"race": true}'


# ---------------------------------------------------------------------------
# P2-3：Directory / Api / BankVariable / Comment 的 facts 锁定读逐类承重
# ---------------------------------------------------------------------------


_FACT_LOCK_CASES = ("directory", "api", "variable", "comment")


@pytest.mark.parametrize("kind", _FACT_LOCK_CASES)
async def test_execute_facts_locked_read_blocks_each_fact_class(
    session, tx_session_maker, poll_session, kind,
):
    """四类内容事实的锁定读各自承重。

    只钉 ApiExample 时，把 ``_impact_facts`` 里 Directory / Api /
    BankVariable / Comment 的 ``with_for_update`` 删掉仍然全绿（Round 3
    P2-3）。这里对每一类做同样的真实窗口：编辑方持未提交行锁 → 执行方
    必须停在该类的锁定读上 → 提交后摘要漂移、零删除。
    """
    user = await _user(session, f"lock-{kind}")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)
    extra = None
    if kind == "variable":
        extra = await _variable(session, project, api)
        model, row_id, field, new_value = BankVariable, extra.id, "value", "race"
    elif kind == "comment":
        extra = await _comment(session, project, api)
        model, row_id, field, new_value = Comment, extra.id, "body", "race"
    elif kind == "api":
        model, row_id, field, new_value = Api, api.id, "name", "race"
    else:
        model, row_id, field, new_value = Directory, root.id, "name", "race"

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    editor = tx_session_maker()
    exec_s = tx_session_maker()
    try:
        result = await editor.execute(
            update(model).where(model.id == row_id).values({field: new_value}))
        assert result.rowcount == 1, "并发编辑没命中行：锁不存在，断言会假绿"
        editor_tid = await conn_id(editor)
        exec_tid = await conn_id(exec_s)
        exec_task = asyncio.create_task(execute_delete_step(
            exec_s, task=task, user=user, step=step,
            input=DirectoryDeleteInput(directory_id=root.id),
        ))
        await wait_lock_wait(
            poll_session, blocker_tid=editor_tid, waiter_tid=exec_tid,
        )
        assert not exec_task.done()
        await editor.commit()
        with pytest.raises(WorkflowError) as excinfo:
            await asyncio.wait_for(exec_task, timeout=5)
        assert excinfo.value.code == "delete_impact_changed"
    finally:
        for sess in (editor, exec_s):
            await sess.rollback()
            await sess.close()

    # 零删除：目录树与目标行都还在（编辑已提交，但删除被拒）。
    assert await session.get(Directory, root.id) is not None
    assert await session.get(Api, api.id) is not None
    if extra is not None:
        assert await session.get(model, extra.id) is not None


# ---------------------------------------------------------------------------
# P3-1：示例展示/延迟/默认配置、目录排序、接口排序、操作描述同属被删内容
# ---------------------------------------------------------------------------

_EXAMPLE_CONFIG_CASES = [
    ("status_code", 201),
    ("response_headers", {"X-A": "1"}),
    ("response_format", "xml"),
    ("response_delay", 1500),
    ("delay_strategy", "random"),
    ("delay_min", 100),
    ("delay_max", 900),
    ("is_default", True),
    ("is_recorded", True),
    ("asset_delivery", "embedded"),
    ("sort_order", 7),
    ("match_headers", {"X-Match": "v"}),
    ("match_query", {"q": "1"}),
    ("match_body", {"a": 1}),
    ("match_mode", "any"),
    ("match_path_params", {"id": "1"}),
    ("pre_steps", [{"op_id": 1}]),
    ("upstream_refs", {"api_id": 1, "example_id": 2, "path": "$.data"}),
]


@pytest.mark.parametrize("field,new_value", _EXAMPLE_CONFIG_CASES)
async def test_directory_delete_rejects_example_config_edit(
    session, field, new_value,
):
    """审批后改示例任一展示/延迟/默认配置 → delete_impact_changed。"""
    user = await _user(session, "ex-cfg")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)
    example = await _example(session, api)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    setattr(example, field, new_value)
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(ApiExample, example.id) is not None
    assert await session.get(Directory, root.id) is not None


async def test_directory_delete_rejects_directory_sort_order_edit(session):
    """审批后改子目录 sort_order（id 集合不变）→ delete_impact_changed。"""
    user = await _user(session, "dir-sort")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    child = await _directory(session, project, name="child", parent_id=root.id)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    child.sort_order = 9
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(Directory, root.id) is not None


async def test_directory_delete_rejects_api_sort_order_edit(session):
    """审批后改接口 sort_order → delete_impact_changed。"""
    user = await _user(session, "api-sort")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    api = await _api(session, project, directory_id=root.id)

    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    api.sort_order = 5
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=DirectoryDeleteInput(directory_id=root.id))
    assert await session.get(Api, api.id) is not None


async def test_bank_operation_delete_rejects_description_edit(session):
    """审批后改银行操作描述 → delete_impact_changed。"""
    user = await _user(session, "op-desc")
    project = await _project(session, user)
    operation = await _operation(session, project)

    task, step = await _task_with_delete(
        session, user, tool="bank_operation.delete",
        input={"op_id": operation.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    operation.description = "changed"
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=BankOperationDeleteInput(op_id=operation.id))
    assert await session.get(BankOperation, operation.id) is not None


async def test_bank_operation_delete_rejects_upstream_refs_edit(session):
    """审批后改银行操作上游引用（upstream_refs 可写）→ delete_impact_changed。"""
    user = await _user(session, "op-refs")
    project = await _project(session, user)
    operation = await _operation(session, project)

    task, step = await _task_with_delete(
        session, user, tool="bank_operation.delete",
        input={"op_id": operation.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    operation.upstream_refs = {"api_id": 1, "example_id": 2, "path": "$.x"}
    await session.flush()

    await _assert_drift(
        session, user, task, step,
        input=BankOperationDeleteInput(op_id=operation.id))
    assert await session.get(BankOperation, operation.id) is not None
