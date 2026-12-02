"""项目 CRUD 接口测试。

设计文档约束：
- project.code: 3-50 字符，^[a-zA-Z0-9_-]+$
- name: 1-100 字符
"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import hash_password, create_access_token


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_user(session, username: str, is_admin: bool = False):
    session.add(User(username=username, password_hash=hash_password("p"), is_admin=is_admin))
    await session.commit()


@pytest.mark.asyncio
async def test_create_project_success(session):
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "demo-1", "name": "Demo Project"},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["code"] == "demo-1"
        assert body["name"] == "Demo Project"
        assert body["is_public"] is False
        # 2026-11-08 裁决：base_path 不参与路由，字段整体下线。
        assert "base_path" not in body
        assert "id" in body
        # 新建项目默认保留 30 天（不是永久保留）
        assert body["log_retention_days"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload,expect_status,expect_days",
    [
        # 不传 → 默认 30
        ({}, 201, 30),
        # 显式任意天数（非旧下拉档位）→ 原样落库
        ({"log_retention_days": 45}, 201, 45),
        ({"log_retention_days": 1000}, 201, 1000),
        # 显式 null → 永久保留（存量项目的老语义仍然可达）
        ({"log_retention_days": None}, 201, None),
        # 越界 → 422，不静默夹到边界
        ({"log_retention_days": 0}, 422, None),
        ({"log_retention_days": 3651}, 422, None),
    ],
)
async def test_create_project_log_retention(session, payload, expect_status, expect_days):
    """日志保留期：新建默认 30 天，且可任意配置（1–3650）/ 显式永久保留。"""
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "ret-x", "name": "Retention", **payload},
        )
        assert r.status_code == expect_status, r.text
        if expect_status == 201:
            assert r.json()["log_retention_days"] == expect_days


@pytest.mark.asyncio
async def test_create_project_duplicate_code(session):
    await _seed_user(session, "alice")
    owner_id = (await session.execute(
        select(User.id).where(User.username == "alice")
    )).scalar_one()
    project_rows = select(Project.__table__)
    audit_rows = select(AuditLog.__table__)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        created = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "dup-x", "name": "First"},
        )
        assert created.status_code == 201, created.text
        project_before = (await session.execute(project_rows)).one()
        assert (project_before.id, project_before.code, project_before.name,
                project_before.owner_id) == (created.json()["id"], "dup-x", "First", owner_id)
        audit_before = (await session.execute(audit_rows)).one()
        assert audit_before.action == "create"
        assert audit_before.resource_type == "project"
        assert audit_before.project_id == audit_before.resource_id == project_before.id
        assert audit_before.user_id == owner_id

        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "dup-x", "name": "Second"},
        )
        assert r.status_code == 409
        assert r.json()["message_key"] == "errors.project.codeExists"

    assert (await session.execute(project_rows)).all() == [project_before]
    assert (await session.execute(audit_rows)).all() == [audit_before]


@pytest.mark.asyncio
async def test_create_project_invalid_code(session):
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "with space", "name": "x"},
        )
        assert r.status_code == 422


# ---------------- base_path 已下线（2026-11-08 裁决） ----------------
# mock 路由只认 project.code + api.path，base_path 不参与任何匹配；
# 字段从 DB / API / UI 整体删除。旧客户端仍可能带着它，必须静默忽略
# （不能 422、不能落库、不能在响应里复活）。

@pytest.mark.asyncio
async def test_create_project_ignores_legacy_base_path(session):
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects", headers=_bearer("alice"),
            json={"code": "bp-legacy", "name": "A", "base_path": "/old/client"},
        )
        assert r.status_code == 201, r.text
        assert "base_path" not in r.json()


@pytest.mark.asyncio
async def test_update_project_ignores_legacy_base_path(session):
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        created = await c.post(
            "/api/v1/projects", headers=_bearer("alice"),
            json={"code": "bp-up-legacy", "name": "A"},
        )
        pid = created.json()["id"]

        r = await c.put(
            f"/api/v1/projects/{pid}", headers=_bearer("alice"),
            json={"name": "B", "base_path": "/old/client"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["name"] == "B"
        assert "base_path" not in body


@pytest.mark.asyncio
async def test_list_projects_view_mine(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        await c.post("/api/v1/projects", headers=_bearer("alice"),
                     json={"code": "prj-1", "name": "A"})
        await c.post("/api/v1/projects", headers=_bearer("alice"),
                     json={"code": "prj-2", "name": "B"})
        await c.post("/api/v1/projects", headers=_bearer("bob"),
                     json={"code": "prj-3", "name": "C"})

        r = await c.get("/api/v1/projects?view=mine", headers=_bearer("alice"))
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 2, f"Expected 2, got {body}"
        codes = {p["code"] for p in body["items"]}
        assert codes == {"prj-1", "prj-2"}


@pytest.mark.asyncio
async def test_list_projects_view_public(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        await c.post("/api/v1/projects", headers=_bearer("alice"),
                     json={"code": "priv-x", "name": "Private"})
        await c.post("/api/v1/projects", headers=_bearer("bob"),
                     json={"code": "pub-x", "name": "Public", "is_public": True})

        r = await c.get("/api/v1/projects?view=public", headers=_bearer("alice"))
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert body["items"][0]["code"] == "pub-x"


@pytest.mark.asyncio
async def test_list_projects_view_public_admin_only_public(session):
    """回归：管理员看 public 视图也只能看到公开项目（曾旁路全部筛选混入私有）"""
    await _seed_user(session, "root", is_admin=True)
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        await c.post("/api/v1/projects", headers=_bearer("alice"),
                     json={"code": "priv-y", "name": "Private"})
        await c.post("/api/v1/projects", headers=_bearer("alice"),
                     json={"code": "pub-y", "name": "Public", "is_public": True})

        r = await c.get("/api/v1/projects?view=public", headers=_bearer("root"))
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert body["items"][0]["code"] == "pub-y"


@pytest.mark.asyncio
async def test_list_projects_view_mine_admin_only_own(session):
    """回归：管理员看 mine 视图只看自己创建的；all 视图仍保留全量管理视角"""
    await _seed_user(session, "root", is_admin=True)
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        await c.post("/api/v1/projects", headers=_bearer("alice"),
                     json={"code": "alice-1", "name": "A"})
        await c.post("/api/v1/projects", headers=_bearer("root"),
                     json={"code": "root-1", "name": "R"})

        r = await c.get("/api/v1/projects?view=mine", headers=_bearer("root"))
        assert r.status_code == 200
        assert {p["code"] for p in r.json()["items"]} == {"root-1"}

        r = await c.get("/api/v1/projects", headers=_bearer("root"))
        assert r.status_code == 200
        assert {p["code"] for p in r.json()["items"]} == {"alice-1", "root-1"}


@pytest.mark.asyncio
async def test_get_project_detail_member_access(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "proj-a", "name": "A"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]

        # bob 不是成员 -> 403
        r = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("bob"))
        assert r.status_code == 403

        # alice 加 bob 为成员
        r = await c.post(f"/api/v1/projects/{pid}/members",
                         headers=_bearer("alice"),
                         json={"username": "bob"})
        assert r.status_code == 201

        # bob 现在能看
        r = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("bob"))
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_update_project_only_owner(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "edit-1", "name": "A"})
        pid = r.json()["id"]

        r = await c.put(f"/api/v1/projects/{pid}",
                        headers=_bearer("alice"),
                        json={"name": "Renamed"})
        assert r.status_code == 200
        assert r.json()["name"] == "Renamed"

        r = await c.put(f"/api/v1/projects/{pid}",
                        headers=_bearer("bob"),
                        json={"name": "Hacked"})
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_project_faker_locale_defaults_by_language(session):
    """新建项目未传 faker_locale 时，按用户偏好 / Accept-Language 解析后映射默认假数据语言。"""
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # 无偏好且无 Accept-Language → 兜底 en
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "fl-1", "name": "A"})
        assert r.status_code == 201, r.text
        assert r.json()["faker_locale"] == "en"

        # 无偏好 + Accept-Language: zh-CN → zh_CN
        r_zh = await c.post(
            "/api/v1/projects",
            headers={**_bearer("alice"), "Accept-Language": "zh-CN,en;q=0.8"},
            json={"code": "fl-1-zh", "name": "AZH"},
        )
        assert r_zh.status_code == 201, r_zh.text
        assert r_zh.json()["faker_locale"] == "zh_CN"


@pytest.mark.asyncio
async def test_update_project_faker_locale(session):
    """合法值可存可读。"""
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "fl-2", "name": "A"})
        pid = r.json()["id"]

        r = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("alice"),
                        json={"faker_locale": "ja_JP"})
        assert r.status_code == 200, r.text
        assert r.json()["faker_locale"] == "ja_JP"

        r = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("alice"))
        assert r.json()["faker_locale"] == "ja_JP"


@pytest.mark.asyncio
async def test_update_project_faker_locale_rejects_unknown(session):
    """未知 locale → 400 且**不落库**。

    为什么必须报错而不是静默忽略：用户改完设置看到「保存成功」，
    实际 ${faker.*} 还是中文 —— 他完全不知道哪里不对。
    """
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "fl-3", "name": "A"})
        pid = r.json()["id"]

        for bad in ("zz_ZZ", "klingon", "ZH_CN", "zh-cn"):
            r = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("alice"),
                            json={"faker_locale": bad})
            assert r.status_code == 400, (bad, r.status_code, r.text)

        # 未被写进去，仍是默认值
        r = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("alice"))
        assert r.json()["faker_locale"] == "en"


@pytest.mark.asyncio
async def test_faker_locales_endpoint_lists_all(session):
    """下拉数据源：93 条、字段齐全、默认项钉首位。

    ⚠️ 条数用 `faker_locales.ALL_LOCALES` 比而不是写死 93 ——
    写死的话 Faker 升级增减 locale 后这条会变成「必须改测试」而非「发现问题」。
    """
    from app.template import faker_locales

    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/template/faker/locales", headers=_bearer("alice"))
        r_zh = await c.get(
            "/api/v1/template/faker/locales",
            headers={**_bearer("alice"), "Accept-Language": "zh-CN"},
        )
    assert r.status_code == 200, r.text
    assert r_zh.status_code == 200, r_zh.text
    body = r.json()
    assert body["default"] == "en"
    assert r_zh.json()["default"] == "zh_CN"
    items = body["locales"]
    assert len(items) == len(faker_locales.ALL_LOCALES)
    # 下拉要能直接渲染：每项四个字段都得有值
    for it in items:
        assert it["code"] and it["label"] and it["native"] and it["short"], it
    assert items[0]["code"] == "zh_CN"
    # 代码必须唯一，否则下拉里两行同 code 会选错
    codes = [i["code"] for i in items]
    assert len(codes) == len(set(codes))


@pytest.mark.asyncio
async def test_delete_project_only_owner(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "del-1", "name": "A"})
        pid = r.json()["id"]

        r = await c.delete(f"/api/v1/projects/{pid}", headers=_bearer("bob"))
        assert r.status_code == 403

        r = await c.delete(f"/api/v1/projects/{pid}", headers=_bearer("alice"))
        assert r.status_code == 204

        r = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("alice"))
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_my_role_matrix(session):
    """REQ-059：owner/member/viewer/guest 四角色唯一口径。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add(User(username="m", password_hash=hash_password("p")))
    session.add(User(username="v", password_hash=hash_password("p")))
    session.add(User(username="g", password_hash=hash_password("p")))
    await session.commit()
    users = {u.username: u for u in (await session.execute(select(User))).scalars().all()}
    p = Project(code="rl", name="rl", owner_id=users["owner"].id, is_public=True)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=users["m"].id, role="member"))
    session.add(ProjectMember(project_id=p.id, user_id=users["v"].id, role="viewer"))
    await session.commit()
    from httpx import ASGITransport as _T, AsyncClient as _C
    from app.main import app as _app
    async with _C(transport=_T(app=_app), base_url="http://test") as c:
        for name, want in [("owner", "owner"), ("m", "member"),
                           ("v", "viewer"), ("g", "guest")]:
            r = await c.get(f"/api/v1/projects/{p.id}/my-role", headers=_bearer(name))
            assert r.status_code == 200, r.text
            assert r.json()["role"] == want, (name, r.json())


