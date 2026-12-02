"""R37 P2：CR/LF 路径不能绕过 mock 路由与审计。"""

import httpx
import pytest
from sqlalchemy import select

from app.main import app
from app.models.request_log import RequestLog


@pytest.mark.asyncio
async def test_crlf_path_rejected_and_logged(session):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        for raw in (
            "/mock/nope/echo%0Aapi_key=AKIA_LEAK_9911",
            "/mock/nope/echo%0Dpwd=hunter2",
        ):
            r = await c.get(raw)
            assert r.status_code == 400, r.text
            assert r.json()["error"] == "invalid_path"
            assert r.headers["x-mock-reject"] == "invalid_path"

    rows = (await session.execute(
        select(RequestLog).where(RequestLog.matched_rule == "route_reject")
    )).scalars().all()
    assert len(rows) == 2
    assert all(r.response_status == 400 for r in rows)
    assert not any("AKIA_LEAK_9911" in (r.request_path or "") or
                   "hunter2" in (r.request_path or "") for r in rows)
