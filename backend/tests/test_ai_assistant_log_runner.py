"""调用日志诊断在 runner 里的接线：prompt 块、上下文剥离、无模型事实回答、
模型拒答替换。

实拍缺陷的最后一环：数据查到了，模型仍说「没有调用日志数据源」。这里用
真实 runner（只 mock `_call_llm`）钉住整条链路。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import app.services.ai_assistant.runner as runner_mod
from app.models.ai_config import AIConfig
from app.models.api import Api
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.secret_box import encrypt_secret

_ALL = UserAIPermissions(True, True, True, True)
NOW = datetime.now(timezone.utc)


async def _seed(session, *, with_model: bool = True, username: str = "alice"):
    user = User(username=username, password_hash="x")
    session.add(user)
    if with_model:
        session.add(AIConfig(
            name="sys", scope="system", base_url="http://ai.local/v1",
            model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
        ))
    await session.flush()
    project = Project(code="orders", name="订单中心", owner_id=user.id)
    session.add(project)
    await session.flush()
    api = Api(project_id=project.id, method="GET", path="/orders", name="订单列表")
    session.add(api)
    await session.flush()
    session.add_all([
        RequestLog(
            project_id=project.id, api_id=api.id, api_name=api.name,
            request_method="GET", request_path="/orders",
            response_status=200, latency_ms=12,
            created_at=NOW - timedelta(minutes=5),
        ),
        RequestLog(
            project_id=project.id, api_id=api.id, api_name=api.name,
            request_method="GET", request_path="/orders",
            response_status=500, latency_ms=800, matched_rule="render_failed",
            created_at=NOW - timedelta(minutes=3),
        ),
        RequestLog(
            project_id=project.id, api_id=None, api_name=None,
            request_method="GET", request_path="/typo",
            response_status=406, latency_ms=10, matched_rule="not_matched",
            created_at=NOW - timedelta(minutes=2),
        ),
    ])
    await session.commit()
    return user, project, api


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        fake_call.messages = messages
        return "这是答案"
    fake_call.messages = []
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    yield fake_call


async def test_runner_injects_diagnosis_and_strips_page_context(session, _mock_llm):
    user, project, api = await _seed(session)
    turn = await run_assistant_turn(
        session, user, conversation_id=None,
        message="帮我排查接口调用异常", locale="zh-CN",
        context={
            "route": "/projects", "project_id": project.id, "api_id": api.id,
            # 生成类目标键也必须在日志诊断上下文里剥掉：它们同样会把
            # 模型引向「当前接口/模板」，与「所有项目」相悖（P2-9）。
            "target_example_id": 77, "example_id": 88, "image_ids": [1, 2],
        },
        permissions=_ALL,
    )
    assert turn.error is None
    assert turn.citations == []
    content = _mock_llm.messages[-1]["content"]
    assert "CALL LOG DIAGNOSIS RESULT" in content
    assert "订单中心" in content
    assert '"total": 3' in content
    # 全局问题不得把当前项目/接口塞进 PAGE CONTEXT（模型会据此编造范围）。
    context_block = content.split("CALL LOG DIAGNOSIS RESULT", 1)[0]
    assert "/projects" in context_block
    assert "project_id" not in context_block
    assert "api_id" not in context_block
    assert "target_example_id" not in context_block
    assert "example_id" not in context_block
    assert "image_ids" not in context_block
    # 规则必须明确：平台日志不是用户数据源、空结果不等于不支持。
    system = _mock_llm.messages[0]["content"]
    assert "不是用户登记的数据源" in system
    assert "total=0" in system
    assert "PAGE CONTEXT 只是可选背景" in system


async def test_runner_replaces_model_denial_despite_data(
    session, _mock_llm, monkeypatch,
):
    user, _project, _api = await _seed(session)

    async def denying(settings, messages):
        denying.messages = messages
        return "抱歉，助手没有调用日志数据源，也没有权限访问调用日志。"

    monkeypatch.setattr(runner_mod, "_call_llm", denying)
    turn = await run_assistant_turn(
        session, user, conversation_id=None,
        message="最近有异常的调用记录吗", locale="zh-CN",
        context={}, permissions=_ALL,
    )
    assert "没有调用日志数据源" not in turn.answer
    assert "订单中心" in turn.answer
    assert "### 最近异常记录" in turn.answer


async def test_runner_without_model_returns_fact_answer(session, _mock_llm):
    user, _project, _api = await _seed(session, with_model=False)
    turn = await run_assistant_turn(
        session, user, conversation_id=None,
        message="最近哪个项目调用接口数量最多", locale="zh-CN",
        context={}, permissions=_ALL,
    )
    assert turn.error is None, "只读诊断不得被模型配置绑死"
    assert "订单中心" in turn.answer
    assert "3 次接口调用" in turn.answer
    assert _mock_llm.messages == [], "无模型分支不得调用 LLM"
