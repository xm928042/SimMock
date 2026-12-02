"""/v2/plan 默认项目名/代码（Task 3）。

三条边界：
1. 身份生成必须确定：固定 UTC 时间 → 固定 name/code；同秒冲突依次 -2/-3。
2. 用户显式提供的 name/code 优先，服务端只补空字段。
3. 只有「新建项目」意图 + 计划缺字段时才 materialize；写回 task.plan_json、
   step.input_json、审批表单与 summary，且不再因 missing_input 落
   needs_clarification。
"""
from __future__ import annotations

import json
import re

import pytest
from datetime import datetime, timezone

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token
from app.services.secret_box import encrypt_secret

CODE_RE = re.compile(r"^[a-zA-Z0-9_-]{3,50}$")
NOW = datetime(2026, 11, 9, 1, 21, 42, tzinfo=timezone.utc)
BASE_CODE = "ai-project-1794187302"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    # m1 的 AI 权限模型是 fail-closed（缺行=全关）；/v2/plan 在规划期就
    # 按权限裁剪步骤，所以正向用例必须显式授予 create。
    session.add(UserAIPermission(user_id=user.id, allow_create=True))
    await session.commit()
    return user


def _personal(owner: User, name: str) -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model="m1",
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


def _plan_payload(*, step_input: dict, summary: str = "Create one project.") -> dict:
    return {
        "plan_version": "2",
        "goal": "Create a project",
        "summary": summary,
        "steps": [{
            "step_id": "make_project", "tool": "project.create",
            "title": "Create project", "input": step_input, "depends_on": [],
        }],
        "clarifications": [],
    }


def _plan_json(*, step_input: dict, summary: str = "Create one project.") -> str:
    return json.dumps(_plan_payload(step_input=step_input, summary=summary))


# ---- 1. 纯函数：确定性与冲突后缀 ----
def test_default_project_identity_is_deterministic():
    from app.services.ai_assistant.v2.planner import _default_project_identity

    identity = _default_project_identity(NOW, set())
    # 横幅里的 code 契约与 ProjectCreateInput 同口径：ASCII + 3–50 位。
    # 先断正则，再断确定值：中文/过短 code 的变异必须在这一行红。
    assert CODE_RE.fullmatch(identity["code"]), identity["code"]
    assert identity == {"name": "AI 项目 20261109-012142", "code": BASE_CODE}


def test_default_project_identity_appends_conflict_suffix():
    from app.services.ai_assistant.v2.planner import _default_project_identity

    assert _default_project_identity(NOW, {BASE_CODE})["code"] == BASE_CODE + "-2"
    assert (
        _default_project_identity(NOW, {BASE_CODE, BASE_CODE + "-2"})["code"]
        == BASE_CODE + "-3"
    )


def test_new_project_intent_requires_verb_before_project():
    """「这个项目新增了什么」不是新建；英文 add ... this project 同理。"""
    from app.services.ai_assistant.v2.planner import _has_new_project_intent

    assert _has_new_project_intent("帮我创建一个新项目")
    assert _has_new_project_intent("create a new project for me")
    assert not _has_new_project_intent("这个项目新增了哪些接口？")
    assert not _has_new_project_intent("add two APIs to this project")
    assert not _has_new_project_intent("update this project description")


def test_new_project_intent_accepts_named_project_phrasings():
    """「新建一个叫 X 的项目」等自然语序必须命中，否则默认身份不注入。"""
    from app.services.ai_assistant.v2.planner import _has_new_project_intent

    assert _has_new_project_intent("帮我新建一个叫测试的项目")
    assert _has_new_project_intent("新建名叫测试的项目")
    assert _has_new_project_intent("创建个名为 Demo 的项目")
    # 仍不把「给已有项目加接口」误判为新建。
    assert not _has_new_project_intent("给这个项目新增一个接口")
    assert not _has_new_project_intent("在这个项目里创建一个接口")


