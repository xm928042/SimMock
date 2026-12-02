"""matches 正则落库校验 + 运行时输入上限（R2 红队 D1）。

- 非法正则 → ValueError（路由层转 422）
- 灾难性回溯模式 → ValueError（0.5s 试跑预算，工作线程）
- 超长 pattern（>500）→ ValueError
- 运行时 matches 仅看输入前 64KB（防漏网模式被匿名请求利用）
"""
from __future__ import annotations

import time

import pytest

from app.services.mock_router import _check_condition, validate_match_regexes


def test_invalid_regex_rejected():
    with pytest.raises(ValueError, match="非法"):
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "([a-z"}})


def test_invalid_regex_message_is_vendor_neutral():
    """第 51 轮 P3：matches 正则的英文原文不许进用户可见文案（规格 §8）。

    此前文案是 `匹配条件 X-Foo 正则非法：unterminated character set at position 1`
    —— 引擎英文直接外泄，且经 examples/port 的保存路径对用户可见。
    现在原文只进 logger.warning，响应只给中文提示。
    """
    with pytest.raises(ValueError) as ei:
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "([a-z"}})
    msg = str(ei.value)
    # 精确等值：枚举关键词会与 CPython 的 re.error 文案耦合（审计 J 指出
    # stdlib 里存在不带 "at position" 的裸 error(...)），等值断言最稳。
    assert msg == (
        "匹配条件 X-Foo 正则非法：请检查括号、方括号、量词、分组名"
        "与反斜杠转义（如 \\d、\\w）；后顾断言需定长"
    ), msg


def test_catastrophic_pattern_rejected():
    # 必须冷缓存：`_TRIAL_CACHE` 是**模块级**的，命中即 ~0ms 返回。
    # 全套件里 `test_i18n_metadata.py` 先用同一个 `(a+)+$` 预热过它，于是
    # 这里 `dt≈0`，`1.0 < dt` 的下界红——单跑该文件却绿（顺序相关假红，
    # 2026-10-30 实测：`pytest test_i18n_metadata.py test_match_regex_guard.py::test_catastrophic_pattern_rejected`
    # 必红）。下界断言的用意是"真的试跑过，不是静态判据瞬间拒绝"，
    # 清缓存才是它的前提，不是绕过。
    from app.services import mock_router

    mock_router._TRIAL_CACHE.clear()

    t0 = time.monotonic()
    with pytest.raises(ValueError, match="回溯"):
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "(a+)+$"}})
    dt = time.monotonic() - t0
    # 上下界双断言： genuine 试跑超时（非子进程瞬时启动失败的假阴转假阳），且校验本身有界
    assert 1.0 < dt < 8, f"试跑耗时异常：{dt:.2f}s"


def test_evil_nested_quantifier_rejected():
    with pytest.raises(ValueError):
        validate_match_regexes({"q": {"operator": "matches", "value": "(a|aa)+$"}})


def test_legit_patterns_pass():
    validate_match_regexes(
        {"X-Id": {"operator": "matches", "value": r"^\d+$"}},
        {"q": {"operator": "matches", "value": r"^[\w.-]+@[\w-]+\.\w+$"}},
        {"H": {"operator": "equalTo", "value": "([a-z"}},  # 非 matches 不校验
        None,
        {},
    )


def test_long_pattern_rejected():
    with pytest.raises(ValueError, match="超长"):
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "a" * 501}})


def test_runtime_input_capped():
    # 64KB 截断是纵深防线（主防线在落库校验）：超长输入按前缀判定
    # ^a{100000}$ 在完整 100000 个 a 上本应命中，截断后以前 65536 为准 → 不命中，但必须有界
    big = "a" * 100000
    t0 = time.monotonic()
    r = _check_condition(big, "matches", "^a{100000}$", False)
    assert time.monotonic() - t0 < 5
    assert r is False


# ---------------------------------------------------------------------------
# AST 精确判据（第 19 轮审计 P1-1）：不再"一见嵌套就拒"
# ---------------------------------------------------------------------------


