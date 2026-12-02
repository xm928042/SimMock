"""B6-02 V1 写关闭：常驻 ``v2_only`` 硬门 + typed 409 拒绝 + 生成门 + 静态守卫。

2026-11-23 决议：全部 7 域已完成 V2 迁移，运行时三态开关与系统设置项
``ai_v1_write_modes``（及「AI 助手」系统设置 Tab）已彻底移除。本文件聚焦：
1. 代码常驻门：全 7 域均为 ``v2_only``；未知域抛 ValueError；fail-closed。
2. D1 静态守卫：C7 的 target_type → 域映射与 write_actions._DELETE_TYPES 集合相等。
3. 历史库行隔离：即使 ``simmock_system_settings`` 残留旧 ``ai_v1_write_modes`` 行，
   运行时门与管理面接口也完全忽略；PUT ``ai_v1_write_modes`` 返回 400。
4. typed 拒绝形状：409 / error=v2_only / message_key=errors.aiAssistant.v2Only /
   params.p1=域；拒绝发生在落库与消费票据之前。
5. 全 7 域写端点/撤销端点/生成门/组合判 + 迁移前 legacy 放行语义。
6. 静态守卫：V1 AI 路径不含任何 Asset 写形态。
"""

from __future__ import annotations

import ast
import pathlib

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.errors import AppError
from app.main import app
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assistant import v1_shutdown as switch
from app.services.ai_assistant.write_actions import _DELETE_TYPES

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_admin(session) -> User:
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    session.add(admin)
    await session.commit()
    return admin


# ---------------------------------------------------------------- 常驻硬门


def test_default_modes_cover_every_domain() -> None:
    assert set(switch.DEFAULT_MODES) == set(switch.DOMAINS)
    assert switch.DEFAULT_MODES["asset"] == switch.MODE_V2_ONLY
    assert switch.DEFAULT_MODES["bank_variable"] == switch.MODE_V2_ONLY
    assert switch.DEFAULT_MODES["workbench"] == switch.MODE_V2_ONLY
    assert switch.DEFAULT_MODES["bank_operation"] == switch.MODE_V2_ONLY
    assert switch.DEFAULT_MODES["steps"] == switch.MODE_V2_ONLY
    assert switch.DEFAULT_MODES["delete"] == switch.MODE_V2_ONLY
    assert switch.DEFAULT_MODES["project"] == switch.MODE_V2_ONLY
    assert set(switch.DEFAULT_MODES.values()) == {switch.MODE_V2_ONLY}


def test_delete_target_domains_match_v1_delete_types() -> None:
    """D1 静态守卫：新增 C7 target_type 而域映射没跟上 → 本测试必须红。"""
    assert set(switch.DELETE_TARGET_DOMAINS) == set(_DELETE_TYPES)
    assert set(switch.DELETE_TARGET_DOMAINS.values()) <= set(switch.DOMAINS)


async def test_all_domains_hard_gated_v2_only(session) -> None:
    """全 7 域固定为 v2_only：写门 409、生成门 False；未知域抛 ValueError。"""
    for domain in switch.DOMAINS:
        assert await switch.get_mode(session, domain) == switch.MODE_V2_ONLY
        assert await switch.generation_allowed(session, domain) is False
        with pytest.raises(AppError) as excinfo:
            await switch.require_v1_write(session, domain)
        assert excinfo.value.code == "v2_only"
        assert excinfo.value.status == 409
        assert excinfo.value.key == "errors.aiAssistant.v2Only"
        assert excinfo.value.params == {"p1": domain}

    with pytest.raises(ValueError, match="unknown v1 write domain"):
        await switch.get_mode(session, "nonexistent_domain")