def test_materialize_keeps_explicit_name_and_code():
    """用户/模型给出的非空字段优先；服务端只补缺的，不改写已有值。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.planner import materialize_default_project_identity

    plan = TaskPlan.model_validate(_plan_payload(
        step_input={"name": "用户项目", "code": "user-code"},
    ))
    out = materialize_default_project_identity(
        plan, now=NOW, existing_codes=set(),
    )
    assert out.steps[0].input == {"name": "用户项目", "code": "user-code"}


def test_materialize_fills_only_missing_field():
    """只缺 code 时 name 不得被默认值覆盖，反之亦然。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.planner import materialize_default_project_identity

    plan = TaskPlan.model_validate(_plan_payload(step_input={"name": "用户项目"}))
    out = materialize_default_project_identity(
        plan, now=NOW, existing_codes=set(),
    )
    assert out.steps[0].input["name"] == "用户项目"
    assert out.steps[0].input["code"] == BASE_CODE
    # summary 只列真正补上的字段，不能声称默认名也生成了。
    assert BASE_CODE in out.summary
    assert "AI 项目 20261109-012142" not in out.summary


def test_materialize_avoids_explicit_code_elsewhere_in_same_plan():
    """同一计划后面的步骤显式占用 base code 时，前面缺省步骤必须避开。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.planner import materialize_default_project_identity

    payload = _plan_payload(step_input={"name": "缺省项目"})
    payload["steps"].append({
        "step_id": "make_project_explicit", "tool": "project.create",
        "title": "Create explicit project",
        "input": {"name": "显式项目", "code": BASE_CODE},
        "depends_on": [],
    })
    plan = TaskPlan.model_validate(payload)
    out = materialize_default_project_identity(
        plan, now=NOW, existing_codes=set(),
    )
    assert out.steps[0].input["code"] == BASE_CODE + "-2"
    assert out.steps[1].input["code"] == BASE_CODE


def test_materialize_drops_clarifications_for_fields_it_filled():
    """模型若仍为 name/code 提问，默认值已填上后必须移除这些必答澄清；
    否则 create_task 仍会写 needs_clarification。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.planner import materialize_default_project_identity

    payload = _plan_payload(step_input={})
    payload["clarifications"] = [
        {
            "key": "make_project.name", "prompt": "项目名称？",
            "required": True, "step_id": "make_project",
            "field_path": "input.name",
        },
        {
            "key": "make_project.code", "prompt": "项目代码？",
            "required": True, "step_id": "make_project",
            "field_path": "input.code",
        },
    ]
    plan = TaskPlan.model_validate(payload)
    out = materialize_default_project_identity(
        plan, now=NOW, existing_codes=set(),
    )
    assert out.steps[0].input["name"] == "AI 项目 20261109-012142"
    assert out.steps[0].input["code"] == BASE_CODE
    assert out.clarifications == []


