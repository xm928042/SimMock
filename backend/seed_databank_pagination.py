"""给**dev 库**造数据银行分页验证用的种子（用户 + 项目 + 25 操作 + 25 变量）。

为什么需要它：跑 backend 回归测试时 conftest 的 `_truncate_all_data` 会把 dev 库
清空（test engine 与 dev engine 指向同一个 SIMMOCK_DB_URL）。清完之后 dev server
还活着但库里什么都没了，浏览器验证会拿到 401「用户已不存在」。

所以这个脚本**只往 dev 库写**，用 app.security.hash_password 造一个真能登录的
alice，再走 HTTP API 造操作/变量（与前端走完全同一条路，顺带验了创建链路）。

跑法：cd backend && python3 seed_databank_pagination.py
"""
from __future__ import annotations

import asyncio
import sys

import httpx

from app.db import engine
from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

BASE = "http://127.0.0.1:8000"
N_OPS = 25
N_VARS = 25


async def ensure_user_and_project() -> int:
    async with AsyncSession(engine, expire_on_commit=False) as s:
        u = (await s.execute(select(User).where(User.username == "alice"))).scalar_one_or_none()
        if u is None:
            u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
            s.add(u)
            await s.commit()
            await s.refresh(u)
        p = (await s.execute(
            select(Project).where(Project.owner_id == u.id).order_by(Project.id)
        )).scalars().first()
        if p is None:
            p = Project(code="databank", name="数据银行", owner_id=u.id)
            s.add(p)
            await s.commit()
            await s.refresh(p)
        return p.id


async def main() -> None:
    pid = await ensure_user_and_project()
    tok = create_access_token("alice")
    H = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}

    # 先清掉本项目下旧的验证数据，保证 25 这个数是对的（幂等可重跑）
    async with httpx.AsyncClient(base_url=BASE) as c:
        r = await c.get(f"/api/v1/projects/{pid}/bank-operations", headers=H,
                        params={"page_size": 200})
        r.raise_for_status()
        for op in r.json()["items"]:
            if op["name"].startswith("分页验证操作"):
                await c.delete(f"/api/v1/projects/{pid}/bank-operations/{op['id']}", headers=H)
        rv = await c.get(f"/api/v1/projects/{pid}/bank-variables", headers=H,
                         params={"page_size": 200})
        rv.raise_for_status()
        for v in rv.json()["items"]:
            # ⚠️ 前缀是 pv_ 而不是 pv_op_：验证脚本还会造 pv_fmt_demo / pv_ml_demo /
            #    pv_expand_demo。只删 pv_op_ 的话，二次运行时这些名字已存在，
            #   重建那步会 409 Conflict，于是**留在库里的是上一次的旧值** ——
            #   表现为「改了测试数据却没变化」，非常难查。
            if v["name"].startswith("pv_"):
                await c.delete(f"/api/v1/projects/{pid}/bank-variables/{v['id']}", headers=H)

        made_ops = 0
        for i in range(N_OPS):
            resp = await c.post(
                f"/api/v1/projects/{pid}/bank-operations", headers=H,
                # http_request 而不是 db_query：后者**必须选数据源**（后端 400
                # 「db_query 操作必须选择数据银行中的数据源」），而这里只想造列表数据。
                json={"name": f"分页验证操作{str(i).zfill(2)}",
                      "op_type": "http_request", "http_method": "GET",
                      "http_url": "https://example.com/health"},
            )
            if resp.status_code != 201:
                print("建操作失败", resp.status_code, resp.text[:300])
                sys.exit(1)
            made_ops += 1
        made_vars = 0
        for i in range(N_VARS):
            resp = await c.post(
                f"/api/v1/projects/{pid}/bank-variables", headers=H,
                json={"name": f"pv_op_{str(i).zfill(2)}", "value": f"v{i}"},
            )
            if resp.status_code != 201:
                print("建变量失败", resp.status_code, resp.text[:300])
                sys.exit(1)
            made_vars += 1

    print(f"project_id={pid}")
    print(f"造了 {made_ops} 条操作 + {made_vars} 个变量")
    print("TOKEN=" + tok)


if __name__ == "__main__":
    asyncio.run(main())
