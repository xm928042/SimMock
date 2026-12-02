"""日志相关 Pydantic Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AuditLogRead(BaseModel):
    """日志列表项响应。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None = None  # 项目删除后级联置空（余烬记录）
    user_id: int | None
    username: str
    # 操作者当前昵称（实时查询；用户已删除或 AI 操作者为 None）——前端优先显示它
    display_name: str | None = None
    action: str
    resource_type: str
    resource_id: int | None
    resource_name: str | None
    ai_step_id: int | None = None
    snapshot_before: dict[str, Any] | None
    snapshot_after: dict[str, Any] | None
    created_at: datetime
