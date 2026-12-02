"""C4 请求级载荷脱敏（final review P1-1）。

C4 把页面缓冲区（current_template）、补充示例（generation_hint）、选区文本
与 sample_vars 的值拼进提示词。模型可能把这些原文回显到异常消息或
``result["error"]`` 里；这两条出口会经 ``_generation_failed_notice`` 进入
``turn.notice`` 与 ``AIMessage.meta.notice``，异常行还会进日志。

本文件钉住：生成窗口内登记这些原文片段（复用
``set_request_sensitive_tokens``），失败出口在 token 生效时掩码；成功后
必须清理，不得跨请求残留。
"""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.log_safe import request_sensitive_tokens_active
from app.models.ai_conversation import AIMessage
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn

from tests.test_ai_assistant_c4_generation import _grant, _seed
from tests.test_ai_assistant_c4_page_state import _page

pytestmark = pytest.mark.pre_migration_v1

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)

HINT_MARKER = "SENSITIVE_HINT_MARKER_1234"
BODY_MARKER = "SENSITIVE_BODY_MARKER_5678"
SELECTION_MARKER = "SENSITIVE_SELECTION_MARKER_9012"
VAR_MARKER = "SENSITIVE_VAR_MARKER_3456"


async def _persisted_notice(session, conv_id: int) -> str | None:
    """绕过 identity map，读最新 assistant 消息落库的 meta.notice。"""
    session.expire_all()
    row = (await session.execute(
        select(AIMessage).where(
            AIMessage.conversation_id == conv_id,
            AIMessage.role == "assistant",
        ).order_by(AIMessage.id.desc()).limit(1)
    )).scalars().first()
    assert row is not None, "真跑必须至少落一条 assistant 消息"
    assert isinstance(row.meta, dict), f"meta 形态异常：{type(row.meta).__name__}"
    notice = row.meta.get("notice")
    assert isinstance(notice, str) and notice, (
        f"失败回合必须把降级说明落进 meta.notice，实际 {notice!r}"
    )
    return notice


def _fake_assist_raising(monkeypatch, message: str):
    calls = {"n": 0, "intent": None}

    async def fake(session_, project_id, intent, **kw):
        calls["n"] += 1
        calls["intent"] = intent
        raise RuntimeError(message)

    monkeypatch.setattr(ai_assist_mod, "assist", fake)
    return calls


def _fake_assist_error(monkeypatch, error: str):
    calls = {"n": 0, "intent": None}

    async def fake(session_, project_id, intent, **kw):
        calls["n"] += 1
        calls["intent"] = intent
        return {
            "template": "", "explain": "", "syntax_notes": [],
            "render_ok": False, "sample_output": {}, "error": error,
            "attempts": 1,
        }

    monkeypatch.setattr(ai_assist_mod, "assist", fake)
    return calls


def _warning_text(caplog) -> str:
    return "\n".join(
        record.getMessage() for record in caplog.records
        if record.name == "app.services.ai_assistant.runner"
        and record.levelno >= logging.WARNING
    )


async def _run(session, u, proj, api, *, message="生成响应模板", **kw):
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "response_template", "update")
    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=message,
        locale="zh-CN", context={"project_id": proj.id, "api_id": api.id}, **kw,
        permissions=_ALL_PERMISSIONS,
    )
    return conv, turn


async def test_c4_exception_echo_cannot_reach_notice_meta_or_log(
    session, monkeypatch, caplog,
):
    """异常消息回显补充示例：notice / meta.notice / 日志都不得出现原文。

    变异锚点：去掉 ``mask_request_sensitive(str(exc))``（改回 str(exc)）→
    本用例三处断言同时红；去掉 ``set_request_sensitive_tokens`` → preview
    与日志先红。
    """
    calls = _fake_assist_raising(monkeypatch, f"模型回显：{HINT_MARKER}")
    u, proj, api, _ex = await _seed(session, "c4sens1")

    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.runner",
    ):
        conv, turn = await _run(
            session, u, proj, api, generation_hint=HINT_MARKER,
        )

    assert calls["n"] == 1, "必须真走生成分支"
    assert turn.action is None
    assert turn.notice and HINT_MARKER not in turn.notice
    assert "[request-level-redacted]" in turn.notice, "失败原因必须被掩码而不是被吞掉"
    stored = await _persisted_notice(session, conv.id)
    assert HINT_MARKER not in stored
    assert "[request-level-redacted]" in stored, "落库 notice 与内存 notice 同口径"
    log_text = _warning_text(caplog)
    assert HINT_MARKER not in log_text, "异常行不得带补充示例原文"


