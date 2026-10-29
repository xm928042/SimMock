"""C4-C8 写操作的统一执行层（spec §7/§9.3，P2/P3 Task 3 起逐步长全）。

C4 的三段流程：
- ``build_template_payload`` / ``c4_payload_digest``：白名单载荷 + 摘要。
  确认票据绑定的是**摘要**——确认之后载荷变一位就是另一张票。
- ``confirm_and_apply_template``：两道门（AI 代办授权 + 确认票据）→
  目标校验（存在性/归属/项目一致）→ 写入 → AIAction.applied 行
  （before/after 快照，撤销与审计的对账材料）。
- ``undo_template_apply``：一次性撤销恢复 before；模板在 apply 之后
  被人改过（内容 != snapshot_after）→ 拒绝，不覆盖人的改动。

D15 五道约束里这里落的是：ID 绑定（载荷带 example_id+project_id，
名称不参与定位）、执行前回查（_load_target 校验归属）、载荷摘要绑定
（TOCTOU → 拒执行）。全有或全无由单事务保证。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_action import AIAction
from app.models.example import ApiExample
from app.services.ai_assistant.authorize import check_grant, filter_payload
from app.services.confirm_token import verify as verify_token

# C4 载荷白名单：ExampleUpdate 中 AI 可写的字段子集。
# C4 只改响应体（模板生成的主产物）；其余字段留给 C5（pre_steps）扩展，
# 每加一个字段都是一次显式的白名单变更，不是顺手放开。
_C4_PAYLOAD_FIELDS = frozenset({"example_id", "project_id", "response_body"})


def build_template_payload(
    *,
    example_id: int,
    project_id: int,
    response_body: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 C4 载荷：白名单外字段一律丢弃（不进库、不进摘要、不进审计）。"""
    base: dict[str, Any] = {
        "example_id": example_id,
        "project_id": project_id,
        "response_body": response_body,
    }
    # 主参优先于 extra：extra 是调用方的扩展口子，不能反向覆盖核心字段
    # （实测缺陷：extra 传 {"response_body": "dup"} 会把真模板盖成 "dup"）。
    return filter_payload({**(extra or {}), **base}, set(_C4_PAYLOAD_FIELDS))


def c4_payload_digest(payload: dict[str, Any]) -> str:
    """载荷摘要：sort_keys 序列化后 sha256 前 32 位（与 sql_digest 同形）。

    sort_keys 是承重的：``{"a":1,"b":2}`` 与 ``{"b":2,"a":1}`` 语义相同，
    键序不同就换摘要会让票据在无意义的地方失效。
    """
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _token_context(payload: dict[str, Any]) -> dict[str, Any]:
    """票据上下文摘要的输入：目标 id + 项目 id（与载荷同源，不另造真相）。"""
    return {
        "example_id": payload.get("example_id"),
        "project_id": payload.get("project_id"),
    }


async def _load_target(
    session: AsyncSession, example_id: int, project_id: int,
) -> tuple[ApiExample | None, str | None]:
    """执行前回查（D15 第 3 道）：存在性 + 归属。

    名称不参与定位（D15 第 1 道）——名称只用于展示；模板挂在别的项目下
    就是另一个对象，无论叫什么名字。
    """
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.id == example_id).limit(1)
    )).scalars().first()
    if ex is None:
        return None, "目标模板不存在，可能已被删除，请重新生成"
    from app.models.api import Api

    api = (await session.execute(
        select(Api).where(Api.id == ex.api_id).limit(1)
    )).scalars().first()
    if api is None or api.project_id != project_id:
        return None, "目标模板不属于当前项目，已拒绝执行"
    return ex, None