async def test_stale_db_setting_row_is_ignored(session) -> None:
    """库里残留旧 ai_v1_write_modes 行（含 legacy / fallback / 坏 JSON）全部被忽略。"""
    await _seed_admin(session)
    for raw in (
        '{"project":{"mode":"v1_legacy_write","expires_at":"2099-01-01T00:00:00Z"},'
        '"workbench":{"mode":"v1_generation_fallback"}}',
        "{corrupt json",
    ):
        existing = (
            await session.execute(
                select(SystemSetting).where(SystemSetting.key == "ai_v1_write_modes")
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(SystemSetting(key="ai_v1_write_modes", value=raw))
        else:
            existing.value = raw
        await session.commit()

        for domain in switch.DOMAINS:
            assert await switch.get_mode(session, domain) == switch.MODE_V2_ONLY
            assert await switch.generation_allowed(session, domain) is False
            with pytest.raises(AppError) as excinfo:
                await switch.require_v1_write(session, domain)
            assert excinfo.value.code == "v2_only"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        keys = {it["key"] for it in r.json()["settings"]}
        groups = {it["group"] for it in r.json()["settings"]}
        assert "ai_v1_write_modes" not in keys
        assert "AI 助手" not in groups


async def test_setting_key_removed_from_system_settings_api(session) -> None:
    """管理面彻底不再暴露 ai_v1_write_modes 与「AI 助手」分组；PUT 报 400。"""
    await _seed_admin(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        items = r.json()["settings"]
        assert all(it["key"] != "ai_v1_write_modes" for it in items)
        assert all(it["group"] != "AI 助手" for it in items)
        assert all(it["group_en"] != "AI assistant" for it in items)

        r = await c.put(
            "/api/v1/system-settings/ai_v1_write_modes",
            headers=_bearer("root"),
            json={"value": "{}"},
        )
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.setting.unknownKey"


# ---------------------------------------------------------------- typed 拒绝


async def test_require_v1_write_rejects_v2_only_with_typed_shape(session) -> None:
    with pytest.raises(AppError) as excinfo:
        await switch.require_v1_write(session, "asset")
    err = excinfo.value
    assert err.code == "v2_only"
    assert err.status == 409
    assert err.key == "errors.aiAssistant.v2Only"
    assert err.params == {"p1": "asset"}


async def test_require_v1_write_allows_legacy(session, monkeypatch) -> None:
    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "project")
    assert mode == switch.MODE_LEGACY


async def test_generation_allowed_only_open_for_legacy(session, monkeypatch) -> None:
    """生成门 fail-closed：仅 MODE_LEGACY 放行，v2_only 及任何未知值均关闭。"""
    assert await switch.generation_allowed(session, "asset") is False
    assert await switch.generation_allowed(session, "project") is False

    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    assert await switch.generation_allowed(session, "project") is True

    monkeypatch.setitem(switch.DEFAULT_MODES, "project", "v1_generation_fallback")
    assert await switch.generation_allowed(session, "project") is False


# ---------------------------------------------------------------- 域 2：全局变量


async def test_bank_variable_pre_migration_legacy_allows_write(
    session, monkeypatch,
) -> None:
    """迁移前默认：legacy 放行 V1 写（旧路径语义，门集成测以此模拟）。"""
    monkeypatch.setitem(switch.DEFAULT_MODES, "bank_variable", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "bank_variable")
    assert mode == switch.MODE_LEGACY
    assert await switch.generation_allowed(session, "bank_variable") is True


def test_target_domains_maps_d1_and_ignores_unknown() -> None:
    assert switch.target_domains([
        {"type": "api"}, {"type": "project"},
        {"type": "bank_variable"}, {"type": "user"},
        {"id": 1}, "junk",
    ]) == {"workbench", "project", "bank_variable"}


async def test_delete_generation_gate_checks_every_target_domain(
    session, monkeypatch,
) -> None:
    """混合 target 不能只看第一个：project 在前、bank_variable 在后也要拦。"""
    mixed = [{"type": "project", "id": 1}, {"type": "bank_variable", "id": 2}]
    assert await switch.delete_generation_allowed(session, mixed) is False

    # 放开 delete 和 project，但 bank_variable 仍为 v2_only → 混合卡整体不出。
    monkeypatch.setitem(switch.DEFAULT_MODES, "delete", switch.MODE_LEGACY)
    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    assert await switch.delete_generation_allowed(session, mixed) is False
    assert await switch.delete_generation_allowed(
        session, [{"type": "bank_variable", "id": 2}]) is False
    # 只含已放开域的目标允许生成。
    assert await switch.delete_generation_allowed(
        session, [{"type": "project", "id": 1}]) is True

    # 全部涉及域均 legacy 才放行混合卡。
    monkeypatch.setitem(switch.DEFAULT_MODES, "bank_variable", switch.MODE_LEGACY)
    assert await switch.delete_generation_allowed(session, mixed) is True


async def _seed_delete_env(session, username: str = "b602del"):
    """用户 + 项目 + 全局变量 + 会话（删除三门的 HTTP 夹具）。"""
    from app.models.ai_conversation import AIConversation
    from app.models.bank_variable import BankVariable
    from app.models.project import Project
    from app.models.user_ai_permissions import UserAIPermission

    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.flush()
    proj = Project(code=f"b602{username}", name=username, owner_id=user.id)
    session.add(proj)
    await session.flush()
    var = BankVariable(project_id=proj.id, api_id=None, name="g1",
                       value="1", scope="global", source="手动")
    session.add_all([
        var,
        UserAIPermission(
            user_id=user.id, allow_create=True, allow_update=True,
            allow_delete=True, allow_datasource_query=True,
        ),
    ])
    await session.flush()
    conv = AIConversation(
        project_id=proj.id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.commit()
    return user, proj, var, conv


async def _delete_ticket(session, *, target_type, target_ids, project_id, names):
    """按当前协议手工签一张 C7 票（与线上签票端点同源）。"""
    from app.services.ai_assistant.write_actions import (
        build_delete_payload, delete_impact_snapshot, delete_payload_digest,
        delete_target_versions,
    )
    from app.services.confirm_token import bind_versions as bind_token_versions
    from app.services.confirm_token import issue as issue_token

    versions = await delete_target_versions(
        session, target_type=target_type, target_ids=target_ids,
    )
    payload = build_delete_payload(
        target_type=target_type, target_ids=target_ids,
        project_id=project_id, names=names, target_versions=versions,
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": project_id, "impact": payload["impact_digest"],
         "versions": versions},
        True,
    )
    await bind_token_versions(session, token, versions)
    return payload, token


_HEADERS = _bearer  # 复用上面的签名头工厂


async def test_delete_preview_gate_rejects_v2_only(session) -> None:
    user, proj, var, conv = await _seed_delete_env(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [var.id]},
            headers=_HEADERS(user.username),
        )
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["error"] == "v2_only"
    assert body["message_key"] == "errors.aiAssistant.v2Only"
    assert body["params"] == {"p1": "bank_variable"}


async def test_confirm_token_gate_rejects_before_issuing(session) -> None:
    from app.models.confirm_token_binding import ConfirmTokenBinding

    user, proj, var, conv = await _seed_delete_env(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "bank_variable",
                  "target_ids": [var.id], "payload_digest": "x"},
            headers=_HEADERS(user.username),
        )
    assert r.status_code == 409, r.text
    assert r.json()["params"] == {"p1": "bank_variable"}
    # 拒绝发生在签票/绑定之前：不落任何绑定行。
    rows = (await session.execute(select(ConfirmTokenBinding))).scalars().all()
    assert rows == []


