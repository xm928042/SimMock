"""Example 相关 Pydantic Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExampleBase(BaseModel):
    """example 创建/更新共享字段。"""

    name: str = Field("默认响应", min_length=1, max_length=100)
    match_headers: dict[str, Any] | None = None
    match_query: dict[str, Any] | None = None
    match_body: dict[str, Any] | None = None
    # 路由模式：all=全部条件同时满足（默认），any=任一条件满足
    match_mode: Literal["all", "any"] = "all"
    # 路径参数匹配条件：{"id": {"operator": "equalTo", "value": "123"}}
    match_path_params: dict[str, Any] | None = None
    # 数据银行前置步骤：[{"op_id": 5}, ...]，渲染前按序执行并注入 ${vars.bank.*}
    # 上限 10 步：公开 mock 端点上防止超长步骤列表串行放大外部调用时长
    pre_steps: list[dict[str, Any]] | None = Field(None, max_length=10)
    status_code: int = Field(200, ge=100, le=599)
    response_headers: dict[str, Any] | None = None
    response_body: str | None = None
    # M18：响应格式，与编辑器上方的格式 tab 一一对应。允许为 None（老数据兼容）。
    # 后端运行时优先用显式 response_headers.Content-Type，其次按本字段派发 CT。
    response_format: Literal["json", "xml", "html", "text"] | None = None
    response_delay: int = Field(0, ge=0, le=600_000)
    # M17：延迟策略；默认 none（无延时）。后端会基于 strategy + min/max 推导出
    # 实际生效的延迟，response_delay 仅用于向后兼容（旧客户端调用）。
    delay_strategy: Literal[
        "none", "fixed", "random_max", "random_range", "weak_network"
    ] = "none"
    delay_min: int | None = Field(None, ge=0, le=600_000)
    delay_max: int | None = Field(None, ge=0, le=600_000)
    is_default: bool = False

    @model_validator(mode="after")
    def _check_delay_fields(self) -> "ExampleBase":
        """根据 strategy 校验 min/max 必要性与大小关系。"""
        st = self.delay_strategy
        if st == "fixed":
            if self.delay_min is None:
                # 兼容老调用方：把 response_delay 灌进 delay_min
                self.delay_min = self.response_delay or 0
            self.delay_max = self.delay_min
        elif st == "random_max":
            if not self.delay_max or self.delay_max <= 0:
                raise ValueError("random_max 模式需提供 delay_max > 0")
            self.delay_min = 0
        elif st == "random_range":
            if self.delay_min is None or self.delay_max is None:
                raise ValueError("random_range 模式需同时提供 delay_min 和 delay_max")
            if self.delay_min > self.delay_max:
                raise ValueError("delay_min 不能大于 delay_max")
        elif st == "weak_network":
            # 弱网默认 800~3000ms，前端不传也合法
            if self.delay_min is None:
                self.delay_min = 800
            if self.delay_max is None:
                self.delay_max = 3000
        elif st == "none":
            # 清空，避免脏数据
            self.delay_min = None
            self.delay_max = None
        return self


class ExampleCreate(ExampleBase):
    pass


class ExampleUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    match_headers: dict[str, Any] | None = None
    match_query: dict[str, Any] | None = None
    match_body: dict[str, Any] | None = None
    match_mode: Literal["all", "any"] | None = None
    match_path_params: dict[str, Any] | None = None
    pre_steps: list[dict[str, Any]] | None = Field(None, max_length=10)
    status_code: int | None = Field(None, ge=100, le=599)
    response_headers: dict[str, Any] | None = None
    response_body: str | None = None
    response_format: Literal["json", "xml", "html", "text"] | None = None
    response_delay: int | None = Field(None, ge=0, le=600_000)
    delay_strategy: Literal[
        "none", "fixed", "random_max", "random_range", "weak_network"
    ] | None = None
    delay_min: int | None = Field(None, ge=0, le=600_000)
    delay_max: int | None = Field(None, ge=0, le=600_000)
    is_default: bool | None = None

    @model_validator(mode="after")
    def _check_delay_fields(self) -> "ExampleUpdate":
        """与创建侧同规则：防止 PUT 写入非法延迟组合（BUG-006）。

        注意更新是部分字段：delay_strategy 为 None 表示"本次不改策略"，
        此时跳过校验（无法在 schema 层得知库里存的策略）。
        """
        st = self.delay_strategy
        if st is None:
            return self
        if st == "fixed":
            if self.delay_min is None:
                self.delay_min = self.response_delay or 0
            self.delay_max = self.delay_min
        elif st == "random_max":
            if not self.delay_max or self.delay_max <= 0:
                raise ValueError("random_max 模式需提供 delay_max > 0")
            self.delay_min = 0
        elif st == "random_range":
            if self.delay_min is None or self.delay_max is None:
                raise ValueError("random_range 模式需同时提供 delay_min 和 delay_max")
            if self.delay_min > self.delay_max:
                raise ValueError("delay_min 不能大于 delay_max")
        elif st == "weak_network":
            if self.delay_min is None:
                self.delay_min = 800
            if self.delay_max is None:
                self.delay_max = 3000
        elif st == "none":
            self.delay_min = None
            self.delay_max = None
        return self


class ExampleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    api_id: int
    name: str
    match_headers: dict[str, Any] | None
    match_query: dict[str, Any] | None
    match_body: dict[str, Any] | None
    match_mode: str = "all"
    match_path_params: dict[str, Any] | None
    pre_steps: list[dict[str, Any]] | None = None
    status_code: int
    response_headers: dict[str, Any] | None
    response_body: str | None
    response_format: str | None
    response_delay: int
    delay_strategy: str
    delay_min: int | None
    delay_max: int | None
    is_default: bool
    sort_order: int = 0
    created_at: datetime


class ExampleVersionRead(BaseModel):
    """版本列表条目（不含快照体，避免列表响应过大）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    example_id: int
    version_no: int
    source: str
    created_by: int | None = None
    created_by_name: str | None = None
    created_at: datetime
    # 摘要信息（便于不看正文也能识别版本）
    body_chars: int = 0
    status_code: int | None = None
    name: str | None = None


class ExampleVersionDetail(ExampleVersionRead):
    """版本详情（含完整快照，查看/回滚前预览用）。"""

    snapshot: dict[str, Any]
