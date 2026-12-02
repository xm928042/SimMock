"""匹配失败诊断的结构定义、归一化与对外最小清单（单一真源）。

背景：Mock 请求命中接口、但没有任何响应模板的可匹配条件被满足时，返回
406 ``not_matched``。旧实现只在响应体里给 ``missing``（equalTo 的**缺失键**），
既漏掉值不匹配 / body / path / 变量未定义，也没进调用日志——AI 助手只能
复述「未匹配到接口」，用户拿不到「到底哪个请求头没对上」。

同一列还承载 404 ``not_found_api`` 的细分原因（项目编码不存在 / 方法不匹配 /
路径不匹配 / 路径配置但未选中），日志详情与 AI 诊断走同一条渲染链路。

本模块只负责**结构**，不做匹配计算（计算在 ``mock_router`` 里顺带采集，
不重复求值）：

- ``build_match_diagnostics``：写入侧把采集结果裁成有界结构；
- ``build_api_lookup_diagnostics``：写入侧构造 404 细分原因；
- ``normalize_match_diagnostics``：读侧归一（历史行 / 手改库 / 脏形态）；
- ``public_mismatches``：406 响应体里的最小清单（去模板名、去值）；
- ``public_api_failure``：404 响应体的最小清单（原因 + 已配置方法）。

**安全约定（必须保持）**：诊断只含分组 / 键名 / 算子 / 失败类别 / 未定义
的变量名。**绝不含条件值或请求值**——期望值可能来自 ``${vars...}`` 渲染出
的密钥，实际值可能是用户凭据。406 是未认证路径，日志诊断载荷也承诺不带
headers/body/query 的值。
"""
from __future__ import annotations

import json
from typing import Any

#: 最多报告多少个失败模板（按 select_example 的排序取前 N 个）。
MATCH_DIAG_MAX_EXAMPLES = 5
#: 每个模板最多报告多少条失败条件。
MATCH_DIAG_MAX_CONDITIONS = 6
#: 每条条件最多记录多少个未定义变量名。
MATCH_DIAG_MAX_VARS = 4
#: 406 响应体里去重后的失败条件上限。
PUBLIC_MISMATCH_MAX = 10

GROUPS = ("headers", "query", "body", "path")
KINDS = ("missing", "unexpected", "mismatch", "variable_undefined", "bad_expr")
REASONS = ("no_response_templates", "conditions_failed", "no_enabled_conditions")
#: 404 not_found_api 的细分原因（与 406 一起共用同一列/同一渲染链路）：
#: - project_not_found：URL 里的项目编码不存在；
#: - method_not_matched：路径能匹配，但请求方法不对（allowed_methods 给出已配置方法）；
#: - path_not_matched：项目内没有匹配该路径的接口；
#: - path_match_failed：本地重查发现同方法路径其实存在，但匹配引擎没选中
#:   （候选上限/正则求值失败等），只能给方向、不能假装是用户配错。
API_REASONS = (
    "project_not_found", "method_not_matched",
    "path_not_matched", "path_match_failed",
    # 无法在线确认：正则接口/相邻占位符/候选可能截断时，不能断言路径没配上
    "path_not_evaluated",
)
ALL_REASONS = REASONS + API_REASONS
#: 404 响应体最多列出多少个已配置方法（等价 405 的 Allow，键面很小）。
MAX_ALLOWED_METHODS = 10
#: 模板级只可能「条件不满足」或「无生效条件」；``no_response_templates``
#: 是顶层结论（一个模板都没有），出现在模板里说明数据被改脏，丢弃。
EXAMPLE_REASONS = ("conditions_failed", "no_enabled_conditions")

_GROUP_ALIASES = {
    "header": "headers", "headers": "headers",
    "query": "query", "qs": "query",
    "body": "body", "json": "body",
    "path": "path", "path_params": "path",
}


