"""Task 1: 文本正文里的上游绑定必须保留原文，且引用只认受限占位符。"""
from __future__ import annotations

import json
import uuid

import pytest
from pydantic import ValidationError

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.tools import (
    TemplateCreateInput,
    build_registry,
)

STEP_ID = "create_api_a"
TYPED_REF = {"$ref": "step_output", "step_id": STEP_ID, "path": "/id"}
PLACEHOLDER = "__step_output__:create_api_a:/id"


def _plan_input(*, response_format: str, body: str | None) -> dict:
    data = {
        "api_id": {"$ref": "step_output", "step_id": "create_api_b", "path": "/id"},
        "response_format": response_format,
        "upstream_api_id": dict(TYPED_REF),
        "upstream_response_field": "username",
    }
    if body is not None:
        data["response_body"] = body
    return data


def _body(fmt: str, *, marker: str = PLACEHOLDER) -> str:
    expr = "${default(upstream.api[" + marker + "].body.username, '访客')}"
    return {"html": "<html><body>", "xml": "<user>", "text": "账号 "}[fmt] + expr + {
        "html": "</body></html>", "xml": "</user>", "text": " 已注销",
    }[fmt]


@pytest.mark.parametrize("response_format", ["json", "xml", "html", "text"])
def test_explicit_text_body_with_typed_upstream_placeholder_is_accepted(
    response_format: str,
):
    body = json.dumps({"username": "${default(upstream.api[" + PLACEHOLDER + "].body.username, '访客')}"}, ensure_ascii=False) if response_format == "json" else _body(response_format)
    data = TemplateCreateInput.model_validate(
        _plan_input(response_format=response_format, body=body)
    )
    assert data.response_body == body
    assert data.upstream_api_id.step_id == STEP_ID
    assert data.upstream_api_id.path == "/id"


@pytest.mark.parametrize("response_format", ["xml", "html", "text"])
async def test_create_template_keeps_text_body_and_replaces_only_bound_placeholder(
    session, response_format: str,
):
    user, project, source_api, target_api, registry = await _seed(session)
    original = _body(response_format)
    expected = original.replace(PLACEHOLDER, str(source_api.id))
    data = TemplateCreateInput.model_validate({
        **_plan_input(response_format=response_format, body=original),
        "api_id": target_api.id,
        "upstream_api_id": source_api.id,
    })

    result = await registry.get("api_example.create").executor(data)

    assert result["response_body"] == expected
    assert "__step_output__" not in result["response_body"]
    row = await session.get(ApiExample, result["id"])
    assert row.response_body == expected
    assert row.response_format == response_format
    assert row.upstream_refs == [{"kind": "api", "id": source_api.id}]
    assert "username" in expected and "访客" in expected
    assert _body(response_format).replace(PLACEHOLDER, "__step_output__:other:/id") not in expected
    assert user.id == project.owner_id


async def test_create_template_without_body_preserves_legacy_generated_json(session):
    _, _, source_api, target_api, registry = await _seed(session)
    data = TemplateCreateInput.model_validate({
        "api_id": target_api.id, "response_format": "json",
        "upstream_api_id": source_api.id, "upstream_response_field": "username",
    })

    result = await registry.get("api_example.create").executor(data)

    assert json.loads(result["response_body"]) == {
        "username": "${upstream.api[" + str(source_api.id) + "].body.username}"
    }


async def test_create_template_keeps_explicit_json_body_with_bound_reference(session):
    _, _, source_api, target_api, registry = await _seed(session)
    body = json.dumps({
        "profile": {"name": "${default(upstream.api[" + PLACEHOLDER + "].body.username, '访客')}"},
        "note": "upstream.username 与字面量都不应被替换",
    }, ensure_ascii=False)
    data = TemplateCreateInput.model_validate({
        **_plan_input(response_format="json", body=body),
        "api_id": target_api.id,
        "upstream_api_id": source_api.id,
    })

    result = await registry.get("api_example.create").executor(data)

    assert result["response_body"] == body.replace(PLACEHOLDER, str(source_api.id))
    assert "note" in json.loads(result["response_body"])


def test_asset_format_with_upstream_is_rejected():
    with pytest.raises(ValidationError, match="unsupported response format"):
        TemplateCreateInput.model_validate(
            _plan_input(response_format="asset", body="asset:1")
        )


@pytest.mark.parametrize(
    "body",
    [
        "<html><body>hello</body></html>",
        "<html>${default(upstream.api[__step_output__:other:/id].body.username, '访客')}</html>",
        "<html>${default(upstream.api[__step_output__:create_api_a:/name].body.username, '访客')}</html>",
        "<html>${default(upstream.api[12].body.username, '访客')}</html>",
        "<html>${default(upstream.api[__step_output__:create_api_a:/id].body.username, '访客')}"
        "${default(upstream.api[__step_output__:create_api_a:/id].body.username, '访客')}</html>",
        "<html>${default(upstream.api[__step_output__:create_api_a:/id].body.email, '访客')}</html>",
        "<html>${default(upstream.api[__step_output__:create_api_a:/id].body.username, '访客')}"
        "${upstream.api[99].body.x}</html>",
        "<html>${default(upstream.api[__step_output__:create_api_a:/id].body.username, '访客')}"
        + "${" * 5000,
    ],
)
def test_malformed_or_unbound_plan_reference_is_invalid(body: str):
    with pytest.raises(ValidationError, match="restricted upstream placeholder"):
        TemplateCreateInput.model_validate(
            _plan_input(response_format="html", body=body)
        )


