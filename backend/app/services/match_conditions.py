"""匹配条件的变量渲染与条件解析（单一真源）。

本模块承担两件事：

1. **条件助手的唯一实现**：``cond_disabled`` / ``parse_cond`` /
   ``headers_lower`` 从 ``mock_router.py`` 整段搬迁而来（函数体一字未改）。
   ``mock_router`` 用别名导入继续复用，不在那里保留第二份 —— 两份手写实现
   必然漂移（本仓库已知缺陷模式）。
2. **匹配条件渲染**：把 ``match_headers`` / ``match_query`` / ``match_body`` /
   ``match_path_params`` 里的 ``${vars.global.*}`` / ``${vars.interface.*}``
   渲染成具体值（不修改 ORM 对象），供 ``_example_match_score`` 在选模板前
   使用。

依赖方向：``mock_router`` → ``match_conditions`` → ``var_refs``，无循环。

约定：
- ``vars_ctx`` 固定为 ``{"global": {...}, "interface": {...}}``；
- ``exists`` / ``absent`` 不比对 value，因此**不渲染**（缺变量也不该让
  存在性判断失效）；
- 被禁用（``enabled: false``）的条件不渲染，也**不出现在返回字典里**
  （打分本来就会先跳过它们，键冲突时不会误读）；
- 渲染失败绝不返回"部分替换"的文本：``rendered`` 为 ``None``，由调用方
  判条件不满足。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator

from app.services.var_refs import render_refs

#: 不比对 value 的算子：只判断字段是否存在，value 里的 ``${...}`` 无意义。
_EXISTENCE_OPERATORS = ("exists", "absent")

_ERROR_UNDEFINED = "variable_undefined"
_ERROR_BAD_EXPR = "bad_expr"


@dataclass(frozen=True)
class RenderedCond:
    """一条条件的渲染结果。

    - ``raw``：条件 value 的原文（非字符串 value 已 ``str()``）；
    - ``rendered``：渲染成功后的值；``exists`` / ``absent`` 与失败时为 ``None``；
    - ``error``：``None`` / ``"variable_undefined"`` / ``"bad_expr"``；
    - ``missing``：未定义的变量名（仅 ``variable_undefined`` 时非空）。
    """
    raw: str
    rendered: str | None
    error: str | None
    missing: tuple[str, ...] = ()


# ---- 条件助手（唯一实现；mock_router 别名导入复用） -------------------------

def headers_lower(d: dict[str, Any] | None) -> dict[str, Any]:
    """把字典 key 全转小写，便于大小写不敏感比较。"""
    if not d:
        return {}
    return {str(k).lower(): v for k, v in d.items()}


def parse_cond(cond: Any) -> tuple[str, str]:
    """解析单个匹配条件，兼容两种格式：
    - 纯字符串 -> (equalTo, 该字符串)
    - dict -> (operator, value)，缺省 operator=equalTo、value=""
    """
    if isinstance(cond, str):
        return "equalTo", cond
    if isinstance(cond, dict):
        return cond.get("operator", "equalTo"), cond.get("value", "")
    return "equalTo", ""


# ---- 「保留但不生效」的匹配条件（复选框语义） -------------------------------
# 存储形态（**JSON 内容变化，无 DDL**）：
#   {"operator": "equalTo", "value": "vip", "enabled": false}
# - 缺 `enabled` 键 = 生效：存量字符串条件与 operator dict 全部按生效处理，
#   所以本特性对老数据零迁移、零回归；
# - 只认**显式** falsy（`false` / `0`），无法识别的怪值一律按生效处理
#   （fail-safe：宁可多匹配，也不要把用户以为生效的条件静默跳过）；
# - 同时接受别名 `{"disabled": true}`：前端两种写法都能落地。
def cond_disabled(cond: Any) -> bool:
    """该条件是否被「禁用」（保留在库里，但不参与匹配）。"""
    if not isinstance(cond, dict):
        return False
    enabled = cond.get("enabled")
    if enabled is not None:
        return not enabled
    return cond.get("disabled") is True


def condition_key(group: str, key: Any) -> tuple[str, str]:
    """条件在 ``rendered`` 字典里的键。

    headers 统一小写：``_example_match_score`` 先 ``headers_lower`` 再查
    ``rendered``，不统一会让 ``X-Uid`` 条件的渲染值静默不生效。
    """
    text = str(key)
    return (group, text.lower() if group == "headers" else text)


# ---- 渲染 -------------------------------------------------------------------

def _iter_enabled_conditions(
    example: Any,
) -> Iterator[tuple[str, Any, str, Any]]:
    """遍历模板**生效**条件，产出 ``(group, key, operator, value)``。

    group ∈ ``headers/query/body/path``；禁用条件整条跳过。
    """
    containers = (
        ("headers", getattr(example, "match_headers", None)),
        ("query", getattr(example, "match_query", None)),
        ("body", getattr(example, "match_body", None)),
        ("path", getattr(example, "match_path_params", None)),
    )
    for group, container in containers:
        if not isinstance(container, dict):
            continue
        for key, cond in container.items():
            if cond_disabled(cond):
                continue
            operator, value = parse_cond(cond)
            yield group, key, operator, value


def _needs_render(operator: str, value: Any) -> bool:
    """该条件是否需要变量渲染（与 ``example_needs_vars`` 同一谓词）。

    非字符串 value 绝不先 ``str()`` 再送 ``render_refs``：``str(dict)`` 会把
    字典里的字面 ``${...}`` 暴露成表达式，装载了变量上下文反而把原本按字面
    命中的条件打成 bad_expr。它只作为 ``raw`` 展示，比较继续用原生 value。
    """
    if operator in _EXISTENCE_OPERATORS:
        return False
    return isinstance(value, str) and "${" in value


def render_conditions(
    example: Any, vars_ctx: dict[str, dict[str, Any]],
) -> dict[tuple[str, str], RenderedCond]:
    """渲染模板的全部生效条件，返回 ``{(group, key): RenderedCond}``。

    纯同步 CPU 逻辑（可在 ``off_loop.run`` 的线程里执行，不碰 session）。
    非字符串 value（int/bool/dict 等）只把 ``str()`` 结果放进 ``raw``；
    ``rendered=None`` 且 ``error=None`` 时匹配侧沿用既有「按 raw/原生值字面
    比较」路径。
    """
    rendered: dict[tuple[str, str], RenderedCond] = {}
    for group, key, operator, value in _iter_enabled_conditions(example):
        raw = value if isinstance(value, str) else str(value)
        out_key = condition_key(group, key)
        if not _needs_render(operator, value):
            # exists/absent 不看 value；非字符串字面值也不渲染。
            rendered[out_key] = RenderedCond(raw, None, None, ())
            continue
        result = render_refs(raw, vars_ctx)
        if result.ok:
            # render_refs 成功时 text 必非 None。
            rendered[out_key] = RenderedCond(raw, result.text, None, ())
        elif result.bad_expr or result.truncated:
            # 只有两个错误码：非法表达式与扫描截断都归 bad_expr。
            rendered[out_key] = RenderedCond(raw, None, _ERROR_BAD_EXPR, ())
        else:
            rendered[out_key] = RenderedCond(
                raw, None, _ERROR_UNDEFINED, tuple(result.missing)
            )
    return rendered


def example_needs_vars(example: Any) -> bool:
    """模板是否有任一**生效**条件需要变量渲染。

    只扫 value 是字符串且含 ``${`` 的条件；``exists`` / ``absent`` 不看
    value，不算（避免为无意义的引用白查一次变量表）。
    """
    return any(
        _needs_render(operator, value)
        for _group, _key, operator, value in _iter_enabled_conditions(example)
    )
