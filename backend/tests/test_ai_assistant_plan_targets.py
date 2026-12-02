"""Task 7：V2 计划契约——targets/context_usage/context_missing + 目标守卫。

契约（spec §4.2 / plan Task 7）：
- registry.review 新增 allowed_api_ids：全树遍历步骤输入收集 API 引用键
  （api_id / upstream_api_id / 任意位置的 example_id 先解析回 api），值不在
  白名单且非 $ref → blocking error。
- TaskPlan 三个新顶层字段：targets / context_usage / context_missing。
- targets.client_id 必须在本次 items；非法 client_id → 降级丢弃（非 blocking）。
- context_usage：role∈{target,reference,unused}；未知 client_id 丢弃；不 blocking。
- context_missing：client_id 不存在也容忍（它不是引用）；有 steps 时强制清空。
"""

from __future__ import annotations

import pytest

from app.services.ai_assistant.v2.contracts import (
    TaskPlan,
    TaskPlanValidationError,
    parse_task_plan,
)
from app.services.ai_assistant.v2.registry import ToolRegistry
from app.services.ai_assistant.v2.tools import build_registry


def _plan_json(steps: list[dict], **top: object) -> str:
    import json

    return json.dumps({"plan_version": "2", "goal": "g", "summary": "s",
                       "steps": steps, **top})


def _plan(steps: list[dict], **top: object) -> TaskPlan:
    return parse_task_plan(_plan_json(steps, **top))


# ---------------------------------------------------------------------------
# TaskPlan 契约新字段
# ---------------------------------------------------------------------------

def test_task_plan_accepts_targets_context_usage_context_missing():
    plan = _plan(
        [],
        targets=[{"client_id": "c1", "example_id": 3, "new": True}],
        context_usage=[{"client_id": "c1", "role": "target"}],
        context_missing=[{"kind": "api", "name": "订单中心"}],
    )
    assert plan.targets[0].client_id == "c1"
    assert plan.context_usage[0].role == "target"
    assert plan.context_missing[0].kind == "api"


def test_task_plan_accepts_asset_context_missing():
    plan = _plan([], context_missing=[{"kind": "asset", "name": "cat.png"}])
    assert plan.context_missing[0].kind == "asset"


def test_task_plan_rejects_bad_context_usage_role():
    with pytest.raises(TaskPlanValidationError):
        _plan([], context_usage=[{"client_id": "c1", "role": "delete-all"}])


def test_task_plan_rejects_bad_targets_shape():
    with pytest.raises(TaskPlanValidationError):
        _plan([], targets=[{"no_client_id": True}])
    with pytest.raises(TaskPlanValidationError):
        _plan([], targets=[{"client_id": "c" * 65}])
    with pytest.raises(TaskPlanValidationError):
        _plan([], context_missing=[{"kind": "database"}])


# ---------------------------------------------------------------------------
# registry.review 目标守卫（allowed_api_ids）
# ---------------------------------------------------------------------------

@pytest.fixture()
def registry() -> ToolRegistry:
    reg = build_registry.__wrapped__ if hasattr(build_registry, "__wrapped__") else None
    # build_registry 需要 session/user；这里手工构造冻结空注册表的替代：
    # 目标守卫在 tool 校验**之前**对全树跑，不需要具体工具定义也能触发。
    reg = ToolRegistry()
    reg._frozen = True
    return reg


def _api_step(api_id: object, key: str = "api_id", step_id: str = "s1") -> dict:
    return {"step_id": step_id, "tool": "api.create",
            "title": "t", "input": {"name": "n", key: api_id}}


def test_review_blocks_api_id_outside_allowed(registry: ToolRegistry):
    plan = _plan([_api_step(999)])
    review = registry.review(plan, allowed_api_ids={1, 2})
    codes = [issue.code for issue in review.blocking_errors]
    assert "api_reference_outside_context" in codes


@pytest.mark.parametrize(
    ("ref_key", "label", "remedy"),
    [
        ("api_id", "接口", "该接口"),
        ("upstream_api_id", "上游接口", "该上游接口"),
        ("example_id", "响应模板", "该响应模板所属的接口"),
    ],
)
def test_review_error_copy_hides_internal_identifiers(
    registry: ToolRegistry, ref_key: str, label: str, remedy: str,
):
    """用户可见文案不暴露 step_id / 输入字段名 / 数据库 id（2026-11-16 实拍）。

    三种引用类型各有自己的用户词；step_id / path 仍保留在结构化字段里，
    供 planner 的 repair prompt 定位问题步骤（只从文案里拿掉，不是删数据）。
    """
    plan = _plan([
        {"step_id": "update_example_body", "tool": "api.create",
         "title": "为当前响应模板填入示例内容",
         "input": {"name": "n", ref_key: 435}},
    ])
    review = registry.review(plan, allowed_api_ids={1, 2})
    issue = next(
        i for i in review.blocking_errors
        if i.code == "api_reference_outside_context"
    )
    assert issue.message == (
        f"这一步引用的{label}不在当前上下文范围内；"
        f"请改用前面步骤的输出引用，或先把{remedy}加入上下文。"
    )
    for leaked in ("update_example_body", ref_key, "435"):
        assert leaked not in issue.full_message
    assert issue.step_id == "update_example_body"
    assert issue.path == (ref_key,)


