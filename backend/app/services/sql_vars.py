"""SQL 变量引用的掩码 / 绑定计划。

数据银行 SQL（db_query / db_write 的 sql_text）里的 ``${vars.global.*}`` /
``${vars.interface.*}`` 引用在本模块做**计划**（plan）：

1. ``plan_sql_vars``：解析每个引用为**原生值**（供参数绑定），并把原文里的
   span 换成 ``__simmock_v{N}__`` token（供写闸门掩码 + 第四遍绑定替换）。
   值只走 ``bind_sql_params(var_values=...)`` 的驱动转义，**永不拼进 SQL 文本**。
2. ``assert_refs_placement``：保存期 lint —— 只判「引用在不在字面量/注释里 +
   表达式是否合法」，不解析值（``vars.interface.*`` 不因缺 api 上下文被拒）。
3. ``mask_refs``：只掩码不解析值；保存期闸门用（placement 通过后调用）。

单一真源纪律：
占位符扫描**复用** ``app.template.engine.scan_placeholders_ex``（真引用经
  ``var_refs.scan_refs_ex``；``$${`` 转义的 3 字符前缀与 full span 恢复直接调
  引擎——对 suffix ``sql[start+1:]`` 取「起点为 0 且 end>2」的第一个真实 span，
  即转义体本体。实测后缀扫描在「两个转义并存」时会把前一个 full body 求成
  「从 2 开始」的合法 span，按此判据天然排除；嵌套 ``$${${...}}``、重叠窗口、
  未闭合的回归见 tests/test_sql_vars.py。不手写第二份括号配对——第二份词法器
  是本仓库的既知缺陷源）。
字面量/注释判定**复用** ``step_runner._lex_sql``（懒 import，避免与本模块
  的反向依赖成环——step_runner 需要 plan_sql_vars）。
值解析**复用** ``var_refs.resolve_ref_values``。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.errors import AppError, ErrorCode
from app.services import var_refs
from app.template.engine import scan_placeholders_ex

#: 掩码 token 前缀：只含标识符字符，SQL 里不可能与用户标识符冲突出语义
#: （风险：用户**手写**同名标识符会被第四遍替换成参数占位——理论上存在、
#: 现实里 ``__simmock_`` 前缀撞名概率可忽略；裁决记为 defer 项）。
_TOKEN_FMT = "__simmock_v{0}__"

_TOKEN_RE = re.compile(_TOKEN_FMT.format(r"\d+"))


@dataclass
class SqlVarPlan:
    """plan_sql_vars 的产物。

    masked   原文里每个 span（含 ``$${`` 转义的全 span）换成 token 后的 SQL。
    values   {token: 原生值}；转义 span 的值是字面量文本（``${...}``）。
    has_refs 是否存在任何 span（含转义）。
    """

    masked: str
    values: dict[str, Any] = field(default_factory=dict)
    has_refs: bool = False


def _lex(sql: str, db_type: str | None):
    """单一真源词法器（懒 import：step_runner 反向依赖本模块的 plan_sql_vars）。"""
    from app.services.step_runner import _lex_sql

    return _lex_sql(sql, db_type)


def _in_code(sql: str, start: int, end: int, db_type: str | None) -> bool:
    """span 是否完整落在某个代码区段（字面量/注释之外）。"""
    lex = _lex(sql, db_type)
    for s, e in lex.code_spans:
        if s <= start and end <= e:
            return True
    return False


def _reject(code_key: str, p1: str) -> AppError:
    """三类键共用同一个出口：中文模板与 params 槽位逐条对齐（i18n 守卫盯）。"""
    if code_key == "errors.varRefs.inLiteral":
        return AppError(
            ErrorCode.BAD_REQUEST,
            f"变量引用 {p1} 不能写在字符串字面量或注释里，请把它移到 SQL 代码位置",
            key="errors.varRefs.inLiteral",
            params={"p1": str(p1)},
        )
    if code_key == "errors.varRefs.nonScalar":
        return AppError(
            ErrorCode.BAD_REQUEST,
            f"变量 {p1} 的值是对象/数组，无法绑定进 SQL，请引用标量字段",
            key="errors.varRefs.nonScalar",
            params={"p1": str(p1)},
        )
    return AppError(
        ErrorCode.BAD_REQUEST,
        "变量引用未定义或无法解析：{}（请检查变量名，或改用 vars.global.* 项目级变量）".format(p1),
        key="errors.varRefs.undefined",
        params={"p1": str(p1)},
    )


def _full_escape_span(sql: str, start: int, end: int) -> tuple[int, int] | None:
    """恢复 ``$${`` 转义的**全 span**：对 suffix 调同一台引擎扫描器。

    ``scan_placeholders_ex`` 只把 ``$${`` 三个字符标成 ``expr is None``；真实的
    转义体延伸到配对 ``}``。对 ``sql[start+1:]`` 重新扫描：suffix 恒以 ``${``
    开头（``$${`` 去掉第一个 ``$``），**转义体本体**就是从 suffix 下标 0 打开的
    那个占位符；取**第一个真实 span**（full_end = start+1+e 必须 > start+3）。
    体未闭合时引擎重扫产出的 span 起点必 > 0（实测形态），此时按裁决归
    bad_expr（返回 None）——绝不 fallback 手写括号配对（第二份词法器是本仓库
    的既知缺陷源）。嵌套 ``$${${...}}``、双转义重叠窗口的回归见
    tests/test_sql_vars.py。
    """
    spans, truncated = scan_placeholders_ex(sql[start + 1:])
    if truncated:
        return None
    for s, e, expr in spans:
        if expr is None:
            continue
        if s == 0 and e > 2:
            return start, start + 1 + e
        break
    return None


def _scan_plan_spans(
    sql: str,
) -> tuple[list[tuple[int, int, str | None]], list[str], bool]:
    """扫描出「计划 span」列表：真引用 + ``$${`` 转义的全 span。

        返回 (spans, bad_expr, truncated)；spans 元素为 (start, end, expr_or_None)：
        expr is None 的条目是转义（全 span）；绑定值是 ``sql[start+1:end]``
          （``${...}`` 字面量）——与引擎渲染语义（丢第一个 ``$``）同源。
        其它条目 expr 是引用表达式原文。
        bad_expr：非法表达式 / 转义未闭合。
    """
    raw, truncated = var_refs.scan_refs_ex(sql)
    esc_raw, esc_truncated = scan_placeholders_ex(sql)
    truncated = truncated or esc_truncated
    # scan_refs_ex 只报真引用；$${ 转义被它跳过（引擎口径：转义不是引用）。
    # 转义要单独恢复：对原文调引擎扫描器拿三字符前缀 span，逐个恢复全 span。
    escape_spans: list[tuple[int, int]] = []
    bad: list[str] = []
    for start, end, expr in esc_raw:
        if expr is not None:
            continue
        full = _full_escape_span(sql, start, end)
        if full is None:
            # 转义体未闭合 / 嵌套无本体 span：bad_expr 点名（p1 回退取 suffix 里
            # 引擎能给出的第一个表达式原文；给不出就用前缀本身）。
            sub, _sub_truncated = scan_placeholders_ex(sql[start + 1:])
            first = next((x for x in sub if x[2] is not None), None)
            bad.append(first[2].strip() if first and first[2] else sql[start:start + 3])
            continue
        fs, fe = full
        # 转义体**一律**按字面量绑定（裁决 16）：绑定值 = sql[start+1:full_end]
        # （如 `${vars.global.delete}`），不解析、不校验内部表达式 —— 与引擎
        # 渲染语义同源（丢第一个 $，其余原样），关键字样的 body 被 token 掩在
        # 闸门之外，这正是恢复 full span 的目的。
        escape_spans.append((fs, fe))
    spans: list[tuple[int, int, str | None]] = [
        (fs, fe, None) for fs, fe in escape_spans]
    for ref in raw:
        rs, re = ref.start, ref.end
        # 原文扫描会把 ``$${${...}}`` 的内层 `${...}` 另报成真引用；它落在
        # suffix 扫描恢复的转义全 span 内，属于转义体字面值，不能另成 token。
        if any(fs <= rs and re <= fe for fs, fe in escape_spans):
            continue
        # 部分重叠说明两套引擎口径给出的边界互相打架：按裁决归 bad_expr，
        # 绝不手写括号配对去猜谁更对。
        if any(rs < fe and re > fs for fs, fe in escape_spans):
            bad.append(str(ref.expr).strip() if ref.expr else sql[rs:re])
            continue
        spans.append((rs, re, ref.expr))
    spans.sort(key=lambda t: t[0])
    for (ps, pe, _pexpr), (cs, ce, cexpr) in zip(spans, spans[1:]):
        if cs < pe:
            bad.append(str(cexpr).strip() if cexpr else sql[cs + 1:ce])
    return spans, bad, truncated


def plan_sql_vars(
    sql: str,
    vars_ctx: dict[str, dict[str, Any]] | None,
    *,
    db_type: str | None = None,
    api_id: int | None = None,
) -> SqlVarPlan:
    """把 SQL 里的变量引用解析成绑定计划（掩码 + 原生值）。

    - 无引用 → ``masked=sql, values={}, has_refs=False``。
    - 有引用 → 每个 span（含 ``$${`` 全 span）换成 ``__simmock_v{N}__``；
      ``values[token]=原生值``（转义 span 的值是字面量文本）。
    - 引用在字面量/注释里 → 400 ``errors.varRefs.inLiteral``（转义同样适用）。
    - 值是 dict/list → 400 ``errors.varRefs.nonScalar``。
    - 缺失/非法/截断 → 400 ``errors.varRefs.undefined``（p1 三档回退）。
    - ``api_id is None`` 且存在 interface 引用 → 400
      ``errors.varRefs.interfaceNeedsApi``（可操作文案，p1=引用原文）。
      ``api_id`` 有值时 ``vars_ctx`` 必须已含该接口的 interface 桶（调用方
      ``load_bank_vars`` 负责装载）。
    - ``db_type`` 透传 ``_lex_sql``（None = MySQL 保存期口径）。
    """
    ctx: dict[str, dict[str, Any]] = vars_ctx or {"global": {}, "interface": {}}
    spans, bad_expr, truncated = _scan_plan_spans(sql or "")
    if truncated:
        raise _reject("errors.varRefs.undefined", "…")
    if bad_expr:
        raise _reject("errors.varRefs.undefined", bad_expr[0])

    # 位置先行：位置错了谈不上值（两类缺陷并存时 inLiteral 先报）。
    for start, end, expr in spans:
        if not _in_code(sql, start, end, db_type):
            name = expr if expr is not None else sql[start + 1:end]
            raise _reject("errors.varRefs.inLiteral", str(name).strip())

    # interface 引用必须有 api 上下文（可操作 400，不静默当 global）。
    for start, end, expr in spans:
        if expr is None:
            continue
        validated = var_refs.validate_ref(expr)
        if validated is not None and validated[0] == "interface" and api_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "请求里引用了接口级变量 {}，但本次调用没有接口上下文；"
                "请从接口编辑器打开本操作，或改用 vars.global.* 项目级变量".format(
                    expr.strip()),
                key="errors.varRefs.interfaceNeedsApi",
                params={"p1": str(expr.strip())},
            )

    if not spans:
        return SqlVarPlan(masked=sql, values={}, has_refs=False)

    # 值解析：真引用逐 span 走 resolve_ref_values（单一实现）；转义 span 的
    # 值是字面量文本。token 序号按**原文顺序**分配（与 _full_escape_span 的
    # 双转义回归断言逐字对应）；掩码用逆序替换（位置不扰动）。
    values: dict[str, Any] = {}
    masked = sql
    total = len(spans)
    # 逆序替换不扰动位置；token 序号按原文顺序（total-1-逆序步数）。
    for rev_idx, (start, end, expr) in enumerate(reversed(spans)):
        token = _TOKEN_FMT.format(total - 1 - rev_idx)
        if expr is None:
            values[token] = sql[start + 1:end]
        else:
            pairs, missing, bad2, tr2 = var_refs.resolve_ref_values(sql[start:end], ctx)
            if tr2 or missing or bad2:
                first = (
                    missing[0] if missing
                    else (bad2[0] if bad2 else "…")
                )
                raise _reject("errors.varRefs.undefined", first)
            _ref, value = pairs[0]
            if isinstance(value, (dict, list)):
                raise _reject(
                    "errors.varRefs.nonScalar", str(expr).strip())
            values[token] = value
        masked = masked[:start] + token + masked[end:]
    return SqlVarPlan(masked=masked, values=values, has_refs=True)


def assert_refs_placement(sql: str) -> None:
    """保存期 lint：引用必须在代码区段且表达式合法；不解析值。

    ``vars.interface.*`` 在保存期**不**因缺 api 上下文报错（保存期没有 api
    上下文可用；运行期 ``plan_sql_vars`` 会点名）。非法表达式（``${request.*}``
    等非 vars 命名空间）/ 截断在这里同样 400 —— bad_expr 拖到运行期才报，
    会出现「保存成功、一跑就炸」；``scan_refs_ex`` 只产出 ``${...}`` span、
    不做命名空间校验（校验在 ``validate_ref``），所以这里要显式过一遍。
    """
    spans, bad_expr, truncated = _scan_plan_spans(sql or "")
    if truncated:
        raise _reject("errors.varRefs.undefined", "…")
    if bad_expr:
        raise _reject("errors.varRefs.undefined", bad_expr[0])
    for start, end, expr in spans:
        if expr is not None and var_refs.validate_ref(expr) is None:
            raise _reject("errors.varRefs.undefined", expr.strip())
        if not _in_code(sql, start, end, None):
            name = expr if expr is not None else sql[start + 1:end]
            raise _reject("errors.varRefs.inLiteral", str(name).strip())


def mask_refs(sql: str, *, db_type: str | None = None) -> str:
    """只掩码、不解析值（保存期闸门用；placement 通过后调用）。

    与 ``plan_sql_vars`` 共用同一份 span 扫描与 token 编号，只是不做值解析、
    不做 interface/api 检查（保存期没有 api 上下文，不能误拒）。
    """
    spans, bad_expr, truncated = _scan_plan_spans(sql or "")
    if truncated:
        raise _reject("errors.varRefs.undefined", "…")
    if bad_expr:
        raise _reject("errors.varRefs.undefined", bad_expr[0])
    if not spans:
        return sql
    for start, end, _expr in spans:
        if not _in_code(sql, start, end, db_type):
            name = _expr if _expr is not None else sql[start + 1:end]
            raise _reject("errors.varRefs.inLiteral", str(name).strip())
    masked = sql
    for i, (start, end, _expr) in enumerate(reversed(spans)):
        masked = masked[:start] + _TOKEN_FMT.format(len(spans) - 1 - i) + masked[end:]
    return masked


def vars_digest(values: dict[str, Any]) -> str:
    """变量值摘要（写确认票据的 ``vars:`` 维度）：按 token 排序后 JSON sha256。"""
    blob = json.dumps(values, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]
