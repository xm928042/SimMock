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
from datetime import timezone
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from pathlib import Path
from sqlalchemy import select

from app.db import get_session
from app.deps import get_current_user
from app.models.project import Project, ProjectMember
from app.models.bank_variable import BankVariable
from app.services.capture_cache import (
    bank_vars_from_snapshots,
    load_snapshots,
)
from app.template import (
    TemplateRenderError,
    render_json,
    render_text,
)
from app.template import faker_locales
from app.template.budget import begin_render, end_render
from app.template.context import build_default_context
from app.template.engine import _scan_placeholders  # 内部 API：复用占位符扫描
from app.template.manual import (
    list_categories,
    list_functions,
)
from app.template.sandbox import eval_expression
from app.services.project_var_writeback import coerce_var_value
from app.template.errors import friendly_json_error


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
    template: str
    mode: str = "auto"  # auto / json / text
    request: _RequestCtx = Field(default_factory=_RequestCtx)
    # 项目 id：只用来读「上次快照」（前置步骤捕获值的结构），
    # 让预览能渲染出 ${vars.global.*} 而不必每次点「试一试」。
    # 缺省/传 null = 不读快照，行为与 2026-10-02 之前逐字一致。
    project_id: int | None = None
    # 接口 id（2026-10-14 一期返工，spec §5.3）：用于读**该接口**的接口级持久值，
    # 喂进 ${vars.interface.*}。与 project_id **并列在顶层**，刻意不放进
    # `_RequestCtx` —— `_RequestCtx` 是「模板里能引用的请求上下文」
    # （request.method / request.path …），而 api_id 是「读哪一批持久值」的维度，
    # 前端 RequestCtx 类型（api/template.ts）也随之不用改。
    # 缺省/传 null = 不读接口级（行为与改动前一致，但那时连 global 也读错表）。
    api_id: int | None = None


class PreviewSnapshotOp(BaseModel):
    """一条快照在预览里的身份与新鲜度（前端据此显示标注）。"""

    operation_id: int
    op_name: str
    # epoch 秒；前端按本地时区算「3 分钟前」
    captured_at: int
    vars: list[str] = Field(default_factory=list)
    # true = 配置指纹对不上，这份值是**改之前**的配置跑出来的
    stale: bool = False


class PreviewSnapshot(BaseModel):
    used: bool = False
    # 任一命中的操作配置已改 → 整体标「配置已改」
    stale: bool = False
    ops: list[PreviewSnapshotOp] = Field(default_factory=list)
    # B 方案回退：这些变量的值来自变量表当前值而非上次捕获快照（可能都没快照）。
    # 前端据此加一句简短提示 —— 预览值不等于真实请求会拿到的值。
    fallback: list[str] = Field(default_factory=list)


class PreviewResponse(BaseModel):
    ok: bool
    mode: str
    output: str | None = None
    error: dict[str, Any] | None = None
    snapshot: PreviewSnapshot | None = None


class ValidateRequest(BaseModel):
    template: str
    mode: str = "auto"


class ValidateIssue(BaseModel):
    level: str  # error / warning
    code: str
    message: str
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


class TryRequest(BaseModel):
    expression: str
    request: _RequestCtx = Field(default_factory=_RequestCtx)
    # 项目 id：让 `${vars.global.*}` 在 hover 预览里能取到值（快照 + 变量表
    # 当前值，口径与实时预览一致）。缺省 = 不读变量，hover 里凡引用全局变量
    # 一律报未定义 —— 2026-10-13 用户实测反馈"悬浮变量回显不了值"，根因就是
    # 这条路一直走 _build_ctx，从来没人喂过 vars.global。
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
# 内部工具
# ---------------------------------------------------------------------------

def _detect_mode(template: str, declared: str) -> str:
    """mode='auto' 时按"看起来像 JSON 就用 JSON 模式"。"""
    if declared in ("json", "text"):
        return declared
    stripped = (template or "").lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"
    return "text"


def _build_ctx(req: _RequestCtx) -> dict[str, Any]:
    return build_default_context(
        method=req.method,
        path=req.path,
        headers=req.headers,
        query=req.query,
        body=req.body,
        path_params=req.path_params,
        client_ip=req.client_ip,
    )


