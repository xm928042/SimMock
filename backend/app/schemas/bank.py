"""数据银行 Pydantic schemas：数据源 / 操作资产 / 变量。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, field_validator, model_validator, ConfigDict, Field
from app.schemas.credentials import PasswordCipherFields
from app.services.regex_guard import (
    MAX_PATTERN_LEN,
    RegexRejected,
    ensure_compilable_regex,
    ensure_safe_regex,
)

#: 单个操作最多多少条捕获规则。见 capture_rules 字段注释。
MAX_CAPTURE_RULES = 200

#: JSONPath 表达式长度上限：`jsonpath-ng` 是递归下降，
#: 超长/超深的表达式会让解析占 CPU 甚至 RecursionError。2000 够表达实际需求。
MAX_JSONPATH_LEN = 2000

# capture_rules 的 var 命名约束（与服务层 capture_values 保持一致）
_VAR_NAME_PATTERN = r"^[a-zA-Z_][a-zA-Z0-9_]*$"

#: 变量名长度上限 —— 与 **DB 列宽**（`bank_variables.name VARCHAR(100)` /
#: `BankVariable.name = String(100)`）和 `VariableBase.name` 的 `max_length` **必须一致**。
#:
#: 全局`CaptureRule.var` 原来**只有 pattern、没有 max_length**
#: 于是 101 个字符的名字能过校验，走到写回时被 DB 拒（`DataError 1406`），
#: 而写回是 best-effort（重试后 `except Exception` 放弃、只留服务端 warning），
#: **变量静默丢失、调用方按"已写入"汇报**。同一个列、两条写入路径、两套约束。
_VAR_NAME_MAX = 100


class CaptureRule(BaseModel):
    var: str = Field(
        ...,
        pattern=_VAR_NAME_PATTERN,
        max_length=_VAR_NAME_MAX,
        description="银行变量名（裸名；是否写回由 scope 决定）",
    )
    # path 变**可选**。此前是必填，现在有三种填法（规格 §2）：
    #   只填 path（存量）→ 取到的值直接当变量
    #   只填 regex（新增）→ 正则跑在**整段零缩进规范文本 T** 上，命中多个 → 列表
    #   两者都填（存量）→ 先 JSONPath 过滤，再对结果按正则过滤（语义不动）
    # 「两者都空」由**运行期** capture_values 判（报「至少要填一个」）——
    # 这里不写 model_validator 拦截：那会让草稿试运行在落库前就 422，
    # 而草稿路径本来就不落库，统一走运行期口径才与存量消息一致。
    path: str | None = Field(
        None, max_length=MAX_JSONPATH_LEN,
        description="JSONPath，如 $.data.token；与 regex 至少要填一个",
    )
    scope: Literal["interface", "global"] = Field("interface", description="interface=接口级落库 / global=项目级落库")
    # 可选子串捕获。对 path 取到的**字符串**再跑一次正则，取第 1 个
    # 捕获组（无捕获组取整个匹配）。不填 = 纯 JSONPath，存量行为逐字不变。
    # 用途：字段值里抠出一段（"Bearer eyJ..." 只要 JWT 本体）。
    # **不填 path 时**语义变「跑在整段规范文本 T 上，取**全部**匹配」
    # （这是新模式，无存量）；填了 path 时语义**一字未变**（每值一个结果）。
    regex: str | None = Field(
        None, max_length=MAX_PATTERN_LEN,
        description=(
            "可选正则。填了 path：对 path 取到的字符串再跑，取第 1 个捕获组；"
            "没填 path：跑在整段零缩进规范文本上，取全部匹配（多个 → 列表）。"
            "与 path 至少要填一个"
        ),
    )

    @field_validator("regex")
    @classmethod
    def _check_regex(cls, v: str | None) -> str | None:
        """在 schema 层就拦下危险正则**与写不出编译的正则**，不留到执行期。

                为什么必须在这里：re2 装不上（实测 ModuleNotFoundError），静态体检是
                唯一防线。而这条正则会存进 capture_rules 并在**真实 mock 渲染路径**
                上跑 —— 留到执行期才发现，等于已经晚了。

                两道检查，**缺一不可**（实测：下面 8 个全部过体检、全部编译失败
                `[unclosed` / `(` / `a)(` / `a{2,1}` / `*abc` / `a**` /
                `(?P<n>a)(?P<n>b)` / `\\p{Alpha}+`）：

                1. :func:`ensure_safe_regex` —— ReDoS 体检，**不判语法**
                2. :func:`ensure_compilable_regex` —— 可编译性

                为什么第 2 条必须在 schema 层而不是执行层：草稿试运行是
                ``execute_operation``（**已提交**）之后才 ``capture_values``，
                这里拦下来，那条链路整个消失（第一发就 422，零写入）。
                运行期那道 400 仍然保留 —— 存量脏数据还会走到。
        """
        if v:
            try:
                ensure_safe_regex(v)
                ensure_compilable_regex(v)
            except RegexRejected as e:
                raise ValueError(e.reason) from None
        return v


class DataSourceBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    # 多类型：白名单 mysql/postgres/sqlite/redis 由 router 层 normalize_db_type
    # 校验（未知类型 400 带可用列表；Literal 会先 422，达不到 400 口径）；
    # 前端类型选择走该字段（页面不改）；redis 的 database_name 即 db index
    db_type: str = "mysql"
    host: str = Field(..., min_length=1, max_length=255)
    # port 按类型默认（建源 validator 填充）：mysql 3306 / postgres 5432 /
    # redis 6379 / sqlite 无端口（None）；None 允许透过以便 sqlite 建源不带端口
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str = Field(..., min_length=1, max_length=100)
    # sqlite/redis 允许空用户名（mysql/postgres 必须非空，由 validator 收紧）
    username: str = Field(..., min_length=0, max_length=100)
    # sqlite/redis 允许无密码（空串合法，落库为空串密文；mysql/postgres 双空由 validator 拒绝）
    password: str = Field(..., min_length=0, max_length=500, description="明文仅出现在创建/更新请求，落库前加密")
    description: str | None = Field(None, max_length=500)


class DataSourceCreate(PasswordCipherFields, DataSourceBase):
    # 凭据托管：项目侧建源只建自建源；系统行由「预设授权」物化，
    # 不接受客户端指定 preset_id/follow_preset。
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _require_password(self):
        # 密文模式：password_cipher 解密回明文；sqlite/redis 允许无密码（空串加密落库），
        # mysql/postgres 双空拒绝（连接必须凭据），且用户名必须非空
        if self.db_type not in ("sqlite", "redis"):
            if not self.password:
                raise ValueError("password 或 password_cipher 必填")
            if not self.username:
                raise ValueError("mysql/postgres 用户名必填")
        if not self.password:
            self.password = ""
        # port 缺省按 db_type 填充：mysql 3306 / postgres 5432 / redis 6379 /
        # sqlite None；显式 port 优先（用户指定不覆盖）
        if self.port is None and self.db_type in ("mysql", "postgres", "redis"):
            self.port = {"mysql": 3306, "postgres": 5432, "redis": 6379}[self.db_type]
        # sqlite/redis 无账密语义：占位归一，避免各写各的
        if self.db_type == "sqlite" and not self.username:
            self.username = "-"
        return self


class DataSourceUpdate(BaseModel):
    """更新数据源：密码写一次——本接口不接受 password/password_cipher/key_id
    （带则 422）；变更密码走"复制为模板"新建（旧密码永不复制）。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=100)
    db_type: str | None = Field(None, description="mysql/postgres/sqlite/redis 白名单，router 层 400 口径")
    host: str | None = Field(None, min_length=1, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str | None = Field(None, min_length=1, max_length=100)
    username: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=500)
    # 系统行（preset_id 非空）项目侧只读，仅 is_enabled 可改；preset_id 不可换。
    is_enabled: bool | None = Field(None, description="数据源启停")


