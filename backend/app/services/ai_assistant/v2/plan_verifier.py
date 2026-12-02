"""Deterministic plan verification before surfacing a V2 task card.

Runs zero-I/O, deterministic checks on top of ``registry.review(plan)``:
1. JSON response templates must parse as valid JSON text before rendering
   For ``api_example.update`` when ``response_format`` is omitted, only static
   template expression verification runs (so HTML/XML/text patches are not
   mis-parsed as JSON).
2. Mock template expressions (``${...}``) are statically verified through the
   real Jinja sandbox & allowlisted function/variable table via
   ``template_self_check`` / ``_deferred_static_error`` (0 external HTTP calls).
3. Data-bank SQL operations reuse the platform single-source-of-truth SQL gate
   (``assert_refs_placement`` + ``mask_refs`` + ``validate_readonly_sql`` /
   ``validate_write_sql``) so there is zero drift with ``validate_operation_payload``.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.errors import AppError
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolValidationIssue
from app.services.ai_assistant.v2.tools import (
    RENDER_FAILED,
    _deferred_static_error,
    template_self_check,
)
from app.services.sql_vars import assert_refs_placement, mask_refs
from app.services.step_runner import validate_readonly_sql, validate_write_sql

# 仅在静态表达式检查时把受限上游步骤输出占位符替换成合法整数索引，
# 避免 Jinja 语法检查把 ``__step_output__:<step_id>:/id`` 里的冒号误判为语法错。
_UPSTREAM_STEP_OUTPUT_RE = re.compile(
    r"upstream\.api\[__step_output__:[a-z][a-z0-9_-]{0,47}:/[A-Za-z0-9_/-]{1,80}\]"
)


def _normalize_mode(raw_format: Any, *, default: str = "json") -> str:
    if isinstance(raw_format, str):
        fmt = raw_format.strip().lower()
        if fmt in {"json", "text", "xml", "html", "raw", "asset"}:
            return fmt
    return default


def _verify_response_body(
    *,
    step_id: str,
    body: str,
    response_format: Any,
    locale: str,
    default_format: str = "json",
) -> list[ToolValidationIssue]:
    issues: list[ToolValidationIssue] = []
    mode = _normalize_mode(response_format, default=default_format)
    if mode == "asset":
        return issues
    english = locale.lower().startswith("en")

    if mode == "json":
        try:
            json.loads(body)
        except json.JSONDecodeError as exc:
            msg = (
                f"Response template is not valid JSON before rendering "
                f"(line {exc.lineno}, col {exc.colno}: {exc.msg}). "
                f"Keep every ${{...}} inside a JSON string and escape quotes/newlines properly."
                if english
                else f"响应模板在渲染前不是合法 JSON（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）；"
                     "请确保所有 ${...} 放在 JSON 字符串内，并正确转义引号与换行。"
            )
            issues.append(ToolValidationIssue(
                step_id=step_id,
                code="template_invalid_json",
                path=("response_body",),
                message=msg,
                detail=f"JSONDecodeError at L{exc.lineno}:C{exc.colno}: {exc.msg}",
            ))
            # JSON 结构本身已经坏了，修完 JSON 再做模板表达式静态校验。
            return issues

    check_body = _UPSTREAM_STEP_OUTPUT_RE.sub("upstream.api[1]", body)
    self_check = template_self_check(check_body, mode=mode)
    if self_check.render_state == RENDER_FAILED:
        issues.append(ToolValidationIssue(
            step_id=step_id,
            code="template_invalid",
            path=("response_body",),
            message=self_check.error or (
                "Response template expression check failed."
                if english else "响应模板表达式校验未通过。"
            ),
            detail=self_check.error or "template_self_check failed",
        ))
        return issues

    # 无 http_* 副作用时 template_self_check 返回 render_state=None；
    # 在计划编译期用同一套沙箱静态解析器拦截未知函数/未闭合并行表达式语法错。
    if self_check.render_state is None:
        static_err = _deferred_static_error(check_body, mode)
        if static_err:
            issues.append(ToolValidationIssue(
                step_id=step_id,
                code="template_invalid",
                path=("response_body",),
                message=static_err,
                detail=static_err,
            ))
    return issues


def _verify_bank_sql(
    *, step_id: str, sql_text: str, is_write: bool, locale: str,
) -> list[ToolValidationIssue]:
    """Verify bank operation SQL using the exact same gate as validate_operation_payload."""
    english = locale.lower().startswith("en")
    try:
        assert_refs_placement(sql_text)
        masked = mask_refs(sql_text)
        if is_write:
            validate_write_sql(masked)
        else:
            validate_readonly_sql(masked)
    except AppError as exc:
        msg = (
            (exc.message_en or exc.message)
            if english
            else exc.message
        )
        return [ToolValidationIssue(
            step_id=step_id,
            code="sql_invalid",
            path=("sql_text",),
            message=msg,
            detail=exc.message,
        )]
    except ValueError as exc:
        return [ToolValidationIssue(
            step_id=step_id,
            code="sql_invalid",
            path=("sql_text",),
            message=str(exc) or (
                "SQL validation failed." if english else "SQL 语句校验未通过。"
            ),
            detail=str(exc),
        )]
    return []


def verify_compiled_plan(
    plan: TaskPlan, *, locale: str = "zh-CN",
) -> list[ToolValidationIssue]:
    """Run deterministic contract/template/SQL checks on a parsed TaskPlan."""
    issues: list[ToolValidationIssue] = []
    for step in plan.steps:
        step_input = step.input if isinstance(step.input, dict) else {}
        if step.tool in {"api_example.create", "api_example.update"}:
            body = step_input.get("response_body")
            if isinstance(body, str) and body.strip():
                # api_example.update 省略 response_format 时可能修改的是 HTML/XML/text 模板，
                # 不能默认按 json 强解析；仅在显式指定或 api_example.create 时默认按 json 校验。
                default_fmt = "json" if step.tool == "api_example.create" else "text"
                issues.extend(_verify_response_body(
                    step_id=step.step_id,
                    body=body,
                    response_format=step_input.get("response_format"),
                    locale=locale,
                    default_format=default_fmt,
                ))
        elif step.tool in {"bank_operation.create", "bank_operation.update"}:
            op_type = step_input.get("op_type")
            if op_type is not None and op_type != "db_query":
                continue
            sql_text = step_input.get("sql_text")
            if isinstance(sql_text, str):
                issues.extend(_verify_bank_sql(
                    step_id=step.step_id,
                    sql_text=sql_text,
                    is_write=bool(step_input.get("is_write", False)),
                    locale=locale,
                ))
    return issues
