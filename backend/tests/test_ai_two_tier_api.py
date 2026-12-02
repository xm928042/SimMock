"""系统级 AI 配置与个人授权 API（2026-11-03 两级化）。

覆盖：管理员专属 / 系统默认生命周期 / default_all / 按项目筛选的
个人授权页 / 批量授权幂等与撤销 / 删除清理 / Key 不回显。
"""
from __future__ import annotations

import asyncio

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_usage import AIUsage
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    root = User(username="root", password_hash="x", is_admin=True)
    alice = User(username="alice", password_hash="x")
    bob = User(username="bob", password_hash="x")
    carol = User(username="carol", password_hash="x")
    session.add_all([root, alice, bob, carol])
    await session.commit()
    p1 = Project(code="p1", name="Project One", owner_id=root.id)
    p2 = Project(code="p2", name="Project Two", owner_id=bob.id)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    session.add_all([
        ProjectMember(project_id=p1.id, user_id=alice.id),
        ProjectMember(project_id=p2.id, user_id=carol.id),
    ])
    await session.commit()
    return root, alice, bob, carol, p1, p2


async def _create_provider(c: AsyncClient, name: str, *, key="sk-secret",
                           enabled=True, default_all=False) -> dict:
    r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
        "name": name, "base_url": "https://sys.example.com/v1",
        "model": "m-system", "api_key": key,
        "is_enabled": enabled, "default_all": default_all,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def _available(c: AsyncClient, owner="alice") -> list[dict]:
    r = await c.get("/api/v1/users/me/available-ai-configs",
                    headers=_bearer(owner))
    assert r.status_code == 200, r.text
    return r.json()


async def test_system_update_rejects_explicit_null(session):
    """显式 null 不能写进 NOT NULL 列（否则 commit 时 500），且不能改动原行。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        created = await _create_provider(c, "sys-null")
        r = await c.put(f"/api/v1/ai-providers/{created['id']}",
                        headers=_bearer("root"), json={"name": None})
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.ai.fieldRequired"
        r = await c.put(f"/api/v1/ai-providers/{created['id']}",
                        headers=_bearer("root"), json={"base_url": None})
        assert r.status_code == 400, r.text
        rows = (await c.get("/api/v1/ai-providers",
                            headers=_bearer("root"))).json()
    row = next(x for x in rows if x["id"] == created["id"])
    assert row["name"] == "sys-null"
    assert row["base_url"] == "https://sys.example.com/v1"


async def test_member_forbidden_everywhere(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/v1/ai-providers",
                            headers=_bearer("alice"))).status_code == 403
        assert (await c.post("/api/v1/ai-providers", headers=_bearer("alice"),
                             json={"name": "x", "base_url": "https://x.example.com",
                                   "model": "m"})).status_code == 403
        assert (await c.get("/api/v1/ai-providers/1/grant-candidates",
                            headers=_bearer("alice"))).status_code == 403
        assert (await c.post("/api/v1/ai-providers/1/user-grants",
                             headers=_bearer("alice"),
                             json={"user_ids": [1]})).status_code == 403


async def test_concurrent_creation_keeps_single_system_default(session):
    """并发创建系统配置：只能有一条 is_default（命名锁串行化）。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        responses = await asyncio.gather(*(
            c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
                "name": f"race-{i}", "base_url": f"https://race{i}.example.com/v1",
                "model": "m-race", "api_key": "sk-race",
            })
            for i in range(3)
        ))
    for r in responses:
        assert r.status_code == 201, r.text

    rows = (await session.execute(
        select(AIConfig).where(AIConfig.scope == "system")
    )).scalars().all()
    assert len(rows) == 3
    assert len([r for r in rows if r.is_default]) == 1


async def test_create_waits_for_system_default_lock(session):
    """创建系统配置必须先拿命名锁：锁被占用时请求应挂起，而不是并行写入。"""
    from app.db import engine

    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        async with engine.connect() as conn:
            got = (await conn.execute(text(
                "SELECT GET_LOCK('simmock_ai_system_default', 10)"))).scalar()
            assert got == 1
            task = asyncio.create_task(c.post(
                "/api/v1/ai-providers", headers=_bearer("root"), json={
                    "name": "blocked", "base_url": "https://blocked.example.com/v1",
                    "model": "m", "api_key": "sk",
                }))
            await asyncio.sleep(0.3)
            assert not task.done(), "请求没有等待系统默认锁（并发写入不受控）"
            await conn.execute(text("SELECT RELEASE_LOCK('simmock_ai_system_default')"))
            await conn.commit()
        r = await asyncio.wait_for(task, timeout=10)
    assert r.status_code == 201, r.text
    assert r.json()["is_default"] is True


