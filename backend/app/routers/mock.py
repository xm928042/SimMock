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
import hashlib
import logging
import random
import re
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.log_safe import log_safe
from app.ratelimit import (
    check_mock_rate_limit,
    release_mock_inflight,
    try_acquire_mock_inflight,
)
from app.db import SessionLocal, get_session
from app.errors import AppError, ErrorCode
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.api import Api
from app.models.example import ApiExample
from app.services.asset_errors import AssetError
from app.services.asset_response import parse_redirect_body
from app.services.http_header_policy import has_forbidden_header_value
from app.services.asset_store import (
    content_disposition,
    is_bitmap_mime,
    safe_asset_mime,
    url_header_problem,
    url_unparseable,
)
from app.services.fallback_proxy import (
    ProxyError,
    ProxyTimeoutError,
    config_of,
    forward,
    record_example,
)
from app.services.log_writer import write_log
from app.services.upstream_snapshots import (
    collect_step_refs,
    format_refs_header,
    load_snapshots,
    normalize_session,
    record_snapshot,
    refs_for_save_template,
    refs_from_column,
    refs_from_template,  # noqa: F401 - retained module-level compatibility hook for tests/extensions
    refs_meta,
    refs_to_column,
    snapshot_recording_enabled,
)
from app.services.match_diagnostics import (
    build_api_lookup_diagnostics,
    public_api_failure,
    public_match_reason,
    public_mismatches,
)
from app.services.mock_router import (
    _MAX_MATCH_EXAMPLES,
    _MAX_SUGGEST_CANDIDATES,
    api_lookup_failure,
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
# 从定义处 import 而不是从 step_runner 转发过来：step_runner 只是它的消费者，
# 从那里 import 会把「谁在用」错记成「谁定义它」。
from app.utils.redact import redact_path, redact_url
from app.utils.datetimes import localize_datetimes
from app.models.project import Project
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from app.template import (
    TemplateRenderError,
    render_text,
)
from app.template.errors import TemplateEffectError
from app.template.functions.http_fns import HTTP_EFFECT_FUNCTIONS
# 指令键扫描的唯一实现在 app/template/directive_scan.py；保留私有别名，
# 让本模块既有调用点与文档引用不变。
from app.template.directive_scan import (
    json_template_with_directives,
    template_has_directive_key as _template_has_directive_key,
)
from app.services import metrics, mock_cache, static_render_cache
from app.services.render_isolated import render_isolated
from app.services.render_pool import RENDER_LARGE_BYTES, RENDER_LARGE_WORKERS, run_render
from app.template.engine import (
    render_text_with_meta,
    scan_placeholders_ex_work,
    strip_leading_invisibles,
)
from app.template.json_ast import render_json_with_meta
from app.template.manual import list_functions
from app.reserved_paths import ALL_RESERVED_SEGMENTS

logger = logging.getLogger(__name__)

#: 格式 → Content-Type（M18 派发表）。
#: `template_tools._PREVIEW_RESP_FORMAT_TO_CT` 与本表同口径，两处若改需同步（有测试守着）。
_RESPONSE_FORMAT_TO_CT = {
    "json": "application/json",
    "xml": "application/xml",
    "html": "text/html",
    "text": "text/plain",
}


def _normalized_resp_format(fmt: str | None) -> str:
    """fmt 归一化：strip + lower（**真跑/预览/校验三入口同口径**）。

        ⚠️ `template_tools._normalized_resp_format` 与本函数**逐字一致**——抽成两份
        是历史原因，
        有矩阵测试守着两侧行为一致；合并成一个导入反而要处理 routers 循环 import。
    """
    return (fmt or "").strip().lower()


# 前后置步骤的超时是"每步各自计时"（step_runner.STEP_TIMEOUT_DEFAULT_MS=10s，
# 按步可调），不再有整段预算：步骤之间不互相挤占时间，慢步骤只拖慢自己。
# 下面这条只是排障用的慢请求线（只 warning，不拦截），不是超时上限。
STEPS_TOTAL_WARN_MS = 8000
# 后置输入的响应 body 上限：文本超 4KB 截断后再进 binds（防大响应灌进执行上下文）。
POST_RESPONSE_TRUNCATE = 4096
# MAX_WRITE_VALUE_BYTES（写回值落库上限，字节判据）与 _upsert_project_writes 都在
# app/services/project_var_writeback.py ——
# bank.py 的「写入变量」（无接口上下文时渲染成「写入全局」）要复用同一套判据/还原，各写一份必然漂。
# 下面的别名让本模块与既有测试的原引用不变。
from app.services.project_var_writeback import (  # noqa: E402
    MAX_WRITE_VALUE_BYTES as MAX_WRITE_VALUE_BYTES,
    upsert_project_writes as _upsert_project_writes,
)

# 渲染期变量装载的单一实现。
# 保留同名别名：既有调用点与测试里的 `mock._load_bank_vars` / `mock._load_global_vars`
# 原引用零改动。
from app.services.bank_vars import (  # noqa: E402
    load_bank_vars as _load_bank_vars,
    load_global_vars as _load_global_vars,
)
_ORIG_LOAD_BANK_VARS = _load_bank_vars
_ORIG_LOAD_GLOBAL_VARS = _load_global_vars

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


async def _verify_mock_write_caller(
    session,
    project: Project | None,
    request_headers: dict[str, str] | None,
) -> str:
    """校验 Mock 步骤执行数据库写入时的调用方凭据（write 权限 API Token 或项目写成员 JWT）。"""
    from app.deps import TOKEN_PREFIX, _can_write
    from app.models.project_token import ProjectApiToken
    from app.models.user import User
    from app.security import decode_token_claims

    def _denied() -> AppError:
        return AppError(
            ErrorCode.FORBIDDEN,
            "Mock 步骤执行数据库写入需要写权限项目 API Token 或项目写成员凭据（X-Mock-Token 或 Authorization: Bearer）",
            key="errors.step.mockWriteAuthRequired",
        )

    if project is None:
        raise _denied()

    lowered = {str(k).lower(): str(v) for k, v in (request_headers or {}).items()}
    raw = ""
    mock_tok_hdr = (lowered.get("x-mock-token") or "").strip()
    if mock_tok_hdr:
        if mock_tok_hdr.lower().startswith("bearer "):
            raw = mock_tok_hdr[7:].strip()
        else:
            raw = mock_tok_hdr
    else:
        auth_hdr = (lowered.get("authorization") or "").strip()
        if auth_hdr:
            parts = auth_hdr.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                raw = parts[1].strip()

    if not raw:
        raise _denied()

    if raw.startswith(TOKEN_PREFIX):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        tok = (
            await session.execute(
                select(ProjectApiToken).where(
                    ProjectApiToken.project_id == project.id,
                    ProjectApiToken.token_hash == digest,
                )
            )
        ).scalar_one_or_none()
        if tok is None or not tok.is_alive():
            raise _denied()
        scopes = {s.strip() for s in (tok.scopes or "read").split(",") if s.strip()}
        if "write" not in scopes:
            raise _denied()
        return f"token:{tok.name}"

    claims = decode_token_claims(raw)
    if not claims or not claims.get("sub"):
        raise _denied()
    user = (
        await session.execute(select(User).where(User.username == claims["sub"]))
    ).scalar_one_or_none()
    if user is None or getattr(user, "is_disabled", False):
        raise _denied()
    token_sv = claims.get("sv") or 0
    if token_sv != (getattr(user, "session_version", 0) or 0):
        raise _denied()
    if not getattr(user, "is_admin", False) and not await _can_write(
        session, project, user.id, current=False,
    ):
        raise _denied()
    return f"user:{user.username}"


async def _release_db_before_slow(session: AsyncSession | None) -> None:
    """进入透传/外部步骤/隔离渲染/人工延迟前归还 DB 连接，避免慢操作占满连接池。

    与 template_tools._release_db_before_render 同口径：跳过嵌套事务（防止破坏
    SAVEPOINT），并依赖 AsyncSession.close() 的幂等性与后续按需自动重开连接能力。
    """
    if session is None:
        return
    try:
        in_nested = getattr(session, "in_nested_transaction", None)
        if callable(in_nested) and in_nested():
            return
        close_fn = getattr(session, "close", None)
        if callable(close_fn):
            await close_fn()
    except Exception as e:  # noqa: BLE001 —— 释放连接失败不应打断主请求
        logger.warning(
            "慢步骤前释放 DB 连接失败（继续执行）：%s: %s", type(e).__name__, e
        )


async def _resolve_and_run_steps(
    session, project_id: int, steps: list,
    binds: dict | None = None,
    *,
    phase: str = "前置",
    details: list | None = None,
    user: Any = None,
    vars_ctx: dict | None = None,
    api_id: int | None = None,
    request_headers: dict[str, str] | None = None,
) -> tuple[dict, dict]:
    """解析并按序执行 Api 级 pre/post_steps 引用的数据银行操作。

        steps 形如 [{"op_id": 5}, {"op_id": 6}]；操作必须属于同一项目。
        步骤可带可选降级配置 {"op_id": 5, "required": false, "fallback": {"token": "x"}}
        可选步骤失败时用 fallback 变量继续，不阻断渲染。
        返回 (bank, project_writes)：bank 是**本次请求期捕获**的内存桶（含 fallback、
        保留原生类型），由调用方合进接口级命名空间 ${vars.interface.*}；
        project_writes 形如 {变量名: {"value": 值, "scope": "interface"|"global"}}，
        由调用方 upsert bank_variables（来源一律置「自动写入」，scope 随项走，
        见 app/services/project_var_writeback.py）。details 列表由执行器逐项填充步骤明细。
        phase 仅影响错误文案（"前置"/"后置"）。
        每步超时由步骤配置自带（timeout_ms，缺省 10s），本函数不再设整段上限。
        user：调用方身份；mock 公开渲染传 None（匿名）。门**只查项目级**
        所以匿名渲染遇到项目已授权
        的跟随源照常放行；「谁有权把这个项目配置指向预设」的问在 bank.py 建/改操作
        的编辑闸上，那儿才有个人级。项目级门不过的步骤按 required 语义失败
        （必填抛错阻断渲染；可选记 skipped、用 fallback 继续）。
        vars_ctx / api_id：原样透传执行器 —— 步骤用**当前** ctx 渲染
        （前一步捕获/回退在下一步立即可见，见 execute_steps_detailed 的合并语义），
        api_id 供 interface 引用判定与 db 步骤的 plan_sql_vars。None = 存量调用方
        （无变量上下文），含引用的步骤按「未定义」口径 400。
    """
    kind = "pre_steps" if phase == "前置" else "post_steps"
    ops: list = []
    cfgs: list = []
    skipped_fb: dict = {}
    project = await session.get(Project, project_id)
    write_gate_checked = False
    write_gate_error: AppError | None = None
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
                # 与 step_runner 的执行器明细保持同形（每行都有该键）
                "capture_skipped": 0,
            })
        return AppError(code, message)

    # 批量 IN 预查步骤引用的 BankOperation 与 DataSource，消除多步骤 N+1 查询
    op_ids = {
        step["op_id"]
        for step in (steps or [])
        if isinstance(step, dict)
        and isinstance(step.get("op_id"), int)
        and not isinstance(step.get("op_id"), bool)
        and step["op_id"] > 0
    }
    op_map: dict[int, BankOperation] = {}
    if op_ids:
        op_rows = (
            await session.execute(
                select(BankOperation).where(
                    BankOperation.project_id == project_id,
                    BankOperation.id.in_(op_ids),
                )
            )
        ).scalars().all()
        op_map = {op_row.id: op_row for op_row in op_rows}

    ds_ids = {
        op_row.datasource_id
        for op_row in op_map.values()
        if op_row.op_type == "db_query" and op_row.datasource_id is not None
    }
    ds_map: dict[int, DataSource] = {}
    if ds_ids:
        ds_rows = (
            await session.execute(
                select(DataSource).where(
                    DataSource.project_id == project_id,
                    DataSource.id.in_(ds_ids),
                )
            )
        ).scalars().all()
        ds_map = {ds_row.id: ds_row for ds_row in ds_rows}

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
        raw_op_id = step["op_id"]
        is_pos_int = (
            isinstance(raw_op_id, int)
            and not isinstance(raw_op_id, bool)
            and raw_op_id > 0
        )
        op = op_map.get(raw_op_id) if is_pos_int else None
        if op is None and not is_pos_int and isinstance(raw_op_id, (int, str)) and not isinstance(raw_op_id, bool):
            op = (
                await session.execute(
                    select(BankOperation).where(
                        BankOperation.id == raw_op_id,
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
            ds = ds_map.get(op.datasource_id)
            if ds is None and op.datasource_id not in ds_ids:
                ds = (
                    await session.execute(
                        select(DataSource).where(
                            DataSource.id == op.datasource_id,
                            DataSource.project_id == project_id,
                        )
                    )
                ).scalar_one_or_none()
                if ds is not None:
                    ds_map[ds.id] = ds
            if ds is not None:
                # 统一门 + 活读：自建/快照直接过。**只走项目级**（用户规则
                # 调用所有人都可以调）——所以公开匿名渲染（user=None）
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
                            # 形状与执行器明细一致
                            "capture_skipped": 0,
                            "timeout_ms": resolve_step_timeout_ms(
                                step.get("timeout_ms")
                            ),
                        })
                    if isinstance(fb, dict):
                        skipped_fb.update(fb)
                    continue
                ds = await resolve_datasource(session, ds)
            if bool(getattr(op, "is_write", False)):
                if not write_gate_checked:
                    from app.config import get_settings
                    from app.services.system_settings import get_bool_setting

                    allow_write = await get_bool_setting(
                        session,
                        "mock_allow_write_steps",
                        bool(getattr(get_settings(), "mock_allow_write_steps", False)),
                    )
                    if not allow_write:
                        write_gate_error = AppError(
                            ErrorCode.FORBIDDEN,
                            "系统未开启「允许 Mock 步骤执行数据库写入」开关，请联系管理员在系统设置中开启",
                            key="errors.step.mockWriteDisabled",
                        )
                    else:
                        try:
                            await _verify_mock_write_caller(session, project, request_headers)
                        except AppError as e:
                            write_gate_error = e
                    write_gate_checked = True
                if write_gate_error is not None:
                    if step.get("required") is not False:
                        raise _resolution_failed(
                            write_gate_error.code_enum, op.name,
                            f"{phase}步骤#{idx}「{op.name}」无权执行：{write_gate_error.message}",
                        )
                    if details is not None:
                        details.append({
                            "op_name": op.name,
                            "ms": 0,
                            "status": "skipped",
                            "error": f"无权执行：{write_gate_error.message}",
                            "captured_vars": [],
                            "captured": {},
                            "capture_skipped": 0,
                            "timeout_ms": resolve_step_timeout_ms(
                                step.get("timeout_ms")
                            ),
                        })
                    if isinstance(fb, dict):
                        skipped_fb.update(fb)
                    continue
        cfgs.append(step)
        ops.append((op, ds))
    # 步骤解析（查 BankOperation / DataSource / 授权 / 系统开关）已完成，
    # 在进入外部 DB/HTTP 步骤前释放当前 DB 连接；若后续 http_request 需读资产，session 会按需重取。
    await _release_db_before_slow(session)
    bank, project_writes, _ = await execute_steps_detailed(
        ops, cfgs, binds, phase=phase, details=details,
        # 传 session → 给 http 分支读 binary / form-data 的**文件字段**（要读资产
        # 字节，见 `step_runner.run_http_request` 的 session 参数）。给 None = 不传。
        # （三期 订正：这里原写「顺手把本次捕获记进『上次快照』表」，
        #   快照层已随迁移 0052 整体删除 —— 本调用现在**没有任何写库副作用**。）
        session=session,
        # 当前 ctx 与接口 id 原样透传 —— 步骤内 db/http 都按它渲染，
        # 步骤间捕获经执行器合回同一份 ctx（本函数返回后 mock 引擎还会把
        # pre_bank 合进 vars_ctx["interface"]，两处合并同语义、不冲突）。
        vars_ctx=vars_ctx, api_id=api_id,
    )
    if skipped_fb:
        # 可选门失败步的 fallback：合在真实 bank 之下（真实捕获优先；
        # 与执行器内“失败位置顺序合并”在同名早捕获极端下有差异，已注释说明）。
        bank = {**skipped_fb, **bank}
    return bank, project_writes


def _localize_captures(captures: dict) -> dict:
    """把本次请求期捕获的值里的 datetime 转成本机时区文本。

    SQL 查出的 DATETIME 是 naive UTC，原样进 vars.interface 会让模板渲染出 UTC 字符串
    （用户在本机看到少 8 小时）。落库那份已经由 serialize_write_value 转过了，这里补的
    是"还没落库"的实时捕获。

    ⚠️ 只做本地化，**不合并**（函数名即契约）：本次捕获与「该接口的上次持久值」
    的合并由调用点在**接口级桶内**做（本次覆盖上次），绝不合并进 vars.global ——
    接口级值进项目级命名空间就是跨接口泄漏，两个层级必须分开。
    """
    return localize_datetimes(captures or {})


# 响应头自动识别守卫的“已知”集合（与前端 varTokens.shouldRender、手册 §6.2
# 三方对账，R2 契约）：
# - 函数库函数名（注册表实证：random_str/random_int/uuid_v4/uuid_short/now/…，
#   无 upper/lower/裸 uuid；动态取注册表，不硬编码）
# - request. / faker. / path. / vars.interface.（接口级）/ vars.global.（项目级）前缀
# 其余（裸表达式/字符串字面量/dict 字面量/未知函数）一律按字面量透出，永不求值。
# ⚠️ 与前端 varTokens.classifyInner、手册 §6.2 三方对账：interface 与 global 是**两个
#    层级**（接口级持久变量 + 本次捕获 vs 项目级落库变量），删任何一个都会造成
# 「前端不渲染但后端求值」或反之的不一致。删除的是 project（统一到
# global）；原 bank 改名 interface（它现在同时承载本次捕获与该接口的
#    上次持久值，名字与数据银行的 scope 一字不差）。
#: 已知的**命名空间名**（后面必须紧跟 `.` 或 `(`）。
#:
#: ⚠️ `path_params` 必须在这里：手册 §7.2 明确写 `path.id` 与 `path_params.id`
#: **等价**（`context.py` 就是为"手册与 system prompt 教的命名"加的别名），
#: 但 §6.2 的响应头名单漏了它 —— 于是同一个语义两个名字，一个渲染一个透出原文
_HEADER_KNOWN_NS = ("request", "faker", "path", "path_params", "upstream")
_HEADER_KNOWN_PREFIX = ("vars.interface.", "vars.global.")
#: 名字后面紧跟 `.` 或 `(` —— 两种都算"已知项"。
#:
#: ⚠️ 原来只认 `(`（`([A-Za-z_]\w*)\s*\(`），于是 `${faker_ar.name()}` 这种
#: **命名空间 + 方法** 的写法整族落空：`faker_ar` 是函数库条目（56 个语言标记），
#: 文档示例就是 `${faker_ar.name()}`，却在响应头里被原样透出（实测 74 条文档示例
#: 不渲染：56 个 `faker_<lang>` + 17 个 `faker("xx_XX")` 形态）。
# `[` 也认：`${upstream['api'][12].body.x}` 这种下标形态在响应头里同样该渲染
# （0053；手册 §7.9b 写了三种等价写法）。未知裸名 + `[` 仍判 False，不会放宽。
_HEADER_FN_CALL_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*[.(\[]")
#: http 子集从 ``HTTP_EFFECT_FUNCTIONS`` 派生，其余仍取 manual
#: 这样新增/删除 http 副作用函数时，响应头 known-gate 自动跟随单一源，
#: 同时不会把 ``faker_ar`` 之类的非 http manual 名误判成 http。
_HEADER_FN_NAMES = frozenset(HTTP_EFFECT_FUNCTIONS) | frozenset(
    f["name"] for f in list_functions() if f["name"] not in HTTP_EFFECT_FUNCTIONS
)

#: **平台自己必须掌控**的响应头名：用户设了会破坏响应完整性。
#:
#: 全局这里原来只挡 CR/LF（防注入），没有名字黑名单
#: 用户把 Stub 响应头设成 `Content-Length: 3` 时，Starlette 会**照它发**（实测
#: `Response(content='x'*10, headers={'Content-Length':'3'}).raw_headers` 里就是 3），
#: 于是响应体被截断或客户端挂起。
#:
#: 处理方式与 CR/LF 一致（**跳过该头 + warning**），不 500：这是用户自伤，
#: 且手册 §6.2 已写明"这类头由平台掌控，用户设了会被忽略"。
_HEADER_NAME_DENY = frozenset({
    "content-length",     # 设错 → 响应体被截断/客户端挂起
    "transfer-encoding",  # 与 uvicorn 的分块编码冲突
    "content-encoding",   # 声明 gzip/br 但 body 没压缩 → 客户端解码失败（实测 zlib.error）
    # hop-by-hop 头（RFC 7230 §6.1）：不该由应用层设置
    "connection", "keep-alive", "upgrade", "proxy-connection", "te", "trailer",
})


def _header_expr_known(expr: str) -> bool:
    """单个占位符内层表达式是否“已知”（可渲染）。

    规则（与手册 §6.2、前端 `varTokens.classifyInner` **三方一致**）：
    表达式以「已知命名空间名」或「函数库里的名字」开头，且**紧跟 `.` 或 `(`**。
    裸名（`${now}`）不算 —— 手册 §6.2 明写"须带括号调用，裸名不算"。
    """
    s = expr.strip()
    if s.startswith(_HEADER_KNOWN_PREFIX):
        return True
    m = _HEADER_FN_CALL_RE.match(s)
    if not m:
        return False
    head = m.group(1)
    return head in _HEADER_KNOWN_NS or head in _HEADER_FN_NAMES


def render_body_with_fallback_meta(
    raw_body: str, ctx: dict, *, is_json_mode: bool
) -> tuple[str, bool]:
    """按 Content-Type 选渲染模式并回传 ``(output, is_static)``。

    ``is_static=True`` 仅在模板经过全部解析、守卫与求值且确认不含动态指令/占位符
    时返回，供父进程写入内容寻址缓存。
    """
    if not is_json_mode:
        # 「JSON 形状 + 指令键」= 作者写的是 JSON 模板，但 Content-Type 让它走了
        # 文本插值。文本插值不认识 `$if/$switch/$set/$raw`，会把它们当普通键
        # **原样发出去**（200 + 静默错值）。这与下面 JSON 回退路径的守卫是**同
        # 一类洞**，只是入口在「用户把返回格式切成 XML/HTML/文本」而不是
        # 「JSON 解析失败」—— 判据同源（`json_template_with_directives`），
        # 预览侧 `_render_preview_sync` 也走本函数，保证两侧同语义。
        if json_template_with_directives(raw_body):
            # ⚠️ 文案与 `template_tools._validate_sync` 里的那份**逐字一致**，
            # 且必须写成字面量 —— 见 `directive_scan.py` 末尾的说明（i18n AST 判据）。
            raise TemplateRenderError(
                "directives_require_json_format",
                "当前响应格式不是 JSON：JSON 指令（$if / $switch / $set / $raw）"
                "不会被解析，会原样输出。请把响应格式改回 JSON，或改用 "
                "${条件 ? A : B} 表达式。",
                message_en=(
                    "The response format is not JSON: JSON directives "
                    "($if / $switch / $set / $raw) are not interpreted and will be "
                    "emitted as-is. Switch the response format back to JSON, or use "
                    "a ${condition ? A : B} expression instead."
                ),
            )
        return render_text_with_meta(raw_body, ctx)
    try:
        return render_json_with_meta(raw_body, ctx)
    except TemplateRenderError as e:
        # ⚠️ 判据是**前缀** `json_` 而不是等值 `json_parse_error`：
        # json_ast 已把 JSON 解析失败细分成 json_expecting_value / json_trailing_comma
        # 等 10 个 code（前端按 code 取译文，见 errors.py::friendly_json_error_detail）。
        # 这里写成等值会漏掉全部细分子类 → 回退分支整体不执行 → 纯文本 body 里的
        # `${1/0}` 不再报 expression_error 而报 json_expecting_value，
        # `knowledge_for_error()` 的知识块也跟着拿错（实测 8 条用例因此转红）。
        # 前缀的界：本函数只关心「是不是 JSON 解析这一步失败的」。
        if not e.code.startswith("json_"):
            raise
        # ⚠️ 前缀判据必须连 **BOM / 零宽字符**一起跳过：
        # `lstrip()` 不认 `\ufeff`（BOM）、`\u200b`（零宽空格）、`\u2060`（word-joiner）
        # —— 于是 `"\ufeff{...}"` 被判成"纯文本 body" → **整条回退守卫都不执行** →
        # 200 且 `$if` 守着的分支原样泄漏（正是这个守卫要消灭的"守卫失效 + 静默错值"）。
        # 判据是 **Unicode 类别**（见 `engine.strip_leading_invisibles`），不是字面量清单：
        # 原来只枚举 BOM/ZWSP/WJ/控制字符，而 Cf 类别有 170 个 —— `\u200c`（ZWNJ）、
        # `\xad`（软连字符）、`\u200e`（LRM）、`\u202a`（bidi 嵌入）、`\u3164` 等
        # 补集字符让 body 被判成"纯文本"→ **整条回退守卫不执行** → 200 且 `$if` 分支
        # 原样泄漏。
        _looks_like_json = strip_leading_invisibles(raw_body)[:1] in ("{", "[")
        try:
            text_out, text_static = render_text_with_meta(raw_body, ctx)
        except TemplateRenderError as text_err:
            # ⚠️ **纯文本** body 的失败要抛**它自己的错误**：
            # 原来一律 `raise e`（json_parse_error）—— 对一行纯文本，"第 1 行第 1 列：
            # 缺少有效的 JSON 值"毫无意义，而且把 `undefined_variable` 换掉了，
            # 连带 `knowledge_for_error()` 的知识块也拿不到（`json_parse_error` 那条
            # 没有回喂条目）→ AI 修复回路被引向错误方向。
            raise (e if _looks_like_json else text_err) from None
        if not _looks_like_json:
            # 老用例存的是**纯文本**（不以 { / [ 开头）：照旧回退，向下兼容。
            #
            # ⚠️ 但**指令键的检查必须两条分支都跑**：
            # 原来这条分支直接 return，于是**任何**让 body"看起来不像 JSON"的前导字符都能
            # 整条绕过守卫 —— 不只是不可见字符，连普通字母都行（实测 `x{"a": ${x},
            # "$then": {...}}` → 200 且 `$then` 内容原样进响应体）。而"哪些字符在浏览器里
            # 渲染成空白"是个查不完的清单（全表 + Chrome canvas 实测还有 **321** 个没被
            # `_is_invisible` 覆盖，其中 176 个 `So`、124 个 `Lo`）。
            # 换成这条**结构性**判据后，"这个字符可不可见"就不再是安全边界了。
            # 代价：纯文本 body 里字面出现 `$set` 这类键会从 200 变 500 —— 按本仓库
            # "静默错值比报错坏得多"的既定取舍，这是对的（实测真实语料差异 0）。
            if _template_has_directive_key(raw_body):
                # `json_parse_error` 完全找不到北（body 明明不是 JSON，为什么报 JSON 错）。
                raise TemplateRenderError(
                    "json_parse_error",
                    "这段 body 不以 `{` / `[` 开头，但里面有**像指令的键**（如 `$if` / `$then`）"
                    "—— 回退成文本插值会把指令当普通键原样发出去（守卫失效 + 静默错值），"
                    "所以这里直接报错。请把 body 写成合法 JSON，或把那段文字放进 `$raw`。",
                    message_en=(
                        "This body does not start with `{` / `[`, but it contains "
                        "**directive-like keys** (such as `$if` / `$then`) — falling "
                        "back to text interpolation would send the directives out as "
                        "ordinary keys (the guard fails and the value is silently "
                        "wrong), so this is reported as an error. Write the body as "
                        "valid JSON, or put that text inside `$raw`."
                    ),
                    path=getattr(e, "path", None),
                ) from None
            return text_out, text_static
        # 看起来像 JSON：**只有回退结果确实是合法 JSON** 才算救回来了。
        # 判据必须是**验证**而不是前缀启发式 —— 实测，同样是
        # 「以 { 开头的坏 JSON」，文本插值的结果分两种：
        #   {"a": ${request.json.n}}       （值位置没引号，**平台自己教的写法**）
        #       -> 文本插值 -> {"a": 1}    合法 JSON（开发库 38/233 条示例是这个形态）
        #   {"$if": "true", "$then": 1,}   （尾逗号）/ {"a": 1（截断）
        #       -> 文本插值后**仍非法** -> 原样发出去就是静默错值，必须大声
        # 第一版按「前缀是不是 { / [」一刀切，把前者也判成 500 —— 过度收紧，
        # 一次打断开发库 16% 的示例。
        try:
            json.loads(text_out)
        except Exception:
            raise e from None
        # ⚠️ 还要保证指令**没有被当普通键输出**（"半执行"）：
        # 回退走的是**文本插值**，对象层指令在那里就是普通键 —— 于是
        #   {"a": ${request.json.n}, "$if": "false", "$then": {"secret": 1}}
        # 会**把 `$if` 守着的分支原样输出**（守卫失效 + 静默错值），而且返回 200。
        # 这比"报错"坏得多：用户以为分支生效了。
        # 判据：**模板原文**里不得出现指令键（含笔误）。
        if _template_has_directive_key(raw_body):
            raise e from None
        return text_out, False


def render_body_with_fallback(
    raw_body: str, ctx: dict, *, is_json_mode: bool
) -> str:
    """按 Content-Type 选渲染模式；JSON 模式下对**非 JSON 的 body** 回退文本模式。

        抽成独立函数是为了**可测**：这段分流原来内联在 `mock_entry` 里，只有起服务
        发请求才验得到，于是"以 `{` 开头但语法错的 body 被静默当文本发出去"这条
        一直没人发现。

        ⚠️ 回退**只对"看起来不是 JSON"的 body 生效**：以 `{` / `[` 开头的 body 显然
        是想写 JSON —— 对它静默回退等于**一条指令都不执行、原样把模板当响应体发出去**
        （`json_parse_error` 会走 `render_failed` → 500 + 友好文案 + 写调用日志）。
    """
    out, _is_static = render_body_with_fallback_meta(
        raw_body, ctx, is_json_mode=is_json_mode
    )
    return out


def _header_name_ok(ks: str, example_id: Any) -> bool:
    """名字侧的判据（控制字符 + latin-1）—— **渲染前**调用，别白跑副作用。

        ⚠️ Starlette `Response.__init__` 对**名字**也做 `k.lower().encode("latin-1")`，
        而传输层还会因控制字符掐断连接：
        `X-中文` → `UnicodeEncodeError` → 逃出 endpoint → 裸 500（连合法头一起丢）
        名字含 `\x00`/`\x0b`/`\x7f` → 部分传输层会拒绝

        ⚠️ 与值侧判据的**差别**：值侧的 `\x0b`/`\x0c`/`\x00`
        实测在本项目的部署（uvicorn 默认 **httptools**，不是 h11）下会**掐断连接**；
        而名字侧那些字符在 httptools 下其实发得出去（h11 才会拒）—— 这里挡它们是
        "只会更严"的保守选择，不是"修好了某个实测故障"。

        ⚠️ 制表符 / 空格 / 冒号**也挡**：这三者按
        RFC 7230 都不是 token 字符，`X\tY: v` 在客户端那侧会被当成**两个**头或截断，
        服务端却照样 200 —— 典型的"发出去但对方读到的不是你以为的"。早先放行制表符是
        照 httptools 的行为写的，但判据该照**协议**写。
    """
    if any((ord(c) < 0x20) or c in " :" or ord(c) == 0x7F for c in ks):
        logger.warning("响应头名含非法字符已跳过：example=%s key=%s", example_id, ks)
        return False
    try:
        ks.encode("latin-1")
    except UnicodeEncodeError:
        logger.warning("响应头名无法用 latin-1 编码已跳过：example=%s key=%s", example_id, ks)
        return False
    # ⚠️ 最后一道：名字必须是 RFC 7230 的 **token**（非空、只含 tchar）。上面几条挡不住
    # 的还有：空名、`Xé`（latin-1 合法但不是 tchar）、`X\xa0Y` / `X\x85Y`（0x80-0xFF
    # 区间的非 tchar）。实测 uvicorn(httptools) 会**原样发出**，而 h11 客户端解析整个
    # 响应时直接 `RemoteProtocolError: illegal header line` —— **连 body 一起拿不到**，
    # 平台侧却记 200。
    if not re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+", ks):
        logger.warning("响应头名不是合法 token 已跳过：example=%s key=%s", example_id, ks)
        return False
    return True


#: 原来只给 Stub 的 value 加了闸，名字与项目级 `global_headers` 都没闸）。
_HEADER_NAME_MAX_CHARS = 256
#: 响应头**值**长度上限。判的是**最终要发出去的字符串**（含渲染结果），
#: 不只是模板原文 —— `${faker.lexify('?' * 900000)}` 原文 29 字符、结果 90 万字符。
_HEADER_VALUE_MAX_CHARS = 64 * 1024
#: 单个响应里处理的**头条数**上限：扫描在父进程事件循环里跑，
#: 100 条 64KB 头（含未闭合 `${`）实测可烧 ~15s。真实响应头是个位数。
_MAX_RESPONSE_HEADERS = 64
#: 单个响应里**扫描的总工作量预算**（字符比较次数，≈0.2s）。
#: ⚠️ 不能按"字符数"计：扫描器的单模板预算有 1M 下限，
#: 64 条 4KB 病态头（总共才 256KB）能烧 64M 次比较 ≈ 4.3s。
_HEADER_SCAN_WORK_BUDGET = 4_000_000
#: 响应头**父进程扫描**的 wall-clock 预算（与 upstream_snapshots 的 30ms 同口径）：
#: 63×64KB 病态头实测父进程烧 ~321ms、e2e >1s。到点停止
#: 处理剩余头（丢弃 + warning），保证免认证请求的事件循环有界。
_HEADER_SCAN_TIME_BUDGET = 0.03
#: 单条响应头占位符扫描的**工作量**上限（固定值，不随头长度放大）。
#: 64KB 头在 1M 预算下实测 ~70ms；整批 4M 总预算兜住最坏情况。
_HEADER_EXPR_SCAN_MAX_WORK = 200_000


def _header_name_gate(ks: str, example_id: Any) -> bool:
    """**全部**名字侧判据的单一入口：CR/LF、平台掌控、控制字符 / 非法字符 / latin-1。

        ⚠️ 为什么要有这个"总入口"：
        上一轮把"控制字符 / latin-1"两条名字判据从 `_header_ok` 搬进 `_header_name_ok`，
        却只把 **Stub 级**路径（`_render_header_value`）改成调新函数 —— 项目级
        `global_headers` 那条路（`mock_entry`）还在直接调 `_header_ok`，于是那两条判据
        在项目级**整体消失**：用户设一个非 latin-1 的头名 → Starlette
        `Response.__init__` 抛 `UnicodeEncodeError` → 逃出 `mock_entry` → **500，且合法头
        与响应体一起丢**。正是 `bc69cb9` 刚堵上的洞。

        教训：**判据搬家必须让"只有一处"这件事由调用关系保证**，不能靠"记得改所有调用点"。
        所以这里做成：`_header_ok`（组合判据）与 `_render_header_value`（渲染前早退）
        都走这一个入口。
    """
    if "\r" in ks or "\n" in ks:
        logger.warning("响应头 key 含换行已跳过：example=%s key=%s", example_id, log_safe(ks, 100))
        return False
    if len(ks) > _HEADER_NAME_MAX_CHARS:
        logger.warning(
            "响应头 key 超过 %d 字符已跳过：example=%s len=%d",
            _HEADER_NAME_MAX_CHARS, example_id, len(ks),
        )
        return False
    if ks.strip().lower() in _HEADER_NAME_DENY:
        # 平台自己掌控的头（见 `_HEADER_NAME_DENY` 的说明）：设了会破坏响应完整性，
        # 跳过并记 warning。与 CR/LF 同一处置口径（不 500）。
        logger.warning("响应头名由平台掌控已跳过：example=%s key=%s", example_id, ks)
        return False
    return _header_name_ok(ks, example_id)


def _header_ok(name: str, value: str, example_id: Any) -> bool:
    """这个 `(name, value)` 能不能作为**真实 HTTP 头**发出去？不能则记 warning 并跳过。

        ⚠️ 抽成一处是因为**两条写响应头的路径**都要它（Stub 级渲染 + 项目级
        `global_headers`），而 发现：判据只在 Stub 那条路上，
        项目级全局头完全敞开（用户设的 `Content-Length: 3` 真的发出去，body 10 字节）。

        判据（同一条免认证热路径：**宁可丢这个头，也不能 500**）：

        **名字侧**全部走 `_header_name_gate`（CR/LF / 平台掌控 / 控制字符 / 非法字符 /
          latin-1）—— 名字不合法时 Starlette 编码头名就抛 `UnicodeEncodeError` → 500
        值含 CR/LF → 头注入
        值含其它控制字符 → 传输层掐断连接（见下）
        值**无法用 latin-1 编码** → Starlette `Response` 会 `v.encode("latin-1")`，
          中文 / 阿拉伯文 / 日文等直接抛 `UnicodeEncodeError`；它逃出 `mock_entry`
          （那里只 catch `TemplateRenderError`）→ FastAPI 默认 **500**，
          连 `_err_dict` 的友好文案都没有，**而且 `write_log` 不执行**（那次请求在
          调用日志里查不到）。手册 §6.2 明写"渲染失败时用原文保底，**不会返回 500**"
          编码失败发生在保底**之后**，所以那条承诺需要这道检查来兑现。
    """
    ks = str(name)
    if not _header_name_gate(ks, example_id):
        return False
    return _header_value_ok(ks, str(value), example_id)


def _header_value_ok(name: str, value: str, example_id: Any) -> bool:
    """**只**判值侧（名字侧见 `_header_name_gate`）。

    ⚠️ 值侧与名字侧分开，是为了让 Stub 那条路能"名字**渲染前**判、值**渲染后**判"
    （见 `_render_header_value`）而不重复判名字。
    """
    ks = str(name)
    vs = str(value)
    # ⚠️ 长度判据放这里（不是只放 `_header_render_plan`）：Stub 级与项目级
    # `global_headers` 都走这个函数，且判的是**最终字符串**（含渲染结果）。
    if len(vs) > _HEADER_VALUE_MAX_CHARS:
        logger.warning(
            "响应头值超过 %d 字符已跳过：example=%s key=%s len=%d",
            _HEADER_VALUE_MAX_CHARS, example_id, ks, len(vs),
        )
        return False
    if "\r" in vs or "\n" in vs:
        logger.warning("响应头含换行已跳过：example=%s key=%s", example_id, ks)
        return False
    # ⚠️ 除 CR/LF 之外的**控制字符**也要挡：h11 的头部值判据是
    # `[^\x00\s]+(?:[ \t]+[^\x00\s]+)*` —— `\x0b` / `\x0c` / `\x00` 会被它判非法，
    # 于是 uvicorn 直接**掐断连接**（`RemoteDisconnected`，一个字节都没回）——
    # 比 500 更糟，而且客户端拿不到任何解释。`\x7f`（DEL）同样不该出现在头部值里。
    # 可达路径：数据银行从外部接口/SQL 捕获的值带控制字符 → 写进响应头。
    if has_forbidden_header_value(vs):
        logger.warning("响应头值含控制字符已跳过：example=%s key=%s", example_id, ks)
        return False
    try:
        vs.encode("latin-1")
    except UnicodeEncodeError:
        logger.warning(
            "响应头值无法用 latin-1 编码已跳过：example=%s key=%s", example_id, ks
        )
        return False
    return True


def _header_render_plan(
    raw: str, example_id, key: str,
) -> tuple[tuple[str, bool] | None, int]:
    """响应头**渲染前**的全部判据。返回 `((原文, 是否需要渲染) | None, 扫描工作量)`。

        ⚠️ 即使返回 `None`（丢弃该头）也要把**工作量**带回去：
        病态头会被丢弃，但扫描成本已经付了；不扣预算的话"丢弃"反而成了绕过总预算的路径。
        名字/长度闸的丢弃成本可忽略，返回 0。

        判据必须早于渲染（副作用 + 成本），理由见 `_render_header_value` 的说明。
        抽出来是因为热路径要把"需要渲染的那批"**攒起来一次送进子进程**（见
        `_render_header_values_isolated`）。
    """
    ks = str(key)
    if not _header_name_gate(ks, example_id):
        return None, 0
    # ⚠️ **长度上限**：`response_headers` 没有长度校验，项目成员
    # 可以存 4MB 的头值；此后每个**免认证** `/mock` 请求都要在事件循环里扫它
    # （线性后 4MB 仍要 ~1.6s）。HTTP 头的实践上限远小于此 —— 超限直接丢弃该头。
    if len(raw) > _HEADER_VALUE_MAX_CHARS:
        logger.warning(
            "响应头 value 超过 %d 字符，已丢弃该头：example=%s key=%s len=%d",
            _HEADER_VALUE_MAX_CHARS, example_id, ks, len(raw),
        )
        return None, 0
    if "${" not in raw:
        # 静态头（无占位符）：不需要扫描/求值，直接透出。也避免 30ms 预算
        # 把一批合法静态头（如显式 Content-Type）整条丢弃。
        return (raw, False), 0
    # 自动识别守卫：占位符不全“已知”则整值按字面量透出（不求值，防存量误伤；
    # 无占位符走 render_text 纯透出分支，与旧行为一致）
    # 单条头的扫描预算按长度给（64n，最少 64K），父进程热路径不享受 1M 下限。
    # 固定工作量上限：原来 `max_work=max(64*len, 64K)` 随长度
    # 线性放大，64KB 病态头单条 291ms。固定 1M 后单条约 70ms；整批仍受
    # `_HEADER_SCAN_WORK_BUDGET`（4M）总预算约束。
    placeholders, truncated, _work = scan_placeholders_ex_work(
        raw, max_work=_HEADER_EXPR_SCAN_MAX_WORK
    )
    if truncated:
        # 重扫预算耗尽 = 后面可能还有占位符没看到 —— 既不能安全求值，也不能当纯字面量
        # 透出（那会把 `${...}` 原样发给客户端）。丢弃 + 大声记日志。
        logger.warning(
            "响应头 value 的占位符扫描被重扫预算截断，已丢弃该头：example=%s key=%s len=%d",
            example_id, ks, len(raw),
        )
        return None, _work
    if not placeholders:
        # 没有占位符 ⇒ `render_text` 就是恒等（纯透出）。**不进子进程**：
        # 静态头（Content-Type 之类）是常态，为它们付一次 IPC 不值得。
        return (raw, False), _work
    if not all(expr is None or _header_expr_known(expr) for _, _, expr in placeholders):
        return (raw, False), _work
    return (raw, True), _work


def _finalize_header_value(
    raw: str, rendered: str | None, example_id, key: str
) -> str | None:
    """响应头**渲染后**的判据；返回 None 表示跳过该头。

    `rendered is None` = 渲染失败（或整批超时）→ 按手册 §6.2 用**原文保底**。
    值侧判据含 latin-1 可编码性：非 latin-1 的值会让 Starlette `Response` 抛
    `UnicodeEncodeError` → 逃出 endpoint → 500。
    """
    candidate = raw if rendered is None else rendered
    if not _header_value_ok(key, candidate, example_id):
        return None
    return candidate


def _render_header_value(raw: str, ctx: dict, example_id, key: str) -> str | None:
    """渲染单条 Stub 响应头 value（**进程内**；仅供单测与非热路径使用）。

        ⚠️ 端点热路径**不走这里** —— 它走 `_header_render_plan` +
        `_render_header_values_isolated`（子进程 + 硬超时）。响应头模板和 body 一样可以是
        炸弹：`${faker.lexify('?'*10000000)}` 实测 **6.0 s 全程持有 GIL**。保留这个同步版本是为了让判据本身能不起子进程地单测。

        key 含 CR/LF → warning + None（key 从未检查是旧缺口，防响应头注入）
        render_text 抛错（TemplateRenderError 及 _to_string 的 TypeError/ValueError 等）
          → warning + 保底原文；保底原文仍含 CR/LF → warning + None
        渲染结果含 CR/LF → warning + None（自带换行的存储值也不得写入）
        日志只记 example_id/key/code，不记模板原文（脱敏）
    """
    # ⚠️ 名字侧的判据必须**渲染前早退**：把 deny 检查挪到渲染之后，
    # 会让本该被丢弃的头**先真的求值一遍** —— Stub 写
    # `Content-Length: ${vars.global.probe.touch()}` 或 `${http_request(...)}` 时，
    # 副作用会在免认证热路径上白跑（实测执行 1 次 vs 父提交 0 次）。
    # 这与本函数自己写的"宁可丢这个头"原则相悖。值侧的判据仍在 `_header_ok` 里。
    # ⚠️ 名字侧的**全部**判据都必须在这里（渲染前）—— N-8：
    # 后加的控制字符/latin-1 判据落在 `_header_ok`（渲染**之后**），于是
    # `X-中文: ${http_request(...)}` 这种被丢弃的头**仍然白跑一次副作用**，
    # 正是上一轮 F-5 要关掉的那个洞。判据本身走 `_header_name_gate`（单一入口）。
    plan, _work = _header_render_plan(raw, example_id, key)
    if plan is None:
        return None
    raw, needs_render = plan
    rendered: str | None = None
    if needs_render:
        try:
            rendered = render_text(raw, ctx)
        except Exception as e:
            logger.warning(
                "响应头渲染失败保底原文：example=%s key=%s code=%s",
                example_id, str(key), getattr(e, "code", type(e).__name__),
            )
    return _finalize_header_value(raw, rendered, example_id, key)


def _unpack_header_batch_results(
    results: list[Any], example_id: Any
) -> list[str | None]:
    out: list[str | None] = []
    for item in results:
        if item[0] == "ok":
            out.append(item[1])
        elif item[1] == "template_effect_failed":
            # strict 下的 HTTP 副作用失败是**响应级**错误，
            # 不按单条头的原文保底；逃出到全局异常中间件 → 500 + 日志。
            raise TemplateEffectError(item[2], path=item[3])
        else:
            logger.warning(
                "响应头渲染失败保底原文：example=%s code=%s",
                example_id, item[1],
            )
            out.append(None)
    return out


def _extract_mock_render_body(
    mock_res: dict[str, Any], is_json_mode: bool, raw_body: str
) -> str:
    body_res = mock_res.get("body")
    if isinstance(body_res, tuple) and body_res[0] == "ok":
        body_out = body_res[1]
        if len(body_res) > 2 and body_res[2]:
            static_render_cache.put(is_json_mode, raw_body, body_out)
        return body_out
    if isinstance(body_res, tuple) and len(body_res) >= 4:
        raise TemplateRenderError(
            body_res[1],
            body_res[2],
            path=body_res[3],
            message_en=body_res[4] if len(body_res) > 4 else "",
            origin=body_res[5] if len(body_res) > 5 else None,
        )
    raise TemplateRenderError(
        "render_worker_error",
        "渲染进程返回了无法识别的结果。",
        message_en="The render process returned an unrecognized result.",
    )


def _set_header_ci(
    final_headers: dict[str, str],
    key: str,
    value: str,
) -> None:
    """大小写无关写入响应头（覆盖同名异大小写旧键，避免重复 Content-Type 等）。"""
    lower = key.lower()
    for dup in [k for k in final_headers if k.lower() == lower]:
        del final_headers[dup]
    final_headers[key] = value


def _apply_rendered_headers(
    final_headers: dict[str, str],
    pending: list[tuple[str, str]],
    rendered_values: list[str | None],
    example_id: Any,
) -> None:
    for (ks, raw), value in zip(pending, rendered_values):
        done = _finalize_header_value(raw, value, example_id, ks)
        if done is not None:
            _set_header_ci(final_headers, ks, done)


async def _render_header_values_isolated(
    raws: list[str], ctx_payload: dict, example_id
) -> list[str | None]:
    """把一批响应头模板送进**渲染子进程**；返回与 `raws` 等长的结果。

        失败/超时的那条返回 `None`（调用方按原文保底）—— 与逐条渲染的语义一致，
        但**整批只有一次 IPC + 一个硬超时**：塞 N 条炸弹头不会把超时乘 N。

        ⚠️ 为什么必须隔离：响应头在**免认证热路径**上求值，
        而 `${faker.lexify('?'*10000000)}` 实测 6.0 s（10M 次随机字符生成，全程持 GIL），
        `${faker.bothify(...)}` 6.2 s —— 这些都被 `_header_expr_known` 判为"已知"，
        于是整条事件循环被冻住，而且兜底把异常吞成"用原文"，**一条失败日志都没有**。
        同一类洞在 body 上已用 `render_isolated` 关掉（见其模块 docstring），这里漏了。
    """
    total_size = sum(len(t) for t in raws if isinstance(t, str))
    batch_payload: dict[str, Any] = {
        "op": "text_batch",
        "templates": raws,
        "ctx": ctx_payload,
        # 响应头是 strict 路径 —— http_require 失败与
        # strict 下 http_try.ok=false 必须 500，不得按原文静默保底。
        "strict_http_effects": True,
    }
    if (
        RENDER_LARGE_WORKERS > 0
        and RENDER_LARGE_BYTES > 0
        and total_size > RENDER_LARGE_BYTES
    ):
        batch_payload["_pool"] = "large"
    try:
        results = await run_render(
            render_isolated,
            batch_payload,
            template_size=total_size,
        )
    except TemplateRenderError as e:
        if e.code == "template_effect_failed":
            raise
        logger.warning(
            "响应头批量渲染失败，全部按原文保底：example=%s code=%s count=%d",
            example_id, e.code, len(raws),
        )
        return [None] * len(raws)
    except Exception as e:  # noqa: BLE001 —— 头渲染绝不能让整个响应 500
        logger.warning(
            "响应头批量渲染异常，全部按原文保底：example=%s %s",
            example_id, type(e).__name__,
        )
        return [None] * len(raws)
    return _unpack_header_batch_results(results, example_id)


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

    if not check_mock_rate_limit(project_code, request):
        metrics.record_mock_rate_limited("rate")
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "1"},
            content={
                "error": "rate_limited",
                "message": "Mock 请求过于频繁，请稍后再试",
                "message_key": "errors.rateLimit.mock",
            },
        )
    allowed, inflight_acquired = try_acquire_mock_inflight(project_code)
    if not allowed:
        metrics.record_mock_rate_limited("inflight")
        return JSONResponse(
            status_code=503,
            headers={"Retry-After": "1"},
            content={
                "error": "service_busy",
                "message": "当前项目并发请求过多，请稍后重试",
                "message_key": "errors.rateLimit.mockInflight",
            },
        )

    try:
        started = time.perf_counter()

        # 兜底拿请求体（HEAD/GET 没 body 也安全）
        body_bytes = b""
        try:
            body_bytes = await request.body()
            body_text = body_bytes.decode("utf-8", errors="replace") if body_bytes else None
        except Exception:
            body_text = None

        headers = _headers_dict(request.headers)
        query = _query_dict(request)
        # 上游响应引用的会话键（0053）：非法/缺失都归一成空串，不打断请求。
        session_key = normalize_session(headers)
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
            proj = await mock_cache.get_project(session, project_code)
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
                request_path=redact_path(str(request.url.path)),
                request_headers=headers,
                request_query=query,
                request_body=body_text,
                response_status=503,
                response_headers=err_headers,
                response_body=err_body,
                latency_ms=elapsed,
                client_ip=_client_ip(request),
                matched_rule="project_disabled",
                need_id=False,
            )
            return Response(status_code=503, content=err_body, headers=err_headers)

        # 未命中透传：404 与「命中接口但无模板」都尝试上游 ----------
        fallback_project = result.project if result is not None else proj
        fallback_api = result.api if result is not None else None
        if (
            fallback_project is not None
            and (result is None or result.example is None)
            and config_of(fallback_project) is not None
        ):
            await _release_db_before_slow(session)
            try:
                fb = await forward(
                    fallback_project,
                    method=request.method,
                    path=full_sub_path,
                    query=query,
                    headers=headers,
                    body=body_bytes,
                )
            except ProxyTimeoutError:
                # 超时单独记 fallback_timeout：诊断按「上游超时」归类，
                # 与连接失败（fallback_error）分开回答。
                logger.warning(
                    "未命中透传超时 project=%s path=%s",
                    fallback_project.code, full_sub_path,
                )
                err_body = json.dumps(
                    {"error": "upstream_timeout", "message": "upstream request timed out"},
                    ensure_ascii=False,
                )
                err_headers = {
                    "Content-Type": "application/json",
                    "Vary": "Origin",
                    "X-Mock-Fallback": "timeout",
                }
                await write_log(
                    session,
                    project_id=fallback_project.id,
                    api_id=fallback_api.id if fallback_api is not None else None,
                    api_name=fallback_api.name if fallback_api is not None else None,
                    example_id=None,
                    example_name=None,
                    request_method=request.method,
                    request_path=redact_path(str(request.url.path)),
                    request_headers=headers,
                    request_query=query,
                    request_body=body_text,
                    response_status=504,
                    response_headers=err_headers,
                    response_body=err_body,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    client_ip=_client_ip(request),
                    matched_rule="fallback_timeout",
                    need_id=False,
                )
                return Response(status_code=504, content=err_body, headers=err_headers)
            except ProxyError as exc:
                logger.warning("未命中透传失败 project=%s: %s", fallback_project.code, exc)
                err_body = json.dumps(
                    {"error": "upstream_unavailable", "message": "upstream request failed"},
                    ensure_ascii=False,
                )
                err_headers = {
                    "Content-Type": "application/json",
                    "Vary": "Origin",
                    "X-Mock-Fallback": "error",
                }
                await write_log(
                    session,
                    project_id=fallback_project.id,
                    api_id=fallback_api.id if fallback_api is not None else None,
                    api_name=fallback_api.name if fallback_api is not None else None,
                    example_id=None,
                    example_name=None,
                    request_method=request.method,
                    request_path=redact_path(str(request.url.path)),
                    request_headers=headers,
                    request_query=query,
                    request_body=body_text,
                    response_status=502,
                    response_headers=err_headers,
                    response_body=err_body,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    client_ip=_client_ip(request),
                    matched_rule="fallback_error",
                    need_id=False,
                )
                return Response(status_code=502, content=err_body, headers=err_headers)
            if fb is not None:
                recorded = None
                if getattr(fallback_project, "record_misses", False) and fallback_api is not None:
                    recorded = await record_example(
                        session,
                        project=fallback_project,
                        api=fallback_api,
                        method=request.method,
                        path=full_sub_path,
                        result=fb,
                    )
                fb_body = fb.body.decode("utf-8", errors="replace")
                await write_log(
                    session,
                    project_id=fallback_project.id,
                    api_id=fallback_api.id if fallback_api is not None else None,
                    api_name=fallback_api.name if fallback_api is not None else None,
                    example_id=recorded.id if recorded is not None else None,
                    example_name=recorded.name if recorded is not None else None,
                    request_method=request.method,
                    request_path=redact_path(str(request.url.path)),
                    request_headers=headers,
                    request_query=query,
                    request_body=body_text,
                    response_status=fb.status,
                    response_headers=fb.headers,
                    response_body=fb_body,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    client_ip=_client_ip(request),
                    matched_rule="fallback_upstream",
                    need_id=False,
                )
                return Response(status_code=fb.status, content=fb.body, headers=fb.headers)

        # 情况一：未命中接口（project 不存在 / 没有匹配的 API / path 不匹配）
        if result is None:
            # 项目存在时给出最疑似的 3 个接口
            suggestions: list = []
            candidates: list = []
            candidates_truncated = False
            if project_id_for_log is not None:
                # H：这是**未认证**的 404 路径。没有 ORDER BY 时
                # `suggest_apis` 截的 1000 条取决于 DB 返回顺序；没有 LIMIT 时
                # 项目几千条接口会被全量加载（与 B4 同一类放大）。
                # N+1：多取一条只用来判断「可能还有候选没看到」，诊断据此
                # 不把「无法确认」说成「路径没配上」。
                rows = (
                    (
                        await session.execute(
                            select(Api)
                            .where(Api.project_id == project_id_for_log)
                            .order_by(Api.id.asc())
                            .limit(_MAX_SUGGEST_CANDIDATES + 1)
                        )
                    )
                    .scalars()
                    .all()
                )
                candidates_truncated = len(rows) > _MAX_SUGGEST_CANDIDATES
                candidates = rows[:_MAX_SUGGEST_CANDIDATES]
                suggestions = suggest_apis(candidates, request.method, full_sub_path)
            # 404 的具体原因：项目编码不存在 / 路径能配上但方法不对 / 路径没配上。
            # 与 406 共用同一条诊断链路（响应体、调用日志、AI 诊断、日志详情）。
            lookup_diagnostics = (
                build_api_lookup_diagnostics("project_not_found")
                if project_id_for_log is None
                else api_lookup_failure(
                    candidates, request.method, full_sub_path,
                    candidate_truncated=candidates_truncated,
                )
            )
            not_found: dict = {
                "error": "not_found_api", "message": "not found api",
                "suggestions": suggestions,
            }
            public_failure = public_api_failure(lookup_diagnostics)
            if public_failure:
                not_found.update(public_failure)
            err_body = json.dumps(not_found, ensure_ascii=False)
            err_headers = {"Content-Type": "application/json", "Vary": "Origin"}
            await write_log(
                session,
                project_id=project_id_for_log,
                api_id=None,
                api_name=None,
                example_id=None,
                example_name=None,
                request_method=request.method,
                request_path=redact_path(str(request.url.path)),
                request_headers=headers,
                request_query=query,
                request_body=body_text,
                response_status=404,
                response_headers=err_headers,
                response_body=err_body,
                latency_ms=elapsed,
                client_ip=_client_ip(request),
                matched_rule="not_found_api",
                match_diagnostics=lookup_diagnostics,
                need_id=False,
            )
            return Response(status_code=404, content=err_body, headers=err_headers)

        # 情况二：命中接口但没有可用的响应模板（example）
        if result.example is None:
            # 指出各模板缺失的关键条件键
            # 全部模板，更不需要 `response_body`（MEDIUMTEXT，实测 20×1MB 让一次
            # 未认证 406 请求多吃 19.7MB）。列裁剪 + 上限。
            siblings = (
                (
                    await session.execute(
                        select(ApiExample)
                        .options(load_only(
                            ApiExample.match_headers, ApiExample.match_query,
                        ))
                        .where(ApiExample.api_id == result.api.id)
                        .order_by(ApiExample.id.asc())
                        .limit(_MAX_MATCH_EXAMPLES + 1)
                    )
                )
                .scalars()
                .all()
            )
            diagnostics_truncated = len(siblings) > _MAX_MATCH_EXAMPLES
            siblings = siblings[:_MAX_MATCH_EXAMPLES]
            # 逐模板的失败原因由 match_request 在选模板时顺带采集（不重复求值）：
            # 缺哪个请求头 / 哪个 query 参数 / body 字段不匹配 / 变量未定义。
            # 响应体只给**键名与失败类别**（去模板名、去值）：406 是未认证路径。
            mismatches, mismatches_truncated = public_mismatches(
                result.match_diagnostics,
            )
            not_matched: dict = {
                "error": "not_matched", "message": "not found matched",
                "missing": missing_condition_keys(siblings, headers, query),
            }
            # 顶层 reason：无模板 / 条件全禁用时 mismatches 为空，只有它能让
            # 调用方知道具体是哪一类（不含模板名与值）。
            public_reason = public_match_reason(result.match_diagnostics)
            if public_reason:
                not_matched["reason"] = public_reason
            if mismatches:
                not_matched["mismatches"] = mismatches
                if mismatches_truncated:
                    not_matched["mismatches_truncated"] = True
            if diagnostics_truncated:
                # B-1：诊断只覆盖前 N 条模板，别让客户端把 missing
                # 当成完整结论。
                not_matched["diagnostics_truncated"] = True
            err_body = json.dumps(not_matched, ensure_ascii=False)
            err_headers = {"Content-Type": "application/json", "Vary": "Origin"}
            await write_log(
                session,
                project_id=result.project.id,
                api_id=result.api.id,
                api_name=result.api.name or result.api.path,
                example_id=None,
                example_name=None,
                request_method=request.method,
                request_path=redact_path(str(request.url.path)),
                request_headers=headers,
                request_query=query,
                request_body=body_text,
                response_status=406,
                response_headers=err_headers,
                response_body=err_body,
                latency_ms=elapsed,
                client_ip=_client_ip(request),
                matched_rule="not_matched",
                match_diagnostics=result.match_diagnostics,
                need_id=False,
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
            # ⚠️ 这里原来直接 `final_headers[str(k)] = str(v)`，**完全不过判据** ——
            # 用户设的项目级 `Content-Length: 3` 会真的发出去（body 10 字节），
            # 非 latin-1 的中文头会 500。与 Stub 级同一套判据。
            _gh_items = list(project.global_headers.items())
            if len(_gh_items) > _MAX_RESPONSE_HEADERS:
                logger.warning(
                    "项目级响应头条数 %d 超过上限 %d，只处理前 %d 条：project=%s",
                    len(_gh_items), _MAX_RESPONSE_HEADERS, _MAX_RESPONSE_HEADERS,
                    project.code,
                )
                _gh_items = _gh_items[:_MAX_RESPONSE_HEADERS]
            for k, v in _gh_items:
                if _header_ok(str(k), str(v), "<项目级>"):
                    _set_header_ci(final_headers, str(k), str(v))

        # ---- 数据银行：两层持久变量 + 前后置步骤（0037 起 Api 级，模板级回落）--
        # 两个层级，一次查询读齐（谁也别想只读一半）：
        #   ${vars.global.*}    ← bank_variables 里 api_id IS NULL 的项目级行（跨接口共享）
        #   ${vars.interface.*} ← 本接口的行（上次持久值）＋ **本次捕获**（内存合入，见下）
        # scope=global 的捕获写回项目级行、scope=interface 的写回本接口行（缺省
        # interface），写回后重载项目级变量，保证同请求后续模板可见；重载**不碰**
        # 接口级桶——接口级走内存合并（本次覆盖上次），重载会把本次捕获冲掉。
        vars_ctx: dict
        if result.vars_ctx is not None:
            vars_ctx = result.vars_ctx
        else:
            vars_ctx = {"interface": {}, "global": {}}
            if _load_bank_vars is _ORIG_LOAD_BANK_VARS:
                vars_ctx["global"], vars_ctx["interface"] = await mock_cache.get_bank_vars(
                    session, project.id, result.api.id
                )
            else:
                vars_ctx["global"], vars_ctx["interface"] = await _load_bank_vars(
                    session, project.id, result.api.id
                )

        # 请求体 JSON 解析提前：前后置 binds 共用（:request.body.*）。
        body_json = None
        if body_text:
            try:
                body_json = json.loads(body_text)
            except (json.JSONDecodeError, TypeError, RecursionError):
                # 匿名请求可发 50KB 未闭合嵌套 JSON 触发 RecursionError；
                # 不能让它逃逸成 500（还会跳过调用日志），按非法 JSON 处理。
                body_json = None

        def _request_binds() -> dict:
            # SQL 参数绑定上下文（query/headers/body/path/method）
            return {
                "query": query,
                "headers": {str(k).lower(): v for k, v in headers.items()},
                "body": body_json,
                "path": full_sub_path,
                "method": request.method,
                # 0053：上游响应快照（:upstream.api.<id>.body.x 绑定用）
                "upstream": upstream_loaded,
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

        # ---- 上游响应引用（0053）：加载 A 的快照，供本接口模板 / 前置 SQL 引用 ----
        # 只扫**字面量 id**：模板里的 `${upstream.api[12].body.x}` 与步骤 SQL 里的
        # `:upstream.api.12.body.x`。动态 id（`[some_var]`）在渲染前无法确定，文档
        # 已写明不支持；漏扫的后果是 Undefined（模板可 default 兜底），不是 500。
        # 加载失败按"没有上游"继续：快照库的问题绝不能让免认证 mock 端点 500。
        # 0054：引用在保存时算好落库，运行时只读列；0054 之前的存量行回退扫描一次
        if example.upstream_refs is not None:
            upstream_refs = refs_from_column(example.upstream_refs)
        else:
            # 0054 之前的存量行：回退扫描一次并 best-effort 回写，避免每请求都扫。
            # 扫描本身也必须 best-effort：辅助能力（引用预加载）失败不能把公开端点
            # 打成 500。
            example_id_for_wb = example.id
            try:
                # 回退必须用 full 扫描：截断结果写回会让运行时永久漏引用；
                # 放线程避免病态存量正文冻结事件循环。
                _report: list[bool] = []
                upstream_refs = await asyncio.to_thread(
                    refs_for_save_template,
                    example.response_body, example.response_headers,
                    report=_report,
                )
                if _report:
                    # 截断结果既不能用于本次请求，也不能写回（写回后永久漏引用）。
                    upstream_refs = set()
                else:
                    # 使用独立短事务回写，避免 commit 失败把主 session 卡进 prepared 状态或 rollback 污染 ORM 对象。
                    async with SessionLocal() as wb_session:
                        await wb_session.execute(
                            update(ApiExample).where(
                                ApiExample.id == example_id_for_wb,
                                # ORM 写 None 到 JSON 列会存成 JSON null（不是 SQL NULL），
                                # 两种形态都要匹配，否则回写 rowcount=0。
                                or_(
                                    ApiExample.upstream_refs.is_(None),
                                    func.json_type(ApiExample.upstream_refs) == "NULL",
                                ),
                            ).values(upstream_refs=refs_to_column(upstream_refs))
                        )
                        await wb_session.commit()
            except Exception as e:  # noqa: BLE001
                upstream_refs = set()
                logger.warning(
                    "存量模板的上游引用回退扫描失败（按无引用继续）：example=%s %s: %.200s",
                    example_id_for_wb, type(e).__name__, log_safe(e, 200),
                )
        # 日志参数先取局部标量（rollback/异常后访问 ORM 属性会触发懒加载 → 500）
        upstream_log_project_id = project.id
        upstream_log_api_id = result.api.id
        upstream_log_example_id = example.id
        if pre_cfg or post_cfg:
            # best-effort：步骤 SQL 扫描失败（表结构/DB 抖动）不能把 mock 打成 500，
            # 也不能丢调用日志。SAVEPOINT 只回滚这条失败查询。
            try:
                async with session.begin_nested():
                    upstream_refs |= await collect_step_refs(
                        session, project.id, (pre_cfg, post_cfg)
                    )
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "前置/后置步骤 SQL 的上游引用扫描失败（忽略）：project=%s api=%s "
                    "example=%s %s: %.300s",
                    upstream_log_project_id, upstream_log_api_id,
                    upstream_log_example_id, type(e).__name__, log_safe(e, 300),
                )
        upstream_loaded: dict = {"api": {}, "example": {}}
        # 日志参数已在上面取成局部标量：except 里 rollback 会 expire ORM 对象，
        # 之后任何一次属性访问都会触发懒加载 → MissingGreenlet（实测 DROP 表 /
        # monkeypatch load_snapshots 都会复现）。
        if upstream_refs:
            try:
                # ⚠️ 必须用 SAVEPOINT：直接 rollback 会把请求 session 里已加载的
                # project/api/example 全部 expire，之后任何一次属性访问（例如
                # `result.project.faker_locale`、`example.status_code`）都会在
                # greenlet 外触发懒加载 → MissingGreenlet → 200 变 500。
                # 测试工程师实测：DROP 快照表 / monkeypatch load_snapshots 都能复现。
                # SAVEPOINT 回滚只撤销这一条失败语句，不动外层事务与 ORM 对象。
                async with session.begin_nested():
                    upstream_loaded = await load_snapshots(
                        session, project.id, session_key, upstream_refs
                    )
            except Exception as e:  # noqa: BLE001 —— 见上：加载失败不能打断响应
                logger.warning(
                    "上游快照加载失败（按无上游继续）：project=%s api=%s example=%s "
                    "%s: %.300s",
                    upstream_log_project_id, upstream_log_api_id,
                    upstream_log_example_id, type(e).__name__, log_safe(e, 300),
                )
        upstream_header = format_refs_header(upstream_loaded)
        upstream_log_refs = refs_meta(upstream_loaded)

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
                    # 当前 ctx 与接口 id 进执行器 —— HTTP/SQL 步骤按
                    # 当前桶渲染（含上一次调用持久值与本请求已捕获值），步骤间
                    # 捕获经执行器合回同一份 ctx，下一步立即可见。
                    vars_ctx=vars_ctx, api_id=result.api.id,
                    request_headers=headers,
                )
                # 本次捕获合进**接口级**桶：本次覆盖上次持久值（渲染优先级
                # 本次 > 上次 > Undefined）。`if v is not None` 不是防御性冗余——
                # capture_values 零命中会给 None，那是「没捕到」而不是「捕到了空」，
                # 让它覆盖等于把上次持久值冲掉、兜底凭空失效（§3.1）。
                vars_ctx["interface"] = {
                    **vars_ctx["interface"],
                    **{k: v for k, v in _localize_captures(pre_bank).items()
                       if v is not None},
                }
                if pre_writes:
                    # api_id 是 keyword-only 的**作用域目标**：writes 里 scope=interface
                    # 的项按它落本接口的行（缺了会撞 loud 守卫，见
                    # project_var_writeback.upsert_project_writes）；scope=global 的项
                    # 忽略它，谓词固定 api_id IS NULL。
                    await _upsert_project_writes(
                        session, project.id, pre_writes, details=pre_details,
                        api_id=result.api.id,
                    )
                    # 重载落库的项目级变量（已含刚写回的行）；接口级桶不受影响
                    if _load_global_vars is _ORIG_LOAD_GLOBAL_VARS:
                        vars_ctx["global"] = (
                            await mock_cache.get_bank_vars(session, project.id, None)
                        )[0]
                    else:
                        vars_ctx["global"] = await _load_global_vars(session, project.id)
            except AppError as e:
                # 生产排障主入口：对外 500 已脱敏，细节只在这里与调用日志
                logger.warning(
                    "前置步骤执行失败：project=%s api=%s example=%s code=%s detail=%s",
                    project.id, result.api.id, example.id, e.code, log_safe(e.message, 500),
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
                    ErrorCode.INTERNAL,
                    f"前置步骤执行异常：{type(e).__name__}",
                    key="errors.mock.preStepFailed",
                    params={"p1": str(type(e).__name__)},
                )
            finally:
                pre_phase_ms = int((time.perf_counter() - t_pre) * 1000)

        # 构造模板上下文：把路径参数 / headers / query / body 透传给表达式
        # ⚠️ 渲染在**子进程**里做（`render_isolated`），所以这里要留一份**原料**：
        # ctx 里是 request/faker 等对象，跨不了进程；原料全是普通数据（见 render_isolated
        # 的模块 docstring：静态闸不可 sound，唯一能中断 GIL 内 C 调用的是 kill 进程）。
        _ctx_payload = dict(
            method=request.method,
            path=full_sub_path,
            headers=headers,
            query=query,
            body=body_text,
            path_params=result.path_params,
            client_ip=_client_ip(request),
            vars=vars_ctx,
            faker_locale=getattr(result.project, "faker_locale", None),
            # 0053：上游响应快照（模板 `${upstream.api[12].body.x}` 引用用）。
            # 走 `_ctx_payload` 单一真源：父进程不重造 ctx，由子进程按同一原料重建。
            upstream=upstream_loaded,
            # body 走非 strict；响应头那条 text_batch / mock_render 头部分使用
            # strict，所以这里显式给默认值。
            strict_http_effects=False,
        )

        # ---- Stub 级响应头收集与静态/动态分流 ----------------------------------
        # 判据留在父进程（名字闸必须早于求值）；需要渲染的动态头与正文尽量合并为
        # 一次子进程往返（仅当存在动态 Content-Type 时先渲染头再定正文渲染模式）。
        pending: list[tuple[str, str]] = []
        if isinstance(example.response_headers, dict):
            _rh_items = list(example.response_headers.items())
            _scan_budget = _HEADER_SCAN_WORK_BUDGET
            _scan_deadline = time.monotonic() + _HEADER_SCAN_TIME_BUDGET
            if len(_rh_items) > _MAX_RESPONSE_HEADERS:
                logger.warning(
                    "Stub 响应头条数 %d 超过上限 %d，只处理前 %d 条：example=%s",
                    len(_rh_items), _MAX_RESPONSE_HEADERS, _MAX_RESPONSE_HEADERS,
                    example.id,
                )
                _rh_items = _rh_items[:_MAX_RESPONSE_HEADERS]
            for k, v in _rh_items:
                # 「保留但不生效」形态：{"value": "...", "enabled": false}
                # → 该响应头**不下发**；启用的对象形态只取 value。
                # 存量数据是纯字符串，走 else 分支，行为不变。
                if isinstance(v, dict):
                    if v.get("enabled") is False:
                        continue
                    v = v.get("value", "")
                if isinstance(v, (list, tuple)):
                    # str(list) 可能巨大（10MB 列表头实测 str 本身 108ms）：
                    # 按元素长度和先估，超 64KB 直接丢弃该头（渲染侧也会丢）。
                    _total = 0
                    for _item in v:
                        _total += len(_item) if isinstance(_item, str) else 32
                        if _total > _HEADER_VALUE_MAX_CHARS:
                            break
                    if _total > _HEADER_VALUE_MAX_CHARS:
                        logger.warning(
                            "响应头 value 过大（list），已丢弃该头：example=%s key=%s",
                            example.id, str(k)[:100],
                        )
                        continue
                _raw_v = str(v)
                ks = str(k)
                if getattr(example, "is_recorded", False):
                    if _header_name_gate(ks, example.id):
                        done = _finalize_header_value(_raw_v, None, example.id, ks)
                        if done is not None:
                            _set_header_ci(final_headers, ks, done)
                    continue
                _is_dynamic = "${" in _raw_v
                # 静态头永远处理（无扫描成本）；动态头超预算时**逐条跳过**（continue），
                # 不能 break —— 否则后面的合法静态头（含显式 Content-Type）会被一起
                # 丢掉。
                if _is_dynamic and (
                    _scan_budget <= 0 or time.monotonic() >= _scan_deadline
                ):
                    logger.warning(
                        "响应头扫描预算用尽，跳过该动态头：example=%s key=%s",
                        example.id, ks[:100],
                    )
                    continue
                plan, _work = _header_render_plan(_raw_v, example.id, ks)
                # ⚠️ **先扣工作量再判丢弃**：病态头会被丢弃，但扫描成本
                # 已经付了。名字/长度闸的丢弃返回 0，不会误伤后面的头（P3-1）。
                _scan_budget -= _work
                if plan is None:
                    continue
                raw, needs_render = plan
                if not needs_render:
                    done = _finalize_header_value(raw, None, example.id, ks)
                    if done is not None:
                        _set_header_ci(final_headers, ks, done)
                    continue
                pending.append((ks, raw))

        has_dynamic_ct = any(ks.lower() == "content-type" for ks, _ in pending)
        fmt = _normalized_resp_format(getattr(example, "response_format", None))
        raw_body: str = example.response_body or ""
        body_out = ""
        render_failed: TemplateRenderError | None = None

        if has_dynamic_ct and pending:
            await _release_db_before_slow(session)
            rendered_values = await _render_header_values_isolated(
                [raw for _, raw in pending], _ctx_payload, example.id
            )
            _apply_rendered_headers(final_headers, pending, rendered_values, example.id)
            pending = []

        if not any(k.lower() == "content-type" for k in final_headers):
            fallback_ct = _RESPONSE_FORMAT_TO_CT.get(fmt, "application/json")
            content_type = fallback_ct
        else:
            fallback_ct = None
            content_type = _pick_content_type(final_headers)

        # 仅当 Content-Type 主类型为 application/json 时走 JSON 模式
        is_json_mode = (
            content_type.lower().split(";", 1)[0].strip() == "application/json"
        )

        t_render = time.perf_counter()
        need_body_render = False
        if not raw_body:
            # 空模板：跳过渲染，直接返回空串
            body_out = ""
        elif fmt == "asset" or getattr(example, "is_recorded", False):
            # asset 引用与上游录制响应均为静态正文，不做模板/指令求值（D-3 防 SSTI）。
            body_out = raw_body
        else:
            cached_body = static_render_cache.get(is_json_mode, raw_body)
            if cached_body is not None:
                body_out = cached_body
            else:
                need_body_render = True

        if pending and not need_body_render:
            await _release_db_before_slow(session)
            rendered_values = await _render_header_values_isolated(
                [raw for _, raw in pending], _ctx_payload, example.id
            )
            _apply_rendered_headers(final_headers, pending, rendered_values, example.id)
        elif need_body_render:
            hdr_raws = [raw for _, raw in pending]
            tpl_size = len(raw_body) + sum(len(r) for r in hdr_raws)
            mock_payload: dict[str, Any] = {
                "op": "mock_render",
                "headers": hdr_raws,
                "body": raw_body,
                "is_json_mode": is_json_mode,
                "ctx": _ctx_payload,
            }
            if (
                RENDER_LARGE_WORKERS > 0
                and RENDER_LARGE_BYTES > 0
                and tpl_size > RENDER_LARGE_BYTES
            ):
                mock_payload["_pool"] = "large"
            await _release_db_before_slow(session)
            try:
                mock_res = await run_render(
                    render_isolated,
                    mock_payload,
                    template_size=tpl_size,
                )
                if "header_effect_err" in mock_res:
                    herr = mock_res["header_effect_err"]
                    if len(herr) >= 3:
                        msg_err, err_path, err_en = herr[0], herr[1], herr[2]
                    else:
                        msg_err, err_path, err_en = herr[0], herr[1], ""
                    raise TemplateEffectError(msg_err, path=err_path, message_en=err_en)
                if pending:
                    hdr_vals = _unpack_header_batch_results(
                        mock_res.get("headers") or [], example.id
                    )
                    _apply_rendered_headers(final_headers, pending, hdr_vals, example.id)
                body_out = _extract_mock_render_body(mock_res, is_json_mode, raw_body)
            except TemplateEffectError:
                raise
            except TemplateRenderError as e:
                if pending and getattr(e, "origin", None) in ("header_timeout", "header_crash"):
                    logger.warning(
                        "响应头批量渲染失败，全部按原文保底：example=%s code=%s count=%d",
                        example.id, e.code, len(pending),
                    )
                    _apply_rendered_headers(
                        final_headers, pending, [None] * len(pending), example.id
                    )
                    try:
                        body_len = len(raw_body)
                        body_only_payload: dict[str, Any] = {
                            "op": "mock_render",
                            "headers": [],
                            "body": raw_body,
                            "is_json_mode": is_json_mode,
                            "ctx": _ctx_payload,
                        }
                        if (
                            RENDER_LARGE_WORKERS > 0
                            and RENDER_LARGE_BYTES > 0
                            and body_len > RENDER_LARGE_BYTES
                        ):
                            body_only_payload["_pool"] = "large"
                        body_only = await run_render(
                            render_isolated,
                            body_only_payload,
                            template_size=body_len,
                        )
                        body_out = _extract_mock_render_body(body_only, is_json_mode, raw_body)
                    except TemplateRenderError as body_err:
                        render_failed = body_err
                        logger.warning(
                            "模板渲染失败：project=%s api=%s example=%s code=%s path=%s detail=%s",
                            project.id, result.api.id, example.id,
                            body_err.code, log_safe(body_err.path, 200), log_safe(body_err, 500),
                        )
                        body_out = ""
                else:
                    render_failed = e
                    logger.warning(
                        "模板渲染失败：project=%s api=%s example=%s code=%s path=%s detail=%s",
                        project.id, result.api.id, example.id,
                        e.code, log_safe(e.path, 200), log_safe(e, 500),
                    )
                    body_out = ""  # 失败时不回显原始模板，避免泄露内部表达式

        if fallback_ct is not None and not any(
            k.lower() == "content-type" for k in final_headers
        ):
            final_headers["Content-Type"] = fallback_ct

        render_ms = int((time.perf_counter() - t_render) * 1000)
        elapsed = int((time.perf_counter() - started) * 1000)

        # 人工延迟（毫秒），不计入 latency_ms
        # 按 example.delay_strategy 计算实际等待时长；strategy 缺失时回退 response_delay
        delay_ms = _resolve_delay_ms(example)
        if delay_ms > 0:
            await _release_db_before_slow(session)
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
                        except (json.JSONDecodeError, TypeError, RecursionError):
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
                    # 后置步骤同样按当前 ctx 渲染（前置捕获与持久值都在
                    # 桶里）；api_id 供 interface 判定。
                    vars_ctx=vars_ctx, api_id=result.api.id,
                    request_headers=headers,
                )
                if post_writes:
                    # 后置写回持久化：同请求已无模板可消费，写回只为**下一次请求**的
                    # 兜底（interface 读本接口的行、global 读项目级行）。
                    # 这里**不再重载** vars_ctx：渲染已经结束，没有任何读者
                    await _upsert_project_writes(
                        session, project.id, post_writes, details=post_details,
                        api_id=result.api.id,
                    )
            except AppError as e:
                logger.warning(
                    "后置步骤执行失败：project=%s api=%s example=%s code=%s detail=%s",
                    project.id, result.api.id, example.id, e.code, log_safe(e.message, 500),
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
                    ErrorCode.INTERNAL,
                    f"后置步骤执行异常：{type(e).__name__}",
                    key="errors.mock.postStepFailed",
                    params={"p1": str(type(e).__name__)},
                )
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
        # 模板引用的 ${vars.global.*} 必然未定义，报 pre_steps_failed 才是根因。
        error_payload: dict | None = None
        error_rule: str | None = None
        if pre_steps_error is not None:
            error_payload = {
                "error": "pre_steps_failed",
                # 对外脱敏：只给通用文案与错误码，细节（数据源名/内部路径）留在调用日志
                # i18n：message_key 给前端翻译用，中文 message 原样保留
                #   （外部 API 消费者与 knowledge_for_error() 都读它）
                "message": "前置步骤执行失败，详情见调用日志或到数据银行试运行对应操作",
                "message_key": "errors.mock.preStepFailedGeneric",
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
                "message_key": "errors.mock.postStepFailedGeneric",
                "code": post_steps_error.code,
                "api_id": result.api.id,
                "example_id": example.id,
            }
            error_rule = "post_steps_failed"
        elif render_failed is not None:
            # 模板渲染失败：500 + 标准错误体；强制 application/json
            # 对外脱敏：message 通用化（str(e) 会暴露模板引用的命名空间/变量名）
            _busy = render_failed.code == "render_busy"
            error_payload = {
                "error": "template_render_failed",
                "message": (
                    "渲染服务繁忙，请稍后重试"
                    if _busy
                    else "模板渲染失败，详情见调用日志或到试一试抽屉验证"
                ),
                # 英文同义体：这一句不含本次细节（细节在
                # 日志里），所以是固定翻译；正文仍原样展示 —— 它是对外响应体的一部分。
                "message_en": (
                    "The render service is busy; try again shortly"
                    if _busy
                    else "Template rendering failed; see the call log or verify it in the Try panel"
                ),
                "code": render_failed.code,
                "path": render_failed.path,
            }
            # 细节落日志（同 pre_steps_failed 的日志体机制）
            log_detail = str(render_failed)
            error_rule = "render_failed"

        if error_payload is not None:
            # 响应体（对外脱敏）与日志体（含 detail 供排障）分离：
            # detail 曾随同一 err_body 泄露给免认证调用者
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
            # 渲染池排队超时是容量问题，不是模板错误：503 + Retry-After，
            # 避免客户端把 500 当永久失败或立即重试放大。
            err_status = 503 if (render_failed is not None and render_failed.code == "render_busy") else 500
            if err_status == 503:
                err_headers["Retry-After"] = "1"
            await write_log(
                session,
                project_id=project.id,
                api_id=result.api.id,
                api_name=result.api.name or result.api.path,
                example_id=example.id,
                example_name=example.name,
                request_method=request.method,
                request_path=redact_path(str(request.url.path)),
                request_headers=headers,
                request_query=query,
                request_body=body_text,
                response_status=err_status,
                response_headers=err_headers,
                response_body=err_body,
                latency_ms=elapsed,
                client_ip=_client_ip(request),
                matched_rule=error_rule,
                delay_ms=delay_ms,
                steps_detail=steps_detail,
                upstream_refs=upstream_log_refs,
                need_id=False,
            )
            return Response(
                status_code=err_status,
                content=resp_body,
                headers=err_headers,
            )

        # M18-b：资源响应----
        #
        # ⚠️ **插入点在后置步骤之后**：后置看到的必须是**文本形态**（`asset:12`），
        # 因为「后置不能改 body」是结构保证 —— body_out 在后置之后只读。若把
        # 解码/取字节提到前面，body_out 会变成 bytes，`:response.body` 绑定的
        # 形态就变了，那条结构保证也不再成立。
        #
        # CT 优先级在此**反转**，且**只对资源格式**：取出的字节与头必须一致，
        # 否则 nosniff 下浏览器只显示坏图。正文解析复用
        # `services/asset_response`（规格 §6：运行时与预览端点共用同一份，
        # 两处各写一遍是明令禁止的）。
        #
        # ⚠️ 四个变量必须**先无条件初始化**：Python 里 302 分支不会给 upload 分支
        # 赋值，后面统一引用时就是 NameError（= 500 逃逸）。
        asset_early: Response | None = None
        asset_bytes: bytes | None = None
        asset_headers: dict[str, str] = {}
        asset_row: Asset | None = None
        # 空 body 走文本路径（下面要解出资源 id）；asset 之外的格式**永远不进
        # 这个块**，存量响应的字节与头因此逐字不变。
        #
        # `fmt == "image"` 那条内联 base64 的分支随「图片」格式
        # 一起下线了（原来在这里 `parse_image_body(body_out)` 解出字节）。现在
        # asset 分支是**唯一**路径，也不再需要 if/else 分派。
        asset_fmt_active = fmt == "asset" and bool(raw_body)
        if asset_fmt_active:
            try:
                ref = parse_redirect_body(body_out)
                # 跨项目与「不存在」查不到同一个结果 → 同一句文案，不区分
                # （区分就等于开一个跨项目存在性探测口）
                asset_row = (await session.execute(
                    select(Asset).where(
                        Asset.id == ref.asset_id,
                        Asset.project_id == project.id,
                    )
                )).scalar_one_or_none()
                if asset_row is None:
                    # ⚠️ `ref.asset_id` 插进文案是有界的：它来自
                    # `parse_redirect_body` → `parse_asset_ref`，而那条正则把
                    # 数字串限死在 10 位（见 `asset_refs._STRICT_RE` 旁注释）。
                    # **这不是装饰**：限长之前，超长串会撞 Python 3.11+ 的 4300
                    # 位上限在 `int()` 处抛 `ValueError`，那个异常与本函数
                    # 「不是引用」的 ValueError 同型，于是被下面那个
                    # `except ValueError` 接住、把 CPython 原文
                    # （「Exceeds the limit (4300 digits) … set_int_max_str_digits」）
                    # 当成用户文案回显。限长之后这条路上不存在超长串。
                    raise AssetError(
                        f"引用的资源 #{ref.asset_id} 不存在或已被删除",
                        f"Referenced asset #{ref.asset_id} does not exist or was deleted")
                # ⚠️ **不变式：不允许「看不懂的 kind 参与语义决策」。**
                # 白名单式（`== "upload"`）而不是黑名单式（`!= "url"` 就当 upload）：
                # 第三种 kind 时黑名单式会**放行**，实测给出
                # `200 + Content-Type: image/png + **完整图片体**`（库里
                # content_b64 有值时）；若那一列是 NULL 则更糟 ——
                # `decode_asset("")` 给 0 字节附件。一个既不是跳转也不是有效
                # 字节的响应，分派要的是 fail-closed：看不懂的行就当它坏了。
                #
                # 枚举落在否定的哪一侧**不是风格选择**，是问题形态决定的：
                # 这里问「**这是**谁」（答不上来就不发）→ 白名单；
                # `assets.py` 的 delivery 守卫问「**谁豁免**」（只有 url 型豁免）
                # → 黑名单。两处由同一条不变式各自导出，**不要为了统一而统一** ——
                # 统一成 `== "upload"` 会让 `assets.py` 那处真的 fail-open。
                if asset_row.kind == "url":
                    # ⚠️ 只 302，**绝不代抓**：服务端永不请求那个 URL。有 fetch
                    # 就是 SSRF 原语（哪怕出网前校验过 scheme 也一样）。
                    #
                    # ⚠️ 三道判定，缺一道就有一种坏行。**它们拦的不是「某层会报错」**
                    # ——生产上没有任何一层会拦（uvicorn `--http auto` 选中
                    # httptools，响应头是裸 `b"".join`，零校验；h11 只在测试与
                    # ASGITransport 之外才可能出场），这些畸形值是**原样上响应线、
                    # 不报错、不变红**。所以判据按「比所有层都严」写：
                    # 1) `url_header_problem`：C0+DEL+非 ASCII（含拉丁 1 区间）。
                    # 2) 空白补判：空白（0x20/0x09）在入库路径上由 `_URL_RE` 那一层
                    #    拦（分层契约见该函数 docstring），运行时**没有**那一层。
                    #    合法 URL 不含裸空格（要空必须 percent-encode），不误拒。
                    # 3) `url_unparseable`：`urlsplit` 抛异常，**或** parse 出来
                    #    没有 scheme / 没有 netloc —— 后者是 `redact_url` 第二处
                    #    无条件 `return raw` 的域，漏了它就等于
                    #    `?access_token=LEAK` 明文进 request_logs（I-2 只关一半）。
                    if (url_header_problem(asset_row.url)
                            or any(c.isspace() for c in (asset_row.url or ""))
                            or url_unparseable(asset_row.url)):
                        raise AssetError(
                            "资源地址已损坏，无法跳转，请重新创建该资源",
                            "The asset URL is corrupted and cannot redirect; recreate the asset")
                    asset_early = Response(
                        status_code=302,
                        headers={
                            # Location **原样**：脱敏了就跳不动，密钥只在日志侧遮。
                            "Location": asset_row.url,
                            # Content-Length 不手写：Starlette 对 302 + 空 body 会
                            # 自己补 `content-length: 0`（实测）。手写的那一行是
                            # 死代码，而死代码比缺代码更容易误导后人。
                            # 诊断头与其它 mock 响应一致（「试一试」与排障要用）
                            "X-Mock-Api-Id": str(result.api.id),
                            "X-Mock-Example-Id": str(example.id),
                            "X-Mock-Matched-Rule": result.matched_rule or "",
                            # 0053：本次实际加载到的上游快照（无引用时不发这个头）
                            **({"X-Mock-Upstream": upstream_header}
                               if upstream_header else {}),
                        },
                    )
                elif asset_row.kind == "upload":
                    # 两代行读取收进 asset_store.read_asset_bytes 单一入口
                    # （object_id 非空→统一存储层；NULL→旧 content_b64 兼容读）。
                    # AppError（字节缺失/坏 base64）转同语义 AssetError——
                    # 本函数的既定出口是受控 500 + ValueError/AssetError 文案，
                    # 保持与「资源数据已损坏」分支同一形态。绝不能回退直读
                    # content_b64：新格式行该列恒 NULL，直读静默发空 body
                    # （变异验证 M4 实测 mock 旧测试抓不住，靠
                    # test_mock_asset_response.py 的新格式行用例钉住）。
                    from app.errors import AppError as _AppError
                    from app.services.asset_store import read_asset_bytes
                    try:
                        asset_bytes = await read_asset_bytes(session, asset_row)
                    except _AppError as e:
                        raise AssetError(
                            str(e),
                            "The asset data is corrupted and cannot be served; re-upload the asset",
                        ) from e
                    # mime 出库再净化一次：入库时是嗅探产物，但手工改库能塞进
                    # 含 CR/LF 的脏值，而它要直接进 Content-Type。判的是**净化后**
                    # 的值，下面的位图判定与响应头必须是同一个来源。
                    mime = safe_asset_mime(asset_row.mime)
                    asset_headers = {
                        "Content-Type": mime,
                        "X-Content-Type-Options": "nosniff",
                    }
                    # ⚠️ 承重安全分支，`or not is_bitmap_mime(mime)` 那一半别删，
                    # 也**别把它改回 `mime.startswith("image/")`** —— 那是**前缀
                    # 判定**，会把 `image/svg+xml` 划进「可内联渲染」那一侧，而
                    # nosniff 只禁止「纠正 CT」、不禁止「按 CT 解释内容」，浏览器
                    # 照样执行 SVG 里的 `<script>`：在**免认证公开**端点上那就是
                    # 存储型 XSS。判据是白名单（`asset_sniff.IMAGE_MIME_WHITELIST`，
                    # 六个位图 mime），共享出口 `is_bitmap_mime`，
                    # 预览端点与 PUT 守卫用的是同一个函数。
                    #
                    # 另一半理由（与上面互补）：嗅探只读文件前 256 字节，空白填充的
                    # `<script>` 会被判成 text/plain 而不进脚本类 denylist，所以
                    # 任何非位图都必须强制下载 —— 即便 mime 判错，浏览器也只会
                    # 下载不执行。
                    # 合法存量行两种写法完全等价（mime 只能来自 sniff_mime，
                    # 其 image/* 产出要么在白名单里、要么 svg 被 denylist 拒收），
                    # 变的只是脏行的下场。删掉它不会有任何测试变红，故由
                    # tests/test_mock_asset_response.py 单独钉住。
                    #
                    # ## ⚠️ 生效值 = 模板级覆盖 or 资源库那一行
                    #
                    # `example.asset_delivery` 让**同一个响应模板**覆盖资源库里的
                    # delivery：资源库里配的是「直接显示」，某个只想把它当下载附件
                    # 发出去的接口在自己的模板上写一行即可，而别的接口不受影响。
                    # `or` 而不是 `is not None`：NULL 的语义就是「继承」，用
                    # `is not None` 会把「没设置」当成一个具体的展示方式。
                    #
                    # 脏值（例如手改库塞进来的 "attachement"）在这里的后果是
                    # 「当成非 attachment」⇒ 走位图白名单那一侧 —— 而位图本来就是
                    # inline 的缺省，非位图仍被下面那半强制下载。**fail-closed**：
                    # 认不出来的值只可能收紧，绝不会把非位图放进可内联渲染的那一侧。
                    # 真正承重的是下面 `or not is_bitmap_mime(mime)` 那一半，
                    # 它**完全不受本列影响** —— 本列不是绕过 XSS 防线的开关。
                    effective_delivery = example.asset_delivery or asset_row.delivery
                    if (effective_delivery == "attachment"
                            or not is_bitmap_mime(mime)):
                        # ⚠️ 两个必须：
                        #   1) 调 asset_store 的唯一出口，不要拼 f-string ——
                        #      「保存时已净化过」只挡得住注入，挡不住非 ASCII：
                        #      中文名会 500，重音符名会静默上裸高位字节。而这里
                        #      是**免认证**端点，畸形头的影响面更大。
                        #   2) 传字面量 "attachment"，**不透传 effective_delivery**
                        #      —— 生效值可能是 "inline"（模板级覆盖 + 位图），
                        #      而这一行之所以进来正是因为「**非位图**」或「生效值
                        #      是 attachment」两者之一成立。传 effective 等于让
                        #      「非位图」这一支从强制下载退化成 inline：那是
                        #      XSS 防线（见上面 `or not is_bitmap_mime` 的注释）。
                        asset_headers["Content-Disposition"] = content_disposition(
                            asset_row.filename, "attachment")
                else:
                    # 第三种 kind：显式失败，不猜语义（不变式见上面分派处的注释）。
                    # 走同一个 ValueError 出口 → 受控 500 + 一条可排障的日志。
                    # `/raw` 预览端点守同一条不变式：同一份损坏数据不允许在一个
                    # 端点是 200、在另一个是错误。
                    raise AssetError(
                        "资源数据已损坏，无法下发，请重新上传该资源",
                        "The asset data is corrupted and cannot be served; re-upload the asset")
            except ValueError as e:
                # 解析层的全部失败都是 ValueError，全仓只注册 AppError
                # （app/errors.py），ValueError 逃出去就是未捕获异常 = 500 逃逸。
                #
                # 对外文案是 `str(e)`：这些消息**全都是我们自己写的用户文案**
                # （asset_response / asset_refs / asset_store 的规格 §9 逐字文案
                # 与上面两处 raise），不含载荷、资源内容或内部路径。绝不能回显
                # base64 或异常原文。跨项目与「不存在」共用同一条文案。
                err_payload = {
                    "error": "invalid_asset_body",
                    "message": str(e),
                    "code": "invalid_asset_body",
                }
                # 英文同义体：`str(e)` 是中文原文，只给
                # `message_en`；未知来源的 ValueError 没有 `en` 时不加字段（形状与今天一致）。
                _err_en = getattr(e, "en", "")
                if _err_en:
                    err_payload["message_en"] = _err_en
                # 日志体多带 api_id/example_id/detail，与前置/后置/渲染三条失败
                # 出口同形（响应体脱敏、日志体可排障）。少了它，这次请求在调用日志里
                # 就只剩一句「500」，没有任何可定位信息。
                log_payload = dict(err_payload)
                log_payload["api_id"] = result.api.id
                log_payload["example_id"] = example.id
                log_payload["detail"] = str(e)
                err_headers = {"Content-Type": "application/json"}
                await write_log(
                    session,
                    project_id=project.id,
                    api_id=result.api.id,
                    api_name=result.api.name or result.api.path,
                    example_id=example.id,
                    example_name=example.name,
                    request_method=request.method,
                    request_path=redact_path(str(request.url.path)),
                    request_headers=headers,
                    request_query=query,
                    request_body=body_text,
                    response_status=500,
                    response_headers=err_headers,
                    response_body=json.dumps(log_payload, ensure_ascii=False),
                    latency_ms=elapsed,
                    client_ip=_client_ip(request),
                    matched_rule="invalid_asset_body",
                    delay_ms=delay_ms,
                    steps_detail=steps_detail,
                    upstream_refs=upstream_log_refs,
                    need_id=False,
                )
                return Response(
                    status_code=500,
                    content=json.dumps(err_payload, ensure_ascii=False),
                    headers=err_headers,
                )

        # ---- 日志体：资源响应不存正文（免认证端点会把日志表灌爆）----
        # 只存「它是什么」：CT · 字节数 · sha256 前 8 位 —— 排障要能确认
        # 「发出去的是不是同一份字节」。
        # 原文写的是「不存 base64 全文」「64KB×N 的正文撑爆
        # MEDIUMTEXT」，那是内联 base64 格式在世时的顾虑。正文现在只有一个
        # `asset:<id>` 引用（几十字符），撑不爆任何东西 —— 真正不能存的是
        # **取出来的字节**，而那正是下面做的事：字节只在响应里流过，不入库。
        #
        # ⚠️ 这一段**必须在 try 之外**：脱敏/摘要属于「写日志」这一步，把它塞进
        # 解析的 try 里，一次日志侧的异常就会被报成 `invalid_asset_body` ——
        # 归因错了，排查方向也错了（资源本身是好的）。
        # write_log / record_snapshot 失败都会 rollback 并 expire ORM 对象；
        # 响应构造（含 asset 分支日志头）需要的标量必须提前取出（P1 根因）。
        resp_api_id = result.api.id
        resp_example_id = example.id
        resp_matched_rule = result.matched_rule or ""
        resp_status = example.status_code
        snapshot_project_id = project.id

        log_body = body_out
        # 日志记**实际发出去的**头：用户可在项目级头里伪造 X-Mock-Upstream，
        # 响应侧已剥离，日志若照抄 final_headers 就会与客户端看到的不一致
        log_headers = _strip_platform_headers(final_headers)
        # 实际响应会带这 3 个诊断头（resp_headers 里加），日志必须与客户端一致
        log_headers.update({
            "X-Mock-Api-Id": str(resp_api_id),
            "X-Mock-Example-Id": str(resp_example_id),
            "X-Mock-Matched-Rule": resp_matched_rule,
        })
        if upstream_header:
            log_headers["X-Mock-Upstream"] = upstream_header
        log_status = resp_status
        if asset_fmt_active:
            # 不变式：`asset_early is None` ⟹ `asset_bytes` 已赋值（上面两个分支
            # 各自只走一条，且失败都 raise 了）。下面写 `or b""` 不是兜底「脏数据」，
            # 而是**万一将来加了第三个分支忘了赋值**，也只发出空字节而不是
            # `len(None)` TypeError 逃逸成 500。
            data = asset_bytes or b""
            if asset_early is not None:
                # 302：状态码记真实值，日志头**直接取自 302 实际发的那份**
                # （`asset_early.headers` 是唯一真源），只把 Location 换成脱敏形态。
                # ⚠️ 别写成 `{**final_headers, "Location": …}`：final_headers 里那个
                # `Content-Type: application/json` 只是 M18 的占位兜底，**302 根本没发**
                # 它，记进去就是日志与调用方看到的对不上（X-Mock-* 也一样会漏）。
                # Location 原样落库 = CDN 密钥进日志表，所以只这一项换成脱敏值。
                safe_url = redact_url(asset_row.url)
                log_status = 302
                log_body = f"302 → {safe_url}"
                log_headers = {
                    k: (safe_url if k.lower() == "location" else v)
                    for k, v in asset_early.headers.items()
                }
            else:
                # 删掉了一行 `f" {base64.b64encode(data).decode()[:40]}"`。
                # 那行由提交 2951967（项目级假数据语言，与本文件此处无关）误带入，
                # 是一条**调试残留**：它把字节的 base64 前缀拼在日志摘要行末尾，
                # 而摘要行是与前端**逐字契约**（前端 `logBodyKindOf` 的正则带 `$`
                # 锚点，整串匹配）。后果是「查看图片」按钮在日志列表里**整块不出现**
                # —— 不报错、不崩，只是功能静默消失，正是该前端文件自己警告的形态。
                # 保留的摘要三段与前端正则 `^(\S+) · (\d+)B · sha256:([0-9a-f]{0,8})$` 逐字对齐。
                log_body = (
                    f"{asset_headers['Content-Type']} · {len(data)}B · "
                    f"sha256:{hashlib.sha256(data).hexdigest()[:8]}"
                )
                # 记**真正发出去**的头（不是 final_headers 里那个 application/json
                # 占位），否则日志里的 CT 与调用方看到的对不上
                log_headers = _merge_asset_headers(
                    _strip_platform_headers(final_headers),
                    asset_headers,
                )
                log_headers.update({
                    "X-Mock-Api-Id": str(resp_api_id),
                    "X-Mock-Example-Id": str(resp_example_id),
                    "X-Mock-Matched-Rule": resp_matched_rule,
                })
                if upstream_header:
                    log_headers["X-Mock-Upstream"] = upstream_header

        await write_log(
            session,
            project_id=project.id,
            api_id=resp_api_id,
            api_name=result.api.name or result.api.path,
            example_id=resp_example_id,
            example_name=example.name,
            request_method=request.method,
            request_path=redact_path(str(request.url.path)),
            request_headers=headers,
            request_query=query,
            request_body=body_text,
            response_status=log_status,
            response_headers=log_headers,
            response_body=log_body,
            latency_ms=elapsed,
            client_ip=_client_ip(request),
            matched_rule=resp_matched_rule,
            delay_ms=delay_ms,
            steps_detail=steps_detail,
            upstream_refs=upstream_log_refs,
            need_id=False,
        )

        if asset_fmt_active:
            if asset_early is not None:
                return asset_early
            # asset 分支的 upload/url 两个出口都会赋过 asset_bytes（url 型在上面
            # 就 return 了），走到这必是字节形态。
            # **不做「万一为 None 就回落文本路径」的兜底**：那会把 `asset:12` 原文按
            # 静默错内容比空内容更难查。空字节也比它好认（理由同上面的 `data`）。
            # 试一试跳转与排查用（调用方无感知的附加头）
            debug_headers = {
                "X-Mock-Api-Id": str(resp_api_id),
                "X-Mock-Example-Id": str(resp_example_id),
                "X-Mock-Matched-Rule": resp_matched_rule,
            }
            if upstream_header:
                debug_headers["X-Mock-Upstream"] = upstream_header
            return Response(
                # 必须用 write_log 之前捕获的标量：write_log 失败会 rollback 并
                # expire ORM 对象，这里再读 example.status_code 会 MissingGreenlet
                # → 成功响应变 500。
                status_code=resp_status,
                content=asset_bytes or b"",
                # asset_headers 在后：CT 优先级只对这两个新格式反转（见 M18-b）
                # final_headers 先剥掉 `X-Mock-Upstream`：用户可以在项目级响应头里
                # 写同名头伪造"引用了哪条上游快照"，平台头不允许被冒充。
                headers=_merge_asset_headers(
                    _strip_platform_headers(final_headers),
                    debug_headers, asset_headers),
            )

        # 平台诊断头不能被用户同名头冒充（实测：项目级 global_headers 写了
        # `X-Mock-Upstream: api:999#1`，在没有加载任何快照时原样发出去了）。
        resp_headers = {
            **_strip_platform_headers(final_headers),
            # 试一试跳转与排查用（调用方无感知的附加头）
            "X-Mock-Api-Id": str(resp_api_id),
            "X-Mock-Example-Id": str(resp_example_id),
            "X-Mock-Matched-Rule": resp_matched_rule,
        }
        if upstream_header:
            # 0053：本次实际加载到的上游快照（api:12#5,example:9#5）
            resp_headers["X-Mock-Upstream"] = upstream_header

        # ---- 上游响应快照记录（0053）：只记渲染成功的响应 ----------------------
        # 位置在**所有 ORM 属性读取之后、return 之前**：
        # record_snapshot 失败时本函数会 rollback，而 rollback 会 expire 请求 session
        # 里已加载的对象；若之后还读 `example.status_code` / `result.api.id`，就会在
        # greenlet 外触发懒加载 → MissingGreenlet → 成功响应变 500（best-effort 契约
        # 直接失效）。所以先捕获标量、把响应构造完，再记录；记录失败只回滚+warning。
        # 资源响应（asset）在上面的分支已经 return，天然不记录（body 只是 asset:<id>）。
        # project.id / api_id / example_id / status 都已在 write_log 之前捕获
        # （rollback 之后任何 ORM 属性访问都会触发懒加载 → MissingGreenlet）。
        snapshot_api_id = resp_api_id
        snapshot_example_id = resp_example_id
        snapshot_status = resp_status
        if error_payload is None and fmt != "asset" and snapshot_recording_enabled():
            try:
                await record_snapshot(
                    session,
                    project_id=snapshot_project_id,
                    session_key=session_key,
                    api_id=snapshot_api_id,
                    example_id=snapshot_example_id,
                    status_code=snapshot_status,
                    body_text=body_out,
                    return_snapshot=False,
                )
            except Exception as e:  # noqa: BLE001 —— 记录失败不能打断响应
                # 此后再无 ORM 属性读取，rollback 是安全的（不会触发懒加载）
                try:
                    await session.rollback()
                except Exception:  # noqa: BLE001
                    pass
                logger.warning(
                    "上游快照写入失败（best-effort，不影响响应）：project=%s api=%s "
                    "example=%s %s: %.300s",
                    snapshot_project_id, snapshot_api_id, snapshot_example_id,
                    type(e).__name__, log_safe(e, 300),
                )

        return Response(
            status_code=snapshot_status,
            content=body_out,
            headers=resp_headers,
        )
    finally:
        if inflight_acquired:
            release_mock_inflight(project_code)


