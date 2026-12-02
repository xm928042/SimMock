"""计划摘要/预览的展示层截断与排版提示词（纯逻辑，不依赖数据库）。

``TaskPlan.summary`` 上限 2000、``PlannedStep.preview`` 上限 600，与前端
文档式摘要（「计划 / 将执行 / 注意」分块）共享同一展示上限。这里锁定：
1. ``clip_plan_copy`` 的 summary 上限与契约一致（2000），preview 兜底截到
   500；截断回退到行边界，不把编号列表项切成只剩序号的残尾；
2. 提示词要求模型用小标题分块、多步骤编号，让截断尽量少生效。
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

from app.services.ai_assistant.v2 import replan as replan_service
from app.services.ai_assistant.v2 import workflow as workflow_service
from app.services.ai_assistant.v2.contracts import PlannedStep, TaskPlan
from app.services.ai_assistant.v2.planner import (
    PREVIEW_MAX,
    SUMMARY_MAX,
    _PLANNER_SYSTEM,
    _REPLAN_SYSTEM,
    _summary_with_defaults,
    clip_plan_copy,
    parse_and_review_plan,
)
from app.services.ai_assistant.v2.registry import PlanReview


def _step(preview: str) -> PlannedStep:
    return PlannedStep(
        step_id="s1",
        tool="bank_operation.create",
        title="建查询",
        preview=preview,
        rationale="",
        input={},
        depends_on=[],
    )


def test_clip_plan_copy_limits_summary_and_preview():
    # preview 的契约上限是 600；用满 600 才能覆盖「超 500 必截」的真实形态。
    # summary 用 model_construct 构造超契约长度的值：正常解析在 2000 就被
    # 契约拒绝，这里只验证防御性截断本身。
    plan = TaskPlan.model_construct(
        goal="建一个查询",
        summary="长" * 2100,
        steps=[_step("短" * 600)],
    )

    out = clip_plan_copy(plan)

    assert len(out.summary) == SUMMARY_MAX == 2000
    assert out.summary.endswith("…")
    assert len(out.steps[0].preview) == PREVIEW_MAX == 500
    # model_copy 绕过校验；截断结果必须仍是可回读的合法 TaskPlan。
    reloaded = TaskPlan.model_validate(out.model_dump())
    assert len(reloaded.summary) == 2000
    assert len(reloaded.steps[0].preview) == 500


def test_clip_text_cuts_at_line_boundary_not_mid_list_item():
    """截断不能留下孤立的列表序号（用户实拍：正文下多出一个 "2"）。

    构造一个「超限点恰好落在列表项序号之后」的摘要：硬截断会留下
    ``…\\n2``，按行回退则停在上一个完整列表项，并以省略号收尾。
    """
    summary = "甲" * 1997 + "\n2" + "\n3. " + "乙" * 100
    plan = TaskPlan.model_construct(
        goal="建一个查询", summary=summary, steps=[],
    )

    out = clip_plan_copy(plan)

    assert len(out.summary) <= SUMMARY_MAX
    assert not out.summary.endswith("\n2")
    assert out.summary == "甲" * 1997 + "…"


def test_clip_text_keeps_hard_cut_when_first_line_is_too_long():
    """单行超长文本没有可用换行：退到行首会丢掉全部内容，只能硬截断。"""
    # 「将执行」行头 + 一个超长列表项；整段只有这一个换行。
    summary = "「将执行」\n1. " + "乙" * 2100
    plan = TaskPlan.model_construct(
        goal="建一个查询", summary=summary, steps=[],
    )

    out = clip_plan_copy(plan)

    assert len(out.summary) == SUMMARY_MAX
    # 行头（含完整序号）保留，正文被截断并由省略号表明。
    assert out.summary.startswith("「将执行」\n1. ")
    assert out.summary.endswith("…")


def test_clip_text_drops_trailing_bare_list_marker():
    """回退到行边界后若最后一行只剩序号（"\\n2"），继续退到上一行。

    这是用户实拍残尾的另一种落点：截断点在 "\n2" 之后的下一行；只回退
    一个换行仍会以孤立的 "2" 结尾。
    """
    summary = "甲" * 1200 + "\n1. " + "乙" * 740 + "\n2" + "\n3. " + "丙" * 100
    plan = TaskPlan.model_construct(
        goal="建一个查询", summary=summary, steps=[],
    )

    out = clip_plan_copy(plan)

    assert len(out.summary) <= SUMMARY_MAX
    assert out.summary == "甲" * 1200 + "\n1. " + "乙" * 740 + "…"


def test_summary_with_defaults_clips_at_line_boundary():
    """默认项目说明追加前的截断同样按行回退，不把说明接在孤立序号后。

    构造截断点恰好落在孤立 ``"\\n2"`` 之后的形态：硬切会留下 ``"\\n2…"``
    的残尾再接默认项目说明；按行 + 孤立序号回退则停在上一个完整行。
    """
    generated = [{"name": "Mock 项目", "code": "mock-project"}]
    note_len = len(_summary_with_defaults("……", generated, "zh-CN")) - 2
    clip_limit = SUMMARY_MAX - note_len
    # 硬切（旧实现）的切点正好落在孤立 "2" 之后；软切回退到上一个完整行。
    summary = "甲" * (clip_limit - 2) + "\n" + "2" + "丙丙"

    out = _summary_with_defaults(summary, generated, "zh-CN")

    assert len(out) <= SUMMARY_MAX
    before_note = out.split("已生成默认项目信息")[0].rstrip()
    assert not re.search(r"\n\s*\d+[.、]?…?$", before_note), (
        "默认项目说明不能接在孤立的列表序号后面"
    )
    assert "已生成默认项目信息" in out


def test_clip_plan_copy_leaves_short_copy_untouched():
    plan = TaskPlan(
        goal="建一个查询",
        summary="一句话计划",
        steps=[_step("两句话预览。")],
    )

    out = clip_plan_copy(plan)

    assert out is not plan
    assert out.summary == "一句话计划"
    assert out.steps[0].preview == "两句话预览。"


def test_clip_plan_copy_treats_none_as_noop():
    """契约字段不可空；这里用 model_construct 守住防御性分支。"""
    plan = TaskPlan.model_construct(
        goal="建一个查询",
        summary=None,
        steps=[
            PlannedStep.model_construct(
                step_id="s1",
                tool="bank_operation.create",
                title="建查询",
                preview=None,
                rationale="",
                input={},
                depends_on=[],
            )
        ],
    )

    out = clip_plan_copy(plan)

    assert out.summary is None
    assert out.steps[0].preview is None


def test_clip_plan_copy_preserves_other_fields_and_caller_object():
    plan = TaskPlan(
        goal="建一个查询",
        summary="长" * 800,
        steps=[
            PlannedStep(
                step_id="s1",
                tool="bank_operation.create",
                title="建查询",
                preview="短" * 600,
                rationale="先建查询再挂到接口",
                input={"name": "demo"},
                depends_on=["prepare"],
            ),
            PlannedStep(
                step_id="prepare",
                tool="project.create",
                title="建项目",
                preview="短",
                rationale="",
                input={"name": "demo"},
                depends_on=[],
            ),
        ],
    )

    out = clip_plan_copy(plan)

    assert out.goal == plan.goal
    assert out.steps[0].step_id == "s1"
    assert out.steps[0].tool == "bank_operation.create"
    assert out.steps[0].title == "建查询"
    assert out.steps[0].rationale == "先建查询再挂到接口"
    assert out.steps[0].input == {"name": "demo"}
    assert out.steps[0].depends_on == ["prepare"]
    assert out.steps[1].preview == "短"
    # 调用方对象保持原样：截断是纯展示层兜底，不是原地改写。
    assert plan.summary == "长" * 800
    assert plan.steps[0].preview == "短" * 600


def test_parse_and_review_plan_keeps_contract_summary_and_clips_preview():
    """review 必须看到原文；返回给前端/落库的摘要与契约同上限（2000）。

    summary 在契约上限内原样保留（旧实现 120 字符硬截断会把四步计划
    切成残尾）；preview 的展示上限（500）窄于契约上限（600），仍截。
    """
    seen: dict[str, str] = {}

    class StubRegistry:
        def review(self, plan: TaskPlan, **_kwargs) -> PlanReview:
            seen["summary"] = plan.summary
            seen["preview"] = plan.steps[0].preview
            return PlanReview()

    raw = json.dumps({
        "goal": "建一个查询",
        "summary": "长" * 800,
        "steps": [{
            "step_id": "s1",
            "tool": "bank_operation.create",
            "title": "建查询",
            "preview": "短" * 600,
            "input": {},
            "depends_on": [],
        }],
    })

    plan, review = parse_and_review_plan(
        raw, registry=StubRegistry(), has_project_context=False)

    assert len(seen["summary"]) == 800
    assert len(seen["preview"]) == 600
    assert len(plan.summary) == 800
    assert len(plan.steps[0].preview) == 500
    assert isinstance(review, PlanReview)


def test_planner_prompt_requires_block_and_numbered_copy():
    prompt = _PLANNER_SYSTEM

    assert "小标题" in prompt
    for block in ("计划", "将执行", "注意"):
        assert f"「{block}」" in prompt
    assert "1. / 2. / 3." in prompt
    assert "单步骤写两句话" in prompt
    assert "内部 id" in prompt
    # 位置感知：schema 的 "summary" 描述与规则 10 各要一次。只数全 prompt
    # 出现次数会被「把两处写在同一行」满足（审计 P2-2 变异实证）。
    schema_line = next(
        line for line in prompt.splitlines() if line.lstrip().startswith('"summary"')
    )
    assert "每项单独一行" in schema_line
    rule_10 = prompt.split("10. Write the top-level", 1)[1].split("\n11.", 1)[0]
    assert "每项单独一行" in rule_10
    # 重排提案批准后会覆盖 task.summary，同一口径必须同步到 replan 提示词。
    replan_schema = next(line for line in _REPLAN_SYSTEM.splitlines() if '"summary"' in line)
    assert "每项单独一行" in replan_schema


class _ProposalRegistry:
    """只实现 replan 提案路径需要的 review；不触真实工具表。"""

    def review(self, plan, **_kwargs) -> PlanReview:
        return PlanReview()


class _ReplanSession:
    async def commit(self) -> None:
        pass

    async def refresh(self, _value) -> None:
        pass


class _WorkflowSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, value: object) -> None:
        self.added.append(value)

    async def execute(self, *_args, **_kwargs) -> None:
        pass

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def refresh(self, _value) -> None:
        pass


def _step_row(step_key: str, status: str, *, tool_name: str, input_json=None):
    return SimpleNamespace(
        step_key=step_key,
        status=status,
        tool_name=tool_name,
        input_json=input_json or {},
        body_text=None,
        output_json=None,
    )


async def test_run_replan_clips_proposal_before_write(monkeypatch):
    """提案落库前走同一截断：summary 在契约内保留，preview 受 500 上限。"""
    done_input = {"code": "abc", "name": "ABC"}
    target_input = {"code": "abc", "name": "ABC"}
    plan_json = {
        "plan_version": "2",
        "goal": "创建项目",
        "summary": "旧计划",
        "steps": [
            {"step_id": "done", "tool": "project.create", "title": "建项目",
             "preview": "建项目", "input": done_input, "depends_on": []},
            {"step_id": "s1", "tool": "project.create", "title": "改项目",
             "preview": "旧预览", "input": target_input, "depends_on": []},
            {"step_id": "s2", "tool": "api.create", "title": "建接口",
             "preview": "旧预览",
             "input": {"method": "GET", "path": "/x", "name": "X"},
             "depends_on": ["s1"]},
        ],
    }
    task = SimpleNamespace(
        id=1, user_id=1, status="replanning", cancel_requested=0,
        lease_owner=None, lease_expires_at=None, revision=1,
        plan_json=plan_json, replan_target_key="s1", replan_feedback="改名",
        proposed_plan_json=None, proposed_revision=None,
        replan_error_json=None, last_error_code=None,
    )
    rows = [
        _step_row("done", "completed", tool_name="project.create",
                  input_json=done_input),
        _step_row("s1", "rejected", tool_name="project.create",
                  input_json=target_input),
        _step_row("s2", "awaiting_approval", tool_name="api.create",
                  input_json={"method": "GET", "path": "/x", "name": "X"}),
    ]
    raw = json.dumps({
        "plan_version": "2",
        "goal": "创建项目",
        "summary": "长" * 800,
        "steps": [
            {"step_id": "done", "tool": "project.create", "title": "建项目",
             "preview": "建项目", "input": done_input, "depends_on": []},
            {"step_id": "s1", "tool": "project.create", "title": "改项目",
             "preview": "短" * 600, "input": target_input, "depends_on": []},
            {"step_id": "s2", "tool": "api.create", "title": "建接口",
             "preview": "短" * 600,
             "input": {"method": "GET", "path": "/x", "name": "X"},
             "depends_on": ["s1"]},
        ],
    })

    async def _fake_permissions(_session, _user_id, _permissions):
        return object()

    async def _fake_owned_task(*_args, **_kwargs):
        return task

    async def _fake_task_steps(*_args, **_kwargs):
        return rows

    async def _fake_llm(*_args, **_kwargs):
        return raw

    def _fake_deny(*_args, **_kwargs) -> None:
        return None

    def _fake_messages(**_kwargs):
        return []

    monkeypatch.setattr(replan_service, "_resolve_permissions", _fake_permissions)
    monkeypatch.setattr(replan_service, "owned_task", _fake_owned_task)
    monkeypatch.setattr(replan_service, "task_steps", _fake_task_steps)
    monkeypatch.setattr(replan_service, "_call_llm", _fake_llm)
    monkeypatch.setattr(replan_service, "_deny_plan", _fake_deny)
    monkeypatch.setattr(replan_service, "build_replan_messages", _fake_messages)

    out = await replan_service.run_replan(
        _ReplanSession(), task_id=1, user_id=1, worker_id="w1",
        settings=None, registry=_ProposalRegistry(),
    )

    assert out.status == "awaiting_plan_confirmation"
    proposal = out.proposed_plan_json
    assert proposal["summary"] == "长" * 800
    by_id = {step["step_id"]: step for step in proposal["steps"]}
    assert len(by_id["s1"]["preview"]) == PREVIEW_MAX
    assert len(by_id["s2"]["preview"]) == PREVIEW_MAX
    # skip 场景：已完成步骤的 input 逐字保留，不允许补 apply_mode。
    assert by_id["done"]["input"] == done_input
    assert "apply_mode" not in by_id["done"]["input"]
    assert by_id["done"]["preview"] == "建项目"


async def test_replace_plan_persists_clipped_copy(monkeypatch):
    """计划编辑/澄清补答落库：summary 在契约内保留，preview 受 500 上限。"""
    task = SimpleNamespace(
        id=7, status="awaiting_approval", plan_json={}, goal="旧目标",
        summary="旧摘要", plan_version=3, pause_requested=0,
        cancel_requested=0, context_json={},
    )
    session = _WorkflowSession()

    async def _fake_owned_task(*_args, **_kwargs):
        return task

    async def _fake_task_steps(*_args, **_kwargs):
        return []

    monkeypatch.setattr(workflow_service, "owned_task", _fake_owned_task)
    monkeypatch.setattr(workflow_service, "task_steps", _fake_task_steps)

    plan = TaskPlan(
        goal="建一个项目",
        summary="长" * 800,
        steps=[PlannedStep(
            step_id="s1", tool="project.create", title="建项目",
            preview="短" * 600, rationale="", input={"name": "demo"},
            depends_on=[],
        )],
    )

    out = await workflow_service.replace_plan(
        session, task_id=task.id, user_id=1, plan=plan,
    )

    assert out is task
    assert task.summary == "长" * 800
    assert task.plan_json["summary"] == "长" * 800
    assert len(task.plan_json["steps"][0]["preview"]) == PREVIEW_MAX
    assert task.plan_json["steps"][0]["title"] == "建项目"
    assert task.plan_json["steps"][0]["input"] == {"name": "demo"}
    assert len(session.added) == 1
    assert session.added[0].input_json == {"name": "demo"}
    assert session.added[0].body_text is None

