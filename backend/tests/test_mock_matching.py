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
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.mock_router import (
    match_request,
    select_example,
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