# 模板里引用到的**两个**命名空间：`${vars.global.X}` 与 `${vars.interface.X}`。
# 与 `capture_cache._VARS_BANK_RE`（只认 global）刻意分开：那个函数还有快照侧的
# 调用方（`bank_vars_from_snapshots` 只喂 global），改它的返回形状会连带改动一条
# 本 task 不碰的链路。spec §5.3 的落点裁决也正是「写在 template_tools.py 内部的
# 私有函数里」。
_VARS_NS_RE = re.compile(
    r"""vars\s*\.\s*(global|interface)\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_]*)|\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*\])""",
)
_PLACEHOLDER_RE = re.compile(r"\$\{(.*?)\}", re.S)


def _referenced_vars_by_ns(template: str | None) -> dict[str, set[str]]:
    """模板引用到的变量名，**按命名空间分组**：``{"global": {...}, "interface": {...}}``。

    为什么必须分组（2026-10-14 一期返工）：两个命名空间**允许同名**（唯一约束是
    `(project_id, api_key, name)` 三元，global 落 0 号槽、每个接口落自己的槽）。
    只回一个扁平的 set，读表时就分不清「模板要的 `itok` 该查 global 行还是
    本接口的 interface 行」——查错表的两种后果都不报错：global 查表命中接口行 =
    把别的接口的值当项目级渲染；反之 = `${vars.interface.x}` 永远判未定义，
    **而真跑却能渲染**（预览与真跑结论相反，用户按预览去"修"正确的模板）。
    """
    out: dict[str, set[str]] = {"global": set(), "interface": set()}
    if not template:
        return out
    for block in _PLACEHOLDER_RE.findall(template):
        for m in _VARS_NS_RE.finditer(block):
            name = m.group(2) or m.group(3)
            if name:
                out[m.group(1)].add(name)
    return out


