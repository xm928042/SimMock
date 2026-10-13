"""模板引擎专用异常。

TemplateRenderError 是所有渲染期错误的基类，承载：
- code：错误代码（template_syntax_error / undefined_variable / function_error 等）
- message：用户可读消息
- path：错误发生位置（在 JSON 模板里是 JSON Pointer 风格）
"""

from __future__ import annotations

import inspect
import json
import re
from typing import Any


# ---------------------------------------------------------------------------
# "变量未定义" 的中文文案
# ---------------------------------------------------------------------------
# 背景（2026-09-30 用户报）：响应模板写 ${vars.global.latest_user_id}，
# 实时预览直接甩出 CPython 原文 "'dict object' has no attribute 'global'"。
# 根因有两层：
#   1) 命名空间没保证 global 存在（见 context.build_default_context）
#   2) 文案直接插值 jinja2 的 e.message —— 那是引擎从 AttributeError
#      抄来的英文原文，违反"文案 vendor-neutral"的规矩。
#
# 判据说明（重要，勿改成字符串猜测）：
#   实测 jinja2 抛的 UndefinedError 在"命名空间缺失"与"键缺失"两种情况下
#   **完全无法区分**——类型、mro、属性、__cause__ 全都一致，差别只藏在
#   message 那句英文原文里。所以这里不碰 e.message，改为拿 (表达式, 上下文)
#   自己把变量链走一遍，用结构化结果判断缺的是哪一层。
#
# 沙箱与本模块的"取不到"必须保持同义：下划线开头的属性沙箱本来就禁，
# 走到那里会抛 SecurityError 而不会落到 undefined_variable 分支，故跳过
# 整条链、退回通用文案，避免把"安全拦截"误报成"变量没定义"。

# 受支持的 vars 子命名空间。**interface 与 global 是两个层级，不是新旧关系**：
#   interface —— 当前接口的变量（该接口的持久值 + 本次请求期捕获，本次优先）
#   global    —— 项目级变量（数据银行落库，跨接口共享）
# ⚠️ 这里列的是「保证存在」的集合，不是「只允许这些」：context.build_default_context
#    会原样保留调用方塞进来的其它子字典（自定义命名空间），所以将来加第三种层级
#    只需在此加一项 + context 的保证集合加一项，别处不用动。
# 2026-10-14：原 bank 改名 interface——三处必须同步（`context.build_default_context`
#    的保证集合、`routers/mock.py` 的 vars_ctx 键、本集合），漏一处的后果不对称：
#    本集合漏改 → `${vars.interface.x}` 未定义时被当"拼写错误"归因（丢掉"空桶 =
#    还没值、要去试一试"这条正解，把人指向错方向）。
_VARS_ROOTS = ("interface", "global")
# 已删除的旧命名空间：不再是受支持的 root（取不到值），但**仍然要认出它们**，
# 好把"请改写法"的提示给出来。只说"没有名为 x 的变量"会让人去查捕获规则，
# 而真正的问题是命名空间写错了 —— 那是拿一个错方向去排查。
# 2026-10-13：project 已删除、统一到 global。
# 2026-10-14：bank 已改名 interface —— 它**暂时也不在此列**，所以 `${vars.bank.x}`
#    走的是下面「命名空间不存在」那支（文案里已指向 vars.interface）。要给它
#    "已改名、请改用 interface"的专用指路，需把 "bank" 加进来 + 一张
#    `_LEGACY_ROOTS → 新名` 映射表（今天 :170 的文案是写死 project→global 的，
#    直接加 "bank" 会把它指错成 global）。本 task 不做，归 Task 12。
_LEGACY_ROOTS = ("project",)

# 变量名在文案里的最大展示长度：够看清拼写错误，又不至于整页倾倒
_MAX_HINT_CHARS = 80

# 变量链：a.b.c / a['b'].c / a.b[0]
_CHAIN_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:(?:\.[A-Za-z_][A-Za-z0-9_]*)|(?:\[[^\[\]]*\]))*"
)
_BRACKET_RE = re.compile(r"^\[(['\"])(?P<key>.*?)\1\]$", re.S)

_NO_VALUE = object()  # 变量链回溯的"取不到"哨兵（区别于值本身就是 None）