def _clean_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _clean_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _clean_methods(value: Any) -> list[str]:
    """已配置方法清单：只认 1-10 个大写字母，去重、有界。"""
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        method = item.strip().upper()[:10]
        if not method or not method.isalpha() or not method.isascii():
            continue
        if method not in out:
            out.append(method)
        if len(out) >= MAX_ALLOWED_METHODS:
            break
    return out


def _clean_condition(raw: Any) -> dict[str, Any] | None:
    """单条失败条件：只保留白名单字段，值一律丢弃。"""
    if not isinstance(raw, dict):
        return None
    group = _GROUP_ALIASES.get(str(raw.get("group") or "").lower())
    key = _clean_text(raw.get("key"), 200)
    if group is None or key is None:
        return None
    operator = _clean_text(raw.get("operator"), 40) or "equalTo"
    kind = str(raw.get("kind") or "").lower()
    if kind not in KINDS:
        kind = "mismatch"
    missing_vars: list[str] = []
    raw_vars = raw.get("missing_vars")
    if isinstance(raw_vars, (list, tuple)):
        for item in raw_vars:
            name = _clean_text(item, 120)
            if name and name not in missing_vars:
                missing_vars.append(name)
            if len(missing_vars) >= MATCH_DIAG_MAX_VARS:
                break
    row: dict[str, Any] = {
        "group": group,
        "key": key,
        "operator": operator,
        "kind": kind,
    }
    if missing_vars:
        row["missing_vars"] = missing_vars
    return row


