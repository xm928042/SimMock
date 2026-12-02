"""API CRUD 接口测试。

覆盖：
- 创建（合法 / method 非法 / path 缺斜杠 / regex 不可编译 / directory 非本项目）
- 列表（分页 + 过滤）
- 详情 / 修改 / 删除
- batch-move
- 权限（非成员 403）
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str = "alice", code: str = "demo"):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


@pytest.mark.asyncio
async def test_create_api_basic(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "get", "path": "/users/{id}", "match_type": "template"},
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["method"] == "GET"  # 自动 upper
    assert body["path"] == "/users/{id}"
    assert body["match_type"] == "template"
    assert body["priority"] == 0


@pytest.mark.asyncio
async def test_create_api_invalid_method(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "WAT", "path": "/x"},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_create_api_path_missing_slash(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "users"},
        )
        assert r.status_code == 201
        assert r.json()["path"] == "/users"

        r_blank = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "   "},
        )
    assert r_blank.status_code == 422


@pytest.mark.asyncio
async def test_create_api_invalid_regex(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={
                "method": "GET",
                "path": "/[unclosed",
                "match_type": "regex",
            },
        )
    assert r.status_code == 400
    assert "regex" in r.json()["message"] or "正则" in r.json()["message"]


@pytest.mark.asyncio
async def test_create_api_directory_in_other_project(session):
    _, p1 = await _seed(session, "alice", "p1")
    u, p2 = await _seed(session, "bob", "p2")
    d = Directory(project_id=p2.id, parent_id=0, name="x")
    session.add(d)
    await session.commit()
    await session.refresh(d)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p1.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "/x", "directory_id": d.id},
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_list_apis_pagination_and_filter(session):
    _, project = await _seed(session)
    for i in range(5):
        session.add(
            Api(
                project_id=project.id,
                directory_id=0,
                method="GET" if i % 2 == 0 else "POST",
                path=f"/x/{i}",
                match_type="exact",
            )
        )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/apis?page=1&page_size=2",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 5
        assert len(body["items"]) == 2

        r2 = await c.get(
            f"/api/v1/projects/{project.id}/apis?method=post",
            headers=_bearer("alice"),
        )
        assert r2.json()["total"] == 2


@pytest.mark.asyncio
async def test_get_api_detail(session):
    _, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(f"/api/v1/apis/{api.id}", headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["id"] == api.id


@pytest.mark.asyncio
async def test_update_api(session):
    _, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/x", priority=0)
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/apis/{api.id}",
            headers=_bearer("alice"),
            json={"priority": 10, "name": "updated"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["priority"] == 10
    assert body["name"] == "updated"


@pytest.mark.asyncio
async def test_delete_api(session):
    _, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/apis/{api.id}", headers=_bearer("alice"))
        assert r.status_code == 204
        r2 = await c.get(f"/api/v1/apis/{api.id}", headers=_bearer("alice"))
        assert r2.status_code == 404


@pytest.mark.asyncio
async def test_batch_move(session):
    _, project = await _seed(session)
    d = Directory(project_id=project.id, parent_id=0, name="target")
    session.add(d)
    await session.commit()
    await session.refresh(d)

    api_ids = []
    for i in range(3):
        a = Api(project_id=project.id, method="GET", path=f"/x/{i}")
        session.add(a)
        await session.commit()
        await session.refresh(a)
        api_ids.append(a.id)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis/batch-move",
            headers=_bearer("alice"),
            json={"api_ids": api_ids, "target_directory_id": d.id},
        )
        assert r.status_code == 204

        r2 = await c.get(
            f"/api/v1/projects/{project.id}/apis?directory_id={d.id}",
            headers=_bearer("alice"),
        )
        assert r2.json()["total"] == 3


@pytest.mark.asyncio
async def test_non_member_cannot_create_api(session):
    _, project = await _seed(session, "alice", "p1")
    # bob 是另一个用户，不是 project 的成员
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("bob"),
            json={"method": "GET", "path": "/x"},
        )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_clone_api_copies_examples_and_picks_unique_path(session):
    """POST /apis/{id}/clone：复制 API 及全部 example；path 保持不变、名称加（副本）。

    高频场景：基于一个调好的 mock 接口做小改（换状态码、换 body 一部分），
    手动复制非常痛苦——名字、headers、所有 example 都要重建一遍。
    """
    _, project = await _seed(session)
    api = Api(
        project_id=project.id,
        directory_id=0,
        method="GET",
        path="/orders/list",
        match_type="exact",
        priority=10,
        name="orders list",
        description="原始接口",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add_all([
        ApiExample(
            api_id=api.id, name="success",
            status_code=200, response_body='{"ok":1}', is_default=True,
            asset_delivery="attachment",
        ),
        ApiExample(
            api_id=api.id, name="forbidden",
            status_code=403, response_body='{"err":"forbidden"}',
            match_headers={"X-Role": "guest"},
        ),
    ])
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"),
        )
        assert r.status_code == 201, r.text
        body = r.json()
        # path 保持与源完全相同；名称追加（副本）以区分
        assert body["path"] == "/orders/list"
        assert body["method"] == "GET"
        assert body["match_type"] == "exact"
        assert body["priority"] == 10
        assert body["name"] == "orders list（副本）"
        # 列 example 验证：两条都复制；源的默认兜底在克隆里仍是默认
        # （约束按 api_id 生效，新 API 下无冲突；否则克隆后条件外请求会 406）
        ex_r = await c.get(
            f"/api/v1/apis/{body['id']}/examples", headers=_bearer("alice"),
        )
        # 源默认不受影响（仍在老 API 上）
        src_r = await c.get(
            f"/api/v1/apis/{api.id}/examples", headers=_bearer("alice"),
        )
        assert [e["name"] for e in src_r.json() if e["is_default"] is True] == ["success"]
    exs = ex_r.json()
    assert {e["name"] for e in exs} == {"success（副本）", "forbidden（副本）"}
    defaults = [e for e in exs if e["is_default"] is True]
    assert len(defaults) == 1
    assert defaults[0]["name"] == "success（副本）"
    # match_headers 透传
    forbidden = next(e for e in exs if e["name"] == "forbidden（副本）")
    assert forbidden["match_headers"] == {"X-Role": "guest"}
    # 展示档位随接口克隆一起复制（2026-10-22 P3-2）
    cloned_success = next(e for e in exs if e["name"] == "success（副本）")
    assert cloned_success["asset_delivery"] == "attachment"


@pytest.mark.asyncio
async def test_clone_api_path_collision_increments_suffix(session):
    """连续 clone 同一个 API：path 保持不变，名称依次（副本）、（副本）-2、（副本）-3。"""
    _, project = await _seed(session)
    api = Api(
        project_id=project.id, method="GET", path="/x", match_type="exact",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r1 = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"))
        r2 = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"))
        r3 = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"))
    # path 与源完全相同
    assert r1.json()["path"] == "/x"
    assert r2.json()["path"] == "/x"
    assert r3.json()["path"] == "/x"
    # 名称递增保证可区分（源无名称时回退用 path 做基名）
    assert r1.json()["name"] == "/x（副本）"
    assert r2.json()["name"] == "/x（副本）-2"
    assert r3.json()["name"] == "/x（副本）-3"


@pytest.mark.asyncio
async def test_clone_api_without_default_has_no_default(session):
    """源没有默认兜底时，克隆也不凭空造默认（红警继续提示，由用户一键新建）。"""
    _, project = await _seed(session)
    api = Api(
        project_id=project.id, method="GET", path="/nodefault",
        match_type="exact",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="cond-only", status_code=200))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/clone", headers=_bearer("alice"),
        )
        assert r.status_code == 201, r.text
        ex_r = await c.get(
            f"/api/v1/apis/{r.json()['id']}/examples", headers=_bearer("alice"),
        )
    exs = ex_r.json()
    assert len(exs) == 1
    assert all(e["is_default"] is False for e in exs)


@pytest.mark.asyncio
async def test_clone_api_requires_member(session):
    _, project = await _seed(session, "alice", "p1")
    api = Api(project_id=project.id, method="GET", path="/x", match_type="exact")
    session.add(api)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/apis/{api.id}/clone", headers=_bearer("bob"))
    assert r.status_code == 403


async def _shadow_setup(session):
    """覆盖预警用例共用数据：self=/abc(contains)，/dabc(contains)，
    /acb(contains)，/exact-dabc(exact)，POST /abc。"""
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="sh", name="sh", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    rows = [
        ("GET", "/abc", "contains"),
        ("GET", "/dabc", "contains"),
        ("GET", "/acb", "contains"),
        ("GET", "/exact-dabc", "exact"),
        ("GET", "/rd-001", "regex"),
        ("POST", "/abc", "contains"),
    ]
    for m, path, mt in rows:
        session.add(Api(project_id=p.id, method=m, path=path, match_type=mt))
    await session.commit()
    target = (await session.execute(
        select(Api).where(Api.path == "/abc", Api.method == "GET")
    )).scalars().one()
    return p, target


async def _shadow_get(p, target, params):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/apis/shadow-preview",
            params={"method": "GET", "exclude_api_id": target.id, **params},
            headers=_bearer("alice"),
        )
    assert r.status_code == 200, r.text
    return [a["path"] for a in r.json()]


@pytest.mark.asyncio
async def test_shadow_preview_contains_only_overlapping(session):
    """REQ-009：contains 按子串相交告警——/abc 命中 /dabc，不命中 /acb；
    不同 method 不告警；exact 对手因权重更高被过滤。"""
    p, target = await _shadow_setup(session)
    assert await _shadow_get(p, target, {"path": "abc", "match_type": "contains"}) == ["/dabc"]


@pytest.mark.asyncio
async def test_shadow_preview_regex_fullmatch(session):
    """REQ-009：regex 按 fullmatch 判定——abc 只命中自身（已排除）；
    /r.*-.* 命中同为 regex 的 /rd-001；权重更高的 contains 对手 /dabc
    永远优先命中，不告警；非法正则不告警。"""
    p, target = await _shadow_setup(session)
    assert await _shadow_get(p, target, {"path": "abc", "match_type": "regex"}) == []
    assert await _shadow_get(p, target, {"path": "/r.*-.*", "match_type": "regex"}) == ["/rd-001"]
    assert await _shadow_get(p, target, {"path": "/d.*", "match_type": "regex"}) == []
    assert await _shadow_get(p, target, {"path": "([", "match_type": "regex"}) == []


@pytest.mark.asyncio
async def test_shadow_preview_exact_never_warns(session):
    """REQ-009：切到 exact/template 不可能吞流量，直接不告警。"""
    p, target = await _shadow_setup(session)
    assert await _shadow_get(p, target, {"path": "abc", "match_type": "exact"}) == []
    assert await _shadow_get(p, target, {"path": "", "match_type": "contains"}) == []


@pytest.mark.asyncio
async def test_example_hits_counts(session):
    """REQ-005：模板近 N 天命中数。"""
    from app.models.request_log import RequestLog

    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="hits", name="hits", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/h")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    e1 = ApiExample(api_id=api.id, name="a", is_default=True)
    e2 = ApiExample(api_id=api.id, name="b")
    session.add_all([e1, e2])
    await session.commit()
    await session.refresh(e1)
    session.add(RequestLog(project_id=p.id, api_id=api.id, example_id=e1.id,
                           request_method="GET", request_path="/h",
                           response_status=200, matched_rule="exact"))
    session.add(RequestLog(project_id=p.id, api_id=api.id, example_id=e1.id,
                           request_method="GET", request_path="/h",
                           response_status=200, matched_rule="exact"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/apis/{api.id}/example-hits", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json() == {str(e1.id): 2}


@pytest.mark.asyncio
async def test_startup_audit_lists_rejected_regex_paths(session):
    """启动期体检要能列出**存量**里被安全闸拒绝的 regex path（第 21 轮自查）。

    运行时闸拒绝这些 path（接口永不匹配），但"首次命中才报"对低频接口太晚 ——
    启动时打一份可审计清单。
    """
    from app.main import audit_existing_regexes
    from app.models.api import Api
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="audit-rx", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="audit-rx", name="audit-rx", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    # 直接入库（绕过保存入口的校验，模拟"存量数据"）
    session.add(Api(project_id=p.id, method="GET", path="/(?:a+a)+",
                    match_type="regex"))
    session.add(Api(project_id=p.id, method="GET", path="/u/(?P<id>\\d+)",
                    match_type="regex"))
    await session.commit()

    bad = await audit_existing_regexes(session)
    paths = [b[2] for b in bad]
    assert "/(?:a+a)+" in paths
    assert "/u/(?P<id>\\d+)" not in paths


@pytest.mark.asyncio
async def test_shadow_preview_scans_past_first_200(session):
    """第 26 轮 P3-5：**先过滤再截断**。

    旧实现先 `rows[:200]` 再过滤 —— 第 201 条起真正会被吞的接口永远不出现在
    告警里，用户看着空清单以为安全。这里把唯一会命中的那条排在最后
    （按 path 排序 `/zzz-last` 在所有 `/aNNN` 之后）。
    """
    from app.models.api import Api
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="shadow201", name="shadow201", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    rows = [
        Api(project_id=p.id, method="GET", path=f"/a{i:03d}", match_type="contains")
        for i in range(205)
    ]
    rows.append(Api(project_id=p.id, method="GET", path="/zzz-last",
                    match_type="contains"))
    session.add_all(rows)
    await session.commit()
    await session.refresh(rows[0])

    paths = await _shadow_get(
        p, rows[0], {"path": "zzz", "match_type": "contains"}
    )
    assert "/zzz-last" in paths


@pytest.mark.asyncio
async def test_startup_audit_lists_adjacent_template_params(session):
    """第 26 轮 P3-4：启动体检与保存期判据同口径。

    `{a}{b}` 相邻参数会让生成的正则指数回溯（第 25 轮 P0-1），保存入口已拒；
    但**存量**（或绕过入口写入的数据）只能靠启动体检列出来。旧体检只查
    `match_type == "regex"` 的 `ensure_safe_regex`，看不见参数布局。
    """
    from app.main import audit_existing_regexes
    from app.models.api import Api
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="audit-tpl", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="audit-tpl", name="audit-tpl", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(Api(project_id=p.id, method="GET", path="/x/{a}{b}",
                    match_type="template"))
    session.add(Api(project_id=p.id, method="GET", path="/ok/{id}",
                    match_type="template"))
    await session.commit()

    bad = await audit_existing_regexes(session)
    sources = {(b[0], b[2]) for b in bad}
    assert ("api.path(template)", "/x/{a}{b}") in sources
    assert ("api.path(template)", "/ok/{id}") not in sources


def test_template_params_must_be_separated_by_slash():
    """第 32 轮 D2：`{a}-{b}` 的分隔符会被 `[^/]+` 吞掉 → 生成正则指数回溯。

    只拒"完全相邻"不够：8 个参数 + 61 字符实测 >8s（被 kill）。
    结构判据 = 参数之间的字面量必须含 `/`。
    """
    from app.schemas.api import validate_template_path

    with pytest.raises(ValueError, match="必须用 `/` 分隔"):
        validate_template_path("/x/{a}-{b}")
    with pytest.raises(ValueError, match="必须用 `/` 分隔"):
        # 8 个参数、`-` 分隔：这是实测 >8s 的那条
        validate_template_path("/x/" + "-".join(f"{{p{i}}}" for i in range(8)))
    # 合法形态照旧放行
    validate_template_path("/u/{id}/posts/{slug}")
    validate_template_path("/u/{id}")


def test_template_separator_error_message_offers_rewrite():
    """第 33 轮 D：文案必须给替代写法，不只是说"不行"。"""
    from app.schemas.api import validate_template_path

    with pytest.raises(ValueError) as e:
        validate_template_path("/files/{name}.{ext}")
    msg = str(e.value)
    # 三个要素：哪个参数、当前分隔符、怎么改
    assert "name" in msg and "ext" in msg
    assert "/{a}/{b}" in msg or "/{name}/{ext}" in msg, msg
