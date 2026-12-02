"""资源删除编排 service 的单测（直调 service，不经 router）。

为什么直测 service：router 测试只能证明接线，证明不了「删除后子表真的没有行」。
零外键契约下，`assert_no_orphans` 只扫模型里声明了 FK 的列，而
`bank_variables.api_id`、`upstream_snapshots` 的普通整数列不在扫描范围；
本文件逐表直查，不靠 `counts` 自证（counts 是 service 自己算的，假绿风险高）。

覆盖：
- 目录树：计数/级联清单、历史版本孤儿修复、dry_run 零改库且计数一致、作用域不符零删除；
- 示例：单删/批量共用，混入别的 API 的 id 不得跨接口误删；
- 银行操作：AI 会话链显式清理、动作归属置空、幂等（rowcount=0 不抛错）。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.main import app

from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.user import User
from app.security import hash_password
from app.services.resource_delete import (
    delete_bank_operation,
    delete_directory_tree,
    delete_examples,
)
from app.services.step_references import scan_step_references


async def _user_project(session, code: str):
    user = User(username=f"user-{code}", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return user, project


async def _directory(session, project_id: int, name: str, parent_id: int = 0):
    row = Directory(project_id=project_id, parent_id=parent_id, name=name)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _api(session, project_id: int, path: str, directory_id: int = 0):
    row = Api(project_id=project_id, directory_id=directory_id,
              method="GET", path=path, match_type="exact")
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _example(session, project_id: int, api_id: int, name: str, user_id: int):
    row = ApiExample(api_id=api_id, name=name)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    session.add_all([
        ExampleVersion(example_id=row.id, version_no=1, snapshot={"ok": 1},
                       created_by=user_id),
        Comment(project_id=project_id, api_id=api_id, example_id=row.id,
                user_id=user_id, body="c"),
        UpstreamSnapshot(project_id=project_id, api_id=api_id,
                         example_id=row.id, status_code=200),
    ])
    await session.commit()
    return row


async def _interface_var(session, project_id: int, api_id: int, name: str):
    row = BankVariable(project_id=project_id, api_id=api_id, name=name)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _count(session, model, *criteria) -> int:
    return int((await session.execute(
        select(func.count()).select_from(model).where(*criteria)
    )).scalar_one())


async def _drop_fk(session, table: str, referenced: str) -> None:
    """拆掉指向 referenced 的外键。

    测试库由 ``Base.metadata.create_all`` 建，**带** FK 级联；生产库
    （``simmock_schema.sql``）零外键。不拆的话 DB 会替应用层把子行删掉，
    「service 漏清子表」的变异就能全绿——测的是一个不存在的缺陷。
    与 ``tests/test_ai_conversation_op_id.py::_drop_fk`` 同一口径。
    """
    names = (await session.execute(text(
        "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
        "AND REFERENCED_TABLE_NAME = :r",
    ), {"t": table, "r": referenced})).scalars().all()
    assert names, f"{table} 上没有指向 {referenced} 的 FK，测试前提变了"
    for name in names:
        await session.execute(text(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
    await session.commit()


async def _drop_template_cascade_fks(session) -> None:
    """让「删目录/删示例」真正依赖应用层清理（生产零外键形态）。"""
    await _drop_fk(session, "simmock_example_versions", "simmock_api_examples")
    await _drop_fk(session, "simmock_comments", "simmock_api_examples")
    await _drop_fk(session, "simmock_comments", "simmock_apis")
    await _drop_fk(session, "simmock_api_examples", "simmock_apis")


async def _directory_scope_counts(session, *, directory_ids, api_ids, example_ids,
                                  version_ids, comment_ids, snapshot_ids,
                                  variable_ids) -> dict[str, int]:
    return {
        "directory": await _count(session, Directory, Directory.id.in_(directory_ids)),
        "api": await _count(session, Api, Api.id.in_(api_ids)),
        "example": await _count(session, ApiExample, ApiExample.id.in_(example_ids)),
        "version": await _count(session, ExampleVersion,
                                ExampleVersion.id.in_(version_ids)),
        "comment": await _count(session, Comment, Comment.id.in_(comment_ids)),
        "snapshot": await _count(session, UpstreamSnapshot,
                                 UpstreamSnapshot.id.in_(snapshot_ids)),
        "variable": await _count(session, BankVariable,
                                 BankVariable.id.in_(variable_ids)),
    }


@pytest.mark.asyncio
async def test_delete_directory_tree_purges_versions_and_reports_full_impact(session):
    """目录树删除：历史版本必须真的没有行（不是 counts 自证），并给出完整级联清单。"""
    user, project = await _user_project(session, "rd-dir")
    root = await _directory(session, project.id, "root")
    child = await _directory(session, project.id, "child", root.id)
    sibling = await _directory(session, project.id, "sibling")

    api_in = await _api(session, project.id, "/in", child.id)
    api_out = await _api(session, project.id, "/out", sibling.id)
    ex1 = await _example(session, project.id, api_in.id, "e1", user.id)
    ex2 = await _example(session, project.id, api_in.id, "e2", user.id)
    ex_out = await _example(session, project.id, api_out.id, "e-out", user.id)
    var_in = await _interface_var(session, project.id, api_in.id, "v-in")
    var_out = await _interface_var(session, project.id, api_out.id, "v-out")

    version_ids = sorted((await session.execute(
        select(ExampleVersion.id).where(
            ExampleVersion.example_id.in_([ex1.id, ex2.id]))
    )).scalars().all())
    comment_ids = sorted((await session.execute(
        select(Comment.id).where(Comment.example_id.in_([ex1.id, ex2.id]))
    )).scalars().all())
    snapshot_ids = sorted((await session.execute(
        select(UpstreamSnapshot.id).where(
            UpstreamSnapshot.example_id.in_([ex1.id, ex2.id]))
    )).scalars().all())
    assert len(version_ids) == 2, "铺数据必须每个示例各一条历史版本"
    await _drop_template_cascade_fks(session)

    outcome = await delete_directory_tree(
        session, directory_id=root.id, project_id=project.id)

    assert outcome.target_type == "directory"
    assert outcome.dry_run is False
    assert outcome.applied is True
    assert outcome.root_ids == (root.id,)
    assert outcome.names == ("root",)
    assert outcome.counts == {
        "directory_count": 2,
        "api_count": 1,
        "example_count": 2,
        "interface_variable_count": 1,
        "comment_count": 2,
        "example_version_count": 2,
        "upstream_snapshot_count": 2,
    }
    assert outcome.cascade_ids == {
        "directories": tuple(sorted([root.id, child.id])),
        "apis": (api_in.id,),
        "examples": tuple(sorted([ex1.id, ex2.id])),
        "interface_variables": (var_in.id,),
        "comments": tuple(comment_ids),
        "example_versions": tuple(version_ids),
        "upstream_snapshots": tuple(snapshot_ids),
    }

    # 逐表直查：这是「修复 example_versions 孤儿」的钉子，不能只看 counts。
    assert await _count(session, ExampleVersion,
                        ExampleVersion.id.in_(version_ids)) == 0
    assert await _count(session, Comment, Comment.id.in_(comment_ids)) == 0
    assert await _count(session, UpstreamSnapshot,
                        UpstreamSnapshot.id.in_(snapshot_ids)) == 0
    assert await _count(session, ApiExample,
                        ApiExample.api_id == api_in.id) == 0
    assert await _count(session, Api, Api.id == api_in.id) == 0
    assert await _count(session, Directory,
                        Directory.id.in_([root.id, child.id])) == 0
    assert await _count(session, BankVariable,
                        BankVariable.id == var_in.id) == 0

    # 子树之外一行都不能动（sibling 目录、API、示例及其子表、变量）。
    assert await _count(session, Directory, Directory.id == sibling.id) == 1
    assert await _count(session, Api, Api.id == api_out.id) == 1
    assert await _count(session, ApiExample, ApiExample.id == ex_out.id) == 1
    assert await _count(session, ExampleVersion,
                        ExampleVersion.example_id == ex_out.id) == 1
    assert await _count(session, Comment, Comment.example_id == ex_out.id) == 1
    assert await _count(session, UpstreamSnapshot,
                        UpstreamSnapshot.example_id == ex_out.id) == 1
    assert await _count(session, BankVariable, BankVariable.id == var_out.id) == 1


@pytest.mark.asyncio
async def test_directory_dry_run_touches_nothing_and_matches_execute(session):
    """dry_run 直查各表行数不变，且 counts/cascade_ids 与随后真实执行一致。"""
    user, project = await _user_project(session, "rd-dry")
    root = await _directory(session, project.id, "root")
    child = await _directory(session, project.id, "child", root.id)
    api = await _api(session, project.id, "/a", child.id)
    ex = await _example(session, project.id, api.id, "e", user.id)
    var = await _interface_var(session, project.id, api.id, "v")

    version_ids = list((await session.execute(
        select(ExampleVersion.id).where(ExampleVersion.example_id == ex.id)
    )).scalars().all())
    comment_ids = list((await session.execute(
        select(Comment.id).where(Comment.example_id == ex.id)
    )).scalars().all())
    snapshot_ids = list((await session.execute(
        select(UpstreamSnapshot.id).where(UpstreamSnapshot.example_id == ex.id)
    )).scalars().all())
    scope = dict(directory_ids=[root.id, child.id], api_ids=[api.id],
                 example_ids=[ex.id], version_ids=version_ids,
                 comment_ids=comment_ids, snapshot_ids=snapshot_ids,
                 variable_ids=[var.id])
    await _drop_template_cascade_fks(session)
    before = await _directory_scope_counts(session, **scope)

    dry = await delete_directory_tree(
        session, directory_id=root.id, project_id=project.id, dry_run=True)

    assert dry.dry_run is True
    assert dry.applied is False
    assert await _directory_scope_counts(session, **scope) == before

    real = await delete_directory_tree(
        session, directory_id=root.id, project_id=project.id)
    assert real.applied is True
    assert dry.counts == real.counts
    assert dry.cascade_ids == real.cascade_ids
    assert await _directory_scope_counts(session, **scope) == {
        key: 0 for key in before
    }


@pytest.mark.asyncio
async def test_directory_scope_mismatch_is_noop(session):
    """project_id 不符（或目录已不在该项目）→ 零删除、applied=False。"""
    user, project = await _user_project(session, "rd-scope")
    _, other = await _user_project(session, "rd-scope-other")
    root = await _directory(session, project.id, "root")
    api = await _api(session, project.id, "/a", root.id)
    ex = await _example(session, project.id, api.id, "e", user.id)

    outcome = await delete_directory_tree(
        session, directory_id=root.id, project_id=other.id)

    assert outcome.applied is False
    assert all(v == 0 for v in outcome.counts.values())
    assert await _count(session, Directory, Directory.id == root.id) == 1
    assert await _count(session, Api, Api.id == api.id) == 1
    assert await _count(session, ApiExample, ApiExample.id == ex.id) == 1


@pytest.mark.asyncio
async def test_delete_examples_only_deletes_owned_api_and_dry_run_matches(session):
    """批量 ids 混入别的 API：只删本 API，跨接口子表一行不动；dry_run 与执行一致。"""
    user, project = await _user_project(session, "rd-ex")
    api1 = await _api(session, project.id, "/1")
    api2 = await _api(session, project.id, "/2")
    ex1 = await _example(session, project.id, api1.id, "e1", user.id)
    ex2 = await _example(session, project.id, api2.id, "e2", user.id)
    await _drop_template_cascade_fks(session)

    dry = await delete_examples(
        session, api_id=api1.id, project_id=project.id,
        example_ids=[ex1.id, ex2.id], dry_run=True)

    assert dry.dry_run is True
    assert dry.applied is False
    assert dry.counts == {
        "example_count": 1,
        "comment_count": 1,
        "example_version_count": 1,
        "upstream_snapshot_count": 1,
    }
    assert dry.cascade_ids["examples"] == (ex1.id,)
    assert await _count(session, ApiExample, ApiExample.id == ex1.id) == 1
    assert await _count(session, ApiExample, ApiExample.id == ex2.id) == 1

    real = await delete_examples(
        session, api_id=api1.id, project_id=project.id,
        example_ids=[ex1.id, ex2.id])

    assert real.applied is True
    assert real.counts == dry.counts
    assert real.cascade_ids == dry.cascade_ids
    assert await _count(session, ApiExample, ApiExample.id == ex1.id) == 0
    assert await _count(session, ExampleVersion,
                        ExampleVersion.example_id == ex1.id) == 0
    assert await _count(session, Comment, Comment.example_id == ex1.id) == 0
    assert await _count(session, UpstreamSnapshot,
                        UpstreamSnapshot.example_id == ex1.id) == 0
    # 跨接口的示例及其子表全部保留。
    assert await _count(session, ApiExample, ApiExample.id == ex2.id) == 1
    assert await _count(session, ExampleVersion,
                        ExampleVersion.example_id == ex2.id) == 1
    assert await _count(session, Comment, Comment.example_id == ex2.id) == 1
    assert await _count(session, UpstreamSnapshot,
                        UpstreamSnapshot.example_id == ex2.id) == 1


@pytest.mark.asyncio
async def test_delete_bank_operation_purges_ai_chain_and_is_idempotent(session):
    """删操作：会话/消息/授权删，动作归属置空；rowcount=0 幂等不抛错。"""
    user, project = await _user_project(session, "rd-op")
    op = BankOperation(project_id=project.id, name="op", op_type="db_query")
    session.add(op)
    await session.commit()
    await session.refresh(op)

    bound = AIConversation(project_id=project.id, kind="sql", title="bound",
                           op_id=op.id)
    free = AIConversation(project_id=project.id, kind="sql", title="free")
    session.add_all([bound, free])
    await session.commit()
    await session.refresh(bound)
    await session.refresh(free)

    msg = AIMessage(conversation_id=bound.id, role="user", content="q")
    free_msg = AIMessage(conversation_id=free.id, role="user", content="free")
    grant = AICapabilityGrant(user_id=user.id, conversation_id=bound.id,
                              project_id=project.id, capability="sql",
                              action="create", scope_key="rd-op-1")
    action = AIAction(user_id=user.id, conversation_id=bound.id,
                      project_id=project.id, capability="sql",
                      action_type="applied", status="applied",
                      target_type="bank_operation")
    session.add_all([msg, free_msg, grant, action])
    await session.commit()
    await session.refresh(action)
    # 生产零外键：拆掉 DB 级联，证明会话链确实是 service 显式清的。
    await _drop_fk(session, "simmock_ai_messages", "simmock_ai_conversations")
    await _drop_fk(session, "simmock_ai_capability_grants",
                   "simmock_ai_conversations")
    await _drop_fk(session, "simmock_ai_actions", "simmock_ai_conversations")

    dry = await delete_bank_operation(
        session, op_id=op.id, project_id=project.id, dry_run=True)

    assert dry.dry_run is True
    assert dry.applied is False
    assert dry.counts == {
        "bank_operation_count": 1,
        "ai_conversation_count": 1,
        "ai_message_count": 1,
        "ai_image_count": 0,
        "ai_capability_grant_count": 1,
        "ai_action_count": 1,
        "step_reference_count": 0,
    }
    assert dry.cascade_ids == {
        "bank_operations": (op.id,),
        "ai_conversations": (bound.id,),
        "ai_messages": (msg.id,),
        "ai_images": (),
        "ai_capability_grants": (grant.id,),
        "ai_actions": (action.id,),
    }
    # dry_run 直查未改库：操作/消息还在，动作归属未置空。
    assert await _count(session, BankOperation, BankOperation.id == op.id) == 1
    assert await _count(session, AIMessage, AIMessage.id == msg.id) == 1
    assert (await session.execute(
        select(AIAction.conversation_id).where(AIAction.id == action.id)
    )).scalar_one() == bound.id

    real = await delete_bank_operation(
        session, op_id=op.id, project_id=project.id)
    assert real.applied is True
    assert real.counts == dry.counts
    assert real.cascade_ids == dry.cascade_ids

    assert await _count(session, BankOperation, BankOperation.id == op.id) == 0
    assert await _count(session, AIConversation,
                        AIConversation.id == bound.id) == 0
    assert await _count(session, AIMessage, AIMessage.id == msg.id) == 0
    assert await _count(session, AICapabilityGrant,
                        AICapabilityGrant.id == grant.id) == 0
    assert await _count(session, AIAction, AIAction.id == action.id) == 1
    assert (await session.execute(
        select(AIAction.conversation_id).where(AIAction.id == action.id)
    )).scalar_one() is None
    # 未绑定该操作的历史会话与消息保留。
    assert await _count(session, AIConversation,
                        AIConversation.id == free.id) == 1
    assert await _count(session, AIMessage, AIMessage.id == free_msg.id) == 1

    # 幂等：目标已不存在 → applied=False、计数全 0、不抛错。
    again = await delete_bank_operation(
        session, op_id=op.id, project_id=project.id)
    assert again.applied is False
    assert all(v == 0 for v in again.counts.values())


def _api_client() -> AsyncClient:
    """与 tests/test_bank.py::_client 同形：app 自己连测试库，无需依赖覆盖。"""
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _api_with_steps(
    session, project_id: int, path: str, *, name: str | None = None,
    pre_steps=None, post_steps=None,
) -> Api:
    row = Api(project_id=project_id, directory_id=0, method="GET", path=path,
              match_type="exact", name=name,
              pre_steps=pre_steps, post_steps=post_steps)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _plain_example(
    session, api_id: int, name: str, *, pre_steps=None,
    response_body: str = "ok", is_default: bool = False,
) -> ApiExample:
    row = ApiExample(api_id=api_id, name=name, pre_steps=pre_steps,
                     response_body=response_body, is_default=is_default)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


@pytest.mark.asyncio
async def test_delete_bank_operation_reports_step_references_and_preserves_config(
    session,
):
    """删除被步骤引用的操作：报告引用位置（含运行期生效性），但不改配置、不阻断。

    三选一裁决为「impact 报告引用」：静默改写用户 JSON 比报错更隐蔽，且历史
    版本/回收站快照会把同一 op_id 带回来，清理建立不了不变量。
    """
    user, project = await _user_project(session, "rd-ref")
    op = BankOperation(project_id=project.id, name="op", op_type="db_query")
    other = BankOperation(project_id=project.id, name="other", op_type="db_query")
    session.add_all([op, other])
    await session.commit()
    await session.refresh(op)
    await session.refresh(other)

    api_a = await _api_with_steps(
        session, project.id, "/a", name="A",
        pre_steps=[{"op_id": op.id}], post_steps=[{"op_id": op.id}])
    ex_a = await _plain_example(
        session, api_a.id, "shadowed", pre_steps=[{"op_id": op.id}])
    api_b = await _api_with_steps(session, project.id, "/b", name="B")
    ex_b = await _plain_example(
        session, api_b.id, "live", pre_steps=[{"op_id": op.id}])
    # 引用了**别的**操作：不得出现在本次引用清单里。
    api_c = await _api_with_steps(
        session, project.id, "/c", name="C",
        pre_steps=[{"op_id": other.id}])

    before_a_pre = list(api_a.pre_steps)
    before_a_post = list(api_a.post_steps)
    before_ea = list(ex_a.pre_steps)
    before_eb = list(ex_b.pre_steps)

    dry = await delete_bank_operation(
        session, op_id=op.id, project_id=project.id, dry_run=True)

    assert dry.counts["step_reference_count"] == 4
    got = {
        (ref.op_id, ref.api_id, ref.example_id, ref.phase, ref.effective, ref.name)
        for ref in dry.references
    }
    assert got == {
        # Api 级 pre/post：运行期一定执行（effective=True）。
        (op.id, api_a.id, None, "pre", True, "A（api级）"),
        (op.id, api_a.id, None, "post", True, "A（api级）"),
        # Api 级 pre 非空 → 模板级被忽略（配置还在，当前不会执行）。
        (op.id, api_a.id, ex_a.id, "pre", False, "A / shadowed"),
        # Api 级为空 → 模板级生效。
        (op.id, api_b.id, ex_b.id, "pre", True, "B / live"),
    }
    assert all(ref.api_id != api_c.id for ref in dry.references)
    assert await _count(session, BankOperation, BankOperation.id == op.id) == 1

    real = await delete_bank_operation(
        session, op_id=op.id, project_id=project.id)

    assert real.applied is True
    assert real.counts == dry.counts
    assert real.references == dry.references
    assert await _count(session, BankOperation, BankOperation.id == op.id) == 0
    assert await _count(session, BankOperation, BankOperation.id == other.id) == 1

    # 不清理用户配置（三选一裁决）：执行后 JSON 逐字保留。
    api_a = await session.get(Api, api_a.id)
    ex_a = await session.get(ApiExample, ex_a.id)
    ex_b = await session.get(ApiExample, ex_b.id)
    assert api_a.pre_steps == before_a_pre
    assert api_a.post_steps == before_a_post
    assert ex_a.pre_steps == before_ea
    assert ex_b.pre_steps == before_eb


@pytest.mark.asyncio
async def test_bank_usage_uses_the_same_step_reference_scan(session):
    """bank-usage 的操作引用必须来自同一份扫描（防两份手写实现漂移）。"""
    from app.security import create_access_token

    user, project = await _user_project(session, "rd-usage")
    op = BankOperation(project_id=project.id, name="op", op_type="db_query")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = await _api_with_steps(
        session, project.id, "/u", name="U",
        pre_steps=[{"op_id": op.id}], post_steps=[{"op_id": op.id}])
    await _plain_example(session, api.id, "e", pre_steps=[{"op_id": op.id}])

    async with _api_client() as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/bank-usage",
            headers={"Authorization": f"Bearer {create_access_token(user.username)}"},
        )
    assert r.status_code == 200, r.text
    used_by = next(
        entry["used_by"] for entry in r.json()["operations"]
        if entry["op_id"] == op.id
    )
    expected = [
        {"api_id": ref.api_id, "example_id": ref.example_id, "name": ref.name}
        for ref in await scan_step_references(
            session, project_id=project.id, op_id=op.id)
    ]
    assert used_by == expected


@pytest.mark.asyncio
async def test_deleted_operation_breaks_mock_with_pre_steps_failed(session):
    """删除被引用操作后 mock 是**响亮失败**（不是静默跳过），且响应不泄露 op id。

    与 tests/test_bank.py::test_pre_steps_missing_operation_returns_pre_steps_failed
    同口径：HTTP 500、error=pre_steps_failed、code=not_found；细节只在调用日志。
    """
    user, project = await _user_project(session, "rd-mock")
    op = BankOperation(project_id=project.id, name="op", op_type="db_query")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = await _api_with_steps(
        session, project.id, "/v", name="v",
        pre_steps=[{"op_id": op.id}])
    await _plain_example(
        session, api.id, "默认", response_body="ok", is_default=True)

    await delete_bank_operation(session, op_id=op.id, project_id=project.id)
    await session.commit()

    async with _api_client() as c:
        r = await c.get(f"/mock/{project.code}/v")
    assert r.status_code == 500, r.text
    body = r.json()
    assert body["error"] == "pre_steps_failed"
    assert body["code"] == "not_found"
    assert str(op.id) not in body.get("message", "")