def test_materialize_drops_targetless_clarifications_for_filled_fields():
    """模型可能只给 key、不给 field_path；澄清端点拒绝无 input target 的
    答案，这类必答澄清若留下会让任务永远卡在 needs_clarification。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.planner import materialize_default_project_identity

    payload = _plan_payload(step_input={})
    payload["clarifications"] = [
        {
            "key": "make_project.name", "prompt": "项目名称？",
            "required": True, "step_id": "make_project",
        },
        {
            "key": "make_project.project_code", "prompt": "项目代码？",
            "required": True, "step_id": "make_project",
        },
        {
            "key": "make_project.description", "prompt": "项目描述？",
            "required": True, "step_id": "make_project",
        },
    ]
    plan = TaskPlan.model_validate(payload)
    out = materialize_default_project_identity(
        plan, now=NOW, existing_codes=set(),
    )
    assert out.steps[0].input["name"] == "AI 项目 20261109-012142"
    assert out.steps[0].input["code"] == BASE_CODE
    # 只移除与已填字段相关的澄清；无关必答问题必须保留。
    assert [item.key for item in out.clarifications] == ["make_project.description"]


# ---- 2. 路由：默认值写回 plan_json / step 行 / 审批表单 ----
async def test_plan_materializes_default_project_identity(session, monkeypatch):
    user = await _user(session, "dp1")
    session.add(_personal(user, "dp1-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan_json(step_input={})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    before = int(datetime.now(timezone.utc).timestamp())
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我新建一个项目", "locale": "zh-CN"},
            headers=_bearer("dp1"),
        )
    after = int(datetime.now(timezone.utc).timestamp())
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    task = data["task"]
    assert task is not None
    assert task["status"] == "awaiting_approval", task["status"]
    assert task["clarifications"] == []
    assert not [
        issue for issue in data["issues"]
        if issue["code"] in {"missing_input", "required_clarification"}
    ], data["issues"]

    plan_input = data["plan"]["steps"][0]["input"]
    assert plan_input == task["plan"]["steps"][0]["input"]
    name = plan_input["name"]
    code = plan_input["code"]
    assert CODE_RE.fullmatch(code), code
    matched = re.fullmatch(r"ai-project-(\d+)", code)
    assert matched is not None, code
    epoch = int(matched.group(1))
    assert before <= epoch <= after, (before, epoch, after)
    assert name == "AI 项目 " + datetime.fromtimestamp(
        epoch, tz=timezone.utc,
    ).strftime("%Y%m%d-%H%M%S")
    # summary 必须列出默认身份，审批人不用猜代码从哪来。
    assert name in task["summary"] and code in task["summary"], task["summary"]

    # 审批表单必须是同一份服务端口径（不是只写提示词/只写 task.plan_json）。
    fields = {
        item["name"]: item["value"]
        for item in task["steps"][0]["form"]["fields"]
    }
    assert fields["name"] == name
    assert fields["code"] == code

    # 执行期读 step 行：input_json 与 plan_json 必须一致，否则审批卡和
    # 执行期会看到两个不同的项目身份。
    task_row = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task["id"]),
    )).scalar_one()
    step_row = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task["id"]),
    )).scalar_one()
    assert task_row.status == "awaiting_approval"
    assert task_row.plan_json["steps"][0]["input"] == plan_input
    assert step_row.input_json == plan_input
    # 规划阶段只生成可见默认值，不能在审批前静默创建项目。
    created = (await session.execute(
        select(Project).where(Project.code == code),
    )).scalar_one_or_none()
    assert created is None


async def test_plan_does_not_inject_defaults_without_create_intent(session, monkeypatch):
    """没有新建项目意图时不得出现 project.create（P0-1 闸门，conv166）。

    期望变更来源：会话 166 + 计划
    docs/superpowers/plans/2026-11-19-ai-context-grounding-fixes.md §2 P0-1。
    旧语义把模型凭空加的 project.create 降级成 needs_clarification 任务——
    用户顺手批准就会静默造出项目；新语义要求**整份拒绝**并追问项目，
    因此不再有 task，而是 0 步回答 + ``project.selection`` 澄清。
    但「拒绝」不能退化成「静默什么都不做」：必须同时有追问文案，
    所以这里同时断言澄清与 summary。
    """
    user = await _user(session, "dp2")
    session.add(_personal(user, "dp2-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan_json(step_input={})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "这个项目新增了哪些接口？", "locale": "zh-CN"},
            headers=_bearer("dp2"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    # 不得出现 project.create：既不能建任务去建项目，也不能留下待批准的步骤。
    assert data.get("task") is None, data.get("task")
    steps = data["plan"].get("steps") or []
    assert all(step.get("tool") != "project.create" for step in steps)
    question = next(
        item for item in data["plan"].get("clarifications") or []
        if item.get("key") == "project.selection"
    )
    assert "项目" in question["prompt"]
    assert "项目" in data["plan"]["summary"]
    # 审计 UX 断点：0 步路径必须把追问放进 boundary —— 前端只对 boundary
    # 分支直接渲染文案；只写在 plan JSON 里的澄清没人消费，追问到不了用户。
    assert data.get("boundary"), data
    assert "项目" in data["boundary"]


async def test_negated_project_creation_still_hits_gate(session, monkeypatch):
    """审计 F2：「不要新建项目」不得因命中子串而关掉闸门（conv166 原话语境）。

    `_has_new_project_intent`（宽松提示）会对这句话返回 True；闸门绕过只认
    `_is_explicit_project_creation_command` 的整句命令。这里走真实路由，
    断言 task=None、无 project.create、boundary 追问仍在。
    """
    user = await _user(session, "dp3")
    session.add(_personal(user, "dp3-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan_json(step_input={})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "不要新建项目，在项目 X 里创建接口",
                "locale": "zh-CN",
            },
            headers=_bearer("dp3"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data.get("task") is None, data.get("task")
    steps = data["plan"].get("steps") or []
    assert all(step.get("tool") != "project.create" for step in steps)
    assert "项目" in (data.get("boundary") or "")


async def test_project_context_does_not_bypass_gate(session, monkeypatch):
    """P1-02（GPT 审计）：有项目上下文也不能放行模型擅自加的 project.create。

    场景：用户在项目里说「增加一个接口」。旧闸门因 has_project_context=True
    直接放行，模型顺手建出一个新项目；新语义只认用户原句是否整句新建命令。
    """
    user = await _user(session, "dp4")
    session.add(_personal(user, "dp4-cfg"))
    await session.commit()
    project = Project(code="dp4-project", name="dp4", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)

    async def fake_llm(settings, messages):
        return _plan_json(step_input={})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "给当前项目增加一个接口",
                "locale": "zh-CN",
                "project_id": project.id,
                "context": {
                    "project_id": project.id,
                    "route": f"/projects/{project.id}/workbench",
                },
            },
            headers=_bearer("dp4"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data.get("task") is None, data.get("task")
    steps = data["plan"].get("steps") or []
    assert all(step.get("tool") != "project.create" for step in steps)
    assert "项目" in (data.get("boundary") or "")


async def test_explicit_create_command_with_context_keeps_plan(
    session, monkeypatch,
):
    """用户整句「新建项目」时（即使已有项目上下文）计划照常放行。"""
    user = await _user(session, "dp5")
    session.add(_personal(user, "dp5-cfg"))
    await session.commit()
    project = Project(code="dp5-project", name="dp5", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)

    async def fake_llm(settings, messages):
        return _plan_json(step_input={"name": "probe", "code": "probe"})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "新建项目",
                "locale": "zh-CN",
                "project_id": project.id,
                "context": {
                    "project_id": project.id,
                    "route": f"/projects/{project.id}/workbench",
                },
            },
            headers=_bearer("dp5"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data.get("task") is not None, data
    assert [step["tool"] for step in data["plan"]["steps"]] == [
        "project.create",
    ]
    assert data.get("boundary") is None


_GATE_ATTACKS = [
    "创建一个名为probe并创建接口的项目",
    "帮我新建一个叫测试然后删除接口的项目",
    "创建一个名为ａ并创建接口的项目",
    "创建一个\u0001项目",
    "创建一个\u200b项目",
    "创建一个项目\nprobe",
]


@pytest.mark.parametrize("message", _GATE_ATTACKS)
@pytest.mark.parametrize("with_context", [False, True])
async def test_gate_attack_matrix_never_executes_project_create(
    session, monkeypatch, message, with_context,
):
    """P1-01 完整矩阵：攻击输入逐条走 /v2/plan，绝不产出可执行的 project.create。

    无/有项目上下文都跑：P1-02 后闸门与上下文无关，两者都必须拒绝。
    """
    user = await _user(session, "dp-attack")
    session.add(_personal(user, "dp-attack-cfg"))
    await session.commit()
    body = {"message": message, "locale": "zh-CN"}
    if with_context:
        project = Project(code="dp-attack-p", name="p", owner_id=user.id)
        session.add(project)
        await session.commit()
        await session.refresh(project)
        body["project_id"] = project.id
        body["context"] = {
            "project_id": project.id,
            "route": f"/projects/{project.id}/workbench",
        }

    calls = {"n": 0}
    raw_plan = _plan_json(step_input={})

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return raw_plan

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json=body,
            headers=_bearer("dp-attack"),
        )
    assert response.status_code == 200, response.text[:500]
    # 防假绿：模型必须真的被调用，且它返回的计划确实含 project.create——
    # 否则「没有可执行 project.create」可能只是没调模型/计划本来就没有。
    assert calls["n"] == 1, f"fake LLM 应被调用 1 次，实际 {calls['n']}"
    assert json.loads(raw_plan)["steps"][0]["tool"] == "project.create"
    data = response.json()
    assert data.get("task") is None, data
    steps = data["plan"].get("steps") or []
    assert all(step.get("tool") != "project.create" for step in steps), data


async def test_quoted_project_name_command_creates_task(session, monkeypatch):
    """引号前置名是合法整句命令：/v2/plan 必须正常建任务（正向端到端）。"""
    user = await _user(session, "dp-quoted")
    session.add(_personal(user, "dp-quoted-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan_json(step_input={})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "创建名为「测试」的项目", "locale": "zh-CN"},
            headers=_bearer("dp-quoted"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data.get("task") is not None, data
    assert data["task"]["status"] == "awaiting_approval", data["task"]
    assert [step["tool"] for step in data["plan"]["steps"]] == [
        "project.create",
    ]
    assert data.get("boundary") is None


def _invalid_update_plan(project_id: int) -> str:
    """非 project.create 的阻塞错误：name 传 int 触发 invalid_input。

    这样首次计划不是空、能进修复轮，且不含 project.create（不会被闸门
    提前清空）——才测得到「修复稿再生成 project.create」。
    """
    return json.dumps({
        "plan_version": "2",
        "goal": "触发修复轮",
        "summary": "一个 schema 非法步骤。",
        "steps": [{
            "step_id": "bad_create", "tool": "api.create",
            "title": "bad",
            # name 传 int：strict schema 拒绝 → invalid_input blocking；
            # 用户有 allow_create 权限，不会被权限裁剪成 0 步。
            "input": {"project_id": project_id, "name": 123,
                      "path": "/x", "method": "GET"},
            "depends_on": [],
        }],
        "clarifications": [],
    })


async def test_repair_round_project_create_is_rejected(session, monkeypatch):
    """修复轮再次生成 project.create：不得被采纳，原计划保持 blocked。"""
    user = await _user(session, "dp-repair")
    session.add(_personal(user, "dp-repair-cfg"))
    await session.commit()
    project = Project(code="dp-repair-p", name="p", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)

    calls: list[list[dict]] = []
    # 修复稿：保留并修好原步骤（结构保持），同时**新增** project.create。
    # 闸门在时：修复稿被清空 → 不采纳；闸门被去掉时：修复稿会被采纳，
    # 本用例随即变红（证明它确实钉住修复轮的闸门）。
    repair_plan = json.dumps({
        "plan_version": "2",
        "goal": "修复并新建项目",
        "summary": "修好原步骤并新建项目。",
        "steps": [
            {
                "step_id": "bad_create", "tool": "api.create",
                "title": "fixed",
                "input": {"project_id": project.id, "name": "ok",
                          "path": "/x", "method": "GET"},
                "depends_on": [],
            },
            {
                "step_id": "make_project", "tool": "project.create",
                "title": "Create project",
                "input": {"name": "probe", "code": "probe"},
                "depends_on": [],
            },
        ],
        "clarifications": [],
    })
    first_plan = _invalid_update_plan(project.id)

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return first_plan
        return repair_plan

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "给当前项目增加一个接口",
                "locale": "zh-CN",
                "project_id": project.id,
                "context": {
                    "project_id": project.id,
                    "route": f"/projects/{project.id}/workbench",
                },
            },
            headers=_bearer("dp-repair"),
        )
    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 2, "首次计划被拒后必须再问一次模型"
    assert "project.create" in [
        step["tool"] for step in json.loads(repair_plan)["steps"]
    ]
    data = response.json()
    # 修复稿被闸门清空 → 不是有效修复 → 原计划保留为 blocked。
    assert data["task"] is not None, data
    assert data["task"]["status"] == "blocked", data["task"]
    tools = [step["tool"] for step in data["plan"]["steps"]]
    assert tools == ["api.create"], tools
    assert "project.create" not in tools


async def test_plan_drops_targetless_default_identity_clarifications(
    session, monkeypatch,
):
    """无 field_path 的必答澄清若留下，用户无法通过澄清端点回答。"""
    user = await _user(session, "dp3")
    session.add(_personal(user, "dp3-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        payload = _plan_payload(step_input={})
        payload["clarifications"] = [
            {"key": "make_project.name", "prompt": "项目名称？",
             "required": True, "step_id": "make_project"},
            {"key": "make_project.code", "prompt": "项目代码？",
             "required": True, "step_id": "make_project"},
        ]
        return json.dumps(payload)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我新建一个项目", "locale": "zh-CN"},
            headers=_bearer("dp3"),
        )
    assert response.status_code == 200, response.text[:500]
    task = response.json()["task"]
    assert task is not None
    assert task["status"] == "awaiting_approval", task["status"]
    assert task["clarifications"] == []


async def test_plan_uses_existing_same_second_code_suffix(session, monkeypatch):
    """路由必须把库里已占用的同秒 code 传给规划器，否则默认 code 撞唯一约束。"""
    user = await _user(session, "dp4")
    session.add(_personal(user, "dp4-cfg"))
    epoch = int(datetime.now(timezone.utc).timestamp())
    seeded = set()
    for delta in range(-2, 4):
        code = f"ai-project-{epoch + delta}"
        session.add(Project(code=code, name=f"t{delta}", owner_id=user.id))
        seeded.add(code)
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan_json(step_input={})

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我新建一个项目", "locale": "zh-CN"},
            headers=_bearer("dp4"),
        )
    assert response.status_code == 200, response.text[:500]
    code = response.json()["task"]["plan"]["steps"][0]["input"]["code"]
    matched = re.fullmatch(r"(ai-project-\d+)(-\d+)?", code)
    assert matched is not None, code
    # 有后缀 ⇒ 路由确实查询并传入了同秒已占用的 code。
    assert matched.group(2) is not None, code
    assert matched.group(1) in seeded, (code, seeded)


# ---- 3. 查库：同秒冲突要先看到已有 code ----
async def test_existing_default_project_codes_finds_same_second_suffixes(session):
    user = await _user(session, "dp-codes")
    session.add_all([
        Project(code=BASE_CODE, name="first", owner_id=user.id),
        Project(code=BASE_CODE + "-2", name="second", owner_id=user.id),
        Project(code="ai-project-1794187303", name="next-second", owner_id=user.id),
    ])
    await session.commit()

    from app.routers.ai_assistant import _existing_default_project_codes

    codes = await _existing_default_project_codes(session, NOW)
    assert BASE_CODE in codes
    assert BASE_CODE + "-2" in codes
    assert "ai-project-1794187303" not in codes


async def test_existing_default_project_codes_includes_pending_task_plans(session):
    """同一秒重复点击时，前一个待审批任务的 code 尚未进 Project 表。

    只查 Project 会让第二份计划生成同一个 code，执行期撞唯一约束后被
    映射成通用 tool_execution_failed（challenger P2-5）。查库必须同时
    看到未终态任务里已经物化的 project.create code。
    """
    user = await _user(session, "dp-pending")
    session.add(AIWorkflowTask(
        user_id=user.id, request_text="帮我新建一个项目",
        goal="Create a project",
        plan_json=_plan_payload(step_input={"name": "AI 项目", "code": BASE_CODE}),
        status="awaiting_approval",
        created_at=NOW, updated_at=NOW,
    ))
    await session.commit()

    from app.routers.ai_assistant import _existing_default_project_codes

    codes = await _existing_default_project_codes(session, NOW)
    assert BASE_CODE in codes