@pytest.mark.parametrize(
    ("persisted", "ref_key", "expected"),
    [
        (
            "步骤“s1”的 upstream_api_id=999 不在当前上下文可引用的接口范围内；"
            "请改用步骤输出引用或先让用户把该接口加入上下文。",
            None,
            "这一步引用的上游接口不在当前上下文范围内；"
            "请改用前面步骤的输出引用，或先把该上游接口加入上下文。",
        ),
        (
            "步骤“s1”的 example_id=888 不在当前上下文可引用的接口范围内；"
            "请改用步骤输出引用或先让用户把该接口加入上下文。",
            None,
            "这一步引用的响应模板不在当前上下文范围内；"
            "请改用前面步骤的输出引用，或先把该响应模板所属的接口加入上下文。",
        ),
        (
            "步骤“s1”的 api_id=435 不在当前上下文可引用的接口范围内；"
            "请改用步骤输出引用或先让用户把该接口加入上下文。",
            None,
            "这一步引用的接口不在当前上下文范围内；"
            "请改用前面步骤的输出引用，或先把该接口加入上下文。",
        ),
        (
            None, None,
            "这一步引用的接口不在当前上下文范围内；"
            "请改用前面步骤的输出引用，或先把该接口加入上下文。",
        ),
        (
            "", "upstream_api_id",
            "这一步引用的上游接口不在当前上下文范围内；"
            "请改用前面步骤的输出引用，或先把该上游接口加入上下文。",
        ),
    ],
)
def test_legacy_api_ref_copy_is_rewritten_on_read(persisted, ref_key, expected):
    """存量文案（含 step_id/字段名/id）读时归一化；upstream 不能被 api_id 前缀吞掉。"""
    from app.services.ai_assistant.v2.registry import user_facing_api_ref_message

    assert user_facing_api_ref_message(persisted, ref_key) == expected


def test_new_api_ref_copy_is_not_rewritten():
    from app.services.ai_assistant.v2.registry import user_facing_api_ref_message

    fresh = (
        "这一步引用的响应模板不在当前上下文范围内；"
        "请改用前面步骤的输出引用，或先把该响应模板所属的接口加入上下文。"
    )
    assert user_facing_api_ref_message(fresh) == fresh


def test_review_allows_api_id_inside_allowed_and_ref_form(registry: ToolRegistry):
    plan = _plan([_api_step(1)])
    review = registry.review(plan, allowed_api_ids={1, 2})
    assert not [i for i in review.issues if i.code == "api_reference_outside_context"]
    # $ref 形态免检：它引用的是步骤输出，不是上下文外实体
    ref_step = {
        "step_id": "s2", "tool": "api.create", "title": "t",
        "input": {"name": "n", "upstream_api_id":
                  {"$ref": "step_output", "step_id": "s1", "path": "/id"}},
        "depends_on": ["s1"],
    }
    plan2 = _plan([_api_step(1), ref_step])
    review2 = registry.review(plan2, allowed_api_ids={1, 2})
    assert not [i for i in review2.issues
                if i.code == "api_reference_outside_context"
                and i.step_id == "s2"]


def test_review_blocks_upstream_api_id_outside_allowed(registry: ToolRegistry):
    plan = _plan([_api_step(999, key="upstream_api_id", step_id="s1")])
    review = registry.review(plan, allowed_api_ids={1, 2})
    assert any(
        i.code == "api_reference_outside_context" and i.step_id == "s1"
        for i in review.blocking_errors
    )


def test_review_blocks_nested_api_id_inside_bank_variable_input(registry: ToolRegistry):
    """嵌套 dict/list 里的 api_id 同样要被抓到（全树遍历）。"""
    step = {
        "step_id": "s1", "tool": "bank_variable.create", "title": "t",
        "input": {"name": "v", "scope": "interface",
                  "targets": [{"api_id": 999, "fallback": {"x": 1}}]},
    }
    plan = _plan([step])
    review = registry.review(plan, allowed_api_ids={1, 2})
    assert any(
        i.code == "api_reference_outside_context" and i.step_id == "s1"
        for i in review.blocking_errors
    )


def test_review_allows_nested_ref_form(registry: ToolRegistry):
    """嵌套位置上的 $ref 形态 api_id 免检（它是步骤输出引用，不是外部 id）。"""
    plan = _plan([
        {"step_id": "s0", "tool": "api.create", "title": "a", "input": {"name": "n"}},
        {
            "step_id": "s1", "tool": "bank_variable.create", "title": "t",
            "input": {"name": "v", "scope": "interface",
                      "targets": [{"api_id":
                                   {"$ref": "step_output", "step_id": "s0", "path": "/id"},
                                   "fallback": {"x": 1}}]},
            "depends_on": ["s0"],
        },
    ])
    review = registry.review(plan, allowed_api_ids={1, 2})
    assert not [i for i in review.issues if i.code == "api_reference_outside_context"]