def test_plan_supplied_numeric_reference_is_rejected():
    """计划期只认受限占位符；字面量数字 id 引用是 spec §1 禁止的形态。

    「已解析 int + 数字引用」不是计划输入：执行期由 workflow 解析 typed
    引用，正文里的 `__step_output__` 标记会被 `_capture_upstream_ref`
    还原成 pattern。允许字面量形态会让计划绕过「唯一受限占位符 +
    default('访客') + 字段匹配」三项判据（challenger P2-1）。
    """
    with pytest.raises(ValidationError, match="literal upstream reference"):
        TemplateCreateInput.model_validate({
            **_plan_input(
                response_format="json",
                body=json.dumps({"username": "${upstream.api[12].body.username}"}),
            ),
            "upstream_api_id": 12,
        })


def test_plan_supplied_numeric_reference_with_other_id_is_also_rejected():
    with pytest.raises(ValidationError, match="literal upstream reference"):
        TemplateCreateInput.model_validate({
            **_plan_input(
                response_format="html",
                body="<html>${upstream.api[99].body.username}</html>",
            ),
            "upstream_api_id": 12,
        })


@pytest.mark.parametrize("response_format", ["html", "xml", "text"])
@pytest.mark.parametrize("body", [None, ""])
def test_non_json_upstream_template_requires_explicit_body(
    response_format: str, body: str | None,
):
    """非 JSON 格式没有「自动生成模板」的兜底语义，省略正文必须计划期拒绝。

    否则执行器会生成 legacy JSON 表达式却沿用 html/xml/text 格式，
    上游快照缺失时兜底 `访客` 根本无法生效（challenger P1-1）。
    """
    with pytest.raises(ValidationError, match="non-JSON"):
        TemplateCreateInput.model_validate(
            _plan_input(response_format=response_format, body=body)
        )


def test_typed_upstream_reference_path_must_be_id():
    """上游绑定只能是 `<step>:/id`；`/project_id` 会静默绑到错误接口。"""
    with pytest.raises(ValidationError, match="/id"):
        TemplateCreateInput.model_validate({
            **_plan_input(
                response_format="html",
                body="<html>${default(upstream.api[__step_output__:create_api_a:/project_id].body.username, '访客')}</html>",
            ),
            "upstream_api_id": {
                "$ref": "step_output", "step_id": "create_api_a", "path": "/project_id",
            },
        })


async def test_executor_rejects_plan_supplied_numeric_reference(session):
    """执行器防御层：绕过模型校验的「int id + 数字引用」也不能落库。

    公开路径先被模型校验器拒绝；这里用 `model_construct` 模拟校验被绕过，
    钉住执行器自身的 `upstream_ref_pattern is None` 拒绝分支。
    """
    from app.services.ai_assistant.v2.workflow import WorkflowError

    _, _, source_api, target_api, registry = await _seed(session)
    body = json.dumps({"username": f"${{upstream.api[{source_api.id}].body.username}}"})
    data = TemplateCreateInput.model_construct(
        api_id=target_api.id,
        response_format="json",
        upstream_api_id=source_api.id,
        upstream_response_field="username",
        response_body=body,
    )
    assert data.upstream_ref_pattern is None

    with pytest.raises(WorkflowError, match="invalid_input"):
        await registry.get("api_example.create").executor(data)


async def _seed(session):
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"up-{suffix}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=f"up-{suffix}", name="上游项目", owner_id=user.id)
    session.add(project)
    await session.flush()
    source_api = Api(project_id=project.id, method="GET", path="/a", name="A")
    target_api = Api(project_id=project.id, method="GET", path="/b", name="B")
    session.add_all([source_api, target_api])
    await session.commit()
    await session.refresh(source_api)
    await session.refresh(target_api)
    return user, project, source_api, target_api, build_registry(session, user)


@pytest.mark.parametrize(
    "body",
    [
        "<html>${default(upstream.api[__step_output__:create_api_a:/id].body.username, '访客')}"
        "${upstream.api[12].body.x}</html>",
        "<html>${default(upstream.api[__step_output__:create_api_a:/id].body.username, '访客')}"
        + "${" * 5000,
    ],
)
async def test_executor_rejects_unbound_or_torn_reference(session, body: str):
    from app.services.ai_assistant.v2.workflow import WorkflowError

    _, _, source_api, target_api, registry = await _seed(session)
    with pytest.raises((ValidationError, WorkflowError)) as exc:
        data = TemplateCreateInput.model_validate({
            **_plan_input(response_format="html", body=body),
            "api_id": target_api.id,
            "upstream_api_id": source_api.id,
        })
        await registry.get("api_example.create").executor(data)
    assert "<html>" not in str(exc.value)


async def test_executor_requires_upstream_api_in_same_project(session):
    user, _, source_api, target_api, registry = await _seed(session)
    other_project = Project(code=f"up-other-{uuid.uuid4().hex[:8]}", name="其他项目", owner_id=user.id)
    session.add(other_project)
    await session.flush()
    source_api.project_id = other_project.id
    await session.commit()
    data = TemplateCreateInput.model_validate({
        **_plan_input(response_format="html", body=_body("html")),
        "api_id": target_api.id,
        "upstream_api_id": source_api.id,
    })

    with pytest.raises(ValueError, match="upstream_api_must_belong_to_same_project"):
        await registry.get("api_example.create").executor(data)


def test_tool_description_documents_text_body_contract():
    definition = build_registry(None, None).get("api_example.create")
    assert "response_format in {json, xml, html, text}" in definition.description
    assert "upstream.api[__step_output__:<step_id>:/id]" in definition.description
    assert "X-Mock-Session" in definition.description


def test_every_text_format_without_upstream_still_accepts_plain_body():
    for response_format in ["json", "xml", "html", "text"]:
        body = "{}" if response_format == "json" else "plain body"
        data = TemplateCreateInput.model_validate({
            "api_id": 1, "response_format": response_format, "response_body": body,
        })
        assert data.response_body == body
