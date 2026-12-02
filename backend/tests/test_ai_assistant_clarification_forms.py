"""澄清项控件推导与依赖编排：字段注解是唯一真源。"""
from __future__ import annotations

from app.services.ai_assistant.v2.clarification_forms import (
    CLARIFICATION_DEPENDENCIES,
    control_for_annotation,
    order_clarifications,
    unanswerable_required_fields,
)
from app.services.ai_assistant.v2.tools import build_registry


def test_every_required_id_field_gets_a_non_text_control():
    """未来新增的 id 字段自动获得合法控件，不能退回文本框死锁。"""
    registry = build_registry(None, None)
    for tool in registry.available():
        for name, field in tool.input_model.model_fields.items():
            if not field.is_required():
                continue
            control = control_for_annotation(field.annotation)
            if name in CLARIFICATION_DEPENDENCIES:
                assert control == "id", (tool.name, name)
            assert control != "text" or field.annotation is str, (tool.name, name)


def test_ordering_puts_project_before_template():
    questions = [
        {"key": "s.example_id", "step_id": "s", "field_path": "input.example_id", "required": True},
        {"key": "s.project_id", "step_id": "s", "field_path": "input.project_id", "required": True},
    ]
    ordered = order_clarifications(questions, step_inputs={"s": {}}, task_project_id=None)
    assert [q["field_path"] for q in ordered] == ["input.project_id", "input.example_id"]
    assert ordered[0]["ready"] is True
    assert ordered[0]["blocked_by"] == []
    assert ordered[1]["ready"] is False
    # 计划里没有 api_id 问题：该依赖没有任何可回答来源，不再计入阻塞。
    # 旧断言把「无法回答的依赖」也列出来，等于让用户对着一个填不了的
    # 字段干等（审计 P1，2026-11-20 改期望）。
    assert ordered[1]["blocked_by"] == ["aiAssistant.form.project.id"]


def test_template_is_ready_after_project_and_api_answered():
    questions = [
        {"key": "s.example_id", "step_id": "s", "field_path": "input.example_id", "required": True},
    ]
    ordered = order_clarifications(
        questions, step_inputs={"s": {"project_id": 3, "api_id": 9}}, task_project_id=None,
    )
    assert ordered[0]["ready"] is True
    assert ordered[0]["blocked_by"] == []


def test_task_project_satisfies_project_dependency():
    """任务级 project_id 与步骤输入同口径，避免项目页任务被误判未就绪。"""
    questions = [
        {"key": "s.datasource_id", "step_id": "s", "field_path": "input.datasource_id", "required": True},
    ]
    ordered = order_clarifications(
        questions, step_inputs={"s": {}}, task_project_id=7,
    )
    assert ordered[0]["ready"] is True
    assert ordered[0]["blocked_by"] == []


def test_answer_in_same_batch_satisfies_dependency():
    """同一次提交里已答的 project_id 也应让 datasource 就绪。"""
    questions = [
        {"key": "s.datasource_id", "step_id": "s", "field_path": "input.datasource_id", "required": True},
        {"key": "s.project_id", "step_id": "s", "field_path": "input.project_id", "required": True},
    ]
    ordered = order_clarifications(
        questions, step_inputs={"s": {}}, task_project_id=None,
        answered_fields={("s", "project_id")},
    )
    by_field = {q["field_path"]: q for q in ordered}
    assert by_field["input.datasource_id"]["ready"] is True
    assert by_field["input.project_id"]["ready"] is True


def test_required_field_without_dependency_source_is_unanswerable():
    """步骤级必答但依赖无来源：这是死任务，不能落库等用户回答。

    场景（审计 P1，2026-11-20）：全局会话里模型只问了 api_id，没问
    project_id，任务也没有项目——``/clarifications`` 没有任何入口能补
    project_id，问题永远无法回答。
    """
    questions = [
        {"key": "s.api_id", "step_id": "s", "field_path": "input.api_id",
         "required": True},
    ]
    deadlocked = unanswerable_required_fields(
        questions, step_inputs={"s": {}}, task_project_id=None,
    )
    assert deadlocked == ("input.api_id",)


def test_required_field_with_project_question_is_answerable():
    """计划同时问了 project_id 时依赖有来源，应正常落库为澄清任务。"""
    questions = [
        {"key": "s.api_id", "step_id": "s", "field_path": "input.api_id",
         "required": True},
        {"key": "s.project_id", "step_id": "s", "field_path": "input.project_id",
         "required": True},
    ]
    deadlocked = unanswerable_required_fields(
        questions, step_inputs={"s": {}}, task_project_id=None,
    )
    assert deadlocked == ()


def test_task_project_makes_step_question_answerable():
    """任务级 project_id 就是来源：候选查询同口径（resolve_project_id）。"""
    questions = [
        {"key": "s.api_id", "step_id": "s", "field_path": "input.api_id",
         "required": True},
    ]
    deadlocked = unanswerable_required_fields(
        questions, step_inputs={"s": {}}, task_project_id=7,
    )
    assert deadlocked == ()


def test_optional_question_without_source_is_not_a_gate():
    """不 required 的问题不进输入门，自然也不算死锁。"""
    questions = [
        {"key": "s.api_id", "step_id": "s", "field_path": "input.api_id",
         "required": False},
    ]
    assert unanswerable_required_fields(
        questions, step_inputs={"s": {}}, task_project_id=None,
    ) == ()


def test_completed_step_output_supplies_project_via_ref():
    """``$ref`` 指向已完成步骤的项目输出，也算有来源。"""
    questions = [
        {"key": "s.api_id", "step_id": "s", "field_path": "input.api_id",
         "required": True},
    ]
    step_inputs = {
        "s": {"project_id": {"$ref": "step_output", "step_id": "p", "path": "/id"}},
    }
    assert unanswerable_required_fields(
        questions,
        step_inputs=step_inputs,
        task_project_id=None,
        completed_outputs={"p": {"id": 9}},
    ) == ()


def test_dependency_blocker_ignores_dependency_without_source():
    """阻塞提示与死锁判定同源：无来源的依赖不显示「请先填 X」。"""
    questions = [
        {"key": "s.example_id", "step_id": "s",
         "field_path": "input.example_id", "required": True},
    ]
    ordered = order_clarifications(
        questions, step_inputs={"s": {}}, task_project_id=None,
    )
    # project_id / api_id 都没有可回答来源（计划没问），不能永远置灰。
    assert ordered[0]["ready"] is True
    assert ordered[0]["blocked_by"] == []
