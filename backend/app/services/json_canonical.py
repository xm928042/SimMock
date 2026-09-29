"""零缩进规范 JSON 文本 ``T``（规格 §3）。

为什么需要它：预览树渲染的文字（零缩进）就是用户点选/拖选的对象，而真实 mock 渲染
路径上正则必须跑在**同一段文字**上。JsonTreeView 的缩进是 CSS 不是文字（实测每行
textContent 无前导空格），所以 ``T`` 必须是**零缩进**版 —— 带缩进会让跨行选区不再是 ``T``
的子串，据此合成的正则会静默不匹配。

两条不可让步的约束：

1. **数字必须与 JS 逐字一致**。Python ``json.dumps`` 与 JS ``String(v)`` 实测有 6 类
   分歧（``1.0``→``1`` / ``-0.0``→``0`` / ``1e-7``→``1e-7``（Python 给 ``1e-07``）/
   ``1e16`` JS 不转科学计数 Python 转 / ``1e-5`` JS 给 ``0.00001`` Python 给
   ``1e-05`` / 超 2^53 的整数 JS 走 double 圆整）。所以数字走
   :func:`js_number`（ECMA-262 ``Number::toString``），已对拍 4011 个随机 double
   零分歧。

2. **版式与转义与 ``json.dumps(ensure_ascii=False, indent=0)`` 逐行一致**（实测与前端树
   渲染一致）。字符串直接复用 ``json.dumps(v, ensure_ascii=False)`` —— 它对非 ASCII
   不转义，与 JS ``JSON.stringify`` 一致。

**非有限值**（``1e400`` / ``NaN``）沿用 JsonTreeView 的渲染字面量而不是 ``null``：
``JSON.stringify(Infinity)`` 是 ``null`` 但树刻意渲染成 ``1e400``（规格 §9 第 ① 条）。
它们是**非法 JSON 语法**，所以「不动点」性质只对有限值成立。

**``bytes`` 按 UTF-8 解码，且必须与 Pydantic 同规则**（2026-09-30）：db 结果过 wire 时
Pydantic 用 ``model_dump(mode="json")``，它把 ``bytes`` **按 UTF-8 解码**成字符串，
而前端的 ``T`` 是从**wire 上的 result** 算出来的 —— 前端看到的就是解码后的字符串。
这里若不显式处理 ``bytes``，它会落进通用兜底产出 ``str(bytes)``（即 ``b'abc'``），
于是**两边的 ``T`` 分叉**：树里显示 ``"abc"``、真捕获交出 ``"b'abc'"``。
这不是显示难看，是**捕获内容错误**。所以这里也按 UTF-8 解，两边自动一致
（绝不能改成 base64 或 repr —— 那只会让分叉继续存在）。

非法 UTF-8（如 ``b"\\xff\\xfe"``）抛 :class:`CanonicalTextError`：Pydantic 在更早的
序列化期就会先抛（既有行为，本次不动响应契约），而「退化成 ``str(bytes)`` 出一个
静默不匹配的 repr」是更坏的结果。调用方 ``capture_values`` 把它转成
``AppError(BAD_REQUEST)``，所以**不构成 500 逃逸**。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

# 与 JsonTreeView.vue 的渲染约定一致（见模块 docstring）
_INF_LITERAL = "1e400"
_NEG_INF_LITERAL = "-1e400"
_NAN_LITERAL = "NaN"


class CanonicalTextError(ValueError):
    """``T`` 无法在**不撒谎**的前提下产出。

    与 :func:`_scalar_text` 的「不认识的类型退化成 ``str(v)``」兜底不同，这里是
    「兜底本身就是错的」：把非法 UTF-8 的 ``bytes`` 写成 ``str(bytes)`` 会得到一段
    看着像值、其实永远匹配不上的 repr 串。它必须被调用方接住转成 4xx
    （``step_runner.capture_values`` 就是这么做的），绝不能一路逃成 500。
    """


def _digits_exp(x: float) -> tuple[str, int, int]:
    """最短可回环十进制的 ``(数字串, 位数 k, 十进制指数 n)``，值 = ``0.s × 10^n``。

    ``repr(x)`` 就是 Python 侧的**最短可回环**十进制，与 V8 用的「最短能唯一
    回环到该 double 的十进制」是同一条判据。少数双解平局上两者可能选不同的那一个
    （规格 §3.4 的「已知残留风险」），随机 4011 个 double 未碰到。
    """
    _, digits, exp = Decimal(repr(x)).as_tuple()
    digits = list(digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    while len(digits) > 1 and digits[0] == 0:
        digits.pop(0)
    s = "".join(map(str, digits))
    return s, len(s), len(s) + exp


def js_number(x: float) -> str:
    """ECMA-262 ``Number::toString``。与 JS ``String(v)`` 逐字一致（已对拍验证）。

    指数阈值是 **JS 的那一侧**，不是 Python 的：
      - 定点下界：``n > -6``（即 ``|v| >= 1e-6``）才写定点，之下转科学计数。
        Python 的 ``repr`` 下界是 ``1e-4`` —— ``1e-5`` 在两边不同。
      - 定点上界：``n <= 21``。Python ``json.dumps`` 是 ``1e16`` 就转科学计数，
        JS 要到 ``1e21`` 才转 —— ``1e16`` 在两边不同。
    """
    if x != x:
        return _NAN_LITERAL
    if x == float("inf"):
        return _INF_LITERAL
    if x == float("-inf"):
        return _NEG_INF_LITERAL
    if x == 0:
        return "0"                      # -0.0 也归这里（JS String(-0) === "0"）
    neg = x < 0
    if neg:
        x = -x
    s, k, n = _digits_exp(x)
    if k <= n <= 21:
        out = s + "0" * (n - k)
    elif 0 < n <= 21:
        out = s[:n] + "." + s[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + s
    elif k == 1:
        out = s + "e" + ("+" if n - 1 >= 0 else "-") + str(abs(n - 1))
    else:
        out = s[0] + "." + s[1:] + "e" + ("+" if n - 1 >= 0 else "-") + str(abs(n - 1))
    return "-" + out if neg else out


def _scalar_text(v: Any) -> str:
    """把标量渲染成 ``T`` 里的一段文字。

    刻意**不抛异常** —— 这段文字是正则的匹配对象，让它抛 ``TypeError`` 就是 500 逃逸
    （规格 §11）。不认识的类型退化成 ``str(v)``，宁可给出一段不精确的文字，也不要
    整条预览取不到。

    **唯一的例外是 ``bytes``**：``str(bytes)`` 产出的 repr 串不是「不精确」而是
    **错的**（前端那边按 UTF-8 解出来的），所以它抛 :class:`CanonicalTextError`，
    由调用方转成 4xx —— 既不 500 逃逸，也不落进兜底。
    """
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, str):
        # ensure_ascii=False：JS JSON.stringify 对非 ASCII 不转义
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, int):
        return js_number(float(v))    # 整数先过 double：JS 的 Number 只有 53 位尾数
    if isinstance(v, float):
        return js_number(v)
    if isinstance(v, Decimal):
        # 实测 Pydantic 把 Decimal 序列化成 JSON **字符串**，正常路径到不了这里；
        # 显式处理是为了脏数据/直接调用时不抛 TypeError。
        return json.dumps(str(v), ensure_ascii=False)
    if isinstance(v, (bytes, bytearray)):
        # MySQL 的 VARBINARY / BLOB 列会被驱动取成 Python bytes（实测）。
        # **必须按 UTF-8 解码**（与 Pydantic model_dump(mode="json") 同一规则），
        # 否则落进下面的 str(bytes) 兜底 → "b'abc'"，而前端树里显示的是 "abc"，
        # 两边的 T 分叉、捕获内容就错了。见模块 docstring。
        return json.dumps(_decode_bytes(v), ensure_ascii=False)
    return json.dumps(str(v), ensure_ascii=False)


def _decode_bytes(v: bytes | bytearray) -> str:
    """``bytes`` → ``str``，规则与 Pydantic 一致：严格 UTF-8，失败就点名报错。

    严格是刻意的：Pydantic 用的是 ``errors="strict"``，``b"\\xff\\xfe"`` 在**更早的
    序列化期**就会抛 ``PydanticSerializationError``（既有行为，本次不改响应契约）。
    这里若改成 ``errors="replace"`` 之类的宽容解码，就等于在这条路上单独造一个
    Pydantic 不会产生的值 —— 又是分叉。所以失败就抛，由调用方转 4xx。
    """
    try:
        return bytes(v).decode("utf-8")
    except UnicodeDecodeError as e:
        raise CanonicalTextError(
            "结果里有一段二进制数据不是合法 UTF-8 文本，没法转成可匹配的文本"
            f"（第 {e.start} 个字节起：{e.reason}）"
            "；把该列改成文本类型（如 VARCHAR / TEXT）后重试"
        ) from e


def _render(obj: Any) -> str:
    """递归渲染：每项一行、``",\\n"`` 分隔、**缩进恒为空串**。"""
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        items = [f"{json.dumps(str(k), ensure_ascii=False)}: {_render(v)}"
                 for k, v in obj.items()]
        return "{\n" + ",\n".join(items) + "\n}"
    if isinstance(obj, (list, tuple)):
        if not obj:
            return "[]"
        return "[\n" + ",\n".join(_render(v) for v in obj) + "\n]"
    return _scalar_text(obj)


def canonical_text(obj: Any) -> str:
    """产出零缩进规范 JSON 文本 ``T``。

    ``T`` 的定义（规格 §3.1）：**零缩进**的规范 JSON 文本，每项一行、键后 ``": "``、
    行尾 ``,``、**无任何前导缩进**、空容器写作 ``{}`` / ``[]``。
    """
    return _render(obj)
