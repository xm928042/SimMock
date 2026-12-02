"""双连接锁等待的可观测同步（Round 3 P2-2）。

固定 sleep 或 ``wait_for`` 超时只能说明「任务还没完成」，不能说明它**已经
抵达目标行锁**：调度慢时任务可能还没发 SQL，测试却先超时；去掉承重的锁后
任务可能卡在别处，断言照样绿。生产 MySQL 的
``performance_schema.data_lock_waits`` 直接给出「谁在等谁」：等请求进入
真实锁等待再提交持锁事务，断言才不是时序巧合。
"""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import text

#: 统一的锁等待视图：等待行 + 等待线程 + 阻塞事务。
#:
#: 不能用 ``REQUESTING_ENGINE_TRANSACTION_ID`` 回连 ``innodb_trx``：只读等待
#: 事务在两处报出的 trx id 可能不同（实测 MySQL 8.0：``innodb_trx.trx_id``
#: 是一个大数，而 ``data_lock_waits`` 给的是另一个 id），join 会落空。
#: 等待方改从 ``data_locks.THREAD_ID → threads.PROCESSLIST_ID`` 定位；阻塞方
#: 仍是写事务，回连 ``innodb_trx`` 稳定成立。
#:
#: 必须始终 join ``data_locks``：``OBJECT_NAME`` / ``INDEX_NAME`` /
#: ``LOCK_MODE`` 都在 ``data_locks`` 上，只有 blocker 条件时同样需要它。
_LOCK_WAIT_BASE = (
    "SELECT COUNT(*) FROM performance_schema.data_locks l "
    "JOIN performance_schema.threads t "
    "  ON t.THREAD_ID = l.THREAD_ID "
    "JOIN performance_schema.data_lock_waits w "
    "  ON w.REQUESTING_ENGINE_TRANSACTION_ID = l.ENGINE_TRANSACTION_ID "
    "JOIN information_schema.innodb_trx b "
    "  ON b.trx_id = w.BLOCKING_ENGINE_TRANSACTION_ID "
    "WHERE l.LOCK_STATUS = 'WAITING' "
    "  AND b.trx_mysql_thread_id = :blocker"
)


async def conn_id(session) -> int:
    """取当前会话的 MySQL 连接 id（锁等待视图按它关联）。"""
    return (await session.execute(text("SELECT CONNECTION_ID()"))).scalar_one()


async def wait_lock_wait(
    poll, *, blocker_tid: int, waiter_tid: int | None = None,
    object_name: str | None = None, index_name: str | None = None,
    lock_mode: str | None = None, timeout: float = 5.0,
) -> None:
    """等到出现「waiter 等待 blocker」的锁等待；超时说明没走到栅栏。

    ``poll`` 必须是 AUTOCOMMIT 会话：普通 REPEATABLE READ 快照会让
    ``performance_schema`` 的计数停在旧值。

    Round 5 P2-3：只证明「存在等待」不够——被测事务可能同时改成员行/审计行，
    等待对象换成二级索引锁后测试照样绿。``object_name`` / ``index_name`` /
    ``lock_mode`` 把等待钉到具体的表、索引与锁模式（如 Project 栅栏用例应
    断言 ``simmock_projects`` + ``PRIMARY``）。
    """
    sql = _LOCK_WAIT_BASE
    params: dict[str, int | str] = {"blocker": blocker_tid}
    if waiter_tid is not None:
        params["waiter"] = waiter_tid
    extra: list[str] = []
    if object_name is not None:
        extra.append("l.OBJECT_NAME = :object_name")
        params["object_name"] = object_name
    if index_name is not None:
        extra.append("l.INDEX_NAME = :index_name")
        params["index_name"] = index_name
    if lock_mode is not None:
        extra.append("l.LOCK_MODE = :lock_mode")
        params["lock_mode"] = lock_mode
    if extra:
        sql = sql + " AND " + " AND ".join(extra)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # 不吞异常：权限/语法/连接错误若被当成「没看到等待」，测试会以
        # 一个看似时序问题的超时掩盖真实故障（Round 3 P2-2 的反面）。
        count = (await poll.execute(text(sql), params)).scalar_one()
        if count:
            return
        await asyncio.sleep(0.02)
    who = (
        f"连接 {waiter_tid} 等待连接 {blocker_tid}"
        if waiter_tid is not None else f"连接 {blocker_tid} 被等待"
    )
    raise AssertionError(f"没有观察到锁等待：{who}")
