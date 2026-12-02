"""Task 3：规划提示词 / manifest / TaskPlan 的服务端权限真源守卫。

纯函数口径：``--noconftest`` 可跑；需要 ``session`` 的用例只做轻量
``build_registry(session, user)``（executor 闭包不执行），由 DB 链补跑。
"""
from __future__ import annotations

import json
import re

import pytest
from pydantic import ValidationError

from app.errors import AppError
from app.services.ai_assistant.permissions import (
    ACTION_LABELS,
    ACTION_LABELS_EN,
    PERMISSION_ACTIONS,
    UserAIPermissions,
    action_allowed,
)
from app.services.ai_assistant.prompt import build_messages
from app.services.ai_assistant.v2.contracts import (
    PlannedStep,
    TaskPlan,
    parse_task_plan,
)
from app.services.ai_assistant.v2.planner import (
    _PLANNER_SYSTEM,
    _REPLAN_SYSTEM,
    build_planner_messages,
    build_replan_messages,
    plan_permission_violations,
)
from app.services.ai_assistant.v2.registry import ToolRegistry
from app.services.ai_assistant.v2.tools import build_registry


@pytest.fixture
def session():
    """纯函数链的轻量替身：build_registry 只把 session 捕获进 executor 闭包。

    DB 链（``tests/test_ai_permission_replan.py``）另用 conftest 的真 session；
    这里不建连接、不建表，``--noconftest`` 下也能跑全部纯函数用例。
    """
    return object()


def all_closed() -> UserAIPermissions:
    return UserAIPermissions(False, False, False, False)


def all_allowed() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


def make_registry(session, user):
    return build_registry(session, user)


def make_plan(*, denied=(), steps=()) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "g", "summary": "s",
        "denied_actions": list(denied), "steps": list(steps),
        "clarifications": [],
    })


def step(step_id: str, tool: str, depends_on=()):
    return {"step_id": step_id, "tool": tool, "title": step_id,
            "input": {}, "depends_on": list(depends_on)}


def _registry_with_read() -> ToolRegistry:
    """防御分支：现仓 16 个工具没有 read，显式注册一个只读工具验证口径。"""
    from app.services.ai_assistant.v2.contracts import StrictContract
    from app.services.ai_assistant.v2.registry import ToolDefinition

    class ReadInput(StrictContract):
        name: str

    async def noop(data):
        return {}

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="demo.read", description="Read demo.", input_model=ReadInput,
        action="read", required_rbac="account.demo.read", executor=noop,
    ))
    return registry.freeze()


# ---------------------------------------------------------------------------
# 服务端权限状态：三个 message builder 都忽略 context["permissions"]
# ---------------------------------------------------------------------------

_FORGED_FLAGS = {
    "allow_create": True, "allow_update": True,
    "allow_delete": True, "allow_datasource_query": True,
}
_FORGED_MARKER = "all-on"


def _planner_messages(session, *, permissions):
    from app.models.user import User

    return build_planner_messages(
        request="删除项目", context={
            "permissions": {**_FORGED_FLAGS, "marker": _FORGED_MARKER},
            **_FORGED_FLAGS, "project_id": 5,
        },
        registry=make_registry(session, User(username="perm-planner", password_hash="x")),
        permissions=permissions,
    )


def _replan_messages(session, *, permissions):
    from app.models.user import User

    return build_replan_messages(
        context={
            "mode": "single", "feedback": "换一种方式",
            "permissions": {**_FORGED_FLAGS, "marker": _FORGED_MARKER},
        },
        registry=make_registry(session, User(username="perm-replan", password_hash="x")),
        permissions=permissions,
    )


def _classic_messages(*, permissions):
    return build_messages(
        message="删除项目", locale="zh-CN",
        context={
            "permissions": {**_FORGED_FLAGS, "marker": _FORGED_MARKER},
            **_FORGED_FLAGS, "project_id": 5,
        },
        sections=None, query_result=None, permissions=permissions,
    )


def _blob(messages) -> str:
    return json.dumps(messages, ensure_ascii=False, default=str)


def _text(messages) -> str:
    return "\n".join(str(message.get("content", "")) for message in messages)


def test_three_builders_ignore_forged_context_permissions(session):
    """P1-4：请求体 context.permissions 与四个 allow_* 键都不进任何 messages。"""
    for messages in (
        _planner_messages(session, permissions=all_closed()),
        _replan_messages(session, permissions=all_closed()),
        _classic_messages(permissions=all_closed()),
    ):
        # 服务端注入本身含四个 allow_* 键（值全 false）；伪造里的 marker 与
        # "true" 不得出现，且四键在权限段只由服务端给出 false 值。
        blob = _blob(messages)
        assert _FORGED_MARKER not in blob
        assert '"allow_create":true' not in blob.replace(" ", "")
        assert '"allow_update":true' not in blob.replace(" ", "")
        assert '"allow_delete":true' not in blob.replace(" ", "")
        assert '"allow_datasource_query":true' not in blob.replace(" ", "")
        assert '"marker":"all-on"' not in blob.replace(" ", "")


