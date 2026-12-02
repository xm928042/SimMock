"""C4 使用 page_state（统一入口 Task 4）。

钉五件事：

1. 编辑器 page_state 是生成真源：``mode`` / ``current_template`` /
   ``sample_vars`` / 选区 / ``generation_hint`` 都进入生成调用，卡片带页面
   绑定字段（``apply_target`` / ``page_token`` / 诊断字段）；
2. 显式 ``example_id`` 不属于该接口 → 失败关闭、不调模型（与 C8 的
   「回落默认示例」不同：编辑器正在改的那条不能被替换）；
3. ``readonly`` 页面 → 失败关闭、不调模型（即使消息本身明确要求生成）；
4. 卡片诊断字段有界：``syntax_notes`` 每项 500、最多 20，
   ``sample_output`` 4000，``attempts`` 取整数；
5. 无 ``page_state`` 的经典 C4 卡不带 ``apply_target``（仍走 C4 apply）；
6. ``assist()`` 调用只使用真实签名允许的参数（选区文本只进 intent）；
7. 真跑 ``run_assistant_turn`` 后，请求级 page_state / hint 不随
   ``AIMessage.meta.action`` 落库；坏载荷失败关闭且日志不含正文。

``_seed`` / ``_grant`` 复用 ``test_ai_assistant_c4_generation`` 的夹具；
本地 ``_fake_assist`` 额外记录 mode/sample_vars（原夹具只记 intent 与
current_template，无法钉 Task 4 新增的生成入参）。
"""
from __future__ import annotations

import inspect
import json
import logging
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.page_state as page_state_mod
from app.models.ai_conversation import AIMessage
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import (
    _bounded_sample_output, _bounded_syntax_notes, _card_attempts,
    run_assistant_turn,
)
from tests.test_ai_assistant_c4_generation import _grant, _seed

pytestmark = pytest.mark.pre_migration_v1

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)

# 请求级 page_state 载荷的键；R7 只允许 before / page_token 等卡片字段落库。
REQUEST_LEVEL_META_KEYS = frozenset({
    "_page_state", "_generation_hint", "generation_hint", "sample_vars",
    "selection", "readonly", "page_state",
})
BODY_MARKER = "SENSITIVE_BODY_MARKER"


def _action_keys(value: Any) -> set[str]:
    """递归收集 meta.action 里的所有 dict 键（含嵌套卡片字段）。"""
    if isinstance(value, dict):
        keys = {str(key) for key in value}
        for item in value.values():
            keys.update(_action_keys(item))
        return keys
    if isinstance(value, (list, tuple)):
        keys: set[str] = set()
        for item in value:
            keys.update(_action_keys(item))
        return keys
    return set()


async def _persisted_action(session, conv_id: int) -> dict[str, Any]:
    """绕过 ORM identity map，真查 assistant 消息的 meta.action。"""
    session.expire_all()
    row = (await session.execute(
        select(AIMessage).where(
            AIMessage.conversation_id == conv_id,
            AIMessage.role == "assistant",
        ).order_by(AIMessage.id.desc()).limit(1)
    )).scalars().first()
    assert row is not None, "动作卡必须真实落库为 assistant 消息"
    meta = row.meta
    assert isinstance(meta, dict) and isinstance(meta.get("action"), dict), (
        f"消息 meta.action 缺失或形态异常：{type(meta).__name__}"
    )
    return meta["action"]


def _raise_validation_error_with_body(state):
    """构造一个异常原文确实包含页面正文的真实 Pydantic 校验异常。"""
    try:
        page_state_mod.ExampleEditorPageState.model_validate({
            "kind": "example_editor",
            "project_id": state.current_body,
        })
    except ValidationError as exc:
        assert BODY_MARKER in str(exc), "测试桩必须让异常原文含页面正文"
        raise
    raise AssertionError("测试桩未生成预期的 Pydantic ValidationError")


def _raise_runtime_error_with_body(state):
    raise RuntimeError(f"sample vars 异常 {state.current_body}")


