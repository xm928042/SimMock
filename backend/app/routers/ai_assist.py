"""AI 模板助手路由。

- GET  /api/v1/ai/status            是否启用（不回传 API Key）
- POST /api/v1/ai/template-assist   生成模板（生成 → 本地试运行 → 失败回喂修复）
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.config import get_settings
from app.deps import require_member
from app.models.project import Project
from app.services.ai_assist import ai_enabled, assist

router = APIRouter()

ProjectDep = Annotated[Project, Depends(require_member)]


class AiStatus(BaseModel):
    enabled: bool
    model: str = ""
    base_url: str = ""


class TemplateAssistRequest(BaseModel):
    intent: str = Field(..., min_length=1, description="自然语言需求描述")
    mode: str = Field("json", description="json | text")
    # 示例请求上下文：生成后用它做本地试运行校验
    context: dict[str, Any] | None = None
    current_template: str | None = Field(None, max_length=20_000)
    # 银行变量样例值（模板引用 vars.* 时用于本地校验），如 {"bank": {"token": "x"}, "project": {}}
    sample_vars: dict[str, Any] | None = None
    max_attempts: int = Field(3, ge=1, le=5)


class TemplateAssistResult(BaseModel):
    template: str
    explain: str
    render_ok: bool
    sample_output: str | None = None
    error: str | None = None
    attempts: int


@router.get("/projects/{project_id}/ai/status", response_model=AiStatus)
async def ai_status(_project: ProjectDep) -> AiStatus:
    s = get_settings()
    return AiStatus(
        enabled=ai_enabled(),
        model=s.ai_model,
        base_url=s.ai_base_url,
    )


@router.post("/projects/{project_id}/ai/template-assist", response_model=TemplateAssistResult)
async def template_assist(
    _project: ProjectDep, payload: TemplateAssistRequest
) -> TemplateAssistResult:
    result = await assist(
        intent=payload.intent,
        mode=payload.mode,
        context=payload.context,
        current_template=payload.current_template,
        sample_vars=payload.sample_vars,
        max_attempts=payload.max_attempts,
    )
    return TemplateAssistResult(**result)
