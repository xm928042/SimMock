"""项目最近活动事实（只读、有界）：让助手知道用户**手动**做过什么。

数据源是项目日志（``simmock_audit_logs``）。与 ``task_facts`` 的分工：
``task_facts``：本会话 AI **自己**执行过的任务步骤（api.create 等）；
本模块：项目维度的最近操作。``ai_step_id`` 非空的行是 AI 步骤写的，
  与 task_facts 重复；因此优先选 ``ai_step_id IS NULL`` 的人工操作，剩余
  名额再用 AI 行补齐并标注 ``[AI]``（无法区分的历史行按人工处理并保留）。

边界（安全与预算）：
只取窄列（action / resource_type / resource_name / username /
  ai_step_id / created_at），**绝不读 snapshot_before/after**——快照
  可能含 SQL、正文、密钥，且单行最大实测 15MB（见 ``routers/audit.py``）；
``resource_name`` / ``username`` 单行化、剥控制字符并 JSON 引号化，
  防提示词注入（与 task_facts 同一口径）；截断到 80/40 字符；
最多 20 行、文本最多 1500 字符，超限带尾部标记；
只在有 project_id 时构建；调用方必须先把它收敛成**用户可见**的项目 id
  （``resolve_visible_project``），否则会跨项目泄漏。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog

#: 输出行数上限。
MAX_ACTIVITY_ROWS = 20
#: 注入文本上限（与 task_facts 的 1500 同口径）。
MAX_ACTIVITY_CHARS = 1500
#: 扫描窗口：多取一段，人工操作优先占用名额（AI 步骤已有 task_facts）。
_SCAN_ROWS = MAX_ACTIVITY_ROWS * 2
_TAIL_MARKER = "…（已裁剪）"
_OMITTED_MARKER = "- …（更早的活动已省略）"
#: C0/C1 控制字符、行分隔符与零宽字符：一律替换成空格，防止伪造行结构。
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f​-‏  ]")


@dataclass(frozen=True)
class ProjectActivity:
    """结构化行 + 注入文本；``text`` 为空表示没有可展示活动。"""

    text: str
    rows: tuple[dict[str, Any], ...] = ()
    truncated: bool = False


def bounded_display(value: Any, limit: int) -> str:
    """受限展示文本：剥控制/零宽字符、压成单行、截断（不加引号）。

    结构化 JSON（如 ``project_resources.apis``）里的 name/path 走这一份；
    需要出现在自由文本行里时再由 :func:`_safe_cell` 套 JSON 引号。
    """
    if value is None:
        return ""
    text = _CONTROL_RE.sub(" ", str(value))
    return " ".join(text.split())[:limit]


def _safe_cell(value: Any, limit: int) -> str:
    """单行化 + 去控制字符 + JSON 引号（注入面与换行都收在这里）。"""
    text = bounded_display(value, limit)
    if not text and value is None:
        return ""
    return json.dumps(text, ensure_ascii=False)


def _stamp(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%m-%d %H:%M")
    text = str(value or "")
    if len(text) >= 16 and text[4] == "-" and text[10] in "T ":
        return text[5:16].replace("T", " ")
    return text[:16]


def _render_line(row: Any) -> str:
    action = str(getattr(row, "action", "") or "")
    target = str(getattr(row, "resource_type", "") or "")
    name = _safe_cell(getattr(row, "resource_name", None), 80)
    actor = _safe_cell(getattr(row, "username", None), 40)
    ai_tag = " [AI]" if getattr(row, "ai_step_id", None) is not None else ""
    line = f"- {_stamp(getattr(row, 'created_at', None))} {action} {target}".rstrip()
    if name:
        line += f" {name}"
    if actor:
        line += f" by {actor}"
    return line + ai_tag


def render_project_activity(
    rows: list[Any] | tuple[Any, ...], *, truncated: bool = False,
) -> str:
    """把已选中的行渲染成有界文本（行级 + 字符级双重上限）。"""
    lines = [_render_line(row) for row in rows]
    if truncated and lines:
        lines.append(_OMITTED_MARKER)
    text = "\n".join(lines)
    if len(text) <= MAX_ACTIVITY_CHARS:
        return text
    head = text[: MAX_ACTIVITY_CHARS - len(_TAIL_MARKER)]
    cut = head.rfind("\n")
    if cut > len(head) // 2:
        head = head[:cut]
    return head.rstrip() + _TAIL_MARKER


async def build_project_activity(
    session: AsyncSession, project_id: int | None,
) -> ProjectActivity:
    """读最近的活动并选行：人工操作优先，AI 行补位，最多 20 行。

    ``project_id`` 必须已由调用方做可见性校验；``None``/非法值直接返回空
    （没有项目上下文时不注入）。
    """
    if type(project_id) is not int or project_id <= 0:
        return ProjectActivity(text="")
    rows = (await session.execute(
        select(
            AuditLog.action,
            AuditLog.resource_type,
            AuditLog.resource_name,
            AuditLog.username,
            AuditLog.ai_step_id,
            AuditLog.created_at,
        )
        .where(AuditLog.project_id == project_id)
        .order_by(AuditLog.id.desc())
        .limit(_SCAN_ROWS + 1)
    )).all()
    more = len(rows) > _SCAN_ROWS
    rows = rows[:_SCAN_ROWS]
    manual = [row for row in rows if row.ai_step_id is None]
    automated = [row for row in rows if row.ai_step_id is not None]
    chosen = (manual + automated)[:MAX_ACTIVITY_ROWS]
    if not chosen:
        return ProjectActivity(text="")
    truncated = more or len(rows) > len(chosen)
    text = render_project_activity(chosen, truncated=truncated)
    return ProjectActivity(
        text=text,
        rows=tuple(
            {
                "action": row.action,
                "resource_type": row.resource_type,
                "resource_name": row.resource_name,
                "username": row.username,
                "ai_step_id": row.ai_step_id,
                "created_at": row.created_at,
            }
            for row in chosen
        ),
        truncated=truncated,
    )
