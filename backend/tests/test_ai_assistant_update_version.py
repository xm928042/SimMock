"""7 个 update 工具的并发丢失更新守卫（B6-01 ② / spec §10.5）。

口径（peer 2026-11-19 裁决）：

- ``expected_version`` 来自服务端下发（context_bundle / project_resources），
  执行期按主键**当前读**重算同一 ``target_version_token`` 比对；
- 它是**并发丢失更新守卫，不是防伪造授权门**：缺省（None）保持旧行为；
- 漂移 → 与删除链同一机器码 ``target_version_conflict``，且零写、零审计
  （审计零写直接查 ``simmock_audit_logs``，不靠返回值推断）；
- 无版本列的目标用 ``updated_at + 身份列``；已知边界是 MySQL 秒级精度。

每个工具一条三向用例：漂移拒绝 / 缺省成功 / 匹配成功。
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.tools import (
    ApiStepsUpdateInput,
    ApiUpdateInput,
    AssetUpdateInput,
    BankOperationUpdateInput,
    BankVariableUpdateInput,
    ProjectUpdateInput,
    TemplateUpdateInput,
    _assert_expected_version,
    build_registry,
)
from app.services.ai_assistant.v2.workflow import WorkflowError
from app.services.ai_assistant.write_actions import target_version_token

CODE = "target_version_conflict"
STALE_MOMENT = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


async def _seed(session) -> tuple[User, Project]:
    user = User(
        username=f"uv_{uuid.uuid4().hex[:8]}", password_hash="x", is_admin=True,
    )
    session.add(user)
    await session.flush()
    project = Project(
        code=f"uv-{uuid.uuid4().hex[:8]}", name="原始项目", owner_id=user.id,
    )
    session.add(project)
    await session.flush()
    return user, project


def _definition(session, user, name: str):
    definition = build_registry(session, user).get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


async def _audit_count(session, resource_type: str, resource_id: int) -> int:
    return await session.scalar(
        select(func.count(AuditLog.id)).where(
            AuditLog.resource_type == resource_type,
            AuditLog.resource_id == resource_id,
        )
    )


async def _stale_updated_at(session, model, pk: int) -> None:
    """模拟外部并发修改：绕过 ORM 改 updated_at（onupdate 不会覆盖显式值）。"""
    await session.execute(
        update(model).where(model.id == pk).values(updated_at=STALE_MOMENT)
    )
    await session.commit()


async def _stale_example_counter(session, example_id: int) -> None:
    """ApiExample 的版本事实是计数器，模拟并发编辑只前进计数器。"""
    await session.execute(
        update(ApiExample).where(ApiExample.id == example_id).values(
            latest_version_no=ApiExample.latest_version_no + 1,
        )
    )
    await session.commit()


# ---------------------------------------------------------------------------
# project.update
# ---------------------------------------------------------------------------


async def test_project_update_version_three_way(session):
    user, project = await _seed(session)
    definition = _definition(session, user, "project.update")

    stale = target_version_token(project)
    await _stale_updated_at(session, Project, project.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ProjectUpdateInput(
            project_id=project.id, name="漂移写", expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(project)
    assert project.name == "原始项目"
    assert await _audit_count(session, "project", project.id) == 0

    await definition.executor(ProjectUpdateInput(
        project_id=project.id, name="旧行为",
    ))
    await session.refresh(project)
    assert project.name == "旧行为"
    assert await _audit_count(session, "project", project.id) == 1

    await definition.executor(ProjectUpdateInput(
        project_id=project.id, name="匹配写",
        expected_version=target_version_token(project),
    ))
    await session.refresh(project)
    assert project.name == "匹配写"
    assert await _audit_count(session, "project", project.id) == 2
    # expected_version 不是可编辑字段：不得被 setattr 挂到实体上。
    assert "expected_version" not in vars(project)


# ---------------------------------------------------------------------------
# api.update
# ---------------------------------------------------------------------------


async def test_api_update_version_three_way(session):
    user, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/a", name="A")
    session.add(api)
    await session.flush()
    definition = _definition(session, user, "api.update")

    stale = target_version_token(api)
    await _stale_updated_at(session, Api, api.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiUpdateInput(
            api_id=api.id, path="/drift", expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(api)
    assert api.path == "/a"
    assert await _audit_count(session, "api", api.id) == 0

    await definition.executor(ApiUpdateInput(api_id=api.id, path="/legacy"))
    await session.refresh(api)
    assert api.path == "/legacy"
    assert await _audit_count(session, "api", api.id) == 1

    await definition.executor(ApiUpdateInput(
        api_id=api.id, path="/matched",
        expected_version=target_version_token(api),
    ))
    await session.refresh(api)
    assert api.path == "/matched"
    assert await _audit_count(session, "api", api.id) == 2
    assert "expected_version" not in vars(api)


# ---------------------------------------------------------------------------
# api_example.update（输入模型 TemplateUpdateInput）
# ---------------------------------------------------------------------------


async def test_template_update_version_three_way(session):
    user, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/t")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", status_code=200,
        response_format="json", response_body='{"ok": true}',
    )
    session.add(example)
    await session.flush()
    definition = _definition(session, user, "api_example.update")

    stale = target_version_token(example)
    assert stale.startswith("v:")
    await _stale_example_counter(session, example.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(TemplateUpdateInput(
            api_id=api.id, example_id=example.id, status_code=201,
            expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(example)
    assert example.status_code == 200
    assert await _audit_count(session, "example", example.id) == 0

    await definition.executor(TemplateUpdateInput(
        api_id=api.id, example_id=example.id, status_code=201,
    ))
    await session.refresh(example)
    assert example.status_code == 201
    assert await _audit_count(session, "example", example.id) == 1

    await definition.executor(TemplateUpdateInput(
        api_id=api.id, example_id=example.id, name="匹配写",
        expected_version=target_version_token(example),
    ))
    await session.refresh(example)
    assert example.name == "匹配写"
    assert await _audit_count(session, "example", example.id) == 2
    assert "expected_version" not in vars(example)


# ---------------------------------------------------------------------------
# bank_operation.update
# ---------------------------------------------------------------------------


async def _seed_operation(session, project) -> tuple[DataSource, BankOperation]:
    ds = DataSource(
        project_id=project.id, name="本地库", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(ds)
    await session.flush()
    op = BankOperation(
        project_id=project.id, name="查用户", op_type="db_query",
        datasource_id=ds.id, sql_text="SELECT 1", is_write=False,
    )
    session.add(op)
    await session.flush()
    return ds, op


async def test_bank_operation_update_version_three_way(session):
    user, project = await _seed(session)
    _ds, op = await _seed_operation(session, project)
    definition = _definition(session, user, "bank_operation.update")

    stale = target_version_token(op)
    await _stale_updated_at(session, BankOperation, op.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationUpdateInput(
            project_id=project.id, operation_id=op.id, name="漂移写",
            expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(op)
    assert op.name == "查用户"
    assert await _audit_count(session, "bank_operation", op.id) == 0

    await definition.executor(BankOperationUpdateInput(
        project_id=project.id, operation_id=op.id, name="旧行为",
    ))
    await session.refresh(op)
    assert op.name == "旧行为"
    assert await _audit_count(session, "bank_operation", op.id) == 1

    await definition.executor(BankOperationUpdateInput(
        project_id=project.id, operation_id=op.id, name="匹配写",
        expected_version=target_version_token(op),
    ))
    await session.refresh(op)
    assert op.name == "匹配写"
    assert await _audit_count(session, "bank_operation", op.id) == 2
    assert "expected_version" not in vars(op)


# ---------------------------------------------------------------------------
# api_steps.update（目标可为接口或示例）
# ---------------------------------------------------------------------------


async def test_api_steps_update_version_three_way_on_api(session):
    user, project = await _seed(session)
    _ds, op = await _seed_operation(session, project)
    api = Api(project_id=project.id, method="GET", path="/steps")
    session.add(api)
    await session.flush()
    definition = _definition(session, user, "api_steps.update")

    stale = target_version_token(api)
    await _stale_updated_at(session, Api, api.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiStepsUpdateInput(
            project_id=project.id, api_id=api.id, target="api_pre",
            op_ids=[op.id], expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(api)
    assert api.pre_steps is None
    assert await _audit_count(session, "api", api.id) == 0

    await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, target="api_pre",
        op_ids=[op.id],
    ))
    await session.refresh(api)
    assert api.pre_steps == [{"op_id": op.id}]
    assert await _audit_count(session, "api", api.id) == 1

    await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, target="api_post",
        op_ids=[op.id], expected_version=target_version_token(api),
    ))
    await session.refresh(api)
    assert api.post_steps == [{"op_id": op.id}]
    assert await _audit_count(session, "api", api.id) == 2


async def test_api_steps_update_version_three_way_on_example(session):
    user, project = await _seed(session)
    _ds, op = await _seed_operation(session, project)
    api = Api(project_id=project.id, method="GET", path="/steps-ex")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", status_code=200, response_body="{}",
    )
    session.add(example)
    await session.flush()
    definition = _definition(session, user, "api_steps.update")

    stale = target_version_token(example)
    await _stale_example_counter(session, example.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiStepsUpdateInput(
            project_id=project.id, api_id=api.id, target="example_pre",
            example_id=example.id, op_ids=[op.id], expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(example)
    assert example.pre_steps is None
    assert await _audit_count(session, "example", example.id) == 0

    await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, target="example_pre",
        example_id=example.id, op_ids=[op.id],
    ))
    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op.id}]
    assert await _audit_count(session, "example", example.id) == 1

    await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, target="example_pre",
        example_id=example.id, op_ids=[op.id], mode="replace",
        expected_version=target_version_token(example),
    ))
    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op.id}]
    assert await _audit_count(session, "example", example.id) == 2


# ---------------------------------------------------------------------------
# bank_variable.update
# ---------------------------------------------------------------------------


async def test_bank_variable_update_version_three_way(session):
    user, project = await _seed(session)
    var = BankVariable(
        project_id=project.id, name="order_token", value="SECRET", scope="global",
    )
    session.add(var)
    await session.flush()
    definition = _definition(session, user, "bank_variable.update")

    stale = target_version_token(var)
    await _stale_updated_at(session, BankVariable, var.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableUpdateInput(
            project_id=project.id, var_id=var.id, name="drift_name",
            expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(var)
    assert var.name == "order_token"
    assert await _audit_count(session, "bank_variable", var.id) == 0

    await definition.executor(BankVariableUpdateInput(
        project_id=project.id, var_id=var.id, name="legacy_name",
    ))
    await session.refresh(var)
    assert var.name == "legacy_name"
    assert await _audit_count(session, "bank_variable", var.id) == 1

    await definition.executor(BankVariableUpdateInput(
        project_id=project.id, var_id=var.id, name="matched_name",
        expected_version=target_version_token(var),
    ))
    await session.refresh(var)
    assert var.name == "matched_name"
    assert await _audit_count(session, "bank_variable", var.id) == 2
    assert "expected_version" not in vars(var)


# ---------------------------------------------------------------------------
# asset.update
# ---------------------------------------------------------------------------


async def test_asset_update_version_three_way(session):
    user, project = await _seed(session)
    asset = Asset(
        project_id=project.id, kind="url", name="logo", mime="image/png",
        filename="logo.png", url="https://example.com/logo.png",
    )
    session.add(asset)
    await session.flush()
    definition = _definition(session, user, "asset.update")

    stale = target_version_token(asset)
    await _stale_updated_at(session, Asset, asset.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetUpdateInput(
            project_id=project.id, asset_id=asset.id, name="漂移写",
            expected_version=stale,
        ))
    assert exc.value.code == CODE
    await session.refresh(asset)
    assert asset.name == "logo"
    assert await _audit_count(session, "asset", asset.id) == 0

    await definition.executor(AssetUpdateInput(
        project_id=project.id, asset_id=asset.id, name="旧行为",
    ))
    await session.refresh(asset)
    assert asset.name == "旧行为"
    assert await _audit_count(session, "asset", asset.id) == 1

    await definition.executor(AssetUpdateInput(
        project_id=project.id, asset_id=asset.id, name="匹配写",
        expected_version=target_version_token(asset),
    ))
    await session.refresh(asset)
    assert asset.name == "匹配写"
    assert await _audit_count(session, "asset", asset.id) == 2


# ---------------------------------------------------------------------------
# 契约细节：expected_version 不算「可编辑字段」；Row 与 ORM 同一版本口径
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model, kwargs", [
    (ProjectUpdateInput, {"project_id": 1}),
    (ApiUpdateInput, {"api_id": 1}),
    (TemplateUpdateInput, {"api_id": 1, "example_id": 1}),
    (BankOperationUpdateInput, {"project_id": 1, "operation_id": 1}),
])
def test_expected_version_alone_is_not_an_edit(model, kwargs):
    with pytest.raises(ValidationError, match="at least one editable field"):
        model(expected_version="v:1", **kwargs)


async def test_target_version_token_is_identical_for_orm_and_row(session):
    _user, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/row")
    session.add(api)
    await session.flush()
    # ORM 内存值带微秒，数据库列按秒截断；版本事实一律以「服务端当前读」
    # 为准，所以先 refresh 再比对（执行期 _assert_expected_version 也做当前读）。
    await session.refresh(api)
    await session.refresh(project)

    api_row = (await session.execute(
        select(
            Api.id, Api.method, Api.path, Api.name, Api.updated_at,
        ).where(Api.id == api.id)
    )).one()
    project_row = (await session.execute(
        select(
            Project.id, Project.code, Project.name, Project.updated_at,
        ).where(Project.id == project.id)
    )).one()
    assert target_version_token(api_row) == target_version_token(api)
    assert target_version_token(project_row) == target_version_token(project)


async def test_expected_version_row_lock_serializes_concurrent_updates(session):
    """两个独立事务持同一版本：后到者必须等锁，并在前者提交后报冲突。

    轮 2 外部审计 P1-2：原实现只做当前读比对，没有行锁/CAS；两个事务
    可同时通过版本门，后提交者覆盖先提交者。行锁把「比对 + 写入」放进
    同一临界区；本用例用真实双连接验证第二方拿不到同一版本。
    """
    _user, project = await _seed(session)
    await session.refresh(project)
    token = target_version_token(project)

    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as s1, maker() as s2:
            await _assert_expected_version(s1, Project, project.id, token)
            blocked = asyncio.create_task(
                _assert_expected_version(s2, Project, project.id, token)
            )
            await asyncio.sleep(0.2)
            assert not blocked.done(), "第二方必须先被行锁挡住，而不是直接放行"

            row = await s1.get(Project, project.id)
            row.name = "first"
            # 显式跨秒：版本事实是秒级 updated_at，同秒修改属已知接受边界。
            row.updated_at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
            await s1.commit()

            with pytest.raises(WorkflowError) as exc:
                await asyncio.wait_for(blocked, 5)
            assert exc.value.code == CODE
    finally:
        await engine.dispose()

    await session.refresh(project)
    assert project.name == "first", "只有先拿到锁的事务写入生效"
