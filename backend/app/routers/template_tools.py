"""模板工具接口（M3-E）。

给前端"模板编辑器 + 调试 + 用户手册"提供 5 个端点：

- POST /api/v1/template/preview   渲染一段模板（不真正命中 mock），返回结果。
- POST /api/v1/template/validate  静态校验：合法 JSON？占位符配对？$if/$switch 用法对？
- POST /api/v1/template/try       单表达式试用：跑一句表达式，方便"试一试"按钮。
- GET  /api/v1/template/functions 函数清单 + 分类，给函数库面板。
- GET  /api/v1/template/manual    返回中文用户手册的章节数据。

所有接口都要求登录（沿用 get_current_user 依赖）；
这些是"研发自用"接口，故意不挂到 Mock 域名下，避免和业务 mock 路径冲突。
"""

from __future__ import annotations

import json
import logging
import re

from jinja2.exceptions import UndefinedError
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from pathlib import Path
from sqlalchemy import select

from app.db import get_session
from app.i18n import default_faker_locale_for, resolve_request_locale
from app.deps import get_current_user
from app.ratelimit import template_rate_limit
from app.models.project import Project, ProjectMember
from app.models.bank_variable import BankVariable
from app.template import (
    TemplateRenderError,
    render_json,
)
from app.template import faker_locales
from app.template.budget import begin_render, end_render
from app.template.context import build_default_context
from app.services.render_isolated import render_isolated
from app.services.render_pool import run_render
from app.services.var_refs import render_json_leaves_detailed, render_refs
from app.services.off_loop import run_long
from app.services.bank_vars import load_bank_vars
from app.template.directive_scan import json_template_with_directives
from app.template.engine import (
    _MAX_OUTPUT_CHARS,
    _scan_placeholders,
    scan_placeholders_ex,
    strip_leading_invisibles,
)  # 内部 API：复用占位符扫描与输出上限常量
from app.template.functions.faker_fns import find_bare_member_use
from app.template.json_ast import (
    DuplicateKeyDict,
    _parse_repeat_directive,
    looks_like_directive_typo,
)
from app.template.sandbox import find_syntax_error
from app.template.manual import (
    list_categories,
    list_functions,
)
from app.template.sandbox import eval_expression
from app.services.project_var_writeback import coerce_var_value
from app.services.upstream_snapshots import (
    load_snapshots,
    refs_from_any,
    refs_from_template,
)
from app.template.errors import (
    _VARS_CENSUS_KEY,
    TemplateEffectError,
    en_of,
    friendly_json_error_detail,
    friendly_json_error_en,
)


router = APIRouter(prefix="/template", tags=["template"])

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

class _RequestCtx(BaseModel):
    """前端传过来的"模拟请求上下文"。

    所有字段都可选，缺省值与 build_default_context 一致。
    """

    method: str = "GET"
    path: str = "/"
    headers: dict[str, Any] = Field(default_factory=dict)
    query: dict[str, Any] = Field(default_factory=dict)
    body: str | None = None
    path_params: dict[str, Any] = Field(default_factory=dict)
    client_ip: str | None = None


class PreviewRequest(BaseModel):
    #: 上限 1MB：模板再大也不该在**父进程事件循环**里扫
    #: （16MB 实测 0.8s/请求）。超限由 FastAPI 直接 422，不进业务逻辑。
    template: str = Field(..., max_length=1_000_000)
    mode: str = "auto"  # auto / json / text
    request: _RequestCtx = Field(default_factory=_RequestCtx)
    # 项目 id：用来读**变量表**里的项目级持久值（`api_id IS NULL`），
    # 让预览能渲染出 ${vars.global.*} 而不必每次点「试一试」。
    # 缺省/传 null = 不读变量，凡引用 ${vars.global.*} 一律报未定义。
    # （三期 订正：原写「只用来读上次快照（前置捕获值的结构）」，
    #   快照层已整体删除 —— 预览与真跑现在读**同一张表、同一谓词、同一 coercion**。）
    project_id: int | None = None
    # 接口 id：用于读**该接口**的接口级持久值，
    # 喂进 ${vars.interface.*}。与 project_id **并列在顶层**，刻意不放进
    # `_RequestCtx` —— `_RequestCtx` 是「模板里能引用的请求上下文」
    # （request.method / request.path …），而 api_id 是「读哪一批持久值」的维度，
    # 前端 RequestCtx 类型（api/template.ts）也随之不用改。
    # 缺省/传 null = 不读接口级（行为与改动前一致，但那时连 global 也读错表）。
    api_id: int | None = None
    #: 该示例**真实**走不走 JSON 渲染。
    #: 真跑的 `is_json_mode` 来自 **Content-Type**（示例 response_format / 响应头），
    #: 而预览原来用**内容嗅探** `_detect_mode` —— 两个来源不同，于是
    #: 「JSON 示例 + body 不以 `{`/`[` 开头」（如前面误粘一个字母）这一支
    #: 预览走 text、真跑走 JSON+守卫 → 预览 ok 但真跑 500，且 validate 0 条。
    #: 传了就以它为准；缺省 null 保持旧的嗅探行为（向后兼容）。
    is_json: bool | None = None
    #: 示例的响应格式（json / xml / html / text / asset）。
    #: **asset 必须单独处理**：真跑对 asset 格式
    #: **完全不渲染**（`mock.py` 里 `body_out = raw_body`），再用
    #: `parse_redirect_body` 严格解析 `asset:<数字>`；而预览原来走 render_text，
    #: 于是 `asset:${1+1}` 预览成 `asset:2`（绿），真跑 500。
    format: str | None = None
    #: 该示例的**响应头原始值**（可能含 `{value, enabled}` 形态与 `${...}` 模板）。
    #: 传了就以它为准推算 Content-Type → is_json：
    #: 前端自算 CT 与真跑永远对不齐（模板渲染、空串回落、禁用行、项目级头），
    #: 让后端用**同一套规则**算，预览与真跑才真正同源。
    #: 上限 64 条（与真跑 `_MAX_RESPONSE_HEADERS` 同量级）：否则客户端可传超大 dict
    #: 让 worker 逐条渲染，构成 DoS 面。
    response_headers: dict[str, Any] | None = Field(default=None, max_length=64)


class PreviewResponse(BaseModel):
    ok: bool
    mode: str
    output: str | None = None
    error: dict[str, Any] | None = None


#: `/template/validate` 的模板长度上限（字符）：超过就跳过静态校验并给 warning。
#: 依据：`compile_expression` 约 0.16 ms/表达式，
#: 312 KB / 2 万个表达式要 4.2 s CPU。真实模板都在 KB 量级
#: （`response_body` 列虽是 MEDIUMTEXT/16 MB，但那是**存储**上限，
#: 不是"值得拿来做静态校验"的量级）。
VALIDATE_MAX_CHARS = 512 * 1024


class ValidateRequest(BaseModel):
    #: 上限 1MB（见 `PreviewRequest.template`）；>512KB 仍按原逻辑只给 warning。
    template: str = Field(..., max_length=1_000_000)
    mode: str = "auto"
    #: 示例的响应格式（json / xml / html / text / asset）。
    #: 用途与 `PreviewRequest.format` 相同：非 JSON 格式走文本插值，**不会**
    #: 解析 `$if/$switch/$set/$raw`。静态校验据此把「JSON 模板选错格式」报出来，
    #: 否则编辑器全绿、真跑把指令原样输出。缺省 = 老客户端，不做这项检查。
    format: str | None = None
    #: 该示例**真实**走不走 JSON 渲染（与 `PreviewRequest.is_json` 同一契约）。
    #: 显式 Content-Type 会覆盖 `format`：`format=json` + CT=text/plain 时真跑
    #: 走文本，这里必须跟着走文本，否则守卫看错方向。缺省 = 按 format 推断。
    is_json: bool | None = None


class ValidateIssue(BaseModel):
    level: str  # error / warning
    code: str
    message: str
    #: 英文同义文案（可选）。空/缺省时前端回落 `message`（与 `description_en`
    #: 同一条约定）。带本次变量名/表达式的那类文案由后端直接给英文，因为
    #: 按键翻译会把细节丢掉（见 `errors.TemplateRenderError.message_en`）。
    message_en: str | None = None
    path: str | None = None
    # 行 / 列 / 区间：让前端编辑器能直接 setMarkers 高亮。
    # 1-based；None 表示该 issue 无法定位（默认会落在第 1 行）。
    # 当前主要给 JSON 解析失败用，其它静态校验先留空。
    line: int | None = None
    column: int | None = None
    end_line: int | None = None
    end_column: int | None = None


class ValidateResponse(BaseModel):
    ok: bool
    mode: str
    issues: list[ValidateIssue] = Field(default_factory=list)


class JsonDuplicatesRequest(BaseModel):
    #: 与 `ValidateRequest.template` 同一上限。数据银行的 Headers / 请求上下文
    #: 都是几十 KB 级；1MB 是滥用防线，不是正常路径。
    text: str = Field(..., max_length=1_000_000)


class JsonDuplicateKey(BaseModel):
    key: str
    #: 与 validate 同一 path 约定（根 `$` / 对象 `.key` / 数组 `[i]`）。
    path: str
    #: 1-based；定位到**最后**一次出现（解析保留的正是它）。缺失时前端只报键名。
    line: int | None = None
    column: int | None = None


class JsonDuplicatesResponse(BaseModel):
    #: False = 文本不是合法 JSON，重复键无法可靠提取。前端正常路径先
    #: `JSON.parse` 过，走到这里是两端解析口径差异的兜底，不当作错误。
    valid: bool
    duplicates: list[JsonDuplicateKey] = Field(default_factory=list)


class TryRequest(BaseModel):
    #: 表达式上限 64KB：正常表达式是几十字节，超长只可能是滥用。
    expression: str = Field(..., max_length=65_536)
    request: _RequestCtx = Field(default_factory=_RequestCtx)
    # 项目 id：让 `${vars.global.*}` 在 hover 预览里能取到值（变量表当前值，
    # 口径与实时预览一致 —— 三期起两者读同一张表、同一谓词）。
    # 缺省 = 不读变量，hover 里凡引用全局变量一律报未定义 —— 用户实测
    # 反馈"悬浮变量回显不了值"，根因就是这条路一直走 _build_ctx，从来没人喂过
    # vars.global。
    project_id: int | None = None
    # 接口 id，同 `PreviewRequest.api_id`（hover 回显 `${vars.interface.X}` 用）。
    # 与 project_id 同一条取数链路、同一个顶层位置。
    api_id: int | None = None


class TryResponse(BaseModel):
    ok: bool
    value: Any = None
    type: str | None = None
    error: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# resolve-vars：表单字段的批量变量解析
# ---------------------------------------------------------------------------

#: 单请求 item 数上限（裁定：防限流端点变 CPU 放大器的第一道闸）。
RESOLVE_VARS_MAX_ITEMS = 128
#: 单个 key 上限：前端把 key 当字段标识，不是内容。
RESOLVE_VARS_MAX_KEY = 128
#: 单段文本上限：与 `TryRequest.expression` 的 64KB 同档。
RESOLVE_VARS_MAX_TEXT = 65_536
#: 整批字符预算 sum(len(key)+len(text))：与 item cap 一起构成形状闸。
#: 注意（裁定 #8/#9 的实测证据）：**仅形状闸不封 CPU** —— 病态未闭合 `${`
#: 在引擎默认 1M rescan 预算下 128×2048 字符可耗 8.7s，所以整批渲染必须进
#: `off_loop.run_long`（长任务池），不能在事件循环里直跑。
RESOLVE_VARS_MAX_TOTAL_CHARS = 262_144


class ResolveVarsItem(BaseModel):
    """一个待解析字段：`key` 是字段标识（前端 map 的键），`text` 是原文。

    ``kind="json"`` 时 ``text`` 必须是合法 JSON 文本：后端按「解析 → 逐字符串
    叶子渲染 → 重新序列化」处理。**不能**把 JSON 当普通文本做字符串替换 ——
    变量值里的引号/反斜杠/换行会把整个 JSON 弄坏（渲染进 `"a"` 的值含 `"`
    就直接产生非法 JSON，而前端会把它当正文发出去）。
    """

    key: str = Field(..., min_length=1, max_length=RESOLVE_VARS_MAX_KEY)
    text: str = Field(..., max_length=RESOLVE_VARS_MAX_TEXT)
    kind: Literal["text", "json"] = "text"