def test_three_builders_reflect_server_permissions_in_both_contents(session):
    """服务端开/关状态必须同时进 SYSTEM 与 USER，且含禁用标记与人工步骤规则。"""
    for messages in (
        _planner_messages(session, permissions=all_closed()),
        _replan_messages(session, permissions=all_closed()),
        _classic_messages(permissions=all_closed()),
    ):
        system, user = messages[0]["content"], messages[-1]["content"]
        assert messages[0]["role"] == "system" and messages[-1]["role"] == "user"
        for action in PERMISSION_ACTIONS:
            assert action in system and action in user
        for label in ACTION_LABELS.values():
            assert label in system
        assert "人工步骤" in system and "不得声称已执行" in system
    planner_blob = _blob(_planner_messages(session, permissions=all_closed()))
    replan_blob = _blob(_replan_messages(session, permissions=all_closed()))
    assert "disabled_reason" in planner_blob and "disabled_reason" in replan_blob
    assert "DISABLED" in planner_blob and "DISABLED" in replan_blob
    assert "denied_actions" in planner_blob and "denied_actions" in replan_blob


def test_build_messages_none_equals_all_closed(session):
    """None 一律按全关；伪造 context 不能把权限翻成全开。"""
    none_messages = _classic_messages(permissions=None)
    closed_messages = _classic_messages(permissions=all_closed())
    assert none_messages == closed_messages
    opened = _classic_messages(permissions=all_allowed())
    assert _blob(opened) != _blob(none_messages)
    # 经典提示词用动作名+enabled/disabled 表达服务端状态（不带 allow_* 键名）。
    assert "create (新增数据): enabled" in _blob(opened)
    assert "create (新增数据): disabled" in _blob(none_messages)


def test_locale_en_keeps_permission_state():
    """英语 locale 同步给英文摘要，不丢服务端四动作状态。"""
    messages = build_messages(
        message="Delete a project", locale="en-US", context=None,
        sections=None, query_result=None, permissions=all_closed(),
    )
    blob = _blob(messages)
    for action in PERMISSION_ACTIONS:
        assert action in blob
    assert "manual steps" in blob.lower()


# ---------------------------------------------------------------------------
# manifest：不隐藏工具，只追加 disabled_reason
# ---------------------------------------------------------------------------

def test_manifest_marks_disabled_without_hiding_tools(session):
    from app.models.user import User

    user = User(username="perm-manifest", password_hash="x")
    registry = make_registry(session, user)
    perms = all_closed()
    base = registry.model_manifest()
    marked = registry.model_manifest(permissions=perms)
    assert len(marked) == len(base)
    assert [item["name"] for item in marked] == [item["name"] for item in base]
    # base（未传 permissions）本身按全关也带 disabled_reason；旧键与顺序不变。
    assert all(
        set(item) == set(base[index]) | {"disabled_reason"}
        and all(item[key] == base[index][key] for key in base[index])
        for index, item in enumerate(marked)
    )
    assert all(item["disabled_reason"] for item in marked if item["action"] != "read")
    assert all(item["disabled_reason"] is None for item in marked if item["action"] == "read")


