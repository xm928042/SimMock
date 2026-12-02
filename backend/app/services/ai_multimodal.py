"""多模态消息构造。

三件事：

1. ``build_content_part(data, mime, api_format)``：把图片字节构造成三种
   上游协议各自的 content part。**只为三种格式各写一次**，调用方
   （``ai_assist._call_llm``）在请求构建处统一调用，禁止各协议分支各拼一遍。
2. ``select_history_images(rows, current_ids, limit)``：纯函数，按时间倒序给
   历史消息分配图片预算（当前消息优先）。V1 runner 与 V2 planner 共用。
3. 读取图片字节的异步辅助函数：``open_object`` 是 async generator，首块
   可能延迟抛错，所以这里先预读首块；读失败/过期/不存在统一记入
   ``unavailable``，由纯函数决定如何向模型注明。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_image import AIImage
from app.models.storage_object import StorageObject
from app.services.storage import open_object

# 历史图片被挤掉 / 已过期时追加到消息文本尾部的注记（brief 逐字要求）
NOTE_DROPPED = "[更早的图片未附上]"
NOTE_EXPIRED = "[图片已过期]"
NOTE_NO_VISION = "[当前模型不支持图片，历史图片未附上]"


def _normalize_format(api_format: str | None) -> str:
    fmt = str(api_format or "").strip().lower()
    if fmt in ("openai_chat", "anthropic", "openai_responses"):
        return fmt
    return "openai_chat"


def build_content_part(data: bytes, mime: str, api_format: str) -> dict:
    """构造一张图片的 content part（三协议形状由测试逐字钉死）。"""
    b64 = base64.b64encode(bytes(data)).decode("ascii")
    mime = str(mime or "image/webp")
    fmt = _normalize_format(api_format)
    if fmt == "anthropic":
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": b64},
        }
    if fmt == "openai_responses":
        return {"type": "input_image", "image_url": f"data:{mime};base64,{b64}"}
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{b64}"},
    }


def build_text_part(text: str, api_format: str) -> dict:
    """与 ``build_content_part`` 配套的文本 part（列表内容必须显式带文本）。"""
    kind = "input_text" if _normalize_format(api_format) == "openai_responses" else "text"
    return {"type": kind, "text": text}


def _append_note(content: str, note: str) -> str:
    return f"{content}\n{note}" if content else note


def select_history_images(
    rows: Sequence[dict[str, Any]],
    current_ids: Sequence[int],
    limit: int,
    *,
    unavailable_ids: set[int] | frozenset[int] = frozenset(),
) -> list[dict[str, Any]]:
    """给历史行分配图片预算；**纯函数**，V1 runner 与 V2 planner 共用。

    - ``rows``：按时间正序的历史（旧→新），每项至少含 role/content；
      带图行额外含 ``image_ids``（来自 ``meta.image_ids``）。
    - ``current_ids``：当前消息要附的图片，优先占用预算。
    - ``limit``：本次请求图片总上限（``ai_image_per_request_max``）。
    - ``unavailable_ids``：已过期 / 字节缺失的图片 id（调用方查库得到）。

    返回新列表（不修改入参）。带图行的 ``image_ids`` 换成实际附上的子集，
    并在文本尾追加 ``[图片已过期]`` / ``[更早的图片未附上]``。**只有文本的
    行原样复制**，行为逐字不变。
    """
    total = max(0, int(limit))
    remaining = max(0, total - len({int(i) for i in current_ids}))
    out: list[dict[str, Any]] = []
    # 按时间倒序分配：越新的历史越优先拿到名额
    for row in reversed(list(rows)):
        item = dict(row)
        ids = [
            int(i) for i in (row.get("image_ids") or [])
            if isinstance(i, int) and not isinstance(i, bool)
        ]
        if not ids:
            out.append(item)
            continue

        unavailable = set(unavailable_ids)
        unavailable.update(
            int(i) for i in (row.get("unavailable_ids") or [])
            if isinstance(i, int) and not isinstance(i, bool)
        )
        expired = [i for i in ids if i in unavailable]
        live = [i for i in ids if i not in unavailable]
        selected = live[:remaining]
        remaining -= len(selected)
        dropped = len(live) - len(selected)

        item["image_ids"] = selected
        item["expired_count"] = len(expired)
        item["dropped_count"] = dropped
        if expired:
            item["content"] = _append_note(item.get("content") or "", NOTE_EXPIRED)
        if dropped:
            item["content"] = _append_note(
                item.get("content") or "", NOTE_DROPPED
            )
        out.append(item)
    out.reverse()
    return out


def annotate_history_without_vision(
    rows: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """模型不支持视觉：跳过全部历史图片，只在原带图消息尾注明。"""
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if item.get("image_ids"):
            item["content"] = _append_note(
                item.get("content") or "", NOTE_NO_VISION
            )
        item.pop("image_parts", None)
        out.append(item)
    return out


def _is_expired(expires_at: datetime | None, now: datetime) -> bool:
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:  # 约定 naive 即 UTC（UTCDateTime 读回是 aware）
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= now


async def _read_all(session: AsyncSession, obj: StorageObject) -> bytes:
    """读取对象全部字节；首块预读，避免错误延迟到流消费阶段。"""
    agen = open_object(session, obj)
    try:
        first = await agen.__anext__()
    except StopAsyncIteration:
        return b""
    chunks = [first]
    try:
        async for chunk in agen:
            chunks.append(chunk)
    finally:
        await agen.aclose()
    return b"".join(chunks)


async def load_image_payloads(
    session: AsyncSession,
    image_ids: Sequence[int],
    *,
    conversation_id: int | None = None,
    message_id: int | None = None,
    user_id: int | None = None,
) -> tuple[dict[int, dict[str, Any]], set[int]]:
    """按 id 读图片字节。

    返回 ``(payloads, unavailable)``：payloads[id] = ``{"mime", "data"}``；
    unavailable 含不存在、不属于该会话/用户、已过期、字节读失败的 id。
    历史回填只读文件，**不写任何日志**（尤其不打字节或 base64）。
    """
    ids = sorted({int(i) for i in image_ids})
    if not ids:
        return {}, set()

    stmt = (
        select(AIImage, StorageObject)
        .join(StorageObject, StorageObject.id == AIImage.object_id)
        .where(AIImage.id.in_(ids))
    )
    if conversation_id is not None:
        stmt = stmt.where(AIImage.conversation_id == conversation_id)
    if message_id is not None:
        stmt = stmt.where(AIImage.message_id == message_id)
    if user_id is not None:
        stmt = stmt.where(AIImage.user_id == user_id)
    rows = (await session.execute(stmt)).all()

    now = datetime.now(timezone.utc)
    payloads: dict[int, dict[str, Any]] = {}
    unavailable: set[int] = set(ids)
    for img, obj in rows:
        unavailable.discard(img.id)
        if _is_expired(img.expires_at, now):
            unavailable.add(img.id)
            continue
        try:
            raw = await _read_all(session, obj)
        except Exception:  # noqa: BLE001 - 存储后端异常一律降级为「该图不可用」
            # S3/HTTP 客户端可能抛 httpx.HTTPError / StorageConfigError /
            # ClientError 等本模块不依赖的异常类型；异常文本含对象键甚至
            # 凭据，绝不进日志。一张坏图只影响自己，其它历史图照常附上。
            unavailable.add(img.id)
            continue
        payloads[img.id] = {"mime": obj.mime or "image/webp", "data": raw}
    return payloads, unavailable


async def prepare_history_images(
    session: AsyncSession,
    *,
    history: Sequence[dict[str, Any]],
    current_ids: Sequence[int],
    conversation_id: int,
    limit: int,
) -> list[dict[str, Any]]:
    """读字节 + 选配历史图片，给选中的行挂 ``image_parts``。"""
    ids: list[int] = []
    for row in history:
        ids.extend(int(i) for i in (row.get("image_ids") or [])
                   if isinstance(i, int) and not isinstance(i, bool))
    payloads, unavailable = await load_image_payloads(
        session, ids, conversation_id=conversation_id,
    )
    planned = select_history_images(
        history, current_ids=current_ids, limit=limit,
        unavailable_ids=unavailable,
    )
    for row in planned:
        parts = [payloads[i] for i in (row.get("image_ids") or [])
                 if i in payloads]
        if parts:
            row["image_parts"] = parts
    return planned


async def prepare_current_images(
    session: AsyncSession,
    *,
    image_ids: Sequence[int],
    conversation_id: int | None,
    message_id: int | None = None,
    user_id: int | None = None,
    limit: int,
) -> list[dict[str, Any]]:
    """当前消息附图：按 id 升序取前 ``limit`` 张（当前消息优先）。

    ``message_id`` 存在时（V2 已绑定）按本条消息精确过滤，避免把同一会话里
    其它未绑定/归属相同用户的图片夹带进本次请求；V1 仍按 conversation+user。
    """
    ids = sorted({int(i) for i in image_ids})[:max(0, int(limit))]
    if not ids:
        return []
    payloads, _unavailable = await load_image_payloads(
        session, ids, conversation_id=conversation_id,
        message_id=message_id, user_id=user_id,
    )
    return [payloads[i] for i in ids if i in payloads]
