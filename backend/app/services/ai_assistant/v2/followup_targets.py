"""同会话已完成写入步骤的有限跟进目标视图。

该视图只为初始规划提供候选事实，不构成执行授权。只有结构化输出严格
匹配、目标实体仍存活、当前用户仍可写且候选唯一时才暴露目标。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import can_write_project
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.resource_display import display_cell

MAX_FOLLOWUP_SCAN_ROWS = 200
MAX_FOLLOWUP_CANDIDATES = 50

# 仅决定是否查候选；不改变意图路由，也不从原句解析任何 id。
_PRIOR_TARGET_CUE = re.compile(
    r"[把给]它|在它上|(?:刚(?:刚|才)?(?:创建|新建|建)的|刚才那[个条]|上一[个条])\s*(?:接口|API\b)"
    r"|\b(?:(?:to|for|rename|update|edit|modify) it|(?:last|previous) API"
    r"|(?:API|one) (?:you|we) just (?:created|added))\b",
    re.IGNORECASE,
)

# 批量跟进同会话新建的一组接口（例如「在每个接口创建响应」「把之前的接口改名」
# 「对这些接口逐个试一试」）：仅决定是否查候选，不改变路由，执行仍走原授权。
_PRIOR_APIS_BATCH_CUE = re.compile(
    r"(?:每个|所有|全部|这些|那些|这\s*\d+\s*个|那\s*\d+\s*个|这几个|那几个|"
    r"之前(?:创建|新建|建)?的?|刚才(?:创建|新建|建)?的?|前面(?:创建|新建|建)?的?|"
    r"旧的?)\s*(?:示例)?(?:接口|API\b|响应模板|模板)"
    r"|\b(?:each|all|these|those|previous(?:ly)?\s+created)\s+(?:apis?|endpoints?|templates?)\b",
    re.IGNORECASE,
)


def mentions_prior_target(request: str) -> bool:
    """Identify common references to a prior target, not a source of authority."""
    return bool(_PRIOR_TARGET_CUE.search(request))


def mentions_prior_apis_batch(request: str) -> bool:
    """Identify references to a batch of APIs created earlier in this conversation."""
    return bool(_PRIOR_APIS_BATCH_CUE.search(request or ""))


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


@dataclass(frozen=True)
class FollowupTargets:
    """可展示给 planner 的唯一候选及不确定状态。"""

    target: dict[str, Any] | None
    truncated: bool
    ambiguous: bool
    candidates_total: int

    @property
    def api_id(self) -> int | None:
        if self.target is None or self.truncated or self.ambiguous or self.candidates_total != 1:
            return None
        return _positive_int(self.target.get("id"))

    def payload(self) -> dict[str, Any]:
        return {
            "target": dict(self.target) if self.api_id is not None else None,
            "truncated": self.truncated,
            "ambiguous": self.ambiguous,
            "candidates_total": self.candidates_total,
        }


@dataclass(frozen=True)
class FollowupProject:
    """可展示给 planner 的同会话唯一新建项目候选及不确定状态。"""

    target: dict[str, Any] | None
    truncated: bool
    ambiguous: bool
    candidates_total: int

    @property
    def project_id(self) -> int | None:
        if self.target is None or self.truncated or self.ambiguous or self.candidates_total != 1:
            return None
        return _positive_int(self.target.get("id"))

    def payload(self) -> dict[str, Any]:
        return {
            "target": dict(self.target) if self.project_id is not None else None,
            "truncated": self.truncated,
            "ambiguous": self.ambiguous,
            "candidates_total": self.candidates_total,
        }


def _empty(*, truncated: bool = False, ambiguous: bool = False,
           candidates_total: int = 0) -> FollowupTargets:
    return FollowupTargets(
        target=None, truncated=truncated, ambiguous=ambiguous,
        candidates_total=candidates_total,
    )


def _empty_project(*, truncated: bool = False, ambiguous: bool = False,
                   candidates_total: int = 0) -> FollowupProject:
    return FollowupProject(
        target=None, truncated=truncated, ambiguous=ambiguous,
        candidates_total=candidates_total,
    )


async def build_followup_project(
    session: AsyncSession,
    *,
    conversation_id: int | None,
    user_id: int | None,
) -> FollowupProject:
    """解析同用户、同会话的唯一已完成 ``project.create`` 目标。

    仅在无页面项目上下文时为初始规划提供可信候选，不构成执行授权。
    若同会话建出过多个仍存活项目，一律按歧义关闭，避免误路由到另一项目。
    """
    if any(_positive_int(value) is None for value in (conversation_id, user_id)):
        return _empty_project()

    user = await session.get(User, user_id, populate_existing=True)
    if user is None:
        return _empty_project()

    scan_limit = MAX_FOLLOWUP_SCAN_ROWS
    rows = (await session.execute(
        select(
            AIWorkflowTask.status, AIWorkflowStep.status,
            AIWorkflowStep.tool_name, AIWorkflowStep.output_json,
        )
        .join(AIWorkflowTask, AIWorkflowTask.id == AIWorkflowStep.task_id)
        .where(
            AIWorkflowTask.user_id == user_id,
            AIWorkflowTask.conversation_id == conversation_id,
            AIWorkflowTask.status == "completed",
            AIWorkflowStep.status == "completed",
            AIWorkflowStep.tool_name == "project.create",
        )
        .order_by(AIWorkflowStep.id.desc())
        .limit(scan_limit + 1)
    )).all()

    if len(rows) > scan_limit:
        return _empty_project(truncated=True)

    output_ids: set[int] = set()
    for task_status, step_status, tool_name, output in rows:
        if (task_status, step_status, tool_name) != ("completed", "completed", "project.create"):
            continue
        if not isinstance(output, dict):
            continue
        project_id = _positive_int(output.get("id"))
        if project_id is None:
            continue
        output_ids.add(project_id)
    if not output_ids:
        return _empty_project()

    current_projects = (await session.execute(
        select(Project)
        .where(Project.id.in_(output_ids))
        .order_by(Project.id.asc())
        .limit(MAX_FOLLOWUP_CANDIDATES + 1)
        .execution_options(populate_existing=True)
    )).scalars().all()
    if len(current_projects) > MAX_FOLLOWUP_CANDIDATES:
        return _empty_project(truncated=True)
    if len(current_projects) > 1:
        return _empty_project(ambiguous=True, candidates_total=len(current_projects))
    if not current_projects:
        return _empty_project()

    project = current_projects[0]
    if not await can_write_project(session, project, user):
        return _empty_project()

    return FollowupProject(
        target={
            "id": project.id,
            "code": display_cell(project.code, 50),
            "name": display_cell(project.name, 100),
        },
        truncated=False,
        ambiguous=False,
        candidates_total=1,
    )


@dataclass(frozen=True)
class SessionCreatedApis:
    """同会话、同项目内已完成 ``api.create`` 的存活接口清单（供批量续改/补模板/试一试）。"""

    apis: tuple[dict[str, Any], ...]
    truncated: bool

    @property
    def api_ids(self) -> set[int]:
        if self.truncated:
            return set()
        return {
            item["id"]
            for item in self.apis
            if _positive_int(item.get("id")) is not None
        }

    def project_id_for_api_ids(self, target_api_ids: set[int]) -> int | None:
        if self.truncated or not target_api_ids or not target_api_ids.issubset(self.api_ids):
            return None
        pids = {
            pid for item in self.apis
            if _positive_int(item.get("id")) in target_api_ids
            and (pid := _positive_int(item.get("project_id"))) is not None
        }
        return next(iter(pids)) if len(pids) == 1 else None

    def payload(self) -> dict[str, Any]:
        return {
            "apis": [dict(item) for item in self.apis] if not self.truncated else [],
            "truncated": self.truncated,
            "total": len(self.apis) if not self.truncated else 0,
        }


async def build_session_created_apis(
    session: AsyncSession,
    *,
    conversation_id: int | None,
    user_id: int | None,
    project_id: int | None,
    allow_any_project: bool = False,
) -> SessionCreatedApis:
    """解析同用户、同会话、同项目（或 ``allow_any_project=True`` 时跨会话新建项目）的全部存活 ``api.create`` 产物。

    与 ``build_followup_targets`` 同源安全口径：严格正整数、刷新 Project/User
    复核写权、精确字符串三元组过滤（防 MySQL 大小写不敏感）、双 N+1 截断探测、
    名称/路径经 ``display_cell`` 清洗。截断时 fail-closed 返回空集合。
    """
    if _positive_int(conversation_id) is None or _positive_int(user_id) is None:
        return SessionCreatedApis((), False)
    if not allow_any_project and _positive_int(project_id) is None:
        return SessionCreatedApis((), False)

    user = await session.get(User, user_id, populate_existing=True)
    if user is None:
        return SessionCreatedApis((), False)

    target_pid = _positive_int(project_id)
    if target_pid is not None:
        project = await session.get(Project, target_pid, populate_existing=True)
        if project is None or not await can_write_project(session, project, user):
            return SessionCreatedApis((), False)

    scan_limit = MAX_FOLLOWUP_SCAN_ROWS
    rows = (await session.execute(
        select(
            AIWorkflowTask.status, AIWorkflowStep.status,
            AIWorkflowStep.tool_name, AIWorkflowStep.output_json,
        )
        .join(AIWorkflowTask, AIWorkflowTask.id == AIWorkflowStep.task_id)
        .where(
            AIWorkflowTask.user_id == user_id,
            AIWorkflowTask.conversation_id == conversation_id,
            AIWorkflowTask.status == "completed",
            AIWorkflowStep.status == "completed",
            AIWorkflowStep.tool_name == "api.create",
        )
        .order_by(AIWorkflowStep.id.desc())
        .limit(scan_limit + 1)
    )).all()

    if len(rows) > scan_limit:
        return SessionCreatedApis((), True)

    output_pairs: dict[int, int] = {}
    for task_status, step_status, tool_name, output in rows:
        if (task_status, step_status, tool_name) != ("completed", "completed", "api.create"):
            continue
        if not isinstance(output, dict):
            continue
        api_id = _positive_int(output.get("id"))
        output_project_id = _positive_int(output.get("project_id"))
        if api_id is None or output_project_id is None:
            continue
        if target_pid is not None and output_project_id != target_pid:
            continue
        output_pairs.setdefault(api_id, output_project_id)
    if not output_pairs:
        return SessionCreatedApis((), False)

    writable_pids: set[int] = set()
    if target_pid is not None:
        writable_pids.add(target_pid)
    else:
        for pid in set(output_pairs.values()):
            proj = await session.get(Project, pid, populate_existing=True)
            if proj is not None and await can_write_project(session, proj, user):
                writable_pids.add(pid)
    if not writable_pids:
        return SessionCreatedApis((), False)

    scoped_ids = {
        aid for aid, pid in output_pairs.items() if pid in writable_pids
    }
    if not scoped_ids:
        return SessionCreatedApis((), False)

    current_apis = (await session.execute(
        select(Api.id, Api.project_id, Api.method, Api.path, Api.name)
        .where(Api.id.in_(scoped_ids), Api.project_id.in_(writable_pids))
        .order_by(Api.id.asc())
        .limit(MAX_FOLLOWUP_CANDIDATES + 1)
    )).all()
    if len(current_apis) > MAX_FOLLOWUP_CANDIDATES:
        return SessionCreatedApis((), True)
    return SessionCreatedApis(
        apis=tuple(
            {
                "id": api.id,
                "project_id": api.project_id,
                "method": display_cell(api.method, 16),
                "path": display_cell(api.path, 255),
                "name": display_cell(api.name, 100),
            }
            for api in current_apis
            if output_pairs.get(api.id) == api.project_id
        ),
        truncated=False,
    )


async def build_followup_targets(
    session: AsyncSession,
    *,
    conversation_id: int | None,
    user_id: int | None,
    project_id: int | None,
) -> FollowupTargets:
    """解析同用户、同会话、同项目的唯一已完成 ``api.create`` 目标。

    原始事实与去重后的存活接口分别用 N+1 探测截断。即使已读事实都指向
    同一个接口，原始查询截断后也不能排除未读历史中另有合法接口。
    """
    if any(_positive_int(value) is None for value in (
        conversation_id, user_id, project_id,
    )):
        return _empty()

    # 路由在落用户消息后开始新的读快照，但 ORM 仍可能缓存上一个事务的身份。
    # 规划不持行锁；这里显式按本次读快照复核，执行授权仍走原路径。
    project = await session.get(Project, project_id, populate_existing=True)
    user = await session.get(User, user_id, populate_existing=True)
    if project is None or user is None or not await can_write_project(
        session, project, user,
    ):
        return _empty()

    scan_limit = MAX_FOLLOWUP_SCAN_ROWS
    rows = (await session.execute(
        select(
            AIWorkflowTask.status, AIWorkflowStep.status,
            AIWorkflowStep.tool_name, AIWorkflowStep.output_json,
        )
        .join(AIWorkflowTask, AIWorkflowTask.id == AIWorkflowStep.task_id)
        .where(
            AIWorkflowTask.user_id == user_id,
            AIWorkflowTask.conversation_id == conversation_id,
            AIWorkflowTask.project_id == project_id,
            AIWorkflowTask.status == "completed",
            AIWorkflowStep.status == "completed",
            AIWorkflowStep.tool_name == "api.create",
        )
        .order_by(AIWorkflowStep.id.desc())
        .limit(scan_limit + 1)
    )).all()

    if len(rows) > scan_limit:
        return _empty(truncated=True)

    output_ids: set[int] = set()
    for task_status, step_status, tool_name, output in rows:
        # MySQL 默认排序规则可能把大小写不同的脏记录判为相等。
        if (task_status, step_status, tool_name) != ("completed", "completed", "api.create"):
            continue
        if not isinstance(output, dict):
            continue
        api_id = _positive_int(output.get("id"))
        output_project_id = _positive_int(output.get("project_id"))
        if api_id is None or output_project_id != project_id:
            continue
        output_ids.add(api_id)
    if not output_ids:
        return _empty()

    current_apis = (await session.execute(
        select(Api.id, Api.project_id, Api.method, Api.path, Api.name)
        .where(Api.id.in_(output_ids), Api.project_id == project_id)
        .order_by(Api.id.asc())
        .limit(MAX_FOLLOWUP_CANDIDATES + 1)
    )).all()
    if len(current_apis) > MAX_FOLLOWUP_CANDIDATES:
        return _empty(truncated=True)
    if len(current_apis) > 1:
        return _empty(ambiguous=True, candidates_total=len(current_apis))
    if not current_apis:
        return _empty()

    api = current_apis[0]
    return FollowupTargets(
        target={
            "id": api.id,
            "project_id": api.project_id,
            "method": api.method,
            "path": api.path,
            "name": api.name,
        },
        truncated=False,
        ambiguous=False,
        candidates_total=1,
    )
