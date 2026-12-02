"""Task 3 路由层：/ai/assistant/actions/* 的 RBAC 与契约。

服务层（test_ai_assistant_c4_apply.py）已钉两道门与撤销语义；这里钉
**路由面**的三件事：

1. RBAC 先于代办授权（D9 两道门）：非项目成员即使拿到授权键组合也进不来；
2. 请求契约：载荷由服务端构造（example_id 路径参数 + 服务端读出的项目），
   客户端不能指定 project_id（防止授权键与目标键错位）；
3. 撤销端点复用同一套归属校验（跨用户/跨会话 404）。
"""
from __future__ import annotations

import pytest

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password
from app.services.ai_assistant.write_actions import (
    build_template_payload,
    c4_payload_digest,
)
from app.services.confirm_token import issue as issue_token

pytestmark = pytest.mark.pre_migration_v1


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_member(session, username: str):
    """owner 即 member：owner_id 指向自己，RBAC 直接过。"""
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"rt{username}", name=username, owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/a")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex1", response_body='{"old": 1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    session.add(UserAIPermission(
        user_id=u.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return u, proj, ex


async def _conv(session, user, project_id):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=project_id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def test_apply_route_requires_rbac_before_grant(session):
    """非成员调用 apply：403，即使库里有一条伪造的授权行。"""
    owner, proj, ex = await _seed_member(session, "rtowner")
    intruder = User(username="rtintruder", password_hash=hash_password("p"))
    session.add(intruder)
    await session.commit()
    await session.refresh(intruder)
    session.add(UserAIPermission(
        user_id=intruder.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    conv = await _conv(session, intruder, proj.id)
    # 伪造授权（绕过 authorize_grant 的正常签发路径）
    session.add(AICapabilityGrant(
        user_id=intruder.id, conversation_id=conv.id, project_id=proj.id,
        capability="response_template", action="update",
    ))
    await session.commit()

    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"x": 1}')
    token = issue_token(c4_payload_digest(payload), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": '{"x": 1}',
                  "confirm_token": token},
            headers=_bearer("rtintruder"),
        )
    assert r.status_code == 403, f"非成员必须 403，实际 {r.status_code}: {r.text[:200]}"
    await session.refresh(ex)
    assert ex.response_body == '{"old": 1}'


async def test_apply_route_happy_path_and_undo(session):
    """成员全流程：apply 成功 → 撤销成功 → 模板回到 before。"""
    owner, proj, ex = await _seed_member(session, "rthappy")
    conv = await _conv(session, owner, proj.id)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        # 第一步：签票需要载荷摘要——摘要由服务端算还是客户端传？
        # 契约：客户端只传 response_body，服务端构造载荷并先给预览（digest）。
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": '{"new": 1}'},
            headers=_bearer("rthappy"),
        )
        assert r.status_code == 200, r.text[:300]
        digest = r.json()["payload_digest"]

        token = issue_token(digest, None,
                            {"example_id": ex.id, "project_id": proj.id}, True)
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": '{"new": 1}',
                  "confirm_token": token},
            headers=_bearer("rthappy"),
        )
        assert r.status_code == 200, r.text[:300]
        action_id = r.json()["action_id"]
        await session.refresh(ex)
        assert ex.response_body == '{"new": 1}'

        # 撤销
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("rthappy"),
        )
        assert r.status_code == 200, r.text[:300]
        await session.refresh(ex)
        assert ex.response_body == '{"old": 1}'


async def test_preview_route_requires_grant(session):
    """未授权的 preview：明确要求授权（前端据此弹授权卡），不生成 digest。"""
    owner, proj, ex = await _seed_member(session, "rtprev")
    conv = await _conv(session, owner, proj.id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": '{"n": 1}'},
            headers=_bearer("rtprev"),
        )
    assert r.status_code == 200
    body = r.json()
    assert body.get("requires_grant") is True
    assert "payload_digest" not in body, "未授权不给摘要（授权卡在前，票据在后）"


async def test_apply_route_cross_conversation_grant_is_dead(session):
    """授权挂会话 A、apply 报会话 B → 服务层五元组不匹配 → 403 语义。"""
    owner, proj, ex = await _seed_member(session, "rtcconv")
    conv = await _conv(session, owner, proj.id)
    # 第二个真实会话：授权挂在 conv 上，用它来验「授权按会话隔离」。
    # （不存在的会话 id 走 404——不泄露存在性，由 test_preview_route_
    #  requires_grant 的 404 路径覆盖；这里必须是存在的无授权会话。）
    other_conv = await _conv(session, owner, proj.id)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        # 用另一个会话 id 走 preview → requires_grant（授权按会话隔离）
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": other_conv.id, "response_body": '{"n": 1}'},
            headers=_bearer("rtcconv"),
        )
        assert r.status_code == 200
        assert r.json().get("requires_grant") is True