async def test_delete_apply_gate_rejects_without_consuming_ticket(
    session, monkeypatch,
) -> None:
    """apply 门在消费票据之前：拒绝后同一张票在迁移前默认下仍能用。"""
    user, proj, var, conv = await _seed_delete_env(session)
    _payload, token = await _delete_ticket(
        session, target_type="bank_variable", target_ids=[var.id],
        project_id=proj.id, names=[var.name],
    )
    body = {"conversation_id": conv.id, "project_id": proj.id,
            "target_type": "bank_variable", "target_ids": [var.id],
            "names": [var.name], "confirm_token": token}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "bank_variable"}
        # 零删除：目标仍在。
        from app.models.bank_variable import BankVariable

        assert await session.get(BankVariable, var.id) is not None

        # 迁移前默认（旧路径语义）：同一张票重放成功 → 上次拒绝没消费票据。
        monkeypatch.setitem(switch.DEFAULT_MODES, "delete", switch.MODE_LEGACY)
        monkeypatch.setitem(
            switch.DEFAULT_MODES, "bank_variable", switch.MODE_LEGACY,
        )
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 200, r.text
        assert r.json()["applied"] is True


async def test_delete_card_generation_gate_for_bank_variable(
    session, monkeypatch,
) -> None:
    """V1 生成门：v2_only 不出 C7 卡；迁移前 legacy 出卡。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.runner import _delete_action

    user, proj, var, conv = await _seed_delete_env(session)
    plan = SimpleNamespace(
        capability="delete_targets",
        args={"keyword": "g1", "object_type": "bank_variable"},
    )
    ctx = {"project_id": proj.id}
    # 默认 v2_only：不出卡（回落手册）。
    assert await _delete_action(session, user, conv, plan, ctx) is None

    # 仅放开 delete 域而 bank_variable 仍 v2_only：仍不出卡。
    monkeypatch.setitem(switch.DEFAULT_MODES, "delete", switch.MODE_LEGACY)
    assert await _delete_action(session, user, conv, plan, ctx) is None

    # 迁移前默认：对象域 + delete 域均 legacy → 出卡。
    monkeypatch.setitem(switch.DEFAULT_MODES, "bank_variable", switch.MODE_LEGACY)
    card = await _delete_action(session, user, conv, plan, ctx)
    assert card is not None and card["kind"] == "delete"
    assert card["target_type"] == "bank_variable"


# ---------------------------------------------------------------- 域 3：工作台


async def test_workbench_pre_migration_legacy_allows(session, monkeypatch) -> None:
    monkeypatch.setitem(switch.DEFAULT_MODES, "workbench", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "workbench")
    assert mode == switch.MODE_LEGACY


async def _seed_workbench_env(session, username: str = "b602wb"):
    """用户 + 项目 + 接口 + 示例 + 会话（workbench 域门集成测夹具）。"""
    from app.models.ai_conversation import AIConversation
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.project import Project
    from app.models.user_ai_permissions import UserAIPermission

    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.flush()
    proj = Project(code=f"b602{username}", name=username, owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/wb")
    session.add(api)
    await session.flush()
    ex = ApiExample(api_id=api.id, name="ex", response_body="{}")
    session.add_all([
        ex,
        UserAIPermission(
            user_id=user.id, allow_create=True, allow_update=True,
            allow_delete=True, allow_datasource_query=True,
        ),
    ])
    await session.flush()
    conv = AIConversation(
        project_id=proj.id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.commit()
    return user, proj, api, ex, conv


async def test_delete_gates_cover_api_target_type(session) -> None:
    """C7 删 api 走 workbench 域：preview/confirm-token/apply 三处都 409。"""
    from app.models.api import Api

    user, proj, api, ex, conv = await _seed_workbench_env(session)
    headers = _HEADERS(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "workbench"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "api",
                  "target_ids": [api.id], "payload_digest": "x"},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "workbench"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id],
                  "confirm_token": "x"},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "workbench"}

    assert await session.get(Api, api.id) is not None, "拒绝时零删除"


async def test_delete_card_generation_gate_for_api(session, monkeypatch) -> None:
    """V1 生成门：workbench v2_only 不出删 api 卡；迁移前 legacy 出卡。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.runner import _delete_action

    user, proj, api, ex, conv = await _seed_workbench_env(session)
    plan = SimpleNamespace(
        capability="delete_targets",
        args={"keyword": "/wb", "object_type": "api"},
    )
    ctx = {"project_id": proj.id}
    assert await _delete_action(session, user, conv, plan, ctx) is None

    monkeypatch.setitem(switch.DEFAULT_MODES, "delete", switch.MODE_LEGACY)
    assert await _delete_action(session, user, conv, plan, ctx) is None

    monkeypatch.setitem(switch.DEFAULT_MODES, "workbench", switch.MODE_LEGACY)
    card = await _delete_action(session, user, conv, plan, ctx)
    assert card is not None and card["target_type"] == "api"