@pytest.mark.asyncio
async def test_project_disable_enable(session):
    """项目禁用开关：PUT is_disabled 切换，详情回显一致。"""
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "dis-1", "name": "Dis"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert r.json()["is_disabled"] is False

        r = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("alice"),
                        json={"is_disabled": True})
        assert r.status_code == 200, r.text
        assert r.json()["is_disabled"] is True

        # 管理端详情照常可用
        r = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.json()["is_disabled"] is True

        r = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("alice"),
                        json={"is_disabled": False})
        assert r.status_code == 200, r.text
        assert r.json()["is_disabled"] is False


@pytest.mark.asyncio
async def test_list_projects_page_size_upper_limit_is_200(session):
    """项目列表 page_size 上限是 200（前端 page-sizes 的最大档），不是 100。

    回归：ProjectListView.vue 的 :page-sizes 是 [20, 50, 100, 200]，而这里曾是
    le=100 —— 用户一选「200条/页」就 422，表格还留着上一次的 20 行，
    页码器却已经切到 200，配一条英文报错（"Input should be less than or equal to 100"）。

    判别力：把 projects.py 的 le=200 改回 le=100，下面第一条断言立刻红（422 != 200）；
    末尾那段又钉住"上限还在"——顺手把上限删掉改成无上限，over 那段会红。
    """
    await _seed_user(session, "alice")
    u = (await session.execute(select(User).where(User.username == "alice"))).scalar_one()
    # 205 个项目：足够证明 page_size=200 时真取回 200 条（而不是"不报错但仍只给 20 条"）
    for i in range(205):
        session.add(Project(code=f"prj-{i:03d}", name=f"P{i}", owner_id=u.id))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        ok = await c.get("/api/v1/projects", params={"page_size": 200},
                         headers=_bearer("alice"))
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["page_size"] == 200
        assert body["total"] == 205
        assert len(body["items"]) == 200

        over = await c.get("/api/v1/projects", params={"page_size": 201},
                           headers=_bearer("alice"))
    # 上限还在（不是被改成无上限）
    assert over.status_code == 422, over.text
    err = over.json()["detail"][0]
    assert err["loc"] == ["query", "page_size"]
    assert err["type"] == "less_than_equal"


