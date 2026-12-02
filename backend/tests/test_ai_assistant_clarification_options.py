"""澄清候选查询的权限门与跨项目隔离。

候选是"授权投影"不是第二授权路径：只有任务所有者可写项目内的资源才会被
列出；权限判定复用 ``can_write_project``，不另写角色逻辑。
"""
from __future__ import annotations

import pytest

from app.models.api import Api
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.v2.clarification_options import (
    options_for_field,
    project_options,
    resource_options,
)


async def _user(session, name: str, *, admin: bool = False) -> User:
    row = User(username=name, password_hash="x", is_admin=admin)
    session.add(row)
    await session.flush()
    return row


async def _project(session, code: str, *, owner: User, public: bool = False,
                   disabled: bool = False) -> Project:
    row = Project(
        code=code, name=code, owner_id=owner.id,
        is_public=public, is_disabled=disabled,
    )
    session.add(row)
    await session.flush()
    return row


async def _seed_world(session):
    owner = await _user(session, "opt-owner")
    viewer = await _user(session, "opt-viewer")
    outsider = await _user(session, "opt-outsider")
    admin = await _user(session, "opt-admin", admin=True)
    project_a = await _project(session, "opt-a", owner=owner)
    project_b = await _project(session, "opt-b", owner=outsider)
    public = await _project(session, "opt-public", owner=outsider, public=True)
    disabled = await _project(session, "opt-off", owner=owner, disabled=True)
    session.add_all([
        ProjectMember(project_id=project_a.id, user_id=viewer.id, role="viewer"),
    ])
    await session.flush()

    def resources(project: Project, tag: str):
        ds = DataSource(
            project_id=project.id, name=f"ds-{tag}", db_type="mysql",
            host="127.0.0.1", database_name="db", username="u", password_enc="x",
        )
        api = Api(project_id=project.id, method="GET", path=f"/{tag}", name=f"api-{tag}")
        session.add_all([ds, api])
        return ds, api

    ds_a, api_a = resources(project_a, "a")
    ds_b, api_b = resources(project_b, "b")
    await session.flush()
    example_a = ApiExample(api_id=api_a.id, name="ex-a", response_body="{}")
    example_b = ApiExample(api_id=api_b.id, name="ex-b", response_body="{}")
    op_a = BankOperation(project_id=project_a.id, name="op-a", op_type="db_query")
    op_b = BankOperation(project_id=project_b.id, name="op-b", op_type="db_query")
    var_a = BankVariable(project_id=project_a.id, name="var-a", scope="global")
    var_b = BankVariable(project_id=project_b.id, name="var-b", scope="global")
    asset_a = Asset(
        project_id=project_a.id, name="asset-a", mime="text/plain", filename="a.txt",
    )
    asset_b = Asset(
        project_id=project_b.id, name="asset-b", mime="text/plain", filename="b.txt",
    )
    session.add_all([example_a, example_b, op_a, op_b, var_a, var_b, asset_a, asset_b])
    await session.commit()
    return {
        "owner": owner, "viewer": viewer, "outsider": outsider, "admin": admin,
        "project_a": project_a, "project_b": project_b,
        "public": public, "disabled": disabled,
        "ds_a": ds_a, "ds_b": ds_b, "api_a": api_a, "api_b": api_b,
        "example_a": example_a, "example_b": example_b,
        "op_a": op_a, "op_b": op_b, "var_a": var_a, "var_b": var_b,
        "asset_a": asset_a, "asset_b": asset_b,
    }


async def test_project_options_only_writable(session):
    w = await _seed_world(session)
    owner_ids = {o.value for o in await project_options(session, w["owner"])}
    assert owner_ids == {w["project_a"].id}
    # viewer 只读、公开项目非成员只读：两者都不该出现。
    assert await project_options(session, w["viewer"]) == []
    outsider_ids = {o.value for o in await project_options(session, w["outsider"])}
    assert outsider_ids == {w["project_b"].id, w["public"].id}
    admin_ids = {o.value for o in await project_options(session, w["admin"])}
    assert admin_ids == {
        w["project_a"].id, w["project_b"].id, w["public"].id,
    }


async def test_project_options_excludes_disabled(session):
    w = await _seed_world(session)
    admin_ids = {o.value for o in await project_options(session, w["admin"])}
    assert w["disabled"].id not in admin_ids
    owner_ids = {o.value for o in await project_options(session, w["owner"])}
    assert w["disabled"].id not in owner_ids


@pytest.mark.parametrize("field", [
    "api_id", "example_id", "operation_id", "var_id", "asset_id", "datasource_id",
])
async def test_resource_options_do_not_cross_projects(session, field):
    w = await _seed_world(session)
    options = await resource_options(
        session, w["owner"], project_id=w["project_a"].id, field=field,
    )
    assert options is not None
    values = {o.value for o in options}
    assert values <= {
        w["api_a"].id, w["example_a"].id, w["op_a"].id,
        w["var_a"].id, w["asset_a"].id, w["ds_a"].id,
    }
    assert w["api_b"].id not in values
    assert w["example_b"].id not in values
    assert w["op_b"].id not in values
    assert w["var_b"].id not in values
    assert w["asset_b"].id not in values
    assert w["ds_b"].id not in values
    assert len(values) == 1


async def test_resource_options_requires_write_permission(session):
    w = await _seed_world(session)
    assert await resource_options(
        session, w["viewer"], project_id=w["project_a"].id, field="datasource_id",
    ) is None


async def test_admin_gets_candidates_in_private_project(session):
    """管理员不是项目成员但可写：可见性复制品不能把候选拦掉。"""
    w = await _seed_world(session)
    options = await resource_options(
        session, w["admin"], project_id=w["project_b"].id, field="api_id",
    )
    assert options is not None
    assert [o.value for o in options] == [w["api_b"].id]


async def test_candidate_labels_are_human_readable(session):
    w = await _seed_world(session)
    ds = await resource_options(
        session, w["owner"], project_id=w["project_a"].id, field="datasource_id",
    )
    api = await resource_options(
        session, w["owner"], project_id=w["project_a"].id, field="api_id",
    )
    assert ds[0].label == "ds-a（mysql）"
    assert api[0].label == "GET /a"


async def test_options_for_field_uses_resolved_project(session):
    # 目标项目解析已收敛到 resolve_project_id（响应侧统一调用），
    # 本函数只消费解析结果。
    w = await _seed_world(session)
    options = await options_for_field(
        session, w["owner"], field="datasource_id",
        project_id=w["project_a"].id,
    )
    assert [o.value for o in options] == [w["ds_a"].id]


async def test_options_for_field_without_project_returns_none(session):
    w = await _seed_world(session)
    assert await options_for_field(
        session, w["owner"], field="datasource_id", project_id=None,
    ) is None
    assert await options_for_field(
        session, w["owner"], field="mystery_id",
        project_id=w["project_a"].id,
    ) is None


async def test_project_field_uses_writable_projects(session):
    w = await _seed_world(session)
    options = await options_for_field(
        session, w["owner"], field="project_id", project_id=None,
    )
    assert [o.value for o in options] == [w["project_a"].id]
