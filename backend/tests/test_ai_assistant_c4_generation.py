"""C4 模板生成的接线（意图 → 授权 → 生成 → diff 卡）。

口径与 C8 一致：可见项目 → 写身份复核 → 目标示例 → 授权 → 生成。
本文件钉四件事：

1. 未授权只发 grant 卡，且**不调模型**（不让模型白跑一趟再拒）；
2. 已授权出 diff 卡，字段足以让前端走 preview→签票→apply；
3. 降级成 viewer 后不再生成（授权行不随角色降级失效，审计 I-1 同口径）；
4. 生成失败不造空 diff 卡，回落手册（让 assist 的可读错误浮上来）。

为什么不复用旧模板助手路由：那条路径会新建 ``kind="template"`` 的
AIConversation，把助手会话与模板助手会话搅在一起。
"""
from __future__ import annotations

import pytest

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.conversations import create_global_conversation
import app.services.ai_assist as ai_assist_mod
from app.services.secret_box import encrypt_secret
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn

pytestmark = pytest.mark.pre_migration_v1

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


async def _seed(session, username: str):
    u = User(username=username, password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"c4{username}", name=f"proj-{username}", owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/c4")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body='{"old":1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    return u, proj, api, ex


async def _grant(session, user, project, conv_id, capability, action):
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=project.id,
        capability=capability, action=action,
    ))
    await session.commit()


def _fake_assist(monkeypatch, template: str = '{"new": 2}', render_ok: bool = True):
    """替换 service 层 assist()：计数 + 记录入参，不真连模型。"""
    from app.services.secret_box import encrypt_secret

    calls: dict = {"n": 0, "intent": None, "current_template": None}

    async def fake(session_, project_id, intent, **kw):
        calls["n"] += 1
        calls["intent"] = intent
        calls["current_template"] = kw.get("current_template")
        return {
            "template": template, "explain": "生成的说明",
            "syntax_notes": [], "render_ok": render_ok,
            "sample_output": {}, "error": None, "attempts": 1,
        }

    monkeypatch.setattr(ai_assist_mod, "assist", fake)
    return calls


def _ctx(proj, api):
    return {"route": "/api", "project_id": proj.id, "api_id": api.id}


async def test_c4_unauthorized_returns_grant_card_without_calling_model(
    session, monkeypatch,
):
    """未授权：只发授权卡，模型一次都不能跑。

    变异锚点：把 check_grant 结果当成恒真 → 第一条红（变成 diff 卡）；
    把授权键改成 create → 第二条红（与 preview_template_apply 的 update 不一致）。
    """
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4a")
    conv = await create_global_conversation(session, user_id=u.id, title="t")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="生成模板",
        locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None, "有 api_id 时应给出授权卡"
    assert a["kind"] == "grant", a
    assert a["capability"] == "response_template", a
    assert a["action"] == "update", "C4 与 preview_template_apply 同为 update"
    assert a["project_id"] == proj.id
    assert a["example_id"] == ex.id
    assert calls["n"] == 0, "未授权不得白跑模型"


async def test_c4_generates_diff_card_when_granted(session, monkeypatch):
    """已授权：出 payload_kind=response_body 的 diff 卡，字段够前端跑完整链路。

    前端 applyTemplateCard 只用 example_id + after；其余字段是**披露**
    （用户要能核对确认的是哪个项目的哪个接口的哪个示例）。
    """
    calls = _fake_assist(monkeypatch, template='{"new": 2}')
    u, proj, api, ex = await _seed(session, "c4b")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="生成模板",
        locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["payload_kind"] == "response_body", "前端靠它走模板通道"
    assert a["capability"] == "response_template"
    assert a["action"] == "update"
    assert a["project_id"] == proj.id
    assert a["example_id"] == ex.id
    assert a["before"] == '{"old":1}'
    assert a["after"] == '{"new": 2}'
    # 披露字段（与 C8 卡同口径）
    assert a["project_name"] == proj.name
    assert a["api_path"] == "GET /c4"
    assert a["example_name"] == "ex"
    assert a["explain"] == "生成的说明"
    assert calls["n"] == 1
    assert calls["intent"] == "生成模板"
    assert calls["current_template"] == '{"old":1}', (
        "生成必须基于现有模板改进，不是从零造一个"
    )


