"""请求日志相关 Pydantic Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class LogBrief(BaseModel):
    """日志列表项 - 不返回大字段 body，减小响应体。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    api_id: int | None
    api_name: str | None = None
    example_id: int | None
    example_name: str | None = None
    request_method: str | None
    request_path: str | None
    response_status: int | None
    latency_ms: int | None
    delay_ms: int | None = None
    total_ms: int | None = None
    client_ip: str | None
    matched_rule: str | None
    created_at: datetime


class LogDetail(BaseModel):
    """单条日志详情 - 返回所有字段。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    api_id: int | None
    api_name: str | None = None
    example_id: int | None
    example_name: str | None = None
    request_method: str | None
    request_path: str | None
    request_headers: dict[str, Any] | None
    request_query: dict[str, Any] | None
    request_body: str | None
    response_status: int | None
    response_headers: dict[str, Any] | None
    response_body: str | None
    latency_ms: int | None
    delay_ms: int | None = None
    total_ms: int | None = None
    client_ip: str | None
    matched_rule: str | None
    created_at: datetime


class LogStats(BaseModel):
    """日志统计信息。"""

    total: int
    earliest_at: datetime | None
    latest_at: datetime | None
    # 估算大小（粗略：body 字段字节数总和）
    estimated_bytes: int
    # REQ-027 看板扩展（无数据时为 0/空）
    matched_count: int = 0  # 命中模板（matched_rule 非 not_*）
    unmatched_count: int = 0  # 未命中（not_found_api/not_matched）
    status_2xx: int = 0
    status_4xx: int = 0
    status_5xx: int = 0
    avg_latency_ms: float = 0
    top_slow: list[dict[str, Any]] = Field(default_factory=list)  # [{path, latency_ms}]
    top_miss: list[dict[str, Any]] = Field(default_factory=list)  # [{path, count}]


class LogDeleteResult(BaseModel):
    """日志清理结果。"""

    deleted: int