@pytest.mark.asyncio
async def test_create_and_update_cors_fallback_fields(session):
    """0055/0059 新字段必须能从创建/更新接口落库（防 router 漏传）。"""
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={
                "code": "scn-1",
                "name": "Scn",
                "cors_origins": ["http://app.test"],
                "fallback_upstream": {
                    "enabled": True,
                    "base_url": "https://1.1.1.1/v1",
                    "timeout_s": 8,
                    "headers": {"X-Up": "1"},
                    "allow_private": False,
                },
                "record_misses": True,
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["cors_origins"] == ["http://app.test"]
        assert body["fallback_upstream"]["base_url"] == "https://1.1.1.1/v1"
        assert body["record_misses"] is True

        r = await c.put(
            f"/api/v1/projects/{body['id']}",
            headers=_bearer("alice"),
            json={
                "cors_origins": [],
                "fallback_upstream": None,
                "record_misses": False,
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["cors_origins"] == []
        assert r.json()["fallback_upstream"] is None
        assert r.json()["record_misses"] is False


@pytest.mark.asyncio
async def test_fallback_headers_hidden_from_readonly_viewer(session):
    """透传 headers 可能含 Authorization：公开项目访客/viewer 不得看到值。"""
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={
                "code": "leak-1",
                "name": "Leak",
                "is_public": True,
                "fallback_upstream": {
                    "enabled": True,
                    "base_url": "https://1.1.1.1/v1",
                    "timeout_s": 8,
                    "headers": {"Authorization": "Bearer secret"},
                    "allow_private": False,
                },
            },
        )
        assert r.status_code == 201, r.text
        pid = r.json()["id"]

        owner = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("alice"))
        assert owner.status_code == 200
        assert owner.json()["fallback_upstream"]["headers"] == {"Authorization": "Bearer secret"}

        guest = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("bob"))
        assert guest.status_code == 200
        assert guest.json()["fallback_upstream"]["headers"] == {}
        assert guest.json()["fallback_upstream"]["base_url"] == ""

        listed = await c.get("/api/v1/projects?view=public", headers=_bearer("bob"))
        assert listed.status_code == 200
        row = next(p for p in listed.json()["items"] if p["id"] == pid)
        assert row["fallback_upstream"]["headers"] == {}