class ResolveVarsRequest(BaseModel):
    project_id: int | None = None
    api_id: int | None = None
    items: list[ResolveVarsItem] = Field(..., min_length=1, max_length=RESOLVE_VARS_MAX_ITEMS)

    @model_validator(mode="after")
    def _check_unique_keys_and_budget(self) -> "ResolveVarsRequest":
        # 重复 key 会让前端 `{i["key"]: i}` map 歧义（后者静默覆盖前者）→ 422。
        keys = [item.key for item in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("items 中存在重复的 key")
        # 整批字符预算：128 项 × 各自 64KB 也可能堆出 8MB 文本，逐字段累计闸。
        total = sum(len(item.key) + len(item.text) for item in self.items)
        if total > RESOLVE_VARS_MAX_TOTAL_CHARS:
            raise ValueError(
                f"items 总字符数 {total} 超过预算 {RESOLVE_VARS_MAX_TOTAL_CHARS}"
            )
        return self


class ResolveVarsItemResult(BaseModel):
    """单项结果：失败 = `text=None` + missing/bad_expr/truncated（绝不部分渲染文本）。"""

    key: str
    text: str | None = None
    missing: list[str] = Field(default_factory=list)
    bad_expr: list[str] = Field(default_factory=list)
    truncated: bool = False


class ResolveVarsResponse(BaseModel):
    #: 恒 200：逐项给结果，失败项不抛错 —— 前端把 `text is null` 当字段级阻断。
    items: list[ResolveVarsItemResult]


def _render_one_sync(
    item: ResolveVarsItem, vars_ctx: dict[str, dict[str, Any]],
) -> ResolveVarsItemResult:
    """单项渲染：text 走 ``render_refs``，json 走解析→逐叶子→重序列化。"""
    if item.kind == "json":
        try:
            parsed = json.loads(item.text)
            rendered = render_json_leaves_detailed(parsed, vars_ctx)
        except RecursionError:
            # 6 万层 `[` 在 64KB 预算内可达；C 解析器先抛 RecursionError。
            return ResolveVarsItemResult(
                key=item.key, text=None, bad_expr=["(JSON too deep)"],
            )
        except ValueError:
            return ResolveVarsItemResult(
                key=item.key, text=None, bad_expr=["(invalid JSON)"],
            )
        if not rendered.ok:
            return ResolveVarsItemResult(
                key=item.key,
                text=None,
                missing=rendered.missing,
                bad_expr=rendered.bad_expr,
                truncated=rendered.truncated,
            )
        try:
            text = json.dumps(rendered.value, ensure_ascii=False, separators=(",", ":"))
        except RecursionError:
            return ResolveVarsItemResult(
                key=item.key, text=None, bad_expr=["(JSON too deep)"],
            )
        return ResolveVarsItemResult(key=item.key, text=text)
    result = render_refs(item.text, vars_ctx)
    return ResolveVarsItemResult(
        key=item.key,
        text=result.text,
        missing=result.missing,
        bad_expr=result.bad_expr,
        truncated=result.truncated,
    )


def _render_batch_sync(
    items: list[ResolveVarsItem], vars_ctx: dict[str, dict[str, Any]],
) -> list[ResolveVarsItemResult]:
    """整批渲染（**纯 CPU、无 DB** —— 给 off_loop 线程跑的形状）。

    复用单一真源：text 走 `render_refs`、json 走 `render_json_leaves_detailed`
    （两者共用同一份 `scan_placeholders_ex` / `validate_ref`）。不手写第二份
    词法器、不调 Jinja/引擎；失败时绝不部分渲染。
    """
    return [_render_one_sync(item, vars_ctx) for item in items]



# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _detect_mode(template: str, declared: str) -> str:
    """mode='auto' 时按"看起来像 JSON 就用 JSON 模式"。"""
    if declared in ("json", "text"):
        return declared
    # ⚠️ 用共享判据剥**前导不可见字符**，不是 `lstrip()`：
    # `lstrip()` 不认 BOM/零宽/软连字符 —— 带这些前缀的模板被判成 **text 模式** →
    # `/template/validate` 跳过 `json.loads` + `_walk_validate` → **编辑器一条红线都不画**，
    # 而引擎按 Content-Type 走的是 JSON 模式。同一枚硬币的第三处（另两处见
    # `engine.strip_leading_invisibles` 的说明）。
    stripped = strip_leading_invisibles(template or "")
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"
    return "text"


def _build_ctx(req: _RequestCtx, faker_locale: str | None = None) -> dict[str, Any]:
    """构造预览上下文。

        `faker_locale` 必须由调用方传**项目的** locale（`projects.faker_locale`）：
        真跑链路（`mock.py`）传的是它，而这里原先不传 → 回退到 `DEFAULT_LOCALE`。
        后果是 **en_US 项目的用户在预览里看到中文假数据、真跑却拿到英文**
        预览会对用户撒谎。
    """
    return build_default_context(**_ctx_payload(req, faker_locale))


def _ctx_payload(req: _RequestCtx, faker_locale: str | None = None) -> dict[str, Any]:
    """预览/试用的 ctx **原料** —— 全是普通数据，可跨进程传。

        ⚠️ 预览也要进**子进程**渲染：ctx 里是
        faker 命名空间 / `_RequestNs` 对象，跨不了进程；原料才能。
        单一真源：`_build_ctx` 从它派生，隔离路径也用它，不再手抄两份。
    """
    return dict(
        method=req.method,
        path=req.path,
        headers=req.headers,
        query=req.query,
        body=req.body,
        path_params=req.path_params,
        client_ip=req.client_ip,
        faker_locale=faker_locale,
        # 上游响应快照（0053）：这里给**默认值** None；带项目的预览/试用由
        # `_build_ctx_with_vars` 按模板引用加载项目内最近一次快照后覆盖它。
        # 但**必须显式给出**：`test_preview_ctx_payload_covers_build_default_context_signature`
        # 对签名做差集校验，漏了就说明"父/子 ctx 会一起静默少一个字段"。
        # 命名空间在 build_default_context 里恒存在（空映射），
        # `${upstream.api[1].body.x | default('N/A')}` 在无快照时能兜底渲染。
        upstream=None,
        # 预览的 CT 判定单独派生 strict ctx，body 保持非 strict。
        # 这里显式给默认值，签名差集守卫才不会把它判成"漏字段"。
        strict_http_effects=False,
    )


def _ctx_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return build_default_context(**payload)


# 模板里引用到的**两个**命名空间：`${vars.global.X}` 与 `${vars.interface.X}`。
# 与 `mock.py::_load_bank_vars` 的分桶正则刻意分开：那个只认 global（它服务的
# 是 mock 渲染链路），改它的返回形状会连带改动一条与预览无关的链路。
# 的落点裁决也正是「写在 template_tools.py 内部的私有函数里」。
_VARS_NS_RE = re.compile(
    r"""vars\s*\.\s*(global|interface)\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_]*)|\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*\])""",
)


def _referenced_vars_by_ns(template: str | None) -> dict[str, set[str]]:
    """模板引用到的变量名，**按命名空间分组**：``{"global": {...}, "interface": {...}}``。

        为什么必须分组：两个命名空间**允许同名**（唯一约束是
        `(project_id, api_key, name)` 三元，global 落 0 号槽、每个接口落自己的槽）。
        只回一个扁平的 set，读表时就分不清「模板要的 `itok` 该查 global 行还是
        本接口的 interface 行」——查错表的两种后果都不报错：global 查表命中接口行 =
        把别的接口的值当项目级渲染；反之 = `${vars.interface.x}` 永远判未定义，
        **而真跑却能渲染**（预览与真跑结论相反，用户按预览去"修"正确的模板）。
    """
    out: dict[str, set[str]] = {"global": set(), "interface": set()}
    if not template:
        return out
    # ⚠️ 用**引擎的**扫描器，不用正则：`\$\{(.*?)\}` 对
    # `"${" * k` 也是 O(n²)（每个起点都扫到串尾）—— 实测 16KB 364ms、64KB 5.9s，
    # 而这段在 preview/try 的 async 上下文里**同步**跑（冻事件循环）。
    # 引擎扫描器已有线性预算（见 `engine._scan_placeholders`），且顺带支持嵌套花括号
    # 与字符串里的 `}`（正则会把 `${vars.global.x if a else {'k': 1}}` 截断）。
    blocks, truncated = scan_placeholders_ex(template)
    if truncated:
        logger.warning("预览模板的占位符扫描被重扫预算截断，变量引用可能不全（长度 %d）",
                       len(template))
    for _s0, _e0, block in blocks:
        if block is None:
            continue
        for m in _VARS_NS_RE.finditer(block):
            name = m.group(2) or m.group(3)
            if name:
                out[m.group(1)].add(name)
    return out


async def _namespace_has_rows(
    session: AsyncSession, project_id: int, api_id: int | None
) -> bool:
    """变量表里这个命名空间**有没有行**（只要一位，不要名字也不要值）。

        谓词与上面两条读表**逐字相同**（项目级 ``api_id IS NULL`` / 接口级
        ``api_id == api_id``）：判据是"这个命名空间是不是空的"，谓词不一致就会拿
        别的接口的行去证明"我的接口级命名空间非空"，归因又指错方向。

        ⚠️ **不看值是否为 NULL**（只看"有没有行"）：真跑侧的命名空间把 NULL 行也算
        「有」（``mock._load_bank_vars`` 不过滤 NULL），普查要与它同口径 —— 否则
        「这个命名空间只有一行 NULL」时两侧归因又会相反（预览说"命名空间是空的、
        去试一试"，真跑说"没这个名字、可能是拼错了"），正是本次要消灭的那种分叉。
        （预览**喂值**时**同样不滤** NULL —— 裁决 P1-2：两侧统一到「NULL
        是一个值」，理由见 ``_build_ctx_with_vars`` 里那段注释。这里原先写的是
        "喂值跳过 NULL 行是另一回事，NULL 不是值" —— 那条语义已随该裁决作废，
        留着会让人以为喂值侧还滤着。守卫：``test_preview_null_value_matches_real_run``
        与 ``test_preview_census_counts_null_rows_as_present``。）

        只取一位而不是把名字都取回来：调用方（``errors._namespace_state``）要的是
        "空不空"，而这是**每敲一键都会调**的预览链路 —— ``LIMIT 1`` 与取回全部名字
        的代价差着数量级。

        读表失败按"不知道"（False）处理，与这里既有的降级口径一致：预览是辅助功能，
        不该因为一次读库失败就整块报错。
    """
    cond = (
        BankVariable.api_id.is_(None) if api_id is None
        else BankVariable.api_id == api_id
    )
    try:
        row = (
            await session.execute(
                select(BankVariable.id)
                .where(BankVariable.project_id == project_id, cond)
                .limit(1)
            )
        ).first()
    except Exception as e:  # noqa: BLE001 —— 同上，只损失归因精度
        logger.warning("探测命名空间是否有行失败（归因降级）：%s: %s", type(e).__name__, e)
        return False
    return row is not None


async def _project_global_headers(
    session: AsyncSession,
    user: Any,
    project_id: int | None,
    *,
    authorized: bool | None = None,
) -> dict[str, Any]:
    """读项目级全局响应头（真跑会先合它，再合示例头）。

        N8-2：预览原来只看示例头，于是
        「项目头 CT=application/json + 示例头 CT=text/plain」时真跑 500、预览 ok（假绿）；
        反过来（项目头 text/plain、示例无 CT）真跑 200、预览 500（假红）。
        读库失败一律降级成空 dict —— 预览是辅助功能，不该因一次读库失败整块报错。
    """
    if project_id is None:
        return {}
    # ⚠️ **成员闸**：`project_id` 是客户端传的。
    # 变量那条路径有 `_may_read_project_vars`，这里同样必须先过闸 ——
    # 否则非成员能借预览接口读到别人项目的响应头（虽然只用它推 is_json，
    # 泄漏量只有 1 bit，但口径必须一致，不能留越权面）。
    if authorized is None:
        authorized = await _may_read_project_vars(session, user, project_id)
    if not authorized:
        logger.warning("无权读取项目 %s 的全局响应头，预览按无头处理", project_id)
        return {}
    try:
        project = await session.get(Project, project_id)
        gh = getattr(project, "global_headers", None) if project else None
        return dict(gh) if isinstance(gh, dict) else {}
    except Exception:  # noqa: BLE001 —— 同 `_project_faker_locale` 的降级策略
        return {}


async def _project_faker_locale(session: AsyncSession, project_id: int | None) -> str | None:
    """读项目的 faker locale——**真跑链路用的就是它**（`mock.py` 传 `project.faker_locale`）。

        预览原先不传，回退到 `DEFAULT_LOCALE`，于是 en_US 项目的用户在预览里看到中文假数据、
        真跑却拿到英文：**预览对用户撒谎**。

        读库失败一律降级成 None（回退默认）：预览是编辑器的辅助功能，
        不该因为一次读库失败就整块报错——与本文件其它降级策略一致。
    """
    if project_id is None:
        return None
    try:
        project = await session.get(Project, project_id)
    except Exception:  # noqa: BLE001
        logger.warning("读项目 %s 的 faker_locale 失败，预览回退默认 locale", project_id)
        return None
    return getattr(project, "faker_locale", None) if project is not None else None


async def _build_ctx_with_vars(
    req: _RequestCtx, session: AsyncSession, user: Any,
    project_id: int | None, template: str,
    api_id: int | None = None,
    response_headers: Any | None = None,
    *,
    authorized: bool | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """构造预览上下文，把变量表里的**持久值**喂进 ``vars.global`` / ``vars.interface``。

        返回 ``(ctx, payload)``：`ctx` 给父进程（普查归因用），`payload` 是**可跨进程**的
        原料 —— 渲染在子进程里做，子进程用它重建 ctx。两者从同一份 payload 派生。

        **预览仍然不执行前置步骤** —— 每敲一个键就真打一次库既慢又有副作用。
        它喂的是变量表里的持久值，也就是真跑时被**本次请求期捕获**覆盖前的那个
        兜底值：与真跑**同源**，不是近似。

        上游响应快照（0053）是另一条**已有调用记录**的读取路径：模板/响应头里出现
        ``${upstream.api[...]}`` 时按项目内最近一次快照加载（空 session 语义），
        让预览与真跑对同一个已调用过的上游给出相同结果。它不执行任何上游调用，
        也不跨项目读取。

        ``api_id``：**两个命名空间各读各的表**。
        ``vars.global`` 只吃 ``api_id IS NULL`` 的行，``vars.interface`` 只吃
        ``api_id == api_id`` 的行。改动前这里只填 ``vars.global`` 且查询**没有任何
        scope 谓词**，后果是一对**结论相反**的谎：

        接口级值被当成全局值渲染（`${vars.global.itok}` 显示得出来，真跑取不到）；
        `${vars.interface.itok}` 在预览里恒判未定义（用户于是去"修"一个本来
          正确的模板），而真跑渲染得出。

        前端管道：``api_id`` 与 ``project_id`` **并列在请求体顶层**。不传 = 不读接口级（行为与改动前一致）。

        读表失败（脏数据 / DB 抖动）一律降级成"这个命名空间没有值"：
        预览是编辑器的辅助功能，不该因为一次读库失败就整块报错。

        顺带还会带回一份**命名空间普查**（``errors._VARS_CENSUS_KEY``）：读的是
        "引用到的名字"，所以「名字拼错」与「命名空间真的空」在这里长得一样，
        归因要靠这一位分开。
    """
    # locale 与真跑（mock.py 传 project.faker_locale）对齐，否则预览与真跑在
    # faker 函数上给出不同结果。它不敏感（授权闸本身也要读这一行）。
    payload = _ctx_payload(
        req, faker_locale=await _project_faker_locale(session, project_id)
    )
    if project_id is None:
        return _ctx_from_payload(payload), payload
    # ---- 授权闸：变量表里是**真值**。project_id 是客户端传的，不设闸就等于
    # 任何登录用户换一个数字就能读到**别的项目**的变量表 —— 那是实打实的
    # 跨项目信息泄露，与「变量表要成员才能看」（bank 路由 require_member）不一致。
    # 口径与变量列表读端一致：owner / member / 管理员 / 公开项目读权限全放行，
    # 其余一律降级成"没有变量"（**不报错**：预览是辅助功能，不该因为没权限
    # 就让用户连普通模板都预览不了；他也没有合法理由看到这份值）。
    if authorized is None:
        authorized = await _may_read_project_vars(session, user, project_id)
    if not authorized:
        logger.warning("无权读取项目 %s 的持久值，预览降级为无变量", project_id)
        return _ctx_from_payload(payload), payload
    # ---- 上游快照（0053）：预览/表达式试用与真跑同源 ----
    # 真跑在 mock.py 里 `load_snapshots` 后喂给 build_default_context；预览此前把
    # upstream 写死 None，于是"01 已有快照、02 真跑成功，但编辑器预览报未定义"。
    # 空 session_key 与"真跑未带 X-Mock-Session"同语义：读项目内最近一次快照。
    # 扫描/加载都必须 best-effort：辅助预览失败不能把编辑体验打成 500。
    # 权限闸沿用上面的 `_may_read_project_vars`（同一份项目可见性口径），
    # load_snapshots 自身再按 project_id 隔离，避免跨项目读快照。
    try:
        upstream_refs = refs_from_template(template) | refs_from_any(response_headers)
        if upstream_refs:
            # 与真跑（`mock.py` 同段注释）一致：必须用 SAVEPOINT。直接吞异常而
            # 不回滚的话，PG 上一条失败语句会让事务进入 aborted 状态，后面
            # `_project_global_headers` 再查库就抛 500 —— "降级为空 upstream" 不成立。
            # SAVEPOINT 只撤销这一条失败语句，不动外层事务与已加载的 ORM 对象。
            async with session.begin_nested():
                loaded = await load_snapshots(session, project_id, "", upstream_refs)
            if loaded.get("api") or loaded.get("example"):
                payload["upstream"] = loaded
    except Exception as e:  # noqa: BLE001 —— 快照辅助能力不拖垮预览
        logger.warning(
            "预览加载上游快照失败（按无快照继续）：project=%s %s: %.200s",
            project_id, type(e).__name__, e,
        )
    wanted_by_ns = _referenced_vars_by_ns(template)
    wanted = wanted_by_ns["global"]
    iface_wanted = wanted_by_ns["interface"]
    if not wanted and not iface_wanted:
        # 模板没引用任何 ${vars.*}：读了变量表也用不上，不做无用功
        return _ctx_from_payload(payload), payload
    # ---- ① 项目级：只能读 api_id IS NULL 的行 ----
    # ⚠️ 这道谓词是承重的：漏了它，接口级行会被当项目级值渲染（见 docstring）。
    # 口径与变量页**故意不同**（变量页用并集 `scope=='global' OR api_id IS NULL`，
    # 见 `bank.py::_project_scope_clause`）：差异只在脏行上显现，两族都不是脏数据的
    # 解法（解法在写入端，已落地）。改任何一侧前先读
    # `mock.py::_load_bank_vars` 里「分桶只认 api_id」那节。
    bank: dict[str, Any] = {}
    if wanted:
        try:
            rows = await session.execute(
                select(BankVariable.name, BankVariable.value).where(
                    BankVariable.project_id == project_id,
                    BankVariable.api_id.is_(None),
                    BankVariable.name.in_(sorted(wanted)),
                )
            )
            # ⚠️ **故意不滤 NULL**。NULL 行在真跑里**是一个值**
            # （`mock.py::_load_bank_vars` 的推导式不过滤，JSON 模板渲染出 `null`），
            # 而预览是它的**预测器** —— 滤掉就制造「预览报 undefined、真跑给 null」
            # 的分叉，正是本期（快照层退役）要消灭的那一类。原先这里是
            # `if value is None: continue`，理由是「零命中不是值」；那条语义**只对
            # 写入端成立**（捕获写回滤 None），而手动 CRUD 允许
            # `POST /bank-variables {"name":"x"}` 落 NULL 行 —— 读端跟着一条写入端
            # 自己都不遵守的规则走，才是真正的不一致。
            # 端到端对照（同一模板、两侧同值）见
            # `tests/test_preview_vars_read_table.py::test_preview_null_value_matches_real_run`。
            for name, value in rows.all():
                bank[name] = coerce_var_value(value)
        except Exception as e:  # noqa: BLE001 —— 读表失败只损失变量，不拖垮预览
            logger.warning("读取项目级变量当前值失败（预览无变量）：%s: %s",
                           type(e).__name__, e)
    # ---- ② 接口级：只读 api_id == 本接口 的行 ----
    # 没传 api_id（老前端 / hover 那条路）时**不读**：接口级变量的身份是
    # (api, name) 两元组，没有 api 就没有"该不该喂给它"可言；读全部接口的行会把
    # 别的接口的值渲染出来，比留空更坏（留空时 AI 判 undefined 是**正确**的）。
    iface_bank: dict[str, Any] = {}
    if api_id is not None and iface_wanted:
        try:
            rows = await session.execute(
                select(BankVariable.name, BankVariable.value).where(
                    BankVariable.project_id == project_id,
                    BankVariable.api_id == api_id,
                    BankVariable.name.in_(sorted(iface_wanted)),
                )
            )
            # 同上：不滤 NULL（接口级与项目级必须同判据，只改一侧等于把分叉挪个地方）
            for name, value in rows.all():
                iface_bank[name] = coerce_var_value(value)
        except Exception as e:  # noqa: BLE001 —— 同上，只损失变量
            logger.warning("读取接口级变量当前值失败（预览无变量）：%s: %s",
                           type(e).__name__, e)
    # ---- ③ 命名空间普查：只在「有名字没查到」时才多打一次探针 ----
    # 上面两步读的是**模板引用到的名字**，于是「名字拼错了」与「命名空间真的空」
    # 在 ctx 里长得一模一样 —— `friendly_undefined_error` 会把前者归因成后者
    # （「命名空间里没有任何变量，去点试一试」），而变量表里明明有一堆变量，
    # **试一试也变不出一个拼错的名字**（死循环指路）。普查这一位就是给归因用的，
    # 键与语义见 `errors._VARS_CENSUS_KEY`。
    #
    # 只在"引用的名字一个都没查到"时才探测：全查到了说明命名空间本来就非空，
    # 没有歧义 —— 而预览是每敲一键都会调的，白打一次库是实打实的成本。
    census: dict[str, bool] = {}
    if wanted and not bank:
        census["global"] = await _namespace_has_rows(session, project_id, None)
    if api_id is not None and iface_wanted and not iface_bank:
        census["interface"] = await _namespace_has_rows(session, project_id, api_id)
    # 变量表里一个都没查到时仍然给空命名空间，让 `friendly_undefined_error`
    # 走「还没记录到调用值，去点试一试」那句 —— 除非上面的普查说这个命名空间
    # 其实有行（那就是"名字对不上"而不是"空"）。
    if bank or iface_bank:
        vars_ctx: dict[str, Any] = {"global": {}, "interface": {}}
        if bank:
            vars_ctx["global"] = bank
        if iface_bank:
            vars_ctx["interface"] = iface_bank
        payload["vars"] = vars_ctx
    # ctx 从**同一份原料**派生（变量也走原料）—— 不再对 ctx 就地打补丁，
    # 否则父进程 ctx 与子进程重建的 ctx 会分叉（正是 `_ctx_payload` 要消灭的）。
    ctx = _ctx_from_payload(payload)
    if census:
        ctx[_VARS_CENSUS_KEY] = census
    return ctx, payload


async def _may_read_project_vars(session: AsyncSession, user: Any, project_id: int) -> bool:
    """调用方有资格读这个项目的**持久值**吗（与 require_member 同一口径）。

        名字保留 ``_may_read_project_vars``：它守的是 ``_build_ctx_with_vars`` 里读变量表**真值**的那条路径。
        一期返工给预览加了读变量表，而 project_id 来自**请求体**、
        没有 FastAPI 依赖能替它把关 —— 少了这道闸，换一个数字就能读到别的项目
        变量表里的真值。（覆盖它的用例：``tests/test_preview_vars_read_table.py``
        的两条 ``..._denies_non_member_...``。）

        自己实现而不复用 ``require_member``：那个是 FastAPI 依赖，要从 path 取
        project_id，而这里的 project_id 来自 **请求体**。判定规则逐条对齐 deps.py：
        管理员 / 公开项目 / owner / member 放行，其余 False。
        拿不到 user（理论上不会，preview 挂了 get_current_user）时**保守拒绝**。
    """
    if user is None or not hasattr(user, "id"):
        return False
    if getattr(user, "is_admin", False):
        return True
    project = await session.get(Project, project_id)
    if project is None:
        return False
    if getattr(project, "is_public", False):
        return True
    if project.owner_id == user.id:
        return True
    row = await session.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user.id,
        )
    )
    return row.scalar_one_or_none() is not None


