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
