"""审计日志相关 Pydantic Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AuditLogRead(BaseModel):
    """审计日志列表项响应。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None = None  # 项目删除后级联置空（余烬记录）
    user_id: int | None
    username: str
    action: str
    resource_type: str
    resource_id: int | None
    resource_name: str | None
    snapshot_before: dict[str, Any] | None
    snapshot_after: dict[str, Any] | None
    created_at: datetime