async def test_c4_endpoints_gate_on_workbench(session) -> None:
    """C4 预演/签票/执行三处 409；示例正文不变。"""
    user, proj, api, ex, conv = await _seed_workbench_env(session)
    headers = _HEADERS(user.username)
    body = {"conversation_id": conv.id, "response_body": '{"v":2}'}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json=body, headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "workbench"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": '{"v":2}',
                  "payload_digest": "x"},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "workbench"}

        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={**body, "confirm_token": "x"}, headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "workbench"}

    from sqlalchemy import text as _text

    stored = (await session.execute(
        _text("SELECT response_body FROM simmock_api_examples WHERE id = :i"),
        {"i": ex.id},
    )).scalar_one()
    assert stored == "{}", "拒绝时零写入"


async def test_c4_apply_gate_rejects_without_consuming_ticket(
    session, monkeypatch,
) -> None:
    """apply 门在消费票据之前：拒绝后同一张票在迁移前默认下仍能用。"""
    from sqlalchemy import text as _text

    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_template_payload, template_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, api, ex, conv = await _seed_workbench_env(session)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    built = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"v":2}',
    )
    token = issue_token(
        template_payload_digest(built, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    body = {"conversation_id": conv.id, "response_body": '{"v":2}',
            "confirm_token": token}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 409, r.text
        stored = (await session.execute(
            _text("SELECT response_body FROM simmock_api_examples WHERE id = :i"),
            {"i": ex.id},
        )).scalar_one()
        assert stored == "{}", "拒绝时零写入"

        # 迁移前默认：同一张票重放成功 → 上次拒绝没消费票据。
        monkeypatch.setitem(switch.DEFAULT_MODES, "workbench", switch.MODE_LEGACY)
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 200, r.text
        stored = (await session.execute(
            _text("SELECT response_body FROM simmock_api_examples WHERE id = :i"),
            {"i": ex.id},
        )).scalar_one()
        assert stored == '{"v":2}'


async def test_c4_undo_gate_rejects_v2_only(session) -> None:
    """撤销也是一次写：workbench v2_only 下 C4 撤销 409 且正文不变。"""
    from sqlalchemy import text as _text

    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_template_payload, confirm_and_apply_template,
        template_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, api, ex, conv = await _seed_workbench_env(session)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    built = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"v":2}',
    )
    token = issue_token(
        template_payload_digest(built, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=built, token=token,
    )
    assert ok is True, err
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_HEADERS(user.username),
        )
    assert r.status_code == 409, r.text
    assert r.json()["params"] == {"p1": "workbench"}
    stored = (await session.execute(
        _text("SELECT response_body FROM simmock_api_examples WHERE id = :i"),
        {"i": ex.id},
    )).scalar_one()
    assert stored == '{"v":2}', "拒绝时零写入（未回滚）"