async def test_c4_result_error_echo_cannot_reach_notice_meta_or_log(
    session, monkeypatch, caplog,
):
    """result.error 回显页面缓冲区：空模板失败出口同样先掩码。"""
    calls = _fake_assist_error(
        monkeypatch, f"模型回显当前模板：{BODY_MARKER}",
    )
    u, proj, api, ex = await _seed(session, "c4sens2")
    page = _page(proj, api, ex, current_body=f'{{"buffer":"{BODY_MARKER}"}}')

    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.runner",
    ):
        conv, turn = await _run(
            session, u, proj, api, page_state=page,
        )

    assert calls["n"] == 1
    assert turn.action is None
    assert turn.notice and BODY_MARKER not in turn.notice
    assert "[request-level-redacted]" in turn.notice
    stored = await _persisted_notice(session, conv.id)
    assert BODY_MARKER not in stored
    assert BODY_MARKER not in _warning_text(caplog)


async def test_c4_selection_and_sample_vars_echo_are_masked(
    session, monkeypatch, caplog,
):
    """选区 / sample_vars 值同样是请求级数据：回显后一律掩码。"""
    echo = " | ".join((SELECTION_MARKER, VAR_MARKER))
    calls = _fake_assist_raising(monkeypatch, f"模型回显：{echo}")
    u, proj, api, ex = await _seed(session, "c4sens3")
    page = _page(
        proj, api, ex,
        selection={"text": SELECTION_MARKER},
        sample_vars={"interface": {"token": VAR_MARKER}, "global": {}},
    )

    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.runner",
    ):
        conv, turn = await _run(session, u, proj, api, page_state=page)

    assert calls["n"] == 1
    assert SELECTION_MARKER in calls["intent"], "选区必须真的进入提示词"
    assert VAR_MARKER not in calls["intent"], "sample_vars 走参数不走 intent"
    assert turn.action is None
    assert turn.notice and SELECTION_MARKER not in turn.notice
    assert VAR_MARKER not in turn.notice
    assert "[request-level-redacted]" in turn.notice
    stored = await _persisted_notice(session, conv.id)
    for marker in (SELECTION_MARKER, VAR_MARKER):
        assert marker not in stored
        assert marker not in _warning_text(caplog)


async def test_c4_long_body_prompt_prefix_echo_is_masked(
    session, monkeypatch, caplog,
):
    """F1：>8000 字符正文，模型实际只看到并回显 prompt 截断前缀。

    assist() 的提示词把 current_template 截到 8000（ai_assist.py 的
    _build_template_prompt）；完整串与 tokenize 出的 ASCII/CJK 词元都盖不住
    这个前缀。必须同口径登记 before_body[:8000]，否则日志/notice/meta 漏原文。
    """
    body = '{"body":"' + ("长正文" * 3000) + '","tail":"AFTER_8000"}'
    assert len(body) > 8000, "测试桩必须超出 prompt 截断长度"
    prefix = body[:8000]
    calls = _fake_assist_raising(monkeypatch, "模型回显：" + prefix)
    u, proj, api, ex = await _seed(session, "c4sens5")
    page = _page(proj, api, ex, current_body=body)

    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.runner",
    ):
        conv, turn = await _run(session, u, proj, api, page_state=page)

    assert calls["n"] == 1
    assert turn.action is None
    assert turn.notice and prefix not in turn.notice
    assert "[request-level-redacted]" in turn.notice
    stored = await _persisted_notice(session, conv.id)
    assert prefix not in stored
    assert "[request-level-redacted]" in stored
    log_text = _warning_text(caplog)
    assert prefix not in log_text
    assert "AFTER_8000" not in log_text, "尾部不应出现在 prompt，也不应进日志"


async def test_c4_success_clears_tokens_and_keeps_card(
    session, monkeypatch,
):
    """成功路径不受脱敏影响；生成窗口结束必须清理 token（不跨请求残留）。"""
    marker = "SENSITIVE_BODY_MARKER_SUCCESS"
    calls = {"n": 0}

    async def fake(session_, project_id, intent, **kw):
        calls["n"] += 1
        return {
            "template": '{"new": 2}', "explain": "ok", "syntax_notes": [],
            "render_ok": True, "sample_output": {}, "error": None,
            "attempts": 1,
        }

    monkeypatch.setattr(ai_assist_mod, "assist", fake)
    u, proj, api, ex = await _seed(session, "c4sens4")
    page = _page(proj, api, ex, current_body=f'{{"buffer":"{marker}"}}')

    _conv, turn = await _run(session, u, proj, api, page_state=page)

    assert calls["n"] == 1
    assert turn.action is not None and turn.action["kind"] == "diff"
    assert turn.action["before"] == page["current_body"], "diff before 仍是页面原文"
    assert turn.action["after"] == '{"new": 2}'
    assert not request_sensitive_tokens_active(), "成功路径也必须清空 token"