def _err_dict(e: Exception) -> dict[str, Any]:
    """统一错误打包：模板异常 vs 普通异常。

    R2 红队 D3：message 必须脱敏——jinja 原生报错里会带服务端模块路径
    （如 app.template.context._RequestNs）与源码绝对路径，只保留 code 语义。
    """
    if isinstance(e, TemplateRenderError):
        out: dict[str, Any] = {
            "code": e.code, "message": _scrub_msg(e.message), "path": e.path,
        }
        # 只在有值时出现：老的响应形状不变（前端按「缺键回落中文」处理）。
        # ⚠️ 英文**同样要脱敏**：它可能是 `f"表达式求值失败：{e}"` 的对应句，
        #    里面带的是同一个 jinja/CPython 原文（含服务端路径）。
        if e.message_en:
            out["message_en"] = _scrub_msg(e.message_en)
        return out
    # 兜底：未知异常。`{类型名}: {原文}` 本身就是英文形态（CPython 消息是英文，
    # 我们自己的中文异常也会走到这里）—— 给同一个字符串当 message_en，
    # 英文界面至少不会因为「缺 message_en」而看起来像漏译。
    _text = f"{type(e).__name__}: {e}"
    return {
        "code": "internal_error",
        "message": _scrub_msg(_text),
        "message_en": _scrub_msg(_text),
        "path": None,
    }


_SCRUB_PATTERNS = (
    # 服务端模块路径：app.template.context._RequestNs → app.*
    (re.compile(r"app\.[A-Za-z0-9_.]+"), "app.*"),
    # 源码绝对路径：File "/srv/app/backend/..." → File <server-path>
    (re.compile(r'File "[^"]*"'), "File <server-path>"),
    (re.compile(r"/[\w\-.]+(?:/[\w\-.]+)+/backend/app/[\w/\-.]*"), "<server-path>"),
)


