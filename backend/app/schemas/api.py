"""API 接口相关 Pydantic Schema。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 与 ORM 中常量保持一致；改动时改 model + schema 两处
_ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
_ALLOWED_MATCH_TYPES = {"exact", "template", "contains", "regex"}


class ApiBase(BaseModel):
    """API 创建/更新共享字段。"""

    method: str = Field(..., max_length=10)
    path: str = Field(..., min_length=1, max_length=255)
    match_type: Literal["exact", "template", "contains", "regex"] = "exact"
    priority: int = Field(0, ge=0, le=1_000_000)
    directory_id: int = Field(0, ge=0)
    name: str | None = Field(None, max_length=100)
    description: str | None = None
    # Api 级前后置步骤（0037）：[{"op_id": 5}, ...]，渲染前/后按序执行；
    # 上限 10 步：公开 mock 端点上防止超长步骤列表串行放大外部调用时长。
    # 空=未配置（前置回落模板级 pre_steps；后置无回落）。
    pre_steps: list[dict[str, Any]] | None = Field(None, max_length=10)
    post_steps: list[dict[str, Any]] | None = Field(None, max_length=10)

    @field_validator("method")
    @classmethod
    def _method_upper(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in _ALLOWED_METHODS:
            raise ValueError(
                f"method 必须是 {sorted(_ALLOWED_METHODS)} 之一"
            )
        return v

    @field_validator("path")
    @classmethod
    def _path_leading_slash(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith("/"):
            raise ValueError("path 必须以 '/' 开头")
        return v


class ApiCreate(ApiBase):
    """创建 API 请求体。"""

    @field_validator("path")
    @classmethod
    def _validate_regex_if_needed(cls, v, info):  # type: ignore[no-untyped-def]
        # 注意：match_type 校验放在模型层后置检查里；这里先验 path
        return v


class ApiUpdate(BaseModel):
    """更新 API 请求体；所有字段可选。"""

    method: str | None = Field(None, max_length=10)
    path: str | None = Field(None, min_length=1, max_length=255)
    match_type: Literal["exact", "template", "contains", "regex"] | None = None
    priority: int | None = Field(None, ge=0, le=1_000_000)
    directory_id: int | None = Field(None, ge=0)
    name: str | None = Field(None, max_length=100)
    description: str | None = None
    # Api 级前后置（0037）：部分更新；显式传空表示清空（前置清空后回落模板级）。
    pre_steps: list[dict[str, Any]] | None = Field(None, max_length=10)
    post_steps: list[dict[str, Any]] | None = Field(None, max_length=10)

    @field_validator("method")
    @classmethod
    def _method_upper(cls, v):  # type: ignore[no-untyped-def]
        if v is None:
            return v
        v = v.strip().upper()
        if v not in _ALLOWED_METHODS:
            raise ValueError(
                f"method 必须是 {sorted(_ALLOWED_METHODS)} 之一"
            )
        return v

    @field_validator("path")
    @classmethod
    def _path_leading_slash(cls, v):  # type: ignore[no-untyped-def]
        if v is None:
            return v
        v = v.strip()
        if not v.startswith("/"):
            raise ValueError("path 必须以 '/' 开头")
        return v


class ApiRead(BaseModel):
    """API 响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    directory_id: int
    method: str
    path: str
    match_type: str
    priority: int
    sort_order: int = 0
    name: str | None
    description: str | None
    pre_steps: list[dict[str, Any]] | None = None
    post_steps: list[dict[str, Any]] | None = None
    created_at: datetime
    updated_at: datetime


class ApiBatchMove(BaseModel):
    """批量移动 API 到目标目录。"""

    api_ids: list[int] = Field(..., min_length=1)
    target_directory_id: int = Field(..., ge=0)


def validate_regex_path(path: str) -> None:
    """校验 regex 类型的 path 必须能编译。"""
    try:
        re.compile(path)
    except re.error as exc:
        raise ValueError(f"path 不是合法正则: {exc}") from exc