def _clean_example(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    reason = str(raw.get("reason") or "").lower()
    if reason not in EXAMPLE_REASONS:
        return None
    failed_raw = raw.get("failed")
    failed: list[dict[str, Any]] = []
    if isinstance(failed_raw, (list, tuple)):
        for item in failed_raw:
            clean = _clean_condition(item)
            if clean is not None:
                failed.append(clean)
            if len(failed) >= MATCH_DIAG_MAX_CONDITIONS:
                break
    return {
        "example_id": _clean_int(raw.get("example_id")),
        "name": _clean_text(raw.get("name"), 100),
        "is_default": bool(raw.get("is_default")),
        "mode": "any" if str(raw.get("mode") or "").lower() == "any" else "all",
        "reason": reason,
        "failed": failed,
        "failed_truncated": bool(raw.get("failed_truncated")),
    }


def normalize_match_diagnostics(raw: Any) -> dict[str, Any] | None:
    """读侧归一：任何脏形态降级为 None / 丢弃坏项，绝不抛异常。

    与 ``normalize_steps_detail`` 同一条理由：JSON 列的值形态不受本进程
    掌控，而日志详情是排障最后一站，不能因为一条脏诊断把它打成 500。
    """
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:  # noqa: BLE001 —— 深嵌套 RecursionError 也要兜住
            return None
    if not isinstance(raw, dict):
        return None
    top_reason = str(raw.get("reason") or "").lower()
    examples_raw = raw.get("examples")
    # 原始 examples 非空但全被丢弃（未来 reason / 手改脏值）时，不能据此
    # 断言「一个模板都没有」——那会误导用户去新建模板。
    raw_has_examples = isinstance(examples_raw, (list, tuple)) and len(examples_raw) > 0
    examples: list[dict[str, Any]] = []
    if isinstance(examples_raw, (list, tuple)):
        for item in examples_raw:
            clean = _clean_example(item)
            if clean is not None:
                examples.append(clean)
            if len(examples) >= MATCH_DIAG_MAX_EXAMPLES:
                break
    if top_reason not in ALL_REASONS:
        top_reason = (
            "conditions_failed"
            if (examples or raw_has_examples)
            else "no_response_templates"
        )
    allowed = _clean_methods(raw.get("allowed_methods"))
    out: dict[str, Any] = {
        "reason": top_reason,
        "examples": examples,
        "truncated": bool(raw.get("truncated")),
    }
    if allowed:
        out["allowed_methods"] = allowed
    return out


def build_match_diagnostics(
    failures: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """写入侧：把采集到的失败模板裁成有界结构。

    ``failures`` 的每一项由 ``select_example`` 采集（见 mock_router），
    已经只包含键名与失败类别。截断标记供读侧说明「没列全」。
    """
    items = failures or []
    truncated = len(items) > MATCH_DIAG_MAX_EXAMPLES
    examples: list[dict[str, Any]] = []
    for item in items[:MATCH_DIAG_MAX_EXAMPLES]:
        clean = _clean_example(item)
        if clean is not None:
            examples.append(clean)
    reason = "conditions_failed"
    if not examples:
        reason = "no_response_templates"
    return {"reason": reason, "examples": examples, "truncated": truncated}


def build_api_lookup_diagnostics(
    reason: str, *, allowed_methods: list[str] | None = None,
) -> dict[str, Any]:
    """404 not_found_api 的写入侧结构（项目/方法/路径三档）。

    与 406 共用 ``match_diagnostics`` 列：调用日志详情与 AI 诊断走同一条
    渲染链路，前端也只维护一份归一化实现。
    """
    if reason not in API_REASONS:
        reason = "path_not_matched"
    out: dict[str, Any] = {
        "reason": reason,
        "examples": [],
        "truncated": False,
    }
    methods = _clean_methods(allowed_methods)
    if methods:
        out["allowed_methods"] = methods
    return out


MATCH_REASONS = (
    "no_response_templates", "conditions_failed", "no_enabled_conditions",
)


def public_match_reason(
    diagnostics: dict[str, Any] | None,
) -> str | None:
    """406 响应体的顶层 reason：无模板 / 条件全禁用 / 条件不满足。

    只有 ``mismatches`` 在「条件不满足」时才有内容；顶层 reason 让另外两种
    情况也能被调用方看到（否则响应体只剩 ``not matched``）。
    """
    clean = normalize_match_diagnostics(diagnostics)
    if clean is None:
        return None
    reason = clean.get("reason")
    return reason if reason in MATCH_REASONS else None


def public_api_failure(
    diagnostics: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """404 响应体的最小清单：原因 + 已配置方法，其余一律不带。

    ``project_not_found`` / ``path_not_matched`` 只给原因；模板细节、
    变量名、路径清单都不在此返回（404 与 406 一样是未认证路径）。
    """
    clean = normalize_match_diagnostics(diagnostics)
    if clean is None or clean.get("reason") not in API_REASONS:
        return None
    out: dict[str, Any] = {"reason": clean["reason"]}
    methods = clean.get("allowed_methods")
    if methods:
        out["allowed_methods"] = list(methods)
    return out


def public_mismatches(
    diagnostics: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], bool]:
    """406 响应体用的最小清单：去重、去模板名、去值。

    调用方（未认证）只需要知道「补哪个头 / 哪个 query 参数」；模板名、
    默认标记、变量名都属于项目内部信息，只进调用日志（可见性受控）。
    """
    clean = normalize_match_diagnostics(diagnostics)
    if clean is None:
        return [], False
    seen: set[tuple[str, str, str, str]] = set()
    out: list[dict[str, Any]] = []
    truncated = bool(clean.get("truncated"))
    full = False
    for ex in clean["examples"]:
        # 单模板条件被裁掉也是截断：用户只看到 6 条，必须知道还有更多。
        if ex.get("failed_truncated"):
            truncated = True
        for cond in ex["failed"]:
            signature = (
                cond["group"], cond["key"], cond["operator"], cond["kind"],
            )
            if signature in seen:
                continue
            seen.add(signature)
            if len(out) >= PUBLIC_MISMATCH_MAX:
                full = True
                break
            out.append({
                "group": cond["group"],
                "key": cond["key"],
                "operator": cond["operator"],
                "kind": cond["kind"],
            })
        if full:
            # 只有真的遇到「未输出的新条目」才收尾；恰好 10 条时不能报截断。
            truncated = True
            break
    return out, truncated
