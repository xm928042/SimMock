"""M-8 写副作用可见与挂载拦截（验收 67 / Task B3-03）。

钉住的口径：
- 操作检索（V1 模型清单）与 catalog 都必须暴露 ``is_write`` / ``side_effects``；
- 前置/后置步骤挂载：``is_write=True`` 的操作、``http_request`` 操作、
  含 ``http_*`` 的响应模板默认拒绝（typed ``runtime_effect_not_allowed``）；
- ``allow_runtime_effects`` 打开后按**本次载荷**重判（操作行真实列值、
  模板实际函数名与 URL），不按 ``ToolDefinition`` 静态字段放行；
- V1 ``ai_assist`` 与 V2 catalog/检索共用同一个谓词函数（禁止第二份判据）。
"""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.services.ai_assistant.v2.catalog import (
    CATALOG,
    capability_index,
    is_runtime_effect_operation,
    operation_side_effects,
)
from app.services.ai_assistant.v2.tools import (
    ApiStepsUpdateInput,
    TemplateCreateInput,
    build_registry,
)
from app.services.ai_assistant.v2.workflow import WorkflowError
from app.services.ai_assist import _format_op_catalog


async def _seed(session):
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"b303-{suffix}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=f"b303-{suffix}", name="M-8 项目", owner_id=user.id)
    session.add(project)
    await session.flush()
    ds = DataSource(
        project_id=project.id, name="本地库", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(ds)
    await session.flush()
    api = Api(project_id=project.id, method="GET", path="/ping", name="Ping")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", status_code=200,
        response_format="json", response_body='{"ok": true}', is_default=True,
    )
    session.add(example)
    await session.flush()
    return user, project, ds, api, example


async def _make_op(
    session, project, ds, *, name: str, is_write: bool = False,
    op_type: str = "db_query",
) -> BankOperation:
    op = BankOperation(
        project_id=project.id, name=name, op_type=op_type,
        datasource_id=ds.id if op_type == "db_query" else None,
        sql_text="SELECT 1" if op_type == "db_query" else None,
        http_method="GET" if op_type == "http_request" else None,
        http_url="https://example.com/x" if op_type == "http_request" else None,
        is_write=is_write,
    )
    session.add(op)
    await session.flush()
    return op


def _steps_input(
    project_id: int, api_id: int, op_ids: list[int], mode: str = "append",
):
    return ApiStepsUpdateInput.model_validate({
        "project_id": project_id, "api_id": api_id,
        "target": "example_pre", "op_ids": op_ids, "mode": mode,
    })


async def _allow_runtime_effects(session) -> None:
    session.add(SystemSetting(key="allow_runtime_effects", value="true"))
    await session.flush()


async def test_retrieval_exposes_is_write_and_side_effects(session):
    _user, project, ds, _api, _example = await _seed(session)
    read = await _make_op(session, project, ds, name="只读查询")
    write = await _make_op(session, project, ds, name="改余额", is_write=True)
    http_op = await _make_op(
        session, project, ds, name="回调", op_type="http_request",
    )

    text = _format_op_catalog([read, write, http_op])
    assert f"op_id={read.id}｜只读查询｜db_query｜is_write=0" in text
    assert f"op_id={write.id}｜改余额｜db_query｜is_write=1" in text
    assert f"op_id={http_op.id}｜回调｜http_request｜" in text
    assert "side_effects=none" in text
    assert "side_effects=db_write" in text
    assert "side_effects=http" in text

    # catalog 条目同样能回答「写不写」与「有什么副作用」，且由 effect_class 派生。
    spec = next(
        item for item in CATALOG
        if item.capability == "bank.operation" and item.action == "create"
    )
    assert spec.is_write is True
    assert spec.side_effects == ("bank_operation_row",)
    steps_spec = next(
        item for item in CATALOG
        if item.capability == "api.steps" and item.action == "update"
    )
    assert "runtime_effect_mount" in steps_spec.side_effects
    assert all("side_effects" in entry for entry in capability_index())


async def test_mount_write_sql_rejected_by_default(session):
    user, project, ds, api, example = await _seed(session)
    write = await _make_op(session, project, ds, name="改余额", is_write=True)
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_steps.update").executor(
            _steps_input(project.id, api.id, [write.id])
        )
    assert exc.value.code == "runtime_effect_not_allowed"
    assert "改余额" in str(exc.value.detail or "")
    row = await session.get(ApiExample, example.id)
    assert not (row.pre_steps or []), "默认拒绝必须零挂载"

    # 只读 SQL 不受影响：同一入口仍可正常挂载。
    read = await _make_op(session, project, ds, name="只读查询")
    result = await registry.get("api_steps.update").executor(
        _steps_input(project.id, api.id, [read.id])
    )
    assert result["is_write"] is False
    assert result["side_effects"] == []
    assert result["after"] == [{"op_id": read.id}]


async def test_mount_http_operation_and_template_rejected_by_default(session):
    user, project, ds, api, _example = await _seed(session)
    http_op = await _make_op(
        session, project, ds, name="外部回调", op_type="http_request",
    )
    registry = build_registry(session, user)

    # ① 前置/后置步骤挂载一条 http_request 操作：每次 /mock 都会外呼。
    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_steps.update").executor(
            _steps_input(project.id, api.id, [http_op.id])
        )
    assert exc.value.code == "runtime_effect_not_allowed"

    # ② 响应模板正文里的实际 http_request(...) 调用：同样默认拒绝。
    body = json.dumps({
        "r": "${http_request('GET', 'https://example.com/x')}",
    })
    data = TemplateCreateInput.model_validate({
        "api_id": api.id, "response_format": "json", "response_body": body,
    })
    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_example.create").executor(data)
    assert exc.value.code == "runtime_effect_not_allowed"
    assert "http_request" in str(exc.value.detail or "")
    rows = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api.id)
    )).scalars().all()
    assert len(rows) == 1, "默认拒绝不得落库新模板"


