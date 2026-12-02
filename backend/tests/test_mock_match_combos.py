"""匹配引擎组合场景单测：等价类 / 边界值 / 流程组合。

覆盖 services/mock_router.py 纯逻辑：
  A. 算子等价类（8 算子 × 典型输入，含 caseInsensitive 真实作用域）
  B. 边界值（空串/None/0/布尔/非法正则/空contains值/根数组body/空路径/连字符key/嵌套下标）
  C. 组合场景（query满足+body缺失、非法JSON body、多条件AND、精度排序、default回退矩阵）
  D. API级流程（method过滤、未知match_type、空contains路径、template转义、排序并列）
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.models.api import Api
from app.models.example import ApiExample
from app.services.mock_router import (
    _check_condition,
    _example_matches,
    _parse_cond,
    _resolve_json_path,
    _try_match,
    select_example,
)


def _ex(name: str, default: bool = False, order: int = 0, created=None,
        ex_id: int | None = None, **conds) -> ApiExample:
    ex = ApiExample(api_id=1, name=name, is_default=default, sort_order=order, **conds)
    ex.created_at = created
    ex.id = ex_id
    return ex


def _q(v: str, op: str = "equalTo", ci: bool = False):
    return {"q": {"operator": op, "value": v, "caseInsensitive": ci}}


# ================= A. 算子等价类 =================

def test_operator_equalTo():
    assert _check_condition("abc", "equalTo", "abc") is True
    assert _check_condition("abc", "equalTo", "abd") is False
    assert _check_condition("abc", "no-such-op", "abc") is True  # 未知算子回退equalTo


def test_operator_case_insensitive_scope():
    # 文档声明：CI 影响除 absent/exists 外的全部字符串算子
    assert _check_condition("ABC", "equalTo", "abc", True) is True
    assert _check_condition("ABC", "notEqual", "abc", True) is False
    assert _check_condition("xABCx", "contains", "abc", True) is True
    assert _check_condition("xABCx", "notContains", "abc", True) is False
    assert _check_condition("ABC", "matches", "^abc$", True) is True
    # 不开 CI 则大小写敏感
    assert _check_condition("ABC", "equalTo", "abc") is False


def test_operator_absent_exists_vs_empty():
    assert _check_condition(None, "absent", "") is True
    assert _check_condition(None, "exists", "") is False
    # present-but-empty ≠ absent（对应 ?q= 的场景）
    assert _check_condition("", "absent", "") is False
    assert _check_condition("", "exists", "") is True
    assert _check_condition("", "equalTo", "") is True


def test_operator_not_variants_on_missing():
    # 字段缺失时否定类算子同样判负（严格 AND 语义，非 SQL 三值逻辑）
    assert _check_condition(None, "notEqual", "x") is False
    assert _check_condition(None, "notContains", "x") is False
    assert _check_condition(None, "matches", "x") is False


def test_operator_matches_search_semantics_and_bad_regex():
    # matches 用 re.search：子串正则即命中
    assert _check_condition("abc123", "matches", r"\d+") is True
    assert _check_condition("abc", "matches", r"^\d+$") is False
    # 非法正则不抛异常，判负
    assert _check_condition("abc", "matches", "([") is False


def test_operator_type_coercion():
    assert _check_condition(1, "equalTo", "1") is True
    assert _check_condition(1.5, "equalTo", "1.5") is True
    assert _check_condition(True, "equalTo", "true") is True
    assert _check_condition(False, "equalTo", "false") is True
    assert _check_condition(True, "equalTo", "True") is False  # 布尔固定小写
    assert _check_condition(12345, "contains", "234") is True


# ================= B. 边界值 =================

def test_parse_cond_formats():
    assert _parse_cond("plain") == ("equalTo", "plain")
    assert _parse_cond({"operator": "contains", "value": "x"}) == ("contains", "x")
    assert _parse_cond({}) == ("equalTo", "")  # 缺省
    assert _parse_cond(None) == ("equalTo", "")


def test_contains_empty_value_matches_any_present():
    # "" in anything == True：空值 contains 形同 exists
    assert _check_condition("anything", "contains", "") is True
    assert _check_condition(None, "contains", "") is False  # 缺失仍判负


def test_resolve_json_path_edges():
    body = {"a": {"b": "v"}, "items": [{"id": 1}, {"id": 2}], "kebab-key": 7, "中文": 8}
    assert _resolve_json_path(body, "a.b") == "v"
    assert _resolve_json_path(body, "items[0].id") == 1
    assert _resolve_json_path(body, "items[9].id") is None  # 下标越界
    assert _resolve_json_path(body, "items[-1].id") is None  # 负下标不支持
    assert _resolve_json_path(body, "kebab-key") == 7  # 连字符key按字面取
    assert _resolve_json_path(body, "kebab-key[0]") is None  # 连字符key+下标不支持
    assert _resolve_json_path(body, "中文") == 8
    assert _resolve_json_path(body, "a.b.c") is None  # 叶子下继续深入
    assert _resolve_json_path(body, "missing.deep") is None
    assert _resolve_json_path(None, "a.b") is None  # 无body
    assert _resolve_json_path(body, "") == body  # 空路径返回整体
    # 根是数组：单段数字取不到（仅支持 key[idx] 形式）
    assert _resolve_json_path([{"id": 1}], "0") is None
    # 前缀 @./$. 剥离
    assert _resolve_json_path(body, "$.a.b") == "v"
    assert _resolve_json_path(body, "@.a.b") == "v"


def test_query_keys_case_sensitive_headers_not():
    ex = _ex("e", match_query={"Q": "1"}, match_headers={"X-Token": "abc"})
    # query key 大小写敏感：q ≠ Q
    assert _example_matches(ex, {"x-token": "ABC"}, {"q": "1"}) is False
    # header key 大小写不敏感（CI 另管 value）
    assert _example_matches(_ex("e2", match_headers={"X-Token": "abc"}), {"X-TOKEN": "abc"}, {}) is True


# ================= C. 组合场景 =================

def test_combo_query_ok_body_missing_is_not_matched():
    """线上真实case：GET ?222=222 满足query，但body条件333无body → 整体不命中。"""
    ex = _ex("d", default=True, match_query={"222": "222"}, match_body={"333": "333"})
    assert select_example([ex], {}, {"222": "222"}, None) is None
    assert select_example([ex], {}, {"222": "222"}, "") is None  # 空串body同样无JSON可解


def test_combo_full_match_post_json():
    ex = _ex("d", default=True, match_query={"222": "222"}, match_body={"333": "333"})
    got = select_example([ex], {}, {"222": "222"}, '{"333": "333"}')
    assert got is ex


def test_combo_absent_operator_with_no_body():
    # 无body时 absent 条件应通过（字段确实不存在）
    ex = _ex("d", default=True, match_body={"gone": {"operator": "absent", "value": ""}})
    assert select_example([ex], {}, {}, None) is ex
    # exists 则必须有body且有字段
    ex2 = _ex("d2", default=True, match_body={"here": {"operator": "exists", "value": ""}})
    assert select_example([ex2], {}, {}, None) is None
    assert select_example([ex2], {}, {}, '{"here": 0}') is ex2


def test_combo_invalid_json_body():
    cond_ex = _ex("c", match_body={"a": "1"})
    query_ex = _ex("q", match_query={"k": "v"})
    fallback = _ex("d", default=True)
    # 非法JSON：带body条件的候选直接出局，不抛异常
    assert select_example([cond_ex, fallback], {}, {}, "not-json{{{") is fallback
    # 无body条件的候选不受脏body影响
    assert select_example([query_ex, fallback], {}, {"k": "v"}, "not-json{{{") is query_ex


def test_combo_empty_examples_and_no_default():
    assert select_example([], {}, {}) is None
    assert select_example([_ex("c", match_query={"q": "1"})], {}, {"q": "2"}) is None


def test_combo_precision_tiebreak_by_order():
    # 精确度完全相同 → sort_order 小者胜（创建顺序/拖拽顺序）
    a = _ex("a", order=2, match_query={"q": "1"})
    b = _ex("b", order=1, match_query={"q": "1"})
    assert select_example([a, b], {}, {"q": "1"}) is b


def test_combo_mixed_created_at_no_crash():
    # created_at None 与 datetime 混用不得 TypeError（曾为热路径500隐患）
    a = _ex("a", match_query={"q": "1"}, created=None)
    b = _ex("b", match_query={"q": "1"}, created=datetime(2024, 1, 1, tzinfo=timezone.utc))
    assert select_example([a, b], {}, {"q": "1"}) in (a, b)


def test_no_default_min_id_is_fallback():
    """无显式 default 时，id 最小的响应模板承担默认兜底。

    产品规则（2026-11-08）：没有默认时"第一个"（最小 id）就是默认；
    否则把唯一的默认模板删掉后，条件之外的请求会意外变成 406。
    """
    first = _ex("first", ex_id=1)  # 无条件 → 虚拟默认
    later = _ex("later", ex_id=2, match_query={"q": "1"})
    assert select_example([later, first], {}, {"q": "nope"}) is first


def test_no_default_min_id_with_unsatisfied_condition_stays_unmatched():
    """虚拟默认与真实 default 同语义：自带条件不满足时不无条件兜底。"""
    first = _ex("first", ex_id=1, match_query={"q": "1"})
    assert select_example([first], {}, {"q": "nope"}) is None


def test_explicit_default_beats_min_id():
    """有显式默认时，最小 id 不获得虚拟默认身份。

    first 必须**无条件**：否则它自己就不命中，去掉 any(is_default) 守卫的
    变异也能通过（审计 7b 实测），这条测试就抓不到回归。
    """
    first = _ex("first", ex_id=1)  # 最小 id、无条件
    default = _ex("default", ex_id=9, default=True)
    assert select_example([first, default], {}, {}) is default


def test_explicit_default_disables_virtual_default():
    """显式默认存在时，最小 id 不得越权兜底（即使前者条件不满足）。"""
    first = _ex("first", ex_id=1)  # 最小 id、无条件
    default = _ex("default", ex_id=2, default=True, match_query={"q": "1"})
    assert select_example([first, default], {}, {"q": "nope"}) is None


def test_no_default_min_id_does_not_shadow_matching_condition():
    """虚拟默认只是兜底：条件命中的非默认模板仍然优先。"""
    first = _ex("first", ex_id=1)  # 无条件 → 虚拟默认
    match = _ex("match", ex_id=2, match_query={"q": "1"})
    assert select_example([first, match], {}, {"q": "1"}) is match


def test_no_default_min_id_with_all_conditions_disabled_is_fallback():
    """最小 id 的条件全部取消勾选时，它作为虚拟默认仍然兜底。"""
    first = _ex("first", ex_id=1, match_query={
        "q": {"operator": "equalTo", "value": "1", "enabled": False},
    })
    later = _ex("later", ex_id=2, match_query={"q": "hit"})
    assert select_example([first, later], {}, {"q": "nope"}) is first


def test_combo_default_matrix():
    """default 回退矩阵：空default永远兜底；有条件default按满足情况。"""
    pure = _ex("pure", default=True)
    cond = _ex("cond", default=True, match_query={"q": "1"})
    assert select_example([cond, pure], {}, {"q": "nope"}) is pure
    assert select_example([cond, pure], {}, {"q": "1"}) is cond
    # 只有一个有条件default且不满足 → None（外层404/406），不再无脑兜底
    assert select_example([cond], {}, {"q": "nope"}) is None


def test_combo_multi_condition_and():
    ex = _ex("e", match_query={"a": "1", "b": "2"}, match_headers={"x-t": "abc"})
    assert _example_matches(ex, {"x-t": "abc"}, {"a": "1", "b": "2"}) is True
    assert _example_matches(ex, {"x-t": "abc"}, {"a": "1"}) is False  # 少一个即整体失败
    assert _example_matches(ex, {"x-t": "wrong"}, {"a": "1", "b": "2"}) is False


# ================= D. API级流程 =================

def _api(**kw):
    base = {"project_id": 1, "method": "GET", "path": "/x", "match_type": "exact", "priority": 0}
    base.update(kw)
    return Api(**base)


def test_flow_try_match_dispatch_and_unknown_type():
    assert _try_match(_api(match_type="exact", path="/a"), "/a") == {}
    assert _try_match(_api(match_type="exact", path="/a"), "/b") is None
    assert _try_match(_api(match_type="bogus", path="/a"), "/a") is None  # 未知类型永不命中


def test_flow_contains_empty_path_guard():
    # 空 contains 路径若不拦截会匹配一切；守卫要求直接不命中
    assert _try_match(_api(match_type="contains", path=""), "/anything") is None
    assert _try_match(_api(match_type="contains", path="/api"), "/v1/api/x") == {}


def test_flow_template_edges():
    assert _try_match(_api(match_type="template", path="/o/{id}"), "/o/42") == {"id": "42"}
    assert _try_match(_api(match_type="template", path="/o/{id}"), "/o/") is None  # 空段不匹配[^/]+
    assert _try_match(_api(match_type="template", path="/o/{id}"), "/o/a/b") is None
    # 字面量正则字符被转义：/f.json 不会匹配 /fXjson
    assert _try_match(_api(match_type="template", path="/f.json"), "/fXjson") is None
    assert _try_match(_api(match_type="template", path="/f.json"), "/f.json") == {}
    # 非法占位名按字面处理
    assert _try_match(_api(match_type="template", path="/o/{123}"), "/o/{123}") == {}


def test_flow_regex_fullmatch_and_bad_pattern():
    assert _try_match(_api(match_type="regex", path=r"^/f/(?P<n>[a-z]+)$"), "/f/abc") == {"n": "abc"}
    assert _try_match(_api(match_type="regex", path=r"/f/[a-z]+"), "/x/f/abc/y") is None  # fullmatch
    assert _try_match(_api(match_type="regex", path="([bad"), "/x") is None  # 编译失败判负


def test_duplicate_template_param_is_rejected_and_never_500s():
    """`/a/{id}/{id}`：保存必须拒，运行时必须按不匹配（不许裸 500）。

    第 19 轮审计 P2-4：`re.compile` 抛 `re.error`（redefinition of group name），
    它不是 `AppError`，会一路逃出 `/mock` → 裸 500、不写调用日志。
    """
    import pytest as _pytest

    from app.schemas.api import validate_template_path
    from app.services.mock_router import _match_template

    with _pytest.raises(ValueError):
        validate_template_path("/a/{id}/{id}")
    # 接线守卫：保存入口必须真的调用它（只测 helper 会被"没接线"骗过）
    from app.errors import AppError
    from app.routers.apis import _validate_path_for_match_type

    with _pytest.raises(AppError):
        _validate_path_for_match_type("template", "/a/{id}/{id}")
    validate_template_path("/a/{id}/{name}")       # 不重复 → 放行
    assert _match_template("/a/{id}/{id}", "/a/1/2") is None
    assert _match_template("/a/{id}/{name}", "/a/1/2") == {"id": "1", "name": "2"}


def test_adjacent_template_params_are_rejected_and_bounded():
    """相邻 `{a}{b}` 参数：保存期拒，运行时有界（第 25 轮 P0-1）。

    生成的 `(?P<a>[^/]+)(?P<b>[^/]+)` 让切分点组合爆炸 —— 8 个相邻参数 + 61 字符
    实测 17.5s 事件循环冻结（未认证可达）。保存期拒新数据；存量走子进程硬超时。
    """
    import time

    import pytest as _pytest

    from app.schemas.api import validate_template_path
    from app.services.mock_router import _match_template

    with _pytest.raises(ValueError):
        validate_template_path("/{a}{b}")
    validate_template_path("/{a}/{b}")            # 有字面量分隔 → 放行
    # 存量炸弹：子进程硬超时（不再冻事件循环）。
    # ⚠️ 输入**必须以 `/` 开头**（第 26 轮审计 P2-3）：原来用 `"a"*61`，生成的
    # `^/(?P<p0>[^/]+)…$` 在第一个字面量就失败 —— 旧实现也是 0.14ms 返回，
    # 这条守卫因此是**假绿**（换回进程内实现照样通过）。
    bomb = "/" + "".join("{p%d}" % i for i in range(8))
    sub = "/" + "a" * 60 + "/"          # 尾随 `/` 让所有切分都失败 → 指数回溯
    t0 = time.perf_counter()
    assert _match_template(bomb, sub) is None
    assert time.perf_counter() - t0 < 2.0, "模板炸弹没有被硬超时中止"
