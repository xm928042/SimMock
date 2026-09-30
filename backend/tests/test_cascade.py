"""项目级联删除测试（app/services/cascade.py）。

为什么本文件值得存在：本仓库 DDL 不建外键（mockapi_schema.sql 第 3-4 行口径），
级联完全由应用层保证。删错一张子表 = 删完项目后残留半张表，且**不报错**——
没有 FK 就没有约束去失败，只能靠测试断言「该没的确实没了」。

原先全仓零 cascade 测试（继承缺口）。本文件按行为断言（行还在不在），
不断言 SQL 语句顺序或元数据：顺序契约的守护点是 docstring 与行内注释，
行为断言只验结果对不对。

已用变异测试核实本文件能抓住：整段 assets 级联删除被删（FAIL）、
project_id 过滤被误删成全表删（FAIL）。抓不住的是「assets 与 api_examples
两段删除被调换先后」——因为零外键下两段都是独立 DELETE，最终行集完全相同，
只有中间态的悬空引用差别，而中间态在提交后不可观测。该维度的守护点是
cascade.py 的 docstring（顺序契约的书面表达），不是这里的断言。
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
    """空 project_ids 不得误删任何资源（批量删除接口的边界）。"""
    _, p1, p2 = await _setup(session)
    session.add_all([_asset(p1.id, "a1"), _asset(p2.id, "a2")])
    await session.commit()

    await cascade_delete_projects(session, [])
    await session.commit()

    n = (await session.execute(select(Asset.id))).scalars().all()
    assert len(n) == 2, "空 project_ids 竟然删了资源"
