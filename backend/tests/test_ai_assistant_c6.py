"""Task 5：C6 创建项目的服务层契约。

流程（spec §9.4）：RBAC（创建项目当前对所有已登录用户开放）→ 请求 AI
代办 create 授权 → 收集 code/name（缺项返回表单状态，不调模型猜值）→
确认卡（票据绑定表单摘要）→ 执行（复用 create_project 语义：查重 →
建行 → 审计）→ 返回项目路由。

D8：同会话第二次创建不再问授权（grant 留存），只重确认；跨会话授权
不可复用（M5）。
"""
from __future__ import annotations

import pytest

from app.models.ai_action import AIAction
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.write_actions import (
    build_project_payload,
    c4_payload_digest,
    confirm_and_create_project,
    undo_project_create,
)
from app.services.confirm_token import issue as issue_token


async def _user(session, username: str = "c6user") -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _conv(session, user: User):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=None, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


def test_project_payload_whitelist_and_defaults():
    """C6 载荷：code/name 必填；未收集到的可选字段不进载荷（表单状态）。"""
    p = build_project_payload(code="demo", name="演示项目")
    assert p["code"] == "demo" and p["name"] == "演示项目"
    assert p["creating"] is True
    assert set(p) <= {"code", "name", "description", "is_public", "creating"}
    with pytest.raises(ValueError):
        build_project_payload(code="ab", name="x")  # code <3 字符
    with pytest.raises(ValueError):
        build_project_payload(code="包含中文", name="x")  # pattern 白名单外
    with pytest.raises(ValueError):
        build_project_payload(code="", name="x")


async def test_c6_requires_create_grant(session):
    """无 create 授权 → 拒绝零写入（D9 两道门之二）。"""
    user = await _user(session)
    conv = await _conv(session, user)
    payload = build_project_payload(code="proj1", name="项目一")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is False and err is not None
    rows = (await session.execute(
        Project.__table__.select().where(Project.code == "proj1")
    )).fetchall()
    assert not rows, "未授权必须零写入"


async def test_c6_duplicate_code_rejected(session):
    """重复 code → 拒绝（与 POST /projects 同口径 409 语义）。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    existing = Project(code="dup01", name="已有", owner_id=user.id)
    session.add(existing)
    await session.flush()

    payload = build_project_payload(code="dup01", name="新项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert "已存在" in (err or "")


async def test_c6_no_token_rejected(session):
    """授权过但没带确认票据 → 拒绝。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="notok1", name="项目")
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=None,
    )
    assert ok is False and err is not None


async def test_c6_happy_path_creates_and_audits(session):
    """成功路径：建项目（owner=用户）+ applied 行 + 可撤销删除。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="ok01proj", name="正式项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    proj = (await session.execute(
        Project.__table__.select().where(Project.code == "ok01proj")
    )).mappings().first()
    assert proj is not None
    assert proj["owner_id"] == user.id
    row = await session.get(AIAction, action_id)
    assert row.status == "applied"
    assert row.capability == "project"
    assert row.target_id == proj["id"]
    assert row.snapshot_after["code"] == "ok01proj"

    # 撤销：删掉新建项目（一次性）
    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is True, err2
    gone = (await session.execute(
        Project.__table__.select().where(Project.code == "ok01proj")
    )).first()
    assert gone is None


async def test_c6_second_create_same_session_no_regrant(session):
    """同会话第二次创建：授权仍在（不新增行），只重确认（D8）。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.models.ai_capability_grant import AICapabilityGrant
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    for i in range(2):
        payload = build_project_payload(code=f"multi{i}ok", name=f"项目{i}")
        token = issue_token(
            c4_payload_digest(payload), None, {"account": user.id}, True,
        )
        ok, err, _ = await confirm_and_create_project(
            session, user=user, conversation_id=conv.id,
            payload=payload, token=token,
        )
        assert ok is True, err
    grants = (await session.execute(
        AICapabilityGrant.__table__.select().where(
            AICapabilityGrant.user_id == user.id)
    )).fetchall()
    assert len(grants) == 1, f"授权应幂等只有一行，实际 {len(grants)}"


async def test_c6_grant_not_reusable_across_conversations(session):
    """会话 A 的授权在会话 B 不可用（M5）。"""
    user = await _user(session)
    conv_a = await _conv(session, user)
    conv_b = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv_a.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="cross01x", name="跨会话")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv_b.id,
        payload=payload, token=token,
    )
    assert ok is False and err is not None


async def test_c6_undo_rejects_when_project_has_apis(session):
    """项目被建后加了接口 → 撤销拒绝交给人处理（不静默清别人的数据）。"""
    user = await _user(session, "c6guard")
    conv = await _conv(session, user)
    from app.models.api import Api
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="guarded1", name="有数据项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    action = await session.get(AIAction, action_id)
    # 项目里长出了接口（人开始用了）
    session.add(Api(project_id=action.target_id, directory_id=0,
                    method="GET", path="/x"))
    await session.flush()
    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is False and err2 is not None
    still = (await session.execute(
        Project.__table__.select().where(Project.code == "guarded1")
    )).first()
    assert still is not None, "有数据的项目不能被静默删除"