async def test_first_enabled_config_becomes_system_default(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create_provider(c, "first")
        second = await _create_provider(c, "second")
    assert first["is_default"] is True
    assert second["is_default"] is False


async def test_disabled_first_config_gets_default_only_when_enabled(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create_provider(c, "first", enabled=False)
        assert first["is_default"] is False
        r = await c.put(f"/api/v1/ai-providers/{first['id']}",
                       headers=_bearer("root"), json={"is_enabled": True})
        assert r.status_code == 200, r.text
        assert r.json()["is_default"] is True


async def test_set_default_is_exclusive_and_delete_transfers(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create_provider(c, "first")
        second = await _create_provider(c, "second")
        r = await c.put(f"/api/v1/ai-providers/{second['id']}/default",
                        headers=_bearer("root"))
        assert r.status_code == 200 and r.json()["is_default"] is True
        rows = (await c.get("/api/v1/ai-providers", headers=_bearer("root"))).json()
        assert [x["id"] for x in rows if x["is_default"]] == [second["id"]]

        r = await c.delete(f"/api/v1/ai-providers/{second['id']}",
                           headers=_bearer("root"))
        assert r.status_code == 200
        assert r.json()["was_default"] is True
        rows = (await c.get("/api/v1/ai-providers", headers=_bearer("root"))).json()
        assert [x["id"] for x in rows if x["is_default"]] == [first["id"]]


async def test_disable_default_transfers_to_newest_enabled(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _create_provider(c, "first")
        second = await _create_provider(c, "second")
        await c.put(f"/api/v1/ai-providers/{second['id']}/default",
                    headers=_bearer("root"))
        r = await c.put(f"/api/v1/ai-providers/{second['id']}",
                        headers=_bearer("root"), json={"is_enabled": False})
        assert r.status_code == 200 and r.json()["is_default"] is False
        rows = (await c.get("/api/v1/ai-providers", headers=_bearer("root"))).json()
    assert [x["id"] for x in rows if x["is_default"]] == [first["id"]]


async def test_default_all_gates_member_visibility(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "gated")
        assert cfg["default_all"] is False
        assert cfg["id"] not in {x["id"] for x in await _available(c)}

        r = await c.put(f"/api/v1/ai-providers/{cfg['id']}",
                        headers=_bearer("root"), json={"default_all": True})
        assert r.status_code == 200, r.text
        assert cfg["id"] in {x["id"] for x in await _available(c)}


async def test_pin_to_ungranted_system_config_fails_closed(session):
    """会话 pin 一条普通用户没有权限的系统配置：fail-closed，授权后才可用。"""
    from app.services import ai_assist as assist

    root, alice, _, _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "gated")
        alice_row = await session.get(User, alice.id)
        assert await assist.resolve_ai_settings(
            session, None, user=alice_row,
            preferred_config_id=cfg["id"]) is None

        await c.post(f"/api/v1/ai-providers/{cfg['id']}/user-grants",
                     headers=_bearer("root"), json={"user_ids": [alice.id]})
        got = await assist.resolve_ai_settings(
            session, None, user=alice_row,
            preferred_config_id=cfg["id"])
        assert got is not None and got.ai_config_id == cfg["id"]


async def test_grant_candidates_filter_by_project_search_and_status(session):
    root, alice, bob, carol, p1, p2 = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "granted")
        base = f"/api/v1/ai-providers/{cfg['id']}/grant-candidates"

        r = await c.get(base, params={"project_id": p1.id}, headers=_bearer("root"))
        assert r.status_code == 200, r.text
        names = {x["username"] for x in r.json()["items"]}
        # 项目候选 = 成员 ∪ owner，且不因「项目」自动产生授权
        assert names == {"root", "alice"}
        assert all(x["granted"] is False for x in r.json()["items"])
        assert all("Project One" in x["project_names"] for x in r.json()["items"])

        r = await c.get(base, params={"q": "car"}, headers=_bearer("root"))
        assert [x["username"] for x in r.json()["items"]] == ["carol"]

        await c.post(f"/api/v1/ai-providers/{cfg['id']}/user-grants",
                     headers=_bearer("root"), json={"user_ids": [alice.id]})
        r = await c.get(base, params={"granted": True}, headers=_bearer("root"))
        assert {x["username"] for x in r.json()["items"]} == {"alice"}
        r = await c.get(base, params={"granted": False}, headers=_bearer("root"))
        assert "alice" not in {x["username"] for x in r.json()["items"]}

        r = await c.get(base, params={"project_id": 999999}, headers=_bearer("root"))
        assert r.status_code == 404


async def test_new_project_member_is_not_auto_granted(session):
    root, alice, bob, carol, p1, p2 = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "granted")
        base = f"/api/v1/ai-providers/{cfg['id']}/grant-candidates"
        r = await c.get(base, params={"project_id": p1.id}, headers=_bearer("root"))
        assert {x["username"] for x in r.json()["items"]} == {"root", "alice"}

        # 新增项目成员后重新查询：出现，但仍是未授权状态
        session.add(ProjectMember(project_id=p1.id, user_id=carol.id))
        await session.commit()
        r = await c.get(base, params={"project_id": p1.id}, headers=_bearer("root"))
        by_name = {x["username"]: x for x in r.json()["items"]}
        assert set(by_name) == {"root", "alice", "carol"}
        assert by_name["carol"]["granted"] is False


async def test_leaving_project_does_not_revoke_grant(session):
    """授权跟着人走：退项目不回收（授权行没有 project_id）。"""
    root, alice, _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "granted")
        await c.post(f"/api/v1/ai-providers/{cfg['id']}/user-grants",
                     headers=_bearer("root"), json={"user_ids": [alice.id]})

        member = (await session.execute(select(ProjectMember).where(
            ProjectMember.project_id == p1.id,
            ProjectMember.user_id == alice.id,
        ))).scalar_one()
        await session.delete(member)
        await session.commit()

        assert cfg["id"] in {x["id"] for x in await _available(c, "alice")}
        grants = (await session.execute(select(AIConfigUserGrant).where(
            AIConfigUserGrant.system_config_id == cfg["id"],
            AIConfigUserGrant.user_id == alice.id,
        ))).scalars().all()
        assert len(grants) == 1