@pytest.mark.asyncio
async def test_create_project_faker_locale_follows_ui_language(session):
    """D22：前端按界面语言传 faker_locale；后端必须接收、校验并落库。

    2026-10-31 审计 P1：`ProjectCreate` 原先没有这个字段，Pydantic 的
    `extra=ignore` 把前端传的值静默丢掉 —— 英文界面新建项目仍是 zh_CN，
    整个 D22 功能实际没生效。纯前端守卫只验证"载荷长什么样"，看不到这一层。
    """
    await _seed_user(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r_en = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "loc-en", "name": "EN", "faker_locale": "en"},
        )
        assert r_en.status_code == 201, r_en.text
        assert r_en.json()["faker_locale"] == "en"

        # 缺省（未传 faker_locale 且无用户偏好/中文头）→ 兜底 en；带 zh-CN 头 → zh_CN
        r_old = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "loc-old", "name": "OLD"},
        )
        assert r_old.status_code == 201, r_old.text
        assert r_old.json()["faker_locale"] == "en"

        r_zh_hdr = await c.post(
            "/api/v1/projects",
            headers={**_bearer("alice"), "Accept-Language": "zh-CN"},
            json={"code": "loc-zh-hdr", "name": "ZH"},
        )
        assert r_zh_hdr.status_code == 201, r_zh_hdr.text
        assert r_zh_hdr.json()["faker_locale"] == "zh_CN"

        # 非法值必须 400（与更新接口同口径），不能静默落默认
        r_bad = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "loc-bad", "name": "BAD", "faker_locale": "xx_YY"},
        )
        assert r_bad.status_code == 400, r_bad.text

        # **路由级**非法值（格式合法但不在 Faker 支持集）与重复 code 同时
        # 出现时保持旧的 409 优先级（2026-10-31 审计 P3）：新增字段的校验
        # 不能改变老客户端看到的错误码。schema 级非法（空串/超长/非字符串）
        # 在 Pydantic 层已经 422，到不了路由。
        r_dup = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "loc-en", "name": "DUP", "faker_locale": "xx_YY"},
        )
        assert r_dup.status_code == 409, r_dup.text

        # 纯空白 = 「没选」，按当前界面语言落默认而不是 400；带空白的合法值要 trim 后落库
        r_blank = await c.post(
            "/api/v1/projects",
            headers={**_bearer("alice"), "Accept-Language": "zh-CN"},
            json={"code": "loc-blank", "name": "BLANK", "faker_locale": "   "},
        )
        assert r_blank.status_code == 201, r_blank.text
        assert r_blank.json()["faker_locale"] == "zh_CN"

        r_blank_ja = await c.post(
            "/api/v1/projects",
            headers={**_bearer("alice"), "Accept-Language": "ja-JP"},
            json={"code": "loc-blank-ja", "name": "BLANK_JA", "faker_locale": "   "},
        )
        assert r_blank_ja.status_code == 201, r_blank_ja.text
        assert r_blank_ja.json()["faker_locale"] == "en"

        r_trim = await c.post(
            "/api/v1/projects",
            headers=_bearer("alice"),
            json={"code": "loc-trim", "name": "TRIM", "faker_locale": "  en  "},
        )
        assert r_trim.status_code == 201, r_trim.text
        assert r_trim.json()["faker_locale"] == "en"

        # 更新入口同口径：trim 后再校验/落库
        pid = r_en.json()["id"]
        r_upd = await c.put(
            f"/api/v1/projects/{pid}",
            headers=_bearer("alice"),
            json={"faker_locale": "  zh_CN  "},
        )
        assert r_upd.status_code == 200, r_upd.text
        assert r_upd.json()["faker_locale"] == "zh_CN"

        # 更新侧的纯空白与创建侧同口径 = 「没选」，重置成当前界面语言的默认而不是 400
        r_upd_blank = await c.put(
            f"/api/v1/projects/{pid}",
            headers={**_bearer("alice"), "Accept-Language": "en-US"},
            json={"faker_locale": "   "},
        )
        assert r_upd_blank.status_code == 200, r_upd_blank.text
        assert r_upd_blank.json()["faker_locale"] == "en"


