"""Deterministic server-side parameter prefill for ``api.try_send`` steps.

当规划器为 ``api.try_send`` 仅输出 ``{"api_id": N}``（或省略部分请求字段）时，
由服务端根据目标接口定义与主响应模板的匹配条件 / 请求变量引用自动补全
``method``、``path``、``headers``、``query``、``body``：
- 审批卡立即展示完整可执行参数（下拉框正确回显请求方式、无需用户手填）；
- 命中含 ``match_headers`` / ``match_query`` / ``match_body`` 的模板而不至于 406；
- 绝不覆盖模型或用户已显式提供的非空字段；
- 权限校验与执行器同源（刷新 Project/User 实查 ``can_write_project``），
  越权或不存在的 ``api_id`` 原样跳过、不泄露任何目标信息。
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import can_write_project
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan

_WRITE_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_PATH_PARAM_RE = re.compile(r"\{([^{}/]+)\}")
_REQ_HEADER_BRACKET_RE = re.compile(r"\$\{\s*request\.headers\[['\"]([^'\"]+)['\"]\]")
_REQ_HEADER_DOT_RE = re.compile(r"\$\{\s*request\.headers\.([A-Za-z0-9_]+)")
_REQ_QUERY_BRACKET_RE = re.compile(r"\$\{\s*request\.query\[['\"]([^'\"]+)['\"]\]")
_REQ_QUERY_DOT_RE = re.compile(r"\$\{\s*request\.query\.([A-Za-z0-9_]+)")
_REQ_BODY_DOT_RE = re.compile(r"\$\{\s*request\.body\.([A-Za-z0-9_]+)")
_UNSAFE_HDR_NAME_CHARS = ("\x00", "\r", "\n", ":")
_UNSAFE_HDR_VAL_CHARS = ("\x00", "\r", "\n")
_MAX_KV = 20


def _sample_from_rule(rule: Any) -> str | None:
    """从单个匹配条件规则抽出一个满足该条件的示例字符串值。

    与 ``mock_router.py`` 实际算子对齐：跳过禁用规则（``enabled=False``）以及
    否定类算子（``absent`` / ``notExists`` / ``isEmpty`` / ``notEqual`` /
    ``notEqualTo`` / ``notContains``），避免反向构造必败 406 请求（F2）。
    """
    if isinstance(rule, str):
        return rule
    if isinstance(rule, (int, float)) and not isinstance(rule, bool):
        return str(rule)
    if isinstance(rule, bool):
        return "true" if rule else "false"
    if not isinstance(rule, dict):
        return None
    if rule.get("enabled") is False:
        return None
    op = str(rule.get("operator") or "equalTo").strip()
    if op in (
        "absent", "notExists", "isEmpty",
        "notEqual", "notEqualTo", "notContains",
    ):
        return None
    val = rule.get("value")
    if op in ("exists", "present"):
        return "sample"
    if op in ("matches", "regex"):
        if isinstance(val, str) and val and re.fullmatch(r"[A-Za-z0-9._-]+", val):
            return val
        return "sample"
    if val is None:
        return "sample"
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def _safe_header_pair(key: str, val: str) -> tuple[str, str] | None:
    k = key.strip()
    v = val.strip()
    if (
        not k
        or k == "$ref"
        or len(k) > 100
        or any(c in k for c in _UNSAFE_HDR_NAME_CHARS)
    ):
        return None
    if len(v) > 2000 or any(c in v for c in _UNSAFE_HDR_VAL_CHARS):
        return None
    return k, v


def _safe_query_key(key: str) -> str | None:
    k = key.strip()
    if not k or k == "$ref" or len(k) > 100:
        return None
    return k


def _set_nested(target: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = [p for p in dotted_key.split(".") if p]
    if not parts or len(parts) > 6:
        return
    cur: dict[str, Any] = target
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur.setdefault(parts[-1], value)


def extract_example_sample_inputs(
    api_method: str | None,
    api_path: str | None,
    example: ApiExample | None,
) -> dict[str, Any]:
    """根据接口与主示例推导 ``api.try_send`` 的可执行默认参数。"""
    method = (api_method or "GET").strip().upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
        method = "GET"

    path_rules = (
        example.match_path_params
        if example is not None and isinstance(example.match_path_params, dict)
        else {}
    )

    def _replace_param(match: re.Match[str]) -> str:
        pname = match.group(1)
        sample = _sample_from_rule(path_rules.get(pname)) if pname in path_rules else None
        if sample and not any(c in sample for c in ("/", "?", "#", "\r", "\n", "\x00")) and sample != "..":
            return sample[:40]
        return "1"

    raw_path = _PATH_PARAM_RE.sub(_replace_param, (api_path or "/").strip() or "/")
    raw_path = raw_path.split("?", 1)[0].split("#", 1)[0]
    concrete_path = raw_path if raw_path.startswith("/") else "/" + raw_path
    if (
        len(concrete_path) > 255
        or ".." in concrete_path.split("/")
        or any(c in concrete_path for c in ("\x00", "\r", "\n", "?", "#"))
    ):
        concrete_path = "/"

    headers: dict[str, str] = {}
    query: dict[str, str] = {}
    body_obj: dict[str, Any] = {}

    if example is not None:
        if isinstance(example.match_headers, dict):
            for k, rule in example.match_headers.items():
                if len(headers) >= _MAX_KV:
                    break
                if not isinstance(k, str):
                    continue
                sample = _sample_from_rule(rule)
                if sample is None:
                    continue
                pair = _safe_header_pair(k, sample)
                if pair is not None:
                    headers[pair[0]] = pair[1]

        if isinstance(example.match_query, dict):
            for k, rule in example.match_query.items():
                if len(query) >= _MAX_KV:
                    break
                if not isinstance(k, str):
                    continue
                sample = _sample_from_rule(rule)
                if sample is None:
                    continue
                k_clean = _safe_query_key(k)
                if k_clean and len(sample) <= 2000:
                    query[k_clean] = sample

        if isinstance(example.match_body, dict):
            body_count = 0
            for k, rule in example.match_body.items():
                if body_count >= _MAX_KV:
                    break
                if not isinstance(k, str) or not k.strip():
                    continue
                sample = _sample_from_rule(rule)
                if sample is not None and len(sample) <= 2000:
                    _set_nested(body_obj, k.strip(), sample)
                    body_count += 1

        resp_body = example.response_body if isinstance(example.response_body, str) else ""
        if resp_body:
            existing_hdr_lower = {hk.lower() for hk in headers}
            for rx in (_REQ_HEADER_BRACKET_RE, _REQ_HEADER_DOT_RE):
                for name in rx.findall(resp_body):
                    if len(headers) >= _MAX_KV:
                        break
                    if name.strip().lower() in existing_hdr_lower:
                        continue
                    pair = _safe_header_pair(name, "sample")
                    if pair is not None:
                        headers[pair[0]] = pair[1]
                        existing_hdr_lower.add(pair[0].lower())
            for rx in (_REQ_QUERY_BRACKET_RE, _REQ_QUERY_DOT_RE):
                for name in rx.findall(resp_body):
                    if len(query) >= _MAX_KV:
                        break
                    qkey = _safe_query_key(name)
                    if qkey and qkey not in query:
                        query[qkey] = "1"
            for name in _REQ_BODY_DOT_RE.findall(resp_body):
                if len(body_obj) >= _MAX_KV:
                    break
                body_obj.setdefault(name, "sample")

    body_text: str | None = None
    if body_obj:
        candidate_body = json.dumps(body_obj, ensure_ascii=False)
        if len(candidate_body) <= 65536:
            body_text = candidate_body
        elif method in _WRITE_BODY_METHODS:
            body_text = json.dumps({"sample": True}, ensure_ascii=False)
    elif method in _WRITE_BODY_METHODS:
        body_text = json.dumps({"sample": True}, ensure_ascii=False)

    if body_text is not None and not any(hk.lower() == "content-type" for hk in headers):
        if len(headers) < _MAX_KV:
            headers["Content-Type"] = "application/json"

    result: dict[str, Any] = {"method": method, "path": concrete_path}
    if headers:
        result["headers"] = headers
    if query:
        result["query"] = query
    if body_text is not None:
        result["body"] = body_text
    return result


async def materialize_try_send_defaults(
    session: AsyncSession,
    plan: TaskPlan,
    user: User,
    *,
    skip_step_ids: set[str] | frozenset[str] | None = None,
) -> TaskPlan:
    """为计划中所有 ``api.try_send`` 步骤补全缺省请求参数，不覆盖显式值。"""
    if not any(step.tool == "api.try_send" for step in plan.steps):
        return plan

    fresh_user = await session.get(User, user.id, populate_existing=True)
    if fresh_user is None:
        return plan

    payload = plan.model_dump(mode="python", by_alias=True)
    changed = False
    writable_projects: dict[int, bool] = {}

    for step in payload.get("steps") or []:
        if not isinstance(step, dict) or step.get("tool") != "api.try_send":
            continue
        if skip_step_ids and step.get("step_id") in skip_step_ids:
            continue
        step_input = step.get("input")
        if not isinstance(step_input, dict):
            continue
        api_id = step_input.get("api_id")
        if type(api_id) is not int or api_id <= 0:
            continue
        api_row = await session.get(Api, api_id)
        if api_row is None:
            continue
        pid = int(api_row.project_id)
        if pid not in writable_projects:
            proj = await session.get(Project, pid, populate_existing=True)
            writable_projects[pid] = bool(
                proj is not None and await can_write_project(session, proj, fresh_user)
            )
        if not writable_projects[pid]:
            continue

        example = (await session.execute(
            select(ApiExample)
            .where(ApiExample.api_id == api_row.id)
            .order_by(ApiExample.is_default.desc(), ApiExample.id.asc())
            .limit(1)
        )).scalars().first()
        defaults = extract_example_sample_inputs(api_row.method, api_row.path, example)
        from pydantic import ValidationError
        from app.services.ai_assistant.v2.tools import ApiTrySendInput

        updated = dict(step_input)
        step_changed = False
        for key in ("method", "path", "headers", "query", "body"):
            if key not in defaults:
                continue
            cur_val = updated.get(key)
            if cur_val is None or cur_val == "" or cur_val == {}:
                updated[key] = defaults[key]
                step_changed = True
        if step_changed:
            # 单步先过 ApiTrySendInput 严格校验：任一步异常时只跳过该步，绝不牵连其它步骤或 500 逃逸（F1/F3）。
            try:
                ApiTrySendInput.model_validate(updated)
            except (ValidationError, ValueError, TypeError):
                continue
            step["input"] = updated
            changed = True

    if not changed:
        return plan
    try:
        return TaskPlan.model_validate(payload)
    except Exception:  # noqa: BLE001 — fail-safe 回退原计划，不向客户端 500 逃逸（F1）
        return plan
