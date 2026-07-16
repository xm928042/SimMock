"""Mock 路由匹配引擎。

职责：给定 (project_code, method, sub_path, headers, query)，返回最佳匹配的
(Api, ApiExample, path_params)，或 None 表示未命中。

设计与 V1 文档 §3 对齐：

API 匹配：
  - exact：sub_path 严格等于 api.path
  - template：api.path 形如 /orders/{id}，匹配并提取命名参数
  - contains：api.path 作为子串出现在 sub_path 中即命中，不抽取参数
  - regex：用 re.fullmatch 测试，提取命名组

候选排序（决出唯一胜者）：
  1. match_type 优先级：exact > template > contains > regex
  2. priority 大的优先
  3. 同 priority：template 取参数多的；regex 取正则长的（粗略反映"更专一"）
  4. 仍并列：created_at 早的优先

Example 选择：
  1. 遍历 api 下非默认 example，逐个比对 match_headers / match_query
     - headers 比较按 key 大小写不敏感
     - 仅判断 example 声明的字段，未声明字段不参与
  2. 第一个命中的胜出（按 created_at）
  3. 无命中则回退到 is_default=True 的 example
  4. 无 default → 返回 None（外层路由器将 404）

本模块为纯 async 函数，方便单元测试用内存 SQLite。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project

# {param} 占位识别正则
_TEMPLATE_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


@dataclass
class MatchResult:
    """匹配结果。

    example 可为 None：表示已命中接口（API）但该接口下没有可用的响应模板
    （example），外层路由器据此返回与「未命中接口」不同的响应。
    """

    project: Project
    api: Api
    example: ApiExample | None
    path_params: dict[str, str]
    matched_rule: str  # exact / template / regex / contains


def _match_exact(api_path: str, sub_path: str) -> dict[str, str] | None:
    """exact 匹配：完全相等才命中，返回空 dict。"""
    return {} if api_path == sub_path else None


def _template_to_regex(api_path: str) -> tuple[re.Pattern[str], int]:
    """把 /orders/{id}/items/{itemId} 编译成正则，并返回参数数量。

    参数会被注入命名组：(?P<id>[^/]+)。
    """
    pattern_parts: list[str] = []
    pos = 0
    param_count = 0
    for m in _TEMPLATE_PARAM_RE.finditer(api_path):
        # 把 {...} 之前的字面量做 re.escape
        pattern_parts.append(re.escape(api_path[pos : m.start()]))
        # 占位符匹配除 / 外的任意字符（至少 1 个）
        pattern_parts.append(f"(?P<{m.group(1)}>[^/]+)")
        param_count += 1
        pos = m.end()
    pattern_parts.append(re.escape(api_path[pos:]))
    pattern = re.compile("^" + "".join(pattern_parts) + "$")
    return pattern, param_count


def _match_template(api_path: str, sub_path: str) -> dict[str, str] | None:
    """template 匹配，命中返回参数 dict，否则 None。"""
    pattern, _ = _template_to_regex(api_path)
    m = pattern.match(sub_path)
    if m is None:
        return None
    return m.groupdict()


def _match_regex(api_path: str, sub_path: str) -> dict[str, str] | None:
    """regex 匹配；命中后命名组进入 path_params。

    用户写的正则可能编译失败：调用方在 API 创建/更新阶段已校验，这里再
    防御一次，编译失败视为不匹配。
    """
    try:
        pattern = re.compile(api_path)
    except re.error:
        return None
    m = pattern.fullmatch(sub_path)
    if m is None:
        return None
    return m.groupdict() if m.groupdict() else {}


def _match_contains(api_path: str, sub_path: str) -> dict[str, str] | None:
    """contains 匹配：api_path 作为普通字符串子串出现在 sub_path 即命中。

    设计选择：
      - 不抽取路径参数（要抽参用 template / regex）。
      - 不做大小写归一：URL path 在 RFC3986 里是大小写敏感的，保持原样最少惊讶。
      - 命中返回空 dict，未命中返回 None。
    """
    if not api_path:
        return None
    return {} if api_path in sub_path else None


def _try_match(api: Api, sub_path: str) -> dict[str, str] | None:
    """根据 api.match_type 派发到具体匹配器。"""
    if api.match_type == "exact":
        return _match_exact(api.path, sub_path)
    if api.match_type == "template":
        return _match_template(api.path, sub_path)
    if api.match_type == "contains":
        return _match_contains(api.path, sub_path)
    if api.match_type == "regex":
        return _match_regex(api.path, sub_path)
    return None


# match_type 字面量 → 排序权重（越大越优先）
_MATCH_TYPE_WEIGHT = {"exact": 4, "template": 3, "contains": 2, "regex": 1}


def _rank_key(api: Api, path_params: dict[str, str]) -> tuple:
    """生成排序键，越大越优先。

    顺序：
      1. match_type 权重
      2. priority
      3. template 参数数量 / regex 表达式长度（粗略代表"更专一"）
      4. 负数 created_at 时间戳（早的优先，因此用负数让排序统一为"大者优先"）
    """
    specificity = 0
    if api.match_type == "template":
        specificity = len(path_params)
    elif api.match_type == "regex":
        specificity = len(api.path)
    elif api.match_type == "contains":
        # 包含匹配下：path 越长视为"越专一"，避免短前缀盖过长前缀
        specificity = len(api.path)
    return (
        _MATCH_TYPE_WEIGHT.get(api.match_type, 0),
        api.priority,
        specificity,
        -(api.created_at.timestamp() if api.created_at else 0),
    )


def _headers_lower(d: dict[str, Any] | None) -> dict[str, Any]:
    """把字典 key 全转小写，便于大小写不敏感比较。"""
    if not d:
        return {}
    return {str(k).lower(): v for k, v in d.items()}


def _resolve_json_path(body_json: Any, path: str) -> Any:
    """按 dot-path 从 JSON 对象里取值，如 I_ZLLDBH.LOW → body["I_ZLLDBH"]["LOW"]。"""
    # 去掉 @. 或 $. 前缀
    path = path.lstrip("@").lstrip("$").lstrip(".")
    if not path:
        return body_json
    cur = body_json
    for seg in path.split("."):
        # 支持 item[0] 这种数组下标
        m = re.match(r"^(\w+)\[(\d+)\]$", seg)
        if m:
            key, idx = m.group(1), int(m.group(2))
            if not isinstance(cur, dict) or key not in cur:
                return None
            cur = cur[key]
            if not isinstance(cur, list) or idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or seg not in cur:
                return None
            cur = cur[seg]
    return cur


def _check_condition(actual: Any, operator: str, expected: str, case_insensitive: bool = False) -> bool:
    """统一条件判断：Header / Query / Body 共用同一套算子。

    算子：
      - equalTo:   完全相等
      - notEqual:   不等于
      - contains:   子串包含
      - notContains: 子串不包含
      - matches:    正则匹配
      - absent:     字段不存在（actual is None）
      - exists:     字段存在（actual is not None）

    case_insensitive 为 True 时，equalTo/notEqual/contains 比较前统一转小写。
    """
    if operator == "absent":
        return actual is None
    if operator == "exists":
        return actual is not None
    if actual is None:
        return False
    actual_str = str(actual) if not isinstance(actual, bool) else ("true" if actual else "false")
    expected_str = str(expected)
    if case_insensitive:
        actual_str = actual_str.lower()
        expected_str = expected_str.lower()
    if operator == "equalTo":
        return actual_str == expected_str
    if operator == "notEqual":
        return actual_str != expected_str
    if operator == "contains":
        return expected_str in actual_str
    if operator == "notContains":
        return expected_str not in actual_str
    if operator == "matches":
        try:
            return re.search(expected_str, actual_str) is not None
        except re.error:
            return False
    return actual_str == expected_str


def _example_matches(
    example: ApiExample,
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
) -> bool:
    """判断 example 的 match_headers / match_query / match_body 条件是否被请求满足。

    语义：example 声明的每个条件都必须满足。
    - headers 比较 key 大小写不敏感，支持 equalTo / contains / matches / notEqual / absent / exists
    - query 支持 equalTo / contains / matches / notEqual / absent / exists
    - body 支持 equalTo / contains / matches / notEqual / absent / exists
    """
    if example.match_headers:
        req_h = _headers_lower(headers)
        for k, cond in _headers_lower(example.match_headers).items():
            if isinstance(cond, str):
                operator, expected = "equalTo", cond
            elif isinstance(cond, dict):
                operator = cond.get("operator", "equalTo")
                expected = cond.get("value", "")
            else:
                continue
            actual = req_h.get(k)
            ci = isinstance(cond, dict) and cond.get("caseInsensitive", False)
            if not _check_condition(actual, operator, expected, ci):
                return False
    if example.match_query:
        for k, cond in example.match_query.items():
            if isinstance(cond, str):
                operator, expected = "equalTo", cond
            elif isinstance(cond, dict):
                operator = cond.get("operator", "equalTo")
                expected = cond.get("value", "")
            else:
                continue
            actual = query.get(k)
            ci = isinstance(cond, dict) and cond.get("caseInsensitive", False)
            if not _check_condition(actual, operator, expected, ci):
                return False
    if example.match_body:
        body_json = None
        if body:
            try:
                body_json = json.loads(body)
            except (json.JSONDecodeError, TypeError):
                return False
        for field_path, cond in example.match_body.items():
            # 兼容两种格式：纯字符串（equalTo）或 {operator, value}
            if isinstance(cond, str):
                operator, expected = "equalTo", cond
            elif isinstance(cond, dict):
                operator = cond.get("operator", "equalTo")
                expected = cond.get("value", "")
            else:
                continue
            actual = _resolve_json_path(body_json, field_path)
            ci = isinstance(cond, dict) and cond.get("caseInsensitive", False)
            if not _check_condition(actual, operator, expected, ci):
                return False
    return True


def select_example(
    examples: list[ApiExample],
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
) -> ApiExample | None:
    """从 examples 里挑选最合适的样本。

    优先级：
      1. 非 default 且条件匹配的（按 created_at 取最早一个）
      2. is_default 的
      3. 都没有 → None
    """
    # 按 created_at 升序，保证"早的优先"
    ordered = sorted(examples, key=lambda e: e.created_at or 0)
    for ex in ordered:
        if ex.is_default:
            continue
        # ---- 关键修复 ----
        # 非 default 候选必须显式声明至少一个匹配条件（headers 或 query）才有
        # 资格参与选举；否则它会因为 _example_matches 对空条件返回 True 而"贪心
        # 命中"，把真正的 default 顶掉。
        # 用户场景：克隆出来的副本默认 is_default=False 且条件全空，老逻辑下
        # 会盖过 default 直接命中，导致前端切了响应格式后 curl 仍拿到 default
        # 副本的 json。
        if not ex.match_headers and not ex.match_query and not ex.match_body:
            continue
        if _example_matches(ex, headers, query, body):
            return ex
    # 回退到 default
    for ex in ordered:
        if ex.is_default:
            return ex
    return None


async def match_request(
    session: AsyncSession,
    project_code: str,
    method: str,
    sub_path: str,
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
) -> MatchResult | None:
    """Mock 路由的核心入口。

    返回 None 表示「未命中接口」（project_code 不存在 / 项目下没有 method 匹配
    的 API / 候选 API 全部不匹配 path）。
    命中接口但该接口下没有可用 example 时返回 MatchResult(example=None)，
    外层路由器据此返回与「未命中接口」不同的响应（详见 app/routers/mock.py）。
    """
    method = method.upper()

    project = (
        await session.execute(
            select(Project).where(Project.code == project_code)
        )
    ).scalar_one_or_none()
    if project is None:
        return None

    # 项目下 method 匹配的全部 API（一次查清，避免在循环里 N 次查询）
    candidates = list(
        (
            await session.execute(
                select(Api).where(
                    Api.project_id == project.id, Api.method == method
                )
            )
        ).scalars().all()
    )

    matched: list[tuple[Api, dict[str, str]]] = []
    for api in candidates:
        params = _try_match(api, sub_path)
        if params is not None:
            matched.append((api, params))
    if not matched:
        return None

    # 按排序键取最佳
    matched.sort(key=lambda pair: _rank_key(pair[0], pair[1]), reverse=True)
    best_api, path_params = matched[0]

    examples = list(
        (
            await session.execute(
                select(ApiExample).where(ApiExample.api_id == best_api.id)
            )
        ).scalars().all()
    )
    chosen = select_example(examples, headers, query, body)
    if chosen is None:
        # 命中了接口但没有可用 example：返回 example=None 的结果，
        # 让路由器区分「未命中接口」与「未命中响应模板」两种场景。
        return MatchResult(
            project=project,
            api=best_api,
            example=None,
            path_params=path_params,
            matched_rule=best_api.match_type,
        )

    return MatchResult(
        project=project,
        api=best_api,
        example=chosen,
        path_params=path_params,
        matched_rule=best_api.match_type,
    )
