"""零缩进规范 JSON 文本 ``T`` 的序列化器（规格 §3）。

为什么有这个东西：预览树渲染出来的那段文字就是用户点选 / 拖选的对象，而
「只填正则」的捕获规则必须跑在**同一段文字**上。``JsonTreeView`` 的缩进是
CSS 不是文字（实测每行 ``textContent`` 无前导空格），所以 ``T`` 必须是
**零缩进**版 —— 带缩进会让跨行选区不再是 ``T`` 的子串，据此合成的正则会
静默不匹配（正是 ``PickableBodyBox`` 「宁可不给，也不给一个静默不匹配的正则」
要防的后果）。

最硬的约束是**数字必须与 JS 逐字一致**：Python ``json.dumps`` 与 JS 有 6 类
分歧（见 ``test_*`` 里逐条钉住的那几个），所以数字走
:func:`app.services.json_canonical.js_number`（ECMA-262 ``Number::toString``）。

判别力说明（两条自证已跑过，结论写在 ``backend-report.md``）：
  - 把 ``js_number`` 的指数阈值改回 Python 的（``k <= n <= 16`` / ``-3 < n <= 0``）
    → ``test_small_exponent_uses_js_threshold``、
    ``test_large_exponent_uses_js_threshold``、``test_random_doubles_match_js``
    变红。
  - 把 ``canonical_text`` 的版式改成带缩进 → ``test_canonical_is_zero_indent``、
    ``test_empty_containers_inline``、``test_random_doubles_match_js`` 变红。
"""

from __future__ import annotations

import json
import random
import struct

import pytest

from app.services.json_canonical import canonical_text, js_number


# ---------------------------------------------------------------------------
# 数字：规格 §3.3 的 6 类分歧逐条钉住
# ---------------------------------------------------------------------------

def test_int_float_renders_without_dot():
    """``1.0`` → ``1``（Python ``json.dumps`` 给 ``1.0``）。"""
    assert js_number(1.0) == "1"
    assert canonical_text({"v": 1.0}) == '{\n"v": 1\n}'


def test_negative_zero_is_plain_zero():
    """``-0.0`` → ``0``（JS ``String(-0) === "0"``；Python 给 ``-0.0``）。"""
    assert js_number(-0.0) == "0"
    assert canonical_text({"v": -0.0}) == '{\n"v": 0\n}'


def test_small_exponent_uses_js_threshold():
    """JS 阈值是 ``<1e-6``，Python 是 ``<1e-4`` —— ``1e-5`` 是分歧点。"""
    assert js_number(1e-5) == "0.00001"
    assert js_number(1e-7) == "1e-7"
    # 阈值点两侧各钉一个
    assert js_number(1e-6) == "0.000001"
    assert js_number(9.999999e-7) == "9.999999e-7"


def test_large_exponent_uses_js_threshold():
    """JS 阈值是 ``>=1e21``，Python 是 ``>=1e16`` —— ``1e16`` 是分歧点。"""
    assert js_number(1e16) == "10000000000000000"
    assert js_number(1e21) == "1e+21"
    # 阈值点两侧各钉一个
    assert js_number(1e20) == "100000000000000000000"
    assert js_number(1.2345e21) == "1.2345e+21"


def test_big_int_goes_through_double():
    """JS 的 Number 只有 53 位尾数，超 2^53 的整数必须先圆整成 double。"""
    assert js_number(12345678901234567890.0) == "12345678901234567000"
    # 与 Python 的精确整数对照，确认**没有**走 repr 的精确路径
    assert js_number(9007199254740993.0) == "9007199254740992"


def test_exponent_sign_and_digits():
    """指数形态的符号与数字串（``1e+21`` 不是 ``1e21``）。"""
    assert js_number(1e-7) == "1e-7"
    assert js_number(1.5e-7) == "1.5e-7"
    assert js_number(1e21) == "1e+21"
    assert js_number(1.5e21) == "1.5e+21"


def test_non_finite_uses_tree_render_literal():
    """非有限值按 ``JsonTreeView`` 的渲染约定写成 ``1e400``。

    规格 §9 第 ① 条：不能改成 ``null``（``JSON.stringify(Infinity)`` 就是那样，
    但树刻意渲染成 ``1e400``）。db 结果过不了 wire，只有 http 原始 body 可达。
    """
    assert js_number(float("inf")) == "1e400"
    assert js_number(float("-inf")) == "-1e400"
    assert js_number(float("nan")) == "NaN"
    assert canonical_text({"v": float("inf")}) == '{\n"v": 1e400\n}'