def _page(proj, api, ex, **extra):
    page = {
        "kind": "example_editor", "page_token": "tok",
        "project_id": proj.id, "api_id": api.id, "example_id": ex.id,
        "response_format": "text", "current_body": '{"buffer": true}',
        "selection": {"text": "只改这里"},
        "sample_vars": {"interface": {"token": "abc"}, "global": {}},
        "readonly": False,
    }
    page.update(extra)
    return page


def _fake_assist(monkeypatch, template: str = '{"new": 2}', **overrides):
    """替换 service 层 assist()：只用真签名的允许集接收 kwarg。"""
    calls: dict = {
        "n": 0, "intent": None, "current_template": None,
        "mode": None, "sample_vars": None, "context": None,
    }
    signature = inspect.signature(ai_assist_mod.assist)
    params = signature.parameters
    assert {"session", "project_id", "intent", "mode", "context",
            "current_template", "sample_vars", "ui_lang", "user",
            "preferred_config_id"} <= set(params)
    assert "selection" not in params, "R4：assist() 不接受 selection"

    async def fake(session_, project_id, intent, **kw):
        # 用真 assist 的签名绑定调用参数：多余 kwarg 会让测试直接红，
        # 而不是被 **kw 吞掉后让 C4 的 except Exception 静默回落手册。
        assert set(kw) <= set(params), (
            f"assist() 收到未知参数：{sorted(set(kw) - set(params))}"
        )
        assert "selection" not in kw, "R4：选区文本只拼进 intent，不传 selection"
        signature.bind(session_, project_id, intent, **kw)
        calls["n"] += 1
        calls["intent"] = intent
        calls["current_template"] = kw.get("current_template")
        calls["mode"] = kw.get("mode")
        calls["sample_vars"] = kw.get("sample_vars")
        calls["context"] = kw.get("context")
        return {
            "template": template,
            "explain": "生成的说明",
            "syntax_notes": overrides.get("syntax_notes", []),
            "render_ok": True,
            "sample_output": overrides.get("sample_output", ""),
            "error": None,
            "attempts": overrides.get("attempts", 1),
        }

    monkeypatch.setattr(ai_assist_mod, "assist", fake)
    return calls


async def test_c4_uses_buffer_format_selection_and_hint(session, monkeypatch):
    """page_state 覆盖 DB 基线、格式、选区与变量，hint 只拼一次。"""
    calls = _fake_assist(
        monkeypatch, syntax_notes=["${request.path}"],
        sample_output='{"ok":true}', attempts=2,
    )
    u, proj, api, ex = await _seed(session, "c4ps")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id},
        # 托盘 bundle 也带同一选区：page_state 优先，锚点只拼一次。
        context_bundle={"selection": {"text": "只改这里"}},
        page_state=_page(proj, api, ex), generation_hint="示例请求：GET /x",
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["apply_target"] == "example_editor"
    assert a["api_id"] == api.id
    assert a["page_token"] == "tok"
    assert a["before"] == '{"buffer": true}', "diff before 必须是未保存缓冲区"
    assert a["after"] == '{"new": 2}'
    assert a["syntax_notes"] == ["${request.path}"]
    assert a["sample_output"] == '{"ok":true}'
    assert a["attempts"] == 2
    assert calls["n"] == 1
    assert "【补充示例（仅作结构与上下文参考，不要原样返回）】" in calls["intent"]
    assert "GET /x" in calls["intent"]
    assert "只改这里" in calls["intent"]
    # hint 与选区各只拼一次（context_bundle 也带同一选区时不得重复）。
    assert calls["intent"].count("【补充示例") == 1
    assert calls["intent"].count("只改这里") == 1
    assert calls["mode"] == "text"
    assert calls["sample_vars"]["interface"]["token"] == "abc"
    assert calls["current_template"] == '{"buffer": true}'


