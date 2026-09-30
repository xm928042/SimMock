"""项目级联删除测试（app/services/cascade.py）。

为什么本文件值得存在：本仓库 DDL 不建外键（mockapi_schema.sql 第 3-4 行口径），
级联完全由应用层保证。删错一张子表 = 删完项目后残留半张表，且**不报错**——
没有 FK 就没有约束去失败，只能靠测试断言「该没的确实没了」。

原先全仓零 cascade 测试（继承缺口）。本文件按行为断言（行还在不在），
不断言 SQL 语句顺序或元数据。级联顺序的书面说明在 cascade.py 的 docstring，
本文件不重复该契约、也不假装覆盖它。

变异测试实测（改坏代码看是否变红）：
- 整段 delete(Asset) 被删                      → FAIL（能抓）
- project_id 过滤被误删成全表删                 → FAIL（能抓）
- assets 与 api_examples 两段删除调换先后        → 仍全绿，**行集断言层抓不住**：
  零外键下两段独立 DELETE 的谓词互不引用，最终行集与先后无关。SQL 的发出
  顺序本身可观测（before_cursor_execute 收集语句序列可让调换变红），但那会
  锁实现细节而非行为，本任务选择不锁 —— 是取舍，不是测不了。
- 删掉 if not project_ids 早退守卫              → 仍全绿，SQLAlchemy 2.0 把
  IN () 展开为恒假表达式。下方空列表用例是**意图记录**（保留守卫这一约定），
  不是变异检测意义上的不变量守卫。

据上一条，顺序维度的唯一书面真源是 cascade.py 的 docstring。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.asset import Asset
from app.models.project import Project
from app.models.user import User
from app.services.cascade import cascade_delete_projects


async def _setup(session):
    u = User(username="alice", password_hash="p")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p1 = Project(code="p1", name="p1", owner_id=u.id)
    p2 = Project(code="p2", name="p2", owner_id=u.id)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    return u, p1, p2


def _asset(project_id: int, name: str) -> Asset:
    return Asset(
        project_id=project_id,
        kind="upload",
        name=name,
        mime="image/png",
        filename=f"{name}.png",
        size_bytes=3,
        content_b64="YWJj",
    )


@pytest.mark.asyncio
async def test_cascade_delete_projects_removes_assets(session):
    """删项目 1 必须带走项目 1 的资源，且不动项目 2 的。

    守的不变量：mockplat_assets 零外键（级联全靠本函数）。漏删 = 删完项目
    留下一批无主的资源行，无报错、无告警，只在用户翻资源库时才发现。
    """
    _, p1, p2 = await _setup(session)
    session.add_all([_asset(p1.id, "a1"), _asset(p2.id, "a2")])
    await session.commit()

    await cascade_delete_projects(session, [p1.id])
    await session.commit()

    left = (await session.execute(
        select(Asset.project_id, Asset.name))).all()
    assert [(r[0], r[1]) for r in left] == [(p2.id, "a2")], (
        "项目 1 的资源没被级联删掉（无外键兜底，不会报错，只会静默残留）")


@pytest.mark.asyncio
async def test_cascade_delete_projects_empty_list_is_noop(session):
    """空 project_ids 不得误删任何资源。

    意图记录，非变异守卫：把 `if not project_ids: return` 整段删掉本用例仍绿
    （SQLAlchemy 2.0 把 IN () 展开为恒假表达式）。留着是为了把「空入参是
    no-op」写进代码，使后来者不必去读 `IN ()` 的方言展开。
    """
    _, p1, p2 = await _setup(session)
    session.add_all([_asset(p1.id, "a1"), _asset(p2.id, "a2")])
    await session.commit()

    await cascade_delete_projects(session, [])
    await session.commit()

    n = (await session.execute(select(Asset.id))).scalars().all()
    assert len(n) == 2, "空 project_ids 竟然删了资源"
