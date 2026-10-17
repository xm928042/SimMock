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


def test_catastrophic_pattern_rejected():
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
        r"^/users(?:/(?P<id>\d+))?$",
        r"^/api/(v1|v2)+/users$",
        r"^/tags/(?:\w+,)*\w+$",
        r"^/code/(?:[A-Z]{2}\d{3})+$",
        r"^(?:\d{1,3}\.){3}\d{1,3}$",
        r"[A-Za-z_][A-Za-z0-9_]*",
        r"^/(?:v\d+/)?users$",
        r"^/search(?:/(?P<q>[\w-]+))?$",
        r"^/x(?:/[a-z]+)+$",
        r"^/u/(?P<id>\d+)$",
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
        r"(\w+,)*",
        r"(a{1,1000}){1,1000}",
        r"(a|aa)+$",
        r"(\d+)*",
        r"([a-z]+)*x",
        r"(?:a+|b)+",
        r"(?:a+b?)+",
    ]:
        with pytest.raises(RegexRejected):
            ensure_safe_regex(p)


def test_allowed_patterns_are_actually_linear():
    """放行的判据要**实测**线性（不是只看结构）。"""
    import re

    cases = [
        (r"^/users(?:/(?P<id>\d+))?$", "/users/" + "9" * 5000 + "x"),
        (r"^/tags/(?:\w+,)*\w+$", "/tags/" + "a," * 5000 + "!"),
        (r"^/code/(?:[A-Z]{2}\d{3})+$", "/code/" + "AB123" * 2000 + "!"),
        (r"^/x(?:/[a-z]+)+$", "/x" + "/" + "a" * 5000 + "!"),
    ]
    for pat, s in cases:
        t0 = time.perf_counter()
        re.compile(pat).fullmatch(s)
        assert time.perf_counter() - t0 < 0.5, pat