async def _build_ctx_with_snapshot(
    req: _RequestCtx, session: AsyncSession, user: Any,
    project_id: int | None, template: str,
    api_id: int | None = None,
) -> tuple[dict[str, Any], PreviewSnapshot]:
    """构造预览上下文，把「上次快照」喂进 ``vars.global``、把变量表的接口级值喂进 ``vars.interface``。

    **预览仍然不执行前置步骤** —— 每敲一个键就真打一次库既慢又有副作用。
    它只是**喂**上次那条操作捕获到的**结构**（B 方案：名字/类型/截断掩码样例，
    没有真值，见 :mod:`app.services.capture_cache`）。

    ``api_id``（2026-10-14 一期返工，spec §5.3）：**两个命名空间各读各的表**。
    ``vars.global`` 只吃 ``api_id IS NULL`` 的行，``vars.interface`` 只吃
    ``api_id == api_id`` 的行。改动前这里只填 ``vars.global`` 且查询**没有任何
    scope 谓词**，后果是一对**结论相反**的谎：

    - 接口级值被当成全局值渲染（`${vars.global.itok}` 显示得出来，真跑取不到）；
    - `${vars.interface.itok}` 在预览里恒判未定义（用户于是去"修"一个本来
      正确的模板），而真跑渲染得出。

    前端管道：``api_id`` 与 ``project_id`` **并列在请求体顶层**（spec §5.3 的
    裁决 —— 它俩都是「读哪一批持久值」的维度，不是模板可引用的请求上下文，
    所以不塞进 ``_RequestCtx``）。不传 = 不读接口级（行为与改动前一致）。

    标注是**硬要求**，不是装饰：BankOpDialog.applyPreview 的注释记着本项目
    已经吃过两次「绿灯 + 静默死」的亏（让人相信一条**测过但没测当前这一条**的
    规则）。一个不标新鲜度的快照就是同一个陷阱的新形态：用户看不出预览里那个
    ``{...}`` 是什么时候、哪条配置跑出来的。配置指纹对不上时更要明说
    「下面是改之前的值」—— 那份值可能根本不是现在这条规则会产出的。

    读快照失败（表不存在 / 脏数据 / DB 抖动）一律降级成"没有快照"：
    预览是编辑器的辅助功能，不该因为一个增值功能挂了就整块报错。
    """
    ctx = _build_ctx(req)
    empty = PreviewSnapshot()
    if project_id is None:
        return ctx, empty
    # ---- 授权闸：快照里**有非敏感变量的真实片段**（B 方案只把"像凭据的"
    # 那些变量名掩掉，不是全部掩掉）。project_id 是客户端传的，不设闸就等于
    # 任何登录用户换一个数字就能读到**别的项目**捕获到的样例 —— 那是实打实的
    # 跨项目信息泄露，与「变量表要成员才能看」（bank 路由 require_member）不一致。
    # 口径与变量列表读端一致：owner / member / 管理员 / 公开项目读权限全放行，
    # 其余一律降级成"没有快照"（**不报错**：预览是辅助功能，不该因为没权限
    # 就让用户连普通模板都预览不了；他也没有合法理由看到这份快照）。
    if not await _may_read_project_vars(session, user, project_id):
        logger.warning("无权读取项目 %s 的持久值，预览降级为无变量", project_id)
        return ctx, empty
    wanted_by_ns = _referenced_vars_by_ns(template)
    wanted = wanted_by_ns["global"]
    iface_wanted = wanted_by_ns["interface"]
    if not wanted and not iface_wanted:
        # 模板没引用任何 ${vars.*}：读了快照与变量表也用不上，不做无用功
        return ctx, empty
    try:
        views = await load_snapshots(session, project_id)
    except Exception as e:  # noqa: BLE001 —— 预览绝不被增值功能拖垮
        logger.warning("读取捕获快照失败（预览降级为无快照）：%s: %s",
                       type(e).__name__, e)
        views = {}
    bank, used = ({}, [])
    if views:
        bank, used, _owner = bank_vars_from_snapshots(views, wanted)
    # ---- B 方案：快照缺失或已过期的变量，用变量表当前值 ----
    # 用户实测反馈两个现象，根因是同一条：
    #   ①「变量页明明有值，实时预览却说未定义」——快照根本没有（没跑过试运行）；
    #   ②「试一试之后变量更新了，预览里没有实时更新」——快照有但旧了。
    # ②的成因：写回变量表没有节流，而快照在 mock 链路上 force=False，值变了
    # 还要受 60s 节流（capture_cache.THROTTLE_SECONDS）压制，于是变量页已是
    # 新值、预览还拿旧快照。两条链路的新鲜度就此分叉。
    # 这里按新鲜度合并：快照缺的、或变量表 updated_at 比快照 captured_at 新的，
    # 一律以变量表为准。口径风险不藏着：fallback 名单回传前端加一句简短提示。
    fallback: list[str] = []
    oldest_snapshot = min((int(v.captured_at or 0) for v in used), default=0)

    def _merge_global(name: str, value: Any, updated_at: Any) -> None:
        """变量表的一行并入 ``bank``（快照与表按新鲜度取舍，判据见上）。"""
        nonlocal bank
        # ⚠️ updated_at 是 UTC naive datetime（模型 default=_utcnow，MySQL
        # 服务器时区也是 UTC），而 captured_at 是 int(time.time()) 的 UTC
        # epoch。直接 .timestamp() 会按**本地时区**解释这个 naive 值，
        # 在 UTC+8 上凭空少 8 小时 —— 实测后果是"持久值永远显得比快照旧"，
        # 回退永不触发。必须先显式贴上 UTC 再转 epoch，两条链路才同尺。
        persisted_newer = (
            updated_at is not None
            and int(updated_at.replace(tzinfo=timezone.utc).timestamp()) > oldest_snapshot
        )
        if name in bank and not persisted_newer:
            return
        bank[name] = coerce_var_value(value)
        fallback.append(name)

    # ---- ① 项目级：只能读 api_id IS NULL 的行 ----
    # ⚠️ 这道谓词是承重的：漏了它，接口级行会被当项目级值渲染（见 docstring）。
    # 口径与变量页**故意不同**（变量页用并集 `scope=='global' OR api_id IS NULL`，
    # 见 `bank.py::_project_scope_clause`）：差异只在脏行上显现，两族都不是脏数据的
    # 解法（解法在写入端，已落地）。改任何一侧前先读
    # `mock.py::_load_bank_vars` 里「分桶只认 api_id」那节。
    if wanted:
        try:
            rows = await session.execute(
                select(BankVariable.name, BankVariable.value, BankVariable.updated_at).where(
                    BankVariable.project_id == project_id,
                    BankVariable.api_id.is_(None),
                    BankVariable.name.in_(sorted(wanted)),
                )
            )
            for name, value, updated_at in rows.all():
                if value is None:
                    continue
                _merge_global(name, value, updated_at)
        except Exception as e:  # noqa: BLE001 —— 回退失败只损失兜底，不拖垮预览
            logger.warning("读取项目级变量当前值失败（预览无回退）：%s: %s",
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
            for name, value in rows.all():
                if value is None:
                    continue
                # 接口级的**本次请求期捕获**不在这里：预览不执行前置步骤
                # （见本函数开头）。这里喂的是该接口的**持久值**，也就是真跑时
                # 被本次捕获覆盖前的兜底值 —— 与真跑同源，不是近似。
                iface_bank[name] = coerce_var_value(value)
                fallback.append(name)
        except Exception as e:  # noqa: BLE001 —— 同上，只损失兜底
            logger.warning("读取接口级变量当前值失败（预览无兜底）：%s: %s",
                           type(e).__name__, e)
    if not bank and not iface_bank:
        # 快照没有、变量表也没有：仍然返回空命名空间，让
        # friendly_undefined_error 走「还没记录到调用值，去点试一试」那句
        return ctx, empty
    vars_ctx = dict(ctx["vars"])
    if bank:
        vars_ctx["global"] = bank
    if iface_bank:
        vars_ctx["interface"] = iface_bank
    ctx["vars"] = vars_ctx
    return ctx, PreviewSnapshot(
        used=True,
        stale=any(v.stale for v in used),
        ops=[PreviewSnapshotOp(**v.as_dict()) for v in used],
        fallback=fallback,
    )


async def _may_read_project_vars(session: AsyncSession, user: Any, project_id: int) -> bool:
    """调用方有资格读这个项目的**持久值**吗（与 require_member 同一口径）。

    名字是 ``_may_read_project_vars`` 而不是 ``_may_read_snapshots``
    （2026-10-14 二期 Task 10 改名）：这道闸在 ``_build_ctx_with_snapshot`` 里
    位于**两条**读路径之前 —— ① 捕获快照（B 方案的结构样例）与 ② 变量表的
    项目级/接口级持久值。一期返工给预览加了第 ② 条读路径（spec §5.3 的拆读），
    旧名字只提快照，会让人以为变量表那条**另有闸门或不需要闸门**，
    而它的泄露面一样实：换一个数字就能读到别的项目变量表里的真值。
    （覆盖第 ② 条的用例：``tests/test_preview_vars_read_table.py`` 的两条
    ``..._denies_non_member_...``。）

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
        return {"code": e.code, "message": _scrub_msg(e.message), "path": e.path}
    return {
        "code": "internal_error",
        "message": _scrub_msg(f"{type(e).__name__}: {e}"),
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

@router.post("/preview", response_model=PreviewResponse)
async def preview(
    payload: PreviewRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
) -> PreviewResponse:
    """渲染一段模板。前端编辑器实时预览用。

    传 ``project_id`` 时会把「上次快照」喂进 ``${vars.global.*}``（仍**不执行**
    前置步骤），并在 ``snapshot`` 里回传新鲜度标注所需的全部信息。
    ``project_id`` 是客户端传的：快照里含非敏感变量的真实片段，所以
    读之前必须过成员闸（见 ``_may_read_project_vars``），否则换个数字就能读
    到别的项目捕获到的样例。
    传 ``api_id`` 时另把**该接口**的接口级持久值喂进 ``${vars.interface.*}``
    （两个命名空间各读各的表，见 ``_build_ctx_with_snapshot``）。
    """
    mode = _detect_mode(payload.template, payload.mode)
    ctx, snapshot = await _build_ctx_with_snapshot(
        payload.request, session, user, payload.project_id, payload.template,
        payload.api_id,
    )
    try:
        if mode == "json":
            try:
                output = render_json(payload.template, ctx)
            except TemplateRenderError as e:
                # auto 模式下：声明 json 但实际不是，回退文本，便于排查
                if e.code == "json_parse_error" and payload.mode == "auto":
                    output = render_text(payload.template, ctx)
                    mode = "text"
                else:
                    raise
        else:
            output = render_text(payload.template, ctx)
    except Exception as e:  # noqa: BLE001 - 预览要把所有错误返回给前端
        # 快照标注**连同错误一起**回传：渲染失败时用户同样需要知道
        # "上一次的值是什么时候的、配置改过没有"
        return PreviewResponse(
            ok=False, mode=mode, error=_err_dict(e), snapshot=snapshot,
        )
    return PreviewResponse(ok=True, mode=mode, output=output, snapshot=snapshot)


def _walk_validate(node: Any, path: str, issues: list[ValidateIssue]) -> None:
    """递归校验 JSON 模板里的指令用法。仅做"形状对不对"，不真求值。

    issue.path 命名约定（必须和 ``_index_json_positions`` 完全一致）：
    根用 ``$``，对象 key 用 ``.`` 拼接（包含 ``$if`` 这种 ``$`` 前缀指令），
    数组元素用 ``[i]``。这样 ``_attach_pos`` 才能用 path 反查到源码位置。
    """
    if isinstance(node, dict):
        if "$if" in node and not isinstance(node["$if"], str):
            issues.append(
                ValidateIssue(
                    level="error",
                    code="if_must_be_str",
                    message="$if 的值必须是字符串表达式",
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
                        path=f"{path}.$switch",
                    )
                )
            else:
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
                                path=f"{path}.$switch[{i}]",
                            )
                        )
        if "$set" in node and not isinstance(node["$set"], dict):
            issues.append(
                ValidateIssue(
                    level="error",
                    code="set_must_be_dict",
                    message="$set 的值必须是对象",
                    path=f"{path}.$set",
                )
            )
        # M12-A：$repeat 必须出现在「数组首元素是字符串 "${repeat(...)}"」的位置；
        # 在对象里直接写 {"$repeat": ...} 是常见误用，给出明确报错
        if "$repeat" in node:
            issues.append(
                ValidateIssue(
                    level="error",
                    code="repeat_misplaced",
                    message='$repeat 不能作为对象 key 使用；请改写为数组首元素 "${repeat(...)}"',
                    path=f"{path}.$repeat",
                )
            )
        for k, v in node.items():
            # $set / $if / $switch 的子节点也要继续走，否则嵌套在指令里的
            # 业务键校不到——但要走到「逻辑子树」而不是指令字面值本身：
            # - $set: 值是 {var: expr}，每个 expr 子树都要 walk
            # - $switch[i].then / $if 的 $then/$else：都走
            if k == "$then" or k == "$else":
                _walk_validate(v, f"{path}.{k}", issues)
            elif k == "$set" and isinstance(v, dict):
                for vk, vv in v.items():
                    _walk_validate(vv, f"{path}.$set.{vk}", issues)
            elif k == "$switch" and isinstance(v, list):
                for i, branch in enumerate(v):
                    if isinstance(branch, dict):
                        for bk, bv in branch.items():
                            _walk_validate(
                                bv, f"{path}.$switch[{i}].{bk}", issues,
                            )
            elif k.startswith("$"):
                continue
            else:
                _walk_validate(v, f"{path}.{k}", issues)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk_validate(v, f"{path}[{i}]", issues)


@router.post("/validate", response_model=ValidateResponse)
async def validate(
    payload: ValidateRequest,
    _user=Depends(get_current_user),
) -> ValidateResponse:
    """静态校验：JSON 结构、占位符配对、$if/$switch/$set 形状。"""
    template = payload.template
    mode = _detect_mode(template, payload.mode)
    issues: list[ValidateIssue] = []

    # 占位符扫描（手写状态机不会抛，留 try 防御）
    try:
        _scan_placeholders(template or "")
    except Exception as e:  # pragma: no cover
        issues.append(
            ValidateIssue(
                level="error",
                code="placeholder_scan_error",
                message=f"占位符扫描失败：{e}",
            )
        )

    if mode == "json" and (template or "").strip():
        try:
            tree = json.loads(template)
        except json.JSONDecodeError as e:
            msg = friendly_json_error(e)
            # 用户最常踩的坑：在 JSON 值位置写裸 ${...} 表达式（非合法 JSON）。
            # 整段 "${expr}" 会被 _render_string 还原为原始类型，这里提示加引号，
            # 顺带澄清"加引号会让 int/bool 退化为字符串"的常见误解。
            if "${" in template:
                msg += (
                    "；若在值位置使用了 ${...} 模板表达式，需用引号包裹"
                    "（如 \"${random_int(1,100)}\"），整段表达式会自动"
                    "还原为原始类型（int/bool 不会变成字符串）"
                )
            issues.append(
                ValidateIssue(
                    level="error",
                    code="json_parse_error",
                    message=msg,
                    line=e.lineno,
                    column=e.colno,
                )
            )
        else:
            _walk_validate(tree, "$", issues)
            # JSON 解析成功的情况下，再扫一遍源码建立 path → (line,col) 索引，
            # 把上面 walker 产出的所有 issue 补上行/列，让前端 Monaco 能精确高亮。
            positions = _index_json_positions(template)
            issues = [_attach_pos(i, positions) for i in issues]

    return ValidateResponse(
        ok=not any(i.level == "error" for i in issues),
        mode=mode,
        issues=issues,
    )


@router.post("/try", response_model=TryResponse)
async def try_expression(
    payload: TryRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
) -> TryResponse:
    """单表达式试用。前端 VarInput 的 hover 回显调这里。"""
    # 与实时预览同一条取数链路：有 project_id 就读快照 + 变量表当前值喂
    # vars.global（有 api_id 时另喂 vars.interface）。⚠️ expression 是**裸表达式**
    # （`vars.global.bcd`，没有 ${}），而占位符扫描只认 `${...}` 形式 —— 直接传会
    # 提取到空集、早早退成 "没有快照"，hover 照样取不到值。这里包一层 ${} 再传。
    if payload.project_id is not None:
        ctx, _snap = await _build_ctx_with_snapshot(
            payload.request, session, user, payload.project_id,
            '${' + payload.expression + '}',
            payload.api_id,
        )
    else:
        ctx = _build_ctx(payload.request)
    # R2 红队 D2：裸 eval 无预算，range(1e8) 可卡死事件循环；压入 5s 渲染预算
    #（协作式 deadline，超时抛 render_timeout，经 _err_dict 脱敏返回）。
    begin_render()
    try:
        try:
            value = eval_expression(payload.expression, ctx)
        except Exception as e:  # noqa: BLE001
            return TryResponse(ok=False, error=_err_dict(e))
        # 转为可 JSON 化的形式：datetime / set 等会兜底转 str
        try:
            serialized = json.loads(json.dumps(value, default=str, ensure_ascii=False))
        except Exception:
            serialized = str(value)
        # R2 红队 D2：try 是成员网关但仍需输出上限（'x'*1e8 可产出百 MB 响应）
        if len(json.dumps(serialized, ensure_ascii=False)) > 1_000_000:
            return TryResponse(ok=False, error={
                "code": "output_too_large",
                "message": "试运行输出超过上限 1000000 字符",
                "path": None,
            })
        return TryResponse(ok=True, value=serialized, type=type(value).__name__)
    finally:
        end_render()


@router.get("/faker/locales")
async def faker_locales_list(
    _user=Depends(get_current_user),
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
    return {
        "default": faker_locales.DEFAULT_LOCALE,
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
# 用户手册（中文 markdown）
# ---------------------------------------------------------------------------

# 手册文件相对位置：仓库根 docs/user-manual.md
# 启动时一次性读到内存里；改动后需要重启服务（这是个低频文档）
def _find_manual_path() -> Path | None:
    """查找用户手册文件，兼容源码仓库与容器部署两种目录结构。"""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "docs" / "user-manual.md",  # 源码仓库根
        here.parents[2] / "docs" / "user-manual.md",  # 容器 /app/docs
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _load_manual() -> str:
    """读取手册 markdown。文件不存在时返回占位提示。"""
    path = _find_manual_path()
    if path is None:
        return "# 用户手册\n\n手册文件未找到，请联系管理员部署 docs/user-manual.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return "# 用户手册\n\n手册文件未找到，请联系管理员部署 docs/user-manual.md"


_MANUAL_CACHE: str | None = None
_MANUAL_MTIME: float | None = None


def _get_manual() -> str:
    """带 mtime 检查的轻量缓存：文件变动时自动重载。"""
    global _MANUAL_CACHE
    global _MANUAL_MTIME
    path = _find_manual_path()
    if path is not None:
        mtime = path.stat().st_mtime
        if _MANUAL_CACHE is None or mtime != _MANUAL_MTIME:
            _MANUAL_CACHE = _load_manual()
            _MANUAL_MTIME = mtime
    elif _MANUAL_CACHE is None:
        _MANUAL_CACHE = _load_manual()
    return _MANUAL_CACHE


@router.get("/manual")
async def manual() -> dict[str, Any]:
    """返回用户手册原始 markdown 文本，前端自己渲染（marked / md-editor）。

    无需登录认证——这是一个公开帮助文档。
    """
    return {"format": "markdown", "content": _get_manual()}
