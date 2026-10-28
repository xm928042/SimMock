"""REQ-060：全局搜索（可见性过滤 + 上限）。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


@pytest.mark.asyncio
async def test_global_search_scoped(session):
    session.add(User(username="alice", password_hash=hash_password("p")))
    session.add(User(username="bob", password_hash=hash_password("p")))
    await session.commit()
    await session.refresh(
        (await session.execute(select(User).where(User.username == "alice"))).scalars().one()
    )
    alice = (await session.execute(select(User).where(User.username == "alice"))).scalars().one()
    bob = (await session.execute(select(User).where(User.username == "bob"))).scalars().one()
    p1 = Project(code="s1", name="搜一", owner_id=alice.id)
    p2 = Project(code="s2", name="搜二", owner_id=bob.id, is_public=False)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    a = Api(project_id=p2.id, method="GET", path="/secret", name="机密")
    session.add(a)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # alice 搜不到 bob 私项目的接口
        r = await c.get("/api/v1/search", params={"q": "secret"}, headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.json()["apis"] == []
        # 项目名可搜到自己的
        r2 = await c.get("/api/v1/search", params={"q": "搜一"}, headers=_bearer("alice"))
        assert [p["code"] for p in r2.json()["projects"]] == ["s1"]
        # bob 搜到自己的
        r3 = await c.get("/api/v1/search", params={"q": "secret"}, headers=_bearer("bob"))
        assert [x["path"] for x in r3.json()["apis"]] == ["/secret"]

        # project_names 与 apis 同口径：alice 不可见 bob 的私项目，
        # 所以既看不到接口，也看不到它的名字。
        # ⚠️ 注意这条**不是**泄漏的唯一防线（apis/examples/logs 上游都已过滤，
        # needed 里本来就只剩可见 id），它是纵深防御。实测：单独去掉 names 查询的
        # _scope 这条不会红 —— 因为 needed 已空。真正的上游失效由上面的
        # `assert r.json()["apis"] == []` 兜住。别把两条防线误当一条写测试。
        assert r.json()["project_names"] == {}, (
            f"alice 拿到了不该看到的项目名：{r.json()['project_names']}"
        )
        assert r3.json()["project_names"] == {str(p2.id): "搜二"}


@pytest.mark.asyncio
async def test_global_search_returns_project_names(session):
    """接口/模板命中时也要能拿到所属项目名。

    `projects` 只含**名字本身命中**关键词的项目；靠接口命中的项目不在其中
    （搜接口 path 时 projects 常为空数组）。所以响应必须另给 project_names，
    否则前端只能显示裸 id —— 用户仍然不知道这条接口属于哪个项目。
    """
    session.add(User(username="carol", password_hash=hash_password("p"), is_admin=True))
    await session.commit()
    carol = (await session.execute(select(User).where(User.username == "carol"))).scalars().one()
    p1 = Project(code="pn1", name="项目甲", owner_id=carol.id)
    p2 = Project(code="pn2", name="项目乙", owner_id=carol.id)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    session.add(Api(project_id=p1.id, method="GET", path="/orders", name="订单"))
    session.add(Api(project_id=p2.id, method="GET", path="/orders", name="订单"))
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/search", params={"q": "/orders"}, headers=_bearer("carol"))
        assert r.status_code == 200, r.text
        body = r.json()
        # 关键词只命中接口，projects 为空 —— 这正是需要 project_names 的场景
        assert body["projects"] == []
        assert len(body["apis"]) == 2
        names = body["project_names"]
        # 每个命中的 project_id 都有名字，且值真的是项目名（不是空串/编号）。
        # ⚠️ 别写成 `names == {...} or len(names) == 2`：那个 or 让断言只查数量，
        # 值全错也过。id 是自增的不确定，所以逐条查值，不猜 key。
        assert len(names) == 2, names
        for a in body["apis"]:
            pid = a["project_id"]
            assert str(pid) in names, f"project_id={pid} 没有对应项目名：{names}"
            assert names[str(pid)] in {"项目甲", "项目乙"}, f"project_id={pid} 名字不对：{names}"
        # 两个项目的名字都必须出现（不能两次都返回同一个）
        assert set(names.values()) == {"项目甲", "项目乙"}, names

    # 键必须是字符串（JSON object 的 key 类型）
    assert all(isinstance(k, str) for k in body["project_names"])


@pytest.mark.asyncio
async def test_global_search_examples_do_not_share_api_keyspace(session):
    """模板行的 project_id 不能被 api/example 的 id 交错串掉。

    api_projects 曾经被两种实体共用键空间：写入用 Api.id，examples 分支又用
    ApiExample.id 往里 update，而响应读的是 api_id。同名 dict 混两种 id 不会
    报错，只会静默串值 —— 实测 api id {1,2} × example id {1,2} 交叉时 2/2 行
    挂到错误项目上，用户点进一个看不到该接口的项目页。

    api 与 api_example 是两张独立自增表，删旧接口再新建、或导入历史数据时
    两个 id 空间必然交错。所以这条不是理论缺陷，必须钉住。

    现在的实现是 examples 分支单独存 [(example, project_id), ...] 配对
    （search.py 里 examples 变量），响应直接读配对里的 pid，不再经过任何
    以 id 为键的 dict —— 所以"把 update 加回去"能精确变红。
    """
    session.add(User(username="dave", password_hash=hash_password("p"), is_admin=True))
    await session.commit()
    dave = (await session.execute(select(User).where(User.username == "dave"))).scalars().one()
    pa = Project(code="kx1", name="项目甲", owner_id=dave.id)
    pb = Project(code="kx2", name="项目乙", owner_id=dave.id)
    session.add_all([pa, pb])
    await session.commit()
    await session.refresh(pa)
    await session.refresh(pb)
    # 刻意让两个 id 空间交错：example 1 属于 api 2（乙），example 2 属于 api 1（甲）
    a1 = Api(project_id=pa.id, method="GET", path="/a1", name="模板接口一")
    a2 = Api(project_id=pb.id, method="GET", path="/a2", name="模板接口二")
    session.add_all([a1, a2])
    await session.commit()
    await session.refresh(a1)
    await session.refresh(a2)
    # 交叉：模板甲挂在接口二（乙）下，模板乙挂在接口一（甲）下。
    # ⚠️ 关键词必须同时命中**接口**（否则 api_ids 为空，examples 分支整段跳过，
    # 这条测试会空跑而全绿 —— 第一版就踩了这个，examples 返回 []）。
    session.add_all([
        ApiExample(api_id=a2.id, name="模板甲"),
        ApiExample(api_id=a1.id, name="模板乙"),
    ])
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/search", params={"q": "模板"}, headers=_bearer("dave"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["examples"]) == 2, body["examples"]
        # 每条模板的 project_id 必须等于它所属接口的真实项目
        truth = {a1.id: pa.id, a2.id: pb.id}
        names = body["project_names"]
        for ex in body["examples"]:
            want = truth[ex["api_id"]]
            assert ex["project_id"] == want, (
                f"模板 {ex['id']}（api_id={ex['api_id']}）的 project_id={ex['project_id']}，"
                f"应为 {want} —— api/example id 空间串了"
            )
            assert names[str(want)] in {"项目甲", "项目乙"}
