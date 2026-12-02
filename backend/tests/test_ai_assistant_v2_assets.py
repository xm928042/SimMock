"""V2 资源库工具：asset.create / update / delete（URL 型）。

对应 2026-11-04 需求：资源库应能由 AI 新增/修改/删除。

边界（诚实记录）：
- 文件上传走二进制内容，不经 planner；AI 只能建 URL 型资源。
- URL 型不代抓（无 SSRF 面）；形状与响应头字符集判据与 UI 三条写路径同源
  （services.asset_urls + asset_store.url_header_problem）。
- 删除走 per_action：只认逐步 approval digest；被响应/操作引用时拒绝。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.authorize import authorize_grant
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import (
    AssetCreateInput,
    AssetDeleteInput,
    AssetUpdateInput,
    TemplateCreateInput,
    TemplateUpdateInput,
    build_registry,
)
from app.services.ai_assistant.v2.workflow import WorkflowError, preflight_step_refs
from app.services.asset_response import parse_redirect_body


async def _seed(session, *, code: str = "v2asset"):
    user = User(username=f"u-{code}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.flush()
    return user, project


async def _make_upload_asset(
    session, project, *, name="pic", mime="image/png", delivery="attachment",
) -> Asset:
    row = Asset(
        project_id=project.id, kind="upload", name=name, mime=mime,
        filename=f"{name}.bin", size_bytes=3,
        content_b64="AAAA", delivery=delivery,
    )
    session.add(row)
    await session.flush()
    return row


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


async def test_create_url_asset_persists_redirect_metadata(session):
    user, project = await _seed(session)
    definition = _definition(build_registry(session, user), "asset.create")

    out = await definition.executor(AssetCreateInput(
        project_id=project.id, name="logo",
        url="https://cdn.example.com/a.png?x=1",
    ))

    assert out["kind"] == "url"
    row = await session.get(Asset, out["id"])
    assert row is not None
    assert row.url == "https://cdn.example.com/a.png?x=1"
    assert row.delivery == "inline"
    assert row.mime == "application/octet-stream"
    assert row.size_bytes == 0
    assert row.created_by == user.id
    assert row.filename == "https://cdn.example.com/a.png?x=1"


async def test_create_asset_rejects_bad_urls_and_names(session):
    user, project = await _seed(session)
    definition = _definition(build_registry(session, user), "asset.create")

    cases = [
        ("ftp://example.com/a.png", "invalid_url_shape"),
        ("javascript:alert(1)", "invalid_url_shape"),
        ("https://example.com/a b.png", "invalid_url_shape"),
        ("https://例.com/a.png", "url_non_ascii"),
        ("https://example.com/a\x01b.png", "url_control_char"),
    ]
    for url, code in cases:
        with pytest.raises(WorkflowError) as exc:
            await definition.executor(AssetCreateInput(
                project_id=project.id, name=f"asset-{code}", url=url,
            ))
        assert exc.value.code == code, (url, exc.value.code)

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetCreateInput(
            project_id=project.id, name="bad name", url="https://example.com/a",
        ))
    assert exc.value.code == "invalid_asset_name"


async def test_create_asset_rejects_duplicate_name_in_project(session):
    user, project = await _seed(session)
    definition = _definition(build_registry(session, user), "asset.create")
    await definition.executor(AssetCreateInput(
        project_id=project.id, name="logo", url="https://example.com/a",
    ))
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetCreateInput(
            project_id=project.id, name="logo", url="https://example.com/b",
        ))
    assert exc.value.code == "asset_name_taken"


# ---------------------------------------------------------------------------
# update
# ---------------------------------------------------------------------------


async def test_update_url_asset_rename_delivery_and_repoint(session):
    user, project = await _seed(session)
    definition = _definition(build_registry(session, user), "asset.create")
    made = await definition.executor(AssetCreateInput(
        project_id=project.id, name="logo", url="https://example.com/a",
    ))
    update = _definition(build_registry(session, user), "asset.update")

    out = await update.executor(AssetUpdateInput(
        project_id=project.id, asset_id=made["id"],
        name="logo-new", delivery="attachment",
        url="https://example.com/b?q=2",
    ))

    assert out["name"] == "logo-new"
    assert out["delivery"] == "attachment"
    assert out["url"] == "https://example.com/b?q=2"
    row = await session.get(Asset, made["id"])
    assert row.filename == "https://example.com/b?q=2"


async def test_update_uploaded_asset_cannot_change_url_or_inline_non_image(session):
    user, project = await _seed(session)
    row = await _make_upload_asset(session, project, mime="text/plain")
    definition = _definition(build_registry(session, user), "asset.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetUpdateInput(
            project_id=project.id, asset_id=row.id,
            url="https://example.com/x",
        ))
    assert exc.value.code == "url_edit_needs_url_kind"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetUpdateInput(
            project_id=project.id, asset_id=row.id, delivery="inline",
        ))
    assert exc.value.code == "non_image_download_only"

    # 位图可以 inline（与路由同一条 mime 配对守卫）
    pic = await _make_upload_asset(session, project, name="pic2", mime="image/png")
    out = await definition.executor(AssetUpdateInput(
        project_id=project.id, asset_id=pic.id, delivery="inline",
    ))
    assert out["delivery"] == "inline"


async def test_update_asset_rejects_cross_project_and_name_conflict(session):
    user, project = await _seed(session)
    other = Project(code="v2asset-other", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    foreign = await _make_upload_asset(session, other, name="foreign")
    definition = _definition(build_registry(session, user), "asset.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetUpdateInput(
            project_id=project.id, asset_id=foreign.id, name="x",
        ))
    assert exc.value.code == "asset_not_found"

    await _make_upload_asset(session, project, name="taken")
    mine = await _make_upload_asset(session, project, name="mine")
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetUpdateInput(
            project_id=project.id, asset_id=mine.id, name="taken",
        ))
    assert exc.value.code == "asset_name_taken"


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


async def test_delete_free_asset_removes_row_and_audits(session):
    user, project = await _seed(session)
    row = await _make_upload_asset(session, project)
    asset_id = row.id
    definition = _definition(build_registry(session, user), "asset.delete")

    out = await definition.executor(AssetDeleteInput(
        project_id=project.id, asset_id=asset_id,
    ))

    assert out == {"id": asset_id, "deleted": True}
    assert (await session.execute(
        select(Asset.id).where(Asset.id == asset_id)
    )).first() is None
    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "asset",
            AuditLog.resource_id == asset_id,
            AuditLog.action == "delete",
        )
    )).scalars().first()
    assert audit is not None


async def test_delete_asset_refused_when_referenced(session):
    user, project = await _seed(session)
    definition = _definition(build_registry(session, user), "asset.delete")

    referenced = await _make_upload_asset(session, project, name="used")
    api = Api(project_id=project.id, method="GET", path="/pic", name="pic")
    session.add(api)
    await session.flush()
    session.add(ApiExample(
        api_id=api.id, name="默认响应", is_default=True,
        response_body=f"asset:{referenced.id}",
    ))
    await session.flush()
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetDeleteInput(
            project_id=project.id, asset_id=referenced.id,
        ))
    assert exc.value.code == "in_use_by_responses"

    in_body = await _make_upload_asset(session, project, name="in-body")
    session.add(BankOperation(
        project_id=project.id, name="上传", op_type="http_request",
        http_method="POST", http_url="https://example.com/upload",
        http_form_data=[{"key": "file", "type": "file", "asset_id": in_body.id}],
        is_write=False,
    ))
    await session.flush()
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(AssetDeleteInput(
            project_id=project.id, asset_id=in_body.id,
        ))
    assert exc.value.code == "in_use_by_request_body"


def test_registry_declares_assets_capability_and_per_action_delete():
    registry = build_registry(None, None)
    create = _definition(registry, "asset.create")
    update = _definition(registry, "asset.update")
    delete = _definition(registry, "asset.delete")
    assert create.capability == "assets"
    assert create.grant_action == "create"
    assert update.capability == "assets"
    assert update.grant_action == "update"
    assert delete.grant_mode == "per_action"
    assert delete.capability == "delete"


async def test_assets_capability_is_grantable(session):
    user, project = await _seed(session)
    from app.models.ai_conversation import AIConversation

    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="资源",
    )
    session.add(conversation)
    await session.flush()
    grant = await authorize_grant(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=project.id, capability="assets", action="create",
    )
    assert grant.capability == "assets"
    assert grant.action == "create"


# ---------------------------------------------------------------------------
# Task 4：asset.create 的输出契约（后续步骤可引用 /id）
# ---------------------------------------------------------------------------


def test_asset_create_registers_output_fields_for_step_references():
    definition = _definition(build_registry(None, None), "asset.create")
    # 与 executor 实际返回对齐；后续步骤只允许引用这些字段。
    assert definition.output_fields == ("id", "name", "delivery", "url")
    assert "id" in definition.output_fields
    assert "static asset:<id>" in definition.description


def test_asset_create_id_is_accepted_by_later_step_reference(session):
    """asset.create 的 /id 必须能通过计划期的 output_fields 预检。"""
    registry = build_registry(session, object())
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建资源后改名",
        "summary": "引用上一步创建的资源 id",
        "steps": [
            {
                "step_id": "create_logo", "tool": "asset.create",
                "title": "创建资源",
                "input": {
                    "project_id": 1, "name": "logo",
                    "url": "https://cdn.example.com/logo.png",
                },
                "depends_on": [],
            },
            {
                "step_id": "rename_logo", "tool": "asset.update",
                "title": "重命名资源",
                "input": {
                    "project_id": 1,
                    "asset_id": {
                        "$ref": "step_output", "step_id": "create_logo",
                        "path": "/id",
                    },
                    "name": "logo-new",
                },
                "depends_on": ["create_logo"],
            },
        ],
        "clarifications": [],
    })
    task = SimpleNamespace(plan_json=plan.model_dump(mode="json", by_alias=True))
    step = SimpleNamespace(
        step_key="rename_logo",
        tool_name="asset.update",
        status="awaiting_approval",
        input_json=plan.steps[1].input,
        body_text=None,
        dependency_keys=["create_logo"],
    )

    assert preflight_step_refs(task, [step], registry) == []


# ---------------------------------------------------------------------------
# Task 4：response_format=asset 只接受整体静态 asset:<正数>
# ---------------------------------------------------------------------------


def _asset_template_input(**overrides) -> dict:
    data = {"api_id": 1, "response_format": "asset", "response_body": "asset:3"}
    data.update(overrides)
    return data


def test_asset_format_accepts_whole_static_reference():
    data = TemplateCreateInput.model_validate(_asset_template_input())
    assert data.response_format == "asset"
    assert data.response_body == "asset:3"
    # 与运行时同一个解析真源。
    assert parse_redirect_body(data.response_body).asset_id == 3


@pytest.mark.parametrize("body", [
    "asset:0",                                   # 非正数
    "asset:01",                                  # 前导零不是规范正整数
    "asset:1.5",                                 # 非整数
    "asset:${vars.global.asset_id}",             # 模板占位符
    "asset:__step_output__:create_logo:/id",     # typed step-output 的内嵌形态
    "logo asset:1",                              # 前缀
    "asset:1 logo",                              # 后缀
    "asset:1 asset:2",                           # 多个引用
    "asset:99999999999",                         # 超出 Asset.id 的 INT 位宽
    "asset:",                                    # 缺 id
])
def test_asset_format_rejects_non_static_body(body):
    with pytest.raises(ValidationError, match="asset:<资源ID>"):
        TemplateCreateInput.model_validate(_asset_template_input(response_body=body))


def test_asset_format_rejects_non_string_body_at_type_layer():
    """body 本身是 typed $ref 时先被 `str` 类型拒绝——这不是静态校验器的功劳。"""
    with pytest.raises(ValidationError):
        TemplateCreateInput.model_validate(_asset_template_input(response_body={
            "$ref": "step_output", "step_id": "create_logo", "path": "/id",
        }))


def test_asset_format_rejects_placeholder_body_via_static_validator():
    """直接钉静态校验器：`asset:${...}` 必须报 asset 引用专属文案。"""
    with pytest.raises(ValidationError, match="asset:<资源ID>"):
        TemplateCreateInput.model_validate(_asset_template_input(
            response_body="asset:${vars.global.asset_id}",
        ))


@pytest.mark.parametrize("body", ["", "   "])
def test_asset_format_requires_non_empty_body(body):
    with pytest.raises(ValidationError, match="response_body is required"):
        TemplateCreateInput.model_validate(_asset_template_input(response_body=body))


def test_asset_format_requires_body_when_omitted():
    with pytest.raises(ValidationError, match="response_body is required"):
        TemplateCreateInput.model_validate({
            "api_id": 1, "response_format": "asset",
        })


def test_asset_format_with_upstream_binding_is_still_rejected():
    with pytest.raises(ValidationError, match="unsupported response format"):
        TemplateCreateInput.model_validate(_asset_template_input(
            upstream_api_id=2,
            upstream_response_field="username",
        ))


async def test_asset_format_static_reference_persists_and_parses(session):
    """合法静态引用必须能经 api_example.create 落库，并被运行时解析同一份口径。"""
    user, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/logo", name="logo")
    session.add(api)
    await session.flush()
    definition = _definition(build_registry(session, user), "api_example.create")

    data = TemplateCreateInput.model_validate({
        "api_id": api.id, "response_format": "asset", "response_body": "asset:12",
    })
    out = await definition.executor(data)

    row = await session.get(ApiExample, out["id"])
    assert row is not None
    assert row.response_format == "asset"
    assert row.response_body == "asset:12"
    assert not row.upstream_refs
    assert parse_redirect_body(row.response_body).asset_id == 12


# ---------------------------------------------------------------------------
# Task 4 R1：api_example.update 同样只接受整体静态 asset:<正数>
# ---------------------------------------------------------------------------


def _asset_update_input(**overrides) -> dict:
    data = {
        "api_id": 1, "example_id": 2,
        "response_format": "asset", "response_body": "asset:9",
    }
    data.update(overrides)
    return data


def test_update_asset_format_accepts_whole_static_reference():
    data = TemplateUpdateInput.model_validate(_asset_update_input())
    assert data.response_format == "asset"
    assert data.response_body == "asset:9"
    assert parse_redirect_body(data.response_body).asset_id == 9


@pytest.mark.parametrize("body", [
    "asset:0",                                   # 非正数
    "asset:${vars.global.asset_id}",             # 模板占位符
    "asset:12x",                                 # 后缀
    "prefix asset:12",                           # 前缀
    "asset:01",                                  # 前导零
    "asset:1 asset:2",                           # 多个引用
    "asset:2147483648",                          # 10 位但超 INT 上界
    "asset:9999999999",                          # 10 位全 9
])
def test_update_asset_format_rejects_non_static_body(body):
    with pytest.raises(ValidationError, match="asset:<资源ID>"):
        TemplateUpdateInput.model_validate(_asset_update_input(response_body=body))


@pytest.mark.parametrize("body", [
    "<p>${default(upstream.api[__step_output__:madeup_step:/id].body.username, '访客')}</p>",
    "${upstream.api[12].body.username}",
])
def test_update_rejects_upstream_marker_body(body):
    """update 侧没有绑定声明可依：含上游 marker 的正文一律拒绝。

    create 侧 8 条负例钉死了同形状；update 入口若不设防，四层
    （模型/review/preflight/executor）全放行，落库后每次调用都
    渲染失败（final review I-1）。
    """
    with pytest.raises(ValidationError):
        TemplateUpdateInput.model_validate({
            "api_id": 1, "example_id": 2,
            "response_format": "html", "response_body": body,
        })


def test_update_asset_format_rejects_non_string_body_at_type_layer():
    with pytest.raises(ValidationError):
        TemplateUpdateInput.model_validate(_asset_update_input(response_body={
            "$ref": "step_output", "step_id": "create_logo", "path": "/id",
        }))


def test_update_asset_format_rejects_explicit_none_body():
    with pytest.raises(ValidationError):
        TemplateUpdateInput.model_validate(_asset_update_input(response_body=None))


def test_update_asset_format_requires_body_when_omitted():
    data = _asset_update_input()
    data.pop("response_body")
    with pytest.raises(ValidationError, match="response_body"):
        TemplateUpdateInput.model_validate(data)


async def test_update_asset_format_static_reference_persists_and_parses(session):
    user, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/logo", name="logo")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", response_format="json",
        response_body="{}", is_default=True,
    )
    session.add(example)
    await session.flush()
    definition = _definition(build_registry(session, user), "api_example.update")

    data = TemplateUpdateInput.model_validate({
        "api_id": api.id, "example_id": example.id,
        "response_format": "asset", "response_body": "asset:12",
    })
    await definition.executor(data)

    await session.refresh(example)
    assert example.response_format == "asset"
    assert example.response_body == "asset:12"
    assert not example.upstream_refs
    assert parse_redirect_body(example.response_body).asset_id == 12


async def test_body_only_update_cannot_bypass_asset_static_validation(session):
    """只改正文、不传 response_format 时，模型校验看不到目标行格式。

    `TemplateUpdateInput.asset_body_is_static_reference` 只在显式
    response_format=asset 时生效；执行器必须按目标行现有格式补校验，
    否则资产模板可被改成任意 HTML/占位符正文（challenger P2-6）。
    本例正文含 `upstream.api[`，先被 I-1 的 marker 校验器拦下——
    执行器分支用不含上游引用的坏正文验证。
    """
    user, project = await _seed(session, code="v2assetbody")
    api = Api(project_id=project.id, method="GET", path="/logo", name="logo")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="资源响应", response_format="asset",
        response_body="asset:12", is_default=True,
    )
    session.add(example)
    await session.flush()
    definition = _definition(build_registry(session, user), "api_example.update")

    data = TemplateUpdateInput.model_validate({
        "api_id": api.id, "example_id": example.id,
        "response_body": "<html>任意富文本正文</html>",
    })

    with pytest.raises(WorkflowError, match="invalid_response_body"):
        await definition.executor(data)
    await session.refresh(example)
    assert example.response_body == "asset:12"
    assert example.response_format == "asset"


@pytest.mark.parametrize("body", [
    "<p>${default(upstream.api[__step_output__:madeup_step:/id].body.username, '访客')}</p>",
    "${upstream.api[12].body.username}",
])
async def test_executor_rejects_upstream_marker_update(session, body):
    """model_construct 绕过模型校验器时，执行器仍要按同判据拒绝（I-1）。"""
    user, project = await _seed(session, code="v2updatemarker")
    api = Api(project_id=project.id, method="GET", path="/b", name="b")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", response_format="json",
        response_body="{}", is_default=True,
    )
    session.add(example)
    await session.flush()
    definition = _definition(build_registry(session, user), "api_example.update")

    data = TemplateUpdateInput.model_construct(
        api_id=api.id, example_id=example.id,
        name="默认响应", status_code=None,
        response_format="html", response_body=body,
    )
    # update_template 用 model_fields_set 区分「显式传入」；手工构造时
    # 直接补上，模拟 update 步骤确实显式给了这两个字段。
    data.__pydantic_fields_set__ = {"response_format", "response_body"}

    with pytest.raises(WorkflowError, match="invalid_response_body"):
        await definition.executor(data)
    await session.refresh(example)
    assert example.response_body == "{}"
    assert example.response_format == "json"


def test_asset_ref_accepts_int_upper_bound():
    from app.services.asset_refs import parse_asset_ref

    assert parse_asset_ref("asset:2147483647") == 2147483647


@pytest.mark.parametrize("body", ["asset:2147483648", "asset:9999999999"])
def test_asset_ref_rejects_ids_above_int_max(body):
    """10 位数字不都落进 MySQL INT；超出 2**31-1 的 id 永远解析不到。"""
    from app.services.asset_refs import parse_asset_ref

    with pytest.raises(ValueError, match="asset:<资源ID>"):
        parse_asset_ref(body)
    with pytest.raises(ValidationError, match="asset:<资源ID>"):
        TemplateCreateInput.model_validate({
            "api_id": 1, "response_format": "asset", "response_body": body,
        })


# ---------------------------------------------------------------------------
# Task 4：规划提示词与工具描述的资源静态边界
# ---------------------------------------------------------------------------


def test_planner_prompt_separates_static_asset_from_dynamic_html():
    from app.services.ai_assistant.v2 import planner as planner_module

    # 提示词按 ~79 列折行；断言前归一化空白，避免断言依赖换行位置。
    prompt = " ".join(planner_module._PLANNER_SYSTEM.split())
    # 资源响应必须整体写一个 asset:<id>
    assert "response_format=asset" in prompt
    assert "exactly one whole static asset:<id> reference" in prompt
    # 动态 HTML 不用 asset 格式
    assert "Dynamic HTML" in prompt
    assert "must use response_format=html, not asset" in prompt
    # 已有资源 id 只能来自 project_resources.assets
    assert "may come only from page_context.project_resources.assets" in prompt
    assert "never invent one" in prompt
    # 与 asset_refs._STRICT_RE 同口径：允许首尾空白，id 最多 10 位。
    assert "surrounding whitespace" in prompt
    assert "10 digits" in prompt
    assert "no larger than 2147483647" in prompt
    # 限制只针对 asset 格式的响应正文；asset.update/delete 仍可引用新 /id。
    assert "response body with response_format=asset cannot reference" in prompt
    assert "may still be used by asset.update or asset.delete" in prompt


def test_planner_prompt_replaces_b_json_template_inside_five_steps():
    """D5：HTML B 模板是替换五步中的 JSON B 模板，不是新增第六步。"""
    from app.services.ai_assistant.v2 import planner as planner_module

    prompt = " ".join(planner_module._PLANNER_SYSTEM.split())
    assert "replace B's JSON response template with exactly one HTML" in prompt
    assert "never add a sixth step" in prompt
    # 旧 JSON A/B 规则保持原文，不被 HTML 规则覆盖。
    assert "B's upstream-backed JSON body can be omitted" in prompt


def test_api_example_create_description_marks_asset_as_static_only():
    definition = _definition(build_registry(None, None), "api_example.create")
    assert "asset is not supported here" not in definition.description
    assert "response_format=asset" in definition.description
    assert "asset:<positive integer>" in definition.description
    assert "no upstream_api_id" in definition.description
    # 与 asset_refs._STRICT_RE 同口径：允许首尾空白（10 位上限留在手册/提示词里）。
    assert "surrounding whitespace" in definition.description
    assert "no larger than 2147483647" in definition.description
    # registry.ToolDefinition 的上限是 1000；留出余量，避免下次加一句就炸。
    assert len(definition.description) <= 950
