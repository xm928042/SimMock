"""Example 相关 Pydantic Schema。"""

from __future__ import annotations

import json

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.bilingual import BilingualValueError

# response_format 的取值集合，创建侧与更新侧**共用同一个常量**。
# 曾加过 image（body 是 data URI 或裸 base64，≤64KB），
# 下线 —— 它与 asset 的区别只是「内联本体」vs「引用」，而内联既限体积又要多一
# 整套 base64 解析，还多一个标签让用户先想清要哪种；详见 0044 迁移的 docstring。
# 现在 asset 一档：body 渲染后是 asset:<id>，引用资源库（url 型则 302 跳转）。
# DB 列是 VARCHAR(16)，装得下，**无需 ALTER**。
#
# 两处 Literal 都用 `Literal[*RESPONSE_FORMATS]` 从这里派生（PEP 646 星号解包，
# Python 3.11+ / pydantic 2.9 实测可用），**不是**两处各写一遍字面量：
# 分叉的后果是「新建能选、编辑存不进去」，而 Pydantic 不会报「两边不一致」，
RESPONSE_FORMATS = ("json", "xml", "html", "text", "asset")


# asset_delivery（模板级资源展示方式）的取值集合，与 response_format 一样
# **只用一处**。三态：None=继承资源库、inline=预览、attachment=下载。
#
# 刻意**不给 Literal**（理由与 `schemas/asset.py::AssetUpdate` 的 delivery 同源）：
# 枚举/字面量类型吐的是英文 Pydantic 文案（"Input should be 'inline' or
# 'attachment'"），违反规格 §9 的 vendor-neutral。白名单由 `_check_asset_delivery`
# 手写，**文案由我们自己给**。
ASSET_DELIVERIES = ("inline", "attachment")

# 保存体积闸的唯一口径。创建侧在 schema 层直接拦；更新侧要兼容「存量 >1MB
# 行整表单原样回传」，所以 ExampleUpdate 不设 max_length，
# 由 examples.py 在拿到旧行后按「是否真的改了」判定。
MAX_RESPONSE_BODY_CHARS = 1_000_000
MAX_RESPONSE_HEADERS_BYTES = 256 * 1024

# 该字段非法时的 400/422 文案。**独立抄写**而不是 import `app.errors` 或
# `routers/assets` 的同名常量：assets 那边是「资源级」字段、这边是「模板级」，
# 语义相近但不是同一件事，将来改一边不该顺带改掉另一边的文案。
_ASSET_DELIVERY_MSG = "资源展示方式只能是「直接显示」或「下载」"


def response_headers_size(headers: dict[str, Any] | None) -> int:
    """response_headers 序列化后的 UTF-8 字节数；不可序列化按 0 交给后续校验。"""
    if not headers:
        return 0
    try:
        return len(json.dumps(headers, ensure_ascii=False).encode("utf-8"))
    except Exception:  # noqa: BLE001 —— 不可序列化交给后续校验
        return 0


def _check_response_headers_size(headers: dict[str, Any] | None) -> None:
    """response_headers 序列化后上限 256KB：防止项目成员写入 4MB/10MB 头，
        让每个免认证 mock 请求在父进程付 100ms+ 扫描/str 成本。

        上限取 256KB（不是 64KB）：存量可能有 80KB 级的头，创建侧不能把
        历史合法值判死；更新侧已改到 `examples.py`。运行时仍按单值 64KB 丢弃。
    """
    size = response_headers_size(headers)
    if size > MAX_RESPONSE_HEADERS_BYTES:
        raise ValueError(
            f"响应头总大小 {size} 字节超过上限 {MAX_RESPONSE_HEADERS_BYTES} 字节"
            "（256KB），请精简响应头或把大内容放进响应体"
        )


def _check_asset_delivery(value: str | None) -> None:
    """模板级资源展示方式的白名单判定。None = 继承资源库，**合法**。

    抽成模块级函数、让两个 validator 都**委托**它，而不是各抄一遍
    `if value is not None and value not in ASSET_DELIVERIES`：抄一遍就出现
    「创建时能选、编辑时存不进去」这种分叉，而 Pydantic 不会报「两边不一致」，
    只会分别给出各自的合法集合 —— 那正是本文件上面为 response_format 记下
    的同一类教训。

    抛 ``ValueError`` ⇒ Pydantic 包成 422。**不要**在这里抛 HTTP 异常：
    schema 层本仓库一律 422（见 `_check_delay_fields` 附近的纪律），
    混两个状态码会让客户端没法统一处理。
    """
    if value is None:
        return
    if value not in ASSET_DELIVERIES:
        raise ValueError(_ASSET_DELIVERY_MSG)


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
    # 数据银行前置步骤：[{"op_id": 5}, ...]，渲染前按序执行并注入 ${vars.global.*}
    # 上限 10 步：公开 mock 端点上防止超长步骤列表串行放大外部调用时长
    pre_steps: list[dict[str, Any]] | None = Field(None, max_length=10)
    status_code: int = Field(200, ge=100, le=599)
    response_headers: dict[str, Any] | None = None
    response_body: str | None = Field(None, max_length=MAX_RESPONSE_BODY_CHARS)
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
    # 模板级资源展示方式：只作用于「本模板 response_body 引用了
    # 资源」的那条路径。None = 继承资源库那一行的 delivery。
    # 自由 str 而非 Literal，理由见 `_check_asset_delivery`。
    asset_delivery: str | None = None

    @model_validator(mode="after")
    def _check_asset_delivery_value(self) -> "ExampleBase":
        """展示方式白名单 + 响应头体积闸；独立成条，避免被延迟校验提前 return 跳过。"""
        _check_asset_delivery(self.asset_delivery)
        _check_response_headers_size(self.response_headers)
        return self

    @model_validator(mode="after")
    def _check_delay_fields(self) -> "ExampleBase":
        """根据 strategy 校验 min/max 必要性与大小关系。"""
        st = self.delay_strategy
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