@pytest.mark.asyncio
async def test_faker_locales_default_follows_user_and_accept_language(session):
    """GET /api/v1/template/faker/locales 的 default 跟随用户语言与 Accept-Language。"""
    from app.models.user import User
    from app.security import hash_password

    session.add(User(username="zh_u", password_hash=hash_password("p"), locale="zh-CN"))
    session.add(User(username="auto_u", password_hash=hash_password("p"), locale=None))
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r1 = await c.get(
            "/api/v1/template/faker/locales",
            headers={**_bearer("zh_u"), "Accept-Language": "en-US"},
        )
        assert r1.status_code == 200
        assert r1.json()["default"] == "zh_CN"

        r2 = await c.get(
            "/api/v1/template/faker/locales",
            headers={**_bearer("auto_u"), "Accept-Language": "zh-CN"},
        )
        assert r2.status_code == 200
        assert r2.json()["default"] == "zh_CN"

        r3 = await c.get(
            "/api/v1/template/faker/locales",
            headers={**_bearer("auto_u"), "Accept-Language": "ja-JP"},
        )
        assert r3.status_code == 200
        assert r3.json()["default"] == "en"


@pytest.mark.asyncio
async def test_ai_v2_create_project_tool_respects_locale(session):
    """AI 助手 V2 create_project 工具创建项目时跟随用户偏好与请求语言设置默认 faker_locale。"""
    from app.models.user import User
    from app.security import hash_password
    from app.services.ai_assistant.v2.tools import ProjectCreateInput, build_registry

    zh_user = User(username="ai_zh", password_hash=hash_password("p"), locale="zh-CN")
    auto_user = User(username="ai_auto", password_hash=hash_password("p"), locale=None)
    session.add_all([zh_user, auto_user])
    await session.commit()
    await session.refresh(zh_user)
    await session.refresh(auto_user)

    reg_zh = build_registry(session, zh_user, locale="en-US")
    out1 = await reg_zh.get("project.create").executor(
        ProjectCreateInput(code="ai-zh-proj", name="AI ZH")
    )
    await session.commit()
    from app.models.project import Project
    p1 = await session.get(Project, out1["id"])
    assert p1 is not None and p1.faker_locale == "zh_CN"

    reg_auto_en = build_registry(session, auto_user, locale="ja-JP")
    out2 = await reg_auto_en.get("project.create").executor(
        ProjectCreateInput(code="ai-en-proj", name="AI EN")
    )
    await session.commit()
    p2 = await session.get(Project, out2["id"])
    assert p2 is not None and p2.faker_locale == "en"


