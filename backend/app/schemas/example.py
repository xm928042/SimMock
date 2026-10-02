"""Example 相关 Pydantic Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.asset_response import check_inline_text_len

# response_format 的取值集合，创建侧与更新侧**共用同一个常量**。
# 2026-09-30 新增 image / asset：
# - image：body 渲染后是 data URI 或裸 base64（≤64KB），运行时解码成字节
# - asset：body 渲染后是 asset:<id>，引用资源库（url 型则 302 跳转）
# DB 列是 VARCHAR(16)，装得下这两个值，**无需 ALTER**。
#
# 两处 Literal 都用 `Literal[*RESPONSE_FORMATS]` 从这里派生（PEP 646 星号解包，
# Python 3.11+ / pydantic 2.9 实测可用），**不是**两处各写一遍字面量：
# 分叉的后果是「新建能选、编辑存不进去」，而 Pydantic 不会报「两边不一致」，
# 只会在两个字段上分别给出各自的合法集合 —— 那正是变异 M28 要抓的东西。
RESPONSE_FORMATS = ("json", "xml", "html", "text", "image", "asset")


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
    response_format: Literal[*RESPONSE_FORMATS] | None = None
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

    @model_validator(mode="after")
    def _check_inline_image_size(self) -> "ExampleBase":
        """保存时对 image 格式做 64KB 快速拒（规格 §6「64KB 双重校验」的第一道）。

        为什么不放在路由层：body 的写入点有 8 处（见 asset_refs 模块 docstring
        的清单），逐个加一行 `if response_format == "image": ...` 每漏一处就是
        一个「模板存得进去、上线才炸」的口子。Pydantic 这一层是**唯一**所有写入点
        （含 `port.py` 导入、`clone_example`、`clone_api`）都会经过的地方。

        ⚠️ **它不是硬保证，只是一道快速拒**：审计还原 / 回收站还原 / 版本回滚
        三条路径直接 `setattr` 到模型，**不经过 Pydantic**，所以它们不受这里约束；
        运行时那道字节闸门（`parse_image_body`）才是兜底。同 asset_refs 派生列的
        口径：一致性由写路径维护，不是无条件保证。
        """
        if self.response_format == "image":
            check_inline_text_len(self.response_body)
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
    response_format: Literal[*RESPONSE_FORMATS] | None = None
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

    @model_validator(mode="after")
    def _check_inline_image_size(self) -> "ExampleUpdate":
        """与创建侧同一条 64KB 快速拒（规则见 `ExampleBase._check_inline_image_size`）。

        ⚠️ 必须是**独立**的 validator，不能塞进 `_check_delay_fields`：那个在
        `delay_strategy is None`（本次不改延迟策略）时提前 return，把检查写在它
        后面就等于「不传 delay 就不查体积极限」—— 而那恰好是最常见的更新请求
        （只改 body）。这类「被前面分支的提前 return 顺带跳过」的漏法在本项目
        已发生过，`TestSaveTimeGate.test_update_without_delay_fields_still_checked`
        专门守它。

        ⚠️ 本检查只能覆盖「本次请求显式带了 response_format=image」的情况。
        `response_format=None` 在更新语义里是「不改格式」，schema 层看不到库里
        存的到底是什么，所以「只改 body、沿用库里的 image 格式」这条路**过不了
        保存时闸门**，只能靠运行时那道字节闸门兜住。这是分层取舍，不是漏洞：
        要补齐得让路由把库里的 format 传进校验，那是任务 9 的范围。
        """
        if self.response_format == "image":
            check_inline_text_len(self.response_body)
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
