"""C4 模板生成的接线（意图 → 授权 → 生成 → diff 卡）。

口径与 C8 一致：可见项目 → 写身份复核 → 目标示例 → 授权 → 生成。
本文件钉四件事：

1. 未授权只发 grant 卡，且**不调模型**（不让模型白跑一趟再拒）；
2. 已授权出 diff 卡，字段足以让前端走 preview→签票→apply；
3. 降级成 viewer 后不再生成（授权行不随角色降级失效，审计 I-1 同口径）；
4. 生成失败不造空 diff 卡，回落手册（让 assist 的可读错误浮上来）。

为什么不复用 `/ai/template-assist` 路由：那条路径会新建
``kind="template"`` 的 AIConversation，把助手会话与模板助手会话搅在一起。
"""
from __future__ import annotations

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.runner import run_assistant_turn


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
    import app.services.ai_assist as ai_assist_mod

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
    )
    assert turn.action is None
    assert calls["n"] == 1