def _scrub_msg(message: str) -> str:
    """脱敏错误文案中的服务端路径/模块名（前端直接展示，不可泄露布局）。"""
    out = message or ""
    for pat, repl in _SCRUB_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _index_json_positions(text: str) -> dict[str, tuple[int, int]]:
    """扫描一段 JSON 文本，返回 ``{path: (line, column)}`` 索引。

    背景
    ----
    ``json.loads`` 返回的 Python 对象会丢失源码位置信息，
    导致 ``_walk_validate`` 报"$if 必须是字符串"时只能给前端一个 path
    （例如 ``$.v.$if``），Monaco 编辑器无法把 marker 精确画到那一行。

    这里手写一个非常小的 JSON 词法扫描器，**只**记录每个对象 key /
    数组元素在源码中的起始 ``(line, column)``，便于 ``_walk_validate``
    根据 path 查表填到 issue 上。

    设计取舍
    --------
    - **只做位置索引，不做语法校验**：前置假定 ``json.loads`` 已经成功，
      所以遇到不合法字符会保守 break，调用方拿不到位置时
      会自然回退到第 1 行第 1 列。
    - **不展开值，只走结构**：数字 / 布尔 / null 跳过到下一个分隔符即可，
      字符串识别 ``\\``  转义来正确找到结束 quote。
    - **path 命名约定与 ``_walk_validate`` 完全一致**：根用 ``$``，
      对象 key 用 ``.`` 拼接（包括 ``$if`` 等 ``$`` 前缀指令），
      数组元素用 ``[i]``。这样 walker 直接把 path 当索引查就行。
    - **记录的是 key 自身的位置而不是 value 的位置**：因为前端真正想
      高亮的是 ``"$if": 1`` 整行的开头，光指 value 体验更差。
    - 1-based line / column，和 ``json.JSONDecodeError`` 输出一致，
      也是 Monaco ``setMarkers`` 期望的坐标体系。
    """
    positions: dict[str, tuple[int, int]] = {"$": (1, 1)}
    n = len(text)
    # 用字典包成可变盒子，避免在内部函数里 nonlocal 一堆
    state = {"i": 0, "line": 1, "col": 1}

    def peek() -> str:
        return text[state["i"]] if state["i"] < n else ""

    def advance() -> str:
        ch = text[state["i"]]
        state["i"] += 1
        if ch == "\n":
            state["line"] += 1
            state["col"] = 1
        else:
            state["col"] += 1
        return ch

    def skip_ws() -> None:
        while state["i"] < n and text[state["i"]] in " \t\r\n":
            advance()

    def parse_string() -> str:
        # 调用前必须保证当前位置是 '"'，本函数会读完整段字符串包括末尾的 "
        assert peek() == '"'
        advance()  # 跳过开始的 "
        buf: list[str] = []
        while state["i"] < n:
            ch = advance()
            if ch == '"':
                return "".join(buf)
            if ch == "\\":
                if state["i"] >= n:
                    break
                esc = advance()
                # 仅识别常见 ASCII 转义，不识别的（含 \\uXXXX）直接保留原字面——
                # key 里很少出现复杂 unicode 转义，万一出现 path 对不上时
                # `_attach_pos` 会自然回退到祖先位置。
                mapping = {
                    '"': '"',
                    "\\": "\\",
                    "/": "/",
                    "b": "\b",
                    "f": "\f",
                    "n": "\n",
                    "r": "\r",
                    "t": "\t",
                }
                buf.append(mapping.get(esc, esc))
            else:
                buf.append(ch)
        return "".join(buf)

    def parse_value(path: str) -> None:
        skip_ws()
        ch = peek()
        if ch == "{":
            parse_object(path)
        elif ch == "[":
            parse_array(path)
        elif ch == '"':
            parse_string()
        else:
            # number / true / false / null：吃到下一个结构字符
            while state["i"] < n and text[state["i"]] not in ",}]\n\r\t ":
                advance()

    def parse_object(path: str) -> None:
        assert peek() == "{"
        advance()
        skip_ws()
        if peek() == "}":
            advance()
            return
        while state["i"] < n:
            skip_ws()
            if peek() != '"':
                return  # 损坏的输入，安全退出
            key_line, key_col = state["line"], state["col"]
            key = parse_string()
            child_path = f"{path}.{key}"
            positions[child_path] = (key_line, key_col)
            skip_ws()
            if peek() != ":":
                return
            advance()  # 跳过 :
            parse_value(child_path)
            skip_ws()
            if peek() == ",":
                advance()
                continue
            if peek() == "}":
                advance()
                return
            return

    def parse_array(path: str) -> None:
        assert peek() == "["
        advance()
        idx = 0
        skip_ws()
        if peek() == "]":
            advance()
            return
        while state["i"] < n:
            skip_ws()
            child_path = f"{path}[{idx}]"
            positions[child_path] = (state["line"], state["col"])
            parse_value(child_path)
            skip_ws()
            if peek() == ",":
                advance()
                idx += 1
                continue
            if peek() == "]":
                advance()
                return
            return

    try:
        parse_value("$")
    except Exception:
        # 任何意外都保守退出，已经收集的 positions 仍然可用
        pass
    return positions


def _attach_pos(
    issue: ValidateIssue,
    positions: dict[str, tuple[int, int]],
) -> ValidateIssue:
    """根据 issue.path 在 positions 索引里找一个最近祖先并补上 line/column。

    为什么找祖先：例如某个 issue 的 path 是 ``$.v.$switch[0].case``，
    但索引里只存了 ``$.v.$switch[0]``——此时一路回退到能找到的最长前缀，
    让 Monaco 至少能把高亮画到分支的起始位置。
    """
    if issue.line is not None or not issue.path:
        return issue
    path = issue.path
    while path:
        if path in positions:
            line, col = positions[path]
            issue.line = line
            issue.column = col
            return issue
        # 回退到上一级：删掉最后一段 .xxx 或 [n]
        cut = max(path.rfind("."), path.rfind("["))
        if cut <= 0:
            break
        path = path[:cut]
    return issue


# ---------------------------------------------------------------------------
# 端点实现
# ---------------------------------------------------------------------------

async def _release_db_before_render(session: AsyncSession) -> None:
    """渲染前把 DB 连接还给池子。

        `run_render` 可能排队 3s + 执行 15s（见 `render_pool` / `render_isolated`），
        而 SQLAlchemy 的 autobegin 会把连接占到 session 关闭。连接池只有 5+10：
        15 个在途预览就能把全站 DB 接口一起拖住（实测轮询接口 p95 749ms /
        max 2359ms）。预览/试运行的取数已经结束，后面不再用 session，先关掉。

        关闭失败不打断预览：它只是辅助功能；连接会在请求结束的依赖清理里再关一次
        （`AsyncSession.close()` 幂等）。
    """
    try:
        await session.close()
    except Exception as e:  # noqa: BLE001 —— 辅助功能，不因清理失败而整块报错
        logger.warning(
            "渲染前释放 DB 连接失败（继续渲染）：%s: %s", type(e).__name__, e
        )


#: 格式 → Content-Type（与 `mock.py` 内 `_RESP_FORMAT_TO_CT` 同口径）。
#: 那份是函数内局部变量、导不出来，这里独立一份；两处若改需同步（有测试守着）。
_PREVIEW_RESP_FORMAT_TO_CT = {
    "json": "application/json",
    "xml": "application/xml",
    "html": "text/html",
    "text": "text/plain",
}


def _is_json_from_response_headers(
    project_headers: dict[str, Any] | None,
    example_headers: dict[str, Any] | None,
    ctx: dict,
) -> bool | None:
    """按**真跑同一套规则**推算 is_json；算不出返回 None。

        真跑口径（`mock.py`）：
        先放**项目级**全局头（`_header_ok` 后 `str(v)` **原样**，**不渲染**
          手册 §"项目级全局头不渲染"明写）；
        再放**示例头**（同名覆盖；渲染与否由 `_header_render_plan` 的 known-gate 决定）；
        `_pick_content_type` 取插入顺序里的**第一个** Content-Type；
        值不可用（CR/LF、非 latin-1、超长）时该头被丢弃；
        空串回落 `application/json`。

        N9-1/N9-2/N9-3：
        项目头**不能**走 `_header_render_plan`/`render_text`（否则 `${...}` 会被渲染，
          与手册和真跑相反）；
        值侧闸（`_header_value_ok`）两条路径都要过；
        预览侧没有真跑的 `_HEADER_SCAN_WORK_BUDGET`，这里要自带预算，
          否则 64 条 64KB 病态 CT 能跑 18s（超过 10s 硬超时，占满渲染池）。
    """
    from app.routers.mock import (  # 局部导入避免循环依赖
        _HEADER_SCAN_WORK_BUDGET,
        _header_ok,
        _header_render_plan,
        _header_value_ok,
    )

    budget = _HEADER_SCAN_WORK_BUDGET
    candidates: list[tuple[str, str]] = []   # (key, 原文)

    for k, v in (project_headers or {}).items():
        if str(k).lower() != "content-type":
            continue
        raw = "" if v is None else str(v)
        if not _header_ok(str(k), raw, "<项目级>") or not _header_value_ok(str(k), raw, 0):
            continue
        candidates.append((str(k), raw))     # 项目头：原文，不渲染
        break

    if not candidates:
        for k, v in (example_headers or {}).items():
            if str(k).lower() != "content-type":
                continue
            if isinstance(v, dict):
                if v.get("enabled") is False:
                    continue
                v = v.get("value", "")
            raw = "" if v is None else str(v)
            plan, work = _header_render_plan(raw, 0, str(k))
            budget -= work
            if budget <= 0 or plan is None:
                break
            rendered, needs_render = plan
            if needs_render:
                from app.template import render_text

                try:
                    rendered = render_text(raw, ctx)
                except TemplateEffectError:
                    # CT 判定是 strict 路径：http_require 失败与
                    # strict 下 http_try.ok=false 必须让 preview 返回 ok=false，
                    # 不能像普通渲染失败那样按原文回落。
                    raise
                except Exception:  # noqa: BLE001 —— 渲染失败按原文（与真跑 §6.2 一致）
                    rendered = raw
            if not _header_value_ok(str(k), rendered, 0):
                continue
            candidates.append((str(k), rendered))
            break

    if not candidates:
        return None
    _k, ct_value = candidates[0]
    ct = ct_value or "application/json"
    return ct.split(";", 1)[0].strip().lower() == "application/json"