class DataSourceRead(BaseModel):
    """密码永不回传——只给密文存在性标识。"""

    id: int
    name: str
    db_type: str
    host: str
    port: int | None  # sqlite 无端口（None）；mysql 3306 / postgres 5432 / redis 6379
    database_name: str
    username: str
    description: str | None
    has_password: bool = True
    # 来源判据：preset_id 非空=系统数据源，NULL=项目自建
    source: Literal["system", "project"] = "project"
    preset_id: int | None = None
    # 仅系统行有值：预设是否启用 / 预设是否已托管密码
    preset_enabled: bool | None = None
    preset_has_password: bool | None = None
    is_enabled: bool = True


class HttpFormRow(BaseModel):
    """正文键值行（0047）：urlencoded 与 form-data 共用这个形状。

    为什么要建模而不是 ``dict[str, Any]``：``http_urlencoded`` / ``http_form_data``
    是 JSON 列，更新路径是 ``exclude_unset=True`` + 盲 ``setattr``
    （``routers/bank.py``），也就是说**任何形状都能被写进去** —— 包括用户直接
    调 API 塞进来的脏数据。``_normalize_headers`` 存在的原因就是这类脏数据；
    不建模的话，执行端每读一行都要先判十种可能，漏一种就是 500。

    长度上限的依据：key 128（HTTP 头名/表单字段名的实际上限量级）、
    value 4096（单行长文本够用，再大就该用 raw 或走文件）、
    ``enabled`` 默认 True（关闭的行不进请求，与 Postman 的勾选同一语义）。
    """

    key: str = Field("", max_length=128)
    value: str = Field("", max_length=4096)
    # form-data 专用：text=普通字段；file=字节取自 asset_id 指向的资产。
    # urlencoded 行**不读**这一字段（那一列只可能是文本），默认 text。
    type: Literal["text", "file"] = "text"
    # file 行的资产 id。跨项目引用按「不存在」处理（执行端 fail-closed）。
    # **strict=True**：宽松模式下 `True` 会被 coerce 成 1 —— 手改 JSON 时写下
    # `"asset_id": true` 就静默指向资产 1，而这种错在界面上看不出来。严格模式下
    # 只有真 int 过得去，数字字符串同样被拒（前端发的一直是 number，被拒的是脏数据）。
    asset_id: int | None = Field(None, ge=1, strict=True)
    enabled: bool = True


class OperationBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    op_type: Literal["db_query", "http_request"]
    datasource_id: int | None = None
    sql_text: str | None = None
    http_method: str | None = Field(None, max_length=10)
    http_url: str | None = Field(None, max_length=500)
    http_headers: dict[str, str] | None = None
    http_body: str | None = None
    # 正文格式（0047）：NULL = raw（改造前的唯一形态）。执行端与前端都按这个口径
    # 解释 NULL，存量行的发送行为因此与改造前逐字节一致。
    http_body_format: Literal["none", "urlencoded", "raw", "form_data"] | None = None
    http_raw_type: Literal["json", "text", "xml"] | None = None
    http_urlencoded: list[HttpFormRow] | None = None
    http_form_data: list[HttpFormRow] | None = None
    #: ⚠️ 上限**不在这里**：`OperationRead` / `OperationEditRead`
    #: 继承本类，把 `max_length` 加在基类上会让存量 >200 条的操作**读不出来**
    #: （列表接口 500）。上限只加在三个输入模型上。
    capture_rules: list[CaptureRule] | None = None
    timeout_ms: int = Field(5000, ge=100, le=30_000)
    # 默认 100 → 1000。执行器里两处 `max_rows or 1000`
    # 的硬编码兜底**必须同步**，否则 max_rows 传 0/None 时会静默按 100 走。
    max_rows: int = Field(1000, ge=1, le=1000)
    # 写入开关（任务 5）：True=允许单条 DML 写，但仅自建源；False=只读 SELECT
    is_write: bool = False
    description: str | None = Field(None, max_length=500)