@pytest.mark.parametrize(("tool", "inputs", "blocked_keys"), [
    ("api_example.create", {"api_id": 42}, []),
    ("api.update", {"api_id": 42}, []),
    ("api.update", {"api_id": 43}, ["api_id"]),
    ("api.delete", {"api_id": 42}, ["api_id"]),
    ("api_example.update", {"example_id": 84}, ["example_id"]),
    ("api_example.update", {"api_id": 42}, ["api_id"]),
    ("api_example.create", {"api_id": 42, "upstream_api_id": 42}, ["upstream_api_id"]),
    ("api.update", {"api_id": 42, "nested": [{"api_id": 42}]}, ["api_id"]),
    ("bank_variable.create", {"targets": [{"api_id": 42}]}, ["api_id"]),
    ("api.update", {"api_id": 11}, []),  # 旧上下文来源
])
def test_followup_id_does_not_change_other_reference_sources(
    registry: ToolRegistry, tool, inputs, blocked_keys,
):
    plan = _plan([{"step_id": "s1", "tool": tool, "title": "t", "input": inputs}])
    review = registry.review(
        plan, allowed_api_ids={11}, example_to_api={84: 42}, followup_api_id=42,
    )
    assert [issue.path for issue in review.blocking_errors
            if issue.code == "api_reference_outside_context"] == [
        (key,) for key in blocked_keys
    ]


def test_followup_id_does_not_skip_typed_references():
    registry = build_registry(None, None)
    plan = _plan([
        {"step_id": "s0", "tool": "api.create", "title": "Create API",
         "input": {"project_id": 1, "name": "API", "method": "GET", "path": "/api"}},
        {"step_id": "s1", "tool": "api.update", "title": "Update API",
         "input": {"api_id": {"$ref": "step_output", "step_id": "s0", "path": "/id"},
                   "name": "Renamed"}, "depends_on": ["s0"]},
    ])
    assert registry.review(plan, allowed_api_ids=set(), followup_api_id=42).ready

    plan.steps[1].input["api_id"]["path"] = "/project_id"
    review = registry.review(plan, allowed_api_ids=set(), followup_api_id=42)
    assert [(issue.step_id, issue.path) for issue in review.blocking_errors] == [
        ("s1", ("api_id",)),
    ]


def test_review_no_allowed_set_means_no_guard(registry: ToolRegistry):
    """allowed_api_ids=None（旧调用方）→ 守卫不启用，不误伤既有链路。"""
    plan = _plan([_api_step(999)])
    review = registry.review(plan)
    assert not [i for i in review.issues if i.code == "api_reference_outside_context"]


# ---------------------------------------------------------------------------
# targets / context_usage / context_missing 校验语义
# ---------------------------------------------------------------------------

def test_targets_invalid_client_id_dropped_not_blocking(registry: ToolRegistry):
    """非法 client_id 的 target 降级丢弃——不该让整个计划 blocked。

    归属校验在 parse_and_review_plan（需 context_client_ids）；registry
    review 对 targets 不做 blocking。
    """
    from app.services.ai_assistant.v2.planner import parse_and_review_plan

    plan, review = parse_and_review_plan(
        _plan_json(
            [{"step_id": "s1", "tool": "api.create", "title": "t", "input": {}}],
            targets=[{"client_id": "ghost"}, {"client_id": "c1"}],
        ),
        registry=registry,
        context_client_ids={"c1"},
        has_project_context=False,
    )
    assert [t.client_id for t in plan.targets] == ["c1"]
    assert not [i for i in review.issues if i.code == "api_reference_outside_context"]
    assert not [i for i in review.issues if i.code.startswith("target")]


def test_context_usage_unknown_client_id_dropped(registry: ToolRegistry):
    from app.services.ai_assistant.v2.planner import parse_and_review_plan

    plan, review = parse_and_review_plan(
        _plan_json(
            [],
            context_usage=[
                {"client_id": "ghost", "role": "reference"},
                {"client_id": "c1", "role": "unused"},
            ],
        ),
        registry=registry,
        context_client_ids={"c1"},
        has_project_context=False,
    )
    assert [u.client_id for u in plan.context_usage] == ["c1"]
    assert not [i for i in review.issues if i.code == "api_reference_outside_context"]


def test_context_missing_cleared_when_steps_present():
    plan = _plan(
        [{"step_id": "s1", "tool": "api.create", "title": "t", "input": {}}],
        context_missing=[{"kind": "api", "name": "不存在的接口"}],
    )
    assert plan.context_missing == []


def test_context_missing_kept_for_empty_plan():
    plan = _plan([], context_missing=[{"kind": "api", "name": "不存在的接口"}])
    assert len(plan.context_missing) == 1
