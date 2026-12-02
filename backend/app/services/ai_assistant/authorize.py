"""AI 代办授权与 action 契约。

所有写工具执行前统一走这里校验：

1. ``action_whitelist`` / ``filter_payload``：action 类型封闭、载荷白名单。
2. ``check_grant``：user × conversation × project × capability × action
   全等匹配，任一不符 → False（跨会话/跨项目/跨用户都进不来）。
3. ``authorize_grant``：落授权记录，重复授权幂等；delete 拒收（D8 每次现问）。

RBAC 是另一道门（视图层 require_member 等），这里只管 AI 代办授权
两道门任一不过都到不了业务函数（spec D9）。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_capability_grant import AICapabilityGrant

# action 类型封闭枚举：一个不多一个不少。
# undone/error 不是用户输入能产生的类型，但同在状态机里，一并钉住。
_ACTION_TYPES = frozenset(
    {"grant", "proposal", "confirm_request", "applied", "undone", "error"}
)

# capability 白名单：C4-C8 一能力一名，契约面按它路由。
CAPABILITIES = frozenset(
    {
        "response_template",  # C4
        "pre_steps",          # C5
        "variables",          # 数据银行变量（global / interface）
        "assets",             # 资源库（URL 导入 / 改名 / 删除）
        "sql",                # C8
        "project",            # C6（账户级，project_id=NULL）
        "delete",             # C7（授权不落库，但 action 行的 capability 用它）
    }
)


def action_whitelist() -> frozenset[str]:
    return _ACTION_TYPES


def filter_payload(payload: dict, allowed: set[str]) -> dict:
    """载荷只收白名单字段：未知键一律丢弃。

        白名单是「进库/进的唯一通道」——多传的字段（变量值、密码、连接串）
        静默消失比报错更安全：报错文案本身可能被当成回显通道。白名单外的键
        不会进 payload、不会进摘要、也就不会进。
    """
    return {k: v for k, v in (payload or {}).items() if k in allowed}


async def check_grant(
    session: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    project_id: int | None,
    capability: str,
    action: str,
) -> bool:
    """授权校验：五元组全等匹配（NULL 与 NULL 相等、NULL 与具体值不等）。"""
    stmt = select(AICapabilityGrant.id).where(
        AICapabilityGrant.user_id == user_id,
        AICapabilityGrant.conversation_id == conversation_id,
        AICapabilityGrant.capability == capability,
        AICapabilityGrant.action == action,
    )
    if project_id is None:
        stmt = stmt.where(AICapabilityGrant.project_id.is_(None))
    else:
        stmt = stmt.where(AICapabilityGrant.project_id == project_id)
    row = (await session.execute(stmt.limit(1))).first()
    return row is not None


async def authorize_grant(
    session: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    project_id: int | None,
    capability: str,
    action: str,
) -> AICapabilityGrant:
    """落一条授权记录；重复授权同一五元组幂等；delete 拒收（D8）。"""
    if capability not in CAPABILITIES:
        raise ValueError(f"unknown capability: {capability}")
    if action not in ("create", "update"):
        raise ValueError(f"only create/update grants are recorded, got: {action}")
    # delete 不落库（D8）：删除走确认票据每次现问，落一条"永久 delete 授权"
    # 会把「每次都要问」变成「问一次管到底」——正好是最危险的授权降级。
    if capability == "delete":
        raise ValueError("delete 不落授权：每次删除都要单独确认")
    stmt = select(AICapabilityGrant).where(
        AICapabilityGrant.user_id == user_id,
        AICapabilityGrant.conversation_id == conversation_id,
        AICapabilityGrant.capability == capability,
        AICapabilityGrant.action == action,
    )
    if project_id is None:
        stmt = stmt.where(AICapabilityGrant.project_id.is_(None))
    else:
        stmt = stmt.where(AICapabilityGrant.project_id == project_id)
    existing = (await session.execute(stmt.limit(1))).scalars().first()
    if existing is not None:
        return existing
    grant = AICapabilityGrant(
        user_id=user_id,
        conversation_id=conversation_id,
        project_id=project_id,
        capability=capability,
        action=action,
    )
    session.add(grant)
    await session.flush()
    return grant