class OperationCreate(OperationBase):
    #: 保存侧体积闸只加在输入模型（读模型继承基类，不能带上限）。
    sql_text: str | None = Field(None, max_length=262_144)
    #: 第 42/43 轮：硬上限只加在**输入**模型上（读模型不受限）。
    capture_rules: list[CaptureRule] | None = Field(
        None, max_length=MAX_CAPTURE_RULES,
    )
    # 显式 null 穿透到路由守卫转 400（与 update 路径同文案），避免 422/500 口径分叉
    is_write: bool | None = Field(default=False, description="写入开关；null 直接 400")

    @field_validator("http_body")
    @classmethod
    def _body_bytes_limit(cls, v: str | None) -> str | None:
        # http_body 落 MySQL TEXT（65535 字节），20 万字符会 DataError→500。
        if v is not None and len(v.encode("utf-8")) > 65_535:
            raise ValueError("http_body 超过 65535 字节")
        return v


class OperationUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    datasource_id: int | None = None
    sql_text: str | None = Field(None, max_length=262_144)
    http_method: str | None = Field(None, max_length=10)
    http_url: str | None = Field(None, max_length=500)
    http_headers: dict[str, str] | None = None
    http_body: str | None = None
    # 与 OperationBase 同取值域；显式传 null = 清空（回落成 raw）
    http_body_format: Literal["none", "urlencoded", "raw", "form_data"] | None = None
    http_raw_type: Literal["json", "text", "xml"] | None = None
    http_urlencoded: list[HttpFormRow] | None = None
    http_form_data: list[HttpFormRow] | None = None
    #: **硬上限**。`capture_values` 每条规则都有固定开销
    #: （JSONPath 解析 ~2.2ms），且预算只计正则求值、不覆盖这部分 ——
    #: 2000 条互异 path 实测 4.3s、20k 条 54s（未认证 `/mock` 可达）。
    #: 200 条足够覆盖真实用法，同时把最坏成本钉成常数。
    capture_rules: list[CaptureRule] | None = Field(
        None, max_length=MAX_CAPTURE_RULES,
    )
    timeout_ms: int | None = Field(None, ge=100, le=30_000)
    max_rows: int | None = Field(None, ge=1, le=1000)
    is_write: bool | None = Field(None, description="写入开关；开后仅允许自建源单条 DML")
    description: str | None = Field(None, max_length=500)

    @field_validator("http_body")
    @classmethod
    def _body_bytes_limit(cls, v: str | None) -> str | None:
        if v is not None and len(v.encode("utf-8")) > 65_535:
            raise ValueError("http_body 超过 65535 字节")
        return v


class OperationPreviewRequest(BaseModel):
    """草稿试运行的请求体（不落库）。

    为什么不能复用 ``OperationCreate``：它的 ``name`` 是必填
    （``Field(..., min_length=1)``），而草稿试运行时用户常常还没起名字 ——
    复用会让 pydantic 422 + 框架文案，违反规格 §8「不出现英文/框架文案」。

    为什么不复用 ``OperationUpdate``：它缺 ``op_type``，而 op_type 是
    ``execute_operation`` 的第一个分支判断，缺了就是 AttributeError。
    """

    op_type: Literal["db_query", "http_request"]
    datasource_id: int | None = None
    sql_text: str | None = None
    http_method: str | None = Field(None, max_length=10)
    http_url: str | None = Field(None, max_length=500)
    http_headers: dict[str, str] | None = None
    http_body: str | None = None
    # 与 OperationBase 同取值域（0047）。草稿试运行必须带上格式字段，否则
    # 「在编辑器里配好 form-data 再点试运行」会按 raw 发出去。
    http_body_format: Literal["none", "urlencoded", "raw", "form_data"] | None = None
    http_raw_type: Literal["json", "text", "xml"] | None = None
    http_urlencoded: list[HttpFormRow] | None = None
    http_form_data: list[HttpFormRow] | None = None
    #: **硬上限**。`capture_values` 每条规则都有固定开销
    #: （JSONPath 解析 ~2.2ms），且预算只计正则求值、不覆盖这部分 ——
    #: 2000 条互异 path 实测 4.3s、20k 条 54s（未认证 `/mock` 可达）。
    #: 200 条足够覆盖真实用法，同时把最坏成本钉成常数。
    capture_rules: list[CaptureRule] | None = Field(
        None, max_length=MAX_CAPTURE_RULES,
    )
    timeout_ms: int = Field(5000, ge=100, le=30_000)
    # 与 OperationBase 同默认值（1000）—— 草稿试运行与已存操作看到同一个数
    max_rows: int = Field(1000, ge=1, le=1000)
    is_write: bool = False
    # 写操作两段式：第一次只计数，第二次带 token + confirm_write 才真执行
    confirm_write: bool = False
    # 票据格式 <sql摘要>.<上下文摘要>.<过期秒>.<nonce>.<sig>：32*4 + 4 个分隔符
    # + 最多 10 位过期秒 ≈ 142 字符。留到 400 —— 截断会让票据必然验不过，
    # 报「确认票据格式不正确」比报 422 框架文案更可排查。
    confirm_token: str | None = Field(None, max_length=400)
    # 与 bind_sql_params 的 ctx 同形（query/headers/body/path/method，可选 response）
    request_ctx: dict[str, Any] | None = None
    # 当前接口 id：SQL 引用 ${vars.interface.*} 时必须有
    # 接口上下文；带上后服务端先 require_project_api 校验归属（404 口径与
    # run/count 一致），再装载 interface 变量桶。缺省 None = 全局变量口径。
    api_id: int | None = None
    # 草稿可无名（给 null → run_operation_fields 落成「草稿操作」）。
    # 两个去向，**都只是日志侧**：① 装配进 op.name，进 HTTP 失败路径的 logger
    # 与 details[].op_name（request_logs.steps_detail，步骤明细里显示的操作名）；
    # ② 用户重名时给日志一点可辨识度。**不在红框文案里** —— 红框模板
    # （bankWriteGuard.draftWriteConfirmText）只讲影响行数与表名，没有操作名。
    op_name: str | None = Field(None, max_length=100)