async def test_c4_action_card_does_not_persist_request_level_payload(
    session, monkeypatch,
):
    """R7：真跑 run_assistant_turn，meta.action 不得塞整包请求级 page_state。"""
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4psmeta")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    page = _page(
        proj, api, ex,
        current_body='{"buffer": "SENSITIVE_BODY_MARKER"}',
        sample_vars={"interface": {"secret": "SENSITIVE_VAR"}, "global": {}},
        selection={"text": "SENSITIVE_SELECTION"},
    )
    hint = "SENSITIVE_HINT"

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id},
        context_bundle={"selection": {"text": "SENSITIVE_BUNDLE_SELECTION"}},
        page_state=page, generation_hint=hint,
        permissions=_ALL_PERMISSIONS,
    )
    action = await _persisted_action(session, conv.id)
    keys = _action_keys(action)
    assert calls["n"] == 1, "必须真走生成分支才有落库动作卡可查"
    assert turn.action is not None
    assert action == turn.action
    assert "before" in action, "before 是卡片字段，R7 允许落库"
    assert action["before"] == page["current_body"]
    assert "page_token" in action, "page_token 是卡片路由字段，R7 允许落库"
    assert action["page_token"] == "tok"
    assert keys & REQUEST_LEVEL_META_KEYS == set(), (
        f"请求级载荷键泄漏到 meta.action：{sorted(keys & REQUEST_LEVEL_META_KEYS)}"
    )
    serialized = json.dumps(action, ensure_ascii=False)
    assert hint not in serialized, "generation_hint 原文不得随 action 落库"
    assert "SENSITIVE_VAR" not in serialized
    assert "SENSITIVE_SELECTION" not in serialized
    assert "SENSITIVE_BUNDLE_SELECTION" not in serialized


@pytest.mark.parametrize(
    ("raise_error", "logged_type", "logged_field"),
    [
        (_raise_validation_error_with_body, "ValidationError", "project_id"),
        (_raise_runtime_error_with_body, "RuntimeError", "sample_vars"),
    ],
    ids=["validation-error", "unexpected-runtime-error"],
)
async def test_c4_invalid_page_state_fails_closed_with_redacted_log(
    session, monkeypatch, caplog, raise_error, logged_type, logged_field,
):
    """坏载荷失败关闭：异常类型可见、正文/异常值不入日志、也不打 500。"""
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(
        session, "c4pslog" + str(len(logged_type)))
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    page = _page(proj, api, ex, current_body=f'{{"m":"{BODY_MARKER}"}}')
    monkeypatch.setattr(page_state_mod, "sample_vars_for_prompt", raise_error)

    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.runner",
    ):
        turn = await run_assistant_turn(
            session, u, conversation_id=conv.id, message="生成响应模板",
            locale="zh-CN", context={"project_id": proj.id},
            page_state=page, generation_hint="SENSITIVE_HINT",
            permissions=_ALL_PERMISSIONS,
        )

    assert turn.action is None
    assert calls["n"] == 0, "坏载荷不得调 assist"
    assert (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv.id)
    )).scalars().all(), "真跑应至少落一条消息，证明断言不是空跑"
    text = "\n".join(
        r.getMessage() for r in caplog.records
        if r.name == "app.services.ai_assistant.runner"
        and r.levelno >= logging.WARNING
    )
    assert logged_type in text, "失败归因必须留异常类型"
    assert logged_field in text, "失败归因必须留字段名，但不带字段值"
    assert BODY_MARKER not in text, "日志不得带 current_body 或异常原文里的值"
    assert "SENSITIVE_HINT" not in text


async def test_c4_explicit_invalid_example_fails_closed(session, monkeypatch):
    """显式 example_id 不属于该接口：失败关闭，不调模型、不给 grant 卡。"""
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4ps2")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _page(proj, api, ex, example_id=999999)
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id}, page_state=page,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 0


async def test_c4_explicit_foreign_api_fails_closed(session, monkeypatch):
    """显式 api_id 属于别的项目：失败关闭，不回落默认示例。"""
    from app.models.api import Api
    from app.models.project import Project

    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4ps2a")
    other_proj = Project(
        code="c4ps2a-other", name="other", owner_id=u.id)
    session.add(other_proj)
    await session.commit()
    await session.refresh(other_proj)
    other_api = Api(
        project_id=other_proj.id, directory_id=0, method="GET", path="/other")
    session.add(other_api)
    await session.commit()
    await session.refresh(other_api)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _page(proj, api, ex, api_id=other_api.id)
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id}, page_state=page,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 0