async def test_batch_grant_idempotent_and_revoke(session):
    root, alice, bob, _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "granted")
        url = f"/api/v1/ai-providers/{cfg['id']}/user-grants"

        r = await c.post(url, headers=_bearer("root"),
                         json={"user_ids": [alice.id, bob.id]})
        assert r.status_code == 201, r.text
        assert {x["username"] for x in r.json()} == {"alice", "bob"}

        r = await c.post(url, headers=_bearer("root"),
                         json={"user_ids": [alice.id]})
        assert r.status_code == 201 and len(r.json()) == 1
        r = await c.get(url, headers=_bearer("root"))
        assert len(r.json()) == 2  # 幂等，不重复插入

        rows = (await c.get("/api/v1/ai-providers", headers=_bearer("root"))).json()
        assert [x["user_grant_count"] for x in rows if x["id"] == cfg["id"]] == [2]
        assert cfg["id"] in {x["id"] for x in await _available(c, "alice")}

        r = await c.request("DELETE", url, headers=_bearer("root"),
                            json={"user_ids": [alice.id, 999999]})
        assert r.status_code == 200 and r.json()["revoked"] == 1
        assert cfg["id"] not in {x["id"] for x in await _available(c, "alice")}
        assert cfg["id"] in {x["id"] for x in await _available(c, "bob")}


async def test_grant_to_missing_user_is_404(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "granted")
        r = await c.post(f"/api/v1/ai-providers/{cfg['id']}/user-grants",
                         headers=_bearer("root"), json={"user_ids": [999999]})
    assert r.status_code == 404