class OperationRead(OperationBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    #: 读模型**不做逐项校验**。存量脏规则（旧版允许的嵌套量词、
    #: 超长 var/path/regex）会让 `CaptureRule` 校验失败 → 整个操作列表 500。
    #: 读接口只负责把库里已有的内容原样返回；写入口才做校验。
    capture_rules: list[Any] | None = None

    @field_validator("http_headers", mode="after")
    @classmethod
    def _mask_secret_headers(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        """P1-1：读接口脱敏——http_headers 常带 Authorization 等密钥头，
        任何项目成员（公开项目=任意登录用户）可读全量头。只返键名，
        值统一掩码；写接口（Create/Update）不受影响，照常接收原文。"""
        if not v:
            return v
        return {k: "***" for k in v}

    @field_validator("http_urlencoded", "http_form_data", mode="after")
    @classmethod
    def _mask_secret_form_values(cls, v: list[HttpFormRow] | None) -> list[HttpFormRow] | None:
        """（0047）表单文本值同样掩码，与 http_headers 同一条理由。

                ``x-www-form-urlencoded`` 与 ``form-data`` 的文本行就是明文口令/token 的
                常见落点（登录表单的 password 字段），公开项目里任何登录用户都能读列表。
                只掩 ``type != 'file'`` 的行：文件行没有文本秘密，掩了反而让人以为配错了。

                编辑侧走 ``OperationEditRead``（不掩码），那里挂着写权限。
        """
        if not v:
            return v
        return [
            r if r.type == "file" else r.model_copy(update={"value": "***"})
            for r in v
        ]


class OperationPage(BaseModel):
    """操作列表的分页信封。与 `VariablePage` / `schemas/asset.py::AssetList` 同形。

        ⚠️ **响应从 `list[OperationRead]` 变成 `{items,total}`**（破坏性变更）。
        两个前端消费者（`DataBankDrawer.vue` / `ExampleEditor.vue`）都必须读
        `.data.items` —— 把 `.data` 当数组用时运行时是个对象，`rows.value = data`
        之后表格整个空掉，而且**不报错**，是最难查的那种坏。

        `total` 是**当前筛选条件下**的命中总数（不是当页条数），供分页器驱动。
        「不带筛选时 total = 操作全量」是它的特例，不是另一套口径。

        单条返回（建/改/删/试运行后）用的仍是 `OperationRead` / `OperationEditRead`，
        **没有** total —— 那条路径不查总数，给了就是假信息（与 `VariablePage` 同一条
        哲学）。
    """

    items: list[OperationRead]
    total: int


class OperationEditRead(OperationBase):
    """**编辑用**的操作读取：不掩码。

    为什么单独一个出口：``OperationRead`` 把 ``http_headers`` 的每个值掩码成
    ``"***"``（P1-1，任何项目成员可读全量头），而列表是唯一读出口、编辑器直接
    拿列表行回填 —— 结果是「打开一个带 Authorization 的接口请求操作，保存后
    所有 Header 值被静默写成 ***」。掩码的方向没错（公开项目的确任何登录用户
    都能读列表），错在**编辑器与列表共用一个出口**。

    所以：列表仍掩码（``OperationRead``），编辑走本类，且挂在
    ``require_member_strict`` 上 —— 只有有写权限的人才拿得到原文。
    ``http_urlencoded`` / ``http_form_data`` 的文本值同口径（0047）：这里出
    原文，列表侧掩码。

    ⚠️ 前端**必须**在打开编辑时调这个端点，不能拿列表行回填。回填的那一版
    会把掩码值原样存回去 —— 这正是本类存在的原因。
    """

    model_config = ConfigDict(from_attributes=True)

    #: 同 `OperationRead`：编辑读模型也不做逐项校验（存量脏规则不能打崩读接口）。
    capture_rules: list[Any] | None = None
    id: int


class VariableBase(BaseModel):
    name: str = Field(..., pattern=_VAR_NAME_PATTERN, max_length=_VAR_NAME_MAX)
    value: str | None = None
    # 手工建变量缺省 global（项目级）；接口级变量由接口链路创建，不走本 schema。
    # ⚠️ 与 CaptureRule 的缺省（interface）**故意不同**，别"顺手统一"：
    #    那是两条不同链路的默认值，见 tests/test_bank_variable_model.py。
    scope: Literal["global", "interface"] = "global"
    api_id: int | None = None
    description: str | None = Field(None, max_length=500)


class VariableCreate(VariableBase):
    pass


class VariableUpdate(BaseModel):
    """变量编辑。**所有字段可选，缺省 = 不改**（exclude_unset 口径）。

        ## scope 为什么在这里

        接口变量 Tab 落地后，「把变量从项目级挂到某个接口下」/「从接口下摘回项目级」
        是列表页上真会发生的一次编辑，而在此之前 scope 只能由创建时决定（改不了），
        用户只能删了重建 —— 重建会丢掉 value 之外的一切（备注、来源语义上的连续性）。

        允许集合与一致性判据**全在后端**（`routers/bank.py::update_variable` 的
        docstring 逐条列了）：这里只负责「表达得出来」，不负责「组合合法」。

        ⚠️ `scope` 显式传 null 当**没改**（不是"降级"）：前端提交全量表单时可能带一个
        null 进来，把它解读成用户没表达过的决定，是替用户拍板。
    """

    name: str | None = Field(None, pattern=_VAR_NAME_PATTERN, max_length=100)
    value: str | None = None
    scope: Literal["global", "interface"] | None = None
    api_id: int | None = None
    description: str | None = Field(None, max_length=500)


class VariableRead(VariableBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    # 接口级变量的接口名（列表页要显示"挂在哪个接口下"）；global 行为 None。
    # ORM 侧没有同名列，由 routers/bank.py::_variable_read 补齐 —— 缺属性时
    # pydantic 用默认值 None，不会炸。
    api_name: str | None = None
    # 来源只读暴露：受控枚举，只有「手动 / 自动写入」两个值（从
    # 「写入来源（操作名）」收窄，见 app/models/bank_variable.py 顶部常量处）。
    # 写接口不接受该字段；读取时由 routers/bank.py::_variable_read 归一，
    # 所以 之前写入的存量操作名行，在这里也是「自动写入」。
    source: str = "手动"
    updated_at: datetime | None = None


class VariableNameItem(BaseModel):
    """补全用的变量元数据。**刻意没有 value**：变量常存 token/口令，
    列表页默认就是掩码口径（见 ProjectVarsView 头部约定），
    补全浮层更不该把它显示出来。
    """

    name: str
    description: str | None = None
    source: str = "手动"
    updated_at: datetime | None = None


class VariableNamePage(BaseModel):
    """变量名册信封：**没有 total，也不分页**。

        与 `VariablePage` 的差别是刻意的：补全要的是全集，分页器那一套
        （total + page/page_size）在这里没有意义 —— 前端一次性拉走做本地联想。

        `interface_items` 是**接口级**名册：该接口的持久变量名 +
        该接口下**有效** ``pre_steps`` 引用操作的捕获名（``scope!="global"``）。
        只有请求带 ``api_id`` 时才可能非空；不带时恒为空列表（既有调用方语义不变）。
        项目级与接口级刻意分两个键而不是混进 ``items``：``items`` 的唯一消费者是
        ``${vars.global.`` 的联想，混入接口名会让补全教出运行时取不到的引用。
    """

    items: list[VariableNameItem]
    interface_items: list[VariableNameItem] = Field(default_factory=list)


class VariablePage(BaseModel):
    """变量列表的分页信封。与 `schemas/asset.py::AssetList` 同形。

        `total` 是**当前筛选条件下**的命中总数（不是当页条数），供分页器驱动。
        「不带筛选时 total = 全局变量全量」是它的特例，不是另一套口径。

        单条返回（建/改/删后）用的仍是 `VariableRead`，**没有** total
        那条路径不查总数，给了就是假信息（与 `AssetListItem` 不给默认值的
        同一条哲学，见 `schemas/asset.py`）。
    """

    items: list[VariableRead]
    total: int


class OperationRunResult(BaseModel):
    """试运行结果：result 供 JSONPath 捕获；capture 是提取出的银行变量。"""

    op_type: str
    result: dict[str, Any] | Any
    capture: dict[str, Any]
    # 本次有多少条规则因请求预算耗尽被短路（值按未命中 None 处理）。
    # 没有这个字段时，客户端分不清"真的没捕获到"与"预算不够、根本没跑"
    # 两者在 capture 里都是 null。
    capture_skipped: int = Field(
        0,
        description="因请求预算耗尽而按未命中处理的规则条数（0 = 没有发生短路）",
    )
    # 以下四项只在 `/run` 上有意义，且分成**两个命名空间**。
    # 草稿 `/preview` 一律是空值（契约"不落库"）。
    # 试运行不产生调用日志，所以"哪个变量没写进去"没法像 mock 链路那样挂
    # steps_detail，只能在响应体里说，否则用户又遇到"变量就是没出来"。
    #
    # `written_vars`/`skipped_vars` 归 **global**：只对 `/run` 且
    # `write_project_vars=true` 有意义（另两个 /run 消费方只想看结果，不写
    # 项目级共享变量）。`interface_written_vars`/`interface_skipped_vars` 归
    # **接口级**：只要调用方带了 `api_id` 就有值（写接口级变量不需要额外开关）。
    written_vars: dict[str, Any] = Field(
        default_factory=dict,
        description="本次写入 bank_variables 的**全局**变量名 → 序列化后的值",
    )
    skipped_vars: list[dict[str, str]] = Field(
        default_factory=list,
        description="因值超限等原因**未**写入的**全局**变量：[{name, reason}]",
    )
    # 为什么单独两个字段而不是把 scope 塞进上面两项：前端要按"这次有没有写接口级
    # 变量"决定渲染哪一版文案（有 api 上下文才提接口级，没有就只讲全局半句），
    # 混在一个 dict 里前端还得自己按 scope 分拣——那是把后端的语义搬到前端重算。
    interface_written_vars: dict[str, Any] = Field(
        default_factory=dict,
        description="本次写入的**接口级**变量名 → 序列化后的值（带 api_id 时才有）",
    )
    interface_skipped_vars: list[dict[str, str]] = Field(
        default_factory=list,
        description="因值超限等原因**未**写入的**接口级**变量：[{name, reason}]",
    )
