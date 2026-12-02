"""助手数据源选择守卫（2026-11-03 两级化后保留）。

项目级 AI 配置已删除；公开项目不再是「项目 Key 可见性」的载体。本文件
只保留与 AI 配置模型无关的两条守卫：多数据源不替用户猜、数据源闸异常
必须留下可观测日志。
"""
from __future__ import annotations

import logging

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_config import AIConfig
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret

from app.services.ai_assistant.permissions import UserAIPermissions

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def _seed_public_project(session, username: str, model: str = "pub-model"):
    """公开项目 + 一条项目作用域 AI 配置（公开项目的「看得见但不该能用」面）。"""
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"pub{username}", name=username, owner_id=u.id,
                   is_public=True)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/p")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    cfg = AIConfig(
        name="pub-ai", scope="system", base_url="http://ai.local/v1", model=model,
        api_key_enc=encrypt_secret("sk"), is_enabled=True, default_all=True)
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return u, proj, api, ex, cfg


async def _add_member(session, proj, user_id: int):
    session.add(ProjectMember(project_id=proj.id, user_id=user_id, role="viewer"))
    await session.commit()


# ---------------------------------------------------------------------------
# IMP-1：项目作用域 Key 只对成员开放（HTTP 层）
# ---------------------------------------------------------------------------


async def test_multiple_usable_sources_are_not_guessed(session, monkeypatch):
    """项目内两个都准入的数据源 → C8 不生成（不替用户选一个）。

    审计 MIN-6 变异 A 实测：把 ``usable[0] if len(usable) == 1`` 改成
    「取第一个」后，原有 34 条 C8 用例全绿——这条就是补那个盲区。
    """
    import app.services.ai_assist as ai_assist_mod
    from app.models.data_source import DataSource
    from app.services.ai_assistant.conversations import create_global_conversation
    from app.services.ai_assistant.runner import run_assistant_turn

    u, proj, api, ex, cfg = await _seed_public_project(session, "ps5")
    for i in (1, 2):
        session.add(DataSource(
            project_id=proj.id, name=f"ds{i}", db_type="mysql",
            host="127.0.0.1", port=3306, database_name="demo",
            username="u", password_enc="enc",
        ))
    await session.commit()

    conv = await create_global_conversation(session, user_id=u.id, title="t")
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=u.id, conversation_id=conv.id, project_id=proj.id,
        capability="sql", action="create",
    ))
    await session.commit()

    calls = {"n": 0}

    async def fake_generate(session_, datasource, intent, **kw):
        calls["n"] += 1
        return {"sql": "SELECT 1", "explain": "x", "run_ok": True,
                "sample_rows": [], "error": None, "capture_suggestions": []}

    monkeypatch.setattr(ai_assist_mod, "generate_sql", fake_generate)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="生成一条查询订单的 SQL",
        locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "多个可用数据源时必须不猜（回手册让用户点名）"
    assert calls["n"] == 0, "不猜的前提下不得白跑模型"


# ---------------------------------------------------------------------------
# 审计 MIN-1：数据源闸的异常要可观测，不能静默换源
# ---------------------------------------------------------------------------


async def test_datasource_gate_error_is_observable(session, monkeypatch, caplog):
    """闸抛非权限类异常时，必须留下可查的 warning（而不是无声跳过）。

    静默 ``except Exception: continue`` 的后果：源 A 因故障被排除，
    系统改用源 B，而日志里查不到「为什么没用 A」。审计 MIN-1 实测过
    这种静默换源。
    """
    import app.services.ai_assist as ai_assist_mod
    from app.models.data_source import DataSource
    from app.services.ai_assistant.conversations import create_global_conversation
    from app.services.ai_assistant.runner import run_assistant_turn

    u, proj, api, ex, cfg = await _seed_public_project(session, "ps6")
    ds = DataSource(
        project_id=proj.id, name="broken-gate", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="u", password_enc="enc",
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    conv = await create_global_conversation(session, user_id=u.id, title="t")
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=u.id, conversation_id=conv.id, project_id=proj.id,
        capability="sql", action="create",
    ))
    await session.commit()

    async def boom(*a, **kw):
        raise RuntimeError("gate exploded")

    # 闸是函数内 import（runner._c8_datasource），必须打在真源模块上
    import app.services.step_runner as step_runner_mod

    monkeypatch.setattr(step_runner_mod, "check_datasource_project_access", boom)
    monkeypatch.setattr(
        ai_assist_mod, "generate_sql",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不该生成")),
    )

    with caplog.at_level(logging.WARNING, logger="app.services.ai_assistant.runner"):
        turn = await run_assistant_turn(
            session, u, conversation_id=conv.id,
            message="生成一条查询订单的 SQL", locale="zh-CN",
            context={"route": "/api", "project_id": proj.id, "api_id": api.id},
            permissions=_ALL_PERMISSIONS,
        )
    assert turn.action is None
    assert any("broken-gate" in r.message or str(ds.id) in r.message
               for r in caplog.records), (
        "闸异常必须留下可查的 warning（否则静默换源无从归因）"
    )
