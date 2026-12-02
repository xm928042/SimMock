"""Mock 路由匹配引擎单元测试。

测试 services/mock_router.py 的纯逻辑：
- exact / template / regex 三种匹配
- 多候选时的排序（match_type 权重 > priority > 特异度 > 早创建优先）
- example 选择（match_headers / match_query / default 回退）
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services import mock_cache, mock_router as mr
from app.services.mock_router import (
    _example_match_score,
    _example_matches,
    _parse_cond,
    has_enabled_conditions,
    load_match_examples,
    match_request,
    missing_condition_keys,
    select_example,
    validate_match_regexes,
)


async def _seed_project(session, code: str = "demo") -> Project:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


@pytest.mark.asyncio
async def test_match_exact(session):
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    ex = ApiExample(api_id=0, name="default", is_default=True, response_body="ok")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex.api_id = api.id
    session.add(ex)
    await session.commit()

    r = await match_request(session, "demo", "GET", "/users", {}, {})
    assert r is not None
    assert r.matched_rule == "exact"
    assert r.path_params == {}

    # 不匹配返回 None
    miss = await match_request(session, "demo", "GET", "/other", {}, {})
    assert miss is None


@pytest.mark.asyncio
async def test_match_template_with_params(session):
    p = await _seed_project(session)
    api = Api(
        project_id=p.id,
        method="GET",
        path="/orders/{order_id}/items/{item_id}",
        match_type="template",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="d", is_default=True))
    await session.commit()

    r = await match_request(
        session, "demo", "GET", "/orders/123/items/456", {}, {}
    )
    assert r is not None
    assert r.path_params == {"order_id": "123", "item_id": "456"}
    assert r.matched_rule == "template"


@pytest.mark.asyncio
async def test_match_regex_with_named_groups(session):
    p = await _seed_project(session)
    api = Api(
        project_id=p.id,
        method="GET",
        path=r"^/files/(?P<name>[a-z]+)\.(?P<ext>txt|md)$",
        match_type="regex",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="d", is_default=True))
    await session.commit()

    r = await match_request(session, "demo", "GET", "/files/readme.md", {}, {})
    assert r is not None
    assert r.path_params == {"name": "readme", "ext": "md"}


@pytest.mark.asyncio
async def test_exact_beats_template(session):
    """exact > template；即便 priority 相同。"""
    p = await _seed_project(session)
    a_exact = Api(project_id=p.id, method="GET", path="/x", match_type="exact")
    a_tpl = Api(project_id=p.id, method="GET", path="/{wildcard}", match_type="template")
    session.add_all([a_exact, a_tpl])
    await session.commit()
    await session.refresh(a_exact)
    await session.refresh(a_tpl)
    session.add_all(
        [
            ApiExample(api_id=a_exact.id, name="d", is_default=True),
            ApiExample(api_id=a_tpl.id, name="d", is_default=True),
        ]
    )
    await session.commit()

    r = await match_request(session, "demo", "GET", "/x", {}, {})
    assert r is not None
    assert r.api.id == a_exact.id


@pytest.mark.asyncio
async def test_priority_overrides_within_same_match_type(session):
    """同 match_type 时 priority 大的赢。"""
    p = await _seed_project(session)
    a1 = Api(
        project_id=p.id,
        method="GET",
        path="/{x}",
        match_type="template",
        priority=1,
    )
    a2 = Api(
        project_id=p.id,
        method="GET",
        path="/{y}",
        match_type="template",
        priority=10,
    )
    session.add_all([a1, a2])
    await session.commit()
    await session.refresh(a1)
    await session.refresh(a2)
    session.add_all(
        [
            ApiExample(api_id=a1.id, is_default=True),
            ApiExample(api_id=a2.id, is_default=True),
        ]
    )
    await session.commit()

    r = await match_request(session, "demo", "GET", "/foo", {}, {})
    assert r is not None
    assert r.api.id == a2.id


@pytest.mark.asyncio
async def test_template_more_params_wins(session):
    """同 priority 下，template 参数多的更专一，优先。"""
    p = await _seed_project(session)
    less = Api(project_id=p.id, method="GET", path="/{a}", match_type="template")
    more = Api(
        project_id=p.id, method="GET", path="/{a}/{b}", match_type="template"
    )
    session.add_all([less, more])
    await session.commit()
    await session.refresh(less)
    await session.refresh(more)
    session.add_all(
        [
            ApiExample(api_id=less.id, is_default=True),
            ApiExample(api_id=more.id, is_default=True),
        ]
    )
    await session.commit()

    r = await match_request(session, "demo", "GET", "/x/y", {}, {})
    assert r is not None
    assert r.api.id == more.id


@pytest.mark.asyncio
async def test_no_project_returns_none(session):
    r = await match_request(session, "no-such-project", "GET", "/x", {}, {})
    assert r is None


def test_select_example_by_header():
    """带 X-Tag=vip 的 example 应胜出，不带头时回退到 default。"""
    now = datetime.now(timezone.utc)
    default = ApiExample(api_id=1, name="default", is_default=True)
    default.created_at = now
    vip = ApiExample(api_id=1, name="vip", is_default=False)
    vip.created_at = now + timedelta(seconds=1)
    vip.match_headers = {"X-Tag": "vip"}

    # 命中 vip
    chosen = select_example([default, vip], {"x-tag": "vip"}, {})
    assert chosen is vip

    # 未命中条件 example，回退 default
    chosen2 = select_example([default, vip], {"x-tag": "normal"}, {})
    assert chosen2 is default


def test_select_example_no_default_no_match():
    """没有 default 且没条件 example 命中时返回 None。"""
    e = ApiExample(api_id=1, name="cond", is_default=False)
    e.match_query = {"flag": "1"}
    e.created_at = datetime.now(timezone.utc)
    assert select_example([e], {}, {"flag": "0"}) is None


def test_select_example_unconditional_clone_does_not_shadow_default():
    """回归测试：非 default 且匹配条件全空的 example（典型例：克隆出的副本
    没改任何条件就保存）不能贪心命中、把 default 顶掉。

    复现场景：
      - default 设置 response_format='text'
      - 克隆得到 example2，is_default=False，match_* 都是 None
      - 用户发请求时本应命中 default 拿 text/plain；
        但旧逻辑下 _example_matches 对空条件返回 True，example2 抢先命中
        → 返回 default 副本的 json 内容
    """
    now = datetime.now(timezone.utc)
    default = ApiExample(
        api_id=1, name="default", is_default=True, response_format="text"
    )
    default.created_at = now
    # 副本：非 default，且 match_headers / match_query 都没设置
    clone = ApiExample(api_id=1, name="default-clone", is_default=False)
    clone.match_headers = None
    clone.match_query = None
    # 副本 created_at 比 default 晚，旧逻辑按 created_at 升序也会先扫到 default
    # 但 default 在循环里被 `continue` 跳过，因此真正胜出的还是 clone——
    # 关键不在顺序，而在"无条件副本"被错误地视为合法命中。
    clone.created_at = now + timedelta(seconds=1)

    chosen = select_example([default, clone], {}, {})
    assert chosen is default, (
        f"无条件副本不应顶掉 default；实际命中 {chosen.name!r}"
    )


def test_select_example_empty_dict_conditions_treated_as_no_conditions():
    """边界：match_headers={} 和 None 语义应等价——都视为"没声明条件"。

    {} 在 _example_matches 里同样会因为空循环返回 True，必须挡掉。
    """
    now = datetime.now(timezone.utc)
    default = ApiExample(api_id=1, name="default", is_default=True)
    default.created_at = now
    empty_cond = ApiExample(api_id=1, name="empty", is_default=False)
    empty_cond.match_headers = {}
    empty_cond.match_query = {}
    empty_cond.created_at = now + timedelta(seconds=1)

    assert select_example([default, empty_cond], {}, {}) is default



def test_select_example_specificity_longer_contains_wins():
    """多候选同时命中时，contains 值越长越专一：contains "ZX" 应胜过 contains "X"。

    回归用户场景：两个 stub 规则分别是"包含 X"和"包含 ZX"，传 "ZX" 时旧逻辑取
    声明靠前者（这里把短规则 "X" 排前），新逻辑应选更精确的 "ZX"。
    """
    now = datetime.now(timezone.utc)
    short = ApiExample(api_id=1, name="contains-X", is_default=False)
    short.match_query = {"kw": {"operator": "contains", "value": "X"}}
    short.sort_order = 1  # 故意排前，验证精确度优先于声明顺序
    short.created_at = now

    long = ApiExample(api_id=1, name="contains-ZX", is_default=False)
    long.match_query = {"kw": {"operator": "contains", "value": "ZX"}}
    long.sort_order = 2
    long.created_at = now + timedelta(seconds=1)

    chosen = select_example([short, long], {}, {"kw": "abcZXdef"})
    assert chosen is long, f"应选更精确的 contains-ZX，实际 {chosen.name!r}"


def test_select_example_specificity_tie_falls_back_to_sort_order():
    """精确度相同时回退 sort_order：值相同的两个 contains，sort_order 小者胜。"""
    now = datetime.now(timezone.utc)
    a = ApiExample(api_id=1, name="a", is_default=False)
    a.match_query = {"kw": {"operator": "contains", "value": "ZX"}}
    a.sort_order = 5
    a.created_at = now + timedelta(seconds=2)  # 故意 created_at 更晚

    b = ApiExample(api_id=1, name="b", is_default=False)
    b.match_query = {"kw": {"operator": "contains", "value": "ZX"}}
    b.sort_order = 1  # 靠前
    b.created_at = now

    chosen = select_example([a, b], {}, {"kw": "xZXy"})
    assert chosen is b, f"精确度并列时应取 sort_order 小者，实际 {chosen.name!r}"


def test_select_example_specificity_equalto_beats_contains():
    """equalTo 比 contains 更专一：同值时 equalTo（强约束）应胜。"""
    now = datetime.now(timezone.utc)
    ct = ApiExample(api_id=1, name="contains", is_default=False)
    ct.match_query = {"kw": {"operator": "contains", "value": "ZX"}}
    ct.sort_order = 1  # 靠前
    ct.created_at = now

    eq = ApiExample(api_id=1, name="equalto", is_default=False)
    eq.match_query = {"kw": {"operator": "equalTo", "value": "ZX"}}
    eq.sort_order = 2
    eq.created_at = now + timedelta(seconds=1)

    chosen = select_example([ct, eq], {}, {"kw": "ZX"})
    assert chosen is eq, f"equalTo 应优于 contains，实际 {chosen.name!r}"


def test_select_example_specificity_more_conditions_win():
    """条件更多的 example 更窄，应优先：两条件 example 胜过单条件。"""
    now = datetime.now(timezone.utc)
    one = ApiExample(api_id=1, name="one-cond", is_default=False)
    one.match_query = {"kw": {"operator": "contains", "value": "ZX"}}
    one.sort_order = 1
    one.created_at = now

    two = ApiExample(api_id=1, name="two-cond", is_default=False)
    two.match_query = {
        "kw": {"operator": "contains", "value": "ZX"},
        "env": {"operator": "equalTo", "value": "prod"},
    }
    two.sort_order = 2
    two.created_at = now + timedelta(seconds=1)

    chosen = select_example([one, two], {}, {"kw": "xZXy", "env": "prod"})
    assert chosen is two, f"条件更多者应优先，实际 {chosen.name!r}"


@pytest.mark.asyncio
async def test_match_contains_hits_substring(session):
    """contains：api.path 出现在请求 path 中即命中，不抽参数。"""
    p_ = await _seed_project(session)
    api = Api(
        project_id=p_.id,
        method="GET",
        path="/orders",
        match_type="contains",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="d", is_default=True))
    await session.commit()

    # 三种典型形态都应命中
    for sub in ("/orders", "/api/orders", "/orders/123/items"):
        r = await match_request(session, "demo", "GET", sub, {}, {})
        assert r is not None, f"contains 未命中 {sub}"
        assert r.path_params == {}
        assert r.matched_rule == "contains"


@pytest.mark.asyncio
async def test_match_contains_misses_when_not_substring(session):
    """contains：path 不作为子串出现时应不命中。"""
    p_ = await _seed_project(session)
    api = Api(
        project_id=p_.id,
        method="GET",
        path="/orders",
        match_type="contains",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="d", is_default=True))
    await session.commit()

    r = await match_request(session, "demo", "GET", "/users", {}, {})
    assert r is None


@pytest.mark.asyncio
async def test_template_beats_contains_beats_regex(session):
    """权重链：exact > template > contains > regex。
    用同一项目 + 同一 path 段，让多个候选都能命中，验证排序顺序。"""
    p_ = await _seed_project(session)
    a_tpl = Api(
        project_id=p_.id, method="GET", path="/orders/{id}", match_type="template"
    )
    a_contains = Api(
        project_id=p_.id, method="GET", path="/orders", match_type="contains"
    )
    a_regex = Api(
        project_id=p_.id, method="GET", path=r"^/orders/\d+$", match_type="regex"
    )
    session.add_all([a_tpl, a_contains, a_regex])
    await session.commit()
    for a in (a_tpl, a_contains, a_regex):
        await session.refresh(a)
        session.add(ApiExample(api_id=a.id, name="d", is_default=True))
    await session.commit()

    # template 应该赢
    r = await match_request(session, "demo", "GET", "/orders/42", {}, {})
    assert r is not None and r.api.id == a_tpl.id

    # 把 template 干掉，contains 应该赢过 regex
    a_tpl.match_type = "exact"  # 让 template 失效（exact 不会命中 /orders/42）
    a_tpl.path = "/never-hit"
    await session.commit()
    r = await match_request(session, "demo", "GET", "/orders/42", {}, {})
    assert r is not None and r.api.id == a_contains.id, "contains 应优先于 regex"



def _ex(name: str, default: bool = False, **conds) -> ApiExample:
    """构造纯内存 example（select_example 是纯函数，无需落库）。"""
    return ApiExample(api_id=1, name=name, is_default=default, **conds)


def test_default_with_unmet_conditions_not_selected():
    """默认模板配了条件也必须满足；不满足则返回 None（外层 404）。"""
    d = _ex("d", default=True, match_query={"q": {"operator": "equalTo", "value": "1"}})
    assert select_example([d], {}, {"q": "2"}) is None
    assert select_example([d], {}, {}) is None


def test_default_with_met_conditions_selected():
    d = _ex("d", default=True, match_query={"q": {"operator": "equalTo", "value": "1"}})
    assert select_example([d], {}, {"q": "1"}) is d


def test_empty_default_still_catch_all():
    d = _ex("d", default=True)
    assert select_example([d], {}, {"anything": "x"}) is d


def test_non_default_beats_default():
    d = _ex("d", default=True)
    s = _ex("s", match_query={"q": "1"})
    assert select_example([d, s], {}, {"q": "1"}) is s


def test_multiple_defaults_first_matching_wins():
    cond = _ex("cond", default=True, match_query={"q": "1"})
    pure = _ex("pure", default=True)
    # 条件 default 不满足时，空条件 default 兜底
    assert select_example([cond, pure], {}, {"q": "2"}) is pure
    # 条件满足时按顺序命中第一个
    assert select_example([cond, pure], {}, {"q": "1"}) is cond


def _body_ex(name: str, cond: dict, default: bool = False, order: int = 0) -> ApiExample:
    now = datetime.now(timezone.utc)
    ex = ApiExample(api_id=1, name=name, is_default=default, match_body=cond)
    ex.sort_order = order
    ex.created_at = now
    return ex


def test_body_contains_X_vs_equal_JX():
    """用户场景：body 某入参含 X vs 等于 JX，输入 JX 时后者胜（顺序反过来也一样）。"""
    import json as _json

    body = _json.dumps({"code": "JX"})
    short = _body_ex("contains-X", {"code": {"operator": "contains", "value": "X"}}, order=1)
    long = _body_ex("equal-JX", {"code": "JX"}, order=2)
    assert select_example([short, long], {}, {}, body) is long
    assert select_example([long, short], {}, {}, body) is long


def test_body_contains_X_vs_contains_JX():
    """同上但 JX 侧也是 contains：值更长者胜。"""
    import json as _json

    body = _json.dumps({"code": "JX"})
    short = _body_ex("contains-X", {"code": {"operator": "contains", "value": "X"}}, order=1)
    long = _body_ex("contains-JX", {"code": {"operator": "contains", "value": "JX"}}, order=2)
    assert select_example([short, long], {}, {}, body) is long


def test_precise_default_beats_vague_non_default_body():
    """统一排序：精确的 default 应胜过模糊的非 default（旧两档逻辑会误选后者）。"""
    import json as _json

    body = _json.dumps({"code": "JX"})
    vague = _body_ex(
        "vague", {"code": {"operator": "contains", "value": "X"}}, default=False, order=1
    )
    precise = _body_ex("precise", {"code": "JX"}, default=True, order=2)
    assert select_example([vague, precise], {}, {}, body) is precise


def test_tie_non_default_beats_default_body():
    """精确度并列时非 default 优先。"""
    import json as _json

    body = _json.dumps({"code": "JX"})
    d = _body_ex("d", {"code": "JX"}, default=True, order=1)
    s = _body_ex("s", {"code": "JX"}, default=False, order=2)
    assert select_example([d, s], {}, {}, body) is s


def test_build_candidates_order_matches_select():
    """命中链排序须与真实选择一致：并列时非 default 排前且被选中。"""
    import json as _json

    from app.routers.examples import _build_candidates

    body = _json.dumps({"code": "JX"})
    d = _body_ex("d", {"code": "JX"}, default=True, order=1)
    d.id = 101
    s = _body_ex("s", {"code": "JX"}, default=False, order=2)
    s.id = 102
    chosen = select_example([d, s], {}, {}, body)
    assert chosen is s
    cands = _build_candidates([d, s], {}, {}, body, {}, chosen.id)
    assert [c.example_name for c in cands] == ["s", "d"]
    assert [c.selected for c in cands] == [True, False]


async def test_created_at_tiebreak_prefers_older_api(session):
    """同 match_type / priority / 特异度时，**早创建的 API 胜出**。

    2026-10-12 回归防护：把 `_rank_key` 的 created_at 项从 `-timestamp` 换成
    `utc_epoch(...)` 时丢了负号，而消费点是 `sort(reverse=True)`（大者优先）
    —— tiebreak 方向静默翻转成"后建优先"，用户依赖"先建优先"的模糊路由
    规则被无声反转。docstring（"负数 created_at 时间戳（早的优先）"）和
    同文件的 examples.py 排序键都还带着负号，唯独这里漏了，且**无任何测试
    覆盖**，所以静默溜过。这条用例钉住方向。
    """
    p = await _seed_project(session)
    # 两条 contains 路由**路径等长** → match_type 权重、priority、特异度全相同。
    # 必须让两条都真的匹配上，否则 matched 里只有一条、排序根本不参与，
    # 断言会恒真（第一版用 /ab.* 和 /cd.* 就是这么错的：/abcd 只命中前者）。
    older = Api(project_id=p.id, method="GET", path="ab", match_type="contains")
    newer = Api(project_id=p.id, method="GET", path="cd", match_type="contains")
    session.add_all([older, newer])
    await session.commit()
    await session.refresh(older)
    await session.refresh(newer)
    # 显式把 created_at 拉开（同一次 commit 下两者可能同秒）
    older.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    newer.created_at = datetime(2026, 6, 1, tzinfo=timezone.utc)
    await session.commit()
    await session.refresh(older)
    await session.refresh(newer)
    session.add_all(
        [
            ApiExample(api_id=older.id, name="d", is_default=True),
            ApiExample(api_id=newer.id, name="d", is_default=True),
        ]
    )
    await session.commit()

    # 这条路径同时含 ab 与 cd → 两条 contains 都命中，才走到 tiebreak
    r = await match_request(session, "demo", "GET", "/xabcdy", {}, {})
    assert r is not None
    assert r.api.id == older.id, "同权重时应早创建的 API 胜出（_rank_key 的负号不能丢）"


def test_redos_regex_path_is_bounded_at_runtime():
    """`match_type=regex` 的 path：保存入口拒，运行时有**硬超时**（第 24 轮架构）。

    静态判据六版全被打穿；运行时安全改由 `regex_isolated` 保证 —— 危险模式在
    子进程里超时被 kill，父进程按"不匹配"返回，事件循环不被冻住。
    """
    import time

    import pytest as _pytest

    from app.schemas.api import validate_regex_path
    from app.services.mock_router import _match_regex

    # 保存入口：快速反馈（可以误杀，不承担安全职责）
    with _pytest.raises(ValueError):
        validate_regex_path("(a+)+$")
    # 运行时：有界（超时 → 不匹配），不是无限求值
    t0 = time.perf_counter()
    assert _match_regex("(a+)+$", "a" * 40 + "!") is None
    assert time.perf_counter() - t0 < 2.0, "危险正则没有被硬超时中止"
    # 反方向：正常正则照常匹配
    assert _match_regex(r"/u/(?P<id>\d+)", "/u/42") == {"id": "42"}


# ---- 第 27 轮审计：截断确定性 / 深嵌套 XML / 取反字符类 ----

@pytest.mark.asyncio
async def test_candidate_truncation_keeps_earliest_ids(session):
    """候选超过 200 条时按 **id 升序**取前 200（第 26 轮 P2-1）。

    没有显式 ORDER BY 时截的是数据库返回顺序 —— 同权重的两条路由谁进前 200
    取决于索引/版本，用户会看到"昨天能命中的接口今天 404"。这里把唯一能命中的
    接口放在第 201 位：它**必须**被截掉（早建优先参与匹配）。
    """
    p = await _seed_project(session, code="trunc200")
    rows = [
        Api(project_id=p.id, method="GET", path=f"/n{i}", match_type="exact")
        for i in range(200)
    ]
    session.add_all(rows)
    await session.commit()
    late = Api(project_id=p.id, method="GET", path="/late", match_type="exact")
    session.add(late)
    await session.commit()
    await session.refresh(late)

    # 第 201 条（id 最大）不参与匹配
    assert await match_request(session, "trunc200", "GET", "/late", {}, {}) is None
    # 第 200 条（前 200 内）正常命中
    assert await match_request(session, "trunc200", "GET", "/n199", {}, {}) is not None


def test_deep_xml_body_does_not_raise():
    """深嵌套 XML 的 `RecursionError` 必须被兜住（第 26 轮 P2-6）。

    它发生在**未认证**的 `/mock` 请求体解析里；逃出去就是裸 500。
    """
    from app.services.mock_router import _parse_body

    deep = "<a>" * 3000 + "x" + "</a>" * 3000
    parsed, kind = _parse_body(deep)
    assert (parsed, kind) == (None, "text")


def test_pattern_alphabet_handles_negated_char_class():
    """`[^/]` 在 3.13 解析成 `NOT_LITERAL`（第 26 轮 P3-1）。

    取不到代表字符时试跑输入退回固定电池 —— 固定电池可被"输入形状"绕过
    （第 22 轮 P1-2），所以这里必须能派生出一个**不在排除集里**的字符。
    """
    from app.services.mock_router import _pattern_alphabet

    alpha = _pattern_alphabet(r"[^/]+")
    assert alpha and "/" not in alpha


def test_pattern_alphabet_falls_back_when_all_candidates_excluded():
    """第 28 轮 G2：`[^ab0/ _]` 把六个候选全排除时不能返回 []。

    返回 [] 会让试跑输入退回固定电池（a/0/空格/ab），构造的模式就能绕过保存期
    试跑：`(?:(?:[^ab0/ _]?){16}){2}$` 实测放行后真实输入 >15s。
    """
    from app.services.mock_router import _pattern_alphabet, _regex_trial_safe

    alpha = _pattern_alphabet(r"[^ab0/ _]")
    assert alpha, "全排除时没有回退，试跑会退回固定电池"
    assert alpha[0] not in set("ab0/ _")
    # 非 ASCII 排除集也要能派生（否则 `[^\x00-\x7f]` 同样退化）
    assert _pattern_alphabet(r"[^\x00-\x7f]")
    # 第 29 轮 #3：排除集里是 CATEGORY（`\w`）时也要认，不能派生出字母
    alpha_w = _pattern_alphabet(r"[^\w]")
    assert alpha_w and not alpha_w[0].isalnum() and alpha_w[0] != "_"
    assert _regex_trial_safe(r"(?:(?:[^\w]?){16}){2}$") is False
    # 第 30 轮 C-1/C-2：`[^\S]`（=空白）与 `\W` 的两个面
    assert _pattern_alphabet(r"[^\S]")[0].isspace()
    assert not _pattern_alphabet(r"[\W]")[0].isalnum()
    assert not _pattern_alphabet(r"\W")[0].isalnum()
    for bomb in (
        r"(?:(?:[^\S]?){16}){2}$",
        r"(?:(?:[\W]?){16}){2}$",
        r"(?:(?:\W?){16}){2}$",
    ):
        assert _regex_trial_safe(bomb) is False, bomb
    # 回归：那条曾经绕过试跑的模式现在必须被拒
    assert _regex_trial_safe(r"(?:(?:[^ab0/ _]?){16}){2}$") is False


@pytest.mark.asyncio
async def test_match_request_no_explicit_default_falls_back_to_min_id(session):
    """无显式 default 时，最小 id 的模板承担兜底（2026-11-08 产品规则）。

    复现用户场景：接口只有"场景1"和"默认响应"两个模板，默认被删/从未设置，
    条件之外的请求原来 406；新规则下由 id 最小的模板返回。
    """
    p = await _seed_project(session, code="nodef")
    api = Api(project_id=p.id, method="GET", path="/nd", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    first = ApiExample(api_id=api.id, name="first", is_default=False,
                       response_body="first")
    cond = ApiExample(api_id=api.id, name="cond", is_default=False,
                      match_query={"q": "1"}, response_body="cond")
    session.add_all([first, cond])
    await session.commit()

    r = await match_request(session, "nodef", "GET", "/nd", {}, {"q": "nope"})
    assert r is not None and r.example is not None, "无默认时应由最小 id 兜底，而不是 406"
    assert r.example.id == first.id


@pytest.mark.asyncio
async def test_match_request_after_deleting_default_uses_min_id(session):
    """删除显式默认后，剩余模板里 id 最小者接替默认（删除时同理）。"""
    p = await _seed_project(session, code="deldel")
    api = Api(project_id=p.id, method="GET", path="/dd", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    default = ApiExample(api_id=api.id, name="default", is_default=True,
                         response_body="d")
    survivor = ApiExample(api_id=api.id, name="survivor", is_default=False,
                          response_body="s")
    session.add_all([default, survivor])
    await session.commit()
    await session.refresh(survivor)

    # 模拟 DELETE /examples/{id} 提交后的库状态
    await session.delete(default)
    await session.commit()

    r = await match_request(session, "deldel", "GET", "/dd", {}, {})
    assert r is not None and r.example is not None
    assert r.example.id == survivor.id


@pytest.mark.asyncio
async def test_examples_truncation_keeps_virtual_default(session):
    """无显式 default 时，最小 id 的虚拟默认不能被 200 条上限截掉。

    截断排序按 sort_order（拖拽顺序），虚拟默认若排在 200 名之后会被静默丢弃，
    用户按新规则期待"第一个当默认"却仍收到 406。
    """
    p = await _seed_project(session, code="truncvirt")
    api = Api(project_id=p.id, method="GET", path="/tv", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    virtual_default = ApiExample(
        api_id=api.id, name="VIRTUAL-DEFAULT", is_default=False,
        response_body="v", sort_order=9999,
    )
    session.add(virtual_default)
    await session.commit()
    session.add_all([
        ApiExample(api_id=api.id, name=f"c{i}", is_default=False,
                   match_query={"q": f"v{i}"}, response_body="c")
        for i in range(200)
    ])
    await session.commit()
    await session.refresh(virtual_default)

    # 钉死补查的形状：200 条 + 追加 1 条虚拟默认，且不与已取行重复。
    rows, truncated = await load_match_examples(session, api.id)
    assert truncated is True
    assert len(rows) == 201, "截断上限 200 + 补查的虚拟默认 1 条"
    assert len({ex.id for ex in rows}) == len(rows), "补查不能引入重复行"

    r = await match_request(session, "truncvirt", "GET", "/tv", {}, {"q": "nope"})
    assert r is not None and r.example is not None, "虚拟默认被截断掉了（仍会 406）"
    assert r.example.id == virtual_default.id


@pytest.mark.asyncio
async def test_examples_truncation_virtual_default_does_not_evict_only_match(session):
    """补查虚拟默认不能挤掉第 200 位的唯一命中模板（审计 P1）。

    201 条：虚拟默认 sort_order=9999（被上限截断）+ 199 条不命中 + 1 条唯一
    命中（sort_order=1，正好排第 200 位）。旧补查用 rows[:-1] + [虚拟默认]
    把它挤掉，`/mock` 会返回虚拟默认而不是精确命中（错响应）。
    """
    p = await _seed_project(session, code="truncvirt2")
    api = Api(project_id=p.id, method="GET", path="/tv2", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    virtual_default = ApiExample(
        api_id=api.id, name="VIRTUAL-DEFAULT", is_default=False,
        response_body="v", sort_order=9999,
    )
    session.add(virtual_default)
    await session.commit()
    session.add_all([
        ApiExample(api_id=api.id, name=f"n{i}", is_default=False,
                   match_query={"q": f"v{i}"}, response_body="n")
        for i in range(199)
    ])
    await session.commit()
    only = ApiExample(api_id=api.id, name="ONLY-MATCH", is_default=False,
                      sort_order=1, match_query={"q": "hit"}, response_body="h")
    session.add(only)
    await session.commit()
    await session.refresh(only)

    r = await match_request(session, "truncvirt2", "GET", "/tv2", {}, {"q": "hit"})
    assert r is not None and r.example is not None
    assert r.example.id == only.id, "唯一命中模板被截断补查挤掉了（返回了错误响应）"


@pytest.mark.asyncio
async def test_examples_truncation_keeps_default(session):
    """第 28 轮 B1/B2：截断必须保留 default，否则 `/mock` 会 406。

    旧实现按 id 升序截前 200：default 建得早会保留，但"default + 200 条"时
    第 201 位的**唯一命中模板**被丢掉 → 选错模板；default 在第 201 位时直接
    406（"有兜底却返回未匹配"）。新实现按选择语义排序（default 优先）并下推
    SQL LIMIT。
    """
    p = await _seed_project(session, code="truncdef")
    api = Api(project_id=p.id, method="GET", path="/d", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add_all([
        ApiExample(api_id=api.id, name=f"n{i}", is_default=False,
                   match_query={"q": f"v{i}"}, response_body="n")
        for i in range(200)
    ])
    await session.commit()
    # default **最后建**（id 最大）：按 id 截断会把它丢掉 → 406
    default = ApiExample(
        api_id=api.id, name="DEFAULT", is_default=True, response_body="d",
        sort_order=9999,
    )
    session.add(default)
    await session.commit()

    r = await match_request(session, "truncdef", "GET", "/d", {}, {})
    assert r is not None and r.example is not None
    assert r.example.is_default is True, "default 被截断掉了（会变成 406）"


@pytest.mark.asyncio
async def test_examples_truncation_keeps_highest_priority_specific(session):
    """第 28 轮 B1：截断顺序必须与选择语义同口径（sort_order 小者优先）。"""
    p = await _seed_project(session, code="truncspec")
    api = Api(project_id=p.id, method="GET", path="/s", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    # 200 条不命中的占位 + 1 条 sort_order=-1 的精确命中（最后创建）
    session.add_all([
        ApiExample(api_id=api.id, name=f"x{i}", is_default=False,
                   match_query={"q": f"v{i}"}, response_body="x")
        for i in range(200)
    ])
    hit = ApiExample(api_id=api.id, name="SPECIFIC", is_default=False,
                     sort_order=-1, match_query={"q": "hit"}, response_body="h")
    session.add(hit)
    await session.commit()
    await session.refresh(hit)

    r = await match_request(session, "truncspec", "GET", "/s", {}, {"q": "hit"})
    assert r is not None and r.example is not None
    assert r.example.id == hit.id, "高优先级命中模板被按 id 截断了"


def test_warn_throttled_logs_once_per_key(caplog):
    """第 29 轮 #8：限流 helper 本身要有守卫（同 key 60s 一行、不同 key 各自一行）。"""
    import logging

    from app.services import mock_router as mr

    mr._truncate_warn_at.clear()
    with caplog.at_level(logging.WARNING):
        mr._warn_throttled(("t", "1"), ("hello %s %d", "x", 1))
        mr._warn_throttled(("t", "1"), ("hello %s %d", "x", 1))
        mr._warn_throttled(("t", "2"), ("other",))
    assert [r.getMessage() for r in caplog.records] == ["hello x 1", "other"]