def test_common_rest_patterns_are_not_rejected():
    """常见 REST 写法必须放行 —— 旧判据把它们判死，存量数据会静默 404。

    `(?:/(?P<id>\\d+))?` 是**最常见**的可选段写法；旧判据"量词子树里再含量词就拒"
    会把它拒掉（外层 `?` 有界、内层 `+` 无界，其实是线性的）。
    """
    from app.services.regex_guard import ensure_safe_regex

    for p in [
        r"^/users(?:/(?P<id>\d+))?$",          # 可选段（最常见）
        r"^/api/(v1|v2)+/users$",               # 定长交替（解析器会因子化）
        # 嵌套写法一律拒绝（结构规则）；IP 用**无嵌套改写**：
        r"\d+\.\d+\.\d+\.\d+"
        r"[A-Za-z_][A-Za-z0-9_]*",
        r"^/(?:v\d+/)?users$",
        r"^/search(?:/(?P<q>[\w-]+))?$",
        r"^/u/(?P<id>\d+)$",
        # 第 20 轮审计 P1-3：顺序有界重复**不累乘**（8×4×4×4×12=6144 曾误杀）
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        r"^\d{4}-\d{2}-\d{2}$",
        r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
        r"^/(?:a|b)+$",
        r"^[a{2000}]+$",              # 字符类里的字面花括号（第 21 轮 P3-2）
    ]:
        ensure_safe_regex(p)          # 不抛 = 放行


def test_dangerous_nesting_is_still_rejected():
    """放宽不能放过真危险的那一族（双向穷举）。"""
    from app.services.regex_guard import RegexRejected, ensure_safe_regex

    for p in [
        r"(a+)+$",
        r"(a*)*",
        r"(a{1,1000})+",
        r"(a|ab)+",
        # `(\w+,)*` / `(?:/[a-z]+)+` 实测线性，但"分隔符与变宽字母表不相交"静态不可证明
        # —— 第 20 轮审计证明该启发式不 sound（`(?:a+a)+` 41 字符 3.5s）。刻意保守拒绝：
        # 保存时报 400（响亮），不静默放行。
        r"(\w+,)*",
        r"(?:/[a-z]+)+",
        r"(a{1,1000}){1,1000}",
        r"(a|aa)+$",
        r"(\d+)*",
        r"([a-z]+)*x",
        r"(?:a+|b)+",
        r"(?:a+b?)+",
        # 第 20 轮审计 P1-1：分隔符落在变宽字母表里 → 指数回溯
        r"(?:a+a)+",
        r"(?:\w+\w)+",
        r"(?:[a-z]+[a-z])+",
        r"(?:.+,)+",
        # 语言相同但结构不同（`a{2}` vs `aa`）→ 首字符相交，拒绝
        r"(?:a{2}|aa)+",
        # 第 20 轮审计 P1-2：有界重复里套无界重复，乘积不是工作量上界
        r"(.*a){20}",
        r"(a+){3}",
        r"(a|a)+",
        # 第 21 轮审计 P0-1：零宽断言里藏炸弹（body 宽度是定长，不递归就放行）
        r"(?:(?=(?:a+)+$)a)+",
        r"(?:a(?=(?:a+)+$))+",
        r"(?:a(?!(?:a+)+$))+",
        r"(?:a(?=(?:a{1,20}){1,20}$))+",
        # 第 21 轮审计 P0-2：变体数爆炸（乘积不是工作量上界）
        r"(?:a?){30}",
        r"(?:a{0,1}){100}",
        r"(?:a{1,20}){1,20}",
        r"(?:a{1,5000}){1,4}",
        r"(?:a{1,2}|b){1,50}",
        r"a{2000,}",
        # 第 22 轮：嵌套有界（内层代价不乘外层）、零宽 body、IGNORECASE 分支
        r"(?:(?:a?){16}){2}$",
        r"(?:(?!(?:a?){16}b)){1000}$",
        r"(?i)(?:ab|Ab)+$",
        r"(?i)(?:ss|SS)+$",
        r"(?:[a-c]*[b-d]*x)+$",
        # 嵌套写法一律拒（含 IP / 定长分组）
        r"(?:\d{1,3}\.){3}\d{1,3}",
        r"(?:[A-Z]{2}\d{3})+",
        r"(?:a{2}){3}",
        r"(?:ab?){10}",
    ]:
        with pytest.raises(RegexRejected):
            ensure_safe_regex(p)


def test_allowed_patterns_are_actually_linear():
    """放行的判据要**实测**线性（不是只看结构）。"""
    import re

    cases = [
        (r"^/users(?:/(?P<id>\d+))?$", "/users/" + "9" * 5000 + "x"),
        (r"^/api/(v1|v2)+/users$", "/api/" + "v1" * 5000 + "!"),
        (r"^/code/(?:[A-Z]{2}\d{3})+$", "/code/" + "AB123" * 2000 + "!"),
        (r"^/(?:a|b)+$", "/" + "a" * 8000 + "!"),
    ]
    for pat, s in cases:
        t0 = time.perf_counter()
        re.compile(pat).fullmatch(s)
        assert time.perf_counter() - t0 < 0.5, pat
