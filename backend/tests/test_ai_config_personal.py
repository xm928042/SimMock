"""两级 AI 配置解析（2026-11-03）：个人链优先，系统链兜底，环境变量已退场。

优先级（resolve_ai_settings 的注释是唯一真源）：
  对话 pin > 个人默认 > 最新个人 > 系统默认（可访问）> 最新可访问系统 > None
"""
from __future__ import annotations

import pytest

from app.config import get_settings
from sqlalchemy import select

from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings
from app.services.ai_usage import record_usage
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    # 兜底层已删除；仍显式设一套环境变量，证明它们不再参与解析。
    monkeypatch.setenv("SIMMOCK_AI_BASE_URL", "http://env.local/v1")
    monkeypatch.setenv("SIMMOCK_AI_API_KEY", "env-key")
    monkeypatch.setenv("SIMMOCK_AI_MODEL", "env-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _user(session, username="alice", *, admin=False):
    u = User(username=username, password_hash="x", is_admin=admin)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


def _system(name, model="sys", *, default=False, default_all=True,
            enabled=True, key="sk-system"):
    return AIConfig(
        name=name, scope="system", base_url="http://ai.local/v1", model=model,
        api_key_enc=encrypt_secret(key) if key else None,
        is_enabled=enabled, is_default=default, default_all=default_all,
    )


def _personal(owner, name, model="mine", *, enabled=True, key="sk-mine"):
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model=model,
        api_key_enc=encrypt_secret(key) if key else None,
        is_enabled=enabled,
    )


async def test_no_config_returns_none_even_with_env(session):
    """环境变量兜底已彻底移除：没有任何配置行时解析结果为 None。"""
    u = await _user(session)
    assert await resolve_ai_settings(session, None, user=u) is None


async def test_newest_personal_wins_over_system_default(session):
    u = await _user(session)
    session.add(_system("sys", model="m-sys", default=True))
    await session.commit()
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None
    assert s.source == "personal"
    assert s.model == "m-mine"


async def test_personal_default_pointer_beats_newer_personal(session):
    u = await _user(session)
    first = _personal(u, "first", model="m-first")
    session.add(first)
    await session.commit()
    await session.refresh(first)
    u.default_ai_config_id = first.id
    await session.commit()

    session.add(_personal(u, "second", model="m-second"))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-first"


async def test_disabled_personal_is_skipped(session):
    u = await _user(session)
    session.add(_personal(u, "old", model="m-old"))
    await session.commit()
    session.add(_personal(u, "new-disabled", model="m-new", enabled=False))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-old"


async def test_disabled_default_pointer_falls_to_newest_enabled_personal(session):
    """默认被停用后自动顺延到最新启用个人配置。"""
    u = await _user(session)
    older = _personal(u, "older", model="m-older")
    session.add(older)
    await session.commit()
    await session.refresh(older)
    newer = _personal(u, "newer", model="m-newer")
    session.add(newer)
    await session.commit()
    await session.refresh(newer)

    newer.is_enabled = False
    u.default_ai_config_id = newer.id  # 悬空/停用的指针
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-older"


async def test_keyless_personal_falls_through_to_next_personal(session):
    u = await _user(session)
    session.add(_personal(u, "valid", model="m-valid"))
    await session.commit()
    session.add(_personal(u, "keyless", model="m-keyless", key=None))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-valid"


async def test_system_default_used_when_no_personal(session):
    u = await _user(session)
    session.add(_system("default", model="m-default", default=True))
    await session.commit()
    session.add(_system("newer-not-default", model="m-newer"))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.source == "system"
    assert s.model == "m-default"


async def test_newest_accessible_system_when_no_default_flag(session):
    u = await _user(session)
    session.add(_system("older", model="m-older"))
    await session.commit()
    session.add(_system("newer", model="m-newer"))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-newer"


async def test_ungranted_system_is_invisible_to_normal_user(session):
    u = await _user(session)
    session.add(_system("granted-all", model="m-all", default=True,
                        default_all=False))
    await session.commit()
    session.add(_system("granted-me", model="m-granted", default_all=False))
    await session.commit()
    row = (await session.execute(
        select(AIConfig).where(AIConfig.name == "granted-me")
    )).scalar_one()
    session.add(AIConfigUserGrant(system_config_id=row.id, user_id=u.id))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    # 没有 default_all、但被单独授权的行可用；未授权的 default_all=0 行不可用。
    assert s.model == "m-granted"


async def test_ungranted_default_all_false_system_is_not_default(session):
    u = await _user(session)
    session.add(_system("secret", model="m-secret", default=True,
                        default_all=False))
    await session.commit()

    assert await resolve_ai_settings(session, None, user=u) is None


async def test_admin_sees_all_enabled_system_configs(session):
    admin = await _user(session, "root", admin=True)
    session.add(_system("secret", model="m-secret", default=True,
                        default_all=False))
    await session.commit()
    session.add(_system("other", model="m-other", default_all=False))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=admin)
    assert s.model == "m-secret"


async def test_background_without_user_only_uses_system_default(session):
    session.add(_system("default", model="m-default", default=True,
                        default_all=False))
    await session.commit()
    session.add(_system("other", model="m-other", default_all=False))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=None)
    assert s.model == "m-default"


async def test_valid_pin_wins_over_personal_default(session):
    u = await _user(session)
    session.add(_system("pinned", model="m-pinned", default_all=True))
    await session.commit()
    pinned = (await session.execute(
        select(AIConfig).where(AIConfig.name == "pinned")
    )).scalar_one()
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()

    s = await resolve_ai_settings(
        session, None, user=u, preferred_config_id=pinned.id)
    assert s.model == "m-pinned"
    assert s.source == "system"


