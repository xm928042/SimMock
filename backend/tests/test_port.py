"""项目导入导出（M13）测试。

覆盖：
- 导出：返回 schema_version + project meta + directories 路径 + apis 含 examples
- 导入：建好目录 + 写入 apis + 写入 examples + 汇总数字
- path 冲突按 -copy/-copy-2 改名
- schema_version 不匹配时 400
- 非项目成员 403
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_project(session, username="alice", code="src"):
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
async def test_export_returns_full_snapshot(session):
    """导出包含 project meta、目录路径列表、apis（含 examples）。"""
    _, project = await _seed_project(session)
    # 建一个层级目录 /a/b
    a = Directory(project_id=project.id, parent_id=0, name="a")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    b = Directory(project_id=project.id, parent_id=a.id, name="b")
    session.add(b)
    await session.commit()
    await session.refresh(b)
    # 一个挂在 /a/b 下，一个挂根
    api_root = Api(
        project_id=project.id,
        directory_id=0,
        method="GET",
        path="/ping",
        match_type="exact",
    )
    api_nested = Api(
        project_id=project.id,
        directory_id=b.id,
        method="POST",
        path="/users",
        match_type="exact",
    )
    session.add_all([api_root, api_nested])
    await session.commit()
    await session.refresh(api_root)
    await session.refresh(api_nested)
    ex = ApiExample(
        api_id=api_nested.id,
        name="ok",
        status_code=201,
        response_body='{"ok":true}',
        is_default=True,
    )
    session.add(ex)
    await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/export",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["schema_version"] == 2
    assert body["project"]["code"] == project.code
    assert "/a" in body["directories"]
    assert "/a/b" in body["directories"]
    # apis：按 (directory_id, method, path) 排序——根目录 (0) 先出
    methods = [a["method"] for a in body["apis"]]
    assert "GET" in methods and "POST" in methods
    nested = next(a for a in body["apis"] if a["method"] == "POST")
    assert nested["directory_path"] == "/a/b"
    assert nested["examples"][0]["status_code"] == 201
    assert nested["examples"][0]["is_default"] is True
    root = next(a for a in body["apis"] if a["method"] == "GET")
    assert root["directory_path"] == ""


@pytest.mark.asyncio
async def test_import_round_trip(session):
    """导出 → 在另一个项目里导入：目录/接口/example 都还原。"""
    # 源项目造一条数据
    _, src = await _seed_project(session, code="src")
    a = Directory(project_id=src.id, parent_id=0, name="users")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    api = Api(
        project_id=src.id,
        directory_id=a.id,
        method="GET",
        path="/u",
        match_type="exact",
        name="查询用户",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(
            api_id=api.id,
            name="默认",
            status_code=200,
            response_body='{"id":1}',
            is_default=True,
        )
    )
    await session.commit()

    # 目标项目同 owner
    dst = Project(code="dst", name="dst", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 1. 导出
        r_exp = await c.post(
            f"/api/v1/projects/{src.id}/export",
            headers=_bearer("alice"),
        )
        snapshot = r_exp.json()
        # 2. 导入到目标
        r_imp = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": snapshot},
        )
    assert r_imp.status_code == 200, r_imp.text
    summary = r_imp.json()
    # /users 这个目录原本不存在，应当被新建
    assert summary["directories_created"] == 1
    assert summary["apis_created"] == 1
    assert summary["apis_renamed"] == 0
    assert summary["examples_created"] == 1
@pytest.mark.asyncio
async def test_roundtrip_preserves_m18_m19_fields(session):
    """schema v2 往返：response_format / sort_order 必须保真（历史 v1 文件会丢）。"""
    _, src = await _seed_project(session, code="srcv2")
    api = Api(
        project_id=src.id,
        directory_id=0,
        method="GET",
        path="/x",
        match_type="exact",
        name="v2",
        sort_order=3,
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(
            api_id=api.id,
            name="默认",
            status_code=200,
            response_format="xml",
            response_body="<a/>",
            sort_order=7,
            is_default=True,
        )
    )
    await session.commit()

    dst = Project(code="dstv2", name="dstv2", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r_exp = await c.post(
            f"/api/v1/projects/{src.id}/export", headers=_bearer("alice")
        )
        snapshot = r_exp.json()
        assert snapshot["schema_version"] == 2
        assert snapshot["apis"][0]["sort_order"] == 3
        ex = snapshot["apis"][0]["examples"][0]
        assert ex["response_format"] == "xml"
        assert ex["sort_order"] == 7

        r_imp = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": snapshot},
        )
    assert r_imp.status_code == 200, r_imp.text

    imported_api = (
        await session.execute(
            select(Api).where(Api.project_id == dst.id, Api.path == "/x")
        )
    ).scalar_one()
    assert imported_api.sort_order == 3
    imported_ex = (
        await session.execute(
            select(ApiExample).where(ApiExample.api_id == imported_api.id)
        )
    ).scalar_one()
    assert imported_ex.response_format == "xml"
    assert imported_ex.sort_order == 7


@pytest.mark.asyncio
async def test_import_rejects_bad_example_fields(session):
    """导入 example 带非法字段（status_code=999）应 400 且带字段定位，不是 500。"""
    _, src = await _seed_project(session, code="srcbad")
    dst = Project(code="dstbad", name="dstbad", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [
            {
                "directory_path": "",
                "method": "GET",
                "path": "/bad",
                "match_type": "exact",
                "priority": 0,
                "name": "bad",
                "description": None,
                "sort_order": 0,
                "examples": [
                    {"name": "bad-ex", "status_code": 999, "response_body": "{}"}
                ],
            }
        ],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400
    assert "status_code" in r.text


@pytest.mark.asyncio
async def test_import_rejects_invalid_asset_delivery(session):
    """导入也必须走三态白名单：非法值 400，不能落库后 500/脏数据（P1-1）。"""
    _, src = await _seed_project(session, code="srcadbad")
    dst = Project(code="dstadbad", name="dstadbad", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/badad",
            "match_type": "exact", "priority": 0,
            "examples": [{
                "name": "bad-ad", "status_code": 200,
                "response_body": "{}", "asset_delivery": "bogus",
            }],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "资源展示方式" in r.text
    assert (await session.execute(
        select(Api).where(Api.project_id == dst.id, Api.path == "/badad")
    )).scalars().first() is None


@pytest.mark.asyncio
async def test_import_renames_on_path_conflict(session):
    """目标项目已有同 method+path 时，导入侧自动追加 -copy/-copy-2 后缀。"""
    _, src = await _seed_project(session, code="src2")
    # 源里两条同 path（其实只能存在一条；这里通过 import 模拟"同批两条相撞"）
    payload = {
        "schema_version": 1,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [
            {
                "directory_path": "",
                "method": "GET",
                "path": "/x",
                "match_type": "exact",
                "priority": 0,
                "examples": [
                    {"name": "a", "status_code": 200, "is_default": True}
                ],
            },
            {
                "directory_path": "",
                "method": "GET",
                "path": "/x",
                "match_type": "exact",
                "priority": 0,
                "examples": [
                    {"name": "b", "status_code": 200, "is_default": True}
                ],
            },
            {
                "directory_path": "",
                "method": "GET",
                "path": "/x",
                "match_type": "exact",
                "priority": 0,
                "examples": [],
            },
        ],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{src.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary["apis_created"] == 3
    assert summary["apis_renamed"] == 2  # 第二、三条被改名


@pytest.mark.asyncio
async def test_import_rejects_wrong_schema_version(session):
    _, project = await _seed_project(session)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": {"schema_version": 99, "apis": []}},
        )
    assert r.status_code == 400
    assert "schema_version" in r.text


@pytest.mark.asyncio
async def test_export_requires_member(session):
    """非项目成员调导出 403。"""
    _, project = await _seed_project(session, username="alice", code="x")
    # 另一个登录用户但不是项目成员
    other = User(username="bob", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/export",
            headers=_bearer("bob"),
        )
    assert r.status_code in (403, 404)


@pytest.mark.asyncio
async def test_import_preview_lists_new_and_conflicts(session):
    """REQ-044：预演不写库，区分新增与冲突（含双方模板数）。"""
    _, project = await _seed_project(session, code="pv")
    api = Api(project_id=project.id, directory_id=0, method="GET", path="/old", name="旧接口")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="d", is_default=True))
    await session.commit()
    payload = {
        "schema_version": 1,
        "directories": [],
        "apis": [
            {"directory_path": "", "method": "GET", "path": "/old", "name": "新接口",
             "examples": [{"name": "n1"}, {"name": "n2"}]},
            {"directory_path": "", "method": "GET", "path": "/fresh", "name": "全新",
             "examples": [{"name": "f"}]},
        ],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import-preview",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["new_apis"]) == 1 and body["new_apis"][0]["path"] == "/fresh"
    assert len(body["conflicts"]) == 1
    cf = body["conflicts"][0]
    assert cf["existing_name"] == "旧接口" and cf["incoming_name"] == "新接口"
    assert cf["existing_examples"] == 1 and cf["incoming_examples"] == 2
    # 预演不落库
    n = (await session.execute(select(Api).where(Api.project_id == project.id))).scalars().all()
    assert len(n) == 1


@pytest.mark.asyncio
async def test_import_skip_and_overwrite(session):
    """REQ-044：skip 跳过冲突零新增；overwrite 删除重建并写审计。"""
    _, project = await _seed_project(session, code="so")
    api = Api(project_id=project.id, directory_id=0, method="GET", path="/k", name="旧")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="old-ex", is_default=True))
    await session.commit()

    def payload():
        return {
            "schema_version": 1,
            "directories": [],
            "apis": [
                {"directory_path": "", "method": "GET", "path": "/k", "name": "新",
                 "examples": [{"name": "new-ex", "is_default": True}]},
            ],
        }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # skip：零新增，旧数据不动
        r = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload(), "conflict_strategy": "skip"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["apis_skipped"] == 1
        assert r.json()["apis_created"] == 0
        rows = (await session.execute(select(Api).where(Api.project_id == project.id))).scalars().all()
        assert len(rows) == 1 and rows[0].name == "旧"

        # overwrite：旧删新立，审计留痕
        r2 = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload(), "conflict_strategy": "overwrite"},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["apis_overwritten"] == 1
        # 注意：测试会话在 skip 后做过读（快照已开），commit 清不掉；
        # 用全新会话验证覆盖结果（StaticPool 单连接下旧会话读到过期快照）
        await session.close()
        from app.db import SessionLocal as _SL
        async with _SL() as s2:
            rows2 = (await s2.execute(select(Api).where(Api.project_id == project.id))).scalars().all()
            assert len(rows2) == 1 and rows2[0].name == "新"
            exs = (await s2.execute(select(ApiExample).where(ApiExample.api_id == rows2[0].id))).scalars().all()
            assert [e.name for e in exs] == ["new-ex"]
            audits = (await s2.execute(
                select(AuditLog).where(
                    AuditLog.project_id == project.id,
                    AuditLog.resource_type == "api",
                    AuditLog.action == "update",
                )
            )).scalars().all()
            assert any("导入覆盖" in (a.resource_name or "") for a in audits)


@pytest.mark.asyncio
async def test_import_restores_global_headers_and_warns_missing_ops(session):
    """REQ-045：全局头回填；前置引用缺失操作给出警告。"""
    _, project = await _seed_project(session, code="gh")
    payload = {
        "schema_version": 1,
        "global_headers": {"X-G": "1"},
        "directories": [],
        "apis": [
            {"directory_path": "", "method": "GET", "path": "/w", "name": "W",
             "examples": [{"name": "e", "is_default": True,
                           "pre_steps": [{"op_id": 999}]}]},
        ],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 200, r.text
    assert any("999" in w for w in r.json()["warnings"])
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        p2 = (await s2.execute(select(Project).where(Project.id == project.id))).scalars().one()
        assert p2.global_headers == {"X-G": "1"}


@pytest.mark.asyncio
async def test_import_rejects_oversize_and_too_many(session):
    """REQ-046：超 2000 接口秒拒。"""
    _, project = await _seed_project(session, code="big")
    payload = {
        "schema_version": 1,
        "directories": [],
        "apis": [
            {"directory_path": "", "method": "GET", "path": f"/x{i}", "examples": []}
            for i in range(2001)
        ],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "2000" in r.json()["message"]


@pytest.mark.asyncio
async def test_import_openapi_petstore_like(session):
    """REQ-043：类 Petstore OpenAPI 一键导入并可调通（默认模板命中）。"""
    _, project = await _seed_project(session, code="oa")
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Pet", "version": "1"},
        "paths": {
            "/pet/{petId}": {
                "get": {
                    "operationId": "getPet",
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "integer"},
                                            "name": {"type": "string"},
                                            "tags": {"type": "array", "items": {"type": "string"}},
                                        },
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/pet": {
                "post": {
                    "summary": "新增宠物",
                    "responses": {"201": {"description": "created"}},
                }
            },
        },
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import-openapi",
            headers=_bearer("alice"),
            json={"spec": spec},
        )
    assert r.status_code == 200, r.text
    assert r.json()["apis_created"] == 2
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        apis = (await s2.execute(select(Api).where(Api.project_id == project.id))).scalars().all()
        by_path = {a.path: a for a in apis}
        assert by_path["/pet/{petId}"].match_type == "template"
        assert by_path["/pet"].match_type == "exact"
        exs = (await s2.execute(
            select(ApiExample).where(ApiExample.api_id == by_path["/pet/{petId}"].id)
        )).scalars().all()
        assert len(exs) == 1 and exs[0].is_default is True
        import json as _json
        assert _json.loads(exs[0].response_body) == {"id": 1, "name": "string", "tags": ["string"]}
        # 可调通：真实 mock 链路命中默认模板
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c2:
            m = await c2.get("/mock/oa/pet/42")
            assert m.status_code == 200, m.text
            assert m.json()["id"] == 1


@pytest.mark.asyncio
async def test_import_openapi_rejects_bad_spec(session):
    _, project = await _seed_project(session, code="oa2")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import-openapi",
            headers=_bearer("alice"),
            json={"spec": {"swagger": "2.0", "paths": {}}},
        )
        assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_import_rejects_unsafe_regex_path(session):
    """导入也不能绕过 regex path 的安全闸（第 19 轮审计 P3-4）。

    创建/更新接口走 `validate_regex_path`，导入这条原来直接 `entry.get("match_type")`
    入库 —— 可以存进灾难性回溯的正则。
    """
    _, src = await _seed_project(session, code="srcrx")
    dst = Project(code="dstrx", name="dstrx", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/x(a+)+$",
            "match_type": "regex", "priority": 0, "name": "rx",
            "description": None, "sort_order": 0, "examples": [],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "正则" in r.text


@pytest.mark.asyncio
async def test_import_rejects_duplicate_template_params(session):
    """导入 template path 的重复参数名也要 400（否则运行时裸 500）。"""
    _, src = await _seed_project(session, code="srctp")
    dst = Project(code="dsttp", name="dsttp", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/a/{id}/{id}",
            "match_type": "template", "priority": 0, "name": "tp",
            "description": None, "sort_order": 0, "examples": [],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "重复" in r.text


@pytest.mark.asyncio
async def test_import_rejects_overlong_path(session):
    """导入 path 超 255 字符要 400，不能裸 500（第 20 轮审计 P3-2）。

    `Api.path` 是 `String(255)`；创建/更新走 Pydantic `max_length` 会 422，
    导入这条原来直接入库 → flush 时 DB 报错 → 裸 500。
    """
    _, src = await _seed_project(session, code="srclen")
    dst = Project(code="dstlen", name="dstlen", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/" + "a" * 400,
            "match_type": "exact", "priority": 0, "name": "long",
            "description": None, "sort_order": 0, "examples": [],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "255" in r.text


@pytest.mark.asyncio
async def test_import_rejects_matches_beyond_trial_budget(session, monkeypatch):
    """第 27 轮 P1-2：试跑预算用尽时**直接 400**，不静默降级。

    降级路径实测后果：60 条平凡 + 5 条炸弹可全部落库，之后一次 `match-test`
    冻 2.8s；包上限 10MB 够放几千条。所以超出预算必须响亮地拒绝。
    """
    from app.routers import port as port_mod

    monkeypatch.setattr(port_mod, "_MATCH_TRIAL_BUDGET", 0)
    _, src = await _seed_project(session, code="srcbudget")
    dst = Project(code="dstbudget", name="dstbudget", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [
            {
                "directory_path": "", "method": "GET", "path": "/b",
                "match_type": "exact", "priority": 0,
                "examples": [{
                    "name": "ex", "status_code": 200,
                    "match_query": {"q": {"operator": "matches", "value": "a+"}},
                }],
            }
        ],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "matches 正则过多" in r.text
    # 整批回滚：不能留下半截 API
    assert (await session.execute(select(Api))).scalars().all() == []


@pytest.mark.asyncio
async def test_import_rejects_regex_paths_beyond_trial_budget(session, monkeypatch):
    """第 28 轮 C4：regex path 试跑也要有总量预算（每条 ~0.25-0.4s）。

    没有预算时导入上限 2000 个 regex 接口 ≈ 8-13 分钟，前端 60s 超时 →
    用户重试会再导入一份。
    """
    from app.routers import port as port_mod

    monkeypatch.setattr(port_mod, "_REGEX_PATH_TRIAL_BUDGET", 0)
    _, src = await _seed_project(session, code="srcrxbudget")
    dst = Project(code="dstrxbudget", name="dstrxbudget", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/u/\\d+",
            "match_type": "regex", "priority": 0,
            "examples": [{"name": "ex", "status_code": 200}],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "regex 接口过多" in r.text


@pytest.mark.asyncio
async def test_import_regex_path_budget_actually_decrements(session, monkeypatch):
    """第 29 轮 #4：预算必须**递减**（原测试把预算设 0，删掉 `-= 1` 仍绿）。

    3 个 regex 接口 + 预算 2 → 只试跑前 2 个，第 3 个 400。
    """
    from app.routers import port as port_mod

    calls: list[str] = []
    orig = port_mod.validate_regex_path

    def counting(path: str) -> None:
        calls.append(path)
        return orig(path)

    monkeypatch.setattr(port_mod, "validate_regex_path", counting)
    monkeypatch.setattr(port_mod, "_REGEX_PATH_TRIAL_BUDGET", 2)
    _, src = await _seed_project(session, code="srcdown")
    dst = Project(code="dstdown", name="dstdown", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)
    payload = {
        "schema_version": 2,
        "project": {"code": src.code, "name": src.name},
        "directories": [],
        "apis": [
            {"directory_path": "", "method": "GET", "path": f"/r{i}/\\d+",
             "match_type": "regex", "priority": 0,
             "examples": [{"name": "ex", "status_code": 200}]}
            for i in range(3)
        ],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "regex 接口过多" in r.text
    assert len(calls) == 2, f"预算没有递减（试跑了 {len(calls)} 个）"


@pytest.mark.asyncio
async def test_roundtrip_preserves_asset_delivery(session):
    """导出/导入必须带走模板级展示档位（2026-10-22 P3-2）。"""
    _, src = await _seed_project(session, code="srcad")
    api = Api(
        project_id=src.id, directory_id=0, method="GET", path="/ad",
        match_type="exact", name="ad",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(
        api_id=api.id, name="默认", status_code=200,
        response_body="asset:1", asset_delivery="attachment", is_default=True,
    ))
    await session.commit()
    dst = Project(code="dstad", name="dstad", owner_id=src.owner_id)
    session.add(dst)
    await session.commit()
    await session.refresh(dst)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r_exp = await c.post(
            f"/api/v1/projects/{src.id}/export", headers=_bearer("alice")
        )
        assert r_exp.status_code == 200, r_exp.text
        ex_out = next(a for a in r_exp.json()["apis"] if a["path"] == "/ad")[
            "examples"][0]
        assert ex_out["asset_delivery"] == "attachment"
        r_imp = await c.post(
            f"/api/v1/projects/{dst.id}/import",
            headers=_bearer("alice"),
            json={"data": r_exp.json()},
        )
    assert r_imp.status_code == 200, r_imp.text
    imported = (await session.execute(
        select(ApiExample).join(Api, Api.id == ApiExample.api_id)
        .where(Api.project_id == dst.id, Api.path == "/ad")
    )).scalars().one()
    assert imported.asset_delivery == "attachment"


@pytest.mark.asyncio
async def test_import_rejects_truncated_ref_scan(session):
    """导入与保存同口径：病态模板扫描截断时 400，不落残缺引用列（P3-1）。"""
    _, project = await _seed_project(session, code="srcpatho")
    patho = (
        "x" * 20_000
        + "".join("${" for _ in range(4_000))
        + "${upstream.api[7].body.x}"
    )
    payload = {
        "schema_version": 2,
        "project": {"code": project.code, "name": project.name},
        "directories": [],
        "apis": [{
            "directory_path": "", "method": "GET", "path": "/bad",
            "match_type": "exact", "priority": 0,
            "examples": [{"name": "bad", "status_code": 200,
                          "response_body": patho}],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload},
        )
    assert r.status_code == 400, r.text
    assert "占位符" in r.text
    assert (await session.execute(
        select(Api).where(Api.project_id == project.id, Api.path == "/bad")
    )).scalars().first() is None


def test_import_size_limit_counts_utf8_bytes():
    """10MB 闸按 UTF-8 字节计，中文包不能因字符数少而绕过（P3-3）。"""
    from app.errors import AppError
    from app.routers.port import _validate_payload

    ok = {"schema_version": 2, "apis": [], "x": "中" * 3_300_000}
    _validate_payload(ok)  # 9.9MB 字节，放行

    too_big = {"schema_version": 2, "apis": [], "x": "中" * 3_500_000}
    with pytest.raises(AppError) as ei:
        _validate_payload(too_big)
    assert "10MB" in str(ei.value)


@pytest.mark.asyncio
async def test_import_default_example_name_follows_locale(session):
    """D21：包里没写名字的响应模板，默认名跟导入请求的 locale 走（不是 Accept-Language）。

    英文界面导入 → Untitled；不带 locale 的老客户端 → 仍是「默认响应」。
    """
    _, project = await _seed_project(session, code="loc")

    def payload(path: str) -> dict:
        return {
            "schema_version": 2,
            "directories": [],
            "apis": [{
                "method": "GET",
                "path": path,
                "examples": [{"status_code": 200, "response_body": "{}"}],
            }],
        }

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r_en = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload("/en"), "locale": "en"},
        )
        assert r_en.status_code == 200, r_en.text
        r_old = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": payload("/legacy")},
        )
        assert r_old.status_code == 200, r_old.text

    names = {
        e.name
        for e in (
            await session.execute(
                select(ApiExample)
                .join(Api, Api.id == ApiExample.api_id)
                .where(Api.project_id == project.id)
            )
        ).scalars()
    }
    assert names == {"Untitled", "默认响应"}, names


@pytest.mark.asyncio
async def test_import_openapi_default_example_name_follows_locale(session):
    """D21：OpenAPI 转换出的默认模板名同样按 locale 取。"""
    _, project = await _seed_project(session, code="locoa")
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "t", "version": "1"},
        "paths": {"/ping": {"get": {"responses": {"200": {
            "description": "ok",
            "content": {"application/json": {"example": {"ok": True}}},
        }}}}},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import-openapi",
            headers=_bearer("alice"),
            json={"spec": spec, "locale": "en"},
        )
        assert r.status_code == 200, r.text

    ex = (
        await session.execute(
            select(ApiExample)
            .join(Api, Api.id == ApiExample.api_id)
            .where(Api.project_id == project.id)
        )
    ).scalars().first()
    assert ex is not None and ex.name == "Untitled", ex


@pytest.mark.asyncio
async def test_import_keeps_explicit_example_name(session):
    """D21：导入包里显式写的模板名必须原样保留。

    2026-10-31 审计 P3：把 `name=ex_validated.name or default_stub_name` 改成
    `name=default_stub_name`，所有显式名都会被替换成默认名，而纯源码守卫看不见。
    """
    _, project = await _seed_project(session, code="keepname")
    data = {
        "schema_version": 2,
        "directories": [],
        "apis": [{
            "method": "GET",
            "path": "/named",
            "examples": [{
                "name": "My stub",
                "status_code": 200,
                "response_body": "{}",
            }],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": data, "locale": "en"},
        )
        assert r.status_code == 200, r.text

    ex = (
        await session.execute(
            select(ApiExample)
            .join(Api, Api.id == ApiExample.api_id)
            .where(Api.project_id == project.id)
        )
    ).scalars().first()
    assert ex is not None and ex.name == "My stub", ex


@pytest.mark.asyncio
async def test_import_bad_regex_where_uses_locale_default_name(session):
    """错误文案里的「导入响应」默认名也按 locale 取（D21 错误路径）。

    2026-10-31 第五轮审计：`where=f"导入响应「{ex_validated.name or
    default_stub_name}」"` 没有守卫 —— 改回写死中文时全部静态守卫仍绿，
    只有错误路径的行为测试抓得住。英文包报错里应是 Untitled，不是默认响应。
    """
    _, project = await _seed_project(session, code="badrx")
    data = {
        "schema_version": 2,
        "directories": [],
        "apis": [{
            "method": "GET",
            "path": "/badrx",
            "examples": [{
                "status_code": 200,
                "match_query": {"q": {"operator": "matches", "value": "["}},
            }],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r_en = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": data, "locale": "en"},
        )
        r_zh = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers=_bearer("alice"),
            json={"data": data, "locale": "zh"},
        )
    assert r_en.status_code == 400, r_en.text
    assert "Untitled" in r_en.text, r_en.text
    # 负向断言（第六轮审计 P3-1）：只验「有 Untitled」时，en 文案里同时混入
    # 「默认响应」仍绿。后端 message 是原始契约，不承诺与 UI 渲染一致。
    assert "默认响应" not in r_en.text, r_en.text
    assert r_zh.status_code == 400, r_zh.text
    assert "默认响应" in r_zh.text, r_zh.text


@pytest.mark.asyncio
async def test_import_global_headers_requires_project_admin(session):
    """普通成员导入不覆盖全局响应头并回警告；项目管理员/owner/write token 可覆盖。"""
    from app.models.project import ProjectMember
    _, project = await _seed_project(session, code="ghperm")
    project.global_headers = {"X-Old": "1"}
    for name, role in [("mem", "member"), ("padm", "admin")]:
        u = User(username=name, password_hash=hash_password("p"))
        session.add(u)
        await session.commit()
        await session.refresh(u)
        session.add(ProjectMember(project_id=project.id, user_id=u.id, role=role))
    await session.commit()
    payload = {"schema_version": 1, "global_headers": {"X-G": "1"},
               "directories": [], "apis": []}

    async def run(name: str):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            return await c.post(f"/api/v1/projects/{project.id}/import",
                                headers=_bearer(name), json={"data": payload})

    r_mem = await run("mem")
    assert r_mem.status_code == 200, r_mem.text
    assert any("全局响应头已忽略" in w for w in r_mem.json()["warnings"])
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        p2 = (await s2.execute(select(Project).where(Project.id == project.id))).scalars().one()
        assert p2.global_headers == {"X-Old": "1"}

    r_admin = await run("padm")
    assert r_admin.status_code == 200, r_admin.text
    async with _SL() as s2:
        p3 = (await s2.execute(select(Project).where(Project.id == project.id))).scalars().one()
        assert p3.global_headers == {"X-G": "1"}

    # write token 视为 owner 授权：CI 导入仍可覆盖全局响应头
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r_tok = await c.post(f"/api/v1/projects/{project.id}/tokens",
                             headers=_bearer("alice"),
                             json={"name": "ci", "scopes": "write"})
        assert r_tok.status_code == 200, r_tok.text
        raw = r_tok.json()["raw"]
        tok_payload = {**payload, "global_headers": {"X-T": "1"}}
        r_tok_import = await c.post(
            f"/api/v1/projects/{project.id}/import",
            headers={"Authorization": f"Bearer {raw}"}, json={"data": tok_payload})
    assert r_tok_import.status_code == 200, r_tok_import.text
    async with _SL() as s2:
        p4 = (await s2.execute(select(Project).where(Project.id == project.id))).scalars().one()
        assert p4.global_headers == {"X-T": "1"}