async def test_c4_generation_gate_blocks_card(session, monkeypatch) -> None:
    """workbench v2_only：C4 生成不再调模型、不出卡；迁移前 legacy 出 grant 卡。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.runner import _template_action

    user, proj, api, ex, conv = await _seed_workbench_env(session)
    plan = SimpleNamespace(capability="generate_template", args={})
    ctx = {"project_id": proj.id, "api_id": api.id}
    out = await _template_action(session, user, conv, plan, "", ctx)
    assert out.action is None
    assert out.failure is None, "前提被门挡住不算模型失败"

    # 迁移前 legacy 仍允许生成：未授权时出 grant 卡（不调模型），证伪「门过度拦截」。
    monkeypatch.setitem(switch.DEFAULT_MODES, "workbench", switch.MODE_LEGACY)
    out = await _template_action(session, user, conv, plan, "", ctx)
    assert out.action is not None and out.action["kind"] == "grant"


# ---------------------------------------------------------------------------
# 域 4：数据银行（C8 SQL 操作）
# ---------------------------------------------------------------------------


async def test_bank_operation_pre_migration_legacy_allows(
    session, monkeypatch,
) -> None:
    monkeypatch.setitem(
        switch.DEFAULT_MODES, "bank_operation", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "bank_operation")
    assert mode == switch.MODE_LEGACY


async def _seed_bank_op_env(session, username: str = "b602bo"):
    """用户 + 项目 + 接口 + 示例 + 会话 + 唯一数据源（C8 域门集成测夹具）。"""
    from app.models.data_source import DataSource

    user, proj, api, ex, conv = await _seed_workbench_env(session, username)
    ds = DataSource(
        project_id=proj.id, name="ds1", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="u", password_enc="enc",
    )
    session.add(ds)
    await session.commit()
    return user, proj, api, ex, conv, ds


def _sql_body(conv, proj, ex, ds) -> dict:
    return {
        "conversation_id": conv.id, "project_id": proj.id,
        "name": "op", "datasource_id": ds.id, "sql_text": "SELECT 1",
        "bind_example_id": ex.id,
    }


async def test_sql_endpoints_gate_on_bank_operation(session) -> None:
    """C8 预览/签票/执行三处 409；零创建。"""
    from app.models.bank_operation import BankOperation

    user, proj, api, ex, conv, ds = await _seed_bank_op_env(
        session, "b602bo-gates")
    headers = _HEADERS(user.username)
    body = _sql_body(conv, proj, ex, ds)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json=body, headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "bank_operation"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={**body, "kind": "sql", "payload_digest": "x"},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "bank_operation"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json={**body, "confirm_token": "x"}, headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "bank_operation"}

    ops = (await session.execute(
        select(BankOperation).where(BankOperation.project_id == proj.id)
    )).scalars().all()
    assert ops == [], "拒绝时零写入"


async def test_sql_apply_gate_rejects_without_consuming_ticket(
    session, monkeypatch,
) -> None:
    """apply 门在消费票据之前：拒绝后同一张票在迁移前默认下仍能用。"""
    from app.models.bank_operation import BankOperation
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_sql_operation_payload, sql_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, api, ex, conv, ds = await _seed_bank_op_env(
        session, "b602bo-ticket")
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="sql", action="create",
    )
    built = build_sql_operation_payload(
        project_id=proj.id, name="op", datasource_id=ds.id,
        sql_text="SELECT 1", bind_example_id=ex.id, operation_id=None,
        creating=True,
    )
    token = issue_token(
        sql_payload_digest(built, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    body = {**_sql_body(conv, proj, ex, ds), "confirm_token": token}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 409, r.text
        assert (await session.execute(
            select(BankOperation).where(BankOperation.project_id == proj.id)
        )).scalars().all() == [], "拒绝时零写入"

        # 迁移前默认：同一张票重放成功 → 上次拒绝没消费票据。
        monkeypatch.setitem(
            switch.DEFAULT_MODES, "bank_operation", switch.MODE_LEGACY)
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 200, r.text
        ops = (await session.execute(
            select(BankOperation).where(BankOperation.project_id == proj.id)
        )).scalars().all()
        assert len(ops) == 1


async def test_sql_undo_gate_rejects_v2_only(session) -> None:
    """撤销也是一次写：bank_operation v2_only 下 C8 撤销 409 且操作还在。"""
    from app.models.bank_operation import BankOperation
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_sql_operation_payload, confirm_and_apply_sql_operation,
        sql_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, api, ex, conv, ds = await _seed_bank_op_env(
        session, "b602bo-undo")
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="sql", action="create",
    )
    built = build_sql_operation_payload(
        project_id=proj.id, name="op", datasource_id=ds.id,
        sql_text="SELECT 1", bind_example_id=ex.id, operation_id=None,
        creating=True,
    )
    token = issue_token(
        sql_payload_digest(built, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=built, token=token,
    )
    assert ok is True, err
    await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_HEADERS(user.username),
        )
    assert r.status_code == 409, r.text
    assert r.json()["params"] == {"p1": "bank_operation"}
    ops = (await session.execute(
        select(BankOperation).where(BankOperation.project_id == proj.id)
    )).scalars().all()
    assert len(ops) == 1, "拒绝时零写入（未回滚）"


async def test_sql_generation_gate_blocks_card(session, monkeypatch) -> None:
    """bank_operation v2_only：C8 生成不再调模型、不出卡；迁移前 legacy 出 grant 卡。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.runner import _sql_action

    user, proj, api, ex, conv, ds = await _seed_bank_op_env(
        session, "b602bo-gen")
    plan = SimpleNamespace(capability="generate_sql", args={})
    ctx = {"project_id": proj.id, "api_id": api.id}
    out = await _sql_action(session, user, conv, plan, "写个 SQL", ctx)
    assert out.action is None
    assert out.failure is None, "前提被门挡住不算模型失败"

    monkeypatch.setitem(switch.DEFAULT_MODES, "bank_operation", switch.MODE_LEGACY)
    out = await _sql_action(session, user, conv, plan, "写个 SQL", ctx)
    assert out.action is not None and out.action["kind"] == "grant"


async def test_unknown_delete_target_type_is_400_not_v2_only(session) -> None:
    """复核 P3：未知 target_type 必须落到 400，不能被门误判成 409。"""
    user, proj, var, conv = await _seed_delete_env(session)
    headers = _HEADERS(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "not_a_table",
                  "target_ids": [var.id], "payload_digest": "x"},
            headers=headers,
        )
        assert r.status_code == 400, r.text
        assert r.json()["error"] != "v2_only"

        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "not_a_table", "target_ids": [var.id]},
            headers=headers,
        )
        assert r.status_code == 400, r.text
        assert r.json()["error"] != "v2_only"


# ---------------------------------------------------------------------------
# 域 5：前后置步骤（C5 pre_steps）
# ---------------------------------------------------------------------------


async def test_steps_pre_migration_legacy_allows(session, monkeypatch) -> None:
    monkeypatch.setitem(switch.DEFAULT_MODES, "steps", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "steps")
    assert mode == switch.MODE_LEGACY