async def test_key_never_echoed_and_delete_cleans_grants_and_usage(session):
    root, alice, _, _, _, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "with-key")
        r = await c.get("/api/v1/ai-providers", headers=_bearer("root"))
        assert "sk-secret" not in r.text
        assert "api_key" not in r.text
        listed = [x for x in r.json() if x["id"] == cfg["id"]][0]
        assert listed["has_hosted_key"] is True

        await c.post(f"/api/v1/ai-providers/{cfg['id']}/user-grants",
                     headers=_bearer("root"), json={"user_ids": [alice.id]})
        session.add(AIUsage(ai_config_id=cfg["id"], model="m-system",
                            prompt_tokens=1, completion_tokens=1, total_tokens=2))
        # 消息行也记着「当时用的哪条配置」；零外键库里删配置必须显式置空，
        # 否则留下悬空引用（有外键库由 ON DELETE SET NULL 兜住）。
        conv = AIConversation(user_id=alice.id, scope="global", kind="assistant",
                              title="t", selected_config_id=cfg["id"])
        session.add(conv)
        await session.commit()
        await session.refresh(conv)
        session.add(AIMessage(conversation_id=conv.id, role="user", content="hi",
                              ai_config_id=cfg["id"]))
        await session.commit()

        r = await c.delete(f"/api/v1/ai-providers/{cfg['id']}",
                           headers=_bearer("root"))
        assert r.status_code == 200
        assert r.json()["revoked_users"] == 1

    assert (await session.execute(
        select(AIConfigUserGrant).where(
            AIConfigUserGrant.system_config_id == cfg["id"])
    )).scalars().all() == []
    usage = (await session.execute(
        select(AIUsage).where(AIUsage.model == "m-system")
    )).scalars().one()
    assert usage.ai_config_id is None
    conv_id = conv.id  # expire_all 之后访问实例属性会触发同步懒加载
    session.expire_all()
    msg = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id)
    )).scalars().one()
    assert msg.ai_config_id is None, "删系统配置后消息行仍悬挂 ai_config_id"
    pinned = await session.get(AIConversation, conv_id)
    assert pinned.selected_config_id == cfg["id"], (
        "对话 pin 是刻意保留的失效态：解析器会 fail-closed 提示重选")


async def test_test_endpoint_requires_stored_or_supplied_key(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "keyless", key=None)
        r = await c.post(f"/api/v1/ai-providers/{cfg['id']}/test",
                         headers=_bearer("root"), json={})
    assert r.status_code == 400
    assert r.json()["message_key"] == "errors.ai.managedKeyMissing"


async def test_empty_key_mark_is_not_hosted(session):
    """G2：encrypt("") 的密文非空，但解密为空 → has_hosted_key 必须 False。"""
    from app.services.secret_box import encrypt_secret

    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cfg = await _create_provider(c, "with-key")
        row = await session.get(AIConfig, cfg["id"])
        row.api_key_enc = encrypt_secret("")
        await session.commit()
        rows = (await c.get("/api/v1/ai-providers", headers=_bearer("root"))).json()
    assert [x for x in rows if x["id"] == cfg["id"]][0]["has_hosted_key"] is False



async def test_delete_system_config_clears_user_default_pointer(session):
    root, alice, *_ = await _seed(session)
    alice_id = alice.id  # expire_all 之后读实例属性会触发同步懒加载
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        created = await _create_provider(c, "sys-doomed", default_all=False)
        r = await c.post(
            f"/api/v1/ai-providers/{created['id']}/user-grants",
            headers=_bearer("root"), json={"user_ids": [alice_id]})
        assert r.status_code == 201, r.text

    alice.default_ai_config_id = created["id"]
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.delete(f"/api/v1/ai-providers/{created['id']}",
                           headers=_bearer("root"))
        assert r.status_code == 200, r.text

    session.expire_all()
    refreshed = await session.get(User, alice_id)
    assert refreshed.default_ai_config_id is None