def _split_chain(raw: str) -> list[str]:
    """把 'a.b[\'c\'].d' 拆成 ['a','b','c','d']；无法静态确定的段直接放弃。"""
    out: list[str] = []
    for tok in re.split(r"\.", raw):
        tok = tok.strip()
        if not tok:
            return []
        if tok.startswith("["):
            m = _BRACKET_RE.match(tok)
            if not m:
                return []  # 动态下标（如 [i]）静态不可知，整条链弃用
            out.append(m.group("key"))
        else:
            out.append(tok)
    return out


def _segment_value(obj: Any, key: str) -> Any:
    """取 obj 上 key 的值；取不到返回 _NO_VALUE。

    非 dict 对象一律用 ``inspect.getattr_static`` —— 它只查类字典与实例
    ``__dict__``，**不触发 property / 描述符**。用普通 getattr 会在"给变量
    链找错"这种纯诊断路径上执行用户代码的属性 getter，副作用不可接受
    （ctx 里就有 _RequestNs 这种带活属性的对象）。
    """
    if isinstance(obj, dict):
        try:
            return obj[key]
        except Exception:  # noqa: BLE001 —— 取不到就是取不到
            return _NO_VALUE
    try:
        return inspect.getattr_static(obj, key)
    except AttributeError:
        return _NO_VALUE
    except Exception:  # noqa: BLE001 —— 畸形对象不许把诊断路径带崩
        return _NO_VALUE


def _first_bad_segment(ctx: dict[str, Any], chain: list[str]) -> int | None:
    """把变量链在 ctx 上走一遍，返回第一段取不到的下标；全通返回 None。"""
    cur: Any = ctx
    for idx, seg in enumerate(chain):
        if seg.startswith("_"):
            return None  # 沙箱禁的属性，交给上层按 SecurityError 归因
        nxt = _segment_value(cur, seg)
        if nxt is _NO_VALUE:
            return idx
        cur = nxt
    return None


def _namespace_state(ctx: dict[str, Any], ns: str) -> str:
    """vars 下某个命名空间的状态：missing / empty / filled。"""
    root = ctx.get("vars")
    if not isinstance(root, dict) or ns not in root:
        return "missing"
    sub = root[ns]
    if not isinstance(sub, dict) or not sub:
        return "empty"
    return "filled"


