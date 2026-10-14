"""ORM 层唯一约束与 scope 语义（create_all 路径 = 测试库建表的唯一真源，MySQL）。

为什么在 ORM 层测而不是走 HTTP：唯一约束是**表结构**的语义（api_key 生成列 +
三元 UniqueConstraint），只有 create_all 出来的库能验证它；走 HTTP 会被路由层
的前置校验（重名 409、scope 校验）挡在前面，根本压不到约束上。

四条例型（docstring 里点名，缺一条就说明约束退化了）：
1. global 同名互斥            —— api_key=0 同一槽，第二行必被拒；
2. interface + api_id NULL    —— 非法组合，模型层表现为撞 api_key=0 同一槽；
3. global 与 interface 同名共存 / 两个 api 同名共存 —— api_key 把槽分开；
4. ORM 不写 api_key           —— 生成列的值只能来自 COALESCE(api_id, 0)。

⚠️ 用例 2 只在**模型层**"撞槽"这一层被拒：scope='interface' 而 api_id NULL 的
**应用层**校验已落地（2026-10-14 二期 Task 8：`create_variable` 的 scope↔api_id
一致性校验），所以生产路径上它已经有友好报错。本用例断言的是**更靠下的兜底** ——
应用层若被绕过，数据库自己也不放它过去。两层都要在，缺一层就是一个静默的脏数据入口。
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.security import hash_password


@pytest_asyncio.fixture
async def project(session):
    u = User(username="u-varmodel", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="varmodel", name="varmodel", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


@pytest_asyncio.fixture
async def api(session, project):
    a = Api(project_id=project.id, method="GET", path="/v", match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


@pytest_asyncio.fixture
async def other_api(session, project):
    a = Api(project_id=project.id, method="POST", path="/w", match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


@pytest.mark.asyncio
async def test_unique_constraints_across_scopes(session, project, api, other_api):
    """四例：global 同名互斥 / global+interface 同名共存 / 两 api 同名共存 / ORM 不写 api_key。"""
    # id 一次性取走：commit 会让 ORM 对象过期，rollback 之后再读属性会触发
    # 同步懒加载（AsyncSession 里直接 MissingGreenlet）。
    pid, aid, oid = project.id, api.id, other_api.id

    async def mk(name, api_id=None, scope="global"):
        session.add(BankVariable(project_id=pid, name=name, value="v",
                                 api_id=api_id, scope=scope))
        await session.commit()
    await mk("tok")                                    # global 第一行
    with pytest.raises(IntegrityError):
        await mk("tok")                                # global 同名 → 互斥
    await session.rollback()
    with pytest.raises(IntegrityError):
        await mk("tok", api_id=None, scope="interface")    # interface 但 api_id NULL → 也撞 api_key=0
    # ↑ 这行必须失败：scope='interface' 而 api_id NULL 是非法组合（Task 8 已加应用层校验；这里是模型层兜底），
    #   在模型层表现为撞 api_key=0 唯一槽
    await session.rollback()
    await mk("tok", api_id=aid, scope="interface")     # global + interface 同名共存
    await mk("tok", api_id=oid, scope="interface")     # 两 api 同名共存
    # api_key 由**数据库**按 COALESCE(api_id, 0) 生成，ORM 从不写它 ——
    # 上面三行没有任何一处传 api_key，落库值却各不相同正是这句话的证明。
    col = BankVariable.__table__.c["api_key"]
    assert col.computed is not None, "api_key 必须是生成列（禁手工写）"
    assert "api_id" in str(col.computed.sqltext)
    rows = (await session.execute(
        select(BankVariable).order_by(BankVariable.id)
    )).scalars().all()
    assert [(r.name, r.api_id, r.api_key, r.scope) for r in rows] == [
        ("tok", None, 0, "global"),
        ("tok", aid, aid, "interface"),
        ("tok", oid, oid, "interface"),
    ]


def test_scope_defaults_are_deliberately_different():
    """CaptureRule 缺省 interface（规则），VariableBase 缺省 global（手工变量）——故意不同，防混记。"""
    from app.schemas.bank import CaptureRule, VariableCreate
    assert CaptureRule(var="x").scope == "interface"
    assert VariableCreate(name="x").scope == "global"