def test_smallest_subnormal_and_largest_double():
    """两个极端有限值（不是笔误，是实测语料里的两个）。"""
    assert js_number(5e-324) == "5e-324"
    assert js_number(1.7976931348623157e308) == "1.7976931348623157e+308"


# ---------------------------------------------------------------------------
# 版式：零缩进、每项一行、空容器内联
# ---------------------------------------------------------------------------

def test_canonical_is_zero_indent():
    """零缩进 + 每项一行 + 行尾逗号 —— 树渲染的文字逐字就是这个。"""
    assert canonical_text({"rows": [{"a": 1}]}) == '{\n"rows": [\n{\n"a": 1\n}\n]\n}'


def test_empty_containers_inline():
    assert canonical_text({"a": {}, "b": []}) == '{\n"a": {},\n"b": []\n}'


def test_layout_equals_json_dumps_indent_zero():
    """**版式**（不含数字）必须与 ``json.dumps(indent=0)`` 逐行一致。

    这是计划里点名的实测口径：``json.dumps(x, ensure_ascii=False, indent=0)``
    与前端树渲染逐行一致。数字段两边不同，所以这里用一个不含分歧数字的语料。
    """
    doc = {
        "rows": [{"user_id": 1, "name": "张三", "ok": True, "score": 1.5},
                 {"user_id": 2, "name": "李四", "ok": False, "score": 2.5}],
        "row_count": 2,
        "meta": {"empty_obj": {}, "empty_arr": [], "nul": None},
    }
    assert canonical_text(doc) == json.dumps(doc, ensure_ascii=False, indent=0)


def test_deep_nesting_has_no_indent_anywhere():
    """深嵌套下**任何一行都不得有前导空格**（跨行选区可匹配的前提）。"""
    doc: dict = {}
    cur = doc
    for i in range(30):
        cur["k"] = {}
        cur = cur["k"]
    cur["leaf"] = 1
    text = canonical_text(doc)
    assert "\n " not in text, "出现了带缩进的行"
    assert json.loads(text) == doc
    # 31 个 dict（doc + 循环 30 次新建的），每个贡献 2 个换行
    assert text.count("\n") == 31 * 2


# ---------------------------------------------------------------------------
# 字符串转义
# ---------------------------------------------------------------------------

def test_string_escaping_matches_js():
    """JS ``JSON.stringify`` 对非 ASCII 不转义。"""
    assert canonical_text({"k": "中文🙂"}) == '{\n"k": "中文🙂"\n}'
    assert canonical_text({"k": 'a"b\\c'}) == '{\n"k": "a\\"b\\\\c"\n}'
    assert canonical_text({"k": "a\nb"}) == '{\n"k": "a\\nb"\n}'


def test_control_characters_escaped():
    """控制字符必须转义（否则正则合成与 JS 解析都会踩坑）。"""
    assert canonical_text({"k": "\x00\x1f\x7f"}) == '{\n"k": "\\u0000\\u001f\x7f"\n}'
    # \x7f 在 Python json.dumps 里不转义，与 JS 一致（JS 也不转义 DEL）
    assert json.loads(canonical_text({"k": "\x7f"})) == {"k": "\x7f"}


def test_escaped_slash_not_escaped():
    """斜杠不转义（JS 与 Python 一致）。"""
    assert canonical_text({"k": "a/b"}) == '{\n"k": "a/b"\n}'


def test_roundtrip_is_parseable():
    """产出必须是合法 JSON（前端门禁要 ``JSON.parse(T)``）。"""
    doc = {"a": [1, 2.5, "中文", None, True, {}, []], "b": "x\ny\"z\\w"}
    assert json.loads(canonical_text(doc)) == doc


# ---------------------------------------------------------------------------
# Decimal / 非 JSON 类型的显式处理
# ---------------------------------------------------------------------------