def _render_preview_sync(
    template: str,
    ctx: dict,
    mode: str,
    declared_mode: str,
    is_json: bool | None = None,
    fmt: str | None = None,
    response_headers: dict[str, Any] | None = None,
    project_headers: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """预览的同步渲染（返回 `(输出, 实际模式)`）—— **要丢线程池**，见调用点。

        ⚠️ 抽成独立函数是为了能 `asyncio.to_thread` 它：
        渲染是同步 CPU 密集的，直接在 async 端点里跑会把**整个事件循环**占住
        编辑器实时预览吃的是任意用户输入（粘一份大模板进去），同样会卡住所有用户。
    """
    # asset 格式：真跑**不渲染**、直接严格解析。
    # 预览必须同语义，否则 `asset:${1+1}` 会预览成 `asset:2`（绿）而真跑 500。
    # ⚠️ 必须用**归一化后**的 fmt 比较：真跑侧
    # `fmt == "asset"` 在 `_normalized_resp_format` 之后；这里原来拿**原始**
    # fmt 比较，`fmt=" ASSET "` 预览早退不触发 → 占位符被渲染（假绿），真跑
    # 归一化后命中 asset → parse 失败 500 —— 同一请求预览绿、真跑 500。
    if _normalized_resp_format(fmt) == "asset":
        from app.services.asset_refs import parse_asset_ref

        # ⚠️ 空 body 必须短路：真跑里
        # `if not raw_body: body_out = ""` 在 asset 解析**之前**，
        # 所以空 body 是 200 空体 + application/json，而不是 invalid_asset_body。
        if not template:
            return template, "asset"
        try:
            parse_asset_ref(template)
        except ValueError as e:
            # 英文同义体：`str(e)` 是规格 §9 的中文原文，
            # 不能翻；英文只走 message_en。未知来源的 ValueError 用兜底句。
            raise TemplateRenderError(
                "invalid_asset_body",
                str(e),
                message_en=(
                    getattr(e, "en", "")
                    or "The asset reference in this template is invalid"
                ),
            ) from e
        return template, "asset"

    # 有原始响应头时，**由后端按真跑同款规则**推算 is_json，
    # 覆盖前端传来的估算值（前端看不到模板渲染结果/空串回落/项目级头）。
    if response_headers is not None or project_headers is not None:
        # preview 必须用**两个 ctx** —— CT 判定用 strict，
        # body 继续用非 strict。strict 只影响 http_try 失败的行为，
        # body 的 http_get/http_post/http_request None 契约不受影响。
        from app.template.functions.http_fns import wrap_strict_http_effects

        ct_ctx = wrap_strict_http_effects(ctx)
        derived = _is_json_from_response_headers(project_headers, response_headers, ct_ctx)
        if derived is not None:
            # 响应头里的 CT 是**真跑的事实源**，优先于调用方的估算值。
            is_json = derived
        elif fmt and is_json is None:
            # 没有可用的 CT 时，真跑按 `response_format` 派发 Content-Type
            # （`_RESP_FORMAT_TO_CT`），这里同口径回落。
            #
            # ⚠️ 只在调用方**没给** `is_json` 时回落：
            # `PreviewRequest.is_json` 的契约是「传了就以它为准」，而 `fmt` 只是
            # 它的**原料**（前端 `effectiveIsJson` = 显式 CT 否则按格式派发）。
            # 原来这里无条件用 `fmt` 盖掉显式值 → `is_json=false + format=json`
            # 预览按 JSON 跑，而校验（`_validate_sync`）按文本报错、真跑按 CT
            # 拒绝 —— 同一份请求三个结论。响应头仍然优先：那是真跑的唯一事实源。
            ct = _PREVIEW_RESP_FORMAT_TO_CT.get(_normalized_resp_format(fmt), "application/json")
            is_json = ct.split(";", 1)[0].strip().lower() == "application/json"

    # ⚠️ P2/P3：`is_json` 没定论且 `fmt` 能派发出**非
    # JSON** CT 时，真跑（CT 派发）会走文本模式、由指令守卫拦下「JSON 形状 +
    # 指令键」；预览原来仍按 mode 嗅探走 JSON 渲染返回 OK —— 预览绿、真跑
    # 500（P2/P3 实测三种形状：数组、占位符键、JSON 转义指令键）。这里把
    # 「fmt 派发为非 JSON」视同 is_json=False，让预览与真跑同一条入口
    # （`render_body_with_fallback(is_json_mode=False)`）。fmt 缺省/未知/asset
    # 时不插手（真跑对它们按 JSON 兜底或不渲染，由各自路径负责）。
    if is_json is None and fmt:
        fmt_ct = _PREVIEW_RESP_FORMAT_TO_CT.get(_normalized_resp_format(fmt))
        if fmt_ct is not None and fmt_ct.split(";", 1)[0].strip().lower() != "application/json":
            is_json = False

    # 示例真实格式优先：真跑按 Content-Type 决定 is_json_mode，
    # 这里必须用同一个事实源，否则「JSON 示例 + 不以 { 开头的 body」会预览 ok、真跑 500。
    if is_json is True:
        # 真跑语义：先按 JSON 渲染；失败时交给 `render_body_with_fallback`
        # 走同一条回退链（含指令键守卫）。
        # 这样 `mode` 也准确：JSON 渲染成功 = "json"，回退成功 = "text"。
        try:
            return render_json(template, ctx), "json"
        except TemplateRenderError as e:
            # ⚠️ 判据是**前缀** `json_` 而不是等值 `json_parse_error`（对抗
            # ）：`json_ast` 早把解析失败细分成 `json_expecting_value` 等 10 个
            # code，写成等值会让预览在「纯文本 body + JSON 示例」上直接抛细分错，
            # 而真跑（`mock.py` 里已是 `startswith("json_")`）回退文本模式返回 200 ——
            # 同一段模板预览红、真跑绿。与 `render_body_with_fallback` 同口径。
            if not e.code.startswith("json_"):
                raise
            from app.routers.mock import render_body_with_fallback  # 局部导入避免循环依赖

            return render_body_with_fallback(template, ctx, is_json_mode=True), "text"
    if is_json is False:
        # ⚠️ 必须走真跑同一个函数（2026-11 用户实测）：格式切成 XML/HTML/文本时，
        # 文本插值不认识 `$if/$then`，会先对**未命中的分支**里的占位符求值
        # （报一个误导性的「变量未定义」），命中时则把指令键原样发出去。
        # `render_body_with_fallback(..., is_json_mode=False)` 在同一处入口拦下
        # 「JSON 形状 + 指令键」，预览与真跑共用判据，不会再出现预览绿、真跑 500。
        from app.routers.mock import render_body_with_fallback  # 局部导入避免循环依赖

        return render_body_with_fallback(template, ctx, is_json_mode=False), "text"
    if mode == "json":
        try:
            return render_json(template, ctx), mode
        except TemplateRenderError as e:
            # auto 模式下：声明 json 但实际不是，回退文本，便于排查。
            #
            # ⚠️ **必须走真跑同一条回退链**：
            # 原来这里直接 `render_text`，比真跑少了 `render_body_with_fallback` 里的
            # 「指令键泄漏守卫」（`_template_has_directive_key`）和不可见字符处理 →
            # 出现「预览 ok、真跑 500」的分歧：
            #   `{"a": ${1}, "$if": "false", "$then": {...}}`、`\ufeff{"a": 1}` 都是
            #   preview 返回 ok + 输出合法 JSON，而真跑 500。
            # ⚠️ 判据是**前缀** `json_` 而不是等值 `json_parse_error`：
            # `mode=json` 且调用方省略 `format/is_json` 时，`render_json` 抛的是
            # `json_missing_comma` 等细分 code，等值判据不命中 → 预览直接抛错，
            # 而真跑（`render_body_with_fallback`）回退文本模式返回 200 —— 同一模板
            # 预览红、真跑绿。`is_json=True` 分支（上方）与 `mock.py` 都已是前缀口径。
            if e.code.startswith("json_") and declared_mode == "auto":
                from app.routers.mock import render_body_with_fallback  # 局部导入避免循环依赖

                return render_body_with_fallback(template, ctx, is_json_mode=True), "text"
            raise
    # 走到这里只剩「显式/自动判定的文本模式」：同样必须过真跑的守卫。
    from app.routers.mock import render_body_with_fallback  # 局部导入避免循环依赖

    return render_body_with_fallback(template, ctx, is_json_mode=False), mode

@router.post("/preview", response_model=PreviewResponse)
async def preview(
    payload: PreviewRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
    _rl: None = Depends(template_rate_limit),
) -> PreviewResponse:
    """渲染一段模板。前端编辑器实时预览用。

    传 ``project_id`` 时会把变量表里的项目级持久值喂进 ``${vars.global.*}``
    （仍**不执行**前置步骤）。``project_id`` 是客户端传的：变量表里是**真值**，
    所以读之前必须过成员闸（见 ``_may_read_project_vars``），否则换个数字就能读
    到别的项目的变量。
    传 ``api_id`` 时另把**该接口**的接口级持久值喂进 ``${vars.interface.*}``
    （两个命名空间各读各的表，见 ``_build_ctx_with_vars``）。
    模板/响应头引用 ``${upstream.*}`` 时，按项目内最近一次成功快照加载
    （等同真跑未带 ``X-Mock-Session`` 的语义；仍**不执行**上游调用）。
    """
    mode = _detect_mode(payload.template, payload.mode)
    authorized: bool | None = None
    if payload.project_id is not None:
        authorized = await _may_read_project_vars(session, user, payload.project_id)
    ctx, ctx_payload = await _build_ctx_with_vars(
        payload.request, session, user, payload.project_id, payload.template,
        payload.api_id, payload.response_headers,
        authorized=authorized,
    )
    # 合并响应头：**项目级先、示例头覆盖同名**（与真跑 `final_headers` 构建顺序一致）。
    # `_pick_content_type` 取插入顺序里的**第一个** CT，顺序必须一样。
    project_headers: dict[str, Any] = {}
    if payload.project_id is not None:
        project_headers = await _project_global_headers(
            session, user, payload.project_id, authorized=authorized,
        )

    # 取数结束：渲染可能排队/执行十几秒，别让一条 DB 连接陪跑（并发实测）。
    await _release_db_before_render(session)
    try:
        # ⚠️ **在子进程里渲染**：预览吃的是任意用户输入，
        # 而 `run_render` 只是线程池 —— 线程杀不掉。`${10**100000000}` 这类单步计算
        # 会在一次 C 调用里占住 GIL 数分钟，**所有用户**一起卡。进程边界才有硬超时。
        output, mode = await run_render(
            render_isolated,
            {
                "op": "preview",
                "template": payload.template,
                "mode": mode,
                "declared_mode": payload.mode,
                "is_json": payload.is_json,
                "format": payload.format,
                "response_headers": payload.response_headers,
                "project_headers": project_headers,
                "ctx": ctx_payload,
                # 普查是**父进程**的归因元数据（不是渲染输入），单独带过去。
                "census": ctx.get(_VARS_CENSUS_KEY),
            },
            template_size=len(payload.template or ""),
            pool="tool",
        )
    except Exception as e:  # noqa: BLE001 - 预览要把所有错误返回给前端
        return PreviewResponse(ok=False, mode=mode, error=_err_dict(e))
    return PreviewResponse(ok=True, mode=mode, output=output)


def _duplicate_keys_of(node: Any) -> list[str]:
    """一个对象节点里重复出现的键（去重、保持首次重复顺序）。

    `DuplicateKeyDict` 在**解析层**记录证据（含重复次数），这里只负责把
    "哪些键算重复"定成唯一口径：`/template/validate` 与 `/json-duplicates`
    都走它，避免两份提取逻辑漂移。
    """
    return list(dict.fromkeys(getattr(node, "duplicate_keys", None) or ()))


def _report_duplicate_keys(
    node: Any, path: str, issues: list[ValidateIssue]
) -> None:
    """把 `_DuplicateKeyDict` 记录的重复键报成 warning（每个键一条）。

    `$set` 的值是 {变量名: 表达式}，walk 只递归它的**值**（变量名不是模板键），
    所以那条路径要单独调用本函数 —— 否则 `{"$set": {"v": 1, "v": 2}}` 里的
    重复变量名会被漏掉。
    """
    for key in _duplicate_keys_of(node):
        issues.append(ValidateIssue(
            level="warning",
            code="json_duplicate_key",
            message=(
                f"同一对象内重复的键 `{key}`：JSON 解析只保留最后一个，"
                "前面的值不会生效"
            ),
            message_en=(
                f"Duplicate key `{key}` in the same object: JSON parsing keeps "
                "only the last value, so earlier ones have no effect"
            ),
            path=f"{path}.{key}",
        ))


def _collect_duplicate_keys(
    node: Any, path: str, out: list[tuple[str, str]]
) -> None:
    """递归收集**纯 JSON** 树里的重复键，产出 `(key, path)`。

    与 `_walk_validate` 刻意分开：后者带模板语义（`$set` 只走值、指令键
    有特殊规则），而数据银行的 Headers / 请求上下文是纯 JSON —— `$set`
    在那里只是一个普通键，按普通对象处理才对。判据本身
    （`DuplicateKeyDict.duplicate_keys` / `_duplicate_keys_of`）两边共用。
    """
    if isinstance(node, dict):
        for key in _duplicate_keys_of(node):
            out.append((key, f"{path}.{key}"))
        for key, value in node.items():
            _collect_duplicate_keys(value, f"{path}.{key}", out)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _collect_duplicate_keys(value, f"{path}[{i}]", out)


def _walk_validate(
    node: Any, path: str, issues: list[ValidateIssue], *, _in_switch_branch: bool = False
) -> None:
    """递归校验 JSON 模板里的指令用法。仅做"形状对不对"，不真求值。

    `_in_switch_branch`：这个节点是不是 `$switch` 数组里的一个分支。只为放过
    `{"$else": ...}`（分支里合法），不对外暴露。

    issue.path 命名约定（必须和 ``_index_json_positions`` 完全一致）：
    根用 ``$``，对象 key 用 ``.`` 拼接（包含 ``$if`` 这种 ``$`` 前缀指令），
    数组元素用 ``[i]``。这样 ``_attach_pos`` 才能用 path 反查到源码位置。
    """
    if isinstance(node, str):
        # 字符串里的 `${faker.<name>}`（没跟调用/下标）在引擎里会报
        # `method_not_called` / `unknown_faker_member` —— 静态侧同口径
        for _s, _e, _expr in _scan_placeholders(node):
            if _expr is None:
                continue
            _member = find_bare_member_use(_expr)
            if _member:
                issues.append(
                    ValidateIssue(
                        level="error",
                        code="faker_member_not_called",
                        message=(
                            f"`faker.{_member}` 是方法，要写成 `${{faker.{_member}()}}`；"
                            "名字不存在时同样在这里报"
                        ),
                        message_en=(
                            f"`faker.{_member}` is a method — write it as "
                            f"`${{faker.{_member}()}}`; a name that does not exist "
                            "is reported here too"
                        ),
                        path=path,
                    )
                )
            # 表达式语法错（引擎抛 template_syntax_error）：只编译不求值，sound
            _syn = find_syntax_error(_expr)
            if _syn:
                _syn_zh, _syn_en = _syn
                issues.append(
                    ValidateIssue(
                        level="error",
                        code="expression_syntax",
                        # `find_syntax_error` 的中文半已是完整句（自带「表达式语法错误：」
                        # 框架），再套一层旧模板会重复；英文半是 Jinja 原文，直接随附。
                        message=_syn_zh,
                        message_en=_syn_en,
                        path=path,
                    )
                )
        return
    if isinstance(node, dict):
        from app.services.ai_assist import _dropping_directive

        # 同一对象内重复键：`json.loads` 已静默合并（后者覆盖前者），前几处是
        # 死内容。只有 `_validate_sync` 用 `_DuplicateKeyDict` 解析时才有这个属性；
        # 直接传普通 dict 的调用方（含测试）天然不报。warning 而非 error：JSON
        # 语法合法（RFC 8259 只说对象名 SHOULD 唯一），不该拦保存/运行。
        _report_duplicate_keys(node, path, issues)

        # ⚠️ 这两条**必须在 `$raw` 早退之前**：引擎的
        # `_reject_unknown_dollar_keys` 跑在 `$raw` 短路**之前**，所以 `$raw` 并列时
        # 未知指令键照样让引擎 500（实测 `{"$raw": 1, "$sst": 2}` → 500 unknown_directive、
        # `{"$raw": 1, "$repeat": 3}` → 500）。上一轮把早退挪到最前面时把这两条一起跳过了
        # —— 等于拿 3 条误报换 2 条漏判，而漏的恰好是**引擎会 500** 的形态。
        # 这两条只看**本节点自己的键**，与 `$raw` 无关；形状类判据才该放在早退之后。
        for _k in node:
            # `$repeat` 有专门规则（`repeat_misplaced`），别报两条
            if _k == "$repeat":
                continue
            if looks_like_directive_typo(_k):
                issues.append(
                    ValidateIssue(
                        level="error",
                        code="unknown_directive",
                        message=(
                            f"未知指令 {_k!r}（像是指令名的笔误）。支持："
                            "$if / $then / $else / $set / $switch / $raw"
                        ),
                        message_en=(
                            f"Unknown directive {_k!r} (looks like a misspelled "
                            "directive name). Supported: "
                            "$if / $then / $else / $set / $switch / $raw"
                        ),
                        path=f"{path}.{_k}",
                    )
                )
        if "$repeat" in node:
            issues.append(
                ValidateIssue(
                    level="error",
                    code="repeat_misplaced",
                    message='$repeat 不能作为对象 key 使用；请改写为数组首元素 "${repeat(...)}"',
                    message_en=(
                        '$repeat cannot be used as an object key; rewrite it as the '
                        'first array element "${repeat(...)}"'
                    ),
                    path=f"{path}.$repeat",
                )
            )
        # ⚠️ 这一段必须放在 dict 分支**最前面**：
        # `$raw` 与别的指令并列时，引擎**一律忽略后者**（实测 `{"$raw": 1, "$switch": 5}`
        # → `1`、`{"$raw": 1, "$set": 5}` → `1`，全部 200）—— 所以那些形状判据全是**死判据**，
        # （三个扫描器都 `if "$raw" in node: return None`），validate 侧一直落后 →
        # 同一模板两侧口径分歧、而引擎 200。
        # 指令与兄弟键并列 → 兄弟被静默丢掉
        _drop = _dropping_directive(node)
        if _drop is not None:
            _extra = [k for k in node if not str(k).startswith("$")]
            if _extra:
                _names = "、".join(f"`{k}`" for k in _extra[:3])
                issues.append(ValidateIssue(
                    level="error", code="sibling_key_dropped",
                    message=(
                        f"指令与普通键并列（{_names}）：引擎遇到 `{_drop}` 会**直接返回它的"
                        "结果**，同一对象里的其它键被静默丢掉且不报错"
                    ),
                    message_en=(
                        f"A directive sits next to ordinary keys ({_names}): on seeing "
                        f"`{_drop}` the engine **returns its result immediately**, and "
                        "the other keys in the same object are silently dropped "
                        "without any error"
                    ),
                    path=path,
                ))
            if _drop == "$raw":
                # ⚠️ `$raw` 的**兄弟子树整个不求值**（引擎立刻返回 `$raw` 的值）——
                # 别再往下走：lint 侧早就是这么做的
                # （`_find_orphan_branch_keys` / `_find_set_not_first` 都 `return None`），
                # 而 validate 还在走，于是同一模板 **lint 说 A、validate 说 B**，
                # 而引擎 200 —— 编辑器为一份能跑的模板画红线。
                return
        # ⚠️ 这三条都必须是**节点级浅判据**，不能调 lint 侧那几个**递归**扫描器：
        # 递归版返回的是"整棵树里第一个命中"，没有位置信息 —— 在每个节点上调用它，
        # 会得到**重复上报**且 `path` 全指向根（我自己先写错了一版，实测报出
        # `$.$else` 与 `$.$switch[0].$then.$else` 两条同指一个缺陷）。
        if not _in_switch_branch:
            if "$then" in node and "$if" not in node:
                issues.append(ValidateIssue(
                    level="error", code="orphan_branch_key",
                    message=(
                        "`$then` 孤零零出现（这个对象里没有 `$if`）：引擎把它当未知指令"
                        "**直接跳过**，不报错也不生效（`{\"$then\": ...}` 单独出现时"
                        "整个对象渲染成 `{}`）"
                    ),
                    message_en=(
                        "`$then` appears on its own (this object has no `$if`): the "
                        "engine treats it as an unknown directive and **skips it**, "
                        "with no error and no effect (when `{\"$then\": ...}` appears "
                        "alone, the whole object renders as `{}`)"
                    ),
                    path=f"{path}.$then",
                ))
            elif (
                "$else" in node
                and "$if" not in node
                and not isinstance(node.get("$switch"), list)
            ):
                issues.append(ValidateIssue(
                    level="error", code="orphan_branch_key",
                    message=(
                        "`$else` 孤零零出现（这个对象里没有 `$if` / `$switch`）：引擎把它"
                        "当未知指令**直接跳过**，不报错也不生效"
                    ),
                    message_en=(
                        "`$else` appears on its own (this object has no `$if` / "
                        "`$switch`): the engine treats it as an unknown directive and "
                        "**skips it**, with no error and no effect"
                    ),
                    path=f"{path}.$else",
                ))
        # ⚠️ 分支里的 `$set` **无论排第几都不生效**：
        # `_eval_object` 只处理对象节点，而 `$switch` 的分支 dict 由 `_eval_switch`
        # 直接读 `br["$if"]` / `br.get("$then")`，**从不经过** `_eval_object` ——
        # 所以分支里的 `$set` 一次都不会执行（`{"$switch": [{"$set": {...}, "$if": ...}]}`
        # 里 `${变量}` 会报未定义；若不引用它则连错都没有，`$set` 里的副作用也白写）。
        # 而且下面那条 `set_not_first` 给出的修法（"挪到第一个键"）在分支里**照做也没用**。
        if _in_switch_branch and "$set" in node:
            issues.append(ValidateIssue(
                level="error", code="set_in_switch_branch",
                message=(
                    "`$switch` 的分支里写 `$set` 不会生效（分支对象不参与局部变量声明，"
                    "与排在第几个键无关）：要声明变量请写进分支的 `$then` 里"
                ),
                message_en=(
                    "`$set` inside a `$switch` branch has no effect (branch objects "
                    "do not take part in local variable declarations, regardless of "
                    "key order): to declare a variable, put it inside the branch's "
                    "`$then`"
                ),
                path=f"{path}.$set",
            ))
        _keys = list(node)
        # 分支里的 `$set` 上面已单独报过（那条更准）—— 别再叠一条 `set_not_first`：
        # 同一个缺陷报两条，前端画两个重叠 marker。
        if "$set" in _keys and _keys[0] != "$set" and not (
            _in_switch_branch and "$set" in node
        ):
            issues.append(ValidateIssue(
                level="error", code="set_not_first",
                message=(
                    f"`$set` 不是第一个键（第一个是 `{_keys[0]}`）：引擎只在 `$set` 是"
                    "**第一个键**时才声明局部变量，否则静默忽略它"
                ),
                message_en=(
                    f"`$set` is not the first key (the first is `{_keys[0]}`): the "
                    "engine declares local variables only when `$set` is the **first "
                    "key**, otherwise it silently ignores it"
                ),
                path=f"{path}.$set",
            ))
        # ⚠️ **条件串**（`$if` / `$switch[].$if` 的值）是**裸表达式**、没有 `${}`，
        # 所以字符串节点那条扫描覆盖不到它们。而它们同样会因裸 `faker.<方法>` 报错
        # （条件位置走 `bool(包装对象)` —— 引擎侧已补 `__bool__` 让它大声）
        # 或语法错。`{"$if": "faker.nosuchmember", ...}` 三处全放行。
        # ⚠️ **只收这个节点自己的 `$if`**：
        # `$switch` 各分支的条件由**分支级**递归去查（`path` 是
        # `$.$switch[i].$if`，前端能精确定位）；这里再收一遍会用 `$.$if` 这个
        # **指不到任何位置**的路径重复上报同一条。
        # 备忘：`faker_member_not_called` 这一支的英文
        # 曾用「f-string 守卫对孪生半没法比较」当理由选择拼接写法 —— 那条理由是错的
        # （守卫归一化后能比，且现已覆盖 `+` 拼接）。这里保持 f-string（可读性更好），
        # 配对由 `test_english_keeps_the_same_interpolations` 实际守着。
        #
        # ⚠️ `$raw` 在同一个对象里时，引擎**立刻返回 `$raw` 的值**、根本不会看 `$if`
        # （实测 `{"$raw": 1, "$if": "1 == == 2"}` → `1`，200）—— 扫这个死条件是误报，
        # 而且 lint 侧的 `_iter_if_conditions` 早就跳过了 `$raw` 节点（两侧口径要一致）。
        _conds = (
            [node["$if"]]
            if isinstance(node.get("$if"), str) and "$raw" not in node
            else []
        )
        for _cond in _conds:
            _cm = find_bare_member_use(_cond)
            if _cm:
                issues.append(ValidateIssue(
                    level="error", code="faker_member_not_called",
                    message=f"条件里的 `faker.{_cm}` 少了调用（写成 `faker.{_cm}()`）",
                    message_en=(
                        f"`faker.{_cm}` in the condition is missing its call "
                        f"(write it as `faker.{_cm}()`)"
                    ),
                    path=f"{path}.$if",
                ))
            _csyn = find_syntax_error(_cond)
            if _csyn:
                _csyn_zh, _csyn_en = _csyn
                issues.append(ValidateIssue(
                    level="error", code="expression_syntax",
                    # 中文半已自带「表达式语法错误：」框架，这里只补「条件」限定词
                    # （旧文案是「条件表达式语法错误：…」），避免框架重复。
                    # 英文用拼接而不用 f-string：中英两半本来就取自不同的变量
                    # （`_csyn_zh` / `_csyn_en`），f-string 同名守卫对孪生半没法比较。
                    message=f"条件{_csyn_zh}",
                    message_en="Syntax error in the condition: " + _csyn_en,
                    path=f"{path}.$if",
                ))
        # 未知指令（像指令笔误的 `$` 键）：引擎会抛 `unknown_directive`。
        # 判据与引擎**共用** `json_ast.looks_like_directive_typo`，避免两处漂移。
        if "$if" in node and not isinstance(node["$if"], str) and "$raw" not in node:
            # ⚠️ 降成 **warning**：引擎把非字符串 `$if` 当
            # **字面量真值**处理 —— 实测 `{"$if": 1, "$then": 2}` → `2`、
            # `{"$if": 0, "$then": 2, "$else": 3}` → `3`、`null`/`[]`/`{}` 都是假，
            # **全部 200**。所以它不是错误（报 error 会让能跑的模板被拦）；
            # 但它也不像用户本意（`$if` 的值本该是表达式字符串），给个提示最合适。
            issues.append(
                ValidateIssue(
                    level="warning",
                    code="if_literal_value",
                    message=(
                        "`$if` 的值是**字面量**（不是表达式字符串）：引擎按真值处理"
                        "（`1`/`true` 为真，`0`/`null`/`[]` 为假）。要写条件请用字符串，"
                        '如 `"request.json.vip == true"`'
                    ),
                    message_en=(
                        "The value of `$if` is a **literal** (not an expression "
                        "string): the engine treats it as a truth value (`1`/`true` "
                        "are true, `0`/`null`/`[]` are false). To write a condition, "
                        'use a string such as `"request.json.vip == true"`'
                    ),
                    path=f"{path}.$if",
                )
            )
        if "$switch" in node:
            sw = node["$switch"]
            if not isinstance(sw, list):
                issues.append(
                    ValidateIssue(
                        level="error",
                        code="switch_must_be_list",
                        message="$switch 的值必须是数组",
                        message_en="The value of $switch must be an array",
                        path=f"{path}.$switch",
                    )
                )
            else:
                # ⚠️ `$else` 之后的**所有**分支永远不可达：引擎按数组顺序求值，
                # 遇到 `$else` 立即 return（`json_ast._eval_object` 的 `$switch` 段）。
                # 与重复键同族 —— 语法合法、引擎 200、后面的分支是死内容且无提示。
                # 多个 `$else` 由同一判据覆盖（第一个 `$else` 之后的全算，包括第二个
                # `$else`），只报一条，避免叠 marker。
                _first_else = next(
                    (
                        i
                        for i, b in enumerate(sw)
                        if isinstance(b, dict) and "$else" in b
                    ),
                    None,
                )
                if _first_else is not None and _first_else < len(sw) - 1:
                    _dead = len(sw) - _first_else - 1
                    issues.append(
                        ValidateIssue(
                            level="warning",
                            code="unreachable_switch_branch",
                            message=(
                                f"`$switch` 的 `$else` 分支后面的 {_dead} 个分支"
                                "永远不会生效：引擎遇到 `$else` 就直接返回"
                            ),
                            message_en=(
                                f"The {_dead} branch(es) after `$else` in `$switch` "
                                "can never take effect: the engine returns "
                                "immediately upon reaching `$else`"
                            ),
                            path=f"{path}.$switch[{_first_else + 1}]",
                        )
                    )
                for i, branch in enumerate(sw):
                    # 与引擎 json_ast.py 对齐：分支是 {"$if": ..., "$then": ...}
                    # 或最后的 {"$else": ...}。不再接受历史上的 case/then 形状。
                    if not isinstance(branch, dict) or (
                        "$if" not in branch and "$else" not in branch
                    ):
                        issues.append(
                            ValidateIssue(
                                level="error",
                                code="switch_branch_shape",
                                message=(
                                    '$switch 的每个分支必须是 {"$if": 条件, "$then": 结果}'
                                    ' 或 {"$else": 结果}'
                                ),
                                message_en=(
                                    'Each branch of $switch must be '
                                    '{"$if": condition, "$then": result} or '
                                    '{"$else": result}'
                                ),
                                path=f"{path}.$switch[{i}]",
                            )
                        )
        # ⚠️ 分支里的 `$set` 形状**无意义**（它根本不生效）—— 只报下面那条
        # `set_in_switch_branch`，否则同一 path 两条 → 前端画两个重叠 marker
        if (
            "$set" in node
            and not isinstance(node["$set"], dict)
            and not (_in_switch_branch and "$set" in node)
        ):
            issues.append(
                ValidateIssue(
                    level="error",
                    code="set_must_be_dict",
                    message="$set 的值必须是对象",
                    message_en="The value of $set must be an object",
                    path=f"{path}.$set",
                )
            )
        # M12-A：$repeat 必须出现在「数组首元素是字符串 "${repeat(...)}"」的位置；
        # 在对象里直接写 {"$repeat": ...} 是常见误用，给出明确报错
        for k, v in node.items():
            # $set / $if / $switch 的子节点也要继续走，否则嵌套在指令里的
            # 业务键校不到——但要走到「逻辑子树」而不是指令字面值本身：
            # - $set: 值是 {var: expr}，每个 expr 子树都要 walk
            # - $switch[i].then / $if 的 $then/$else：都走
            if k == "$then" or k == "$else":
                _walk_validate(v, f"{path}.{k}", issues)
            elif k == "$set" and isinstance(v, dict):
                # 变量名重复时后一个覆盖前一个（同一 json.loads 语义）；walk 只
                # 递归 $set 的值，所以这里要单独把重复键报出来。
                _report_duplicate_keys(v, f"{path}.$set", issues)
                for vk, vv in v.items():
                    _walk_validate(vv, f"{path}.$set.{vk}", issues)
            elif k == "$switch" and isinstance(v, list):
                # ⚠️ **只能走一条路**：原来这里既有"分支本身
                # 过一遍"、又有"逐键过一遍"，两条路把同一棵子树各走一次 → 同一缺陷报两条
                # （路径相同、code 相同），前端 Monaco 画两个重叠 marker、面板计数翻倍。
                # 保留**分支级**调用：它自己会递归到分支的全部子节点，而且 `$then`/`$else`
                # 的值会按默认的 `_in_switch_branch=False` 递归（分支值里的孤 `$else`
                # 该报 —— 逐键那条路错误地把 `_in_switch_branch=True` 传下去，会漏报）。
                for i, branch in enumerate(v):
                    if isinstance(branch, dict):
                        _walk_validate(
                            branch, f"{path}.$switch[{i}]", issues,
                            _in_switch_branch=True,
                        )
            elif k.startswith("$"):
                continue
            else:
                _walk_validate(v, f"{path}.{k}", issues)
    elif isinstance(node, list):
        # 数组首元素是整串 `"${repeat(...)}"` 时，后面必须至少跟一个模板元素 ——
        # 引擎会抛 `repeat_missing_template`（`json_ast._expand_repeat`），而静态侧
        # 原来一条都不报：编辑器不画线、AI lint 也说 OK、真跑 500
        if (
            len(node) < 2
            and node
            and isinstance(node[0], str)
            and _parse_repeat_directive(node[0]) is not None
        ):
            issues.append(
                ValidateIssue(
                    level="error",
                    code="repeat_missing_template",
                    message='${repeat(...)} 后面必须跟至少一个模板元素',
                    message_en=(
                        "At least one template element must follow "
                        "${repeat(...)}"
                    ),
                    path=f"{path}[0]",
                )
            )
        for i, v in enumerate(node):
            _walk_validate(v, f"{path}[{i}]", issues)


def _normalized_resp_format(fmt: str | None) -> str:
    """fmt 归一化：strip + lower。

        真跑派发 CT 前对 `example.response_format` 做归一化（`mock.py` M18）；
        预览/校验原来拿原值查表 → `fmt="XML"` 在真跑按非 JSON 派发（文本模式 →
        指令守卫拦），预览/校验当未知格式回落 JSON 放行 —— 同一份请求三个结论。

        ⚠️ 实现**委托给 `mock._normalized_resp_format`**。
    """
    from app.routers.mock import _normalized_resp_format as _norm

    return _norm(fmt)


def _format_directive_issue(
    template: str, fmt: str | None, is_json: bool | None
) -> ValidateIssue | None:
    """「响应格式不是 JSON + JSON 形状 + 含指令键」→ 一条 error（否则 None）。

        抽成函数是为了能在 `validate` 端点的**超大模板早退**之前调用：这条判据只扫一遍字符串（512KB 实测 ~114ms、1MB ~233ms），
        远低于静态表达式编译的「数秒」，没有理由跟着被跳过 —— 跳过它意味着
        「模板大一点，静默错值就没人管了」。

        ⚠️ 文案与 `mock.render_body_with_fallback` 里的那份**逐字一致**，且必须写成
        字面量 —— 见 `directive_scan.py` 末尾的说明（i18n AST 判据）。
    """
    # 判据用**真跑同一张派发表**：未知格式（`yaml`）
    # 在真跑里回落到 `application/json`（走 JSON 渲染），而 `fmt not in ('json',)`
    # 会把它们当文本 → 假阳性。`asset` 不在表里，同样落到 JSON 分支 —— 真跑对它
    # 根本不渲染（body 是静态引用），那里该报的是 `invalid_asset_body`。
    if is_json is False:
        response_is_text = True
    elif is_json is True:
        response_is_text = False
    else:
        # ⚠️ fmt 先归一化（P4）：真跑 `.lower()` 后查表，这里必须同口径，
        # 否则 `fmt="XML"` 真跑按文本派发、校验当未知格式放行。
        ct = _PREVIEW_RESP_FORMAT_TO_CT.get(_normalized_resp_format(fmt))
        response_is_text = (
            ct is not None and ct.split(";", 1)[0].strip().lower() != "application/json"
        )
    if not response_is_text or not json_template_with_directives(template):
        return None
    return ValidateIssue(
        level="error",
        code="directives_require_json_format",
        message=(
            "当前响应格式不是 JSON：JSON 指令（$if / $switch / $set / $raw）"
            "不会被解析，会原样输出。请把响应格式改回 JSON，或改用 "
            "${条件 ? A : B} 表达式。"
        ),
        message_en=(
            "The response format is not JSON: JSON directives "
            "($if / $switch / $set / $raw) are not interpreted and will be "
            "emitted as-is. Switch the response format back to JSON, or use "
            "a ${condition ? A : B} expression instead."
        ),
    )


def _validate_sync(
    template: str,
    mode: str,
    fmt: str | None = None,
    is_json: bool | None = None,
) -> dict[str, Any]:
    """静态校验的**唯一实现**（端点与隔离子进程共用），返回 `ValidateResponse` 的 dict。

        ⚠️ 必须在**子进程**里跑（`render_isolated` 的 `op="validate"`）：`_walk_validate`
        会 `find_syntax_error` → `compile_expression`，而 **Jinja 的编译期常量折叠真的会
        执行表达式** —— `{"a": "${'a' * (10**8 if true else 1)}"}` 实测 558ms、峰值 +350MB
        。`def` + anyio 线程池只能保住事件循环，**杀不掉**线程；
        40 个并发就能把父进程 OOM。
    """
    issues: list[ValidateIssue] = []

    # 占位符扫描（手写状态机不会抛，留 try 防御）
    try:
        _spans, _truncated = scan_placeholders_ex(template or "")
    except Exception as e:  # pragma: no cover
        issues.append(
            ValidateIssue(
                level="error",
                code="placeholder_scan_error",
                message=f"占位符扫描失败：{e}",
                # 异常的英文半可能不存在（自定义异常抛中文）→ 用通用英文，
                # 绝不把中文原文塞进英文句。
                message_en=f"Placeholder scan failed: {en_of(e, 'the template could not be scanned')}",
            )
        )
        _truncated = False
    if _truncated:
        # ⚠️ 预算耗尽后继续走 `_walk_validate` 会**静默漏掉**后面的占位符
        # 。大声报一条并停下，别给"全绿"的假象。
        issues.append(
            ValidateIssue(
                level="error",
                code="template_scan_truncated",
                message=(
                    "模板里有过多未闭合的 `${`（重扫预算耗尽），静态校验已中止；"
                    "请先修掉这些未闭合的 `${` 再校验。"
                ),
                message_en=(
                    "The template has too many unclosed `${` (the rescan budget is "
                    "exhausted), so static validation stopped; fix these unclosed "
                    "`${` before validating again."
                ),
            )
        )
        return ValidateResponse(
            ok=False, mode=mode, issues=issues
        ).model_dump()

    # 响应格式 ↔ 模板语义一致性 ----
    #
    # `$if/$switch/$set/$raw` 只在 JSON 渲染（AST 求值）里生效；文本/XML/HTML
    # 走的是字符串插值，指令键只是普通键，会被**原样输出**（200 + 静默错值）。
    # 以前 validate 只看 `mode`（模板形态），不看示例的响应格式，于是编辑器
    # 全绿、真跑却发出 `{"$if": ...}`。这里把「格式不是 JSON + JSON 形状 +
    # 含指令键」报成 error。判据见 `_format_directive_issue`（端点早退也用它）。
    fmt_issue = _format_directive_issue(template, fmt, is_json)
    if fmt_issue is not None:
        issues.append(fmt_issue)

    if mode == "json" and (template or "").strip():
        try:
            # object_pairs_hook：保留"同一对象内重复键"的证据（见 _DuplicateKeyDict）。
            # 渲染引擎仍用普通 json.loads —— 「后者覆盖前者」是既定的 JSON 语义，
            # 这里只让静态校验能看见被吞掉的那几处。
            tree = json.loads(template, object_pairs_hook=DuplicateKeyDict)
        except RecursionError:
            # 深嵌套 JSON（<512KB 也能到 2 万层）会让 C 解析器抛 RecursionError，
            # 它不是 JSONDecodeError —— 原来裸逃出端点 → 500。
            issues.append(
                ValidateIssue(
                    level="error",
                    code="json_too_deep",
                    message="模板 JSON 嵌套过深，解析超出递归上限；请减少嵌套层数。",
                    message_en=(
                        "The template JSON is nested too deeply and parsing exceeded "
                        "the recursion limit; reduce the nesting depth."
                    ),
                )
            )
        except json.JSONDecodeError as e:
            cn_code, msg = friendly_json_error_detail(e)
            # `_JSON_ERR_EN` 的片段是小写开头（json_ast 那边前面还有
            # "Line x, column y: "，小写是对的）；这里的片段**是整句开头**，补大写。
            msg_en = friendly_json_error_en(e)
            msg_en = msg_en[:1].upper() + msg_en[1:]
            # 用户最常踩的坑：在 JSON 值位置写裸 ${...} 表达式（非合法 JSON）。
            # 整段 "${expr}" 会被 _render_string 还原为原始类型，这里提示加引号，
            # 顺带澄清"加引号会让 int/bool 退化为字符串"的常见误解。
            if "${" in template:
                msg += (
                    "；若在值位置使用了 ${...} 模板表达式，需用引号包裹"
                    "（如 \"${random_int(1,100)}\"），整段表达式会自动"
                    "还原为原始类型（int/bool 不会变成字符串）"
                )
                # 英文同义体：这一支走大 code
                # `json_parse_error`（9 种中文共用一个 code，没有目录键，
                # 见下方 code 细分的注释），英文必须随错误一起给。
                msg_en += (
                    "; if a ${...} expression sits in a value position, wrap it in "
                    "quotes (e.g. \"${random_int(1,100)}\") — a whole-expression "
                    "string is restored to its native type (int/bool do not become "
                    "strings)"
                )
            # ★ code 细分：`json_parse_error` 一个 code 对应
            #   9 种中文，前端无法翻译（设计 §6.3「code 能唯一确定文案」的前提
            #   在这里不成立）。带 `${...}` 后缀时文案也不唯一，那种退回大 code，
            #   让前端回退中文 message —— 宁可掉一句中文，不要给错译文。
            code = f"json_{cn_code}" if (cn_code and "${" not in template) else "json_parse_error"
            issues.append(
                ValidateIssue(
                    level="error",
                    code=code,
                    message=msg,
                    message_en=msg_en,
                    line=e.lineno,
                    column=e.colno,
                )
            )
        else:
            # ⚠️ Python 递归上限是 1000，而 1000 层嵌套的 JSON **能通过 `json.loads`**
            # （C 解析器有自己的栈），随后在这里递归爆掉。
            # 而我们刚报的「格式不是 JSON」那条 issue 也一起丢了。降级成一条
            # 「嵌套过深」的 error（与 json.loads 那处同 code、同文案），只是发生在 walker 侧。
            try:
                _walk_validate(tree, "$", issues)
            except RecursionError:
                issues.append(
                    ValidateIssue(
                        level="error",
                        code="json_too_deep",
                        # ⚠️ 文案与上面 `json.loads` 那处**逐字一致**：同 code 两种
                        # 文案会被 `scripts/i18n/diagnostics.py` 判成 dynamic，
                        # 目录据此禁止建键 → 英文界面退回中文（实测过）。
                        message="模板 JSON 嵌套过深，解析超出递归上限；请减少嵌套层数。",
                        message_en=(
                            "The template JSON is nested too deeply and parsing "
                            "exceeded the recursion limit; reduce the nesting depth."
                        ),
                    )
                )
            else:
                # JSON 解析成功的情况下，再扫一遍源码建立 path → (line,col) 索引，
                # 把上面 walker 产出的所有 issue 补上行/列，让前端 Monaco 能精确高亮。
                positions = _index_json_positions(template)
                issues = [_attach_pos(i, positions) for i in issues]
    return ValidateResponse(
        ok=not any(i.level == "error" for i in issues),
        mode=mode,
        issues=issues,
    ).model_dump()


@router.post("/json-duplicates", response_model=JsonDuplicatesResponse)
async def json_duplicates(
    payload: JsonDuplicatesRequest,
    _user=Depends(get_current_user),
    _rl: None = Depends(template_rate_limit),
) -> JsonDuplicatesResponse:
    """检查一段**纯 JSON** 文本里的重复键（不解析模板语义）。

    存在的理由：数据银行的 Headers / 请求上下文是用户手贴的 JSON，前端
    `JSON.parse` 之后重复键已经被后者覆盖，**信息不可恢复** —— 唯一能看见
    重复的时机是解析前的原文。前端没有权威 JSON 词法器（自己写一份必然与
    引擎漂移），所以把原文发回来，用与 `/template/validate` 同一个
    `DuplicateKeyDict` 判据。

    不走子进程：这里只有 `json.loads` + 一次树遍历，不编译任何表达式
    （与 validate 不同，没有 Jinja 常量折叠可执行）。
    """
    text = payload.text
    try:
        tree = json.loads(text, object_pairs_hook=DuplicateKeyDict)
    except (ValueError, RecursionError):
        return JsonDuplicatesResponse(valid=False)
    pairs: list[tuple[str, str]] = []
    _collect_duplicate_keys(tree, "$", pairs)
    positions = _index_json_positions(text)
    duplicates: list[JsonDuplicateKey] = []
    for key, path in pairs:
        line, column = positions.get(path, (None, None))
        duplicates.append(
            JsonDuplicateKey(key=key, path=path, line=line, column=column)
        )
    return JsonDuplicatesResponse(valid=True, duplicates=duplicates)


@router.post("/validate", response_model=ValidateResponse)
async def validate(
    payload: ValidateRequest,
    _user=Depends(get_current_user),
    _rl: None = Depends(template_rate_limit),
) -> ValidateResponse:
    """静态校验：JSON 结构、占位符配对、$if/$switch/$set 形状。

        ⚠️ **在子进程里算**：`_walk_validate` 会编译表达式，
        而 Jinja 的编译期常量折叠**真的会执行**（`'a' * 10**8` 峰值 +350MB）。原先写成
        `def` 丢线程池，只保住了事件循环 —— 线程杀不掉，40 个并发就能 OOM 父进程。
        现在走 `op="validate"`：超时可 kill，事件循环也不冻。
    """
    template = payload.template
    mode = _detect_mode(template, payload.mode)

    if len(template or "") > VALIDATE_MAX_CHARS:
        # 上限是**跳过**（warning）而不是报错：这是编辑器的**辅助**接口，
        # 不该因为模板大就拦住用户。渲染路径完全不依赖它。
        #
        # ⚠️ 格式一致性这条**不跟着跳过**：它只扫一遍
        # 字符串（512KB ≈ 114ms、1MB ≈ 233ms），而真跑会因此静默出错值 ——
        # 「模板大一点就没人管」说不通。静态表达式编译那部分照旧跳过。
        issues: list[ValidateIssue] = [
            ValidateIssue(
                level="warning",
                code="template_too_large",
                message=(
                    f"模板超过 {VALIDATE_MAX_CHARS // 1024} KB，已跳过静态校验"
                    "（静态校验是逐表达式的编译，模板很大时要数秒 CPU）。"
                    "渲染与保存不受影响。"
                ),
                message_en=(
                    f"The template is larger than {VALIDATE_MAX_CHARS // 1024} KB, "
                    "so static validation was skipped (static validation compiles "
                    "every expression and takes seconds of CPU on very large "
                    "templates). Rendering and saving are unaffected."
                ),
            )
        ]
        fmt_issue = _format_directive_issue(template, payload.format, payload.is_json)
        if fmt_issue is not None:
            issues.append(fmt_issue)
        return ValidateResponse(
            ok=not any(i.level == "error" for i in issues),
            mode=mode,
            issues=issues,
        )

    try:
        res = await run_render(
            render_isolated,
            {
                "op": "validate",
                "template": template,
                "mode": mode,
                # 响应格式：非 JSON 时 `$if/$switch/$set/$raw` 不生效，
                # 静态校验要据此报错（见 `_validate_sync` 的一致性守卫）。
                "format": payload.format,
                "is_json": payload.is_json,
            },
            template_size=len(template or ""),
            pool="tool",
        )
    except TemplateRenderError as e:
        # 超时 / 繁忙 / 子进程崩溃：以 error 级 issue 返回。
        # 端点契约是「永远 200 + issues」，别因为算不完就 500。
        return ValidateResponse(
            ok=False,
            mode=mode,
            issues=[ValidateIssue(
                level="error", code=e.code, message=str(e),
                message_en=e.message_en or None,
            )],
        )
    except Exception as e:  # noqa: BLE001
        return ValidateResponse(
            ok=False,
            mode=mode,
            issues=[ValidateIssue(
                level="error",
                code="internal_error",
                message=f"{type(e).__name__}: {e}",
                # 类型名 + CPython 原文已是英文形态；我们自己抛的中文异常
                # 没有 `.en` → 用通用英文，别把中文搬进英文位。
                message_en=f"{type(e).__name__}: {en_of(e, 'internal error')}",
            )],
        )
    return ValidateResponse(**res)

def _try_expression_sync(expression: str, ctx: dict) -> dict[str, Any]:
    """单表达式求值的**唯一实现**（端点与隔离子进程共用）。

        返回 `TryResponse` 的 dict 形态。⚠️ 不要在端点里再写一遍：预算、序列化兜底、
        "未定义值嵌在容器里"的归因，每一处都是踩出来的（见行内注释）。

        ⚠️ 必须在**子进程**里跑（`render_isolated` 的 `op="try"`）：表达式是任意用户
        输入，`${faker.lexify('?'*10000000)}` 这类单步计算会持 GIL 数秒。
    """
    # R2 红队 D2：裸 eval 无预算，range(1e8) 可卡死事件循环；压入 5s 渲染预算
    #（协作式 deadline，超时抛 render_timeout，经 _err_dict 脱敏返回）。
    begin_render()
    try:
        try:
            value = eval_expression(expression, ctx)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _err_dict(e)}
        # 转为可 JSON 化的形式：datetime / set 等会兜底转 str
        try:
            serialized = json.loads(json.dumps(value, default=str, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            # ⚠️ 这里的兜底**自己也可能抛**：值里嵌了未定义值时，`str(容器)` 走元素的
            # `repr`，而 `_LoudUndefined.__repr__` 是**故意**抛的（为了让静默错值变大声）。
            # 不接住的话裸异常会逃出 endpoint —— `app/errors.py` 只注册了 `AppError`
            # 的 handler，于是变成 FastAPI 默认 500，连 `_err_dict` 的友好文案都没有。
            # 实测（对抗验证 R1）：`${[request.json.zzz]}` 这类表达式
            # 在预览里从"静默返回 '[Undefined]'"变成"裸 500"。
            try:
                serialized = str(value)
            except UndefinedError as e:
                return {"ok": False, "error": _err_dict(TemplateRenderError(
                    "undefined_variable",
                    "表达式里引用了不存在的变量，而它嵌在数组/对象里 —— 求值那一步不会报错。"
                    "请检查名字拼写，或用 default() 兜底。",
                    message_en=(
                        "The expression references a variable that does not exist, "
                        "and it is nested inside an array/object — evaluation itself "
                        "does not fail. Check the spelling of the name, or use "
                        "default() as a fallback."
                    ),
                    original=e,
                ))}
            except Exception as e:  # noqa: BLE001 —— 兜底再失败也要给结构化错误，不许裸逃
                return {"ok": False, "error": _err_dict(e)}
        # R2 红队 D2：try 是成员网关但仍需输出上限（'x'*1e8 可产出百 MB 响应）
        # 上限取 engine 的常量而不是写死：写死的数字会与引擎实际口径漂移
        if len(json.dumps(serialized, ensure_ascii=False)) > _MAX_OUTPUT_CHARS:
            return {"ok": False, "error": {
                "code": "output_too_large",
                "message": f"试运行输出超过上限 {_MAX_OUTPUT_CHARS} 字符",
                # 同一类「手拼 dict」出口（不走 _err_dict）：英文必须一起给，
                # 否则英文界面在 try 抽屉 / 悬浮试运行里看到中文。
                "message_en": (
                    f"The try output exceeds the limit of "
                    f"{_MAX_OUTPUT_CHARS} characters"
                ),
                "path": None,
            }}
        return {"ok": True, "value": serialized, "type": type(value).__name__}
    finally:
        end_render()


@router.post("/resolve-vars", response_model=ResolveVarsResponse)
async def resolve_vars(
    payload: ResolveVarsRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
    _rl: None = Depends(template_rate_limit),
) -> ResolveVarsResponse:
    """表单字段的批量变量解析。

        输入 `(key, text)` 对，逐项走 `var_refs.render_refs` —— **只做变量替换**，
        不执行用户代码、不调模板引擎/Jinja。与真跑同一变量口径：桶来自
        `bank_vars.load_bank_vars`（同一谓词、同一 coercion），权限闸沿用
        `_may_read_project_vars`。

        语义约定（裁定逐条落实）：
        **恒 200**：失败项给 `text=null` + `missing/bad_expr/truncated`
          （`render_refs` 本身就不回部分渲染文本）。前端把 `text is null`
          当**字段级阻断**，绝不回退发送字面模板。
        `project_id` 非空但 `_may_read_project_vars` 为假（含项目不存在）→
          **两桶全空** + 200：无 403、不泄漏项目存在性，所有引用进 missing。
        `api_id` 无 `project_id` → 忽略 api_id（不读表、两桶空、无新错误键）；
          永远不会在无项目作用域下调 `load_bank_vars`。
        整批渲染包 `off_loop.run_long`（裁定 #9 的实测证据：形状闸不封 CPU，
          病态未闭合 `${` 可耗秒级 CPU，不能占事件循环；且走**长任务池**，
          不与 `/mock` 热路径抢 worker）。
    """
    vars_ctx: dict[str, dict[str, Any]] = {"global": {}, "interface": {}}
    if payload.project_id is not None:
        # api_id 只在带 project_id 时才有意义（裁定：无项目作用域不读表）。
        api_id = payload.api_id if payload.project_id is not None else None
        if await _may_read_project_vars(session, user, payload.project_id):
            g, i = await load_bank_vars(session, project_id=payload.project_id, api_id=api_id)
            vars_ctx = {"global": g, "interface": i}

    # 取数结束：渲染进线程池跑，别让一条 DB 连接陪跑（与 preview 同理由）。
    await _release_db_before_render(session)
    results = await run_long(
        _render_batch_sync, payload.items, vars_ctx,
    )
    return ResolveVarsResponse(items=results)


@router.post("/try", response_model=TryResponse)
async def try_expression(
    payload: TryRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
    _rl: None = Depends(template_rate_limit),
) -> TryResponse:
    """单表达式试用。前端 VarInput 的 hover 回显调这里。

    与实时预览同一条取数链路：有 project_id 时读变量表，并按表达式引用的
    ``upstream.*`` 加载项目内最近一次成功快照（不执行上游调用）。
    """
    # 与实时预览同一条取数链路：有 project_id 就读变量表喂 vars.global
    # （有 api_id 时另喂 vars.interface）。⚠️ expression 是**裸表达式**
    # （`vars.global.bcd`，没有 ${}），而占位符扫描只认 `${...}` 形式 —— 直接传会
    # 提取到空集、早早退成 "没有变量"，hover 照样取不到值。这里包一层 ${} 再传。
    if payload.project_id is not None:
        ctx, ctx_payload = await _build_ctx_with_vars(
            payload.request, session, user, payload.project_id,
            '${' + payload.expression + '}',
            payload.api_id,
        )
    else:
        # 无 project_id 就没有项目 locale 可读，用默认（与真跑无项目时一致）
        ctx_payload = _ctx_payload(payload.request)
        ctx = _ctx_from_payload(ctx_payload)
    # 取数结束：渲染可能排队/执行十几秒，别让一条 DB 连接陪跑（并发实测）。
    await _release_db_before_render(session)
    # ⚠️ **在子进程里求值**：表达式是任意
    # 用户输入，而 `run_render` 只是线程池 —— 线程杀不掉。
    try:
        res = await run_render(
            render_isolated,
            {
                "op": "try",
                "expression": payload.expression,
                "ctx": ctx_payload,
                "census": ctx.get(_VARS_CENSUS_KEY),
            },
            template_size=len(payload.expression or ""),
            pool="tool",
        )
    except Exception as e:  # noqa: BLE001 —— 试用要把所有错误返回给前端
        return TryResponse(ok=False, error=_err_dict(e))
    return TryResponse(**res)


@router.get("/faker/locales")
async def faker_locales_list(
    request: Request,
    current_user=Depends(get_current_user),
) -> dict[str, Any]:
    """可用假数据语言清单（项目设置的下拉数据源）。

    数据来自 `faker.config.AVAILABLE_LOCALES`，**启动时随 Faker 版本自动同步**，
    不是手抄的静态列表 —— 手抄必然与上游脱节。

    每项四个字段：
    - `code`    存进 DB 的值，如 `zh_CN`
    - `label`   中文名（无地区后缀只写语言名：`德语`；有后缀才加括号：`德语（德国）`）
    - `native`  该语言自称 —— 搜索要能匹配它（用户可能只认 `Deutsch`）
    - `short`   语言标记，`${faker_en}` 用；`deprecated` 非空表示该 locale 已废弃

    排序已按 UI 需求做好（默认语言钉首位、同语言前缀连续），前端直接照序渲染。
    """
    ui_locale = resolve_request_locale(
        user_locale=getattr(current_user, "locale", None),
        accept_language=request.headers.get("accept-language"),
    )
    return {
        "default": default_faker_locale_for(ui_locale),
        "locales": faker_locales.to_api(),
    }


@router.get("/functions")
async def functions(
    category: str | None = None,
    _user=Depends(get_current_user),
) -> dict[str, Any]:
    """返回内置函数清单。可选按 category 过滤。"""
    return {
        "categories": list_categories(),
        "functions": list_functions(category),
    }


# ---------------------------------------------------------------------------
# 用户手册（markdown，中英双份）
# ---------------------------------------------------------------------------

#: locale → 文件名。英文缺失时回退中文（并如实返回 `lang: "zh-CN"`）。
_MANUAL_FILES = {"zh-CN": "user-manual.md", "en": "user-manual.en.md"}

#: (文件绝对路径, mtime) → 正文。按 `(lang, path, mtime)` 缓存：两份文件各自
#: 独立失效，改英文手册不会让中文请求重读，反之亦然。
_MANUAL_CACHE: dict[tuple[str, float], str] = {}


def _manual_candidates(name: str) -> list[Path]:
    """手册文件位置，兼容源码仓库（parents[3]）与容器 /app/docs（parents[2]）。"""
    here = Path(__file__).resolve()
    return [here.parents[3] / "docs" / name, here.parents[2] / "docs" / name]


def _read_manual(path: Path) -> str:
    """读文件（带 mtime 缓存）；读失败返回占位文本，不让 IO 错误变成 500。"""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = -1.0
    key = (str(path), mtime)
    cached = _MANUAL_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    _MANUAL_CACHE[key] = text
    return text


def _placeholder(lang: str) -> str:
    """两份文件都缺失时的占位：按请求语言，别让英文界面掉出中文占位。"""
    if lang == "en":
        return "# User Manual\n\nThe manual file was not found; ask an administrator to deploy docs/user-manual.en.md"
    return "# 用户手册\n\n手册文件未找到，请联系管理员部署 docs/user-manual.md"


def _manual_text(lang: str) -> tuple[str, str]:
    """返回 `(正文, 实际语言)`。英文缺失时回退中文并**如实**报告 zh-CN。"""
    for candidate_lang in ([lang, "zh-CN"] if lang == "en" else ["zh-CN"]):
        name = _MANUAL_FILES.get(candidate_lang)
        if not name:
            continue
        for path in _manual_candidates(name):
            if path.is_file():
                text = _read_manual(path)
                if text:
                    return text, candidate_lang
    return _placeholder(lang), "zh-CN"


def _requested_locale(lang: str | None, accept_language: str | None) -> str:
    """`?lang=` 优先，其次 `Accept-Language`，最终兜底 `en`。

    `?lang` 只认命中支持集的语言（如 `en*` / `zh*`）：传了不认识的值（如 `fr`）
    就走 `Accept-Language` 谈判，全未命中兜底 `en`。
    """
    return resolve_request_locale(explicit=lang, accept_language=accept_language)


@router.get("/manual")
async def manual(
    request: Request,
    response: Response,
    lang: str | None = None,
) -> dict[str, Any]:
    """返回用户手册原始 markdown 文本，前端自己渲染（marked / md-editor）。

    - `?lang=en`（或 `Accept-Language: en`）取英文手册；英文文件缺失时回退中文，
      响应里的 `lang` 字段告诉前端**实际**给的是哪份 —— 别让前端以为切成功了。
    - `Vary: Accept-Language`：同一 URL 的内容会随头部变化，缓存必须按头部区分。
    - 无需登录认证——这是一个公开帮助文档。
    """
    locale = _requested_locale(lang, request.headers.get("accept-language"))
    text, served = _manual_text(locale)
    response.headers["Vary"] = "Accept-Language"
    return {"format": "markdown", "lang": served, "content": text}