async def _seed_steps_env(session, username: str = "b602steps"):
    """workbench 夹具 + 一条本项目数据银行操作（C5 归属闸要用真 op_id）。"""
    from app.models.bank_operation import BankOperation

    user, proj, api, ex, conv = await _seed_workbench_env(session, username)
    op = BankOperation(
        project_id=proj.id, name="op", op_type="db_query", sql_text="SELECT 1",
    )
    session.add(op)
    await session.commit()
    return user, proj, api, ex, conv, op


def _pre_steps_payload(op_id: int) -> list[dict]:
    return [{"op_id": op_id}]


async def _stored_pre_steps(session, example_id: int):
    import json as _json

    from sqlalchemy import text as _text

    raw = (await session.execute(
        _text("SELECT pre_steps FROM simmock_api_examples WHERE id = :i"),
        {"i": example_id},
    )).scalar_one()
    return _json.loads(raw) if isinstance(raw, str) else raw


async def test_c5_endpoints_gate_on_steps(session) -> None:
    """C5 预演/签票/执行三处 409（steps 域）；示例 pre_steps 不变。"""
    user, proj, api, ex, conv, op = await _seed_steps_env(session)
    headers = _HEADERS(user.username)
    steps = _pre_steps_payload(op.id)
    body = {"conversation_id": conv.id, "pre_steps": steps}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json=body, headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "steps"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "pre_steps": steps,
                  "payload_digest": "x"},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "steps"}

        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={**body, "confirm_token": "x"}, headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "steps"}

    assert not await _stored_pre_steps(session, ex.id), "拒绝时零写入"


async def test_c5_apply_gate_rejects_without_consuming_ticket(
    session, monkeypatch,
) -> None:
    """apply 门在消费票据之前：拒绝后同一张票在迁移前默认下仍能用。"""
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_pre_steps_payload, template_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, api, ex, conv, op = await _seed_steps_env(session)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="pre_steps", action="update",
    )
    steps = _pre_steps_payload(op.id)
    built = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id, pre_steps=steps,
    )
    token = issue_token(
        template_payload_digest(built, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    body = {"conversation_id": conv.id, "pre_steps": steps,
            "confirm_token": token}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 409, r.text
        assert not await _stored_pre_steps(session, ex.id), "拒绝时零写入"

        # 迁移前默认：同一张票重放成功 → 上次拒绝没消费票据。
        monkeypatch.setitem(switch.DEFAULT_MODES, "steps", switch.MODE_LEGACY)
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 200, r.text
        assert await _stored_pre_steps(session, ex.id) == steps


async def test_c5_undo_gate_rejects_v2_only(session) -> None:
    """撤销也是一次写：steps v2_only 下 C5 撤销 409 且 pre_steps 不回滚。"""
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_pre_steps_payload, confirm_and_apply_template,
        template_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, api, ex, conv, op = await _seed_steps_env(session)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="pre_steps", action="update",
    )
    steps = _pre_steps_payload(op.id)
    built = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id, pre_steps=steps,
    )
    token = issue_token(
        template_payload_digest(built, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=built, token=token,
    )
    assert ok is True, err
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_HEADERS(user.username),
        )
    assert r.status_code == 409, r.text
    assert r.json()["params"] == {"p1": "steps"}
    assert await _stored_pre_steps(session, ex.id) == steps, "拒绝时零写入（未回滚）"


