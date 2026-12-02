"""撤回/删除请求的结构化候选资源（初始规划与重排共用）。

为什么不能只靠 ``task_facts``：事实文本是给模型读的摘要，受
``MAX_FACT_CHARS=1500``、每任务 20 步、最近 3 个任务的硬上限；项目接口
清单又按 id 升序截前 200 条（``_v2_project_resources``）。两者叠加时，
「撤回本会话刚创建的资源」在大项目/长会话里正好看不见目标（高 id 的
新资源落在截断尾部）。本模块只读取本会话、本用户、已终态任务的
completed 创建步骤，产出有界的结构化条目，供 planner 提示词与目标守卫
共同使用。

安全边界：
- 严格按 conversation_id + user_id 过滤，不接受客户端传入的 id；
- 只认创建类工具白名单，输出复用 ``task_facts._compact_output`` 的
  白名单清洗（正文/SQL/headers/字节不进入提示词）；
- 条目数有硬上限，超限写 ``truncated``，模型必须显式说明不完整；
- 这里只提供「候选」，不是授权：执行器仍做 project.write 与逐步 impact
  审批，目标守卫只负责拦住上下文外的字面量 id。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.services.ai_assistant.v2.followup_targets import mentions_prior_target
from app.services.ai_assistant.v2.task_facts import (
    TASK_STATUSES,
    _compact_output,
)

#: 与事实的 3 任务留一点余量：撤回通常跨最近几个任务，但提示词不能无限。
MAX_WITHDRAWAL_TASKS = 5
#: 结构化条目比事实文本便宜（无叙述行），但仍要能装进 planner 预算。
MAX_WITHDRAWAL_STEPS = 60

#: 只认明确的创建工具。不用 ``endswith(".create")``：未来新增的 create
#: 工具可能有不同的输出/删除语义，未列入白名单时宁可不候选，也不能让
#: 模型拿一个我们没审过的 id 去删除。
_CREATE_TOOLS = frozenset({
    "project.create",
    "api.create",
    "api_example.create",
    "directory.create",
    "bank_operation.create",
    "bank_variable.create",
    "asset.create",
})

_KIND_BY_TOOL = {
    "project.create": "project",
    "api.create": "api",
    "api_example.create": "example",
    "directory.create": "directory",
    "bank_operation.create": "bank_operation",
    "bank_variable.create": "variable",
    "asset.create": "asset",
}

#: 条目里允许携带的识别字段；全部已由 ``_compact_output`` 清洗/截断。
_EXTRA_KEYS = (
    "name", "method", "path", "status_code", "project_id",
    "api_id", "directory_id", "op_type",
)

#: 「撤回本会话/刚才/上次创建」的会话来源信号。只用于**初始准入**：
#: 命中时项目资源清单不能补成撤回来源；显式点名的路径/ID/名称仍走普通删除。
#:
#: 不能把 `last`/`previous`/`上次`/`本次` 单独当会话来源：它们同样是
#: 「last release / 上次发布」这类普通时间/发布修饰语。前序时间词只有在
#: 后接创建/操作动作时才是会话回指；明确的当前对象词（本会话/刚才/上一条）
#: 才可单独命中。
_SESSION_SCOPE_RE = re.compile(
    r"(?:本会话|这次会话|本次会话|刚才|上一条|上一个"
    r"|(?:本次|这次|此次|之前|此前|先前|早先|上次|上轮|上一轮|上一次|刚刚)"
    r"\s*[^，。；,;!?！？]{0,12}?(?:创建|新建|建|添加|生成|导入|做|操作)"
    r"|刚刚那(?:个|条)?"
    r"|\bthis conversation\b"
    r"|\bwhat you (?:just )?(?:created|added|did)\b"
    r"|\byou just (?:created|added)\b"
    r"|\bjust (?:created|added)\b"
    r"|\b(?:last|previous)\s+(?:task|operation|step|request|api|one)\b"
    r"|\b(?:last|previous)\s+time\b"
    r"|\b(?:previously|earlier)\s+(?:created|added)\b"
    r"|\b(?:created|added)\s+(?:earlier|previously)\b)",
    re.IGNORECASE,
)
#: ``extract_delete_keyword`` 对英文撤回动词也会返回 ASCII token；它们不是
#: 目标名，不能据此把会话撤回误判成显式取消。
_NON_TARGET_KEYWORDS = frozenset({
    "undo", "roll", "revert", "withdraw", "back", "last", "previous",
    "delete", "remove", "drop",
})


def mentions_session_withdrawal(request: str) -> bool:
    """请求是否明确指向「本会话/刚才/上次」的资源，而非显式点名删除。

    这是初始准入的**窄信号**，不是新的意图解析器：删除意图仍由
    ``has_delete_intent`` 判定；这里只复用既有前序目标 cue 与会话范围词。
    显式路径/ID/名称（``extract_delete_keyword`` 非空且不是撤回动词）不命中，
    保持普通删除的项目资源准入。
    """
    if not isinstance(request, str):
        return False
    # 只在删除意图内调用；这里再判一次，避免纯问答里的「刚才」被误用。
    from app.services.ai_assistant.v2.planner import has_delete_intent

    text = unicodedata.normalize("NFKC", request)
    if not has_delete_intent(text):
        return False
    from app.services.ai_assistant.capabilities import extract_delete_keyword

    keyword = extract_delete_keyword(text)
    if keyword and keyword.lower() not in _NON_TARGET_KEYWORDS:
        return False
    return bool(mentions_prior_target(text) or _SESSION_SCOPE_RE.search(text))


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


@dataclass(frozen=True)
class WithdrawalCandidates:
    """本会话创建过的资源；``entries`` 按最新任务/步骤在前排序。"""

    entries: tuple[dict[str, Any], ...]
    truncated: bool
    tasks_total: int
    steps_total: int

    @property
    def api_ids(self) -> set[int]:
        return {
            int(entry["id"]) for entry in self.entries
            if entry.get("kind") == "api"
        }

    @property
    def example_ids(self) -> set[int]:
        return {
            int(entry["id"]) for entry in self.entries
            if entry.get("kind") == "example"
        }

    @property
    def example_to_api(self) -> dict[int, int]:
        mapping: dict[int, int] = {}
        for entry in self.entries:
            if entry.get("kind") != "example":
                continue
            example_id = _positive_int(entry.get("id"))
            api_id = _positive_int(entry.get("api_id"))
            if example_id is None or api_id is None:
                continue
            mapping[example_id] = api_id
        return mapping

    def payload(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for entry in self.entries:
            kind = str(entry.get("kind") or "")
            if kind:
                counts[kind] = counts.get(kind, 0) + 1
        return {
            "entries": [dict(entry) for entry in self.entries],
            "truncated": self.truncated,
            "tasks_total": self.tasks_total,
            "steps_total": self.steps_total,
            "counts": counts,
        }


async def build_withdrawal_candidates(
    session: AsyncSession,
    conversation_id: int | None,
    user_id: int | None,
    *,
    project_id: int | None = None,
    include_task_id: int | None = None,
) -> WithdrawalCandidates | None:
    """读取「本会话创建过、可撤回」的有界资源清单。

    ``project_id`` 非空时只取该项目下的任务：计划本身绑定一个项目，跨项目
    的删除应由那个项目的会话/计划处理，避免目标守卫在本项目计划里放行
    另一个项目的 id。全局会话（project_id=None）不额外过滤，执行器仍按
    每个资源所在项目做写权限与 impact 审批。

    ``include_task_id`` 用于重排：当前任务此时是 ``replanning``，不在终态
    白名单里，但它自己已完成的创建步骤正是「撤回刚才那一步」的主要目标。
    只放行这一个任务 id，且仍受 conversation_id + user_id 约束。
    """
    if not isinstance(conversation_id, int) or isinstance(conversation_id, bool):
        return None
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return None

    task_filter: list[Any] = [
        AIWorkflowTask.conversation_id == conversation_id,
        AIWorkflowTask.user_id == user_id,
        # 没有 completed 创建步骤的任务不占候选配额。
        exists().where(
            AIWorkflowStep.task_id == AIWorkflowTask.id,
            AIWorkflowStep.status == "completed",
            AIWorkflowStep.tool_name.in_(_CREATE_TOOLS),
        ),
    ]
    if isinstance(include_task_id, int) and not isinstance(include_task_id, bool):
        task_filter.append(or_(
            AIWorkflowTask.status.in_(TASK_STATUSES),
            AIWorkflowTask.id == include_task_id,
        ))
    else:
        task_filter.append(AIWorkflowTask.status.in_(TASK_STATUSES))
    if isinstance(project_id, int) and not isinstance(project_id, bool):
        # 兼容「先建项目再建接口」任务（task.project_id=NULL，子步骤 output_json 携带 project_id）；
        # 下方按步骤 output_json.project_id 精确筛回目标项目，不跨项目泄露。
        task_filter.append(or_(
            AIWorkflowTask.project_id == project_id,
            AIWorkflowTask.project_id.is_(None),
        ))

    tasks_total = int((await session.execute(
        select(func.count())
        .select_from(AIWorkflowTask)
        .where(*task_filter)
    )).scalar_one())
    if tasks_total <= 0:
        return None

    task_rows = (await session.execute(
        select(AIWorkflowTask.id, AIWorkflowTask.project_id)
        .where(*task_filter)
        .order_by(AIWorkflowTask.id.desc())
        .limit(MAX_WITHDRAWAL_TASKS)
    )).all()
    task_project_by_id = {int(row[0]): row[1] for row in task_rows}
    task_ids = list(task_project_by_id.keys())
    if not task_ids:
        return None

    step_filter: list[Any] = [
        AIWorkflowStep.task_id.in_(task_ids),
        AIWorkflowStep.status == "completed",
        AIWorkflowStep.tool_name.in_(_CREATE_TOOLS),
    ]
    steps_total = int((await session.execute(
        select(func.count())
        .select_from(AIWorkflowStep)
        .where(*step_filter)
    )).scalar_one())
    rows = (await session.execute(
        select(AIWorkflowStep)
        .where(*step_filter)
        .order_by(AIWorkflowStep.task_id.desc(), AIWorkflowStep.id.desc())
        .limit(MAX_WITHDRAWAL_STEPS)
    )).scalars().all()

    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for step in rows:
        kind = _KIND_BY_TOOL.get(str(step.tool_name))
        if kind is None:
            continue
        compact = _compact_output(step.output_json or {})
        resource_id = _positive_int(compact.get("id"))
        if resource_id is None:
            continue
        # task.project_id=NULL 的混合任务，必须逐步骤验证归属目标项目。
        if (
            isinstance(project_id, int)
            and not isinstance(project_id, bool)
            and task_project_by_id.get(int(step.task_id)) is None
        ):
            if kind == "project":
                if resource_id != project_id:
                    continue
            elif _positive_int(compact.get("project_id")) != project_id:
                continue
        # 模板删除必须能解析回父接口；缺少 api_id 的输出无法安全撤销。
        if kind == "example" and _positive_int(compact.get("api_id")) is None:
            continue
        key = (kind, resource_id)
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, Any] = {
            "kind": kind,
            "id": resource_id,
            "task_id": int(step.task_id),
        }
        for name in _EXTRA_KEYS:
            if name in compact:
                entry[name] = compact[name]
        entries.append(entry)

    if not entries:
        return None

    return WithdrawalCandidates(
        entries=tuple(entries),
        truncated=(
            steps_total > MAX_WITHDRAWAL_STEPS
            or tasks_total > MAX_WITHDRAWAL_TASKS
        ),
        tasks_total=tasks_total,
        steps_total=steps_total,
    )