async def test_c4_explicit_foreign_example_fails_closed(session, monkeypatch):
    """显式 example_id 存在但属于同项目另一接口：失败关闭（不回落默认）。"""
    from app.models.api import Api
    from app.models.example import ApiExample

    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4ps2c")
    sibling = Api(
        project_id=proj.id, directory_id=0, method="GET", path="/sibling")
    session.add(sibling)
    await session.commit()
    await session.refresh(sibling)
    sibling_ex = ApiExample(
        api_id=sibling.id, name="sibling-ex", response_body='{"sibling":1}')
    session.add(sibling_ex)
    await session.commit()
    await session.refresh(sibling_ex)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _page(proj, api, ex, example_id=sibling_ex.id)
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id}, page_state=page,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 0


async def test_c4_readonly_page_refuses_generation(session, monkeypatch):
    """只读页面：页面先验不升级意图，模型一次都不能跑。"""
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4ps3")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _page(proj, api, ex, readonly=True)
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id}, page_state=page,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 0


async def test_c4_readonly_page_refuses_even_explicit_generate(
    session, monkeypatch,
):
    """readonly 的失败关闭在 _template_action 内也生效（不只是路由层不进）。

    消息本身是明确的「生成响应模板」，基础路由已命中 generate_template；
    此时仍必须由 _template_action 看 page_state.readonly 拒绝。
    """
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4ps3b")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    page = _page(proj, api, ex, readonly=True)
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="生成响应模板",
        locale="zh-CN", context={"project_id": proj.id, "api_id": api.id},
        page_state=page,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 0


async def test_c4_card_bounds_diagnostics(session, monkeypatch):
    """卡片诊断字段有界：notes 20×500、sample_output 4000、attempts 整数。"""
    raw_notes = [f"note-{i}-" + "x" * 600 for i in range(25)]
    raw_output = "head-" + "s" * 5000
    calls = _fake_assist(
        monkeypatch,
        syntax_notes=raw_notes,
        sample_output=raw_output,
        attempts="3",
    )
    u, proj, api, ex = await _seed(session, "c4ps4")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="再丰富一点",
        locale="zh-CN", context={"project_id": proj.id},
        page_state=_page(proj, api, ex),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert calls["n"] == 1
    assert len(a["syntax_notes"]) == 20
    assert a["syntax_notes"] == [note[:500] for note in raw_notes[:20]], (
        "每条 note 必须来自对应源文本的前 500 字；重复同一条不能假绿"
    )
    assert len({note[:8] for note in a["syntax_notes"]}) == 20
    assert a["sample_output"] == raw_output[:4000]
    assert a["sample_output"].startswith("head-")
    assert a["attempts"] == 3
    assert type(a["attempts"]) is int


def test_bounded_syntax_notes_tolerates_non_list():
    """非列表诊断说明一律空列表，元素也按字符串归一。"""
    assert _bounded_syntax_notes({"note": "x"}) == []
    assert _bounded_syntax_notes("note") == []
    assert _bounded_syntax_notes(None) == []
    assert _bounded_syntax_notes([None, 7]) == ["None", "7"]


def test_bounded_sample_output_serializes_dict_as_json():
    """dict 试运行样本走 JSON 兜底，None 按空串。"""
    value = {"ok": True, "n": 2}
    assert json.loads(_bounded_sample_output(value)) == value
    assert _bounded_sample_output(None) == ""


def test_card_attempts_tolerates_none_and_bad_string():
    """None / 非数字字符串回落 0，数字字符串仍归一成 int。"""
    assert _card_attempts(None) == 0
    assert _card_attempts("bad") == 0
    assert _card_attempts("3") == 3


async def test_c4_classic_card_keeps_original_fields(session, monkeypatch):
    """无 page_state 的经典 C4 卡不带 apply_target（仍走 C4 apply）。"""
    calls = _fake_assist(monkeypatch)
    u, proj, api, ex = await _seed(session, "c4ps5")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="生成模板",
        locale="zh-CN", context={"project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert "apply_target" not in a
    assert "api_id" not in a, "经典 C4 卡保持原字段（R5）"
    assert a["before"] == '{"old":1}', "经典 C4 的 before 仍取 DB 示例体"
    assert calls["mode"] == "json"
    assert calls["sample_vars"] is None