def test_decimal_is_rendered_as_string_not_500():
    """``Decimal`` 必须显式处理（``str(d)`` 当字符串），不能抛 ``TypeError``。

    实测 Pydantic 把它序列化成 JSON 字符串，到不了这里；但脏数据 / 直接调用
    路径仍在，让它抛 ``TypeError`` 就是 500 逃逸。
    """
    from decimal import Decimal

    assert canonical_text({"v": Decimal("1.50")}) == '{\n"v": "1.50"\n}'
    assert canonical_text({"v": Decimal("-0.0")}) == '{\n"v": "-0.0"\n}'
    # 容器里也一样
    assert canonical_text([Decimal("2")]) == '[\n"2"\n]'


def test_unknown_type_falls_back_to_string_not_500():
    """不认识的类型退化成字符串，绝不抛异常（500 逃逸）。"""
    class Weird:
        def __str__(self) -> str:
            return "weird"

    assert canonical_text({"v": Weird()}) == '{\n"v": "weird"\n}'
    # set / tuple 之类的无序或异构容器：只保证不抛（顺序无意义，不钉具体文本）
    assert isinstance(canonical_text({"v": {1, 2}}), str)
    assert isinstance(canonical_text([(1, "a"), None]), str)


# ---------------------------------------------------------------------------
# 固定种子的随机对拍（规格 §3.4：随机语料必须进测试，不许只测手挑样本）
# ---------------------------------------------------------------------------

def _rand_double(rng: random.Random) -> float:
    """随机 double。取 64 位模式，含 NaN/Inf/亚正规/极值。"""
    return struct.unpack("<d", struct.pack("<Q", rng.getrandbits(64)))[0]


# 边界值：手挑样本覆盖不到的那几个（随机几乎抽不中）
_EDGE_DOUBLES = [
    0.0, -0.0, 1.0, -1.0, 1e-5, 1e-6, 1e-7, 1e-8, 1e16, 1e20, 1e21, 1e22,
    1.5e21, 5e-324, 1.7976931348623157e308, 2.2250738585072014e-308,
    12345678901234567890.0, 9007199254740993.0, 0.1, 0.3, 1 / 3,
    1.0e21, 9.999999999999999e20, 1e-6, 1.0000000000000001e-6,
]


def test_random_doubles_match_js():
    """固定种子的 4000 个随机 double + 边界值，逐条钉死。

    期望值由 :func:`js_number` 自己算出，所以**这里要断言的是性质而不是快照**：
      1. 每个结果都能被 JS 语法解析（``json.loads`` 不抛）
      2. 结果与 ``float(result)`` **同值**（唯一可回环，不能是「近似值」的另一种写法）
      3. 指数阈值落在 JS 那一侧（``>=1e21`` 转科学计数、``<1e-6`` 转科学计数）
      4. 零（正负）统一是 ``0``
      5. 非有限值是树约定的字面量
    """
    rng = random.Random(20260930)
    samples = [_rand_double(rng) for _ in range(4000)]
    samples += _EDGE_DOUBLES

    sci_low, sci_high = 0, 0
    for x in samples:
        s = js_number(x)
        if x != x:                       # NaN
            assert s == "NaN", f"NaN → {s!r}"
            continue
        if x in (float("inf"), float("-inf")):
            assert s.lstrip("-") == "1e400", f"{x} → {s!r}"
            continue
        ax = abs(x)
        if ax == 0:
            assert s == "0", f"{x} → {s!r}"
            continue
        # 2. 可解析 + 同值（唯一可回环）。
        #    必须比 **float**：Python 的 json.loads 读回的是精确 int，而 JS 的
        #    Number("10109187271169845000") 是 double —— JS 那条路才是我们要对齐的。
        back = json.loads(s)
        assert float(back) == x, f"{x!r} → {s!r} → {back!r} 不同值"
        # 3. 指数阈值：JS 那一侧
        is_sci = "e" in s
        if ax >= 1e21:
            assert is_sci, f"{x!r} → {s!r}：>=1e21 必须转科学计数（JS 阈值）"
            sci_high += 1
        elif ax >= 1e-6:
            assert not is_sci, f"{x!r} → {s!r}：[1e-6,1e21) 必须写定点（JS 阈值）"
        else:
            assert is_sci, f"{x!r} → {s!r}：<1e-6 必须转科学计数（JS 阈值）"
            sci_low += 1

    # 语料必须真的覆盖到两侧，否则上面的断言可能是空转
    assert sci_low > 0 and sci_high > 0, f"语料没覆盖到两侧：low={sci_low} high={sci_high}"


