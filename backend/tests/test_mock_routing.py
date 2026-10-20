"""Mock 路由端到端测试。

起 FastAPI 应用 → 发请求 → 验证返回 + 日志落库。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password


async def _seed_project(session, code: str = "demo"):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id, global_headers={"X-Mock": "1"})
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


@pytest.mark.asyncio
async def test_mock_returns_default_example(session):
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id,
        name="default",
        is_default=True,
        status_code=200,
        response_body='{"hello":"world"}',
        response_headers={"X-Example": "default"},
    )
    session.add(ex)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/users")
    assert r.status_code == 200
    assert r.json() == {"hello": "world"}
    # 项目 global_headers + example headers 都要附加
    assert r.headers.get("X-Mock") == "1"
    assert r.headers.get("X-Example") == "default"
    assert r.headers.get("content-type", "").startswith("application/json")


@pytest.mark.asyncio
async def test_mock_writes_log(session):
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="POST", path="/echo", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(api_id=api.id, is_default=True, response_body='{"ok":true}')
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/mock/demo/echo?x=1", json={"hi": 1})
    assert r.status_code == 200

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].project_id == p.id
    assert logs[0].api_id == api.id
    assert logs[0].response_status == 200
    assert logs[0].matched_rule == "exact"
    assert logs[0].request_query == {"x": "1"}


@pytest.mark.asyncio
async def test_mock_not_matched_returns_404_and_logs(session):
    p = await _seed_project(session)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/no-such-path")
    assert r.status_code == 404

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].response_status == 404
    assert logs[0].matched_rule == "not_found_api"
    body = r.json()
    assert body["error"] == "not_found_api" and body["message"] == "not found api"
    assert "suggestions" in body


@pytest.mark.asyncio
async def test_mock_unknown_project_404(session):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/no-project/anything")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_mock_template_path_params(session):
    p = await _seed_project(session)
    api = Api(
        project_id=p.id,
        method="GET",
        path="/orders/{id}",
        match_type="template",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(api_id=api.id, is_default=True, response_body='{"ok":1}')
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/orders/42")
    assert r.status_code == 200

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert logs[0].matched_rule == "template"


@pytest.mark.asyncio
async def test_mock_api_v1_not_affected(session):
    """以 /api/v1 开头的请求不应被 mock 引擎处理。"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_mock_header_match_selects_example(session):
    """带 X-Tag=vip 的请求选 vip example，否则 default。"""
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    session.add_all(
        [
            ApiExample(
                api_id=api.id,
                name="default",
                is_default=True,
                response_body='"default"',
            ),
            ApiExample(
                api_id=api.id,
                name="vip",
                is_default=False,
                match_headers={"X-Tag": "vip"},
                response_body='"vip"',
            ),
        ]
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        normal = await c.get("/mock/demo/users")
        vip = await c.get("/mock/demo/users", headers={"X-Tag": "vip"})
    assert normal.json() == "default"
    assert vip.json() == "vip"



@pytest.mark.asyncio
async def test_mock_api_without_example_returns_406_and_logs(session):
    """命中接口但该接口下没有可用响应模板 -> 406 + not_matched。"""
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/orders", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/orders")
    assert r.status_code == 406
    body = r.json()
    assert body["error"] == "not_matched" and body["message"] == "not found matched"
    assert "missing" in body

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].response_status == 406
    assert logs[0].matched_rule == "not_matched"
    assert logs[0].api_id == api.id


@pytest.mark.asyncio
async def test_404_suggests_similar_apis(session):
    """REQ-026：404 响应带最疑似的 3 个接口。"""
    p = await _seed_project(session)
    for path in ["/orders/list", "/orders/detail", "/users"]:
        session.add(Api(project_id=p.id, method="GET", path=path, match_type="exact"))
    await session.commit()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/orders/lizt")
    assert r.status_code == 404
    sug = r.json()["suggestions"]
    assert len(sug) == 3
    assert sug[0]["path"] == "/orders/list"


@pytest.mark.asyncio
async def test_406_reports_missing_keys(session):
    """REQ-026：406 响应指出各模板缺失的关键条件键。"""
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/q", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="v", is_default=True,
                           match_query={"version": "v2", "debug": {"operator": "exists", "value": ""}},
                           match_headers={"X-Tag": "vip"}))
    await session.commit()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/q")
    assert r.status_code == 406
    missing = r.json()["missing"]
    assert "query 参数 version" in missing and "请求头 x-tag" in missing
    # exists 类不提示（缺失也可能命中，不误导）
    assert not any("debug" in m for m in missing)


@pytest.mark.asyncio
async def test_mock_disabled_project_returns_503(session):
    """禁用项目 Mock 返回 503（命中与未命中路径都一样）；重新启用后恢复。"""
    p = await _seed_project(session, code="disproj")
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="default", is_default=True,
                           status_code=200, response_body='{"ok":true}'))
    await session.commit()

    # 禁用前正常
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/disproj/users")
        assert r.status_code == 200, r.text

        p.is_disabled = True
        await session.commit()

        # 命中路径 → 503
        r = await c.get("/mock/disproj/users")
        assert r.status_code == 503, r.text
        assert r.json()["error"] == "project_disabled"
        # 未命中路径 → 同样 503（而非 404）
        r = await c.get("/mock/disproj/no-such-path")
        assert r.status_code == 503, r.text

        p.is_disabled = False
        await session.commit()

        r = await c.get("/mock/disproj/users")
        assert r.status_code == 200, r.text