def friendly_undefined_error(expr: str, ctx: dict[str, Any] | None) -> str:
    """把 jinja2 的 UndefinedError 换成点名到变量的纯中文文案。

    绝不插值 e.message（那是 CPython 英文原文）。分类依据是 (expr, ctx)
    的结构化回溯，见模块顶部注释。
    """
    ctx = ctx if isinstance(ctx, dict) else {}
    chain: list[str] = []
    bad: int | None = None
    for m in _CHAIN_RE.finditer(expr or ""):
        cand = _split_chain(m.group(0))
        if not cand:
            continue
        bad_at = _first_bad_segment(ctx, cand)
        if bad_at is not None:
            chain, bad = cand, bad_at
            break

    # 连一条变量链都识别不出来（或全通）：通用兜底，只报表达式本身
    if not chain or bad is None:
        return (
            f"变量未定义：{_expr_hint(expr)}。"
            "实时预览用的是一份示例请求，请确认变量名拼写正确、"
            "且在当前请求里确实存在。"
        )

    path = ".".join(chain)
    if len(path) > _MAX_HINT_CHARS:
        path = path[:_MAX_HINT_CHARS] + "…"
    if not chain[0] == "vars":
        return (
            f"变量未定义：{path}。"
            "实时预览用的是一份示例请求，请确认变量名拼写正确、"
            "且在当前请求里确实存在。"
        )

    # 缺的就是命名空间本身（vars / vars.interface / vars.global）
    if bad <= 1:
        ns = chain[1] if bad == 1 and len(chain) > 1 else ""
        where = f"vars.{ns}" if ns else "vars"
        # 已删除的旧命名空间（project）整体不存在，点「试一试」也修不好，
        # 药方是改写命名空间而非去跑前置步骤。
        # ⚠️ 只对 _LEGACY_ROOTS 给这句：自定义命名空间缺失不是「被合并」，
        #    给合并药方会把人指向错误的方向（它该做的是先定义这个命名空间）。
        if ns and ns in _LEGACY_ROOTS:
            return (
                f"变量未定义：{where} 已删除，统一为 vars.global（2026-10-13 起旧写法停止支持）。"
                f"请把 ${{{where}.x}} 改成 ${{vars.global.x}} 再试。"
            )
        if ns and ns not in _VARS_ROOTS:
            # ⚠️ 这段是**硬编码**的（不从 _VARS_ROOTS 派生）：命名空间改名时
            #    必须同步改这里，否则用户被告知一个已经不存在的写法。
            return (
                f"变量未定义：{where} 命名空间不存在。"
                "受支持的是 vars.interface（当前接口的变量：本接口的持久值 + "
                "本次请求期捕获）与 vars.global（项目级变量）；"
                "自定义命名空间需要调用方显式塞进上下文才能用。"
            )
        return (
            f"变量未定义：{where} 命名空间里没有任何变量。"
            "实时预览不跑前置步骤，要「试一试 → 测试发送」后才有值。"
        )

    # 命名空间里有东西，只是没这个键
    ns = chain[1] if chain[1] in _VARS_ROOTS else ""
    # 旧命名空间在链中断开时（bad > 1），上面的 bad<=1 分支没接住它。
    # 这里补一刀：仍然给"请改写法"，别让人顺着"捕获规则没命中"白查。
    if not ns and chain[1] in _LEGACY_ROOTS:
        return (
            f"变量未定义：vars.{chain[1]} 已删除，统一为 vars.global"
            f"（2026-10-12 起旧写法停止支持）。"
            f"请把 ${{vars.{chain[1]}.x}} 改成 ${{vars.global.x}} 再试。"
        )
    if ns and _namespace_state(ctx, ns) == "empty":
        # 空 dict 与"键缺失"在用户看来都是取不到值，但归因完全不同：
        # 空 = 前置步骤还没跑（或没捕获到任何东西），不是拼错。
        return (
            f"变量未定义：{path}。"
            "实时预览不跑前置步骤，要「试一试 → 测试发送」后才有值。"
        )
    where = f"vars.{ns}" if ns else "vars"
    leaf = _expr_hint(chain[-1])
    return (
        f"变量未定义：{where} 里没有名为「{leaf}」的变量"
        "——可能是变量名拼错了，或捕获规则没有命中。"
    )


def _expr_hint(expr: str) -> str:
    """给变量链/表达式一个可读的短提示（截断防整页倾倒）。"""
    text = (expr or "").strip().replace("\n", " ")
    return text if len(text) <= _MAX_HINT_CHARS else text[:_MAX_HINT_CHARS] + "…"


# 常见 JSON 解析错误（Python json.JSONDecodeError.msg）→ 中文提示。
# 没命中就原样回退 e.msg，至少不会再把英文裸抛给用户。
_JSON_ERR_CN: dict[str, str] = {
    "Expecting value": "缺少有效的 JSON 值（可能多了逗号、漏写内容或写了非法字符）",
    "Expecting property name enclosed in double quotes": "属性名必须用双引号包裹",
    "Expecting ',' delimiter": "缺少逗号分隔符",
    "Expecting ':' delimiter": "缺少冒号",
    "Extra data": "JSON 结束后还有多余内容",
    "Unterminated string starting at": "字符串未闭合",
    "Invalid control character": "字符串中含有非法控制字符",
    r"Invalid \escape": "非法的转义字符",
    "No JSON object could be decoded": "无法解析为 JSON 对象",
}


def friendly_json_error(e: json.JSONDecodeError) -> str:
    """把 Python 的英文 JSON 解析错误翻成对用户友好的中文描述（不含行号）。

    行/列由调用方自行放到 issue.line / issue.column 字段，避免消息里重复。
    """
    msg = e.msg or ""
    cn = _JSON_ERR_CN.get(msg)
    if not cn:
        for k, v in _JSON_ERR_CN.items():
            if msg.startswith(k):
                cn = v
                break
    return cn or msg or "JSON 格式错误"


class TemplateRenderError(Exception):
    """模板渲染失败。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        path: str | None = None,
        original: Exception | None = None,
    ):
        self.code = code
        self.message = message
        self.path = path
        self.original = original
        super().__init__(message)

    def to_dict(self) -> dict[str, str | None]:
        """转字典，方便 mock 路由直接序列化成 500 响应体。"""
        return {
            "error": "template_render_failed",
            "code": self.code,
            "message": self.message,
            "path": self.path,
        }