async def test_c4_demoted_viewer_does_not_generate(session, monkeypatch):
    """只读成员：即使有授权行也不生成（写身份复核，审计 I-1 同口径）。

    变异锚点：删掉 can_write_project 复核 → 本用例红（viewer 会拿到 diff 卡）。
    """
    calls = _fake_assist(monkeypatch)
    owner, proj, api, ex = await _seed(session, "c4c")
    viewer = User(username="c4cv", password_hash="x")
    session.add(viewer)
    await session.commit()
    await session.refresh(viewer)
    session.add(ProjectMember(
        project_id=proj.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    conv = await create_global_conversation(session, user_id=viewer.id, title="t")
    await _grant(session, viewer, proj, conv.id, "response_template", "update")

    turn = await run_assistant_turn(
        session, viewer, conversation_id=conv.id, message="生成模板",
        locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "只读成员不得触发生成"
    assert calls["n"] == 0


async def test_c4_generation_failure_falls_back_to_manual(session, monkeypatch):
    """生成失败（空模板）：不造空 diff 卡让用户确认，回落手册。"""
    calls = _fake_assist(monkeypatch, template="")
    u, proj, api, ex = await _seed(session, "c4d")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="生成模板",
        locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 1


async def test_c8_target_example_prefers_default_example(session):
    """「再改一下」要改的是默认示例，不是 id 最小的那条。

    会话 73 实测：API 8 下有示例 14/15（旧）和 246（V2 刚建、is_default），
    旧口径取 id 最小会生成一张「改 id=14」的确认卡——用户以为改的是刚
    看到的模板，「确认 A 执行 B」。默认示例才是 mock 实际命中的那条。
    """
    from app.services.ai_assistant.runner import _c8_target_example

    _u, proj, api, ex_old = await _seed(session, "c4def")
    ex_new = ApiExample(
        api_id=api.id, name="new", response_body='{"new":1}', is_default=True,
    )
    session.add(ex_new)
    await session.commit()
    await session.refresh(ex_new)

    found = await _c8_target_example(session, api.id, proj.id)
    assert found is not None
    assert found[1].id == ex_new.id

    # 没有默认示例时行为不变：取最早
    ex_new.is_default = False
    await session.commit()
    found = await _c8_target_example(session, api.id, proj.id)
    assert found is not None
    assert found[1].id == ex_old.id


async def test_template_followup_without_target_falls_to_manual(
    session, monkeypatch,
):
    """追问句无显式目标 → 回手册（Task 8 显式目标门）。

    旧契约（本会话 V2 建模板后自动恢复 api_id 出 diff 卡）已随 Task 8
    删除：_recent_template_target 的调用点移除，函数留给 V2 内部。
    「你可以替我修改吗」这类追问在无 target_client_id 时**不再猜接口**——
    宁可回手册引导用户先在托盘显式添加目标（可接受降级，spec §4.2）。
    历史注入与 C4 正常链路由 test_ai_assistant_stream_target_gate.py
    的带 target 用例覆盖。
    """
    from app.models.ai_config import AIConfig
    from app.models.ai_conversation import AIMessage
    from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask

    calls = _fake_assist(monkeypatch, template='{"new": 2}')
    # 手册答案也走模型（_call_llm）：打桩避免真连。
    async def fake_call(settings, messages):
        return "手册答案"
    import app.services.ai_assistant.runner as runner_mod
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    # 回手册路径要能真走（非 ai_not_configured 短路）：给一份系统配置。
    session.add(AIConfig(
        name="sys", scope="system", base_url="http://ai.local/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
    ))
    u, proj, api, _ex_old = await _seed(session, "c4f")
    ex_new = ApiExample(
        api_id=api.id, name="新模板", response_body='{"v2":1}', is_default=True,
    )
    session.add(ex_new)
    await session.commit()
    await session.refresh(ex_new)

    conv = await create_global_conversation(session, user_id=u.id, title="t")
    for role, content in (
        ("user", "生成一个新的响应模板，是删除成功的 html 页面"),
        ("assistant", "已生成 HTML 响应模板"),
    ):
        session.add(AIMessage(conversation_id=conv.id, role=role, content=content))
    await session.commit()
    task = AIWorkflowTask(
        user_id=u.id, conversation_id=conv.id, request_text="生成模板",
        goal="g", plan_json={"steps": []}, status="completed",
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    session.add(AIWorkflowStep(
        task_id=task.id, step_key="s1", tool_name="api_example.create",
        input_json={}, dependency_keys=[], status="completed",
        idempotency_key="c4f-s1",
        output_json={"id": ex_new.id, "api_id": api.id},
    ))
    await session.commit()
    await _grant(session, u, proj, conv.id, "response_template", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="你可以替我修改吗",
        locale="zh-CN", context={"route": "/projects", "project_id": proj.id},
        permissions=_ALL_PERMISSIONS,
    )
    # 显式目标门：没有 target_client_id 解析出的 target_api_id → 不写、
    # 不调模型（即便本会话刚用 V2 建过模板）。
    assert turn.action is None
    assert turn.answer
    assert calls["n"] == 0, "无显式目标不该白跑模型"
