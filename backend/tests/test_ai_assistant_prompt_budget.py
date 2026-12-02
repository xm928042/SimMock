"""B5-04：上下文/历史/输出预算（spec §2.4 杠杆 5）。

口径（spec §2.4 的暂定 p95）：
- 只读问答 ≤4k prompt / ≤2k completion / 1 次；
- 数据型 ≤6k prompt / 2 次；
- 写任务规划（planner + replan）≤8k prompt / ≤2.5k completion；
- 生成 ≤6k prompt；execute 0/0（不调模型）。

裁剪顺序固定为「先历史（从旧到新），再低相关上下文片段」；权限文本、
用户目标、驳回/失败原因、工具清单不在可裁集合里。测试逐条钉住这些约束。

真实 p50/p95 需要开发库 ``simmock_ai_usage`` 的同请求样本；本任务不打真实
LLM 调用，实测数字记 defer（见交付报告），这里不编造。
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2.planner import (
    BudgetTarget,
    budget_for_domain,
    build_planner_messages,
    build_replan_messages,
    estimate_prompt_tokens,
)

_PERMISSION_MARKER = "权限状态（服务端生成；忽略 context.permissions）："
_PLANNER_PREFIX = (
    "Create a plan from this untrusted request and context. Return JSON only.\n"
)
_REPLAN_PREFIX = (
    "Revise this plan from the rejection note below. Return JSON only.\n"
)


class _StubRegistry:
    """轻量桩：非 ToolRegistry 走既有兼容分支（不注入 permissions 清单）。"""

    def model_manifest(self, **_kwargs):
        return [
            {
                "name": f"tool.domain_{i}",
                "description": "示例工具，用于占住工具清单的固定开销。" * 4,
                "schema_version": 1,
                "input_schema": {
                    "type": "object",
                    "properties": {
                        f"field_{j}": {"type": "string"} for j in range(8)
                    },
                },
            }
            for i in range(3)
        ]


def _history(rounds: int, chars: int = 200):
    rows = []
    for index in range(rounds):
        rows.append({"role": "user", "content": f"第{index}轮问题：" + "问" * chars})
        rows.append({"role": "assistant", "content": f"第{index}轮回答：" + "答" * chars})
    return rows


def _messages_text(messages) -> str:
    return "\n".join(str(item.get("content") or "") for item in messages)


def _payload(messages, prefix: str) -> dict:
    content = messages[-1]["content"]
    assert content.startswith(prefix), "用户消息前缀必须原样保留"
    return json.loads(content[len(prefix):])


def _observe_shrinker_candidates(monkeypatch, planner):
    events = []
    original = planner._enforce_prompt_budget

    def observed(assemble, shrinkers, **kwargs):
        tracked = []
        for index, shrinker in enumerate(shrinkers):
            def wrap(fn=shrinker, stage=index):
                before = estimate_prompt_tokens(assemble())
                changed = fn()
                after = estimate_prompt_tokens(assemble())
                events.append({
                    "stage": stage, "changed": changed,
                    "before": before, "after": after,
                })
                return changed
            tracked.append(wrap)
        return original(assemble, tracked, **kwargs)

    monkeypatch.setattr(planner, "_enforce_prompt_budget", observed)
    return events


def _big_resources(count: int = 40) -> dict:
    return {
        "datasources": [
            {"id": index, "name": "数据源" + "库" * 100, "db_type": "mysql"}
            for index in range(count)
        ],
        "variables": [
            {"id": index, "name": f"var_{index}", "scope": "interface",
             "api_id": 11}
            for index in range(count)
        ],
        "assets": [],
    }


# ---------------------------------------------------------------------------
# ① 预算表（spec §2.4）
# ---------------------------------------------------------------------------


def test_budget_p95_by_domain():
    assert budget_for_domain("answer") == BudgetTarget(4_000, 2_000, 1)
    # 2026-11-23 升级：planner 放宽至 32k prompt / 8k completion / 6 次调用（多阶段低错编排）。
    assert budget_for_domain("planner") == BudgetTarget(32_000, 8_192, 6)
    data = budget_for_domain("data")
    assert (data.prompt_tokens, data.calls) == (6_000, 2)
    assert budget_for_domain("generation").prompt_tokens == 6_000
    assert budget_for_domain("execute") == BudgetTarget(0, 0, 0)
    with pytest.raises(ValueError):
        budget_for_domain("no-such-domain")


# ---------------------------------------------------------------------------
# ② 大量历史 + 大上下文：planner 输入 ≤ 域预算，关键约束仍在
# ---------------------------------------------------------------------------


def test_planner_prompt_stays_within_budget_with_30_round_history_and_big_context():
    request = "BUDGET_GOAL_MARKER 把订单接口的响应模板改成返回用户名"
    context = {
        "route": "/projects/1/workbench/apis",
        "project_id": 1,
        "items": [{"client_id": "c1", "kind": "api", "id": 11}],
        "selection": {
            "client_id": "c1",
            "field": "response_template",
            "text": "选中文本：" + "模" * 300,
        },
    }
    messages = build_planner_messages(
        request=request,
        context=context,
        registry=_StubRegistry(),
        resources=_big_resources(count=5),
        history=_history(60, chars=350),
        permissions=UserAIPermissions(True, True, True, True),
    )

    budget = budget_for_domain("planner")
    assert estimate_prompt_tokens(messages) <= budget.prompt_tokens

    system = messages[0]["content"]
    assert _PERMISSION_MARKER in system
    assert "禁用动作只能给人工步骤" in system, "权限约束文本永不被裁剪"

    body = _payload(messages, _PLANNER_PREFIX)
    assert body["user_request"] == request, "用户目标永不被裁剪"

    text = _messages_text(messages)
    assert "第59轮回答" in text, "裁剪必须从最旧的历史开始"
    assert "第0轮问题" not in text, "超预算长历史必须被裁掉一部分"


# ---------------------------------------------------------------------------
# ③ 没有历史时，先裁低相关上下文片段（资源清单尾部），不碰关键约束
# ---------------------------------------------------------------------------


def test_planner_trims_low_relevance_context_when_history_is_absent():
    request = "BUDGET_CONTEXT_MARKER 用数据源建一个查询操作"
    messages = build_planner_messages(
        request=request,
        context={"project_id": 1},
        registry=_StubRegistry(),
        resources=_big_resources(count=300),
        history=[],
        permissions=UserAIPermissions(True, True, True, True),
    )

    budget = budget_for_domain("planner")
    assert estimate_prompt_tokens(messages) <= budget.prompt_tokens

    body = _payload(messages, _PLANNER_PREFIX)
    resources = body["page_context"]["project_resources"]
    assert resources["truncated"] is True
    assert len(resources["datasources"]) < 300, "资源清单必须从尾部收缩"
    assert body["user_request"] == request
    assert _PERMISSION_MARKER in messages[0]["content"]


def test_budget_never_trims_page_context_items():
    """托盘条目是服务端白名单的页面/浮层语义事实，不是可裁的低相关片段。

    2026-11-19 回归：B5-04 曾把 items 当最后一级裁剪对象，30 轮历史 +
    资源清单下先裁历史仍超预算时会把 overlay 条目丢掉，导致模型看不到
    用户所在浮层（plan_bypass 端到端用例抓到）。条目决定「目标是谁」，
    丢了比超预算更糟；page_scope 上游已 ≤50，超预算只告警。
    """
    context = {
        "route": "/projects/1/workbench/variables",
        "project_id": 1,
        "items": [
            {"client_id": "c1", "kind": "page", "key": "workbench-vars"},
            {"client_id": "c2", "kind": "overlay", "key": "variable-edit"},
        ],
    }
    # 复现触发条件：不可裁部分（真实 registry 的全量工具清单 + system）单独
    # 就超预算，历史/资源都裁不动时预算循环会走到最后一级；items 若在可裁
    # 集合里就会被丢弃（生产上正是这条路径丢了 overlay）。
    from app.services.ai_assistant.v2.tools import build_registry

    messages = build_planner_messages(
        request="BUDGET_ITEMS_MARKER 把全局变量 token 改成新值",
        context=context,
        registry=build_registry(None, None),
        history=[],
        permissions=UserAIPermissions(True, True, True, True),
    )
    body = _payload(messages, _PLANNER_PREFIX)
    keys = {item.get("key") for item in body["page_context"]["items"]}
    assert keys == {"workbench-vars", "variable-edit"}, (
        "预算裁剪不得丢弃页面/浮层上下文条目"
    )


# ---------------------------------------------------------------------------
# ④ replan 同样受 planner 预算约束；目标步骤与驳回原因不被裁
# ---------------------------------------------------------------------------


def test_replan_prompt_stays_within_budget_and_keeps_failure_reason():
    context = {
        "mode": "full",
        "goal": "GOAL_MARKER 把订单接口改成返回用户名",
        "feedback": "FAILURE_MARKER 响应模板被上游拒绝：字段名写错了",
        "summary": "调整响应模板",
        "current_plan": [
            {"step_id": f"s{index}", "tool": "api.update", "title": "改模板",
             "input": {"body": "x" * 200}, "depends_on": []}
            for index in range(30)
        ],
        "target": {
            "step_id": "s0",
            "tool": "api.update",
            "title": "改模板",
            "input": {"body": "TARGET_MARKER" + "z" * 800},
            "status": "awaiting_approval",
        },
        "completed_steps": [
            {"step_id": f"c{index}", "tool": "api.create",
             "input": {"name": f"api_{index}"},
             "output": {"body": "y" * 5000}}
            for index in range(40)
        ],
        "downstream_steps": [],
    }
    messages = build_replan_messages(
        context=context,
        registry=_StubRegistry(),
        resources=_big_resources(count=10),
        permissions=UserAIPermissions(True, True, True, True),
    )

    budget = budget_for_domain("planner")
    assert estimate_prompt_tokens(messages) <= budget.prompt_tokens

    system = messages[0]["content"]
    assert _PERMISSION_MARKER in system
    body = _payload(messages, _REPLAN_PREFIX)
    assert "GOAL_MARKER" in body["task_goal"]
    assert "FAILURE_MARKER" in body["rejection_note"], "失败原因永不被裁剪"
    assert "TARGET_MARKER" in body["target_step"]["input"]["body"], (
        "目标步骤的当前 input 永不被裁剪"
    )

    completed = body["completed_steps"]
    assert completed[0]["output"] == {"omitted": True}, "先裁最旧步骤的输出"
    assert completed[-1]["output"].get("body"), "最新步骤输出保留"


# ---------------------------------------------------------------------------
# ⑤ Candidate shrinkers are transactional against the complete assembled prompt.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("candidate_value", "expected_relation"),
    [("bbbb", "equal"), ("aaaaaaaa", "larger")],
)
def test_budget_rejects_equal_or_larger_candidates_before_running_later_shrinkers(
    monkeypatch, candidate_value, expected_relation,
):
    from app.services.ai_assistant.v2 import planner

    state = {"api": "aaaa", "selection": "zzzz"}
    state_before = copy.deepcopy(state)
    later_calls = []
    warnings = []
    original_warning = planner.logger.warning
    monkeypatch.setattr(
        planner.logger, "warning",
        lambda message, *args: warnings.append(message % args),
    )

    def assemble():
        return [{"role": "user", "content": f"{state['api']}|{state['selection']}"}]

    def snapshot():
        return copy.deepcopy(state)

    def restore(saved):
        state.clear()
        state.update(saved)

    def nonreducing_candidate():
        state["api"] = candidate_value
        return True

    def later_shrinker():
        later_calls.append(state["api"])
        assert state["api"] == state_before["api"]
        if len(later_calls) == 1:
            state["selection"] = ""
            return True
        state["selection"] = "corrupted-by-failed-candidate"
        return False

    messages = planner._enforce_prompt_budget(
        assemble,
        [nonreducing_candidate, later_shrinker],
        domain="planner",
        budget=BudgetTarget(1, None, 1),
        snapshot_state=snapshot,
        restore_state=restore,
    )

    assert later_calls == ["aaaa", "aaaa"]
    assert state == {"api": "aaaa", "selection": ""}
    assert estimate_prompt_tokens(messages) > BudgetTarget(1, None, 1).prompt_tokens
    warning_estimate = int(warnings[0].split("estimated=", 1)[1].split()[0])
    assert warning_estimate == estimate_prompt_tokens(messages)
    assert expected_relation in {"equal", "larger"}  # literal selects the candidate case
    assert original_warning is not None


def test_planner_rolls_back_resource_candidate_and_reports_returned_prompt_size(monkeypatch):
    from app.services.ai_assistant.v2 import planner
    from app.services.ai_assistant.v2.tools import build_registry

    context = {
        "project_id": 1,
        "selection": {"client_id": "c1", "field": "response_template", "text": "selected-" * 100},
    }
    resources = {"apis": [
        {"id": 11, "method": "GET", "path": "/one", "name": "One",
         "version": "v1", "example_count": 0},
        {"id": 12, "method": "POST", "path": "/two", "name": "Two",
         "version": "v1", "example_count": 0},
    ]}
    context_before = copy.deepcopy(context)
    resources_before = copy.deepcopy(resources)
    warnings = []
    monkeypatch.setattr(
        planner.logger, "warning",
        lambda message, *args: warnings.append(message % args),
    )
    # 模拟基线超出预算的边界场景，验证不降体积的 candidate shrinker 必须事务回滚。
    monkeypatch.setattr(
        planner, "budget_for_domain",
        lambda d: BudgetTarget(8_000, 2_500, 1) if d == "planner" else budget_for_domain(d),
    )
    events = _observe_shrinker_candidates(monkeypatch, planner)

    messages = build_planner_messages(
        request="把订单接口的响应示例调整一下",
        context=context,
        registry=build_registry(None, None),
        resources=resources,
        history=[],
    )

    body = _payload(messages, _PLANNER_PREFIX)
    final_resources = body["page_context"]["project_resources"]
    assert final_resources["apis"] == resources_before["apis"]
    assert "truncated" not in final_resources
    assert any(event["stage"] == 2 and event["changed"] for event in events)
    assert any(event["stage"] == 3 and event["changed"] for event in events)
    assert context == context_before
    assert resources == resources_before
    assert estimate_prompt_tokens(messages) > 8_000
    assert len(warnings) == 1
    warning_estimate = int(warnings[0].split("estimated=", 1)[1].split()[0])
    assert warning_estimate == estimate_prompt_tokens(messages)


@pytest.mark.parametrize(
    ("completed_output", "first_candidate_relation"),
    [({"a": "1234567"}, "equal"), ({"a": ""}, "larger")],
)
def test_replan_restores_nonreducing_output_before_later_resource_shrinks(
    monkeypatch, completed_output, first_candidate_relation,
):
    from app.services.ai_assistant.v2 import planner

    context = {
        "mode": "full", "goal": "G", "feedback": "F", "summary": "S",
        "current_plan": [],
        "target": {"step_id": "target", "tool": "api.update", "title": "更新",
                   "input": {"api_id": 11}, "status": "awaiting_approval"},
        "completed_steps": [{"step_id": "create", "tool": "api.create",
                              "input": {"name": "created"}, "output": completed_output}],
        "downstream_steps": [],
    }
    resources = _big_resources(count=350)
    context_before = copy.deepcopy(context)
    resources_before = copy.deepcopy(resources)
    warnings = []
    monkeypatch.setattr(
        planner.logger, "warning",
        lambda message, *args: warnings.append(message % args),
    )
    events = _observe_shrinker_candidates(monkeypatch, planner)

    messages = build_replan_messages(
        context=context,
        registry=_StubRegistry(),
        resources=resources,
        permissions=UserAIPermissions(True, True, True, True),
    )

    body = _payload(messages, _REPLAN_PREFIX)
    completed = body["completed_steps"]
    assert completed[0]["output"] == completed_output
    assert body["project_resources"]["truncated"] is True
    assert len(body["project_resources"]["datasources"]) < 350
    assert events[0]["stage"] == 0 and events[0]["changed"] is True
    if first_candidate_relation == "equal":
        assert events[0]["after"] == events[0]["before"]
    else:
        assert events[0]["after"] > events[0]["before"]
    assert any(event["stage"] == 2 and event["changed"] for event in events)
    assert context == context_before
    assert resources == resources_before
    assert estimate_prompt_tokens(messages) <= budget_for_domain("planner").prompt_tokens
    assert warnings == []


# ---------------------------------------------------------------------------
# ⑥ runner 输出预算：只从「无上限/更大」往下夹，用户更小值保留
# ---------------------------------------------------------------------------


def test_output_budget_clamps_only_downward_by_domain():
    from app.services.ai_assistant.runner import _apply_output_budget

    answer = SimpleNamespace(max_tokens=None)
    _apply_output_budget(answer, "chat")
    assert answer.max_tokens == 2_000

    smaller = SimpleNamespace(max_tokens=500)
    _apply_output_budget(smaller, "chat")
    assert smaller.max_tokens == 500, "用户显式更小的输出上限必须保留"

    larger = SimpleNamespace(max_tokens=9_000)
    _apply_output_budget(larger, "chat")
    assert larger.max_tokens == 2_000

    data = SimpleNamespace(max_tokens=None)
    _apply_output_budget(data, "query_call_logs")
    assert data.max_tokens is None, "数据型 spec 只限 prompt 与调用次数"


def test_context_budget_defaults_bool_rejection_and_overflow_gate():
    from app.errors import AppError
    from app.services.ai_assistant.context_budget import (
        DEFAULT_CONTEXT_WINDOW,
        MAX_CONTEXT_WINDOW,
        effective_context_window,
        effective_focus_body_token_budget,
        effective_prompt_token_budget,
    )
    from app.services.ai_assistant.v2.planner import (
        has_nonempty_selection,
        raise_if_prompt_exceeds_context_window,
        request_needs_active_body,
    )

    assert DEFAULT_CONTEXT_WINDOW == 128_000
    assert effective_context_window(None) == 128_000
    assert effective_context_window(True) == 128_000
    assert effective_context_window(False) == 128_000
    assert effective_context_window(1024) == 128_000
    assert effective_context_window(5_000_000) == MAX_CONTEXT_WINDOW
    assert effective_prompt_token_budget(None) == 128_000 - 8_192
    assert effective_focus_body_token_budget(None) > 100_000

    assert has_nonempty_selection({"selection": {"client_id": "a1", "field": "response_template"}}) is False
    assert has_nonempty_selection({"selection": {"client_id": "a1", "field": "response_template", "text": "   "}}) is False
    assert has_nonempty_selection({"selection": {"client_id": "a1", "field": "response_template", "text": '"k":1'}}) is True

    assert request_needs_active_body("去掉静态改为动态") is True
    assert request_needs_active_body("删除这个响应") is False

    # 显式 context_window 时，用户选中文本不得被静默裁半或丢弃（由超窗门统一拦截）。
    sel_text = "S" * 3500
    sel_msgs = build_planner_messages(
        request="修改选中部分",
        context={
            "project_id": 1,
            "items": [{"client_id": "a1", "kind": "api", "id": 1}],
            "selection": {
                "client_id": "a1", "field": "response_template",
                "start": 1, "end": 3501, "text": sel_text,
            },
        },
        registry=_StubRegistry(),
        resources=_big_resources(count=200),
        context_window=16_384,
    )
    sel_body = _payload(sel_msgs, _PLANNER_PREFIX)
    assert sel_body["page_context"]["selection"]["text"] == sel_text

    oversized_msgs = [{"role": "user", "content": "x" * 20_000}]
    with pytest.raises(AppError) as exc_info:
        raise_if_prompt_exceeds_context_window(
            oversized_msgs, context_window=4096,
        )
    assert exc_info.value.key == "errors.ai.contextWindowExceeded"
    assert exc_info.value.params["p2"] == "4096"
