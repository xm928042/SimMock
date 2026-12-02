"""响应模板版本号的并发回归（2026-11-01 二轮审计 P1）。

背景：为了在 REPEATABLE READ 下读到「最新已提交版本」，版本服务曾直接对
`ExampleVersion` 做 `SELECT ... FOR UPDATE`。当某个 example 还没有任何版本时，
唯一索引 `(example_id, version_no)` 上的空范围锁定读会取 supremum gap 锁；
两个**不同** example 并发首版时各持 gap 锁再各自 INSERT，实测 1213 死锁
10/10。票据在 verify 时已消费，AI apply 失败后用户只能重新预览。

修法：空版本集绝不取锁定读；先普通读探测，确认非空才锁定读；插入用
savepoint（测试夹具是 AUTOCOMMIT，失败语句本身不污染事务）兜唯一键冲突。
本文件用两个真实事务复现当时的并发形态，作为回归守卫。
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.api import Api
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.example_versions import ensure_initial_version, record_version


async def _seed(session, n_examples: int = 2) -> list[int]:
    # 唯一后缀：同一测试库上并行跑会话/重跑时，固定用户名与项目 code 会撞
    # 唯一键（三轮审计 P3-3）。
    tag = uuid.uuid4().hex[:8]
    u = User(username=f"conc_{tag}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=f"conc_{tag}", name=f"conc_{tag}", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path=f"/conc/{tag}")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    ids: list[int] = []
    for i in range(n_examples):
        ex = ApiExample(
            api_id=a.id,
            name=f"e{i}",
            status_code=200,
            response_body='{"v":1}',
        )
        session.add(ex)
        await session.commit()
        await session.refresh(ex)
        ids.append(ex.id)
    return ids


def _maker():
    engine = create_async_engine(get_settings().db_url)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _run_pair(fn) -> list[BaseException | None]:
    """两个独立事务同时执行 fn(session, barrier)；返回各自的异常。"""
    engine, maker = _maker()
    barrier = asyncio.Barrier(2)

    async def worker() -> None:
        async with maker() as s:
            # 死锁/锁等待要快速失败，别把测试拖到 50s
            await s.execute(text("SET SESSION innodb_lock_wait_timeout = 5"))
            await fn(s, barrier)
            await s.commit()

    try:
        results = await asyncio.gather(
            worker(), worker(), return_exceptions=True
        )
    finally:
        await engine.dispose()
    return [r if isinstance(r, BaseException) else None for r in results]


async def _wait(barrier: asyncio.Barrier) -> None:
    # 15s：机器忙时两个 worker 的启动间隔可能超过 5s（三轮审计 P3-3 曾偶发）
    try:
        await asyncio.wait_for(barrier.wait(), timeout=15)
    except asyncio.TimeoutError:
        raise AssertionError("并发双方没能同时到达屏障（测试自身超时）")


@pytest.mark.asyncio
async def test_ensure_concurrent_different_examples(session):
    """不同 example 并发首版：空版本集不得取 gap 锁（旧实现 1213 10/10）。"""
    ex_ids = await _seed(session)

    # 两个 worker 用同一个函数，靠当前任务区分 example
    current = {"i": 0}

    async def work(s, barrier) -> None:
        idx = current["i"]
        current["i"] += 1
        ex = await s.get(ApiExample, ex_ids[idx])
        await _wait(barrier)
        await ensure_initial_version(s, ex)

    errors = await _run_pair(work)
    assert errors == [None, None], f"并发首版失败：{errors}"

    for ex_id in ex_ids:
        rows = (
            await session.execute(
                select(ExampleVersion).where(ExampleVersion.example_id == ex_id)
            )
        ).scalars().all()
        assert [r.version_no for r in rows] == [1]


@pytest.mark.asyncio
async def test_ensure_concurrent_same_example(session):
    """同一 example 并发首版：行锁串行，另一个撞唯一键后静默收敛为 1 版。"""
    (ex_id,) = await _seed(session, n_examples=1)

    async def work(s, barrier) -> None:
        ex = await s.get(ApiExample, ex_id)
        await _wait(barrier)
        await ensure_initial_version(s, ex)

    errors = await _run_pair(work)
    assert errors == [None, None], f"并发首版失败：{errors}"
    rows = (
        await session.execute(
            select(ExampleVersion).where(ExampleVersion.example_id == ex_id)
        )
    ).scalars().all()
    assert [r.version_no for r in rows] == [1]


@pytest.mark.asyncio
async def test_record_concurrent_same_example(session):
    """同一 example 并发记版：版本号连续且不重复（行锁 + 撞号重试）。"""
    (ex_id,) = await _seed(session, n_examples=1)
    await session.execute(
        ExampleVersion.__table__.insert().values(
            example_id=ex_id,
            version_no=1,
            snapshot={"response_body": '{"v":1}'},
            source="create",
        )
    )
    await session.commit()

    counter = {"i": 0}

    async def work(s, barrier) -> None:
        idx = counter["i"]
        counter["i"] += 1
        ex = await s.get(ApiExample, ex_id)
        ex.response_body = f'{{"v":{idx + 2}}}'
        await _wait(barrier)
        await record_version(s, ex, source="manual")

    errors = await _run_pair(work)
    assert errors == [None, None], f"并发记版失败：{errors}"
    rows = (
        await session.execute(
            select(ExampleVersion)
            .where(ExampleVersion.example_id == ex_id)
            .order_by(ExampleVersion.version_no)
        )
    ).scalars().all()
    assert [r.version_no for r in rows] == [1, 2, 3]
    assert len({r.version_no for r in rows}) == 3
