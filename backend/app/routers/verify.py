"""契约校验：按模板断言批量调用 Mock 端点（WP9）。"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_token_or_reader
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.services.assertions import run_assertions

router = APIRouter()
_MAX_EXAMPLES = 200
_MAX_TOTAL_S = 60.0


class VerifyRequest(BaseModel):
    example_ids: list[int] | None = Field(None, max_length=_MAX_EXAMPLES)
    base_url: str | None = Field(None, max_length=500)
    timeout_s: float = Field(10.0, ge=1.0, le=30.0)


def _literal(value: Any) -> Any:
    """match_* 条件里取字面值：{"operator": "...", "value": x} -> x。"""
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


async def _one(
    client: httpx.AsyncClient,
    example: ApiExample,
    api: Api,
    project: Project,
    base_url: str,
    timeout_s: float,
) -> dict[str, Any]:
    tr = example.test_request if isinstance(example.test_request, dict) else {}
    method = str(tr.get("method") or api.method).upper()
    path = str(tr.get("path") or api.path)
    for name, cond in (example.match_path_params or {}).items():
        path = path.replace("{" + str(name) + "}", str(_literal(cond)))
    headers = {
        str(k): str(_literal(v))
        for k, v in (example.match_headers or {}).items()
        if _literal(v) is not None
    }
    query = {
        str(k): str(_literal(v))
        for k, v in (example.match_query or {}).items()
        if _literal(v) is not None
    }
    for k, v in (tr.get("headers") or {}).items():
        headers[str(k)] = str(v)
    # 校验请求不应改变有状态计数器：mock 端点看到该头会跳过 state_ops。
    headers.setdefault("X-Mock-Verify", "1")
    for k, v in (tr.get("query") or {}).items():
        query[str(k)] = str(v)
    body = tr.get("body")
    if body is None and example.match_body:
        body = example.match_body
    url = f"{base_url.rstrip('/')}/mock/{project.code}{path}"

    kwargs: dict[str, Any] = {"headers": headers, "params": query, "timeout": timeout_s}
    if body is not None:
        if isinstance(body, (dict, list)):
            kwargs["json"] = body
        else:
            kwargs["content"] = str(body)
    try:
        resp = await client.request(method, url, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return {
            "example_id": example.id,
            "api_id": api.id,
            "name": example.name,
            "method": method,
            "path": path,
            "status": None,
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "assertions": [],
        }
    checks = run_assertions(
        example.assertions, status=resp.status_code, headers=dict(resp.headers),
        body_text=resp.text,
    )
    return {
        "example_id": example.id,
        "api_id": api.id,
        "name": example.name,
        "method": method,
        "path": path,
        "status": resp.status_code,
        "passed": bool(checks) and all(c["passed"] for c in checks),
        "error": None,
        "assertions": checks,
    }


@router.post("/projects/{project_id}/verify")
async def verify_project(
    body: VerifyRequest,
    request: Request,
    auth: Annotated[tuple[Project, object, set[str]], Depends(require_token_or_reader)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """批量校验项目模板断言；返回 passed/failed/skipped 与逐条结果。"""
    project = auth[0]
    stmt = (
        select(ApiExample, Api)
        .join(Api, Api.id == ApiExample.api_id)
        .where(Api.project_id == project.id)
        .order_by(ApiExample.id.asc())
    )
    if body.example_ids:
        stmt = stmt.where(ApiExample.id.in_(body.example_ids[:_MAX_EXAMPLES]))
    rows = list((await session.execute(stmt)).all())
    if not body.example_ids:
        rows = [(ex, api) for ex, api in rows if ex.assertions]

    base_url = (body.base_url or str(request.base_url)).rstrip("/")
    same_origin = base_url == str(request.base_url).rstrip("/")
    if not same_origin:
        from app.template.functions.http_fns import _safe_url

        if not _safe_url(base_url):
            from app.errors import AppError, ErrorCode

            raise AppError(ErrorCode.BAD_REQUEST, "base_url 不是允许的 http(s) 地址")

    skipped = 0
    runnable: list[tuple[ApiExample, Api]] = []
    for ex, api in rows:
        if not ex.assertions:
            skipped += 1
            continue
        runnable.append((ex, api))

    sem = asyncio.Semaphore(2)

    async def _limited(ex: ApiExample, api: Api) -> dict[str, Any]:
        async with sem:
            return await _one(client, ex, api, project, base_url, body.timeout_s)

    async with httpx.AsyncClient() as client:
        try:
            results = await asyncio.wait_for(
                asyncio.gather(*[_limited(ex, api) for ex, api in runnable]),
                timeout=_MAX_TOTAL_S,
            )
        except asyncio.TimeoutError:
            results = [{
                "example_id": None, "api_id": None, "name": None,
                "method": None, "path": None, "status": None, "passed": False,
                "error": "verify 总超时（60s）", "assertions": [],
            }]
    passed = sum(1 for r in results if r["passed"])
    return {
        "passed": passed,
        "failed": len(results) - passed,
        "skipped": skipped,
        "total": len(results) + skipped,
        "results": results,
    }
