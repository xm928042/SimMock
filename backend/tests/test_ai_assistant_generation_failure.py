"""生成失败的降级契约（审计 I-5 / spec §10 / Review Focus 5）。

修之前：C4/C5/C8 生成失败一律 `return None` → 上层静默回落手册——
模型被调用了最多 3 轮，token 一条不记，用户只看到一段「答非所问」的
手册问答，完全不知道生成失败过。两件事一起坏：
- 账本少算（成本报表与用量配额都失真，而且失真方向只会是少算）；
- 用户被蒙（看起来像"助手不懂我"，而不是"生成没成"）。

本文件钉四件事：
1. 模型已调过但失败 → 回落手册 + notice（含脱敏后的原因）+ 用量入账；
2. 失败那几轮**累计**入账（不是只记最后一轮）；
3. 前提不满足（没调模型）→ 不给 notice（正常的"不猜"，不打扰用户）；
4. notice 跟着消息落库，刷新历史仍在。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

import app.services.ai_assist as ai_mod
import app.services.ai_assistant.runner as runner_mod
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.ai_usage import AIUsage
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.secret_box import encrypt_secret

# B6-02 域 3：本文件钉的是迁移前 V1 的 C4/C5/C8 生成路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1(
    "bank_variable", "workbench", "bank_operation", "steps",
)

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)

C5_MSG = "给这个接口加前置步骤"
C4_MSG = "给这个接口生成响应模板"
C8_MSG = "生成一条查询订单的 SQL"


async def _seed(session, tag: str, *, datasource: bool = True, ops: bool = True):
    from app.models.data_source import DataSource

    u = User(username=f"f{tag}", password_hash="x")
    session.add(u)
    session.add(AIConfig(
        name=f"sys-{tag}", scope="system", base_url="http://ai.local/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
        ))
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"f{tag}", name=f"proj-{tag}", owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path=f"/f{tag}")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    if ops:
        session.add(BankOperation(
            project_id=proj.id, name="查订单", op_type="db_query",
            sql_text="SELECT id FROM orders WHERE id = 1",
        ))
        await session.commit()
    if datasource:
        session.add(DataSource(
            project_id=proj.id, name="ds", db_type="mysql", host="127.0.0.1",
            port=3306, database_name="demo", username="u", password_enc="enc",
        ))
        await session.commit()
    return u, proj, api, ex


async def _grant(session, user, project, conv_id, capability, action="update"):
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=project.id,
        capability=capability, action=action,
    ))
    await session.commit()


def _ctx(proj, api):
    return {"route": "/api", "project_id": proj.id, "api_id": api.id}


async def _usage_rows(session, project_id: int) -> list[AIUsage]:
    # record_usage 用独立 session 提交；先结束本 session 的事务快照
    # （MySQL REPEATABLE READ），否则查不到那一条。
    await session.commit()
    return list((await session.execute(
        select(AIUsage).where(AIUsage.project_id == project_id)
    )).scalars().all())


async def test_c5_failure_sets_notice_and_records_usage(session, monkeypatch):
    """C5 生成抛错 → 回落手册 + 说明 + 失败轮次入账。

    变异验证：把 _pre_steps_action 里 except 分支的
    `return ActionOutcome(None, str(exc), ...)` 改回 `return None` → 两条断言红
    （notice 为空、用量行 0）。
    """
    u, proj, api, ex = await _seed(session, "c5")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps")

    async def boom(*_a, **_kw):
        # 模拟"模型已经调过一轮才挂"：用量必须已经累计进来
        ai_mod._accumulate_usage({"prompt_tokens": 12, "completion_tokens": 3})
        raise RuntimeError(
            "上游超时：api_key=sk-live-ABC123 无效 "
            "https://admin:hunter2@llm.internal/v1/chat?token=zzz")

    monkeypatch.setattr(ai_mod, "generate_pre_steps", boom)
    # 手册兜底那一次模型调用与账本无关（stub 不写 usage），单独隔离
    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C5_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert turn.answer == "手册答案", "失败要回落手册，不能空回复"
    assert turn.notice and "生成未完成" in turn.notice
    assert "上游超时" in turn.notice, "用户要看到原因"
    assert "sk-live-ABC123" not in turn.notice, "原因里的凭据必须脱敏"
    assert "hunter2" not in turn.notice, "URL userinfo 也要剥掉"
    assert "zzz" not in turn.notice, "URL 敏感 query 值要遮住"
    assert "llm.internal" in turn.notice, "host 保留：用户要知道连的是哪个地址"
    assert "***" in turn.notice

    rows = await _usage_rows(session, proj.id)
    assert len(rows) == 1, "失败轮次也要入账"
    assert rows[0].total_tokens == 15


async def test_c4_failure_sets_notice(session, monkeypatch):
    """C4 生成返回空模板 + error → notice 用 assist 的可读错误。"""
    u, proj, api, ex = await _seed(session, "c4")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template")

    async def fake_assist(*_a, **_kw):
        return {"template": "", "error": "所有轮次均未通过试运行", "attempts": 3}

    monkeypatch.setattr(ai_mod, "assist", fake_assist)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C4_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert turn.notice and "所有轮次均未通过试运行" in turn.notice


async def test_c4_passes_conversation_selected_config(session, monkeypatch):
    """项目链为空时，C4 生成沿用会话里选中的个人配置（接线点）。"""
    u, proj, api, ex = await _seed(session, "c4sel")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template")
    conv.selected_config_id = 4244
    await session.commit()

    seen: dict = {}

    async def fake_assist(*_a, **_kw):
        seen["preferred"] = _kw.get("preferred_config_id", "missing")
        return {"template": "ok", "explain": "", "render_ok": True}

    monkeypatch.setattr(ai_mod, "assist", fake_assist)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C4_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None and turn.action["kind"] == "diff", turn.action
    assert seen["preferred"] == 4244, "会话选中的个人配置必须传给生成层"


async def test_c8_failure_sets_notice(session, monkeypatch):
    """C8 生成抛错 → 同样回落 + 说明（与 C4/C5 同口径）。"""
    u, proj, api, ex = await _seed(session, "c8")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "create")

    async def boom(*_a, **_kw):
        raise RuntimeError("数据源连接失败")

    monkeypatch.setattr(ai_mod, "generate_sql", boom)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C8_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert turn.notice and "数据源连接失败" in turn.notice


async def test_no_notice_when_prerequisite_missing(session, monkeypatch):
    """前提不满足（没有数据源）→ 不调模型，也不给降级说明。

    变异验证：把 _account_generation_failure 开头的 `if outcome.failure is None`
    删掉 → notice 变成"生成未完成，已改为手册指引"（前提不满足也提示），断言红。
    """
    u, proj, api, ex = await _seed(session, "nod", datasource=False)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "create")

    called = {"n": 0}

    async def boom(*_a, **_kw):
        called["n"] += 1
        raise AssertionError("前提不满足时不该调模型")

    monkeypatch.setattr(ai_mod, "generate_sql", boom)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C8_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert called["n"] == 0
    assert turn.notice is None, "没调模型就没有失败可说明，别打扰用户"
    assert turn.answer == "手册答案"


async def test_notice_is_persisted_with_the_message(session, monkeypatch):
    """notice 要跟着消息落库：刷新历史仍看得到"为什么没生成"。"""
    u, proj, api, ex = await _seed(session, "per")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps")

    async def boom(*_a, **_kw):
        raise RuntimeError("模型未启用")

    monkeypatch.setattr(ai_mod, "generate_pre_steps", boom)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C5_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    row = (await session.execute(
        select(AIMessage).where(AIMessage.id == turn.conversation_id * 0 + 0)
    )).scalars().all()
    assert row == []  # 防呆：上面那条查询不该命中任何东西
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv.id)
    )).scalars().all()
    assistant = [m for m in msgs if m.role == "assistant"][-1]
    assert (assistant.meta or {}).get("notice") == turn.notice


def test_usage_accumulator_normalizes_both_key_styles():
    """累计要按归一后的口径相加：两种键名混用不能只算一半。

    变异验证：把 _accumulate_usage 里的 normalize_usage 换成直接取
    usage["total_tokens"] → 第二段（input/output 键）加不进去，断言红。
    """
    ai_mod.reset_usage_total()
    ai_mod._accumulate_usage({"prompt_tokens": 10, "completion_tokens": 5,
                              "total_tokens": 15})
    ai_mod._accumulate_usage({"input_tokens": 7, "output_tokens": 3})
    assert ai_mod.get_usage_total() == {
        "prompt_tokens": 17, "completion_tokens": 8, "total_tokens": 25,
    }
    ai_mod.reset_usage_total()
    assert ai_mod.get_usage_total() == {}


# ---- 真生成链路：多轮回喂的累计 ----

class _FakeResp:
    def __init__(self, status_code, text="", json_data=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data
        self.headers = {}

    def json(self):
        return self._json


class _FakeAsyncClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.posts = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        self.posts.append((url, dict(json), dict(headers or {})))
        return self._responses.pop(0)


def _patch_net(monkeypatch, fake):
    async def _ok_url(url, **kwargs):
        return True, ""

    async def _pinned(client, url, **kwargs):
        kwargs.pop("extensions", None)
        return await client.post(url, **kwargs)

    monkeypatch.setattr(ai_mod, "_check_outbound_url", _ok_url)
    monkeypatch.setattr(ai_mod, "_pinned_post", _pinned)
    monkeypatch.setattr(ai_mod, "_client_for", lambda proxy, timeout: fake)


def _bad_json_body():
    """合法响应 + 不可解析的内容：走「解析失败 → 回喂重试」那条路。"""
    return {
        "model": "m1",
        "choices": [{"finish_reason": "stop",
                     "message": {"content": "这不是 JSON"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                  "total_tokens": 15},
    }


async def test_failed_rounds_accumulate_not_just_the_last(session, monkeypatch):
    """三轮解析失败 → 账本记 45，不是最后一轮的 15。

    这条是审计 I-5 的核心：attempt_logger 只在成功/试运行失败时回调，
    解析失败那几轮它**不回调**——所以累计必须挂在 _call_llm 拿到响应的地方。
    """
    fake = _FakeAsyncClient([_FakeResp(200, "", _bad_json_body()) for _ in range(3)])
    _patch_net(monkeypatch, fake)

    ai_mod.reset_usage_total()
    result = await ai_mod.generate_pre_steps(
        session, 0, "生成前置步骤",
        allowed_ids={1},
        catalog="- op_id=1｜查订单｜db_query｜SELECT 1",
        override={"api_key": "k", "base_url": "https://api.example.com/v1",
                  "model": "m1"},
    )
    assert result["steps"] == [] and result["attempts"] == 3
    assert len(fake.posts) == 3
    assert ai_mod.get_usage_total() == {
        "prompt_tokens": 30, "completion_tokens": 15, "total_tokens": 45,
    }
    # 旧口径（只记最后一轮）仍是 15——两条口径并存，互不覆盖
    assert ai_mod.get_last_usage()["total_tokens"] == 15


async def test_generation_failure_log_is_redacted(session, monkeypatch, caplog):
    """回落日志同样不许带凭据（审计 I-2 的另一面）。

    `notice` 已经脱敏，但 `logger.warning("C5 生成失败，回落手册：%s", str(exc))`
    是**另一条**出口：同一个异常，一个去了用户界面，一个去了日志。只修前者
    等于只堵了一半——日志通常比界面更容易被第三方读到。
    """
    import logging

    u, proj, api, ex = await _seed(session, "log")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps")

    async def boom(*_a, **_kw):
        raise RuntimeError("401 无效 key：sk-live-ABC123")

    monkeypatch.setattr(ai_mod, "generate_pre_steps", boom)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    with caplog.at_level(logging.WARNING, logger="app.services.ai_assistant.runner"):
        await run_assistant_turn(
            session, u, conversation_id=conv.id, message=C5_MSG, locale="zh-CN",
            context=_ctx(proj, api),
            permissions=_ALL_PERMISSIONS,
        )

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "生成失败" in text, "回落必须留日志，否则失败无从归因"
    assert "sk-live-ABC123" not in text, f"日志泄露凭据：{text}"


async def test_empty_exception_message_still_counts_as_failure(session, monkeypatch):
    """无消息异常（`raise TimeoutError()`）也要入账 + 提示。

    审计 I-5 自查发现的回归：判据写成 `if not outcome.failure` 时，
    `str(exc) == ""` 会被当成「前提不满足」——模型调过、token 烧了，却
    既不入账也不提示，I-5 修的洞原样回来。判据必须是 `is None`。
    """
    u, proj, api, ex = await _seed(session, "empty")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps")

    async def boom(*_a, **_kw):
        ai_mod._accumulate_usage({"prompt_tokens": 8, "completion_tokens": 2})
        raise TimeoutError()  # 无消息：str(exc) == ""

    monkeypatch.setattr(ai_mod, "generate_pre_steps", boom)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=C5_MSG, locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert turn.notice, "模型调过就该告诉用户为什么没生成"
    assert "生成未完成" in turn.notice

    rows = await _usage_rows(session, proj.id)
    assert len(rows) == 1, "无消息异常同样要入账"
    assert rows[0].total_tokens == 10