async def test_c5_generation_gate_blocks_card(session, monkeypatch) -> None:
    """steps v2_only：C5 生成不再出卡；迁移前 legacy 出 grant 卡。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.runner import _pre_steps_action

    user, proj, api, ex, conv, op = await _seed_steps_env(session)
    plan = SimpleNamespace(capability="generate_pre_steps", args={})
    ctx = {"project_id": proj.id, "api_id": api.id}
    out = await _pre_steps_action(session, user, conv, plan, "", ctx)
    assert out.action is None
    assert out.failure is None, "前提被门挡住不算模型失败"

    monkeypatch.setitem(switch.DEFAULT_MODES, "steps", switch.MODE_LEGACY)
    out = await _pre_steps_action(session, user, conv, plan, "", ctx)
    assert out.action is not None and out.action["kind"] == "grant"


# ---------------------------------------------------------------------------
# 域 6：删除（V2 删除工具面；V1 C7 按目标域各自关闭）
# ---------------------------------------------------------------------------


async def test_delete_pre_migration_legacy_allows(session, monkeypatch) -> None:
    monkeypatch.setitem(switch.DEFAULT_MODES, "delete", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "delete")
    assert mode == switch.MODE_LEGACY


def test_delete_governing_domains_combines_object_and_delete() -> None:
    """组合判单源：对象域在前、delete 最后；未知类型只剩 delete（上游 400）。"""
    assert switch.delete_governing_domains(
        [{"type": "api", "id": 1}]) == ("workbench", "delete")
    assert switch.delete_governing_domains(
        [{"type": "project", "id": 1}]) == ("project", "delete")
    assert switch.delete_governing_domains(
        [{"type": "not_a_table", "id": 1}]) == ("delete",)


async def test_delete_gates_combine_object_and_delete_domain(
    session, monkeypatch,
) -> None:
    """域 6 裁决 S1/S2/S3：对象域 ∪ delete 任一非 legacy 即拒绝。"""
    # S1：对象域 legacy + delete v2_only → 写门/生成门都拒。
    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    with pytest.raises(AppError) as excinfo:
        await switch.require_delete_write(session, "project")
    assert excinfo.value.params == {"p1": "delete"}
    assert await switch.delete_generation_allowed(
        session, [{"type": "project", "id": 1}]) is False

    # S2：delete legacy + 对象域 v2_only → 拒（对象关闭不能被 delete 绕过）。
    monkeypatch.setitem(switch.DEFAULT_MODES, "delete", switch.MODE_LEGACY)
    monkeypatch.setitem(switch.DEFAULT_MODES, "workbench", switch.MODE_V2_ONLY)
    with pytest.raises(AppError) as excinfo:
        await switch.require_delete_write(session, "api")
    assert excinfo.value.params == {"p1": "workbench"}
    assert await switch.delete_generation_allowed(
        session, [{"type": "api", "id": 1}]) is False

    # S3：两者都 legacy → 放行（迁移前语义）。
    monkeypatch.setitem(switch.DEFAULT_MODES, "workbench", switch.MODE_LEGACY)
    assert await switch.require_delete_write(session, "api") is None
    assert await switch.delete_generation_allowed(
        session, [{"type": "api", "id": 1}]) is True


async def test_delete_preview_gate_uses_delete_domain(
    session, monkeypatch,
) -> None:
    """delete 域自身的接线：对象域放行时仍必须被 delete 域拦。"""
    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    user, proj, var, conv = await _seed_delete_env(session)
    headers = _HEADERS(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "project", "target_ids": [proj.id]},
            headers=headers,
        )
    assert r.status_code == 409, r.text
    assert r.json()["params"] == {"p1": "delete"}


# ---------------------------------------------------------------------------
# 域 7：项目（C6 建项目 / 签票 / 撤销建项目；C7 删项目走域 6 组合判）
# ---------------------------------------------------------------------------


async def test_project_pre_migration_legacy_allows(session, monkeypatch) -> None:
    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    mode = await switch.require_v1_write(session, "project")
    assert mode == switch.MODE_LEGACY


async def _seed_project_env(session, username: str = "b602proj"):
    """用户 + 项目 + 会话（C6 三门的 HTTP 夹具）。"""
    from app.models.ai_action import AIAction
    from app.models.ai_conversation import AIConversation
    from app.models.project import Project
    from app.models.user_ai_permissions import UserAIPermission

    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.flush()
    proj = Project(code=f"b602{username}"[:50], name=username, owner_id=user.id)
    session.add_all([
        proj,
        UserAIPermission(
            user_id=user.id, allow_create=True, allow_update=True,
            allow_delete=True, allow_datasource_query=True,
        ),
    ])
    await session.flush()
    conv = AIConversation(
        project_id=proj.id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    action = AIAction(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="project", action_type="applied", status="applied",
        target_type="project", target_id=proj.id,
        payload_digest="x",
        payload={"code": proj.code, "name": proj.name},
        snapshot_before=None,
        snapshot_after={"code": proj.code, "name": proj.name,
                        "project_id": proj.id},
    )
    session.add(action)
    await session.commit()
    return user, proj, conv, action


async def test_project_endpoints_gate_on_project(session) -> None:
    """C6 三个写端点：apply / confirm-token(project) / undo(project)。

    preview 只读回显不设门，这里也断言它仍可用（门不能误伤读路径）。
    """
    from app.services.ai_assistant.write_actions import build_project_payload

    user, proj, conv, action = await _seed_project_env(session)
    headers = _HEADERS(user.username)
    built = build_project_payload(code="b602new", name="新项目")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/preview",
            json={"conversation_id": conv.id, "code": "b602new", "name": "新项目"},
            headers=headers,
        )
        assert r.status_code == 200, r.text

        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json={"conversation_id": conv.id, "code": "b602new",
                  "name": "新项目", "confirm_token": None},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "project"}

        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "project",
                  "code": "b602new", "name": "新项目",
                  "payload_digest": "x"},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "project"}

        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action.id}/undo",
            json={"conversation_id": conv.id},
            headers=headers,
        )
        assert r.status_code == 409, r.text
        assert r.json()["params"] == {"p1": "project"}

    # 拒绝时零落库：新项目没建出来、原项目没被撤销删掉。
    from app.models.project import Project

    assert (await session.execute(
        select(Project).where(Project.code == "b602new")
    )).scalars().first() is None
    assert await session.get(Project, proj.id) is not None
    assert built["code"] == "b602new"


async def test_project_apply_gate_rejects_without_consuming_ticket(
    session, monkeypatch,
) -> None:
    """apply 门在消费票据之前：拒绝后同一张票在迁移前默认下仍能用。"""
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_project_payload, c4_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    user, proj, conv, _action = await _seed_project_env(session)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    built = build_project_payload(code="b602ticket", name="票据项目")
    token = issue_token(
        c4_payload_digest(built), None, {"account": user.id}, True,
    )
    body = {"conversation_id": conv.id, "code": built["code"],
            "name": built["name"], "confirm_token": token}
    from app.models.project import Project

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 409, r.text
        assert (await session.execute(
            select(Project).where(Project.code == "b602ticket")
        )).scalars().first() is None, "拒绝时零写入"

        # 迁移前默认：同一张票重放成功 → 上次拒绝没消费票据。
        monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json=body, headers=_HEADERS(user.username),
        )
        assert r.status_code == 200, r.text
        assert r.json()["applied"] is True
    assert (await session.execute(
        select(Project).where(Project.code == "b602ticket")
    )).scalars().first() is not None


async def test_c6_generation_gate_blocks_card(session, monkeypatch) -> None:
    """project v2_only：C6 生成不再出卡；迁移前 legacy 出 grant 卡。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.runner import _write_action

    user, proj, conv, _action = await _seed_project_env(session)
    plan = SimpleNamespace(
        capability="create_project", args={"code": "b602gen", "name": "生成项目"},
    )
    out = await _write_action(session, user, conv, plan, "", {})
    assert out.action is None
    assert out.failure is None, "前提被门挡住不算模型失败"

    monkeypatch.setitem(switch.DEFAULT_MODES, "project", switch.MODE_LEGACY)
    out = await _write_action(session, user, conv, plan, "", {})
    assert out.action is not None and out.action["kind"] == "grant"