def _merge_asset_headers(*layers: dict[str, str]) -> dict[str, str]:
    """按层覆盖响应头，**键的大小写不敏感**（后面的层赢）。

    为什么不能直接 `{**final_headers, **asset_headers}`：字典按 key 精确匹配，
    用户写小写 `content-type`（本仓明确支持大小写不敏感的显式 CT，见
    tests/test_mock_response_format.py::test_response_format_header_key_case_insensitive）时，
    `content-type` 与 `Content-Type` 会**同时**留在响应里 → 两个 Content-Type 头，
    浏览器/代理取哪个是未定义行为，nosniff 下取错就是坏图。实测过这条形态：
    修复前响应头是 `[('content-type','text/plain'), ('Content-Type','image/png')]`。

    只对**后层自己带来的键**去重：用户设的别的头（X-* 等）一律保留。
    `Content-Disposition` 也不例外 —— 非位图资源一定会带它（承重安全分支），
    于是用户填的 inline 会被强制 attachment 覆盖，这正是要的行为。
    """
    out: dict[str, str] = {}
    for layer in layers:
        incoming = {k.lower() for k in layer}
        for old in [k for k in out if k.lower() in incoming]:
            del out[old]
        out.update(layer)
    return out


#: 平台自己掌控的诊断头：用户可在项目级响应头里写同名（含小写）头伪造，
#: 响应与日志都必须先统一剥离，再由平台按实际值加回。
_PLATFORM_HEADERS = frozenset({
    "x-mock-api-id", "x-mock-example-id",
    "x-mock-matched-rule", "x-mock-upstream",
})


def _strip_platform_headers(headers: dict[str, str]) -> dict[str, str]:
    """去掉所有平台诊断头（大小写不敏感）的副本。"""
    return {
        k: v for k, v in (headers or {}).items()
        if k.lower() not in _PLATFORM_HEADERS
    }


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
