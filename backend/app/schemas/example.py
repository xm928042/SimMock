"""Example 相关 Pydantic Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ExampleBase(BaseModel):
    """example 创建/更新共享字段。"""

    name: str = Field("默认响应", min_length=1, max_length=100)
    match_headers: dict[str, Any] | None = None
    match_query: dict[str, Any] | None = None
    status_code: int = Field(200, ge=100, le=599)
    response_headers: dict[str, Any] | None = None
    response_body: str | None = None
    response_delay: int = Field(0, ge=0, le=60_000)
    is_default: bool = False


class ExampleCreate(ExampleBase):
    pass


class ExampleUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    match_headers: dict[str, Any] | None = None
    match_query: dict[str, Any] | None = None
    status_code: int | None = Field(None, ge=100, le=599)
    response_headers: dict[str, Any] | None = None
    response_body: str | None = None
    response_delay: int | None = Field(None, ge=0, le=60_000)
    is_default: bool | None = None


class ExampleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    api_id: int
    name: str
    match_headers: dict[str, Any] | None
    match_query: dict[str, Any] | None
    status_code: int
    response_headers: dict[str, Any] | None
    response_body: str | None
    response_delay: int
    is_default: bool
    created_at: datetime