async def test_delete_project_domain_wins_in_combined_judgment(session) -> None:
    """域 7 接线：默认配置下删项目先被对象域（project）拦。"""
    user, proj, var, conv = await _seed_delete_env(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "project", "target_ids": [proj.id]},
            headers=_HEADERS(user.username),
        )
    assert r.status_code == 409, r.text
    assert r.json()["params"] == {"p1": "project"}


# ---------------------------------------------------------------- 静态守卫：V1 无 Asset 写


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_asset_expr(node: ast.AST) -> bool:
    """``Asset`` 实体或 ``Asset.__table__``（Attribute 链只跟一层）。"""
    if _call_name(node) == "Asset":
        return True
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "__table__"
        and _call_name(node.value) == "Asset"
    )


def _asset_table_method(func: ast.AST) -> str | None:
    """``Asset.__table__.insert/update/delete`` 的方法名；否则 None。"""
    if not isinstance(func, ast.Attribute) or func.attr not in {
        "insert", "update", "delete",
    }:
        return None
    table = func.value
    if isinstance(table, ast.Attribute) and table.attr == "__table__":
        if _call_name(table.value) == "Asset":
            return func.attr
    return None


def _asset_write_forms(tree: ast.AST) -> list[tuple[int, str]]:
    """V1 AI 路径里「可能写 Asset」的调用形态。"""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node.func)
        table_method = _asset_table_method(node.func)
        if name == "Asset":
            hits.append((node.lineno, "Asset(...) 构造"))
        elif table_method is not None:
            hits.append((node.lineno, f"Asset.__table__.{table_method}()"))
        elif name in {"insert", "update", "delete"} and node.args:
            if _is_asset_expr(node.args[0]):
                hits.append((node.lineno, f"{name}(Asset)"))
        elif name == "get" and len(node.args) >= 2 and _is_asset_expr(node.args[0]):
            hits.append((node.lineno, "get(Asset, ...) 整实体读取"))
        elif name == "select" and any(_is_asset_expr(arg) for arg in node.args):
            hits.append((node.lineno, "select(Asset, ...) 整实体读取"))
        elif name == "query" and any(_is_asset_expr(arg) for arg in node.args):
            hits.append((node.lineno, "query(Asset) 整实体读取"))
    return hits


def _v1_ai_sources() -> list[pathlib.Path]:
    """V1 助手路径：services/ai_assistant 顶层（不含 v2/）+ 两个助手路由。"""
    service_dir = ROOT / "app" / "services" / "ai_assistant"
    files = sorted(p for p in service_dir.glob("*.py"))
    files.extend([
        ROOT / "app" / "routers" / "ai_assistant.py",
        ROOT / "app" / "routers" / "ai_assist.py",
    ])
    return files


def test_asset_write_scanner_discriminates_read_forms() -> None:
    """扫描器自证：该抓的抓、该放的放（防止守卫只认一种形态而假绿）。"""
    def hits(code: str) -> list[tuple[int, str]]:
        return _asset_write_forms(ast.parse(code))

    assert hits("x = Asset()")
    assert hits("models.Asset(name='a')")
    assert hits("session.execute(insert(Asset))")
    assert hits("session.delete(Asset)")
    assert hits("session.get(Asset, 1)")
    assert hits("session.execute(select(Asset))")
    assert hits("session.execute(select(Asset, User))")
    assert hits("session.execute(Asset.__table__.insert().values(name='a'))")
    assert hits("session.execute(Asset.__table__.update().values(name='a'))")
    assert hits("session.execute(insert(Asset.__table__))")
    assert hits("session.query(Asset)")
    assert hits("session.execute(select(Asset.id, Asset.name))") == []
    assert hits("session.execute(insert(Other.__table__))") == []
    assert hits("session.execute(Other.__table__.insert())") == []
    assert hits("session.query(Asset.id)") == []
    assert hits("session.get(User, 1)") == []
    assert hits("cache.get('k', 0)") == []
    assert hits("# Asset()\ns = 'Asset()'\n") == []


def test_v1_ai_sources_have_no_asset_write() -> None:
    findings: list[str] = []
    for path in _v1_ai_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for line, form in _asset_write_forms(tree):
            findings.append(f"{path.relative_to(ROOT)}:{line} {form}")
    assert not findings, (
        "V1 AI 路径出现 Asset 写形态（资源库域已 v2_only）：\n" + "\n".join(findings)
    )