@pytest.mark.asyncio
async def test_candidate_limit_boundary_200_vs_201(session, caplog):
    """第 29 轮 #8：恰好 200 条**不能**误报告警；201 条才告警。

    `limit(N+1)` + `> N` 的边界：`>=` 或漏掉 +1 都会在这里暴露。
    """
    import logging

    from app.services import mock_router as mr

    for n, expect_warn in ((200, False), (201, True)):
        code = f"bound{n}"
        p = await _seed_project(session, code=code)
        session.add_all([
            Api(project_id=p.id, method="GET", path=f"/b{i}", match_type="exact")
            for i in range(n)
        ])
        await session.commit()
        mr._truncate_warn_at.clear()
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            await match_request(session, code, "GET", "/nope", {}, {})
        warned = any("候选接口超过上限" in r.getMessage() for r in caplog.records)
        assert warned is expect_warn, f"n={n} 的告警判定不对"


@pytest.mark.asyncio
async def test_candidate_matching_batches_regex_eval(session, monkeypatch):
    """第 31 轮：N 个 regex/template 候选只做**一次** regex_eval（原来 N 次 IPC）。"""
    from app.services import regex_isolated as ri

    p = await _seed_project(session, code="batch")
    session.add_all([
        Api(project_id=p.id, method="GET", path=f"/r{i}/\\d+", match_type="regex")
        for i in range(20)
    ])
    await session.commit()

    import threading

    calls: list[int] = []
    threads: list[str] = []
    orig = ri.regex_eval

    def counting(items):
        calls.append(len(items))
        threads.append(threading.current_thread().name)
        return orig(items)

    monkeypatch.setattr(ri, "regex_eval", counting)
    r = await match_request(session, "batch", "GET", "/r3/42", {}, {})
    assert r is not None and r.api.path == "/r3/\\d+"
    assert len(calls) == 1, f"regex_eval 被调了 {len(calls)} 次"
    assert calls[0] == 20
    # 第 31 轮：匹配在**专用有界池**里跑，不占默认执行器
    assert threads[0].startswith("offload"), f"没走专用池：{threads[0]}"


