"""变量引用单一解析入口。

本模块是所有"非模板渲染"场景（匹配条件、试跑、响应头、数据银行 SQL/HTTP
操作、dry-run 解析端点）引用 ``${vars.global.*}`` / ``${vars.interface.*}``
的唯一解析器。占位符扫描**复用** ``app.template.engine.scan_placeholders_ex``，
字符串化**复用** ``app.template.engine._to_string`` —— 不在这里写第二份
词法器或第二份 stringify：两份手写实现必然漂移，表现为"引擎渲染能过、
试跑/预览报未定义"这类只在某条入口出现的怪相。

约定：
- ``vars_ctx`` 固定为 ``{"global": {name: value}, "interface": {name: value}}``，
  缺键视为空桶。
- 路径只支持点号分段（``obj.a`` 逐层取 dict 键）。变量名本身是合法标识符；
  函数调用 / 下标 / 方法调用一律 ``bad_expr``，不交给 Jinja 求值。
- ``$${...}`` 是转义：扫描层把它标成 ``expr is None`` 的 span（只覆盖 ``$${``
  三个字符），渲染时丢掉第一个 ``$``，其余原样保留。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.errors import AppError, ErrorCode
from app.template.engine import _to_string, scan_placeholders_ex

#: 唯二支持的命名空间（两个层级，不是新旧关系）。
_NAMESPACES = ("global", "interface")
_VARS_PREFIX = "vars."

_MISSING = object()


@dataclass(frozen=True)
class Ref:
    """一个变量引用在原文中的位置与内部表达式。

    ``start``/``end`` 覆盖整个 ``${...}``（``end`` 是 ``}`` 之后的位置），
    可直接用于原文切片与逆序替换。
    """
    start: int
    end: int
    expr: str


@dataclass
class RenderResult:
    """渲染结果。任一 ``missing`` / ``bad_expr`` / ``truncated`` 都算失败。"""
    ok: bool
    text: str | None
    missing: list[str] = field(default_factory=list)
    bad_expr: list[str] = field(default_factory=list)
    truncated: bool = False


def scan_refs_ex(text: str) -> tuple[list[Ref], bool]:
    """扫描变量引用，返回 ``(refs, truncated)``。

    ``truncated=True`` 表示扫描预算耗尽、后面可能还有引用 —— 调用方必须
    当失败处理，不许静默少扫。``$${...}`` 转义的 span（``expr is None``）
    被跳过：它不是变量引用。
    """
    spans, truncated = scan_placeholders_ex(text)
    refs = [Ref(start, end, expr) for start, end, expr in spans if expr is not None]
    return refs, truncated


def validate_ref(expr: str) -> tuple[str, str] | None:
    """校验表达式是否是受支持的变量引用，返回 ``(namespace, path)``。

    仅接受 ``vars.global.<path>`` / ``vars.interface.<path>``，且 path 的
    每一段都必须是合法标识符（点号是 JSON 子字段分隔符，不是任意表达式）。
    非法返回 ``None``，由调用方归入 ``bad_expr``。
    """
    raw = expr.strip()
    if not raw.startswith(_VARS_PREFIX):
        return None
    rest = raw[len(_VARS_PREFIX):]
    namespace, sep, path = rest.partition(".")
    if not sep or namespace not in _NAMESPACES or not path:
        return None
    if any(not segment.isidentifier() for segment in path.split(".")):
        return None
    return namespace, path


def _lookup(vars_ctx: dict[str, dict[str, Any]], namespace: str, path: str) -> Any:
    """按点号路径逐层取 dict 键；任一环缺失返回 ``_MISSING``。

    值为 ``None`` 是**已定义**，不能与缺失混为一谈。
    """
    bucket = vars_ctx.get(namespace)
    if not isinstance(bucket, dict):
        return _MISSING
    value: Any = bucket
    for segment in path.split("."):
        if not isinstance(value, dict) or segment not in value:
            return _MISSING
        value = value[segment]
    return value


def resolve_ref_values(
    text: str, vars_ctx: dict[str, dict[str, Any]],
) -> tuple[list[tuple[Ref, Any]], list[str], list[str], bool]:
    """解析所有引用并保留**原生值**（SQL 绑定等场景用）。

    返回 ``(pairs, missing, bad_expr, truncated)``；``pairs`` 中每个元素是
    ``(Ref, value)``，value 可能是 ``None``（已定义）。
    """
    refs, truncated = scan_refs_ex(text)
    pairs: list[tuple[Ref, Any]] = []
    missing: list[str] = []
    bad_expr: list[str] = []
    for ref in refs:
        validated = validate_ref(ref.expr)
        if validated is None:
            bad_expr.append(ref.expr.strip())
            continue
        namespace, path = validated
        value = _lookup(vars_ctx, namespace, path)
        if value is _MISSING:
            missing.append(ref.expr.strip())
        else:
            pairs.append((ref, value))
    return pairs, missing, bad_expr, truncated


def render_refs(
    text: str, vars_ctx: dict[str, dict[str, Any]],
) -> RenderResult:
    """渲染文本里的全部变量引用（字符串拼接语义，与模板引擎一致）。

    先收集所有 span 的解析结果；任一缺失 / 非法 / 扫描截断即整体失败
    （``ok=False, text=None``），绝不返回"部分替换"的文本 —— 半渲染结果
    最容易把字面 ``${...}`` 泄漏给客户端。成功时按 span 逆序替换。
    """
    spans, truncated = scan_placeholders_ex(text)
    missing: list[str] = []
    bad_expr: list[str] = []
    replacements: list[tuple[int, int, str]] = []
    for start, end, expr in spans:
        if expr is None:  # $${ 转义：丢掉第一个 $，其余原样保留
            replacements.append((start, end, text[start + 1:end]))
            continue
        validated = validate_ref(expr)
        if validated is None:
            bad_expr.append(expr.strip())
            continue
        namespace, path = validated
        value = _lookup(vars_ctx, namespace, path)
        if value is _MISSING:
            missing.append(expr.strip())
            continue
        replacements.append((start, end, _to_string(value)))
    if truncated or missing or bad_expr:
        return RenderResult(
            ok=False, text=None, missing=missing,
            bad_expr=bad_expr, truncated=truncated,
        )
    out = text
    for start, end, replacement in reversed(replacements):
        out = out[:start] + replacement + out[end:]
    return RenderResult(ok=True, text=out)


@dataclass
class JsonRenderResult:
    """JSON 结构逐叶子渲染结果；任一叶子失败即整体失败（不部分渲染）。"""

    ok: bool
    value: Any = None
    missing: list[str] = field(default_factory=list)
    bad_expr: list[str] = field(default_factory=list)
    truncated: bool = False


def render_json_leaves_detailed(
    value: Any, vars_ctx: dict[str, dict[str, Any]],
) -> JsonRenderResult:
    """递归渲染 JSON 结构里的**字符串叶子**，失败时回传明细而不抛错。

    与 ``render_json_leaves`` 同一套递归与判据；区别只在失败出口：
    resolve-vars 端点要逐项回 ``missing/bad_expr/truncated``，不能把整批
    变成异常。遇第一个失败叶子即返回（哪片叶子先坏由遍历顺序决定，
    确定性来自 dict 插入序 / list 顺序）。
    """
    if isinstance(value, str):
        result = render_refs(value, vars_ctx)
        if not result.ok:
            return JsonRenderResult(
                ok=False,
                missing=list(result.missing),
                bad_expr=list(result.bad_expr),
                truncated=result.truncated,
            )
        return JsonRenderResult(ok=True, value=result.text)
    if isinstance(value, dict):
        rendered: dict[str, Any] = {}
        for key, item in value.items():
            child = render_json_leaves_detailed(item, vars_ctx)
            if not child.ok:
                return child
            rendered[key] = child.value
        return JsonRenderResult(ok=True, value=rendered)
    if isinstance(value, list):
        rendered_list: list[Any] = []
        for item in value:
            child = render_json_leaves_detailed(item, vars_ctx)
            if not child.ok:
                return child
            rendered_list.append(child.value)
        return JsonRenderResult(ok=True, value=rendered_list)
    return JsonRenderResult(ok=True, value=value)


def render_json_leaves(value: Any, vars_ctx: dict[str, dict[str, Any]]) -> Any:
    """递归渲染 JSON 结构里的**字符串叶子**；非字符串叶子原样返回。

    引用未定义 / 非法 / 扫描截断时抛 ``AppError(BAD_REQUEST)``，带
    ``errors.varRefs.undefined`` 键。``p1`` 三档回退：优先第一个缺失名，
    其次第一个非法表达式，扫描截断（没有具体名字）用 ``"…"``；message 与
    ``params`` 始终一致。
    """
    result = render_json_leaves_detailed(value, vars_ctx)
    if not result.ok:
        first = (
            result.missing[0] if result.missing
            else (result.bad_expr[0] if result.bad_expr else "…")
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"变量引用无法解析：{first}",
            key="errors.varRefs.undefined",
            params={"p1": str(first)},
        )
    return result.value


def has_interface_ref(text: str) -> bool:
    """文本里是否含**合法**的 ``${vars.interface.*}`` 引用。

    扫描截断时保守返回 True（无法证明不存在；后续渲染会大声失败，而这里
    漏报会让调用方少加载接口级变量桶）。
    """
    refs, truncated = scan_refs_ex(text)
    if truncated:
        return True
    for ref in refs:
        validated = validate_ref(ref.expr)
        if validated is not None and validated[0] == "interface":
            return True
    return False