class ExampleCreate(ExampleBase):
    pass


class ExampleImportBase(ExampleBase):
    """导入校验模型：**不带保存体积闸**。

    存量 >1MB 的模板必须能导出再导入（备份/迁移）；1MB 上限只约束
    create/update 的“新保存”，不能挡住旧包。字段重声明即可去掉 max_length。
    """

    # ⚠️ name 必须可缺省为 None：基类默认值是中文「默认响应」，
    # Pydantic 会在校验阶段把它填上，导入内核的 `or default_stub_name` 就永远
    # 不生效 —— 英文界面导入仍落中文名（实测 API 级测试抓到的死代码）。
    # 真正的默认名在 `_execute_import` 里按 locale 取。
    name: str | None = Field(default=None, min_length=1, max_length=100)

    response_body: str | None = None

    @model_validator(mode="after")
    def _check_asset_delivery_value(self) -> "ExampleImportBase":
        # 只覆盖基类同名 validator 里的**保存体积闸**；白名单必须保留，
        # 否则导入可把 "bogus" / 40 字符串直接落进 String(10) 列，
        # 前者破坏三态契约，后者触发 MySQL 1406 → 500（P1-1）。
        _check_asset_delivery(self.asset_delivery)
        return self


#: ExampleUpdate 中 DB NOT NULL 的可更新字段。测试从 ORM 列派生并与此集合对账；
#: 新增可更新的 NOT NULL 列时必须同步到这里，否则会重新落回 500。
#: P2 defer：OpenAPI 仍把 Optional 字段声明为 `anyOf: [..., null]`（运行时已 422）；
#: 改 JSON Schema 需自定义 schema 且影响生成客户端，本单元不动。
EXAMPLE_UPDATE_NON_NULL_FIELDS: tuple[str, ...] = (
    "name", "status_code", "match_mode", "response_delay",
    "delay_strategy", "is_default",
)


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
    # ⚠️ 更新侧**不设 max_length**：存量 >1MB 行在 UI 里是整表单 PUT，
    # 原样回传不能 422。真正的体积闸在 examples.py：
    # 与旧行相同就放行，改了且超限才拒绝。
    response_body: str | None = None
    response_format: Literal[*RESPONSE_FORMATS] | None = None
    response_delay: int | None = Field(None, ge=0, le=600_000)
    delay_strategy: Literal[
        "none", "fixed", "random_max", "random_range", "weak_network"
    ] | None = None
    delay_min: int | None = Field(None, ge=0, le=600_000)
    delay_max: int | None = Field(None, ge=0, le=600_000)
    is_default: bool | None = None
    # 与创建侧同名字段、同语义（None = 继承资源库）。
    # ⚠️ **更新侧「显式传 null」= 清掉覆盖、回落成继承**（路由用
    # `model_dump(exclude_unset=True)`，显式传的 null 会被写回）。
    # 这与资源库那个 `AssetUpdate.url` 刻意相反：那边「null = 不改」是因为
    # 清空地址会造出坏行，这边「null = 恢复默认」是用户唯一能取消覆盖的办法
    # （否则覆盖一旦设上就再也撤不掉，只能删模板）。两条规则各自成立。
    asset_delivery: str | None = None

    @field_validator(*EXAMPLE_UPDATE_NON_NULL_FIELDS)
    @classmethod
    def _reject_explicit_null_for_required_columns(cls, v, info):
        """DB NOT NULL 列不接受显式 null；可空字段的 null 仍是清空。"""
        if v is None:
            name = info.field_name
            raise BilingualValueError(
                f"{name} 不能为 null", f"{name} cannot be null",
            )
        return v

    @model_validator(mode="after")
    def _check_asset_delivery_value(self) -> "ExampleUpdate":
        """与创建侧同一条白名单；独立成条，避免被延迟校验提前 return 跳过。"""
        _check_asset_delivery(self.asset_delivery)
        return self

    @model_validator(mode="after")
    def _check_delay_fields(self) -> "ExampleUpdate":
        """与创建侧同规则：防止 PUT 写入非法延迟组合（BUG-006）。"""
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
    # 读侧必须带，否则前端编辑页打开时看不到「这一项被模板覆盖了」，
    # 用户改资源库的 delivery 却发现这个接口没变，只能猜。
    # 无默认值 = 缺字段直接报错，避免「漏查时静默当成继承」（假信息）。
    asset_delivery: str | None
    is_recorded: bool = False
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
    display_name: str | None = None
    created_at: datetime
    # 摘要信息（便于不看正文也能识别版本）
    body_chars: int = 0
    status_code: int | None = None
    name: str | None = None


class ExampleVersionDetail(ExampleVersionRead):
    """版本详情（含完整快照，查看/回滚前预览用）。"""

    snapshot: dict[str, Any]
