"""上下文条目 → 有界知识 bundle。

托盘条目（kind=api）进提示词前必须查库充实成「接口卡」：
name/method/path/description、≤3 示例、前后置步骤摘要、变量（无值）。
三条硬约束：
**可见性**：api 按 ``id + project_id`` 联查，project_id 又必须先经
  ``resolve_visible_project`` 收敛；查不到一律标 ``missing``，不区分
  「不存在」与「无权看」（与 query.resolve_visible_project 同口径，
  防探测），绝不 500。
**无值**：变量只给 name+scope；响应体截 8k 并标 ``truncated``。
  真实值/完整模板都不该被随手带出。
**有界**：全 bundle 总预算 24000 字符（_BUDGET_CHARS），超限截断并
  ``bundle_truncated: true``——prompt 尺寸必须可预测，不随用户选择爆炸。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.context_budget import (
    effective_context_window,
    effective_focus_body_token_budget,
    estimate_tokens,
)
from app.services.ai_assistant.prompt import _truncate
from app.services.ai_assistant.query import (
    visible_project_clause as _visible_project_clause,
)
from app.services.ai_assistant.write_actions import target_version_token

_BUDGET_CHARS = 24_000
_EXAMPLE_BODY_LIMIT = 8_192
_MAX_EXAMPLES = 3

_RETURN_SHAPE: dict[str, Any] = {"items": [], "selection": None, "bundle_truncated": False}


def _examples_payload(
    rows: list[ApiExample],
    *,
    body_char_limit: int | None = _EXAMPLE_BODY_LIMIT,
    token_budget: int | None = None,
    context_window_tokens: int | None = None,
    overflow_out: dict[str, Any] | None = None,
    api_id: int | None = None,
) -> list[dict[str, Any]]:
    """≤3 示例：默认优先；传入 token_budget 时按上下文窗口判超，绝不半截截断正文。"""
    default_rows = [r for r in rows if r.is_default]
    rest = [r for r in rows if not r.is_default]
    ordered = default_rows + rest
    payload: list[dict[str, Any]] = []
    for row in ordered[:_MAX_EXAMPLES]:
        body = row.response_body or ""
        entry: dict[str, Any] = {
            "id": row.id,
            "name": row.name,
            "is_default": bool(row.is_default),
            "status_code": row.status_code,
            # 服务端当前读的版本事实；update 工具据此做丢失更新守卫。
            "version": target_version_token(row),
        }
        if token_budget is not None:
            body_tokens = estimate_tokens(body)
            entry["response_body_tokens"] = body_tokens
            if body_tokens <= token_budget:
                entry["response_body"] = body
                entry["truncated"] = False
            else:
                entry["truncated"] = True
                entry["exceeds_context_window"] = True
                if overflow_out is not None and not overflow_out:
                    overflow_out.update({
                        "estimated_tokens": body_tokens,
                        "context_window": context_window_tokens,
                        "api_id": api_id,
                        "example_id": row.id,
                        "example_name": row.name,
                    })
        else:
            limit = body_char_limit if body_char_limit is not None else _EXAMPLE_BODY_LIMIT
            entry["response_body"] = _truncate(body, limit)
            entry["truncated"] = len(body) > limit
        payload.append(entry)
    return payload


def _steps_payload(steps: Any, op_map: dict[int, BankOperation]) -> list[dict[str, Any]]:
    """前后置步骤摘要：id/name/type/version 四键；op_id 查不到的条目静默跳过。"""
    if not isinstance(steps, list):
        return []
    out: list[dict[str, Any]] = []
    for item in steps:
        if not isinstance(item, dict):
            continue
        op_id = item.get("op_id")
        if not isinstance(op_id, int):
            continue
        op = op_map.get(op_id)
        if op is None:
            continue
        out.append({
            "id": op.id, "name": op.name, "type": op.op_type,
            # bank_operation.update 的 expected_version 来源。
            "version": target_version_token(op),
        })
    return out


_MAX_ID = 2_147_483_647
# page_scope 只用于提示词展示：超出部分仍进守卫白名单，但不进提示词。
_MAX_PAGE_SCOPE_REFS = 50


def _int_or_none(value: Any) -> int | None:
    """正整数 id；bool 不是 id，坏类型一律丢弃（客户端载荷不可信）。"""
    return value if type(value) is int and 0 < value <= _MAX_ID else None


def _refs_from_rows(rows: Any) -> tuple[set[int], set[int]]:
    """把 upstream_refs JSON 列收敛成 (api ids, example ids)。

    列值由保存时扫描写入，形状是 ``[{"kind": "api"|"example", "id": N}]``；
    脏值静默跳过（读路径不能因历史数据 500）。
    """
    api_ids: set[int] = set()
    example_ids: set[int] = set()
    for refs in rows:
        if not isinstance(refs, list):
            continue
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            ref_id = _int_or_none(ref.get("id"))
            if ref_id is None:
                continue
            if ref.get("kind") == "api":
                api_ids.add(ref_id)
            elif ref.get("kind") == "example":
                example_ids.add(ref_id)
    return api_ids, example_ids


async def resolve_page_context_scope(
    session: AsyncSession,
    user: User,
    project_id: int | None,
    page_state: dict[str, Any] | None,
) -> tuple[set[int], dict[int, int], dict[str, Any]]:
    """把当前页面的 api/example 及其直接上游并入目标守卫白名单。

    ``page_state`` 是请求级客户端输入（不落库），因此这里返回的每个 id 都
    必须重新查库、按 ``project_id`` 与同一可见性谓词复核：伪造 id 与跨项目
    id 一律丢弃——守卫边界仍是服务端可见性，不是客户端自报。

    ``scope`` 只含 id/方法/路径/名称，供规划器在提示词里看到「当前页 +
    直接上游」的可引用目标；不包含模板正文、连接串或变量值。

    白名单覆盖：
    - 当前页面的 api；
    - 当前页面的 example（经 ``example_to_api`` 解析回 api）；
    - 当前模板（页面未指定示例时退回该 api 的全部模板）与前后置步骤
      ``upstream_refs`` 指向的同项目可见 api/example（“上下游上下文”里
      本接口真实引用得到的那一侧）。

    ``project_id`` 缺失时回退到 ``page_state.project_id``：全局会话/历史
    任务没有 context.project_id，但页面自带项目；它同样只是作用域键，
    可见性仍由 ``_visible_project_clause`` 复核。
    """
    if not isinstance(page_state, dict):
        return set(), {}, {}
    if project_id is None:
        project_id = _int_or_none(page_state.get("project_id"))
    if project_id is None:
        return set(), {}, {}
    page_api_id = _int_or_none(page_state.get("api_id"))
    if page_api_id is None:
        return set(), {}, {}

    api_row = (await session.execute(
        select(
            Api.id, Api.method, Api.path, Api.name, Api.updated_at,
            Api.pre_steps, Api.post_steps,
        )
        .join(Project, Api.project_id == Project.id)
        .where(
            Api.id == page_api_id,
            Api.project_id == project_id,
            _visible_project_clause(user),
        )
    )).one_or_none()
    if api_row is None:
        return set(), {}, {}

    allowed: set[int] = {page_api_id}
    example_to_api: dict[int, int] = {}
    scope: dict[str, Any] = {
        "api": {
            "id": api_row.id,
            "method": api_row.method,
            "path": api_row.path,
            "name": api_row.name,
            # 服务端当前读；api.update / api_steps.update 的版本来源。
            "version": target_version_token(api_row),
        },
        "example": None,
        "upstream_apis": [],
        "upstream_examples": [],
    }

    page_example = None
    page_example_id = _int_or_none(page_state.get("example_id"))
    if page_example_id is not None:
        page_example = (await session.execute(
            select(
                ApiExample.id, ApiExample.name, ApiExample.latest_version_no,
            ).where(
                ApiExample.id == page_example_id,
                ApiExample.api_id == page_api_id,
            )
        )).one_or_none()
        if page_example is not None:
            example_to_api[page_example.id] = page_api_id
            scope["example"] = {
                "id": page_example.id, "name": page_example.name,
                "version": target_version_token(page_example),
            }

    # 上游引用：当前模板 + 模板/接口级前后置步骤的数据银行操作。页面点名
    # 了模板但 id 不属于本接口时，不退回「扫全部模板」——那会把页面外的
    # 兄弟模板上游也放进来；没有 example_id（接口级页面）才扫全部模板。
    ref_api_ids: set[int] = set()
    ref_example_ids: set[int] = set()
    # 只取引用列：接口级页面（example_id=None）会命中该接口全部模板，不能
    # 顺手把 response_body/response_headers（单条上限 1MB/256KB）整批物化。
    example_stmt = select(
        ApiExample.id, ApiExample.upstream_refs, ApiExample.pre_steps,
    ).where(ApiExample.api_id == page_api_id)
    if page_example_id is not None:
        if page_example is None:
            example_stmt = example_stmt.where(ApiExample.id.is_(None))
        else:
            example_stmt = example_stmt.where(ApiExample.id == page_example.id)
    example_rows = (await session.execute(example_stmt)).all()
    legacy_page_example_id: int | None = None
    for example_id, refs, _pre_steps in example_rows:
        if refs is None:
            # 0054 之前的存量行：只对「页面点名的当前模板」回退扫正文，
            # 接口级页面不批量扫所有模板。
            if page_example is not None and example_id == page_example.id:
                legacy_page_example_id = example_id
            continue
        extra_api, extra_example = _refs_from_rows([refs])
        ref_api_ids |= extra_api
        ref_example_ids |= extra_example

    if legacy_page_example_id is not None:
        from app.services.upstream_snapshots import refs_for_save_template

        body_row = (await session.execute(
            select(ApiExample.response_body, ApiExample.response_headers)
            .where(ApiExample.id == legacy_page_example_id)
        )).one_or_none()
        found: set[tuple[str, int]] = set()
        if body_row is not None:
            try:
                report: list[bool] = []
                found = await asyncio.to_thread(
                    refs_for_save_template,
                    body_row[0], body_row[1], report=report,
                )
                if report:
                    # 截断结果不完整，不能当作可信上游
                    found = set()
            except Exception:  # noqa: BLE001 - 辅助能力不能把规划打成 500
                found = set()
        for kind, raw_id in found:
            ref_id = _int_or_none(raw_id)
            if ref_id is None:
                continue
            if kind == "api":
                ref_api_ids.add(ref_id)
            elif kind == "example":
                ref_example_ids.add(ref_id)

    from app.services.upstream_snapshots import collect_step_refs

    step_cfgs = [pre_steps for _, _, pre_steps in example_rows]
    step_cfgs.extend([api_row.pre_steps, api_row.post_steps])
    for kind, ref_id in await collect_step_refs(session, project_id, step_cfgs):
        if kind == "api":
            ref_api_ids.add(ref_id)
        elif kind == "example":
            ref_example_ids.add(ref_id)

    if ref_api_ids:
        rows = (await session.execute(
            select(Api.id, Api.method, Api.path, Api.name, Api.updated_at)
            .join(Project, Api.project_id == Project.id)
            .where(
                Api.id.in_(ref_api_ids),
                Api.project_id == project_id,
                _visible_project_clause(user),
            )
            .order_by(Api.id)
        )).all()
        allowed |= {row[0] for row in rows}
        scope["upstream_apis"] = [
            {
                "id": row[0], "method": row[1], "path": row[2], "name": row[3],
                "version": target_version_token(row),
            }
            for row in rows[:_MAX_PAGE_SCOPE_REFS]
        ]
        if len(rows) > _MAX_PAGE_SCOPE_REFS:
            scope["truncated"] = True

    if ref_example_ids:
        rows = (await session.execute(
            select(
                ApiExample.id, ApiExample.api_id, ApiExample.name,
                ApiExample.latest_version_no,
            )
            .join(Api, ApiExample.api_id == Api.id)
            .join(Project, Api.project_id == Project.id)
            .where(
                ApiExample.id.in_(ref_example_ids),
                Api.project_id == project_id,
                _visible_project_clause(user),
            )
            .order_by(ApiExample.id)
        )).all()
        for row in rows:
            example_id, api_id, name = row[0], row[1], row[2]
            example_to_api[example_id] = api_id
            allowed.add(api_id)
            if len(scope["upstream_examples"]) < _MAX_PAGE_SCOPE_REFS:
                scope["upstream_examples"].append({
                    "id": example_id, "api_id": api_id, "name": name,
                    "version": target_version_token(row),
                })
        if len(rows) > _MAX_PAGE_SCOPE_REFS:
            scope["truncated"] = True

    return allowed, example_to_api, scope


async def build_context_bundle(
    session: AsyncSession,
    user: User,
    project_id: int | None,
    safe: dict[str, Any],
    *,
    context_window: int | None = None,
) -> dict[str, Any]:
    """把白名单后的 safe context 充实成有界 bundle。

    返回 ``{"items": [...], "selection": {...} | None, "bundle_truncated": bool}``。
    预算策略：逐条累加序列化尺寸，超出预算后停止充实（后续条目标
    ``missing`` 语义不同——用 ``omitted`` 明示「被预算截掉」，防误报接口失效）。
    """
    result: dict[str, Any] = {"items": [], "selection": None, "bundle_truncated": False}
    raw_items = safe.get("items") or []

    # 预取本项目全部数据银行操作（步骤摘要要用；条目少，成本可忽略）
    op_map: dict[int, BankOperation] = {}
    if raw_items:
        op_rows = (await session.execute(
            select(BankOperation).where(BankOperation.project_id == project_id)
        )).scalars().all()
        op_map = {row.id: row for row in op_rows}

    api_ids = [item["id"] for item in raw_items if item.get("kind") == "api"]
    api_rows: dict[int, Api] = {}
    if api_ids:
        rows = (await session.execute(
            select(Api)
            .join(Project, Api.project_id == Project.id)
            .where(
                Api.id.in_(api_ids),
                Api.project_id == project_id,
                _visible_project_clause(user),
            )
        )).scalars().all()
        api_rows = {row.id: row for row in rows}

    bundle_budget_chars = _BUDGET_CHARS
    token_budget: int | None = None
    cw_tokens: int | None = None
    overflow_info: dict[str, Any] = {}
    if context_window is not None:
        cw_tokens = effective_context_window(context_window)
        token_budget = effective_focus_body_token_budget(cw_tokens)
        bundle_budget_chars = min(2_000_000, max(8_192, token_budget * 4))

    used = 0
    for item in raw_items:
        entry: dict[str, Any] = {"client_id": item["client_id"], "kind": item["kind"]}
        if item.get("key") is not None:
            entry["key"] = item["key"]
        if item.get("kind") == "api":
            api = api_rows.get(item["id"])
            if api is None:
                # 不存在 / 跨项目 / 项目不可见，三种失败同形态（防探测）。
                entry["missing"] = True
            else:
                examples = (await session.execute(
                    select(ApiExample).where(ApiExample.api_id == api.id)
                    .order_by(ApiExample.id)
                )).scalars().all()
                var_rows = (await session.execute(
                    select(
                        BankVariable.name, BankVariable.scope,
                        BankVariable.updated_at,
                    )
                    .where(
                        BankVariable.project_id == project_id,
                        BankVariable.api_id == api.id,
                    )
                    .order_by(BankVariable.id)
                    .limit(50)
                )).all()
                bundle = {
                    "name": api.name or api.path,
                    "method": api.method,
                    "path": api.path,
                    "description": api.description or "",
                    # api.update 的版本来源（托盘条目直接编辑该接口时）。
                    "version": target_version_token(api),
                    "examples": _examples_payload(
                        list(examples),
                        token_budget=token_budget,
                        context_window_tokens=cw_tokens,
                        overflow_out=overflow_info,
                        api_id=api.id,
                    ),
                    "pre_steps": _steps_payload(api.pre_steps, op_map),
                    "post_steps": _steps_payload(api.post_steps, op_map),
                    "variables": [
                        {
                            "name": r.name, "scope": r.scope,
                            "version": target_version_token(r),
                        }
                        for r in var_rows
                    ],
                }
                entry["bundle"] = bundle
        result["items"].append(entry)
        used += len(json.dumps(entry, ensure_ascii=False))
        if used > bundle_budget_chars:
            # 剩余条目不再充实：标 omitted（区别于 missing）+ 置位截断标记
            result["bundle_truncated"] = True
            for rest in raw_items[len(result["items"]):]:
                rest_entry: dict[str, Any] = {
                    "client_id": rest["client_id"], "kind": rest["kind"],
                    "omitted": True,
                }
                if rest.get("key") is not None:
                    rest_entry["key"] = rest["key"]
                result["items"].append(rest_entry)
            break

    selection = safe.get("selection")
    if isinstance(selection, dict):
        owner_item = next(
            (i for i in result["items"]
             if i.get("client_id") == selection.get("client_id")),
            None,
        )
        if owner_item is not None and owner_item.get("kind") == "api" and not owner_item.get("missing"):
            api_id = next(
                (raw["id"] for raw in raw_items
                 if raw.get("client_id") == selection.get("client_id")),
                None,
            )
            example_id = selection.get("example_id")
            if example_id is not None:
                belongs = await session.execute(
                    select(ApiExample.id).where(
                        ApiExample.id == example_id,
                        ApiExample.api_id == api_id,
                    )
                )
                if belongs.scalar_one_or_none() is None:
                    owner_item = None
            if owner_item is not None:
                result["selection"] = dict(selection)
    if overflow_info:
        result["context_window_overflow"] = overflow_info
    return result
