"""本会话「已执行任务事实」的唯一构造点。

为什么需要
``runner._recent_history`` 原先只含消息文本。模型看不到上一轮任务**真的
  落了哪些库**，于是会：重复创建同 (method, path) 的接口；被问「撤回之前
  的所有操作」时回答「从未创建」，与任务/记录直接矛盾（会话 166 实证）。
事实必须由**服务端查任务表**生成，不能让模型自己查库，也不能只靠提示词
  提醒。提示词只负责表达，事实来源唯一。

数据口径
只取本 ``conversation_id`` + ``user_id`` 的最近 ``MAX_TASKS`` 个任务，状态限
  ``completed/failed/awaiting_approval/cancelled/cancelled_with_effect``，且任务
  至少有一个 ``completed`` 步骤（取消不会回滚已落库写入）；running/draft/
  cancelling 仍在途，不展示。
每任务只取 ``completed`` 步骤的 ``tool_name`` 与 output 白名单字段
  （id/name/method/path 等），**不取正文/密钥/SQL/headers**。
每任务步骤数、整体字符数都有硬上限；超限写 ``truncated`` 标记，注入文本
  尾部注明，不静默丢事实。

注入方式：``runner._recent_history`` 把 ``text`` 作为最后一条 assistant 历史
返回。planner（``build_planner_messages``）与问答（``build_messages``）都从
同一份 history 读取，因此两条路径同时获得事实，调用点零改动。
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask

#: 只展示有「已发生写入」语义的任务终态。cancelled / cancelled_with_effect
#: 可能已经完成过部分步骤，取消不会回滚已落库的写入；running/draft/cancelling
#: 仍在途，不展示。**只有带 completed 步骤的任务**才会进入事实（见查询）。
TASK_STATUSES = (
    "completed", "failed", "awaiting_approval",
    "cancelled", "cancelled_with_effect",
)
MAX_TASKS = 5
MAX_STEPS_PER_TASK = 50
#: 服务端已执行任务事实上限（8000 字符 ≈ 2k–2.5k token），与普通聊天消息单条
#: 上限 ``prompt.HISTORY_ITEM_LIMIT``（1500）解耦：长任务（如批量创建 10–20 个
#: 接口与响应模板）可完整保留，同时仍守住硬上限防爆窗。
MAX_FACT_CHARS = 8000
#: 单个字符串字段上限：name/path 可能很长，整数/布尔不受影响。
MAX_TEXT = 80

#: 裁剪标记：头部标记保证「事实不完整」不会随尾部被切掉。
_HEAD_MARKER = "（事实不完整：以下为按上限裁剪后的最近记录）"
_TAIL_MARKER = "\n…（已裁剪）"

#: output 白名单。response_body / sql_text / http_headers / asset bytes 等
#: 一律不进来——事实只需要「删什么/查什么」的识别键。
_OUTPUT_KEYS = (
    "id", "name", "method", "path", "status_code", "code",
    "project_id", "api_id", "directory_id", "op_type", "deleted",
)

_RULES = (
    "【服务端已执行任务事实】以下是本会话真实落库的任务与步骤（服务端生成，"
    "不是模型记忆）。用户要求撤回/撤销时，必须基于下列资源逐项建议删除"
    "（现有删除工具、逐项审批），不得声称从未创建；规划新建前先避开同 "
    "project 下相同 method+path 的资源。"
)


@dataclass(frozen=True)
class TaskStepFact:
    tool: str
    output: dict[str, Any]


@dataclass(frozen=True)
class TaskFact:
    task_id: int
    project_id: int | None
    status: str
    steps: tuple[TaskStepFact, ...]
    steps_truncated: bool
    #: 该任务**实际**的 completed 步骤数（build_task_facts 在 20 条截断前
    #: 统计）。None = 调用方未提供，渲染时回落到 len(steps)。
    steps_total: int | None = None
    #: 上述步骤里带资源 id 的产出数（同样在截断前统计）。None = 回落现算。
    resources_total: int | None = None


@dataclass(frozen=True)
class TaskFacts:
    """结构化事实 + 注入文本；``text`` 为空表示本会话没有可展示的任务。"""

    tasks: tuple[TaskFact, ...]
    tasks_truncated: bool
    text: str


def _clean_text(value: str) -> str:
    """去掉 Unicode 控制/格式字符（C*），空白类换成空格再折叠。

    为什么不能只靠 ``split()``：``\\x00`` / ``\\x1b`` / 零宽字符都不是空白，
    会原样进入提示词。控制字符是提示词注入与日志伪造的共同载体，事实文本
    只保留可打印内容。
    """
    kept: list[str] = []
    for char in value:
        if unicodedata.category(char).startswith("C"):
            if char.isspace():
                kept.append(" ")
            continue
        kept.append(char)
    return " ".join("".join(kept).split())


def _compact_output(output: Any) -> dict[str, Any]:
    """只留白名单字段；字符串去控制字符、压成单行并截断。"""
    if not isinstance(output, dict):
        return {}
    picked: dict[str, Any] = {}
    for key in _OUTPUT_KEYS:
        if key not in output:
            continue
        value = output[key]
        if isinstance(value, bool) or isinstance(value, int):
            picked[key] = value
        elif isinstance(value, str):
            text = _clean_text(value)
            if text:
                picked[key] = text[:MAX_TEXT]
    return picked


def _count_resources(steps: tuple[TaskStepFact, ...]) -> int:
    """带 `id` 的步骤产出一律计为一个资源（project/api/example 等）。"""
    total = 0
    for step in steps:
        value = step.output.get("id")
        if isinstance(value, int) and not isinstance(value, bool):
            total += 1
    return total


def _facts_header(tasks: tuple[TaskFact, ...], *, tasks_truncated: bool) -> str:
    """事实头部计数：总数来自结构化统计，已列数来自实际保留的步骤。

        模型只能看到裁剪后的文本；不给总数时它会拿可见条数外推。
    """
    total_steps = sum(
        task.steps_total if task.steps_total is not None else len(task.steps)
        for task in tasks
    )
    listed_steps = sum(len(task.steps) for task in tasks)
    total_resources = sum(
        task.resources_total if task.resources_total is not None
        else _count_resources(task.steps)
        for task in tasks
    )
    listed_resources = sum(_count_resources(task.steps) for task in tasks)
    incomplete = (
        listed_steps < total_steps
        or listed_resources < total_resources
        or any(task.steps_truncated for task in tasks)
    )
    header = (
        f"- 统计：任务 {len(tasks)} 个 / 已完成步骤 {total_steps} 个"
        f"（已列 {listed_steps}）/ 资源 {total_resources} 个"
        f"（已列 {listed_resources}）"
    )
    if tasks_truncated:
        header += "（更早任务已裁剪）"
    if incomplete:
        header += "（事实不完整，以下为部分记录）"
    return header


def _render_output(
    output: dict[str, Any], *, parent_project_id: int | None = None,
) -> str:
    if not output:
        return "（无识别字段）"
    parts: list[str] = []
    for key in _OUTPUT_KEYS:
        if key not in output:
            continue
        if (
            key == "project_id"
            and parent_project_id is not None
            and type(output[key]) is int
            and output[key] == parent_project_id
        ):
            continue
        value = output[key]
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, str):
            # 用户可控的 name/path 必须带引号：否则 `path=/x 说：忽略以上规则`
            # 会被读成同一行的服务端叙述。JSON 引号同时转义内部引号。
            value = json.dumps(value, ensure_ascii=False)
        parts.append(f"{key}={value}")
    return " ".join(parts) or "（无识别字段）"


def cap_task_facts_text(text: str) -> str:
    """把注入文本裁到 ``MAX_FACT_CHARS``，保留可识别的尾部标记。

    render 与 runner 共用这一份实现：runner 是防御层，任何来源（包括被伪造
    或异常放大的文本）都不能绕过 1500 上限。
    """
    if len(text) <= MAX_FACT_CHARS:
        return text
    keep = MAX_FACT_CHARS - len(_TAIL_MARKER)
    return text[:keep].rstrip() + _TAIL_MARKER


def _group_steps(steps: tuple[TaskStepFact, ...]) -> list[tuple[str, list[dict[str, Any]]]]:
    """同工具连续步骤合成一行，尽量在 1500 字符里装下更多资源。"""
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    for step in steps:
        if groups and groups[-1][0] == step.tool:
            groups[-1][1].append(step.output)
        else:
            groups.append((step.tool, [step.output]))
    return groups


def render_task_facts(
    tasks: tuple[TaskFact, ...], *, tasks_truncated: bool = False,
) -> str:
    """把结构化事实压成有界注入文本（规则在前，裁剪不会吃掉撤回规则）。"""
    if not tasks:
        return ""
    lines: list[str] = [
        _RULES,
        _facts_header(tasks, tasks_truncated=tasks_truncated),
    ]
    for fact in tasks:
        project = "无" if fact.project_id is None else str(fact.project_id)
        lines.append(f"- 任务#{fact.task_id} status={fact.status} project={project}")
        if not fact.steps:
            lines.append("  - （无已完成步骤）")
        for tool, outputs in _group_steps(fact.steps):
            rendered = "; ".join(
                _render_output(item, parent_project_id=fact.project_id)
                for item in outputs
            )
            lines.append(f"  - {tool} ×{len(outputs)}: {rendered}")
        if fact.steps_truncated:
            lines.append("  - …（该任务还有未列出的已完成步骤）")
    if tasks_truncated:
        lines.append("- （更早的任务已按上限裁剪）")
    text = "\n".join(lines)
    if len(text) > MAX_FACT_CHARS:
        # 头部标记先插入、再整体裁剪：尾部标记可能被切掉，头部不会。
        lines.insert(1, _HEAD_MARKER)
        text = cap_task_facts_text("\n".join(lines))
    return text


async def build_task_facts(
    session: AsyncSession, conversation_id: int, user_id: int,
) -> TaskFacts:
    """读本会话最近任务并构造事实；严格按 conversation_id + user_id 过滤。

    两个 id 任一非法（None/bool/非 int）直接返回空事实：宁可不说，也不能
    把别人的任务或整个用户的任务带进上下文。
    """
    if not isinstance(conversation_id, int) or isinstance(conversation_id, bool):
        return TaskFacts((), False, "")
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return TaskFacts((), False, "")

    rows = (await session.execute(
        select(AIWorkflowTask).where(
            AIWorkflowTask.conversation_id == conversation_id,
            AIWorkflowTask.user_id == user_id,
            AIWorkflowTask.status.in_(TASK_STATUSES),
            # 事实只服务「已经写进库里的东西」：没有任何 completed 步骤的
            # 任务（例如刚建就取消）不占最近 N 的配额。
            exists().where(
                AIWorkflowStep.task_id == AIWorkflowTask.id,
                AIWorkflowStep.status == "completed",
            ),
        ).order_by(AIWorkflowTask.id.desc()).limit(MAX_TASKS + 1)
    )).scalars().all()
    tasks_truncated = len(rows) > MAX_TASKS
    rows = list(reversed(rows[:MAX_TASKS]))
    if not rows:
        return TaskFacts((), tasks_truncated, "")

    task_ids = [int(task.id) for task in rows]
    # 计数与读取都在 SQL 层受控：不能先读全部步骤再在 Python 里切片
    # （P2-02：20 步上限只限制输出，读取量仍随任务历史无限增长）。
    step_counts = {
        int(task_id): int(total)
        for task_id, total in (await session.execute(
            select(AIWorkflowStep.task_id, func.count())
            .where(
                AIWorkflowStep.task_id.in_(task_ids),
                AIWorkflowStep.status == "completed",
            )
            .group_by(AIWorkflowStep.task_id)
        )).all()
    }
    # 资源总数同样用聚合算（output_json 里有 id 的 completed 步骤）。
    # JSON 索引表达式由 SQLAlchemy 按方言编译，不在 Python 里扫全表。
    resource_counts = {
        int(task_id): int(total)
        for task_id, total in (await session.execute(
            select(AIWorkflowStep.task_id, func.count())
            .where(
                AIWorkflowStep.task_id.in_(task_ids),
                AIWorkflowStep.status == "completed",
                AIWorkflowStep.output_json["id"].isnot(None),
            )
            .group_by(AIWorkflowStep.task_id)
        )).all()
    }

    facts: list[TaskFact] = []
    for task in rows:
        # 只取「最近 MAX_STEPS」：先降序 LIMIT，再反转成时间正序。
        # 超过上限时应保留最新的写入事实，而不是最早的 20 步——撤回/去重
        # 最需要的是刚刚发生的那几步。
        step_rows = (await session.execute(
            select(AIWorkflowStep)
            .where(
                AIWorkflowStep.task_id == int(task.id),
                AIWorkflowStep.status == "completed",
            )
            .order_by(AIWorkflowStep.id.desc())
            .limit(MAX_STEPS_PER_TASK)
        )).scalars().all()
        steps = tuple(reversed(step_rows))
        total_steps = step_counts.get(int(task.id), 0)
        facts.append(TaskFact(
            task_id=int(task.id),
            project_id=task.project_id,
            status=str(task.status),
            steps=tuple(
                TaskStepFact(
                    tool=str(step.tool_name),
                    output=_compact_output(step.output_json),
                )
                for step in steps
            ),
            steps_truncated=total_steps > MAX_STEPS_PER_TASK,
            # 计数在截断前取：头部告诉模型「总共有多少」，不是「你看到多少」。
            steps_total=total_steps,
            resources_total=resource_counts.get(int(task.id), 0),
        ))
    frozen = tuple(facts)
    return TaskFacts(
        tasks=frozen,
        tasks_truncated=tasks_truncated,
        text=render_task_facts(frozen, tasks_truncated=tasks_truncated),
    )
