"""公开项目的作用域边界（第五轮审计 IMP-1 + 三条守卫补齐）。

口径分两层，不要混：

- **读接口**：公开项目的接口对登录用户可见（``_visible_clause`` 含
  ``is_public``）——这是产品行为，本文件不动它；
- **用项目 Key**：只有 owner / 项目成员 / admin。公开项目的访客能看接口，
  但不能消耗该项目的 AI 配额、把用量记到别人账上。

审计 IMP-1 实测过：非成员拿公开项目 id 调 ``/ai/assistant/config`` 能读到
配置名与模型名，且 ``/stream`` 会用该项目 Key 出站。两条边界分开钉住，
免得「可见」被顺手当成「可用」。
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
        name="pub-ai", scope="project", project_id=proj.id,
        base_url="http://ai.local/v1", model=model,
        api_key_enc=encrypt_secret("sk"), is_enabled=True, priority=1,
    )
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


async def test_outsider_cannot_read_public_project_ai_config(session):
    """非成员带公开项目 id 问配置：不得返回该项目的配置名与模型名。

    变异锚点：``resolve_ai_settings`` 里去掉成员收敛 → 本用例红
    （恢复成 configured=True + model=pub-secret）。
    """
    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps1", model="pub-secret")
    outsider = User(username="ps1o", password_hash=hash_password("p"))
    session.add(outsider)
    await session.commit()
    await session.refresh(outsider)

    async with _client() as c:
        r = await c.get(
            "/api/v1/ai/assistant/config", params={"project_id": proj.id},
            headers=_bearer("ps1o"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["configured"] is False, body
        assert body["model"] != "pub-secret", body
        assert body["name"] != "pub-ai", body


async def test_member_can_read_public_project_ai_config(session):
    """反向（该放的放）：成员问同一个公开项目必须拿到配置。

    只做「一律拒绝」的闸会把合法成员一起挡掉，所以这条与上一条成对。
    """
    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps2", model="pub-ok")
    member = User(username="ps2m", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    await _add_member(session, proj, member.id)

    async with _client() as c:
        r = await c.get(
            "/api/v1/ai/assistant/config", params={"project_id": proj.id},
            headers=_bearer("ps2m"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["configured"] is True, body
        assert body["model"] == "pub-ok", body


async def test_owner_resolves_own_public_project_config(session):
    """反向：owner 对自己的公开项目必须能解析出配置（不因 is_public 被连坐）。"""
    from app.services.ai_assist import resolve_ai_settings

    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps3", model="owner-model")
    settings = await resolve_ai_settings(session, proj.id, user=owner)
    assert settings is not None
    assert settings.ai_config_id == cfg.id
    assert settings.model == "owner-model"


# ---------------------------------------------------------------------------
# IMP-1：service 层同一判据（runner / 其他调用方共用 resolve_ai_settings）
# ---------------------------------------------------------------------------


async def test_outsider_does_not_resolve_public_project_key(session):
    """非成员解析公开项目的 AI 配置：不得落到该项目的 project-scope 行。

    允许返回 None 或平台级（env / 个人系统行）配置——不允许的是
    「拿这个项目的 Key」。断言用 ``ai_config_id`` 精确对准这一点。
    """
    from app.services.ai_assist import resolve_ai_settings

    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps4", model="leak-model")
    outsider = User(username="ps4o", password_hash=hash_password("p"))
    session.add(outsider)
    await session.commit()
    await session.refresh(outsider)

    settings = await resolve_ai_settings(session, proj.id, user=outsider)
    assert getattr(settings, "ai_config_id", None) != cfg.id, (
        "非成员不得解析出公开项目的项目级 AI 配置"
    )
    assert getattr(settings, "model", None) != "leak-model"


# ---------------------------------------------------------------------------
# IMP-1 续：源切换器不得成为后门（判据必须同源）
# ---------------------------------------------------------------------------


async def test_source_switch_cannot_bypass_member_gate(session):
    """非成员不得通过 source=binding 拿到公开项目的项目级 Key。

    第 0.5 层只管默认链路；``resolve_with_source`` 的 binding 分支自己判
    「scope=project + project_id 归属 + Key 非空」，不同步成员口径的话，
    任何能传 source 的入口都能绕过。当前两个 source 入口（模板助手 /
    SQL 助手）都有 ProjectWriteDep 成员闸，属于纵深防御——但判据分散
    迟早漂移，所以这里与第 0.5 层共用同一个判据。
    """
    from app.services.ai_assist import resolve_with_source

    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps7", model="switch-leak")
    outsider = User(username="ps7o", password_hash=hash_password("p"))
    session.add(outsider)
    await session.commit()
    await session.refresh(outsider)

    settings, _warn = await resolve_with_source(
        session, proj.id, {"kind": "binding", "binding_id": cfg.id},
        user=outsider,
    )
    assert getattr(settings, "ai_config_id", None) != cfg.id, (
        "非成员不得通过源切换拿到公开项目的项目级 Key"
    )
    assert getattr(settings, "model", None) != "switch-leak"


async def test_source_switch_still_works_for_member(session):
    """反向：成员用同一个 source 必须仍拿到那条配置（不连坐）。"""
    from app.services.ai_assist import resolve_with_source

    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps8", model="switch-ok")
    member = User(username="ps8m", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    await _add_member(session, proj, member.id)

    settings, _warn = await resolve_with_source(
        session, proj.id, {"kind": "binding", "binding_id": cfg.id},
        user=member,
    )
    assert settings is not None
    assert settings.ai_config_id == cfg.id
    assert settings.model == "switch-ok"


async def test_internal_call_without_user_keeps_project_scope(session):
    """user=None（无身份上下文）保持既有行为：项目行照旧解析。

    内部调用没有用户身份，第 0.5 层不能把它们一并拒掉——否则快照/后台
    路径会突然「AI 未配置」。
    """
    from app.services.ai_assist import resolve_ai_settings

    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps9", model="internal-ok")
    settings = await resolve_ai_settings(session, proj.id)  # 不传 user
    assert settings is not None
    assert settings.ai_config_id == cfg.id
    assert settings.model == "internal-ok"


async def test_outsider_stream_does_not_use_public_project_key(session, monkeypatch):
    """非成员带公开项目上下文走 /stream：不得用该项目 Key 出站。

    这是 IMP-1 的用户可见面——``/config`` 只是泄露配置名，``/stream`` 才是
    真的消耗项目配额、把用量记进项目账。双向：成员走同一路径必须真的用到
    该项目配置，否则「谁都没调模型」也能让本用例通过。
    """
    import app.services.ai_assistant.runner as runner_mod

    owner, proj, api, ex, cfg = await _seed_public_project(
        session, "ps10", model="stream-key")
    member = User(username="ps10m", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    await _add_member(session, proj, member.id)
    outsider = User(username="ps10o", password_hash=hash_password("p"))
    session.add(outsider)
    await session.commit()
    await session.refresh(outsider)

    seen: list = []

    async def fake_call(settings, messages):
        seen.append(settings)
        return "答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    # 消息必须走 query_apis 分支：target_project_id 只在那里赋值
    # （spec D19「配置跟着动作目标走」），手册问答用的是个人/全局配置，
    # 不涉及项目 Key，测不到本用例要测的东西。
    body = {
        "message": "这个项目有哪些接口",
        "locale": "zh-CN",
        "context": {"route": "/api", "project_id": proj.id, "api_id": api.id},
    }

    async with _client() as c:
        # 成员：证明这条路径确实会调模型并用该项目配置
        seen.clear()
        r = await c.post(
            "/api/v1/ai/assistant/stream", json=body, headers=_bearer("ps10m"),
        )
        assert r.status_code == 200, r.text[:300]
        assert seen, "成员走该路径应真的调用模型（否则本用例无意义）"
        assert seen[0].ai_config_id == cfg.id

        # 非成员：不得用该项目 Key（没配模型就不调，也算通过）
        seen.clear()
        r2 = await c.post(
            "/api/v1/ai/assistant/stream", json=body, headers=_bearer("ps10o"),
        )
        assert r2.status_code == 200, r2.text[:300]
        assert all(
            getattr(s, "ai_config_id", None) != cfg.id for s in seen
        ), "非成员不得用公开项目的 Key 出站"


# ---------------------------------------------------------------------------
# 守卫补齐（审计 MIN-6 变异 A）：多源不猜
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
        )
    assert turn.action is None
    assert any("broken-gate" in r.message or str(ds.id) in r.message
               for r in caplog.records), (
        "闸异常必须留下可查的 warning（否则静默换源无从归因）"
    )