async def test_allow_runtime_effects_rejudges_actual_payload(session):
    user, project, ds, api, _example = await _seed(session)
    await _allow_runtime_effects(session)
    project_id, api_id = project.id, api.id
    op = await _make_op(session, project, ds, name="改余额", is_write=True)
    op_id = op.id
    registry = build_registry(session, user)

    result = await registry.get("api_steps.update").executor(
        _steps_input(project.id, api.id, [op_id])
    )
    assert result["is_write"] is True
    assert result["operations"][0]["is_write"] is True
    assert "db_write" in result["side_effects"]

    # 直接改库把同一操作降成只读：执行器必须读**行内真值**，不按
    # ToolDefinition / 输入契约里的静态声明放行。
    await session.execute(
        update(BankOperation).where(BankOperation.id == op_id)
        .values(is_write=False)
    )
    await session.refresh(op)  # 只刷新被改的行；expire_all 会连 user/project 一起过期
    result = await registry.get("api_steps.update").executor(
        _steps_input(project_id, api_id, [op_id], mode="replace")
    )
    assert result["is_write"] is False
    assert result["operations"][0]["is_write"] is False
    assert result["side_effects"] == []

    # 模板走同一总闸：允许挂载，但披露的是正文里**实际**的函数名与 URL。
    body = json.dumps({"r": "${http_get('https://example.com/health')}"})
    created = await registry.get("api_example.create").executor(
        TemplateCreateInput.model_validate({
            "api_id": api_id, "response_format": "json", "response_body": body,
        })
    )
    assert created["side_effects"] == [
        "http_get", "url:https://example.com/health",
    ]


def test_v1_and_v2_share_one_predicate():
    from app.services import ai_assist
    from app.services.ai_assistant.v2 import catalog

    # 单一源：V1 模块里的谓词必须就是 V2 的那一个函数对象；任何一方另写
    # 一份（哪怕当前逻辑相同）都会在这里变红。
    assert ai_assist.is_runtime_effect_operation is catalog.is_runtime_effect_operation
    assert ai_assist.operation_side_effects is catalog.operation_side_effects

    ops = [
        SimpleNamespace(id=1, name="只读", op_type="db_query", is_write=False),
        SimpleNamespace(id=2, name="写", op_type="db_query", is_write=True),
        SimpleNamespace(id=3, name="回调", op_type="http_request", is_write=False),
    ]
    for op in ops:
        assert is_runtime_effect_operation(op) == ai_assist.is_runtime_effect_operation(op)
        assert operation_side_effects(op) == ai_assist.operation_side_effects(op)
    # http_request 即使 is_write=False 也是运行期副作用 —— 这一条是
    # 「两份判据口径不一致」最容易漏掉的形态。
    assert is_runtime_effect_operation(ops[2]) is True


# ---------------------------------------------------------------------------
# C4 生成自检与挂载闸共用同一扫描器（spec §8.4 最后一条）
# ---------------------------------------------------------------------------


def test_template_effects_cover_bare_json_condition_expressions():
    """`$if` / `$switch[].$if` 是裸表达式，不包 `${}` —— 只扫 `${}` 会漏掉这类副作用。"""
    from app.services.ai_assistant.v2.tools import template_runtime_effects

    if_body = json.dumps({
        "$if": "http_get('https://example.com/x').status == 200",
        "$then": {"ok": True},
    })
    assert "http_get" in template_runtime_effects(if_body), (
        "裸 $if 条件里的 http_get 没被扫描到 —— 挂载闸会放行，/mock 时外呼"
    )

    switch_body = json.dumps({
        "$switch": [{
            "$if": "http_try('https://example.com/x').ok",
            "$then": 1,
        }],
    })
    assert "http_try" in template_runtime_effects(switch_body)


def test_template_effects_ignore_raw_subtrees():
    """`$raw` 的值原样输出，里面即便写着 `$if`/http 也不执行。"""
    from app.services.ai_assistant.v2.tools import template_runtime_effects

    body = json.dumps({
        "$raw": {"$if": "http_get('https://example.com/x').status == 200"},
    })
    assert template_runtime_effects(body) == ()


async def test_mount_gate_rejects_template_with_bare_http_condition(session):
    """挂载闸必须与自检同口径：只有裸 `$if` 里含 http_* 的模板默认也拒绝。"""
    user, _project, _ds, api, _example = await _seed(session)
    registry = build_registry(session, user)

    body = json.dumps({
        "$if": "http_post('https://example.com/x', '{}').status == 200",
        "$then": {"ok": True},
        "$else": {"ok": False},
    })
    data = TemplateCreateInput.model_validate({
        "api_id": api.id, "response_format": "json", "response_body": body,
    })
    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_example.create").executor(data)
    assert exc.value.code == "runtime_effect_not_allowed"
    assert "http_post" in str(exc.value.detail or "")
    rows = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api.id)
    )).scalars().all()
    assert len(rows) == 1, "默认拒绝不得落库新模板"
