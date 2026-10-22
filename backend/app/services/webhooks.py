"""项目 Webhook 发送（WP10）：HMAC-SHA256 签名、5s 超时、不跟随重定向。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Any

import httpx
from sqlalchemy import select

from app.db import SessionLocal
from app.models.webhook import Webhook
from app.services.secret_box import decrypt_secret
from app.template.functions.http_fns import _safe_url

logger = logging.getLogger(__name__)
_TASKS: set[asyncio.Task] = set()

EVENTS = (
    "example.created",
    "example.updated",
    "example.deleted",
    "example.rollback",
)


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


async def _send(row: Webhook, event: str, payload: dict[str, Any]) -> None:
    if not validate_url(row.url):
        logger.warning("webhook %s URL 非法或解析到私网，跳过发送", row.id)
        return
    body = json.dumps(
        {"event": event, "project_id": row.project_id, "data": payload},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Mock-Event": event,
        "User-Agent": "SimMock-Webhook/1.0",
    }
    if row.secret_enc:
        try:
            secret = decrypt_secret(row.secret_enc)
        except Exception:
            logger.warning("webhook %s secret 解密失败，跳过签名", row.id)
        else:
            headers["X-Mock-Signature"] = sign(secret, body)
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            resp = await client.post(row.url, content=body, headers=headers)
        if resp.status_code >= 300:
            logger.warning("webhook %s 返回 %s", row.id, resp.status_code)
    except Exception as exc:  # 网络失败不影响业务
        logger.warning("webhook %s 发送失败: %s", row.id, exc)


async def shutdown(timeout: float = 3.0) -> None:
    """进程退出前排空在途发送，避免 'Task was destroyed but it is pending'。"""
    pending = [t for t in _TASKS if not t.done()]
    if not pending:
        return
    try:
        await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout)
    except asyncio.TimeoutError:
        logger.warning("Webhook 退出排空超时（%ss），仍有 %d 个任务未完成", timeout, len(pending))


async def emit_event(project_id: int, event: str, payload: dict[str, Any]) -> None:
    """查询并异步发送；调用方 await 只承担一次查询，不等待网络。"""
    if event not in EVENTS:
        return
    try:
        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(Webhook).where(
                        Webhook.project_id == project_id,
                        Webhook.is_enabled.is_(True),
                    )
                )
            ).scalars().all()
    except Exception as exc:
        logger.warning("webhook 查询失败（不影响业务）: %s", exc)
        return
    for row in rows:
        if event in (row.events or []):
            task = asyncio.create_task(_send(row, event, payload))
            _TASKS.add(task)
            task.add_done_callback(_TASKS.discard)


def validate_url(url: str) -> bool:
    return bool(url) and _safe_url(url)