async def test_revoke_grant_keeps_pointer_but_resolution_falls_back(session):
    from app.services.ai_assist import resolve_ai_settings

    root, alice, *_ = await _seed(session)
    alice_id = alice.id  # expire_all 之后读实例属性会触发同步懒加载
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        created = await _create_provider(c, "sys-granted", default_all=False)
        r = await c.post(
            f"/api/v1/ai-providers/{created['id']}/user-grants",
            headers=_bearer("root"), json={"user_ids": [alice_id]})
        assert r.status_code == 201, r.text

    alice.default_ai_config_id = created["id"]
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        # httpx 的 delete() 不接受 json=，DELETE 带体要走 request()
        r = await c.request(
            "DELETE",
            f"/api/v1/ai-providers/{created['id']}/user-grants",
            headers=_bearer("root"), json={"user_ids": [alice_id]})
        assert r.status_code == 200, r.text

    session.expire_all()
    refreshed = await session.get(User, alice_id)
    assert refreshed.default_ai_config_id == created["id"]  # 指针保留
    assert await resolve_ai_settings(session, None, user=refreshed) is None


async def test_system_config_context_window_crud_validation_and_resolution(session):
    """系统级 AI 配置支持新增/修改/清空 default_context_window，并在 resolve_ai_settings 透传。"""
    from app.services.ai_assist import resolve_ai_settings
    from app.services.ai_assistant.context_budget import (
        DEFAULT_CONTEXT_WINDOW,
        effective_context_window,
    )

    _, alice, *_ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        defaulted = await _create_provider(c, "sys-cw-default", default_all=True)
        assert defaulted["default_context_window"] is None
        s_def = await resolve_ai_settings(session, None, user=alice)
        assert s_def is not None
        assert s_def.context_window is None
        assert effective_context_window(s_def) == DEFAULT_CONTEXT_WINDOW

        r = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
            "name": "sys-cw-64k", "base_url": "https://sys.example.com/v1",
            "model": "m-64k", "api_key": "sk-64k",
            "default_all": True, "default_max_tokens": 4096,
            "default_context_window": 65536,
        })
        assert r.status_code == 201, r.text
        created = r.json()
        assert created["default_context_window"] == 65536
        s_pin = await resolve_ai_settings(
            session, None, user=alice, preferred_config_id=created["id"],
        )
        assert s_pin is not None
        assert s_pin.context_window == 65536
        assert s_pin.max_tokens == 4096

        up = await c.put(
            f"/api/v1/ai-providers/{created['id']}",
            headers=_bearer("root"),
            json={"default_context_window": 200_000},
        )
        assert up.status_code == 200, up.text
        assert up.json()["default_context_window"] == 200_000

        # 显式 null 清空并回落默认 128k（不进 _SYSTEM_UPDATE_REQUIRED）
        clr = await c.put(
            f"/api/v1/ai-providers/{created['id']}",
            headers=_bearer("root"),
            json={"default_context_window": None},
        )
        assert clr.status_code == 200, clr.text
        assert clr.json()["default_context_window"] is None

        # 上下界校验
        for bad in (4095, 2_000_001):
            bad_r = await c.put(
                f"/api/v1/ai-providers/{created['id']}",
                headers=_bearer("root"),
                json={"default_context_window": bad},
            )
            assert bad_r.status_code == 422, bad_r.text


async def test_provider_default_timeout_bounds_5_to_600(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        ok_max = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
            "name": "sys-600", "base_url": "https://sys.example.com/v1",
            "model": "m-600", "api_key": "sk-600", "default_timeout_s": 600,
        })
        assert ok_max.status_code == 201, ok_max.text
        created = ok_max.json()
        assert created["default_timeout_s"] == 600

        ok_min = await c.put(
            f"/api/v1/ai-providers/{created['id']}",
            headers=_bearer("root"),
            json={"default_timeout_s": 5},
        )
        assert ok_min.status_code == 200, ok_min.text
        assert ok_min.json()["default_timeout_s"] == 5

        for bad in (4, 601):
            r_post = await c.post("/api/v1/ai-providers", headers=_bearer("root"), json={
                "name": f"sys-bad-{bad}", "base_url": "https://sys.example.com/v1",
                "model": "m-bad", "api_key": "sk-bad", "default_timeout_s": bad,
            })
            assert r_post.status_code == 422, r_post.text
            r_put = await c.put(
                f"/api/v1/ai-providers/{created['id']}",
                headers=_bearer("root"),
                json={"default_timeout_s": bad},
            )
            assert r_put.status_code == 422, r_put.text
