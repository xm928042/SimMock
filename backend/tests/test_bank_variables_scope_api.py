"""Task 8（二期）：接口变量 Tab 落地——写入侧 scope↔api_id 校验 + 允许集合 + api_name join。

一期（fdb02b9）已把**读端**隔离好；本文件守的是剩下的写入侧三件事：

1. create/update 的归属校验：``scope='interface'`` 必须带 api_id 且接口
   **属于本项目**（跨项目 → 404）；``scope='global'`` 带 api_id → 400。
2. update 的允许集合：global→interface（带 api_id）/ interface→global（置空）/
   interface 改绑同项目另一接口，都合法；越界的组合 400/404。
3. ``list_variables(scope=interface)`` outerjoin 带出 ``api_name``（列表要显示
   「挂在哪个接口下」）+ ``names`` 端点只出 global（补全名册口径回归钉）。

判别力自证（反向改动会让哪条红）：
- create/update 去掉「api 属于本项目」校验 → 归属两条红（拿到 201/200）
- update 允许集合写死（不许改 scope/api_id） → 改绑两条红
- list_variables 漏 outerjoin → api_name 断言红（None）
- names 端点漏 _project_scope_clause → names 那条红
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, code: str):
    u = User(username=code, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _seed_api(session, project, path="/v") -> Api:
    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _make_var(session, project, name, *, scope="global", api_id=None,
                    value="v") -> BankVariable:
    row = BankVariable(project_id=project.id, name=name, value=value,
                       scope=scope, api_id=api_id)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _create(c, project_id, payload, username):
    return await c.post(f"/api/v1/projects/{project_id}/bank-variables",
                        json=payload, headers=_bearer(username))


# ---------------------------------------------------------------------------
# create：归属校验
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_interface_with_other_projects_api_404(session):
    """interface 绑**别的项目**的 api → 404（归属校验，Task 8 必做项）。"""
    u, mine = await _seed(session, "vars8a")
    _, others = await _seed(session, "vars8b")
    foreign_api = await _seed_api(session, others, "/foreign")
    async with _client() as c:
        r = await _create(c, mine.id, {
            "name": "tok", "scope": "interface", "api_id": foreign_api.id}, "vars8a")
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_create_interface_with_own_api_ok_and_nonexistent_404(session):
    """阳性对照（本项目的 api 建得成）+ 不存在的 api_id 也 404。"""
    u, p = await _seed(session, "vars8c")
    api = await _seed_api(session, p, "/own")
    async with _client() as c:
        ok = await _create(c, p.id, {
            "name": "tok", "scope": "interface", "api_id": api.id}, "vars8c")
        assert ok.status_code == 201, ok.text
        assert ok.json()["api_id"] == api.id

        gone = await _create(c, p.id, {
            "name": "tok2", "scope": "interface", "api_id": 999999}, "vars8c")
        assert gone.status_code == 404, gone.text


# ---------------------------------------------------------------------------
# update：允许集合
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_update_interface_rebind_within_project_ok(session):
    """interface 改绑**同项目**另一接口 → 200，api_id 换过去。"""
    u, p = await _seed(session, "vars8d")
    a1 = await _seed_api(session, p, "/one")
    a2 = await _seed_api(session, p, "/two")
    var = await _make_var(session, p, "tok", scope="interface", api_id=a1.id)
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var.id}",
            json={"api_id": a2.id}, headers=_bearer("vars8d"))
    assert r.status_code == 200, r.text
    assert r.json()["api_id"] == a2.id


@pytest.mark.asyncio
async def test_update_rebind_to_other_projects_api_404(session):
    u, p = await _seed(session, "vars8e")
    _, others = await _seed(session, "vars8f")
    foreign_api = await _seed_api(session, others, "/foreign")
    a1 = await _seed_api(session, p, "/one")
    var = await _make_var(session, p, "tok", scope="interface", api_id=a1.id)
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var.id}",
            json={"api_id": foreign_api.id}, headers=_bearer("vars8e"))
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_update_scope_transitions_interface_to_global_and_back(session):
    """interface→global（api_id 置空）与 global→interface（带 api_id）都合法。"""
    u, p = await _seed(session, "vars8g")
    a1 = await _seed_api(session, p, "/one")
    var = await _make_var(session, p, "tok", scope="interface", api_id=a1.id)
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var.id}",
            json={"scope": "global"}, headers=_bearer("vars8g"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["scope"] == "global"
        assert body["api_id"] is None, "降级成 global 必须清空 api_id"

        r2 = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var.id}",
            json={"scope": "interface", "api_id": a1.id},
            headers=_bearer("vars8g"))
        assert r2.status_code == 200, r2.text
        assert r2.json()["scope"] == "interface"
        assert r2.json()["api_id"] == a1.id


@pytest.mark.asyncio
async def test_update_global_with_api_id_400(session):
    """把项目级变量挂上 api_id → 400（与 create 的 400 口径一致）。"""
    u, p = await _seed(session, "vars8h")
    api = await _seed_api(session, p, "/one")
    var = await _make_var(session, p, "tok", scope="global")
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var.id}",
            json={"api_id": api.id}, headers=_bearer("vars8h"))
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_update_same_slot_rename_conflict_409(session):
    """显式同槽查重：同接口下改名撞已有名 → 409（文案带 scope）。"""
    u, p = await _seed(session, "vars8i")
    api = await _seed_api(session, p, "/one")
    v1 = await _make_var(session, p, "tok", scope="interface", api_id=api.id)
    await _make_var(session, p, "other", scope="interface", api_id=api.id)
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{v1.id}",
            json={"name": "other"}, headers=_bearer("vars8i"))
    assert r.status_code == 409, r.text
    # 文案必须说清撞的是**哪一层**的同名：只回「变量名已存在」时，用户在接口变量页
    # 无从判断是同一个接口下撞了、还是撞了项目级变量（后者他在这一屏看不见）。
    assert "接口级" in r.json()["message"], r.text


# ---------------------------------------------------------------------------
# 读：api_name join + names 只出 global
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_interface_joins_api_name(session):
    u, p = await _seed(session, "vars8j")
    api = await _seed_api(session, p, "/joined")
    await _make_var(session, p, "tok", scope="interface", api_id=api.id)
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            params={"scope": "interface", "api_id": api.id},
            headers=_bearer("vars8j"))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["api_name"] == "/joined", "接口名必须 join 带出"


@pytest.mark.asyncio
async def test_names_endpoint_only_global(session):
    """补全名册只出 global 名（接口名混入 = §1.1 bug 反向复现）。"""
    u, p = await _seed(session, "vars8k")
    api = await _seed_api(session, p, "/one")
    await _make_var(session, p, "gvar", scope="global")
    await _make_var(session, p, "ivar", scope="interface", api_id=api.id)
    async with _client() as c:
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables/names",
                        headers=_bearer("vars8k"))
    assert r.status_code == 200, r.text
    names = [i["name"] for i in r.json()["items"]]
    assert names == ["gvar"]