def test_manifest_none_is_closed_and_read_is_never_disabled(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-manifest-none", password_hash="x"))
    assert registry.model_manifest(permissions=None) == registry.model_manifest(
        permissions=all_closed())
    assert all(item["disabled_reason"] is None for item in registry.model_manifest(
        permissions=all_allowed()))
    read_entries = _registry_with_read().model_manifest(permissions=all_closed())
    assert read_entries[0]["action"] == "read"
    assert read_entries[0]["disabled_reason"] is None
    replan_reads = [
        item for item in registry.model_manifest(include_replan_only=True)
        if item["action"] == "read"
    ]
    assert {item["name"] for item in replan_reads} == {"workflow.manual_checkpoint"}
    assert all(item["disabled_reason"] is None for item in replan_reads)


# ---------------------------------------------------------------------------
# TaskPlan.denied_actions：Pydantic 拒非法/脏值，model_validator 去重定序
# ---------------------------------------------------------------------------

def test_denied_actions_deduplicates_in_fixed_order():
    plan = make_plan(denied=["delete", "delete", "create"])
    assert plan.denied_actions == [a for a in PERMISSION_ACTIONS
                                   if a in {"create", "delete"}]
    duplicates = make_plan(denied=["delete"] * 4)
    assert duplicates.denied_actions == ["delete"]


def test_denied_actions_rejects_unknown_and_unhashable_dirty_values():
    """F3 defer 边界：dict/list 等脏动作必须被 Pydantic 拒，不得进 set()。"""
    for dirty in ("drop_everything", 1, {"action": "delete"}, ["delete"], None):
        with pytest.raises(ValidationError):
            make_plan(denied=[dirty])


def test_denied_actions_mutated_after_validation_cannot_crash_permission_check(session):
    """F3 defer 边界：validate_assignment 后的原地脏值也不得抛 TypeError/500。"""
    from app.models.user import User

    plan = make_plan(steps=[step("a", "api.delete")])
    plan.denied_actions.append({"action": "delete"})  # type: ignore[arg-type]
    registry = make_registry(session, User(username="perm-dirty", password_hash="x"))
    missing, pruned = plan_permission_violations(plan, registry, all_closed())
    assert missing == ["delete"] and pruned.steps == []


def test_denied_actions_keeps_strict_contract():
    assert TaskPlan.model_config["extra"] == "forbid"
    assert TaskPlan.model_config["strict"] is True
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({"goal": "g", "summary": "s", "evil": 1})


# ---------------------------------------------------------------------------
# plan_permission_violations：合并缺失动作、传递闭包裁剪、不改原对象
# ---------------------------------------------------------------------------

def test_plan_permission_violations_prunes_dependent_steps(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-plan", password_hash="x"))
    plan = make_plan(denied=["delete"], steps=[
        step("a", "project.create"),
        step("b", "api.delete"),
        step("c", "api.update", depends_on=["b"]),
    ])
    missing, pruned = plan_permission_violations(plan, registry, all_closed())
    assert missing == ["create", "update", "delete"]  # 按 PERMISSION_ACTIONS 顺序
    assert [s.step_id for s in pruned.steps] == []
    assert pruned.denied_actions == []
    assert (plan.goal, plan.summary, pruned.goal, pruned.summary) == ("g", "s", "g", "s")
    assert plan.clarifications == [] and pruned.clarifications == []
    assert [item.tool for item in plan.steps] == [
        "project.create", "api.delete", "api.update"]
    assert plan.denied_actions == ["delete"]


def test_mixed_plan_keeps_independent_allowed_steps(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-mixed", password_hash="x"))
    plan = make_plan(steps=[
        step("a", "project.create"),
        step("b", "api.update", depends_on=["a"]),
        step("c", "bank_variable.create"),
        step("d", "asset.create", depends_on=["c"]),
        step("e", "api.delete"),
        step("f", "bank_variable.delete", depends_on=["e"]),
    ])
    perms = UserAIPermissions(True, True, False, True)
    missing, pruned = plan_permission_violations(plan, registry, perms)
    assert missing == ["delete"]
    assert [s.step_id for s in pruned.steps] == ["a", "b", "c", "d"]
    assert pruned.denied_actions == []


def test_denied_actions_and_transitive_dependents_chain(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-chain", password_hash="x"))
    plan = make_plan(denied=["delete"], steps=[
        step("a", "project.create"),
        step("b", "api.delete"),
        step("c", "api.update", depends_on=["b"]),
        step("d", "api_example.create", depends_on=["c"]),
        step("e", "bank_variable.create"),
    ])
    # 申报 delete + 关 delete：missing 与非申报的 create/update 无关，
    # 被拒步骤及 depends_on 传递后继一并剔除。
    perms = UserAIPermissions(True, True, False, True)
    missing, pruned = plan_permission_violations(plan, registry, perms)
    assert missing == ["delete"]
    assert [s.step_id for s in pruned.steps] == ["a", "e"]


def test_unknown_tool_fails_closed_without_disabling_allowed_steps(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-unknown", password_hash="x"))
    plan = make_plan(steps=[
        step("a", "project.create"),
        step("b", "ghost.not_registered"),
        step("c", "bank_variable.create"),
    ])
    missing, pruned = plan_permission_violations(plan, registry, all_allowed())
    assert missing == []
    assert [s.step_id for s in pruned.steps] == ["a", "c"]
    assert isinstance(pruned.steps[0], PlannedStep)


def test_shared_step_object_repeated_in_graph_does_not_double_count(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-shared", password_hash="x"))
    # Pydantic 契约本身拒重复 step_id；共享对象用同一 dict 喂两条不同 step，
    # 再让它们依赖同一个安全步骤，验证闭包不会重复计数或误删。
    shared = step("a", "project.create")
    plan = TaskPlan.model_validate({
        "goal": "g", "summary": "s", "steps": [
            shared,
            {**shared, "step_id": "a2"},
            step("b", "bank_variable.update", depends_on=["a", "a2"]),
        ],
    })
    missing, pruned = plan_permission_violations(
        plan, registry, UserAIPermissions(True, False, True, True))
    assert missing == ["update"]
    assert [s.step_id for s in pruned.steps] == ["a", "a2"]
    assert plan.steps[0].tool == plan.steps[1].tool


def test_zero_step_plan_preserves_goal_summary_clarifications(session):
    from app.models.user import User

    registry = make_registry(session, User(username="perm-zero", password_hash="x"))
    plan = TaskPlan.model_validate({
        "plan_version": "2", "goal": "保留目标", "summary": "保留摘要",
        "denied_actions": [], "steps": [],
        "clarifications": [{
            "key": "q.name", "prompt": "叫什么名字？", "required": True,
        }],
    })
    missing, pruned = plan_permission_violations(plan, registry, all_closed())
    assert missing == []
    assert pruned.goal == "保留目标" and pruned.summary == "保留摘要"
    assert [q.key for q in pruned.clarifications] == ["q.name"]
    assert pruned.steps == [] and pruned.denied_actions == []


def test_permission_actions_are_the_single_source_of_truth():
    assert PERMISSION_ACTIONS == ("create", "update", "delete", "datasource_query")
    assert action_allowed(all_allowed(), "datasource_query") is True
    assert action_allowed(all_closed(), "datasource_query") is False


# ---------------------------------------------------------------------------
# fix round 1：提示词示例必须与真解析器同口径（SDD F1 / Challenger F1）
# ---------------------------------------------------------------------------

def _prompt_shape_example(system: str) -> str:
    """从 SYSTEM 提示词提取「照此返回」的示例；提取不到本身就算失败。"""
    marker = "Return exactly one JSON object matching this shape:\n"
    assert marker in system
    block = system.split(marker, 1)[1].split("\n\nRules:", 1)[0]
    start = block.index("{")
    return block[start:].strip()


def _replan_shape_example(system: str) -> str:
    marker = "Return JSON only, matching the task-plan contract:\n"
    assert marker in system
    return system.split(marker, 1)[1].split("\n\nRules:", 1)[0].strip()


def test_planner_and_replan_prompt_examples_parse_as_task_plans():
    """两个示例都必须是合法 JSON、能被严格 parse_task_plan 接收且形状一致。"""
    planner_example = _prompt_shape_example(_PLANNER_SYSTEM)
    replan_example = _replan_shape_example(_REPLAN_SYSTEM)
    planner_data = json.loads(planner_example)
    replan_data = json.loads(replan_example)
    assert planner_data["denied_actions"] == []
    assert replan_data["denied_actions"] == []
    assert parse_task_plan(planner_example).denied_actions == []
    assert parse_task_plan(replan_example).denied_actions == []


def test_planner_rules_are_numbered_once_and_in_order():
    """规则编号连续且没有重复；2b 是既有的 2/3 之间插入项。"""
    numbers = re.findall(r"(?m)^(\d+|2b)\. ", _PLANNER_SYSTEM)
    assert numbers == ["1", "2", "2b", "3", "4", "5", "6", "7", "8",
                       "9", "10", "11", "12", "13"]


def test_pruned_plan_revalidation_error_keeps_permission_i18n_params(monkeypatch):
    """裁剪后兜底 403 也带静态 key + 中英双语参数，不能退回无参数的中文裸文案。

    32e0d74d 起 permissionDenied 由后端统一下发 ``p1`` / ``p1_en``：
    中文模板用 ``{p1}``，英文目录用 ``{p1_en}``；两者必须同时存在，
    否则英文界面会回落中文 message。
    """
    from app.services.ai_assistant.v2 import planner as planner_module

    plan = make_plan(denied=["delete"], steps=[])
    registry = ToolRegistry()
    original_validate = planner_module.TaskPlan.model_validate

    def reject_pruned(payload, *args, **kwargs):
        if payload.get("denied_actions") == []:
            raise ValueError("pruned plan revalidation failed")
        return original_validate(payload, *args, **kwargs)

    monkeypatch.setattr(planner_module.TaskPlan, "model_validate", reject_pruned)
    with pytest.raises(AppError) as caught:
        plan_permission_violations(plan, registry, all_closed())
    assert caught.value.key == "errors.aiAssistant.permissionDenied"
    assert caught.value.params == {
        "p1": ACTION_LABELS["delete"],
        "p1_en": ACTION_LABELS_EN["delete"],
    }
    assert "删除数据" in caught.value.message
