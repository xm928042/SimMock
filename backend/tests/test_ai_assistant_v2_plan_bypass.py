"""/v2/plan 0 步旁路（spec §5.7-2）。

0 步 plan（is_empty：无步骤且无必需澄清）不应在会话里留下任何持久化痕迹：
不建 AIWorkflowTask、不写 AIMessage；task 返回 None，conversation_id 仍返回。
有步 plan 行为与现状完全一致（回归钉）。
"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_conversation import AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.models.ai_config import AIConfig
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    import app.config as config_mod

    for key in ("SIMMOCK_AI_BASE_URL", "SIMMOCK_AI_API_KEY", "SIMMOCK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()
    yield
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    # Task 4：/v2/plan 从服务端 DB 快照读权限；本文件测 0 步旁路/目标守卫，
    # 不是权限拒绝，显式四项全开以保持 baseline 语义。
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user


def _personal(owner: User, name: str, model: str = "m1") -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model=model,
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


_ZERO_STEPS_PLAN = """{
  "plan_version": "2",
  "goal": "Explain response templates",
  "summary": "This is a capability question; no tool is needed.",
  "steps": [],
  "clarifications": []
}"""

# 0 步但带必填澄清（LLM 不完全遵守 prompt 规则 9 时的形态）：is_empty=False
# （contracts.py: needs_input=True），旁路**不**触发，必须落库为
# needs_clarification 任务——否则澄清问题在服务端无处持久化。
_ZERO_STEPS_WITH_CLARIFICATION_PLAN = """{
  "plan_version": "2",
  "goal": "Create a project",
  "summary": "Need the project name first.",
  "steps": [],
  "clarifications": [{
    "key": "project_name", "prompt": "项目叫什么名字？", "required": true,
    "step_id": null, "field_path": null, "reason": "missing info"
  }]
}"""

_ONE_STEP_PLAN = """{
  "plan_version": "2",
  "goal": "Create a project",
  "summary": "Create one project.",
  "steps": [{
    "step_id": "make_project", "tool": "project.create", "title": "Create project",
    "input": {"name": "probe", "code": "probe"},
    "depends_on": []
  }],
  "clarifications": []
}"""


async def test_v2_plan_zero_steps_skips_persistence(session, monkeypatch):
    """0 步 plan：不建任务、不写消息，task=None，会话仍存在。"""
    user = await _user(session, "bp1")
    session.add(_personal(user, "bp1-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _ZERO_STEPS_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "什么是响应模板？", "locale": "zh-CN"},
            headers=_bearer("bp1"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None, data
    assert isinstance(data["conversation_id"], int)
    conv_id = data["conversation_id"]

    rows = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert rows == [], f"0 步 plan 不应建任务，得到 {len(rows)} 行"
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id),
    )).scalars().all()
    assert msgs == [], f"0 步 plan 不应写消息，得到 {len(msgs)} 行"


async def test_v2_plan_with_steps_still_persists(session, monkeypatch):
    """有步 plan：行为与现状完全一致（回归钉）。"""
    user = await _user(session, "bp2")
    session.add(_personal(user, "bp2-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _ONE_STEP_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "创建一个项目 probe", "locale": "zh-CN"},
            headers=_bearer("bp2"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    task = data["task"]
    assert isinstance(task["id"], int)
    conv_id = data["conversation_id"]

    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert len(tasks) == 1, f"有步 plan 应建 1 个任务，得到 {len(tasks)}"
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id),
    )).scalars().all()
    assert len(msgs) == 2, f"有步 plan 应写 2 条消息（user+摘要），得到 {len(msgs)}"


async def test_v2_plan_zero_steps_with_unanswerable_required_clarification_skips(
    session, monkeypatch,
):
    """0 步 + 任务级必答：不得落库成 needs_clarification 死任务。

    审计 P1（2026-11-20）：任务级问题没有 ``step_id``/``field_path``，
    ``/clarifications`` 无处写入，提交必定 400；若仍按 ``needs_input`` 落库，
    任务永远停在 needs_clarification。现在只有「可回答」的必答问题才算输入门，
    问题本身通过 ``boundary`` 展示给用户，由用户下一条消息继续。
    """
    user = await _user(session, "bp3")
    session.add(_personal(user, "bp3-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _ZERO_STEPS_WITH_CLARIFICATION_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我建个项目", "locale": "zh-CN"},
            headers=_bearer("bp3"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None, "不可回答的任务级必答不能持久化成任务"
    assert data["boundary"] == "项目叫什么名字？"
    assert data["plan"]["clarifications"][0]["key"] == "project_name"
    conv_id = data["conversation_id"]

    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert tasks == [], f"0 步 plan 不应建任务，得到 {len(tasks)} 行"
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id),
    )).scalars().all()
    assert msgs == [], f"0 步 plan 不应写消息，得到 {len(msgs)} 行"


_REJECTED_PROJECT_CREATE_WITH_TASK_QUESTION = """{
  "plan_version": "2",
  "goal": "Create an API",
  "summary": "Proposed task",
  "steps": [{
    "step_id": "unexpected_project", "tool": "project.create",
    "title": "Create project",
    "input": {"code": "unexpected", "name": "demo"},
    "depends_on": []
  }],
  "clarifications": [{
    "key": "task.confirm", "prompt": "Confirm scope?", "required": true
  }]
}"""


async def test_v2_plan_rejected_project_create_with_task_question_skips(
    session, monkeypatch,
):
    """审计 P1 原场景：闸门清空 project.create 步骤后，模型的任务级必答
    问题不能再把任务钉死在 needs_clarification（回答端点 400）。"""
    user = await _user(session, "bp4")
    session.add(_personal(user, "bp4-cfg"))
    await session.commit()
    project = Project(code="bp4", name="bp4", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)

    async def fake_llm(settings, messages):
        return _REJECTED_PROJECT_CREATE_WITH_TASK_QUESTION

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "帮我创建一个接口",
                "project_id": project.id,
                "context": {
                    "route": f"/projects/{project.id}/workbench",
                    "project_id": project.id,
                },
            },
            headers=_bearer("bp4"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None, data.get("task")
    assert data["plan"]["steps"] == []
    assert data["boundary"], "project.selection 追问必须到达用户"
    conv_id = data["conversation_id"]

    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert tasks == []


async def test_v2_plan_injects_project_resources_without_secret_values(session, monkeypatch):
    """数据源/变量清单由服务端注入；变量值永不进提示词；前端伪造被丢弃。"""
    import json

    from app.models.asset import Asset
    from app.models.bank_variable import BankVariable
    from app.models.data_source import DataSource
    from app.models.project import Project

    user = await _user(session, "bp-res")
    session.add(_personal(user, "bp-res-cfg"))
    project = Project(code="bp-res", name="bp-res", owner_id=user.id)
    session.add(project)
    await session.flush()
    ds = DataSource(
        project_id=project.id, name="dev", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="demo", username="reader", password_enc="enc",
    )
    var = BankVariable(
        project_id=project.id, name="token", value="TOPSECRET",
        scope="global", api_id=None,
    )
    asset = Asset(
        project_id=project.id, kind="upload", name="pic", mime="image/png",
        filename="pic.png", size_bytes=3, content_b64="AAAA",
        delivery="attachment",
    )
    session.add_all([ds, var, asset])
    await session.commit()

    captured = {}

    async def fake_llm(settings, messages):
        captured["messages"] = messages
        return _ZERO_STEPS_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "把全局变量 token 改成新值",
                "project_id": project.id,
                "locale": "zh-CN",
                # 前端伪造的资源清单必须被 _safe_assistant_context 白名单丢掉，
                # 不能覆盖服务端查库结果；页面/浮层标识以 items 条目携带。
                "context": {
                    "items": [
                        {"client_id": "c1", "kind": "page", "key": "workbench-vars"},
                        {"client_id": "c2", "kind": "overlay", "key": "variable-edit"},
                    ],
                    "project_resources": {
                        "variables": [{"id": 999, "name": "evil"}],
                        "datasources": [{"id": 999, "name": "evil"}],
                    },
                },
            },
            headers=_bearer("bp-res"),
        )
    assert response.status_code == 200, response.text[:500]
    system_prompt = captured["messages"][0]
    user_message = captured["messages"][1]
    payload = json.loads(user_message["content"].split("\n", 1)[1])
    page_items = {
        item.get("key"): item for item in payload["page_context"].get("items", [])
    }
    assert "c1" in {i["client_id"] for i in payload["page_context"].get("items", [])}
    assert page_items.get("workbench-vars", {}).get("kind") == "page"
    assert page_items.get("variable-edit", {}).get("kind") == "overlay"
    resources = payload["page_context"]["project_resources"]
    assert resources["datasources"] == [
        {"id": ds.id, "name": "dev", "db_type": "mysql"},
    ]
    # 7 个 update 目标的服务端版本：只多一个 version 字段，其余形状不变。
    assert resources["project"]["id"] == project.id
    assert isinstance(resources["project"]["version"], str)
    assert {
        k: v for k, v in resources["variables"][0].items() if k != "version"
    } == {"id": var.id, "name": "token", "scope": "global", "api_id": None}
    assert isinstance(resources["variables"][0]["version"], str)
    assert {
        k: v for k, v in resources["assets"][0].items() if k != "version"
    } == {"id": asset.id, "name": "pic", "kind": "upload", "mime": "image/png"}
    assert isinstance(resources["assets"][0]["version"], str)
    assert "TOPSECRET" not in user_message["content"]
    assert "TOPSECRET" not in system_prompt["content"]


# ---------------------------------------------------------------------------
# Task 7 目标守卫（allowed_api_ids）集成钉：HTTP 层闭环
# ---------------------------------------------------------------------------

_API_STEP_WITH_INVENTED_ID_PLAN = """{
  "plan_version": "2",
  "goal": "Create a template for an API outside context",
  "summary": "Create a template on api 999.",
  "steps": [{
    "step_id": "touch_api", "tool": "api_example.create", "title": "Add template",
    "input": {"api_id": 999, "name": "t", "response_body": "{}"},
    "depends_on": []
  }],
  "clarifications": []
}"""


async def test_v2_plan_invented_api_id_blocks_task(session, monkeypatch):
    """步骤里凭空编 api_id（不在托盘/上下文）→ 计划 blocked，任务持久化为 blocked。

    守卫在 registry.review：issue=api_reference_outside_context（blocking）。
    """
    user = await _user(session, "bp7")
    session.add(_personal(user, "bp7-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _API_STEP_WITH_INVENTED_ID_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "把 999 号接口改名为 renamed", "locale": "zh-CN"},
            headers=_bearer("bp7"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is not None
    assert data["task"]["status"] == "blocked", data["task"]
    codes = [issue["code"] for issue in data["issues"]]
    assert "api_reference_outside_context" in codes, data["issues"]


_EXAMPLE_REF_PLAN = """{
  "plan_version": "2",
  "goal": "Create template on example of an in-context API",
  "summary": "Add a template using the attached API's example.",
  "steps": [{
    "step_id": "touch_ex", "tool": "api_example.create", "title": "Add template",
    "input": {"example_id": 424242, "name": "t", "response_body": "{}"},
    "depends_on": []
  }],
  "clarifications": []
}"""


async def test_v2_plan_example_id_outside_allowed_blocks(session, monkeypatch):
    """example_id 字面量不在 bundle 示例集合 → 守卫拦截（example_to_api 通道）。

    集成钉：allowed_api_ids 装的是 api id；example_id=424242 谁的项目都不属于，
    example 通道必须把它拦下来（否则 example_id 成为绕过 api_id 守卫的旁门）。
    """
    user = await _user(session, "bp8")
    session.add(_personal(user, "bp8-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _EXAMPLE_REF_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "在示例 424242 上加一个模板",
                "locale": "zh-CN",
                "context": {"items": [
                    {"client_id": "c1", "kind": "page", "key": "workbench-api"},
                ]},
            },
            headers=_bearer("bp8"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"]["status"] == "blocked", data["task"]
    codes = [issue["code"] for issue in data["issues"]]
    assert "api_reference_outside_context" in codes, data["issues"]


async def test_v2_plan_example_id_inside_bundle_passes(session, monkeypatch):
    """example_id 在托盘接口的 bundle 示例集合内 → 守卫放行（正例钉）。

    example_to_api 通道的变异验证依赖此用例：删掉「example id 并入 allowed」
    后，合法的 example_id 字面量会被误拦（此测试转红）。
    """
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.project import Project

    user = await _user(session, "bp9")
    session.add(_personal(user, "bp9-cfg"))
    project = Project(code="bp9-p", name="bp9-p", owner_id=user.id, is_public=True)
    session.add(project)
    await session.commit()
    api = Api(project_id=project.id, method="GET", path="/orders", name="/orders")
    session.add(api)
    await session.commit()
    ex = ApiExample(api_id=api.id, name="默认响应", status_code=200, response_body="{}")
    session.add(ex)
    await session.commit()

    async def fake_llm(settings, messages):
        return json.dumps({
            "plan_version": "2", "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "touch_ex", "tool": "api_example.create",
                "title": "Add template",
                # api_id 合法（托盘条目）+ example_id 乱写但恰好指向该接口
                # 的默认示例——example_to_api 通道应解析放行。
                "input": {"api_id": api.id, "example_id": ex.id,
                          "name": "t", "response_body": "{}"},
                "depends_on": [],
            }],
            "clarifications": [],
        })

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "在这个接口的默认示例上加模板",
                "locale": "zh-CN",
                "context": {
                    "project_id": project.id,
                    "items": [
                        {"client_id": "c1", "kind": "api", "id": api.id},
                    ],
                },
            },
            headers=_bearer("bp9"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    codes = [issue["code"] for issue in data["issues"]]
    assert "api_reference_outside_context" not in codes, data["issues"]


async def test_v2_plan_page_state_api_and_example_are_in_context(
    session, monkeypatch,
):
    """当前页面（示例编辑器）的 api/example 属于可信上下文，不该被守卫拦。

    复现：用户没把接口加进托盘，只停留在该接口的响应模板编辑页；规划器按
    prompt 规则 2b/4 用 page_state.api_id/example_id 填步骤输入，守卫却只
    认托盘 items，于是合法目标被判 ``api_reference_outside_context``。
    """
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.project import Project

    user = await _user(session, "bp10")
    session.add(_personal(user, "bp10-cfg"))
    project = Project(code="bp10-p", name="bp10-p", owner_id=user.id, is_public=True)
    session.add(project)
    await session.commit()
    api = Api(project_id=project.id, method="GET", path="/orders", name="/orders")
    session.add(api)
    await session.commit()
    ex = ApiExample(api_id=api.id, name="默认响应", status_code=200, response_body="{}")
    session.add(ex)
    await session.commit()

    captured: dict = {}

    async def fake_llm(settings, messages):
        captured["messages"] = messages
        return json.dumps({
            "plan_version": "2", "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "update_example_body",
                "tool": "api_example.update",
                "title": "为当前响应模板填入示例内容",
                "input": {
                    "api_id": api.id, "example_id": ex.id,
                    "response_body": "{\"ok\": true}",
                },
                "depends_on": [],
            }],
            "clarifications": [],
        })

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "试一试将这个模板预览有内容",
                "locale": "zh-CN",
                "context": {"project_id": project.id},
                "page_state": {
                    "kind": "example_editor",
                    "page_token": "",
                    "project_id": project.id,
                    "api_id": api.id,
                    "example_id": ex.id,
                    "response_format": "json",
                    "current_body": "",
                    "sample_vars": {},
                    "readonly": False,
                },
            },
            headers=_bearer("bp10"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is not None, data
    codes = [issue["code"] for issue in data["issues"]]
    assert "api_reference_outside_context" not in codes, data["issues"]
    assert data["task"]["status"] != "blocked", data["task"]
    # 守卫放行的页面 id 必须真的进入规划器提示词（否则模型只能猜）
    payload = json.loads(captured["messages"][-1]["content"].split("\n", 1)[1])
    page_scope = payload["page_context"]["project_resources"]["page_scope"]
    assert page_scope["api"]["id"] == api.id
    assert isinstance(page_scope["api"]["version"], str)
    assert page_scope["example"]["id"] == ex.id
    assert page_scope["example"]["name"] == "默认响应"
    assert isinstance(page_scope["example"]["version"], str)


async def test_v2_plan_page_state_api_without_example_is_in_context(
    session, monkeypatch,
):
    """页面只带 api_id 时也必须放行——不能靠 example 映射间接兜底。

    上一条测试同时传 example_id，``example_to_api`` 会把 api 带进白名单，
    从而掩盖「page_api_ids 没合并」的缺陷；本用例只引用 api_id。
    """
    from app.models.api import Api
    from app.models.project import Project

    user = await _user(session, "bp11")
    session.add(_personal(user, "bp11-cfg"))
    project = Project(code="bp11-p", name="bp11-p", owner_id=user.id, is_public=True)
    session.add(project)
    await session.commit()
    api = Api(project_id=project.id, method="GET", path="/no-example", name="ne")
    session.add(api)
    await session.commit()

    async def fake_llm(settings, messages):
        return json.dumps({
            "plan_version": "2", "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "create_example",
                "tool": "api_example.create",
                "title": "为当前接口新建响应模板",
                "input": {"api_id": api.id, "response_body": "{\"ok\": true}"},
                "depends_on": [],
            }],
            "clarifications": [],
        })

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "给当前接口新建一个响应模板",
                "locale": "zh-CN",
                "context": {"project_id": project.id},
                "page_state": {
                    "kind": "example_editor",
                    "page_token": "",
                    "project_id": project.id,
                    "api_id": api.id,
                    "example_id": None,
                    "response_format": "json",
                    "current_body": "",
                    "sample_vars": {},
                    "readonly": False,
                },
            },
            headers=_bearer("bp11"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is not None, data
    codes = [issue["code"] for issue in data["issues"]]
    assert "api_reference_outside_context" not in codes, data["issues"]
    assert data["task"]["status"] != "blocked", data["task"]


_STEP_QUESTION_WITHOUT_PROJECT_SOURCE = """{
  "plan_version": "2",
  "goal": "给接口改名",
  "summary": "需要知道接口",
  "steps": [{
    "step_id": "s1", "tool": "api.update", "title": "更新接口",
    "input": {}, "depends_on": []
  }],
  "clarifications": [{
    "key": "which_api", "prompt": "要改哪个接口？", "required": true,
    "step_id": "s1", "field_path": "input.api_id"
  }]
}"""


async def test_v2_plan_step_question_without_answerable_dependency_skips(
    session, monkeypatch,
):
    """审计 P1（2026-11-20）：步骤级必答也可能无法回答。

    模型只问了 ``api_id``，却没问 ``project_id``，任务也没有项目——候选
    下拉查不到项目、``/clarifications`` 也没有补项目的入口。这类问题必须
    走 boundary 追问，不能落库成 needs_clarification 死任务。
    """
    user = await _user(session, "bp12")
    session.add(_personal(user, "bp12-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _STEP_QUESTION_WITHOUT_PROJECT_SOURCE

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我改个接口名", "locale": "zh-CN"},
            headers=_bearer("bp12"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None, data.get("task")
    assert data["boundary"] == "要改哪个接口？"
    conv_id = data["conversation_id"]
    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert tasks == [], f"不可回答的步骤级必答不能落库，得到 {len(tasks)} 行"


async def test_v2_plan_step_question_with_project_question_still_persists(
    session, monkeypatch,
):
    """计划同时问了 project_id 时依赖可满足：保持落库为澄清任务（回归钉）。"""
    plan = """{
      "plan_version": "2",
      "goal": "建接口",
      "summary": "需要项目",
      "steps": [{
        "step_id": "s1", "tool": "api.create", "title": "建接口",
        "input": {"method": "GET", "path": "/x", "name": "x"},
        "depends_on": []
      }],
      "clarifications": [
        {"key": "which_project", "prompt": "哪个项目？", "required": true,
         "step_id": "s1", "field_path": "input.project_id"}
      ]
    }"""
    user = await _user(session, "bp13")
    session.add(_personal(user, "bp13-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return plan

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我改个接口名", "locale": "zh-CN"},
            headers=_bearer("bp13"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is not None, data
    assert data["task"]["status"] == "needs_clarification"