@pytest.mark.asyncio
async def test_match_request_budget_covers_select_example(session):
    """第 36 轮 P1：预算窗口必须包住 `select_example`（不只是 `_match_all`）。

    审计实测：上一版 `finally` 只包住第一跳，`select_example` 在窗口外，
    40 条互异炸弹 example 实测 5.876s（与未加预算逐点等价）；80 条 11.735s。
    修复后请求预算 4s 封顶。阈值 5.0s：未修复时 5.9s 会红。
    """
    import time as _time

    p = await _seed_project(session, code="reqbudget")
    api = Api(project_id=p.id, method="GET", path="/b", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    # ⚠️ 必须全部与 text 的字符族**真正交互**：上一版用 26 个字母轮换，
    # 只有首字符匹配 text 的那几条会炸，实测只 1.47s（假绿）。
    bombs = []
    for i in range(40):
        bombs.append(ApiExample(
            api_id=api.id, name=f"b{i}", is_default=False,
            # 互不相同、且都灾难：`(?:a+)+<数字>$` 在 "aaa…!" 上枚举所有切分
            match_query={"q": {"operator": "matches", "value": rf"(?:a+)+{i}$"}},
            response_body="x",
        ))
    session.add_all(bombs)
    await session.commit()

    from app.services.regex_isolated import _clear_poison
    _clear_poison()
    t0 = _time.perf_counter()
    r = await match_request(
        session, "reqbudget", "GET", "/b", {}, {"q": "a" * 40 + "!"}
    )
    total = _time.perf_counter() - t0
    assert r is not None
    # 阈值 6.0：修复后实测 4.35-4.55s（CI 负载下到过 4.9s），
    # 未修复实测 12.6-14.8s —— 两端仍有 2 倍以上分离度（第 37 轮 F7）。
    assert total < 6.0, (
        f"请求预算没有覆盖 select_example：{total:.2f}s（未修复实测 12.6s+）"
    )


# =========================================================================
# 「保留但不生效」匹配条件（enabled: false / disabled: true）
# -------------------------------------------------------------------------
# 用户口径：复选框未勾选 ≠ 丢弃条件 —— 后端必须**存着**，只是不参与匹配。
# 存储形态：{"operator": ..., "value": ..., "enabled": false}（JSON 内容变化，
# 无 DDL；缺键 = 生效，所以存量字符串/operator dict 零迁移）。
# =========================================================================


def _off(op: str = "equalTo", value: str = "x") -> dict:
    """构造一条「保留但不生效」的条件。"""
    return {"operator": op, "value": value, "enabled": False}


# ---------------- all 模式：禁用条件不参与「必须满足」 ----------------

def test_all_mode_single_disabled_cond_is_skipped():
    ex = _ex(
        "e",
        match_query={"q": "1", "env": _off("equalTo", "prod")},
    )
    # 只带生效条件：命中（禁用条件不参与「必须满足」）
    assert _example_matches(ex, {}, {"q": "1"}) is True
    # 禁用条件给了不同值也不影响
    assert _example_matches(ex, {}, {"q": "1", "env": "dev"}) is True
    # 生效条件仍严格
    assert _example_matches(ex, {}, {"q": "2"}) is False
    assert _example_matches(ex, {}, {}) is False


def test_all_mode_disabled_cond_in_header_group():
    """四组条件同一口径：Header 组里被禁用的条件也不参与判定。"""
    ex = _ex(
        "e",
        match_headers={"X-Tag": "vip", "X-Debug": _off("exists", "")},
        match_body={"level": _off("equalTo", "9")},
    )
    assert _example_matches(ex, {"x-tag": "vip"}, {}, None) is True
    # 生效的 header 不满足 → 不命中
    assert _example_matches(ex, {"x-tag": "normal"}, {}, None) is False


def test_all_mode_all_conds_disabled_equals_no_condition():
    ex = _ex(
        "e",
        match_query={"a": _off("equalTo", "1"), "b": _off("contains", "2")},
        match_path_params={"id": _off("equalTo", "9")},
    )
    # 等价于「没有条件」：任何请求都命中，精确度 (0,0,0)
    assert _example_matches(ex, {}, {}) is True
    assert _example_matches(ex, {}, {"a": "zzz"}) is True
    assert _example_match_score(ex, {}, {}) == (0, 0, 0)
    assert has_enabled_conditions(ex) is False


def test_all_disabled_non_default_does_not_shadow_default():
    """有显式 default 时，全部取消勾选的非 default 模板不参选。

    否则它会凭 (0,0,0) + 「非 default 优先」吞掉 default 兜底。
    没有显式 default 时，若它是最小 id，按 2026-11-08 规则它就是虚拟默认
    本身（生产对象必有 id；id=None 只出现在未 flush 的测试对象里）。
    """
    d = _ex("d", default=True)
    off = _ex("off", match_query={"q": _off("equalTo", "1")})
    assert select_example([d, off], {}, {}) is d
    off.id = 1
    assert select_example([off], {}, {}) is off


def test_all_disabled_default_is_still_catch_all():
    """default 模板全部取消勾选 = 纯兜底（与空条件 default 同口径）。"""
    d = _ex("d", default=True, match_query={"q": _off("equalTo", "1")})
    assert select_example([d], {}, {"anything": "x"}) is d


# ---------------- 精确度：禁用条件不计入「条件总数」 ----------------

def test_disabled_conds_not_counted_in_score():
    """「条件多但都禁用」不能靠条数压过真正精确的模板。"""
    one = _ex("one", match_query={"kw": "ZX"})
    padded = _ex(
        "padded",
        match_query={
            "kw": "ZX",
            "x": _off("equalTo", "yyyy"),
            "y": _off("matches", "zzzz"),
        },
    )
    assert _example_match_score(one, {}, {"kw": "ZX"}) == (1, 1, 2)
    # 与 one 完全同分：多出来的两条禁用条件不贡献条数/强约束/值长度
    assert _example_match_score(padded, {}, {"kw": "ZX"}) == (1, 1, 2)


def test_mixed_enabled_disabled_precision_ordering():
    """混合排序：生效条件多的模板胜出（与禁用条数无关）。"""
    more_enabled = _ex("more", match_query={"a": "1", "b": "2"})
    padded = _ex(
        "padded",
        match_query={"a": "1", "b": _off("equalTo", "2"), "c": _off("equalTo", "3")},
    )
    req = {"a": "1", "b": "2"}
    assert _example_match_score(more_enabled, {}, req) == (2, 2, 2)
    assert _example_match_score(padded, {}, req) == (1, 1, 1)
    assert select_example([padded, more_enabled], {}, req) is more_enabled
    # 反序也要赢（不是靠顺序蒙对的）
    assert select_example([more_enabled, padded], {}, req) is more_enabled


def test_disabling_one_cond_keeps_other_conds_strict():
    """只关掉其中一条：另一条仍然严格生效（不是把整组一起关掉）。"""
    ex = _ex("e", match_query={"a": "1", "b": _off("equalTo", "2")})
    assert _example_matches(ex, {}, {"a": "1"}) is True
    assert _example_matches(ex, {}, {"a": "x"}) is False


# ---------------- 存量老数据 / 别名 / fail-safe ----------------

def test_legacy_conditions_unaffected():
    """存量数据（字符串条件、operator dict）完全不受新键影响。"""
    legacy_str = _ex("s", match_query={"q": "vip"})
    legacy_dict = _ex("d", match_query={"q": {"operator": "contains", "value": "vi"}})
    assert _example_matches(legacy_str, {}, {"q": "vip"}) is True
    assert _example_matches(legacy_dict, {}, {"q": "vip"}) is True
    # 精确度口径不变：equalTo 强于 contains
    assert select_example([legacy_dict, legacy_str], {}, {"q": "vip"}) is legacy_str
    # _parse_cond 遇到新键不报错、不丢 operator/value
    assert _parse_cond({"operator": "contains", "value": "vi", "enabled": False}) == (
        "contains",
        "vi",
    )
    assert _parse_cond("vip") == ("equalTo", "vip")


def test_enabled_true_behaves_like_missing_key():
    ex = _ex("e", match_query={"q": {"operator": "equalTo", "value": "1", "enabled": True}})
    assert _example_matches(ex, {}, {"q": "1"}) is True
    assert _example_matches(ex, {}, {}) is False
    assert has_enabled_conditions(ex) is True


def test_disabled_alias_key_supported():
    """兼容别名 {"disabled": true}（前端/外部导入两种写法都能落地）。"""
    ex = _ex("e", match_query={"q": {"operator": "equalTo", "value": "1", "disabled": True}})
    assert _example_matches(ex, {}, {}) is True
    assert has_enabled_conditions(ex) is False
    # disabled: false 不误伤
    on = _ex("on", match_query={"q": {"operator": "equalTo", "value": "1", "disabled": False}})
    assert _example_matches(on, {}, {}) is False


def test_unknown_enabled_value_fails_safe_to_enabled():
    """无法识别的值按「生效」处理：宁可多匹配，也不静默跳过用户的条件。"""
    ex = _ex("e", match_query={"q": {"operator": "equalTo", "value": "1", "enabled": "false"}})
    assert _example_matches(ex, {}, {}) is False


# ---------------- 周边口径：406 提示 / 保存校验 / match-test 诊断 ----------------

def test_missing_condition_keys_skips_disabled():
    ex = _ex(
        "e",
        match_headers={"X-A": "1"},
        match_query={"q": {"operator": "equalTo", "value": "1", "enabled": False}},
    )
    assert missing_condition_keys([ex], {}, {}) == ["请求头 x-a"]


def test_validate_match_regexes_skips_disabled_matches():
    """关掉的坏正则不挡保存、不占试跑预算；重新勾选仍会被校验拦下。"""
    assert validate_match_regexes(
        {"a": {"operator": "matches", "value": "(", "enabled": False}}
    ) == 0
    with pytest.raises(ValueError):
        validate_match_regexes({"a": {"operator": "matches", "value": "(", "enabled": True}})


def test_diagnose_mismatch_skips_disabled_condition():
    from app.routers.examples import _diagnose_mismatch

    ex = _ex(
        "e",
        match_query={"q": {"operator": "equalTo", "value": "1", "enabled": False}, "r": "2"},
    )
    reason = _diagnose_mismatch(ex, {}, {})
    # 原因只能指向生效的 r，不能指着被禁用的 q 说「缺少查询参数」
    assert "查询参数 r" in reason
    assert "查询参数 q" not in reason


def test_bodiless_body_cond_guard_ignores_disabled():
    from app.errors import AppError
    from app.routers.examples import _reject_body_conds_on_bodiless_method

    # 全禁用 → 死条件已失效，不该拦保存
    _reject_body_conds_on_bodiless_method(
        "GET", {"a": {"operator": "equalTo", "value": "1", "enabled": False}}
    )
    with pytest.raises(AppError):
        _reject_body_conds_on_bodiless_method(
            "GET", {"a": {"operator": "equalTo", "value": "1", "enabled": True}}
        )


@pytest.mark.asyncio
async def test_disabled_cond_round_trips_through_db_and_routing(session):
    """落库往返：禁用条件真的**存在 JSON 列里**，且运行时被跳过。"""
    p = await _seed_project(session, "enableddb")
    api = Api(project_id=p.id, method="GET", path="/e", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    conds = {
        "plan": "pro",
        "env": {"operator": "equalTo", "value": "prod", "enabled": False},
    }
    vip = ApiExample(api_id=api.id, name="vip", match_query=conds)
    fallback = ApiExample(api_id=api.id, name="fallback", is_default=True)
    session.add_all([vip, fallback])
    await session.commit()
    await session.refresh(vip)

    # 库里原样保留 operator/value/enabled（不是丢弃）
    assert vip.match_query == conds

    hit = await match_request(session, "enableddb", "GET", "/e", {}, {"plan": "pro"})
    assert hit is not None and hit.example is not None
    assert hit.example.name == "vip"

    # 生效条件不满足 → 回落到 default（禁用条件没有把模板变成永不命中）
    miss = await match_request(session, "enableddb", "GET", "/e", {}, {})
    assert miss is not None and miss.example is not None
    assert miss.example.name == "fallback"


@pytest.mark.asyncio
async def test_match_request_renders_vars_before_example_selection(session, monkeypatch):
    """真跑链路：条件里的 `${vars.*}` 在选模板前渲染，并把 vars_ctx 交给路由器复用。"""
    p = await _seed_project(session, "matchvars")
    api = Api(project_id=p.id, method="GET", path="/v", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    hit = ApiExample(
        api_id=api.id, name="hit",
        match_headers={"X-Uid": {"operator": "equalTo", "value": "${vars.global.uid}"}},
        response_body="hit",
    )
    fallback = ApiExample(api_id=api.id, name="fallback", is_default=True)
    session.add_all([hit, fallback])
    await session.commit()
    session.add(BankVariable(project_id=p.id, name="uid", value="7"))
    await session.commit()
    mock_cache.clear()

    # 命中后路由器复用 result.vars_ctx：不允许再查一次变量表。
    calls: list[tuple] = []
    real_load = mr.load_bank_vars

    async def _counted_load(sess, project_id, api_id):
        calls.append((project_id, api_id))
        return await real_load(sess, project_id, api_id)

    monkeypatch.setattr(mr, "load_bank_vars", _counted_load)

    r = await match_request(
        session, "matchvars", "GET", "/v", {"x-uid": "7"}, {},
    )
    assert r is not None and r.example is not None
    assert r.example.name == "hit"
    assert r.vars_ctx == {"global": {"uid": "7"}, "interface": {}}
    assert calls == [(p.id, api.id)]


@pytest.mark.asyncio
async def test_match_request_only_loads_vars_when_conditions_need_them(session, monkeypatch):
    """禁用 / exists 条件里的 `${...}` 不算需要变量：常规请求零额外查询。"""
    p = await _seed_project(session, "varnoload")
    api = Api(project_id=p.id, method="GET", path="/n", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    cond = ApiExample(
        api_id=api.id, name="cond",
        match_query={
            "present": {"operator": "exists", "value": "${vars.global.x}"},
            "off": {
                "operator": "equalTo", "value": "${vars.global.x}",
                "enabled": False,
            },
        },
    )
    session.add(cond)
    await session.commit()
    mock_cache.clear()

    calls: list[tuple] = []

    async def _counted_load(sess, project_id, api_id):
        calls.append((project_id, api_id))
        return {"x": "X"}, {}

    monkeypatch.setattr(mr, "load_bank_vars", _counted_load)
    r = await match_request(session, "varnoload", "GET", "/n", {}, {"present": "1"})
    assert r is not None and r.example is not None
    assert r.example.name == "cond"
    assert r.vars_ctx is None
    assert calls == []


@pytest.mark.asyncio
async def test_router_reuses_vars_ctx_without_second_bank_load(session, monkeypatch):
    """真 /mock 请求：命中条件后路由器不再查一次变量表。"""
    p = await _seed_project(session, "reusectx")
    api = Api(project_id=p.id, method="GET", path="/r", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    hit = ApiExample(
        api_id=api.id, name="hit",
        match_query={"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}},
        response_format="json",
        response_body='{"uid": "${vars.global.uid}"}',
    )
    fallback = ApiExample(api_id=api.id, name="fallback", is_default=True)
    session.add_all([hit, fallback])
    await session.commit()
    session.add(BankVariable(project_id=p.id, name="uid", value="7"))
    await session.commit()
    mock_cache.clear()

    from httpx import ASGITransport, AsyncClient

    from app.main import app as fastapi_app
    from app.routers import mock as mock_module

    real_router_load = mock_module._load_bank_vars
    router_calls: list[tuple] = []

    async def _router_load(sess, project_id, api_id):
        router_calls.append((project_id, api_id))
        return await real_router_load(sess, project_id, api_id)

    monkeypatch.setattr(mock_module, "_load_bank_vars", _router_load)
    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test",
    ) as client:
        resp = await client.get("/mock/reusectx/r", params={"uid": "7"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"uid": "7"}
    assert router_calls == [], "vars_ctx 已由 match_request 带出，路由器不得二次查询"


@pytest.mark.asyncio
async def test_multipart_body_matches_body_condition(session):
    """真跑 multipart 原文（浏览器 FormData 形状）必须解出字段。

    判别力：从 ``_parse_body`` 摘掉 multipart 分支 → 正文落回 ``parse_qsl``
    （键变成 ``--X\\r\\nContent-Disposition…`` 垃圾）→ 本测试断言失败。
    """
    p = await _seed_project(session, code="mp")
    api = Api(project_id=p.id, method="POST", path="/orders", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id,
        name="paid",
        is_default=True,
        match_body={"status": {"operator": "equalTo", "value": "paid"}},
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    boundary = "----X"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="status"\r\n\r\n'
        "paid\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="amount"\r\n\r\n'
        "12\r\n"
        f"--{boundary}--\r\n"
    )
    hit = await match_request(session, "mp", "POST", "/orders", {}, {}, body)
    assert hit is not None
    assert hit.example is not None and hit.example.id == ex.id