@pytest.mark.asyncio
async def test_update_project_project_admin_allowed_member_denied(session):
    """项目设置修改：owner/项目管理员可改，普通成员与 viewer 403。"""
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    await _seed_user(session, "carol")
    await _seed_user(session, "dave")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/projects", headers=_bearer("alice"),
                         json={"code": "perm-1", "name": "A"})
        pid = r.json()["id"]
        session.add(ProjectMember(project_id=pid, user_id=(
            await session.execute(select(User.id).where(User.username == "bob"))).scalar_one(),
            role="member"))
        session.add(ProjectMember(project_id=pid, user_id=(
            await session.execute(select(User.id).where(User.username == "carol"))).scalar_one(),
            role="admin"))
        session.add(ProjectMember(project_id=pid, user_id=(
            await session.execute(select(User.id).where(User.username == "dave"))).scalar_one(),
            role="viewer"))
        await session.commit()
        ok = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("carol"),
                         json={"name": "ByAdmin"})
        member = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("bob"),
                             json={"name": "ByMember"})
        viewer = await c.put(f"/api/v1/projects/{pid}", headers=_bearer("dave"),
                             json={"name": "ByViewer"})
    assert ok.status_code == 200 and ok.json()["name"] == "ByAdmin"
    assert member.status_code == 403, member.text
    assert viewer.status_code == 403, viewer.text
