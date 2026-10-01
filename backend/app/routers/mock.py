"""Mock 引擎入口路由。

捕获形如 `/mock/{project_code}/{sub_path:path}` 的请求，走匹配引擎找到对应
example 后返回；同时记录请求日志。

注意：
- 本路由必须在 /api/v1 之后注册，避免覆盖管理后台接口
- /api/v1, /docs, /openapi.json 等保留路径在路由阶段已被先匹配，不会触达此处
- 但为了双保险，进入处理前检测 project_code 是不是保留字（api/docs/...）
- M3-D 起接入模板引擎：根据响应 Content-Type 自动选择 JSON / 文本模式
  - 默认（application/json）：先按 JSON AST 解析，识别 $if/$repeat/$set/...；
    若 body 不是合法 JSON 则回退文本模式（兼容裸字符串老用例）。
  - 其他 Content-Type：仅做 ${expr} 插值。
  - 模板抛错：返回 500 + template_render_failed 错误体，日志 matched_rule=render_failed。

所有 HTTP 方法都接：用 api_route 注册全方法处理。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from app.db import get_session
from app.errors import AppError, ErrorCode
from app.models.bank_operation import BankOperation
from app.models.bank_variable import (
    VALUE_MAX_BYTES,
    BankVariable,
    value_fits_column,
    value_size_facts,
    value_size_message,
)
from app.models.data_source import DataSource
from app.models.api import Api
from app.models.example import ApiExample
from app.services.log_writer import write_log
from app.services.mock_router import (
    match_request,
    missing_condition_keys,
    suggest_apis,
)
from app.services.step_runner import (
    check_datasource_project_access,
    execute_steps_detailed,
    resolve_datasource,
    resolve_step_timeout_ms,
)
from app.models.project import Project
from sqlalchemy import select
from app.template import (
    TemplateRenderError,
    render_json,
    render_text,
    scan_placeholders,
)
from app.template.context import build_default_context
from app.template.manual import list_functions
from app.reserved_paths import ALL_RESERVED_SEGMENTS

logger = logging.getLogger(__name__)

# 前后置步骤的超时是"每步各自计时"（step_runner.STEP_TIMEOUT_DEFAULT_MS=10s，
# 按步可调），不再有整段预算：步骤之间不互相挤占时间，慢步骤只拖慢自己。
# 下面这条只是排障用的慢请求线（只 warning，不拦截），不是超时上限。
STEPS_TOTAL_WARN_MS = 8000
# 后置输入的响应 body 上限：文本超 4KB 截断后再进 binds（防大响应灌进执行上下文）。
POST_RESPONSE_TRUNCATE = 4096
# 单个写回值的落库上限：与手动建/改变量**共用** bank_variable.VALUE_MAX_BYTES
# （MySQL TEXT 列 65535 **字节**）。按字节判，不按字符：表是 utf8mb4，汉字 3 字节、
# emoji 4 字节，按字符判对中文是假闸门（实测 21846 个汉字 = 21846 字符能过
# 60000 字符的线，却有 65538 字节 > 65535，insert 时抛 DataError(1406) 500 逃逸）。
# 超限跳过该变量并记一条可见的明细行（见 _upsert_project_writes），不截断入库
# ——半截 JSON 比缺失更误导。
MAX_WRITE_VALUE_BYTES = VALUE_MAX_BYTES  # 写回路径的同义名（读代码时更清楚）

# 保留路径前缀（第一段就是这些值时，绝对不走 mock 引擎）
# 保留段来源：backend/app/reserved_paths.py，避免多处维护
_RESERVED_PREFIXES = ALL_RESERVED_SEGMENTS

router = APIRouter()


def _safe_exc_detail(exc: BaseException, limit: int = 500) -> str:
    """取异常原文（截断）供服务端日志用；`__str__` 自己抛异常时退化为类名占位。

    为什么必须有这层：logger.warning 的实参在**调用点**就求值（logging 只延迟
    `%` 插值），所以 `str(e)` 是在任何 try 之外执行的——脏异常（驱动/三方库里
    `__str__` 会抛的异常）会让这行日志自己把原异常顶掉、重新逃逸成裸 500，
    等于兜底分支又开了个逃逸口。
    """
    try:
        return str(exc)[:limit]
    except Exception:  # noqa: BLE001 —— 脏异常兜底，这里绝不能再抛
        return f"<{type(exc).__name__} 的 str() 不可用>"


def _client_ip(request: Request) -> str | None:
    """优先取 X-Forwarded-For 首段，没有则用直连地址。"""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    if request.client:
        return request.client.host
    return None


def _headers_dict(headers) -> dict[str, str]:
    """starlette Headers 转成普通 dict（保留原始 key 大小写）。"""
    return {k: v for k, v in headers.items()}


def _query_dict(request: Request) -> dict[str, str]:
    """同名参数取最后一个值（Starlette QueryParams 语义），简化模板上下文。
    与表单 body 解析、match_query 保持一致。"""
    return {k: v for k, v in request.query_params.items()}


async def _resolve_and_run_steps(
    session, project_id: int, steps: list,
    binds: dict | None = None,
    *,
    phase: str = "前置",
    details: list | None = None,
    user: Any = None,
) -> tuple[dict, dict]:
    """解析并按序执行 Api 级 pre/post_steps 引用的数据银行操作。

    steps 形如 [{"op_id": 5}, {"op_id": 6}]；操作必须属于同一项目。
    步骤可带可选降级配置 {"op_id": 5, "required": false, "fallback": {"token": "x"}}
    （REQ-048）：可选步骤失败时用 fallback 变量继续，不阻断渲染。
    返回 (bank, project_writes)：bank 进 ${vars.bank.*}；project_writes
    形如 {变量名: {"value": 值, "source": 操作名}}，由调用方 upsert
    bank_variables。details 列表由执行器逐项填充步骤明细。
    phase 仅影响错误文案（"前置"/"后置"）。
    每步超时由步骤配置自带（timeout_ms，缺省 10s），本函数不再设整段上限。
    user：调用方身份；mock 公开渲染传 None（匿名）。门**只查项目级**
    （用户规则 2026-09-30：调用所有人都可以调）——所以匿名渲染遇到项目已授权
    的跟随源照常放行；「谁有权把这个项目配置指向预设」的问在 bank.py 建/改操作
    的编辑闸上，那儿才有个人级。项目级门不过的步骤按 required 语义失败
    （必填抛错阻断渲染；可选记 skipped、用 fallback 继续）。
    """
    kind = "pre_steps" if phase == "前置" else "post_steps"
    ops: list = []
    cfgs: list = []
    skipped_fb: dict = {}
    project = await session.get(Project, project_id)
    # 解析期失败（形态非法/操作不存在/缺少数据源）同样记明细行，
    # 否则"一行合记"里看不到是哪一步配错了；op 未解析出时名用 op_id 回退。
    # 这里刻意**不记** timeout_ms（理由见下方 skipped 分支的注释）：没解析出
    # 可执行对象就没有"实际生效"可言。回归护栏见
    # tests/test_post_steps.py::test_pre_required_step_denied_grant_detail_has_no_timeout。
    def _resolution_failed(code, op_name: str, message: str) -> AppError:
        if details is not None:
            details.append({
                "op_name": op_name,
                "ms": 0,
                "status": "failed",
                "error": message,
                "captured_vars": [],
                "captured": {},
            })
        return AppError(code, message)

    for idx, step in enumerate(steps or [], start=1):
        if not isinstance(step, dict) or not step.get("op_id"):
            raise _resolution_failed(
                ErrorCode.BAD_REQUEST,
                f"步骤#{idx}（配置非法）",
                f'{kind} 元素必须是 {{"op_id": <数据银行操作ID>}}，'
                '可附带 "required": false 与 "fallback": {变量: 值}',
            )
        fb = step.get("fallback", None)
        if fb is not None and not isinstance(fb, dict):
            raise _resolution_failed(
                ErrorCode.BAD_REQUEST,
                f"步骤#{idx}（配置非法）", f"{kind} fallback 必须是对象"
            )
        op = (
            await session.execute(
                select(BankOperation).where(
                    BankOperation.id == step["op_id"],
                    BankOperation.project_id == project_id,
                )
            )
        ).scalar_one_or_none()
        if op is None:
            raise _resolution_failed(
                ErrorCode.NOT_FOUND,
                f"op_id={step['op_id']}（不存在）",
                f"{phase}步骤#{idx}引用的数据银行操作 {step['op_id']} 不存在",
            )
        ds = None
        if op.op_type == "db_query":
            if op.datasource_id is None:
                raise _resolution_failed(
                    ErrorCode.BAD_REQUEST,
                    op.name,
                    f"{phase}步骤#{idx}操作 {op.name!r} 缺少数据源",
                )
            ds = (
                await session.execute(
                    select(DataSource).where(
                        DataSource.id == op.datasource_id,
                        DataSource.project_id == project_id,
                    )
                )
            ).scalar_one_or_none()
            if ds is not None:
                # 统一门 + 活读：自建/快照直接过。**只走项目级**（用户规则
                # 2026-09-30：调用所有人都可以调）——所以公开匿名渲染（user=None）
                # 在这里不再被拦；「谁能把这个项目配置指向预设」的问留在
                # bank.py 的建/改操作编辑闸上。
                try:
                    await check_datasource_project_access(session, project, ds)
                except AppError as e:
                    if step.get("required", True):
                        raise _resolution_failed(
                            e.code_enum, op.name,
                            f"{phase}步骤#{idx}「{op.name}」无权执行：{e.message}",
                        )
                    if details is not None:
                        # 这一处**要**带 timeout_ms，而上面 _resolution_failed
                        # 那几处刻意不带——两者语义不同，别当成"漏写"顺手补齐：
                        #
                        # · 这里：op 已解析出来、步骤配置也已在手上，这个数一旦
                        #   放行就立刻生效（execute_steps_detailed 内部正是用
                        #   resolve_step_timeout_ms(cfg["timeout_ms"]) 算它），
                        #   恰恰是排障最想看的值。手册承诺"步骤明细里记着每步实际
                        #   生效的超时毫秒数"，缺这一行就是静默口子。
                        # · _resolution_failed 那几处：形态非法/操作不存在/缺数据
                        #   源，压根没解析出可执行对象，"实际生效"无对应物，记一
                        #   个数等于在日志里造一条不存在的执行事实。
                        #
                        # 归一必须走同一个 resolve_step_timeout_ms（步骤配置为准、
                        # 缺省 10s、夹到 [100ms,30s]），不要就地 max/min 另写一份。
                        details.append({
                            "op_name": op.name,
                            "ms": 0,
                            "status": "skipped",
                            "error": f"无权执行：{e.message}",
                            "captured_vars": [],
                            "captured": {},
                            "timeout_ms": resolve_step_timeout_ms(
                                step.get("timeout_ms")
                            ),
                        })
                    if isinstance(fb, dict):
                        skipped_fb.update(fb)
                    continue
                ds = await resolve_datasource(session, ds)
        cfgs.append(step)
        ops.append((op, ds))
    bank, project_writes, _ = await execute_steps_detailed(
        ops, cfgs, binds, phase=phase, details=details,
        # 传 session → 顺手把本次捕获记进「上次快照」表（供实时预览当样例）。
        # 不传就不记，两者互不影响：快照写失败也不会影响本次响应。
        session=session,
    )
    if skipped_fb:
        # 可选门失败步的 fallback：合在真实 bank 之下（真实捕获优先；
        # 与执行器内“失败位置顺序合并”在同名早捕获极端下有差异，已注释说明）。
        bank = {**skipped_fb, **bank}
    return bank, project_writes


async def _load_project_vars(session, project_id: int) -> dict:
    """重载项目手动变量（含写回行），供模板 vars.project 上下文使用。"""
    rows = (
        await session.execute(
            select(BankVariable).where(BankVariable.project_id == project_id)
        )
    ).scalars().all()
    return {v.name: v.value for v in rows}


def _serialize_write_value(value):
    """写回值序列化：bank_variables.value 是 Text，标量转 str，结构转 JSON。"""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


async def _upsert_project_writes(
    session, project_id: int, project_writes: dict, details: list | None = None,
) -> None:
    """把 scope=project 的捕获逐项 upsert bank_variables。

    同项目同名 update 值并置 source=操作名（超 20 字符截断，防 MySQL
    严格模式 500）；不存在则 insert。单值超 MAX_WRITE_VALUE_BYTES（按**字节**，
    见常量处注释）跳过该变量，不截断入库。并发同名撞唯一约束/死锁等
    DB 异常时回滚重试一次，仍失败则 best-effort 放弃（记 warning），
    写回是增值语义，**绝不打断 mock 响应**。

    **跳过必须让用户看得见**（2026-09-30）：原先只有服务端 logger.warning，
    用户看到的是「变量就是没出来，也没人告诉他为什么」——会误以为自己规则写错。
    可见性落在**调用日志的 steps_detail**（details 列表，调用方传进来），
    而不是 mock 响应体/状态/头（那会破坏"写回不打断响应"的语义）。

    为什么选 steps_detail 这一个面（最小侵入）：
    - 零 DDL、零新表、零前端改动：明细本来就是 JSON 列，LogDetailDrawer 的
      「步骤」页签原样渲染它，status=skipped + error 是**已有**契约
      （可选步骤降级一直在用），所以不需要新增字段的渲染代码。
    - 与请求一一对应：谁触发的这次写回、哪个操作捕获的，同一条日志里能对上。
    - 另外两个候选都更差：变量列表页（GET /bank-variables）只能反映已落库的行，
      被跳过的变量压根没有行，没地方挂提示；项目审计日志记的是人的写操作，
      放服务端的写回降级事件属于串错味道。
    """
    # 跳过项**先攒着**、跑完再一次性记进 details：_apply 在失败时会重跑一次，
    # 直接在 _apply 里 append 会把同一条提示记两遍。
    skipped: list[tuple[str, str]] = []

    async def _apply() -> None:
        skipped.clear()
        for name, item in (project_writes or {}).items():
            value = _serialize_write_value((item or {}).get("value"))
            # 判据走 value_fits_column（内部 try 住 UnicodeEncodeError）：
            # 捕获值里带孤立代理时 .encode("utf-8") 会抛，在判据里抛就是
            # 一个新的 500 逃逸口，而不是"跳过一个装不下的值"。
            if isinstance(value, str) and not value_fits_column(value):
                skipped.append((name, value))
                logger.warning(
                    "项目变量写回跳过（值%s，单值上限 %s 字节）：project=%s name=%s",
                    value_size_facts(value), MAX_WRITE_VALUE_BYTES, project_id, name,
                )
                continue
            source = str((item or {}).get("source") or "")[:20]
            row = (
                await session.execute(
                    select(BankVariable).where(
                        BankVariable.project_id == project_id,
                        BankVariable.name == name,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                session.add(BankVariable(
                    project_id=project_id,
                    name=name,
                    value=value,
                    scope="project",
                    source=source or "回写",
                ))
            else:
                row.value = value
                if source:
                    row.source = source

    try:
        await _apply()
        await session.commit()
    except Exception as e:  # noqa: BLE001 —— 唯一冲突/死锁/连接抖动都重试一次
        logger.warning("项目变量写回失败，回滚重试：project=%s err=%s",
                       project_id, e)
        await session.rollback()
        try:
            await _apply()
            await session.commit()
        except Exception as e2:  # noqa: BLE001 —— 写回失败不打断响应
            logger.warning("项目变量写回重试仍失败，已放弃：project=%s err=%s",
                           project_id, e2)
            await session.rollback()

    # 记明细放在重试之外：无论写回最终成功还是被放弃，降级这件事本身都要可见
    if details is not None:
        for name, value in skipped:
            # kind 标记这行**不是**一个步骤（是写回降级事件），免得用户把
            # status=skipped 读成"这一步被跳过了"；error 那句话是给人看的原文。
            details.append({
                "op_name": f"写回变量「{name}」",
                "ms": 0,
                "status": "skipped",
                "kind": "write_skipped",
                "error": value_size_message(name, value, action="因值过大未写回"),
                "captured_vars": [],
                "captured": {},
            })


# 响应头自动识别守卫的“已知”集合（与前端 varTokens.shouldRender、手册 §6.2
# 三方对账，R2 契约审计）：
# - 函数库函数名（注册表实证：random_str/random_int/uuid_v4/uuid_short/now/…，
#   无 upper/lower/裸 uuid；动态取注册表，不硬编码）
# - request. / faker. / path. / vars.bank. / vars.project. 前缀
# 其余（裸表达式/字符串字面量/dict 字面量/未知函数）一律按字面量透出，永不求值。
_HEADER_KNOWN_NS = ("request.", "faker.", "path.", "vars.bank.", "vars.project.")
_HEADER_FN_CALL_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_HEADER_FN_NAMES = frozenset(f["name"] for f in list_functions())


def _header_expr_known(expr: str) -> bool:
    """单个占位符内层表达式是否“已知”（可渲染）。"""
    s = expr.strip()
    if s.startswith(_HEADER_KNOWN_NS):
        return True
    m = _HEADER_FN_CALL_RE.match(s)
    return bool(m) and m.group(1) in _HEADER_FN_NAMES


def _render_header_value(raw: str, ctx: dict, example_id, key: str) -> str | None:
    """渲染单条 Stub 响应头 value；返回 None 表示跳过该头（调用处不写入）。

    - key 含 CR/LF → warning + None（key 从未检查是旧缺口，防响应头注入）
    - render_text 抛错（TemplateRenderError 及 _to_string 的 TypeError/ValueError 等）
      → warning + 保底原文；保底原文仍含 CR/LF → warning + None
    - 渲染结果含 CR/LF → warning + None（自带换行的存储值也不得写入）
    - 日志只记 example_id/key/code，不记模板原文（脱敏）
    """
    ks = str(key)
    if "\r" in ks or "\n" in ks:
        logger.warning("响应头 key 含换行已跳过：example=%s key=%s", example_id, ks)
        return None
    # 自动识别守卫：占位符不全“已知”则整值按字面量透出（不求值，防存量误伤；
    # 无占位符走 render_text 纯透出分支，与旧行为一致）
    placeholders = scan_placeholders(raw)
    if placeholders and not all(
        expr is None or _header_expr_known(expr) for _, _, expr in placeholders
    ):
        candidate = raw
    else:
        try:
            candidate = render_text(raw, ctx)
        except Exception as e:
            logger.warning(
                "响应头渲染失败保底原文：example=%s key=%s code=%s",
                example_id, ks, getattr(e, "code", type(e).__name__),
            )
            candidate = raw
    if "\r" in candidate or "\n" in candidate:
        logger.warning("响应头含换行已跳过：example=%s key=%s", example_id, ks)
        return None
    return candidate


@router.api_route(
    "/mock/{project_code}/{sub_path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def mock_entry(
    project_code: str,
    sub_path: str,
    request: Request,
    session=Depends(get_session),
) -> Response:
    """Mock 引擎入口。"""
    # 防御性：保留前缀直接 404，避免覆盖 /api/* 等
    if project_code in _RESERVED_PREFIXES:
        return Response(status_code=404, content="not found")

    started = time.perf_counter()

    # 兜底拿请求体（HEAD/GET 没 body 也安全）
    try:
        body_bytes = await request.body()
        body_text = body_bytes.decode("utf-8", errors="replace") if body_bytes else None
    except Exception:
        body_text = None

    headers = _headers_dict(request.headers)
    query = _query_dict(request)
    # mock 引擎里的 sub_path 必须以 "/" 开头，FastAPI 默认不带，这里补
    full_sub_path = "/" + sub_path if not sub_path.startswith("/") else sub_path

    result = await match_request(
        session,
        project_code,
        request.method,
        full_sub_path,
        headers,
        query,
        body=body_text,
    )

    # 预先查找项目 ID，即使未命中也能正确记录日志
    project_id_for_log: int | None = None
    disabled_project = None
    if result is not None:
        project_id_for_log = result.project.id
        if getattr(result.project, "is_disabled", False):
            disabled_project = result.project
    else:
        # 未命中时也尝试查找项目，以便关联日志
        proj = (
            await session.execute(
                select(Project).where(Project.code == project_code)
            )
        ).scalar_one_or_none()
        if proj is not None:
            project_id_for_log = proj.id
            if getattr(proj, "is_disabled", False):
                disabled_project = proj

    elapsed = int((time.perf_counter() - started) * 1000)

    # 情况零：项目已禁用——Mock 停止服务，返回 503（管理端照常可用，随时可重新启用）
    if disabled_project is not None:
        err_body = json.dumps(
            {"error": "project_disabled", "message": "project is disabled"},
            ensure_ascii=False,
        )
        err_headers = {"Content-Type": "application/json", "Vary": "Origin"}
        await write_log(
            session,
            project_id=disabled_project.id,
            api_id=None,
            api_name=None,
            example_id=None,
            example_name=None,
            request_method=request.method,
            request_path=str(request.url.path),
            request_headers=headers,
            request_query=query,
            request_body=body_text,
            response_status=503,
            response_headers=err_headers,
            response_body=err_body,
            latency_ms=elapsed,
            client_ip=_client_ip(request),
            matched_rule="project_disabled",
        )
        return Response(status_code=503, content=err_body, headers=err_headers)

    # 情况一：未命中接口（project 不存在 / 没有匹配的 API / path 不匹配）
    if result is None:
        # REQ-026：项目存在时给出最疑似的 3 个接口
        suggestions: list = []
        if project_id_for_log is not None:
            candidates = (
                (
                    await session.execute(
                        select(Api).where(Api.project_id == project_id_for_log)
                    )
                )
                .scalars()
                .all()
            )
            suggestions = suggest_apis(candidates, request.method, full_sub_path)
        err_body = json.dumps(
            {"error": "not_found_api", "message": "not found api",
             "suggestions": suggestions},
            ensure_ascii=False,
        )
        err_headers = {"Content-Type": "application/json", "Vary": "Origin"}
        await write_log(
            session,
            project_id=project_id_for_log,
            api_id=None,
            api_name=None,
            example_id=None,
            example_name=None,
            request_method=request.method,
            request_path=str(request.url.path),
            request_headers=headers,
            request_query=query,
            request_body=body_text,
            response_status=404,
            response_headers=err_headers,
            response_body=err_body,
            latency_ms=elapsed,
            client_ip=_client_ip(request),
            matched_rule="not_found_api",
        )
        return Response(status_code=404, content=err_body, headers=err_headers)

    # 情况二：命中接口但没有可用的响应模板（example）
    if result.example is None:
        # REQ-026：指出各模板缺失的关键条件键
        siblings = (
            (
                await session.execute(
                    select(ApiExample).where(ApiExample.api_id == result.api.id)
                )
            )
            .scalars()
            .all()
        )
        err_body = json.dumps(
            {"error": "not_matched", "message": "not found matched",
             "missing": missing_condition_keys(siblings, headers, query)},
            ensure_ascii=False,
        )
        err_headers = {"Content-Type": "application/json", "Vary": "Origin"}
        await write_log(
            session,
            project_id=result.project.id,
            api_id=result.api.id,
            api_name=result.api.name or result.api.path,
            example_id=None,
            example_name=None,
            request_method=request.method,
            request_path=str(request.url.path),
            request_headers=headers,
            request_query=query,
            request_body=body_text,
            response_status=406,
            response_headers=err_headers,
            response_body=err_body,
            latency_ms=elapsed,
            client_ip=_client_ip(request),
            matched_rule="not_matched",
        )
        return Response(status_code=406, content=err_body, headers=err_headers)

    example = result.example
    project = result.project

    # 合并 headers：项目级 global_headers 先合（保持原样，不渲染）；
    # Stub 级 example.response_headers 在模板 ctx 构建后渲染（见下文）。
    # isinstance 防御：JSON 列值理论上是 dict（schema 拦截），但历史库/手改库
    # 可能存了 list/str——免认证热路径宁可丢响应头也不能 500
    final_headers: dict[str, str] = {}
    if isinstance(project.global_headers, dict):
        for k, v in project.global_headers.items():
            final_headers[str(k)] = str(v)

    # ---- 数据银行：项目变量 + 前后置步骤（0037 起 Api 级，模板级回落）--
    # 手动变量 → ${vars.project.*}；步骤捕获 → ${vars.bank.*}；
    # scope=project 的捕获写回 bank_variables（source=操作名），落库后重载
    # vars.project，保证同请求后续模板可见。
    vars_ctx: dict = {"bank": {}, "project": {}}
    vars_ctx["project"] = await _load_project_vars(session, project.id)

    # 请求体 JSON 解析提前：前后置 binds 共用（:request.body.*）。
    body_json = None
    if body_text:
        try:
            body_json = json.loads(body_text)
        except (json.JSONDecodeError, TypeError):
            body_json = None

    def _request_binds() -> dict:
        # REQ-047：SQL 参数绑定上下文（query/headers/body/path/method）
        return {
            "query": query,
            "headers": {str(k).lower(): v for k, v in headers.items()},
            "body": body_json,
            "path": full_sub_path,
            "method": request.method,
        }

    # Api 级优先；api 列为空且模板有值时回落模板级 + warning（存量兼容）。
    # ApiExample.pre_steps 列保留不删，回落是其唯一剩余职责。
    pre_cfg = result.api.pre_steps or None
    if not pre_cfg and example.pre_steps:
        logger.warning(
            "api %s 未配置 pre_steps，回落模板 example=%s 的前置步骤（api 级优先）",
            result.api.id, example.id,
        )
        pre_cfg = example.pre_steps
    post_cfg = result.api.post_steps or None

    pre_steps_error: AppError | None = None
    post_steps_error: AppError | None = None
    pre_details: list = []
    post_details: list = []
    pre_phase_ms = 0
    post_phase_ms = 0
    render_ms = 0
    if pre_cfg:
        t_pre = time.perf_counter()
        try:
            pre_bank, pre_writes = await _resolve_and_run_steps(
                session, project.id, pre_cfg,
                binds=_request_binds(), phase="前置", details=pre_details,
            )
            vars_ctx["bank"] = pre_bank
            if pre_writes:
                await _upsert_project_writes(
                    session, project.id, pre_writes, details=pre_details,
                )
                vars_ctx["project"] = await _load_project_vars(session, project.id)
        except AppError as e:
            # 生产排障主入口：对外 500 已脱敏，细节只在这里与调用日志
            logger.warning(
                "前置步骤执行失败：project=%s api=%s example=%s code=%s detail=%.500s",
                project.id, result.api.id, example.id, e.code, e.message,
            )
            pre_steps_error = e
        except Exception as e:  # noqa: BLE001 —— 兜底：非 AppError 不许逃逸
            # 逃逸后果有二：响应退化成全局兜底中间件的 internal_error 通用体
            # （丢掉 pre_steps_failed 的归因，前端只能渲染"服务器内部错误"），
            # 且 write_log 不执行 → steps_detail 随异常一起丢失，排障没有入口。
            # 这里转成标准 AppError 走同一条失败出口。
            logger.warning(
                "前置步骤执行异常：project=%s api=%s example=%s %s: %.500s",
                project.id, result.api.id, example.id,
                type(e).__name__, _safe_exc_detail(e),
            )
            # 对外只给异常类名：驱动异常常含连接串/SQL/内部路径，原文只进上面那条日志
            pre_steps_error = AppError(
                ErrorCode.INTERNAL, f"前置步骤执行异常：{type(e).__name__}")
        finally:
            pre_phase_ms = int((time.perf_counter() - t_pre) * 1000)

    # 构造模板上下文：把路径参数 / headers / query / body 透传给表达式
    ctx = build_default_context(
        method=request.method,
        path=full_sub_path,
        headers=headers,
        query=query,
        body=body_text,
        path_params=result.path_params,
        client_ip=_client_ip(request),
        vars=vars_ctx,
    )

    # ---- Stub 级响应头模板渲染（ctx 构建之后）----
    # 仅 example.response_headers 参与渲染；project.global_headers 保持原样。
    # 跳过/保底规则收敛在 _render_header_value 内；返回 None 的头直接丢弃。
    if isinstance(example.response_headers, dict):
        for k, v in example.response_headers.items():
            rendered = _render_header_value(str(v), ctx, example.id, k)
            if rendered is not None:
                final_headers[str(k)] = rendered

    # ---- M18：Content-Type 派发（渲染之后） ----
    # 优先级：
    #   1) 响应头里**显式**写了 Content-Type（大小写不敏感）→ 用用户值，最高权威
    #   2) example.response_format 不为空 → 按格式派发 CT
    #      （json→application/json, xml→application/xml, html→text/html, text→text/plain）
    #   3) 兜底 application/json
    _RESP_FORMAT_TO_CT = {
        "json": "application/json",
        "xml": "application/xml",
        "html": "text/html",
        "text": "text/plain",
    }
    if not any(k.lower() == "content-type" for k in final_headers):
        fmt = (getattr(example, "response_format", None) or "").lower()
        final_headers["Content-Type"] = _RESP_FORMAT_TO_CT.get(
            fmt, "application/json"
        )

    # ---- M3-D：模板渲染 ----------------------------------------------------
    raw_body: str = example.response_body or ""
    content_type = _pick_content_type(final_headers)
    # 仅当 Content-Type 主类型为 application/json 时走 JSON 模式
    is_json_mode = (
        content_type.lower().split(";", 1)[0].strip() == "application/json"
    )

    body_out: str
    render_failed: TemplateRenderError | None = None
    t_render = time.perf_counter()
    if not raw_body:
        # 空模板：跳过渲染，直接返回空串
        body_out = ""
    else:
        try:
            if is_json_mode:
                # JSON 模式：先尝试当 JSON 模板渲染；若 body 不是合法 JSON
                # （比如老用例存了一行纯文本），自动回退到文本模式以保证向下兼容。
                try:
                    body_out = render_json(raw_body, ctx)
                except TemplateRenderError as e:
                    # body 不是合法 JSON：回退到文本模式，兼容裸字符串老用例
                    if e.code == "json_parse_error":
                        body_out = render_text(raw_body, ctx)
                    else:
                        raise
            else:
                body_out = render_text(raw_body, ctx)
        except TemplateRenderError as e:
            render_failed = e
            # 生产排障主入口：对外 500 已脱敏（不回显模板），细节只在这里
            logger.warning(
                "模板渲染失败：project=%s api=%s example=%s code=%s path=%s detail=%.500s",
                project.id, result.api.id, example.id,
                e.code, e.path, str(e),
            )
            body_out = ""  # 失败时不回显原始模板，避免泄露内部表达式

    render_ms = int((time.perf_counter() - t_render) * 1000)
    elapsed = int((time.perf_counter() - started) * 1000)

    # 人工延迟（毫秒），不计入 latency_ms
    # 按 example.delay_strategy 计算实际等待时长；strategy 缺失时回退 response_delay
    delay_ms = _resolve_delay_ms(example)
    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000.0)

    # ---- 后置步骤（0037）：渲染完成后执行 --------------------------------
    # 输入=已渲染响应的 status/body（文本超 4KB 截断）+ bank 上下文；
    # 后置是只读银行操作（db_query 走只读闸门，http 走 SSRF 防护），没有
    # 改写响应体的通道——"禁改 body"是结构保证：body_out 在此之后只读，
    # 后置捕获仅进 bank（本次无模板可消费）与 project 写回（持久化）。
    # 仅前置与渲染都成功才跑；独立预算超时按失败走 post_steps_failed。
    if post_cfg and pre_steps_error is None and render_failed is None:
        t_post = time.perf_counter()
        try:
            # 大响应先判长度：超 4KB 直接截断为文本（文本语义），不再
            # json.loads——否则 1MB 合法 JSON 会以完整对象灌进执行上下文，
            # 违“截断 4KB”预算意图（文本走截断、JSON 不走的绕过）。
            if body_out:
                if len(body_out) > POST_RESPONSE_TRUNCATE:
                    resp_body = body_out[:POST_RESPONSE_TRUNCATE]
                else:
                    try:
                        resp_body = json.loads(body_out)
                    except (json.JSONDecodeError, TypeError):
                        resp_body = body_out[:POST_RESPONSE_TRUNCATE]
            else:
                resp_body = None
            post_binds = _request_binds()
            post_binds["response"] = {
                "status": example.status_code,
                "body": resp_body,
            }
            _, post_writes = await _resolve_and_run_steps(
                session, project.id, post_cfg,
                binds=post_binds, phase="后置", details=post_details,
            )
            if post_writes:
                # 后置写回持久化（同请求已无模板可消费，重载仅保上下文一致）；
                # 下一次请求的 ${vars.project.*} 可见。
                await _upsert_project_writes(
                    session, project.id, post_writes, details=post_details,
                )
                vars_ctx["project"] = await _load_project_vars(session, project.id)
        except AppError as e:
            logger.warning(
                "后置步骤执行失败：project=%s api=%s example=%s code=%s detail=%.500s",
                project.id, result.api.id, example.id, e.code, e.message,
            )
            post_steps_error = e
        except Exception as e:  # noqa: BLE001 —— 兜底：非 AppError 不许逃逸
            # 同前置边界：逃逸会让响应退化成 internal_error 通用体、丢掉归因，
            # 且 write_log 不执行 → 那次请求在调用日志里没有记录，排障无入口。
            logger.warning(
                "后置步骤执行异常：project=%s api=%s example=%s %s: %.500s",
                project.id, result.api.id, example.id,
                type(e).__name__, _safe_exc_detail(e),
            )
            # 对外只给异常类名，原文只进上面那条日志（连接串/SQL 不得外泄）
            post_steps_error = AppError(
                ErrorCode.INTERNAL, f"后置步骤执行异常：{type(e).__name__}")
        finally:
            post_phase_ms = int((time.perf_counter() - t_post) * 1000)

    # 前置+后置+渲染合计超慢请求线只打 warning（人工延迟不计，不拦截）。
    # 注意：这不是"预算"——各步骤的超时是各自计时的（见 step_runner），
    # 这里只留一条排障线索。
    total_steps_ms = pre_phase_ms + post_phase_ms + render_ms
    if total_steps_ms > STEPS_TOTAL_WARN_MS:
        logger.warning(
            "前后置+渲染总耗时 %sms 超慢请求线 %sms（仅记录，不拦截）："
            "project=%s api=%s example=%s pre=%sms post=%sms render=%sms",
            total_steps_ms, STEPS_TOTAL_WARN_MS,
            project.id, result.api.id, example.id,
            pre_phase_ms, post_phase_ms, render_ms,
        )

    # 后置计入真实耗时（人工延迟不计入 latency_ms 的旧口径不变）。
    elapsed = int((time.perf_counter() - started) * 1000)

    # steps_detail 一行合记：步骤配过（或跑出明细）才记，否则 None 免噪音。
    steps_detail = (
        {"pre": pre_details, "post": post_details}
        if (pre_details or post_details or pre_cfg or post_cfg)
        else None
    )

    # 500 错误分支统一出口：前置步骤失败优先于渲染失败——步骤没跑成功时，
    # 模板引用的 ${vars.bank.*} 必然未定义，报 pre_steps_failed 才是根因。
    error_payload: dict | None = None
    error_rule: str | None = None
    if pre_steps_error is not None:
        error_payload = {
            "error": "pre_steps_failed",
            # 对外脱敏：只给通用文案与错误码，细节（数据源名/内部路径）留在调用日志
            "message": "前置步骤执行失败，详情见调用日志或到数据银行试运行对应操作",
            "code": pre_steps_error.code,
            "api_id": result.api.id,
            "example_id": example.id,
        }
        error_rule = "pre_steps_failed"
    elif post_steps_error is not None:
        # 后置失败：500 + 标准错误体；强制 application/json。
        # 对外脱敏：message 通用化，细节（操作 ID/内部路径）只进调用日志。
        # 体裁照抄 pre_steps_failed（api_id/example_id 进日志、出响应时剥离）。
        error_payload = {
            "error": "post_steps_failed",
            "message": "后置步骤执行失败，详情见调用日志",
            "code": post_steps_error.code,
            "api_id": result.api.id,
            "example_id": example.id,
        }
        error_rule = "post_steps_failed"
    elif render_failed is not None:
        # 模板渲染失败：500 + 标准错误体；强制 application/json
        # 对外脱敏：message 通用化（str(e) 会暴露模板引用的命名空间/变量名）
        error_payload = {
            "error": "template_render_failed",
            "message": "模板渲染失败，详情见调用日志或到试一试抽屉验证",
            "code": render_failed.code,
            "path": render_failed.path,
        }
        # 细节落日志（同 pre_steps_failed 的日志体机制）
        log_detail = str(render_failed)
        error_rule = "render_failed"

    if error_payload is not None:
        # 响应体（对外脱敏）与日志体（含 detail 供排障）分离：
        # detail 曾随同一 err_body 泄露给免认证调用者（评审第三轮 P1 回归）
        log_payload = dict(error_payload)
        log_payload["api_id"] = result.api.id
        log_payload["example_id"] = example.id
        if pre_steps_error is not None:
            log_payload["detail"] = pre_steps_error.message
        elif post_steps_error is not None:
            log_payload["detail"] = post_steps_error.message
        elif render_failed is not None:
            log_payload["detail"] = log_detail
        error_payload.pop("api_id", None)
        error_payload.pop("example_id", None)
        err_body = json.dumps(log_payload, ensure_ascii=False)
        resp_body = json.dumps(error_payload, ensure_ascii=False)
        err_headers = {"Content-Type": "application/json"}
        await write_log(
            session,
            project_id=project.id,
            api_id=result.api.id,
            api_name=result.api.name or result.api.path,
            example_id=example.id,
            example_name=example.name,
            request_method=request.method,
            request_path=str(request.url.path),
            request_headers=headers,
            request_query=query,
            request_body=body_text,
            response_status=500,
            response_headers=err_headers,
            response_body=err_body,
            latency_ms=elapsed,
            client_ip=_client_ip(request),
            matched_rule=error_rule,
            delay_ms=delay_ms,
            steps_detail=steps_detail,
        )
        return Response(
            status_code=500,
            content=resp_body,
            headers=err_headers,
        )

    await write_log(
        session,
        project_id=project.id,
        api_id=result.api.id,
        api_name=result.api.name or result.api.path,
        example_id=example.id,
        example_name=example.name,
        request_method=request.method,
        request_path=str(request.url.path),
        request_headers=headers,
        request_query=query,
        request_body=body_text,
        response_status=example.status_code,
        response_headers=final_headers,
        response_body=body_out,
        latency_ms=elapsed,
        client_ip=_client_ip(request),
        matched_rule=result.matched_rule,
        delay_ms=delay_ms,
        steps_detail=steps_detail,
    )

    return Response(
        status_code=example.status_code,
        content=body_out,
        headers={
            **final_headers,
            # REQ-021：试一试跳转与排查用（调用方无感知的附加头）
            "X-Mock-Api-Id": str(result.api.id),
            "X-Mock-Example-Id": str(example.id),
            "X-Mock-Matched-Rule": result.matched_rule or "",
        },
    )


def _pick_content_type(headers: dict[str, str]) -> str:
    """从合并后的响应头里取 Content-Type，缺省回 application/json。"""
    for k, v in headers.items():
        if k.lower() == "content-type":
            return str(v) or "application/json"
    return "application/json"

def _resolve_delay_ms(example) -> int:
    """根据 example.delay_strategy + delay_min/max 计算本次响应的人工延迟（毫秒）。

    策略说明：
      - none           不延迟，返回 0
      - fixed          固定 delay_min（或 response_delay 兜底）
      - random_max     [0, delay_max] 之间均匀随机
      - random_range   [delay_min, delay_max] 之间均匀随机
      - weak_network    弱网模拟，默认 [800, 3000]ms 随机；可被 delay_min/max 覆盖
      - 未知策略       回退使用 response_delay（向后兼容老数据）
    """
    strategy = getattr(example, "delay_strategy", None)
    # strategy 缺失（None / 空字符串）时使用兼容 response_delay，避免老数据延迟丢失
    if not strategy:
        return int(example.response_delay or 0)
    if strategy == "none":
        return 0
    if strategy == "fixed":
        return int(example.delay_min or example.response_delay or 0)
    if strategy == "random_max":
        upper = int(example.delay_max or 0)
        return random.randint(0, upper) if upper > 0 else 0
    if strategy == "random_range":
        low = int(example.delay_min or 0)
        high = int(example.delay_max or 0)
        if high < low:
            low, high = high, low
        return random.randint(low, high)
    if strategy == "weak_network":
        low = int(example.delay_min if example.delay_min is not None else 800)
        high = int(example.delay_max if example.delay_max is not None else 3000)
        if high < low:
            low, high = high, low
        return random.randint(low, high)
    # 兜底兼容老数据
    return int(example.response_delay or 0)
