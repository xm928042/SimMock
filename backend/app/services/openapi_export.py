"""项目 OpenAPI 3.1 导出（WP4）。

把平台私有的「项目 → 目录 → API → Stub」映射成标准 OpenAPI，供消费方生成
客户端/契约测试；平台特有的匹配条件、延迟、模板正文放在 `x-mock-*` 扩展里，
不丢信息也不污染标准字段。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project

_FORMAT_CT = {
    "json": "application/json",
    "xml": "application/xml",
    "html": "text/html",
    "text": "text/plain",
}

_PATH_PARAM_RE = re.compile(r"\{([^{}]+)\}")

#: 与 app/template/json_ast.py 的 `_RESERVED_KEYS` 对齐；响应体里出现这些键
#: 说明还是模板，不能当静态 JSON 示例导出。
_TEMPLATE_KEYS = {"$set", "$if", "$then", "$else", "$switch", "$raw"}


def _content_type(ex: ApiExample) -> str:
    headers = ex.response_headers if isinstance(ex.response_headers, dict) else {}
    for k, v in headers.items():
        if str(k).lower() == "content-type" and v:
            return str(v)
    if ex.response_format in _FORMAT_CT:
        return _FORMAT_CT[ex.response_format]
    body = (ex.response_body or "").lstrip()
    if body.startswith("{") or body.startswith("["):
        return "application/json"
    return "text/plain"


def _parse_json(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


def _has_template_marker(value: Any) -> bool:
    """JSON 合法不代表静态：`${...}`、`$if` 等指令仍是模板。"""
    if isinstance(value, str):
        return "${" in value
    if isinstance(value, dict):
        return any(
            (isinstance(k, str) and k in _TEMPLATE_KEYS) or _has_template_marker(v)
            for k, v in value.items()
        )
    if isinstance(value, list):
        return any(_has_template_marker(v) for v in value)
    return False


def _example_object(ex: ApiExample) -> dict[str, Any]:
    raw = ex.response_body
    parsed = _parse_json(raw)
    static = parsed is not None and not _has_template_marker(parsed)
    obj: dict[str, Any] = {
        "summary": ex.name,
        "x-mock-example-id": ex.id,
        "x-mock-is-default": bool(ex.is_default),
        "x-mock-status": ex.status_code,
        "x-mock-response-format": ex.response_format,
        "x-mock-match-mode": ex.match_mode or "all",
        "x-mock-match": {
            "headers": ex.match_headers,
            "query": ex.match_query,
            "body": ex.match_body,
            "path_params": ex.match_path_params,
        },
    }
    if static:
        obj["value"] = parsed
    else:
        # 模板不是合法 JSON：不伪造 value，原文放扩展，消费方知道这是模板
        obj["value"] = raw
        obj["x-mock-template"] = True
    if ex.delay_strategy == "random":
        obj["x-mock-delay"] = {"strategy": "random", "min_ms": ex.delay_min, "max_ms": ex.delay_max}
    elif ex.delay_strategy == "fixed":
        obj["x-mock-delay"] = {"strategy": "fixed", "ms": ex.response_delay}
    elif ex.response_delay:
        obj["x-mock-delay"] = {"strategy": "fixed", "ms": ex.response_delay}
    if isinstance(ex.response_headers, dict) and ex.response_headers:
        obj["x-mock-headers"] = ex.response_headers
    if getattr(ex, "scenario", None):
        obj["x-mock-scenario"] = ex.scenario
    if getattr(ex, "fault_type", "none") not in (None, "none"):
        obj["x-mock-fault"] = {
            "type": ex.fault_type,
            "config": ex.fault_config or {},
        }
    if getattr(ex, "state_ops", None):
        obj["x-mock-state-ops"] = ex.state_ops
    if getattr(ex, "assertions", None):
        obj["x-mock-assertions"] = ex.assertions
    if getattr(ex, "test_request", None):
        obj["x-mock-test-request"] = ex.test_request
    return obj


def _operation(api: Api, examples: list[ApiExample]) -> dict[str, Any]:
    responses: dict[str, Any] = {}
    for ex in examples:
        status = str(int(ex.status_code or 200))
        ct = _content_type(ex)
        media = responses.setdefault(status, {"description": "Mock 响应", "content": {}})
        content = media["content"].setdefault(ct, {"examples": {}})
        content["examples"][f"example_{ex.id}"] = _example_object(ex)

    if not responses:
        responses["default"] = {"description": "未配置响应模板", "x-mock-empty": True}

    params: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in _PATH_PARAM_RE.findall(api.path or ""):
        if name in seen:
            continue
        seen.add(name)
        params.append(
            {
                "name": name,
                "in": "path",
                "required": True,
                "schema": {"type": "string"},
            }
        )

    op: dict[str, Any] = {
        "operationId": f"api_{api.id}",
        "summary": api.name or f"{api.method} {api.path}",
        "tags": [],
        "parameters": params,
        "responses": responses,
        "x-mock-api-id": api.id,
        "x-mock-match-type": api.match_type,
        "x-mock-priority": api.priority,
        "x-mock-sort-order": api.sort_order,
    }
    if api.description:
        op["description"] = api.description
    if api.pre_steps:
        op["x-mock-pre-steps"] = api.pre_steps
    if api.post_steps:
        op["x-mock-post-steps"] = api.post_steps
    return op


def build_openapi(
    project: Project,
    apis: list[Api],
    examples_by_api: dict[int, list[ApiExample]],
) -> dict[str, Any]:
    """构造 OpenAPI 3.1 文档；同一 method+path 的多个 API 保留高优先级者并列出变体。"""
    paths: dict[str, dict[str, Any]] = {}
    variants: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for api in sorted(apis, key=lambda a: (-int(a.priority or 0), int(a.sort_order or 0), a.id)):
        path = api.path or "/"
        if not path.startswith("/"):
            path = "/" + path
        method = (api.method or "GET").lower()
        key = (path, method)
        variants.setdefault(key, []).append(
            {
                "api_id": api.id,
                "name": api.name,
                "priority": api.priority,
                "match_type": api.match_type,
            }
        )
        if method in paths.setdefault(path, {}):
            continue  # 已保留更高优先级的同 method+path
        paths[path][method] = _operation(api, examples_by_api.get(api.id, []))

    for (path, method), items in variants.items():
        if len(items) > 1 and method in paths.get(path, {}):
            paths[path][method]["x-mock-variants"] = items

    version = "1.0.0"
    if project.updated_at is not None:
        try:
            version = project.updated_at.isoformat()
        except Exception:
            pass

    return {
        "openapi": "3.1.0",
        "info": {
            "title": project.name or project.code,
            "version": version,
            "description": project.description or "",
        },
        "servers": [{"url": f"/mock/{project.code}"}],
        "paths": paths,
        "x-mock-project-code": project.code,
        "x-mock-project-id": project.id,
    }