async def test_invalid_pin_fails_closed_instead_of_falling_back(session):
    u = await _user(session)
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()

    # 999999 不存在 → 返回 None，而不是静默换成个人配置
    assert await resolve_ai_settings(
        session, None, user=u, preferred_config_id=999999) is None


async def test_pin_to_disabled_config_fails_closed(session):
    u = await _user(session)
    cfg = _personal(u, "mine", model="m-mine", enabled=False)
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)

    assert await resolve_ai_settings(
        session, None, user=u, preferred_config_id=cfg.id) is None


async def test_pin_to_other_users_personal_config_fails_closed(session):
    alice = await _user(session, "alice")
    bob = await _user(session, "bob")
    cfg = _personal(alice, "alice-mine", model="m-alice")
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)

    assert await resolve_ai_settings(
        session, None, user=bob, preferred_config_id=cfg.id) is None


async def test_record_usage_allows_null_project(session):
    u = await _user(session)
    row = await record_usage(
        session, project_id=None, user_id=u.id, model="m1",
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )
    assert row is not None
    assert row.project_id is None


async def test_system_config_as_user_default_beats_personal(session):
    """用户显式把系统配置设为默认后，它要排在个人配置之前。"""
    u = await _user(session)
    sysrow = _system("sys-picked", model="m-picked", default=False)
    session.add(sysrow)
    await session.commit()
    await session.refresh(sysrow)
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()
    u.default_ai_config_id = sysrow.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None
    assert s.model == "m-picked"
    assert s.source == "system"


async def test_pin_beats_system_user_default(session):
    u = await _user(session)
    sysrow = _system("sys-picked", model="m-picked")
    pinned = _personal(u, "pinned", model="m-pinned")
    session.add_all([sysrow, pinned])
    await session.commit()
    await session.refresh(sysrow)
    await session.refresh(pinned)
    u.default_ai_config_id = sysrow.id
    await session.commit()

    s = await resolve_ai_settings(
        session, None, user=u, preferred_config_id=pinned.id)
    assert s is not None and s.model == "m-pinned"


async def test_revoked_system_user_default_falls_back_to_personal(session):
    u = await _user(session)
    sysrow = _system("sys-granted", model="m-granted", default_all=False)
    session.add(sysrow)
    await session.commit()
    await session.refresh(sysrow)
    session.add(AIConfigUserGrant(system_config_id=sysrow.id, user_id=u.id))
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()
    u.default_ai_config_id = sysrow.id
    await session.commit()

    grant = (await session.execute(select(AIConfigUserGrant))).scalar_one()
    await session.delete(grant)
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-mine"


async def test_disabled_system_user_default_falls_back_to_personal(session):
    u = await _user(session)
    sysrow = _system("sys-picked", model="m-picked")
    session.add(sysrow)
    await session.commit()
    await session.refresh(sysrow)
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()
    u.default_ai_config_id = sysrow.id
    await session.commit()

    sysrow.is_enabled = False
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-mine"


async def test_regranted_system_user_default_restores(session):
    """撤销授权指针保留；重新授权后恢复为默认（动态回退，不是一次性清空）。"""
    u = await _user(session)
    sysrow = _system("sys-granted", model="m-granted", default_all=False)
    session.add(sysrow)
    await session.commit()
    await session.refresh(sysrow)
    session.add(AIConfigUserGrant(system_config_id=sysrow.id, user_id=u.id))
    await session.commit()
    u.default_ai_config_id = sysrow.id
    await session.commit()

    grant = (await session.execute(select(AIConfigUserGrant))).scalar_one()
    await session.delete(grant)
    await session.commit()
    assert await resolve_ai_settings(session, None, user=u) is None

    session.add(AIConfigUserGrant(system_config_id=sysrow.id, user_id=u.id))
    await session.commit()
    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-granted"


async def test_dangling_system_default_pointer_falls_through(session):
    u = await _user(session)
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()
    u.default_ai_config_id = 999999  # 不存在的行
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-mine"


async def test_pointer_to_other_users_personal_falls_back(session):
    """默认指针指向他人的个人配置：按不可访问处理，回退到本人配置，不泄露他人配置。"""
    alice = await _user(session)
    bob = await _user(session, "bob")
    session.add(_personal(alice, "alice-mine", model="m-alice"))
    bobrow = _personal(bob, "bob-mine", model="m-bob")
    session.add(bobrow)
    await session.commit()
    await session.refresh(bobrow)
    alice.default_ai_config_id = bobrow.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=alice)
    assert s is not None
    assert s.model == "m-alice"
    assert s.source == "personal"


async def test_pointer_to_keyless_system_falls_back_to_personal(session):
    """指针指向无 Key 的系统配置：不可用，回退到个人配置。"""
    u = await _user(session)
    sysrow = _system("sys-keyless", model="m-keyless", key=None)
    session.add(sysrow)
    await session.commit()
    await session.refresh(sysrow)
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()
    u.default_ai_config_id = sysrow.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-mine"


async def test_default_all_toggle_falls_back_then_restores(session):
    """default_all 关闭 → 指针保留但解析回退；重新打开 → 自动恢复为默认。"""
    u = await _user(session)
    sysrow = _system("sys-toggle", model="m-toggle", default_all=True)
    session.add(sysrow)
    await session.commit()
    await session.refresh(sysrow)
    session.add(_personal(u, "mine", model="m-mine"))
    await session.commit()
    u.default_ai_config_id = sysrow.id
    await session.commit()

    assert (await resolve_ai_settings(session, None, user=u)).model == "m-toggle"

    sysrow.default_all = False
    await session.commit()
    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-mine"

    refreshed = await session.get(User, u.id)
    assert refreshed.default_ai_config_id == sysrow.id  # 指针未被清

    sysrow.default_all = True
    await session.commit()
    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None and s.model == "m-toggle"