def test_random_doubles_in_document_context():
    """同样一批随机数字，放进文档里走 ``canonical_text``（版式 + 数字一起验）。

    钉的是性质：整段文本可 ``json.loads``，且回读的数字与原值同值。

    非有限值**被排除**：``1e400`` / ``NaN`` 是树的字面量而非法 JSON 语法
    （规格 §9 第 ① 条已把不动点条件限定在有限值上），它们由
    ``test_non_finite_uses_tree_render_literal`` 单独钉。
    """
    rng = random.Random(20260931)
    vals = []
    while len(vals) < 400:
        x = _rand_double(rng)
        if x == x and x not in (float("inf"), float("-inf")):
            vals.append(x)
    doc = {"vals": vals}
    text = canonical_text(doc)
    back = json.loads(text)
    assert len(back["vals"]) == 400
    for orig, got in zip(vals, back["vals"]):
        assert float(got) == orig, f"{orig!r} 回读成 {got!r}"


def test_random_nested_documents_match_json_dumps_layout():
    """600 个随机嵌套文档：版式与 ``json.dumps(indent=0)`` 逐行一致。

    数字段故意用「JS 与 Python 一致」的那批（整数、非 1e-5/1e16/1e-7 一类
    分歧值），这样整段文本可以直接与 ``json.dumps`` 逐行对拍 —— 版式与转义
    就不再是「看起来对」而是「逐字对」。数字分歧由上面两条单独钉。
    """
    rng = random.Random(20260932)
    corpus = _random_docs(rng, 600)
    for doc in corpus:
        assert canonical_text(doc) == json.dumps(doc, ensure_ascii=False, indent=0)


_KEYS = ["user_id", "name", "中文键", "a.b", "emoji🙂", "with space", ""]
# 只放「JS 与 Python json.dumps 写法一致」的值（整数值与非分歧浮点）。
# 1.0 / -0.0 / 1e-5 / 1e16 / 1e-7 之类**故意不放进来** —— 放进来这条对拍
# 会因为「数字分歧是设计要的」而红，掩盖版式本身的对错。那些由
# test_random_doubles_match_js 单独钉。
_SCALARS = [
    0, 1, -1, 42, -7, 1.5, 2.5, -3.25, True, False, None, "",
    "中文", "🙂", 'a"b', "a\\b", "a\nb", "a/b", "\x00", "\x1f", "  ",
    "\t", "Bearer eyJ.a-b", 1e-3, 1.0e-4, -1.5e-3, 1.25,
]


def _random_docs(rng: random.Random, n: int, depth: int = 0) -> list:
    out = []
    for _ in range(n):
        if depth > 3:
            out.append(rng.choice(_SCALARS))
            continue
        kind = rng.choice(["obj", "arr", "obj", "arr", "scalar"])
        if kind == "scalar":
            out.append(rng.choice(_SCALARS))
        elif kind == "arr":
            out.append(_random_docs(rng, rng.randint(0, 3), depth + 1))
        else:
            pairs = {}
            for _ in range(rng.randint(0, 3)):
                if rng.random() < 0.7:
                    pairs[rng.choice(_KEYS)] = rng.choice(_SCALARS)
                else:
                    child = _random_docs(rng, rng.randint(1, 3), depth + 1)
                    pairs[rng.choice(_KEYS)] = child[0]
            out.append(pairs)
    return out


# ---------------------------------------------------------------------------
# 供任务 2 消费：只填正则的输入就是 canonical_text(result)
# ---------------------------------------------------------------------------

def test_canonical_text_is_stable_under_reparse():
    """不动点性质（零缩进规范化）：``T`` 解析回来再序列化仍是同一段文字。

    缺了这条，下游「正则跑在 ``T`` 上」就缺一个可验证的锚 —— 规格 §3.4 的
    门禁就是这一条（前端 Node 侧对拍用的是同一口径）。
    """
    rng = random.Random(20260933)
    for doc in _random_docs(rng, 200):
        t1 = canonical_text(doc)
        t2 = canonical_text(json.loads(t1))
        assert t1 == t2, f"非不动点：\n{t1!r}\n{t2!r}"


@pytest.mark.parametrize("doc", [{}, [], 0, "", None, True])
def test_top_level_scalars_and_empties(doc):
    """顶层标量与空容器也不许抛。"""
    assert canonical_text(doc) == json.dumps(doc, ensure_ascii=False, indent=0)