def test_suggest_apis_is_bounded_on_huge_sub_path():
    """404 建议路径必须限长/限候选（第 17 轮审计 P1-1）。

    免认证 404 路径：`sub_path` 由请求方控制（8KB 可达），`SequenceMatcher.ratio()`
    是 O(len1×len2) —— 1000 个接口 × 8KB 实测 3.4s，全程在事件循环里同步跑。
    """
    import time
    from types import SimpleNamespace

    from app.services.mock_router import suggest_apis

    apis = [SimpleNamespace(method="GET", path=f"/api/item{i}", name=f"a{i}")
            for i in range(1000)]
    # 前缀与某个候选**高度相似**（quick_ratio 高）→ 旧实现会真的对每个候选算
    # O(len1×len2) 的 ratio()。只截长还不够：quick_ratio 预筛对"相似的长串"无效。
    huge = "/api/item0" + "a" * 8000
    t0 = time.perf_counter()
    out = suggest_apis(apis, "GET", huge)
    dt = time.perf_counter() - t0
    assert dt < 0.5, f"suggest_apis 退化了：8KB 路径 × 1000 接口用了 {dt:.2f}s"
    assert len(out) == 3


def test_suggest_apis_keeps_the_exact_ranking_for_normal_paths():
    """限长之后必须**直接算精确 ratio**：与不限长的旧实现在 ≤1000 候选上逐条一致。

    第 18 轮审计 P3-3：曾用"quick_ratio 上界与精确值混排"，500 组随机短路径里
    top-1 变了 187 次（上界 0.49 压过真实 0.45）。
    """
    import random
    from difflib import SequenceMatcher
    from types import SimpleNamespace

    from app.services.mock_router import suggest_apis

    def old_suggest(apis, method, sub_path, limit=3):
        scored = [
            (a.method == method,
             SequenceMatcher(None, sub_path, a.path or "").ratio(), a)
            for a in apis
        ]
        scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [a.path for _, _, a in scored[:limit]]

    random.seed(7)
    apis = [
        SimpleNamespace(
            method=random.choice(["GET", "POST"]),
            path="/api/" + "".join(random.choice("abc/12")
                                   for _ in range(random.randint(2, 20))),
            name="x",
        )
        for _ in range(300)
    ]
    for _ in range(200):
        sp = "/api/" + "".join(random.choice("abc/12")
                               for _ in range(random.randint(1, 20)))
        m = random.choice(["GET", "POST"])
        assert [x["path"] for x in suggest_apis(apis, m, sp)] == old_suggest(
            apis, m, sp
        )


def test_suggest_apis_does_not_mix_quick_ratio_with_exact_ratio():
    """确定性的混排反例（第 18 轮审计 P3-3）。

    sub="abcdefghij"：
      X="ihhijdcihjc"    quick=0.476（<0.5 → 旧实现拿**上界**参与排序） exact=0.286
      Y="ajghjcjaibaadd" quick=0.667（≥0.5 → 旧实现拿**精确值**）      exact=0.333
    旧实现：X(0.476) 压过 Y(0.333) → X 第一；精确排序应当是 Y 第一。
    """
    from types import SimpleNamespace

    from app.services.mock_router import suggest_apis

    apis = [
        SimpleNamespace(method="GET", path="ihhijdcihjc", name="x"),
        SimpleNamespace(method="GET", path="ajghjcjaibaadd", name="y"),
    ]
    out = [x["path"] for x in suggest_apis(apis, "GET", "abcdefghij")]
    assert out[0] == "ajghjcjaibaadd", out


@pytest.mark.asyncio
async def test_406_diagnostics_truncated_flag(session):
    """第 30 轮 B-1：诊断只覆盖前 200 条模板时，响应必须告诉客户端。

    200 条不提示；201 条提示（否则 `missing` 看起来像完整结论）。
    """
    for n, expect in ((200, False), (201, True)):
        code = f"diag{n}"
        p = await _seed_project(session, code=code)
        api = Api(project_id=p.id, method="GET", path="/x", match_type="exact")
        session.add(api)
        await session.commit()
        await session.refresh(api)
        session.add_all([
            ApiExample(api_id=api.id, name=f"e{i}", is_default=False,
                       match_query={"q": f"v{i}"}, response_body="{}")
            for i in range(n)
        ])
        await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.get(f"/mock/{code}/x")
        assert r.status_code == 406, r.text
        body = r.json()
        assert ("diagnostics_truncated" in body) is expect
        assert body["error"] == "not_matched"


@pytest.mark.asyncio
async def test_mock_skips_disabled_response_header(session):
    """「保留但不生效」的响应头不下发（第 82 轮）。

    形态：{"X-Off": {"value": "2", "enabled": false}}。
    启用的头照常下发；禁用的头**不出现在响应里**；
    存量纯字符串形态行为不变。
    """
    p = await _seed_project(session, code="rhskip")
    api = Api(project_id=p.id, method="GET", path="/rh", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(
            api_id=api.id,
            name="default",
            is_default=True,
            status_code=200,
            response_body='{"ok":1}',
            response_headers={
                "X-On": "1",
                "X-Off": {"value": "2", "enabled": False},
                "X-Plain": "3",
            },
        )
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/rhskip/rh")

    assert r.status_code == 200
    assert r.headers.get("X-On") == "1"
    assert r.headers.get("X-Plain") == "3"      # 存量字符串形态不受影响
    assert r.headers.get("X-Off") is None       # 禁用的不下发
