"""JSON 模板 AST 遍历器。

对 example.response_body 先按 JSON 解析，再递归处理特殊键：

- $set    第一个键：声明局部变量
- $if     条件分支：true 时整对象保留，false 时整对象被移除
- $then / $else / $switch  与 $if 配合实现 if-else / 多分支
- $raw    原样输出（绕过模板）
- 数组首元素 "${repeat(N)}" 或 "${repeat(arr, as='x')}"：循环展开

字符串内的 ${...} 表达式：
- 整段一个表达式 → 保留原始类型
- 混合字符 → 强制转字符串拼接（render_text 行为）
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from app.template.budget import begin_render, check_budget, end_render
from app.template.engine import (
    _MAX_OUTPUT_CHARS,
    dumps_safe,
    has_only_single_placeholder,
    normalize_request_shorthand,
    render_text,
)
from app.template.errors import TemplateRenderError, friendly_json_error
from app.template.sandbox import eval_expression


# 匹配整段 "${repeat(...)}"
_REPEAT_RE = re.compile(r"^\s*\$\{\s*repeat\((.+)\)\s*\}\s*$")

# 哨兵：当 $if=false 且无 $else 时，外层应该把该节点整体移除
_REMOVE = object()

_RESERVED_KEYS = {"$set", "$if", "$then", "$else", "$switch", "$raw"}

#: 常见**误写**的指令名 → 正确写法。写在报错里，让用户/模型一步改对。
#:
#: `$repeat` 单独列出来的原因：**前端编辑器曾把它高亮成合法指令**、hover 还弹
#: "Mock API Platform 指令"（`tplCompletionProvider.ts` / `TemplateEditor.vue`），
#: 于是模型/用户被主动引导去写它，而引擎里根本没有这个指令 ——
#: 写出来会被**原样当普通键输出**（2026-10-16 全局审计实测）。
_DIRECTIVE_TYPOS = {
    "$repeat": '数组循环要写成 ["${repeat(数组, as=\'x\')}", 元素...]（数组首元素是 ${repeat(...)}，不是 $repeat）',
    "$Repeat": '指令名区分大小写，正确写法见手册 §7',
    "$swtich": "拼写应为 `$switch`",
    "$iff": "拼写应为 `$if`",
    "$raww": "拼写应为 `$raw`",
}


def _damerau(a: str, b: str) -> int:
    """短字符串的 Damerau-Levenshtein 距离（相邻换位算 1 步）。

    只用来判「这个键像不像某个指令的笔误」，字符串都很短，实现朴素即可。
    """
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


#: 判「像不像指令笔误」时的**模糊**比对目标：只取长度 ≥ 4 的指令名。
#:
#: ⚠️ 为什么排除短名（`$if`）：`$if` 只有 3 个字符，任何 3 字符的 `$xx` 键与它
#: 的距离都是 1 —— 于是 **`$id`（JSON Schema 的合法键）会被误杀**（2026-10-17 审计实测）。
#: 短名只认**大小写无关的精确匹配**（`$IF` 仍会拦），笔误由下面的显式表兜。
_DIRECTIVE_FUZZY_NAMES = tuple(n for n in sorted(_RESERVED_KEYS) if len(n) >= 4)

#: 显式列出的**已知笔误**（含被教过但引擎里不存在的名字）→ 一律拦。
#: `$repeat` 单列是因为前端编辑器曾经把它高亮成指令、hover 还弹文档（已修），
#: 存量模板里可能真有；`$iff` 是短名的笔误，模糊规则覆盖不到它，只能显式列。
_DIRECTIVE_TYPO_KEYS = frozenset({
    "$repeat", "$Repeat", "$iff", "$IF", "$iif", "$thenn", "$elseе",
})


def looks_like_directive_typo(key: str) -> bool:
    """这个键像不像**某个指令的笔误**？（判据的**单一真源**）

    ⚠️ 抽成公开函数是为了让**静态校验**（`lint_template` / `_walk_validate`）与
    引擎用**同一份判据** —— 否则会出现"lint 说没问题、真跑 500"这种静态判定
    不 sound 的情况（2026-10-17 审计实测：引擎变严后两个静态检查点都没跟上）。
    """
    if not isinstance(key, str) or not key.startswith("$"):
        return False
    if key in _RESERVED_KEYS:
        return False          # 是合法指令
    low = key.lower()
    if low in _DIRECTIVE_TYPO_KEYS or low in _RESERVED_KEYS:
        return True           # 显式笔误表 / 大小写变体（$IF / $Set）
    # (a) 名字部分不是**纯 ASCII 标识符** → 只能是笔误
    #     （`$if ` 尾空格 / `$if.` / `$$if` / `$İf` / `$ifｅ` 全中招；合法业务键如
    #      `$oid` / `$schema` / `$in` 都是纯标识符）
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key[1:]):
        return True
    # (b) 是某个指令名的**真前缀**（`$rep` → `$repeat`）→ 截断笔误
    #     目标要含 `$repeat`（它在笔误表里、不在 `_RESERVED_KEYS` 里）
    if any(
        n.startswith(low) and len(n) > len(low) and len(low) >= 4
        for n in tuple(_RESERVED_KEYS) + ("$repeat",)
    ):
        return True
    # (c) 与**长度 ≥4** 的指令名编辑距离 ≤1（`$swtich` 换位 / `$raww` / `$sett`）
    if any(_damerau(low, n) <= 1 for n in _DIRECTIVE_FUZZY_NAMES):
        return True
    # (d) 与**短名指令**（`$if`）的距离 ≤1 时，只认**插入型**笔误（长度 4 的那批：
    #     `$ifx` / `$if_`）。替换型（长度相同的 `$in` / `$id` / `$or` / `$ne` / `$gt`）
    #     是**合法的 Mongo 查询运算符**，不能拦 —— 这是排除短名后必须补回来的一半
    #     （2026-10-17 审计：排除短名让最常用的 `$if` 拿到零模糊覆盖，14 种笔误静默透出）。
    return any(
        len(low) == len(n) + 1 and _damerau(low, n) <= 1
        for n in _RESERVED_KEYS
        if len(n) == 3
    )


def find_unknown_directives(node: Any, path: str = "") -> list[tuple[str, str]]:
    """递归找出**像指令笔误**的 `$` 键，返回 [(path, key)]。

    供静态校验使用（引擎侧走 `_reject_unknown_dollar_keys` 直接抛）。
    """
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        # ⚠️ `$raw` 的**值不参与渲染**（引擎直接原样返回），所以它子树里的 `$` 键是
        # **数据**不是指令 —— 必须跳过。否则 lint 会对引擎能跑的模板假阳性
        # （2026-10-17 审计实测：`{"$raw": {"$swtich": [1]}}` 引擎 200 / validate OK /
        # lint 报 unknown_directive，三处互相矛盾，且 `$raw` 正是我们自己的错误文案
        # 教用户用的逃生口）。
        if "$raw" in node:
            return found
        for k, v in node.items():
            if looks_like_directive_typo(k):
                found.append((f"{path}.{k}" if path else k, str(k)))
            found.extend(find_unknown_directives(v, f"{path}.{k}" if path else str(k)))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found.extend(find_unknown_directives(v, f"{path}[{i}]"))
    return found


def _reject_unknown_dollar_keys(obj: dict[str, Any], path: str) -> None:
    """对象里**像指令笔误**的 `$` 前缀键，报错；不像的当**普通数据**放行。

    ## 为什么必须报错（2026-10-16 全局审计实测）

    原来这类键会落进"普通字段"分支被**原样输出**，于是：

        {"$repeat": 3, "a": 1}                      ->  '{"$repeat": 3, "a": 1}'   （200，静默）
        {"$swtich": [{"$if":"true","$then":1}], "b": 2}
                                                    ->  '{"$swtich": [1], "b": 2}'
                                                       （内层 $if 被求值了 = **半执行**）

    名字写错不报错、给出错误的值 —— 正是这一路在消灭的那类缺陷。

    ## ⚠️ 判据是「**像不像指令笔误**」，不是「是不是 `$` 开头」

    第一版一律拒绝所有未知 `$` 键，前提写的是"没有『合法的普通 `$` 字段』这种情形" ——
    **那个前提是错的**（2026-10-17 审计实测）。真实世界有一批约定俗成的 `$` 字段：

        MongoDB Extended JSON   $oid / $date / $numberLong / $binary
        JSON Schema             $schema / $ref / $id / $defs
        MongoDB 更新文档        $inc / $push / $setOnInsert
        JSON-LD                 $id

    一律拒绝会让「mock 一个返回 Mongo/JSON Schema 结构的接口」从 200 变 500。
    改成只拦**与某个指令足够像**的（大小写无关，Damerau 距离 ≤1 —— 覆盖
    `$swtich` 换位、`$iff` / `$raww` 多打一个字符、`$Repeat` 大小写）；
    其余当**普通数据**原样输出。

    想原样输出**任何** `$` 键也有明确出路：包进 `$raw`（引擎不遍历它的值）。
    """
    for k in obj:
        if not isinstance(k, str) or not k.startswith("$") or k in _RESERVED_KEYS:
            continue
        if not looks_like_directive_typo(k):
            continue          # 与任何指令都不像 → 当普通数据（$oid / $schema / $ref / $id …）
        hint = _DIRECTIVE_TYPOS.get(k)
        tail = f" {hint}" if hint else ""
        raise TemplateRenderError(
            "unknown_directive",
            f"未知指令 {k!r}（像是指令名的笔误）。本平台支持的指令："
            f"{'、'.join(sorted(_RESERVED_KEYS))}。{tail}"
            "确实要原样输出这个 `$` 键，把它包进 `$raw`（`$raw` 的值不参与渲染）。",
            path=f"{path}.{k}" if path else k,
        )


def _render_string(s: str, ctx: dict[str, Any]) -> Any:
    """字符串节点求值。

    - 整段为单 ${expr} → 返回表达式结果（原始类型）
    - 否则走 render_text 拼接字符串
    """
    is_single, expr = has_only_single_placeholder(s)
    if is_single and expr is not None:
        return eval_expression(expr, ctx)
    return render_text(s, ctx)


def _parse_repeat_directive(s: str) -> str | None:
    """若字符串是 ``${repeat(...)}``，返回括号内表达式；否则 None。"""
    m = _REPEAT_RE.match(s)
    if m is None:
        return None
    return m.group(1).strip()


# 单次 $repeat 的展开上限：免认证端点 + 无渲染总超时的现状下，防止
# repeat(100000) 这类模板把渲染线程拖死（R0 资源护栏的一部分）。
_REPEAT_MAX_ITEMS = 10000

# JSON 结构最大嵌套深度：防恶意构造的深嵌套模板（如 [[[[...]]]]）触发
# Python RecursionError / 栈耗尽。每层 _eval_node 求值约占 2-3 个栈帧，
# 100 层 ≈ 300 帧，远低于 Python 默认递归限制（1000），安全；
# 而正常业务 mock 响应结构嵌套通常 < 20 层，100 提供充足余量不误伤合法数据。
# 如需更严可下调此常量。
_MAX_NEST_DEPTH = 100


def _eval_repeat_args(
    args_expr: str, ctx: dict[str, Any]
) -> tuple[int | None, list[Any] | None, str | None]:
    """解析 repeat(...) 参数。

    支持：
      repeat(5)
      repeat(random_int(2, 5))
      repeat(items)
      repeat(items, as='x')

    返回 (count, items, as_name)：
      - 固定次数 / 表达式次数 → (n, None, None)
      - 遍历数组 → (None, list, as_name)
      - 次数或数组长度超过 _REPEAT_MAX_ITEMS 时报 repeat_limit_exceeded
    """
    as_name: str | None = None
    expr = args_expr

    m = re.search(r",\s*as\s*=\s*['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]\s*$", expr)
    if m:
        as_name = m.group(1)
        expr = expr[: m.start()].rstrip()

    value = eval_expression(expr, ctx)
    if isinstance(value, bool):
        raise TemplateRenderError(
            "repeat_invalid_args", "repeat() 参数不能是布尔值"
        )
    # 容忍数字字符串（HTTP 请求体中数字常以字符串传输，如 {"num": "5"}）
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        value = int(value.strip())
    if isinstance(value, int):
        if value < 0:
            raise TemplateRenderError(
                "repeat_invalid_args", "repeat 次数不能为负数"
            )
        if value > _REPEAT_MAX_ITEMS:
            raise TemplateRenderError(
                "repeat_limit_exceeded",
                f"repeat 次数超过上限 {_REPEAT_MAX_ITEMS}",
            )
        return value, None, None
    if isinstance(value, (list, tuple)):
        items = list(value)
        if len(items) > _REPEAT_MAX_ITEMS:
            raise TemplateRenderError(
                "repeat_limit_exceeded",
                f"repeat 数组长度超过上限 {_REPEAT_MAX_ITEMS}",
            )
        return None, items, as_name
    raise TemplateRenderError(
        "repeat_invalid_args",
        f"repeat 参数必须是整数或数组，收到 {type(value).__name__}",
    )


def _make_loop_ctx(
    base: dict[str, Any],
    *,
    index: int,
    total: int,
    item: Any = None,
    as_name: str | None = None,
) -> dict[str, Any]:
    sub = dict(base)
    sub["index"] = index
    sub["index1"] = index + 1
    sub["total"] = total
    sub["first"] = index == 0
    sub["last"] = index == total - 1
    if as_name is not None:
        sub[as_name] = item
    return sub


def _eval_node(
    node: Any, ctx: dict[str, Any], path: str = "$", depth: int = 0
) -> Any:
    """递归求值 JSON 节点。

    depth：结构嵌套深度（每次进入子节点 +1）。超过 _MAX_NEST_DEPTH 时
    抛 nesting_limit_exceeded，防止恶意深嵌套模板触发 RecursionError / 栈耗尽。
    """
    if depth > _MAX_NEST_DEPTH:
        raise TemplateRenderError(
            "nesting_limit_exceeded",
            f"模板嵌套超过上限 {_MAX_NEST_DEPTH} 层（防递归耗尽）",
            path=path,
        )
    check_budget()
    if isinstance(node, dict):
        return _eval_object(node, ctx, path, depth)
    if isinstance(node, list):
        return _eval_array(node, ctx, path, depth)
    if isinstance(node, str):
        try:
            return _render_string(node, ctx)
        except TemplateRenderError as e:
            e.path = e.path or path
            raise
    return node


def _eval_object(
    obj: dict[str, Any], ctx: dict[str, Any], path: str, depth: int
) -> Any:
    _reject_unknown_dollar_keys(obj, path)
    keys = list(obj.keys())

    # $raw 优先级最高：原样返回
    if "$raw" in obj:
        return copy.deepcopy(obj["$raw"])

    # $set 必须在第一个键
    sub_ctx = ctx
    if keys and keys[0] == "$set":
        set_def = obj["$set"]
        if not isinstance(set_def, dict):
            raise TemplateRenderError(
                "set_invalid",
                "$set 的值必须是对象（变量名→表达式映射）",
                path=f"{path}.$set",
            )
        sub_ctx = dict(ctx)
        for var, expr_node in set_def.items():
            sub_ctx[var] = _eval_node(
                expr_node, sub_ctx, f"{path}.$set.{var}", depth + 1
            )
        keys = keys[1:]

    # $switch
    if "$switch" in obj:
        branches = obj["$switch"]
        if not isinstance(branches, list):
            raise TemplateRenderError(
                "switch_invalid", "$switch 必须是数组", path=f"{path}.$switch"
            )
        for i, br in enumerate(branches):
            if not isinstance(br, dict):
                continue
            if "$if" in br:
                cond = eval_expression(br["$if"], sub_ctx)
                if cond:
                    body = br.get("$then", {})
                    return _eval_node(
                        body, sub_ctx, f"{path}.$switch[{i}].$then", depth + 1
                    )
            elif "$else" in br:
                return _eval_node(
                    br["$else"], sub_ctx, f"{path}.$switch[{i}].$else", depth + 1
                )
        return _REMOVE

    # $if + 可选 $then/$else
    if "$if" in obj:
        cond = eval_expression(obj["$if"], sub_ctx)
        if cond:
            if "$then" in obj:
                return _eval_node(obj["$then"], sub_ctx, f"{path}.$then", depth + 1)
            keys = [k for k in keys if k != "$if"]
        else:
            if "$else" in obj:
                return _eval_node(obj["$else"], sub_ctx, f"{path}.$else", depth + 1)
            return _REMOVE

    # 普通字段：递归
    result: dict[str, Any] = {}
    for k in keys:
        if k in _RESERVED_KEYS:
            continue
        value = _eval_node(obj[k], sub_ctx, f"{path}.{k}", depth + 1)
        if value is _REMOVE:
            continue
        result[k] = value
    return result


def _eval_array(
    arr: list[Any], ctx: dict[str, Any], path: str, depth: int
) -> list[Any]:
    if arr and isinstance(arr[0], str):
        repeat_args = _parse_repeat_directive(arr[0])
        if repeat_args is not None:
            return _expand_repeat(arr, repeat_args, ctx, path, depth)

    out: list[Any] = []
    for i, item in enumerate(arr):
        value = _eval_node(item, ctx, f"{path}[{i}]", depth + 1)
        if value is _REMOVE:
            continue
        out.append(value)
    return out


def _expand_repeat(
    arr: list[Any], args_expr: str, ctx: dict[str, Any], path: str, depth: int
) -> list[Any]:
    if len(arr) < 2:
        raise TemplateRenderError(
            "repeat_missing_template",
            "${repeat(...)} 后面必须跟至少一个模板元素",
            path=path,
        )
    count, items, as_name = _eval_repeat_args(args_expr, ctx)
    template_elements = arr[1:]
    result: list[Any] = []

    if count is not None:
        total = count
        for idx in range(total):
            sub_ctx = _make_loop_ctx(ctx, index=idx, total=total)
            for tpl_i, tpl in enumerate(template_elements):
                value = _eval_node(
                    copy.deepcopy(tpl),
                    sub_ctx,
                    f"{path}[#{idx}.{tpl_i}]",
                    depth + 1,
                )
                if value is not _REMOVE:
                    result.append(value)
    else:
        assert items is not None
        total = len(items)
        for idx, item in enumerate(items):
            sub_ctx = _make_loop_ctx(
                ctx, index=idx, total=total, item=item, as_name=as_name
            )
            for tpl_i, tpl in enumerate(template_elements):
                value = _eval_node(
                    copy.deepcopy(tpl),
                    sub_ctx,
                    f"{path}[#{idx}.{tpl_i}]",
                    depth + 1,
                )
                if value is not _REMOVE:
                    result.append(value)
    return result


def render_json(template_str: str, ctx: dict[str, Any]) -> str:
    """JSON 模式渲染：输入 JSON 字符串，输出 JSON 字符串。"""
    begin_render()
    try:
        template_str = normalize_request_shorthand(template_str or "")
        if not template_str:
            return ""
        try:
            tree = json.loads(template_str)
        except json.JSONDecodeError as e:
            raise TemplateRenderError(
                "json_parse_error",
                f"第 {e.lineno} 行第 {e.colno} 列：{friendly_json_error(e)}",
                original=e,
            ) from e

        result = _eval_node(tree, ctx, depth=0)
        if result is _REMOVE:
            # 顶层条件不满足，按 JSON null 输出
            return "null"
        # 用 dumps_safe 而非 json.dumps：faker 的 profile()/pydict() 等会返回
        # 嵌套 date/Decimal 的 dict，没有 default= 会直接 TypeError 500。
        # 与 engine._to_string 共用同一个兜底实现，别在这里另写一份。
        out = dumps_safe(result)
        if len(out) > _MAX_OUTPUT_CHARS:
            raise TemplateRenderError(
                "output_too_large",
                f"渲染输出超过上限 {_MAX_OUTPUT_CHARS} 字符",
            )
        return out
    finally:
        end_render()
