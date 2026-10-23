"""Prometheus 指标端点（WP5）。

fail-closed：未设置 `MOCKAPI_METRICS_TOKEN` 时端点返回 404（不裸奔）；
设置后要求 `Authorization: Bearer <token>`。指标本身不含项目/路径标签，
不会泄露业务数据。
"""

from __future__ import annotations

import asyncio
import hmac
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import text

from app.db import engine

router = APIRouter()


async def _db_up() -> bool:
    try:
        async with asyncio.timeout(2.0):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001 —— 指标端点自身不能 500
        return False


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> PlainTextResponse:
    token = (os.getenv("MOCKAPI_METRICS_TOKEN") or "").strip()
    # fail-closed：未配置 token 时不暴露指标，避免默认部署裸奔。
    if not token:
        raise HTTPException(status_code=404, detail="metrics disabled")
    auth = request.headers.get("authorization") or ""
    # compare_digest 对含非 ASCII 的 str 会抛 TypeError（→500）；统一按 bytes 比。
    if not hmac.compare_digest(
        auth.encode("utf-8", "replace"), f"Bearer {token}".encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="metrics token required")

    from app.services import metrics as metrics_svc

    db_ok = await _db_up()
    return PlainTextResponse(
        metrics_svc.render(db_ok),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
