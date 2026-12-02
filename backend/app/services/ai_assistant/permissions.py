"""用户级 AI 操作权限：唯一 DB loader、纯判定与 403 helper。

本模块只保存一份 DB 读取实现；强制点必须 ``await ensure_permission_or_403``，
或直接传入已加载的 ``UserAIPermissions`` 给纯判定函数。
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.user_ai_permissions import UserAIPermission

logger = logging.getLogger("app.ai.permissions")

PermissionAction = Literal["create", "update", "delete", "datasource_query"]
PERMISSION_ACTIONS: tuple[PermissionAction, ...] = (
    "create", "update", "delete", "datasource_query",
)
class _ActionLabels(dict[PermissionAction, str]):
    def __missing__(self, _key: str) -> str:
        return "未知操作"


ACTION_LABELS: dict[PermissionAction, str] = _ActionLabels({
    "create": "新增数据",
    "update": "修改数据",
    "delete": "删除数据",
    "datasource_query": "数据源查询",
})
class _ActionLabelsEN(dict[PermissionAction, str]):
    def __missing__(self, _key: str) -> str:
        return "Unknown action"


# 英文回答里的动作名。与中文表分开，避免「新增数据」混进英文句子；
# 两表键集合由 action_allowed 的同一 PERMISSION_ACTIONS 顺序消费。
ACTION_LABELS_EN: dict[PermissionAction, str] = _ActionLabelsEN({
    # 与操作权限面板英文文案逐字一致（frontend/src/locales/en/aiAssistant.ts
    # permissionAction*），用户按 footer 里的名字能在面板找到同一开关。
    "create": "Create data",
    "update": "Update data",
    "delete": "Delete data",
    "datasource_query": "Data source query",
})
# 「去哪开启操作权限」的唯一文案。入口是 AI 助手面板头部倒数第二个按钮：
# 两根横杆 + 两个圆点（frontend/src/components/icons/paths.ts 的 settings），
# 可访问名「操作权限」。用户实测纠正：它不是齿轮。
# footer / prompt / planner / 能力总览四处必须共用，禁止手写第二份。
PERMISSION_SETTINGS_HINT_ZH = "AI 助手面板右上角的「操作权限」（滑杆图标）"
PERMISSION_SETTINGS_HINT_EN = (
    'the "Operation permissions" button (sliders icon) '
    "at the top right of the AI assistant panel"
)
_ACTION_VERBS_ZH: dict[PermissionAction, str] = {
    "create": "创建",
    "update": "修改",
    "delete": "删除",
    "datasource_query": "查询",
}
_ACTION_VERBS_EN: dict[PermissionAction, str] = {
    "create": "create",
    "update": "update",
    "delete": "delete",
    "datasource_query": "query",
}
_MANUAL_STEPS_ZH: dict[PermissionAction, str] = {
    "create": (
        "新增数据可以这样手动操作：\n"
        "1. 新建项目：在项目列表页点「新建项目」。\n"
        "2. 新建接口 / 目录：进入项目工作台，点顶栏「新建接口」/「新建目录」。\n"
        "3. 新增数据银行操作 / 变量：工作台「更多 → 数据银行」。\n"
        "4. 上传资源：进入项目的「资源库」。"
    ),
    "update": (
        "修改数据可以这样手动操作：\n"
        "1. 项目：在项目设置里修改后保存。\n"
        "2. 接口 / 示例：打开接口详情，修改后点保存。\n"
        "3. 数据银行操作 / 变量：在数据银行列表里编辑后保存。\n"
        "4. 资源库素材：在资源库中编辑后保存。"
    ),
    "delete": (
        "删除数据可以这样手动操作：\n"
        "1. 项目 / 接口：在对应列表或详情里点删除并确认。\n"
        "2. 示例 / 数据银行操作 / 变量：在对应列表里删除并确认。\n"
        "3. 资源库素材：在资源库中删除并确认。"
    ),
    "datasource_query": (
        "数据源查询可以这样手动操作：\n"
        "1. 打开项目工作台的「更多 → 数据银行」。\n"
        "2. 新建或打开一个数据库操作，选择数据源与表。\n"
        "3. 填写 SQL 后点「试运行」查看结果。"
    ),
}
_MANUAL_STEPS_EN: dict[PermissionAction, str] = {
    "create": (
        "You can create data manually like this:\n"
        '1. New project: on the Projects page, click "New Project".\n'
        '2. New API / directory: open the project workbench and click "New API" / "New directory" in the top bar.\n'
        '3. New data bank operation / variable: workbench "More → Data Bank".\n'
        '4. Upload an asset: open the project\'s "Assets".'
    ),
    "update": (
        "You can update data manually like this:\n"
        "1. Project: edit it in Project settings, then save.\n"
        "2. API / example: open the API detail, edit it, then save.\n"
        "3. Data bank operation / variable: edit it in the Data Bank list, then save.\n"
        "4. Asset: edit it in Assets, then save."
    ),
    "delete": (
        "You can delete data manually like this:\n"
        "1. Project / API: click delete in the corresponding list or detail page and confirm.\n"
        "2. Example / data bank operation / variable: click delete in the corresponding list and confirm.\n"
        "3. Asset: delete it in Assets and confirm."
    ),
    "datasource_query": (
        "You can query data sources manually like this:\n"
        '1. Open the project workbench\'s "More → Data Bank".\n'
        "2. Create or open a database operation and choose the data source and table.\n"
        '3. Enter the SQL and click "Test run" to see the result.'
    ),
}


def permission_denied_message(
    actions: Iterable[PermissionAction], *, locale: str,
) -> str:
    """固定人工步骤 + 权限话术；不调模型、不检索手册（唯一真源）。"""
    requested = {
        action for action in actions
        if isinstance(action, str) and action in PERMISSION_ACTIONS
    }
    ordered = [action for action in PERMISSION_ACTIONS if action in requested]
    if not ordered:
        return ""
    english = (locale or "").lower().startswith("en")
    steps = _MANUAL_STEPS_EN if english else _MANUAL_STEPS_ZH
    verbs = _ACTION_VERBS_EN if english else _ACTION_VERBS_ZH
    labels = ACTION_LABELS_EN if english else ACTION_LABELS
    blocks = []
    for action in ordered:
        verb = verbs[action]
        label = labels[action]
        if english:
            footer = (
                f'I can\'t {verb} it for you directly: the "{label}" permission is off.\n'
                f'If you want me to {verb} it for you, open '
                f"{PERMISSION_SETTINGS_HINT_EN} and enable \"{label}\"."
            )
        else:
            footer = (
                f"我无法直接给你{verb}：当前未开启「{label}」权限。\n"
                f"若需要我帮你{verb}，请打开 {PERMISSION_SETTINGS_HINT_ZH}"
                f"，开启「{label}」。"
            )
        blocks.append(steps[action] + "\n\n" + footer)
    return "\n\n".join(blocks)


# V2 步骤卡 / 前端「去开启」按这个稳定错误码识别权限拒绝（不是 AppError 的
# HTTP error 字段：AppError 仍固定 ErrorCode.FORBIDDEN）。
PERMISSION_DENIED_ERROR_CODE = "ai_permission_denied"

# C 系列意图 → 权限动作的唯一真值表。只读意图显式映射 None，未知 capability
# 同样返回 None；路由/runner 不得再复制 if capability == ... 的第二份判断。
_CAPABILITY_ACTIONS: dict[str, PermissionAction | None] = {
    "capability_overview": None,
    "refuse": None,
    "create_project": "create",
    "generate_template": "update",
    "generate_pre_steps": "update",
    "delete_targets": "delete",
    "generate_sql": "datasource_query",
    "manual_answer": None,
    "navigate": None,
    "query_projects": None,
    "query_apis": None,
    # 平台调用日志是只读排障数据，不需要任何写/数据源权限；可见性由
    # log_visibility 按项目成员身份单独收口。
    "query_call_logs": None,
}

# 经典 /actions/grant 的 payload.action 白名单。delete 可映射，但落库仍由
# authorize_grant 的 D8 规则拒收（每次删除必须单独确认）。
_GRANT_ACTIONS: dict[str, PermissionAction] = {
    "create": "create",
    "update": "update",
    "delete": "delete",
}
_FLAG_BY_ACTION: dict[PermissionAction, str] = {
    "create": "allow_create",
    "update": "allow_update",
    "delete": "allow_delete",
    "datasource_query": "allow_datasource_query",
}
_FLAG_KEYS = tuple(_FLAG_BY_ACTION.values())


@dataclass(frozen=True)
class UserAIPermissions:
    """不可变权限快照；默认全关，所有调用方显式消费同一份值。"""

    allow_create: bool
    allow_update: bool
    allow_delete: bool
    allow_datasource_query: bool

    def as_dict(self) -> dict[str, bool]:
        return {
            "allow_create": self.allow_create,
            "allow_update": self.allow_update,
            "allow_delete": self.allow_delete,
            "allow_datasource_query": self.allow_datasource_query,
        }


_CLOSED = UserAIPermissions(False, False, False, False)


def _row_to_permissions(row: object | None) -> UserAIPermissions:
    """严格 bool 类型：脏值按整行全关处理，避免真值对象误开权限。"""
    if row is None:
        return _CLOSED
    values = []
    for key in _FLAG_KEYS:
        value = getattr(row, key, None)
        if not isinstance(value, bool):
            return _CLOSED
        values.append(value)
    return UserAIPermissions(*values)


async def load_permissions(
    session: AsyncSession, user_id: int,
) -> UserAIPermissions:
    """唯一 DB 读取器：缺行、查询异常、字段非 bool 均 fail closed。"""
    try:
        result = await session.execute(
            select(UserAIPermission).where(UserAIPermission.user_id == user_id)
        )
        return _row_to_permissions(result.scalar_one_or_none())
    except Exception:  # noqa: BLE001 — 权限读取异常必须关，不把 500 变成放行
        logger.warning("AI permission load failed; defaulting to all closed")
        return _CLOSED


# 兼容旧调用；禁止再写第二份查询实现。
get_permissions = load_permissions


async def set_permissions(
    session: AsyncSession, user_id: int, **flags: bool,
) -> UserAIPermissions:
    """整体覆盖四项（原子 upsert）；任何非法键/值先拒，不留下半行。

    MySQL 走 ``INSERT ... ON DUPLICATE KEY UPDATE``，SQLite 走 ``ON CONFLICT``：
    并发首写时后到者直接更新同一行，不再走 ``merge`` 的 SELECT→INSERT 两步，
    因此正常路径不会撞 1062 / IntegrityError（对齐 upstream_snapshots 先例）。
    """
    if set(flags) != set(_FLAG_KEYS) or any(
        not isinstance(value, bool) for value in flags.values()
    ):
        raise ValueError("set_permissions requires exactly four boolean flags")
    values = UserAIPermissions(*(flags[key] for key in _FLAG_KEYS))
    now = datetime.now(timezone.utc)
    payload = {"user_id": user_id, **values.as_dict(), "updated_at": now}
    updates = {**values.as_dict(), "updated_at": now}
    dialect = session.bind.dialect.name if session.bind is not None else "mysql"
    try:
        if dialect == "mysql":
            stmt = mysql_insert(UserAIPermission).values(**payload)
            stmt = stmt.on_duplicate_key_update(**updates)
        elif dialect == "sqlite":
            stmt = sqlite_insert(UserAIPermission).values(**payload)
            stmt = stmt.on_conflict_do_update(
                index_elements=[UserAIPermission.user_id],
                set_=updates,
            )
        else:  # pragma: no cover —— 应用自身存储只支持 MySQL
            raise RuntimeError(f"unsupported dialect for permission upsert: {dialect}")
        await session.execute(stmt)
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return values


def action_for_capability(capability: str) -> PermissionAction | None:
    """C 系列唯一真值表；不按用户文本或 apply mode 猜。"""
    if not isinstance(capability, str):
        return None
    return _CAPABILITY_ACTIONS.get(capability)


def action_for_grant(action: str) -> PermissionAction | None:
    """经典 grant 的 payload.action 白名单；V2 步骤不消费本函数。"""
    if not isinstance(action, str):
        return None
    return _GRANT_ACTIONS.get(action)


def missing_actions(
    perms: UserAIPermissions | None,
    actions: Iterable[PermissionAction],
) -> list[PermissionAction]:
    """按 PERMISSION_ACTIONS 固定顺序返回缺失动作并去重；None 等价全关。"""
    snapshot = perms if isinstance(perms, UserAIPermissions) else _CLOSED
    requested = set(actions)
    return [
        action for action in PERMISSION_ACTIONS
        if action in requested and not action_allowed(snapshot, action)
    ]


def action_allowed(perms: UserAIPermissions, action: PermissionAction) -> bool:
    """纯映射；未知 action 按 fail closed 处理。"""
    key = _FLAG_BY_ACTION.get(action)
    return getattr(perms, key, False) is True if key is not None else False


def permission_denied_error(action: PermissionAction) -> AppError:
    """`permissionDenied` 的唯一构造点：中文文案 + 双语插值参数。

    中文 `message` 与迁移前逐字一致（`knowledge_for_error` 按文案关键词做
    强制注入）；`params.p1` / `params.p1_en` 供前端按当前 locale 的模板取用
    （zh 用 `{p1}`，en 用 `{p1_en}`）。动作名只有这一份真源：四个抛出点
    （本模块 / V2 planner / V2 replan / 路由 helper）都必须走这里，禁止再
    手写第二份 `params={"p1": ...}`。
    """
    label_zh = ACTION_LABELS[action]
    label_en = ACTION_LABELS_EN[action]
    return AppError(
        ErrorCode.FORBIDDEN,
        f"当前未开启 AI「{label_zh}」权限，请到 AI 助手设置中开启",
        key="errors.aiAssistant.permissionDenied",
        params={"p1": str(label_zh), "p1_en": str(label_en)},
    )


def ensure_action_allowed(perms: UserAIPermissions, action: PermissionAction) -> None:
    """只接受已加载快照，不查库；静态 key 与双语参数供前端渲染。"""
    if action_allowed(perms, action):
        return
    raise permission_denied_error(action)


async def ensure_permission_or_403(
    session: AsyncSession, user_id: int, action: PermissionAction,
) -> UserAIPermissions:
    """路由 helper：只调用唯一 loader 一次，再把快照交给纯判定。"""
    perms = await load_permissions(session, user_id)
    ensure_action_allowed(perms, action)
    return perms