async def confirm_and_apply_template(
    session: AsyncSession,
    *,
    user,  # User ORM
    conversation_id: int,
    project_id: int,
    payload: dict[str, Any],
    token: str | None,
) -> tuple[bool, str | None, int | None]:
    """C4 接受执行：授权 → 票据 → 回查 → 写入 → applied 行。

    返回 ``(ok, err, action_id)``。任何一步不过都**零写入**并返回中文短语；
    action_id 只在成功时非空（applied 行供撤销按钮与审计对账）。

    票据校验在**所有检查之后、写入之前**：verify 是一次性消费（写库），
    先把可以无副作用判定的都判完，别让格式错误的票据在消费表里留垃圾行
    （与 confirm_token.verify 自身的次序原则一致）。
    """
    # 门 1：AI 代办授权（本会话 × 本项目 × capability × update）
    if not await check_grant(
        session, user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, capability="response_template", action="update",
    ):
        return False, "本会话未获得响应模板修改授权，请先授权", None

    # 目标回查：存在性 + 归属（在消费票据之前，404 类失败不烧票据）
    example_id = payload.get("example_id")
    if not isinstance(example_id, int):
        return False, "载荷缺少目标模板 ID", None
    ex, why = await _load_target(session, example_id, project_id)
    if ex is None:
        return False, why or "目标不可用", None

    # 门 2：确认票据（载荷摘要 + 上下文摘要）
    ok, why = await verify_token(
        session, token, c4_payload_digest(payload),
        None, _token_context(payload), True,
    )
    if not ok:
        return False, why, None

    # 写入（与 PUT /examples/{id} 同语义：只改 response_body；
    # AI 审计经 AIAction 行 + 调用方的 audit_writer 承担）
    before = {"response_body": ex.response_body}
    after = {"response_body": payload["response_body"]}
    ex.response_body = payload["response_body"]
    action = AIAction(
        user_id=user.id,
        conversation_id=conversation_id,
        project_id=project_id,
        capability="response_template",
        action_type="applied",
        status="applied",
        target_type="example",
        target_id=ex.id,
        payload_digest=c4_payload_digest(payload),
        payload=filter_payload(payload, set(_C4_PAYLOAD_FIELDS)),
        snapshot_before=before,
        snapshot_after=after,
    )
    session.add(action)
    await session.flush()
    return True, None, action.id


async def load_action_for_undo(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int,
    action_id: int,
) -> tuple[AIAction | None, str | None]:
    """撤销前置：action 必须存在、属于本用户本会话本项目、状态为 applied。

    归属四元组任一不符一律返回 None（不区分「不存在」与「不是你的」，
    避免给探测者回显他人动作的存在性）。
    """
    action = (await session.execute(
        select(AIAction).where(
            AIAction.id == action_id,
            AIAction.user_id == user.id,
            AIAction.conversation_id == conversation_id,
            AIAction.project_id == project_id,
        ).limit(1)
    )).scalars().first()
    if action is None:
        return None, "撤销目标不存在或不属于当前会话"
    if action.status != "applied":
        return None, "该动作已撤销或未生效，无需再次撤销"
    return action, None


async def undo_template_apply(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int,
    action_id: int,
) -> tuple[bool, str | None]:
    """一次性撤销：恢复 before；人改过（内容 != snapshot_after）拒绝。

    「人改过」的判据是**内容**不是时间戳：时间戳会被任何写操作刷新，
    而内容相等才真正意味着「没有第三只手碰过模板」。
    """
    action, why = await load_action_for_undo(
        session, user=user, conversation_id=conversation_id,
        project_id=project_id, action_id=action_id,
    )
    if action is None:
        return False, why

    example_id = action.target_id
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.id == example_id).limit(1)
    )).scalars().first()
    if ex is None:
        # 模板已被删除：无处恢复，标记 undone（动作闭环）但不能写回
        action.status = "undone"
        action.undone_at = action.undone_at or __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        )
        return False, "目标模板已被删除，无法撤销"

    after_body = (action.snapshot_after or {}).get("response_body")
    if ex.response_body != after_body:
        return False, "模板在应用后已被手动修改，撤销会覆盖你的改动；请手动处理"

    ex.response_body = (action.snapshot_before or {}).get("response_body")
    action.status = "undone"
    from datetime import datetime, timezone

    action.undone_at = datetime.now(timezone.utc)
    await session.flush()
    return True, None
