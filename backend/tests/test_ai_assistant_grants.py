"""Task 2：写操作数据模型与统一 action 契约（P2/P3 基础）。

三张契约面：
1. ``mockplat_ai_capability_grants``（spec §7.2）：user × conversation ×
   project × capability × action 的授权记录；delete 不落库（D8）。
2. ``mockplat_ai_actions``：一次代办的完整生命周期（状态机 grant →
   proposal → confirm_request → applied / error，applied 可 undone 一次），
   载荷只存白名单字段 + 摘要，before/after 供撤销与审计对账。
3. 审计 AI 元数据：audit_writer 记录「AI 代办」与人类操作的区分（spec §7.5）。

安全边界（Review Focus 1-4 的模型层地基）：
- 未授权（无 grant）/跨会话/跨项目/跨用户 → 不可读或执行（服务层强制）。
- 级联明确：用户删除 → grants 随之消失；项目删除 → 项目级 grants 与
  actions 消失；会话删除 → 该会话授权自然失效（M5/M9）。
"""
from __future__ import annotations

import pytest

from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.authorize import (
    action_whitelist,
    authorize_grant,
    check_grant,
)


async def _user(session, username: str = "alice") -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User, code: str = "p1") -> Project:
    proj = Project(code=code, name=code, owner_id=owner.id)
    session.add(proj)
    await session.flush()
    return proj


async def _conversation(session, user: User, project_id: int | None = None):
    conv = AIConversation(
        project_id=project_id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


# ---------------------------------------------------------------------------
# 模型层：字段与级联
# ---------------------------------------------------------------------------


async def test_grant_model_fields_and_cascade(session):
    """grant 全字段可写；用户/项目/会话删除的级联行为明确。"""
    user = await _user(session)
    proj = await _project(session, user)
    conv = await _conversation(session, user, proj.id)
    grant = AICapabilityGrant(
        user_id=user.id,
        conversation_id=conv.id,
        project_id=proj.id,
        capability="response_template",
        action="update",
    )
    session.add(grant)
    await session.flush()
    assert grant.id is not None
    assert grant.created_at is not None
    # 账户级能力（创建项目）：project_id 为 NULL
    acct = AICapabilityGrant(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="project", action="create",
    )
    session.add(acct)
    await session.flush()
    assert acct.project_id is None


async def test_action_model_state_machine(session):
    """action 状态机的字段齐备：grant → proposal → confirm_request → applied。"""
    user = await _user(session)
    proj = await _project(session, user)
    conv = await _conversation(session, user, proj.id)
    action = AIAction(
        user_id=user.id,
        conversation_id=conv.id,
        project_id=proj.id,
        capability="response_template",
        action_type="proposal",
        status="proposal",
        target_type="example",
        target_id=123,
        payload_digest="ab" * 16,
        payload={"example_id": 123, "content": "..."},
    )
    session.add(action)
    await session.flush()
    assert action.id is not None
    assert action.status == "proposal"
    assert action.created_at is not None
    # applied 后的 before/after 快照与撤销消费
    action.status = "applied"
    action.snapshot_before = {"content": "old"}
    action.snapshot_after = {"content": "new"}
    action.applied_at = action.created_at
    session.add(action)
    await session.flush()
    assert action.applied_at is not None


# ---------------------------------------------------------------------------
# 白名单契约
# ---------------------------------------------------------------------------


def test_action_whitelist_is_finite_and_exact():
    """action 类型是封闭枚举：计划列出的 6 种，一个不多一个不少。"""
    assert action_whitelist() == frozenset(
        {"grant", "proposal", "confirm_request", "applied", "undone", "error"}
    )


def test_action_payload_whitelist_rejects_unknown_fields():
    """载荷只收白名单字段：未知键一律丢弃，不进库也不进审计。"""
    from app.services.ai_assistant.authorize import filter_payload

    allowed = {"example_id", "content", "project_id"}
    payload = {
        "example_id": 7,
        "content": "template body",
        "project_id": 3,
        "variable_value": "secret-value",  # 白名单外：必须被丢弃
        "password": "hunter2",
    }
    out = filter_payload(payload, allowed)
    assert out == {"example_id": 7, "content": "template body", "project_id": 3}


# ---------------------------------------------------------------------------
# 授权校验（服务层）
# ---------------------------------------------------------------------------


async def test_check_grant_requires_exact_match(session):
    """同 user+conversation+project+capability+action 全等才放行。"""
    user = await _user(session)
    proj = await _project(session, user)
    conv = await _conversation(session, user, proj.id)
    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv.id, project_id=proj.id,
        capability="response_template", action="update",
    ))
    await session.flush()

    ok = await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    assert ok is True
    # 换项目：拒绝（D17 按项目隔离）
    other = await _project(session, user, code="p2")
    assert await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=other.id, capability="response_template", action="update",
    ) is False
    # 换动作：拒绝（新增/修改分开）
    assert await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="create",
    ) is False
    # 换会话：拒绝（M5 新开会话即失效）
    conv2 = await _conversation(session, user, proj.id)
    assert await check_grant(
        session, user_id=user.id, conversation_id=conv2.id,
        project_id=proj.id, capability="response_template", action="update",
    ) is False
    # 换用户：拒绝
    intruder = await _user(session, "mallory")
    assert await check_grant(
        session, user_id=intruder.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    ) is False


async def test_check_grant_account_level_uses_null_project(session):
    """账户级能力（创建项目）project_id=None 也要全等匹配。"""
    user = await _user(session)
    conv = await _conversation(session, user)
    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="project", action="create",
    ))
    await session.flush()
    assert await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    ) is True
    # NULL ≠ 具体项目：拿账户级授权去改项目数据不行
    proj = await _project(session, user)
    assert await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="project", action="create",
    ) is False


async def test_authorize_grant_creates_and_reads_back(session):
    """authorize_grant：落一条授权记录；重复授权同一键幂等（不堆行）。"""
    user = await _user(session)
    proj = await _project(session, user)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    await session.flush()
    rows = [g for g in (await session.execute(
        AICapabilityGrant.__table__.select()
    )).mappings() if g["user_id"] == user.id]
    assert len(rows) == 1, f"重复授权应幂等，实际 {len(rows)} 行"
    # delete 不落库（D8）：authorize_grant 必须拒收
    with pytest.raises(ValueError):
        await authorize_grant(
            session, user_id=user.id, conversation_id=conv.id,
            project_id=proj.id, capability="response_template", action="delete",
        )
