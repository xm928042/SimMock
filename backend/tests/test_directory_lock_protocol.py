"""P1-3：目录行锁协议的双连接回归测试。

为什么必须双连接：单连接测试只能看最终状态，而本缺陷的形态是「删除方持有
目录锁时，写入方本应被阻塞在锁上」。最终状态可能因为时序巧合正确（删除方
恰好在写入方提交之后才采集），把锁整个去掉也照样绿。所以这里对**阻塞本身**
下断言：写入任务在删除事务提交前必须停在锁上（``wait_for`` 超时），提交后
必须失败（父/目标已不存在），并且库里零孤儿行。

零外键契约是前提：``Directory.parent_id`` 与 ``Api.directory_id`` 都没有 FK，
数据库不会替我们挡（见 ``services/directory_locks.py``）。
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.errors import AppError, ErrorCode
from app.models.api import Api
from app.models.directory import Directory
from app.models.project import Project
from app.models.user import User
from app.routers.apis import create_api
from app.routers.directories import create_directory, update_directory
from app.routers.port import _ensure_directory
from app.schemas.api import ApiCreate
from app.schemas.directory import DirectoryCreate, DirectoryUpdate
from app.security import hash_password
from app.services.ai_assistant.v2.delete_tools import _execute_resource_delete
from app.services.ai_assistant.v2.workflow import WorkflowError
from app.services.resource_delete import (
    DeleteImpactChanged, delete_directory_tree,
)
from tests.lock_wait import conn_id, wait_lock_wait


@pytest_asyncio.fixture
async def poll_session():
    """AUTOCOMMIT 会话：轮询 performance_schema 的锁等待视图。"""
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def tx_maker():
    """非 AUTOCOMMIT 的会话工厂：每个 session 自己持有真实事务与行锁。"""
    engine = create_async_engine(get_settings().db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _user_project(session, code: str):
    user = User(username=f"lock-{code}", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return user, project


async def _directory(session, project_id: int, name: str, parent_id: int = 0):
    row = Directory(project_id=project_id, parent_id=parent_id, name=name)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _api(session, project_id: int, path: str, directory_id: int = 0):
    row = Api(project_id=project_id, directory_id=directory_id,
              method="GET", path=path, match_type="exact")
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _assert_blocked_until_commit(
    task, deleter, waiter_tid: int, deleter_tid: int, poll_session,
) -> None:
    """任务在删除事务提交前必须停在锁上；提交后必须按预期失败。

    不用固定 sleep / 超时猜时序：在 ``data_lock_waits`` 里等到「waiter 连接
    正在等 deleter 连接」再提交，证明任务确实抵达了目标行锁（Round 3 P2-2）。

    连接 id 必须在**任务启动前**取好：任务运行期间会话正被它使用，再从
    测试协程对这个会话发 SQL 会撞上 SQLAlchemy 的并发状态保护。
    """
    await wait_lock_wait(
        poll_session, blocker_tid=deleter_tid, waiter_tid=waiter_tid,
    )
    assert not task.done()
    await deleter.commit()


async def _count(session, model) -> int:
    return (
        await session.execute(select(func.count()).select_from(model))
    ).scalar_one()


async def test_delete_holds_root_lock_and_blocks_api_create(
    session, tx_maker, poll_session,
):
    """根目录行锁：删除事务未提交时，往根目录建接口必须被阻塞。"""
    user, project = await _user_project(session, "root-api")
    root = await _directory(session, project.id, "root")

    async with tx_maker() as deleter, tx_maker() as creator:
        await delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id)
        waiter_tid = await conn_id(creator)
        deleter_tid = await conn_id(deleter)
        task = asyncio.create_task(create_api(
            ApiCreate(method="GET", path="/orphan", directory_id=root.id),
            project, user, creator,
        ))
        await _assert_blocked_until_commit(
            task, deleter, waiter_tid, deleter_tid, poll_session)
        # 删除已提交：创建方拿到锁时行已不在 → notFound，零写入。
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.key == "errors.directory.notFound"

    assert await _count(session, Api) == 0
    assert await _count(session, Directory) == 0


async def test_delete_locks_every_layer_and_blocks_child_api_create(
    session, tx_maker, poll_session,
):
    """逐层目录锁：子目录下建接口同样被阻塞（只有根锁不够）。"""
    user, project = await _user_project(session, "layer-api")
    root = await _directory(session, project.id, "root")
    child = await _directory(session, project.id, "child", parent_id=root.id)

    async with tx_maker() as deleter, tx_maker() as creator:
        await delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id)
        waiter_tid = await conn_id(creator)
        deleter_tid = await conn_id(deleter)
        task = asyncio.create_task(create_api(
            ApiCreate(method="GET", path="/child-orphan", directory_id=child.id),
            project, user, creator,
        ))
        await _assert_blocked_until_commit(
            task, deleter, waiter_tid, deleter_tid, poll_session)
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.key == "errors.directory.notFound"

    assert await _count(session, Api) == 0
    assert await _count(session, Directory) == 0


async def test_delete_blocks_directory_create_under_locked_parent(
    session, tx_maker, poll_session,
):
    """建目录必须先锁父：删除事务持有父锁时 create_directory 被阻塞。"""
    user, project = await _user_project(session, "dir-create")
    root = await _directory(session, project.id, "root")

    async with tx_maker() as deleter, tx_maker() as creator:
        await delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id)
        waiter_tid = await conn_id(creator)
        deleter_tid = await conn_id(deleter)
        task = asyncio.create_task(create_directory(
            DirectoryCreate(name="new-child", parent_id=root.id),
            project, user, creator,
        ))
        await _assert_blocked_until_commit(
            task, deleter, waiter_tid, deleter_tid, poll_session)
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.key == "errors.directory.parentMissing"

    assert await _count(session, Directory) == 0


async def test_delete_blocks_directory_move_out_of_tree(
    session, tx_maker, poll_session,
):
    """移动目录要锁目录行：删除事务持锁时移动被阻塞，提交后 notFound。"""
    user, project = await _user_project(session, "dir-move")
    root = await _directory(session, project.id, "root")
    child = await _directory(session, project.id, "child", parent_id=root.id)

    async with tx_maker() as deleter, tx_maker() as creator:
        await delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id)
        waiter_tid = await conn_id(creator)
        deleter_tid = await conn_id(deleter)
        task = asyncio.create_task(update_directory(
            child.id, DirectoryUpdate(parent_id=0), creator, user,
        ))
        await _assert_blocked_until_commit(
            task, deleter, waiter_tid, deleter_tid, poll_session)
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.code_enum == ErrorCode.NOT_FOUND

    assert await _count(session, Directory) == 0


async def test_expected_cascade_ids_match_allows_delete(session, tx_maker):
    """审批集合与锁内重算一致：正常删除。"""
    _user, project = await _user_project(session, "expected-ok")
    root = await _directory(session, project.id, "root")
    child = await _directory(session, project.id, "child", parent_id=root.id)
    await _api(session, project.id, "/a", directory_id=child.id)

    async with tx_maker() as s:
        preview = await delete_directory_tree(
            s, directory_id=root.id, project_id=project.id, dry_run=True)
        result = await delete_directory_tree(
            s, directory_id=root.id, project_id=project.id,
            expected_cascade_ids=preview.cascade_ids,
        )
        await s.commit()

    assert result.applied is True
    assert await _count(session, Directory) == 0
    assert await _count(session, Api) == 0


async def test_locked_recount_drift_raises_and_deletes_nothing(
    session, tx_maker,
):
    """审批后新增接口 → 锁内集合与 expected 不等 → 零删除。"""
    _user, project = await _user_project(session, "expected-drift")
    root = await _directory(session, project.id, "root")

    async with tx_maker() as s:
        preview = await delete_directory_tree(
            s, directory_id=root.id, project_id=project.id, dry_run=True)
        # 审批之后、执行之前：另一个连接新增一个挂在目标目录下的接口。
        # 本事务的普通读快照看不到它，锁内当前读能看到 —— 正是要比对的漂移。
        await _api(session, project.id, "/late", directory_id=root.id)
        with pytest.raises(DeleteImpactChanged):
            await delete_directory_tree(
                s, directory_id=root.id, project_id=project.id,
                expected_cascade_ids=preview.cascade_ids,
            )
        await s.rollback()

    # 零删除：目录与两个接口（种子里的 /late）都还在。
    assert await _count(session, Directory) == 1
    assert await _count(session, Api) == 1


async def test_execute_resource_delete_maps_drift_to_workflow_error(
    session, tx_maker,
):
    """V2 执行入口把 DeleteImpactChanged 映射成 delete_impact_changed。"""
    user, project = await _user_project(session, "expected-map")
    root = await _directory(session, project.id, "root")

    async with tx_maker() as s:
        preview = await delete_directory_tree(
            s, directory_id=root.id, project_id=project.id, dry_run=True)
        payload = {
            "target_type": "directory",
            "target_ids": [root.id],
            "project_id": project.id,
            "names": list(preview.names),
            "impact": {
                "counts": dict(preview.counts),
                "cascade_ids": {
                    key: list(ids)
                    for key, ids in preview.cascade_ids.items()
                },
            },
        }
        await _api(session, project.id, "/late", directory_id=root.id)
        with pytest.raises(WorkflowError) as excinfo:
            await _execute_resource_delete(s, user=user, payload=payload)
        assert excinfo.value.code == "delete_impact_changed"
        await s.rollback()

    assert await _count(session, Directory) == 1
    assert await _count(session, Api) == 1


async def test_restore_api_snapshot_falls_back_to_root_when_directory_gone(
    session,
):
    """回收站还原接口时，快照里的旧目录已删 → 挂回根，不写悬空 id。"""
    from app.services.recycle import restore_api_from_snapshot

    _user, project = await _user_project(session, "restore-api")
    api = await restore_api_from_snapshot(
        session, project.id,
        {"method": "GET", "path": "/restored", "directory_id": 999999},
    )
    await session.commit()
    assert api.directory_id == 0


async def test_restore_directory_tree_falls_back_to_root_when_parent_gone(
    session,
):
    """回收站还原目录树时，快照里的旧父目录已删 → 重建到根。"""
    from app.services.recycle import restore_directory_tree

    _user, project = await _user_project(session, "restore-dir")
    directory = await restore_directory_tree(
        session, project.id,
        {
            "directory": {"name": "d", "parent_id": 999999},
            "subdirectories": [],
            "apis": [],
        },
    )
    await session.commit()
    assert directory.parent_id == 0


def _gate_cascade_before_collect(monkeypatch):
    """在目录锁全部加完、级联采集**之前**设一道闸门。

    为什么需要闸门：完整的 ``delete_directory_tree`` 是原子的，它一旦跑完
    DELETE 就已经持有目录行锁 —— 后续写入方被 DELETE 的行锁挡住，测不出
    「显式目录锁」是否真的存在。闸门让删除事务停在「只持目录锁、尚未
    DELETE、也尚未采集 Api」的位置，此时：
    - 写入方能否成功，只取决于目录锁；
    - 也不会被 Api 锁定读的 gap lock 干扰。
    """
    from app.services import resource_delete as rd

    gate = asyncio.Event()
    started = asyncio.Event()
    original = rd._collect_directory_cascade

    async def gated(session, **kwargs):
        started.set()
        await gate.wait()
        return await original(session, **kwargs)

    monkeypatch.setattr(rd, "_collect_directory_cascade", gated)
    return gate, started


async def test_root_lock_serializes_rename_before_cascade(
    monkeypatch, session, tx_maker, poll_session,
):
    """根目录行锁本身挡住并发写（去掉根锁 → 本用例红）。"""
    user, project = await _user_project(session, "gate-root")
    root = await _directory(session, project.id, "root")
    await _directory(session, project.id, "child", parent_id=root.id)
    gate, started = _gate_cascade_before_collect(monkeypatch)

    async with tx_maker() as deleter, tx_maker() as creator:
        deleter_tid = await conn_id(deleter)
        delete_task = asyncio.create_task(delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id))
        await asyncio.wait_for(started.wait(), timeout=5)
        waiter_tid = await conn_id(creator)
        rename_task = asyncio.create_task(update_directory(
            root.id, DirectoryUpdate(name="renamed"), creator, user))
        await wait_lock_wait(
            poll_session, blocker_tid=deleter_tid, waiter_tid=waiter_tid,
        )
        assert not rename_task.done()
        gate.set()
        await delete_task
        await deleter.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(rename_task, timeout=5)
        assert excinfo.value.code_enum == ErrorCode.NOT_FOUND

    assert await _count(session, Directory) == 0


async def test_layer_lock_serializes_rename_before_cascade(
    monkeypatch, session, tx_maker, poll_session,
):
    """逐层目录行锁挡住子层并发写（去掉逐层锁 → 本用例红）。"""
    user, project = await _user_project(session, "gate-layer")
    root = await _directory(session, project.id, "root")
    mid = await _directory(session, project.id, "mid", parent_id=root.id)
    leaf = await _directory(session, project.id, "leaf", parent_id=mid.id)
    gate, started = _gate_cascade_before_collect(monkeypatch)

    async with tx_maker() as deleter, tx_maker() as creator:
        deleter_tid = await conn_id(deleter)
        delete_task = asyncio.create_task(delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id))
        await asyncio.wait_for(started.wait(), timeout=5)
        # 改名 leaf 会锁 [leaf, mid]：两者都在删除方的**层锁**集合里，且
        # mid 不是删除的根 —— 这样阻塞只可能来自逐层锁，不来自根锁。
        waiter_tid = await conn_id(creator)
        rename_task = asyncio.create_task(update_directory(
            leaf.id, DirectoryUpdate(name="renamed"), creator, user))
        await wait_lock_wait(
            poll_session, blocker_tid=deleter_tid, waiter_tid=waiter_tid,
        )
        assert not rename_task.done()
        gate.set()
        await delete_task
        await deleter.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(rename_task, timeout=5)
        assert excinfo.value.code_enum == ErrorCode.NOT_FOUND

    assert await _count(session, Directory) == 0


async def test_validate_directory_lock_serializes_api_create_before_cascade(
    monkeypatch, session, tx_maker, poll_session,
):
    """建接口的目录归属门锁父（去掉 _validate_directory 的锁 → 本用例红）。"""
    user, project = await _user_project(session, "gate-api")
    root = await _directory(session, project.id, "root")
    child = await _directory(session, project.id, "child", parent_id=root.id)
    gate, started = _gate_cascade_before_collect(monkeypatch)

    async with tx_maker() as deleter, tx_maker() as creator:
        deleter_tid = await conn_id(deleter)
        delete_task = asyncio.create_task(delete_directory_tree(
            deleter, directory_id=root.id, project_id=project.id))
        await asyncio.wait_for(started.wait(), timeout=5)
        waiter_tid = await conn_id(creator)
        create_task = asyncio.create_task(create_api(
            ApiCreate(method="GET", path="/late", directory_id=child.id),
            project, user, creator,
        ))
        await wait_lock_wait(
            poll_session, blocker_tid=deleter_tid, waiter_tid=waiter_tid,
        )
        assert not create_task.done()
        gate.set()
        await delete_task
        await deleter.commit()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(create_task, timeout=5)
        assert excinfo.value.key == "errors.directory.notFound"

    assert await _count(session, Api) == 0
    assert await _count(session, Directory) == 0


# ---------------------------------------------------------------------------
# 导入目录：返回的目录本身必须入锁（Round 2 复核 P1）
# ---------------------------------------------------------------------------


async def test_import_locks_resolved_directory_row(
    session, tx_maker, poll_session,
):
    """`_ensure_directory` 解析出的目录行本身被锁（去掉自身锁 → 本用例红）。"""
    _user, project = await _user_project(session, "import-self-lock")
    d = await _directory(session, project.id, "d")

    async with tx_maker() as holder, tx_maker() as importer:
        await holder.execute(
            select(Directory).where(Directory.id == d.id).with_for_update())
        holder_tid = await conn_id(holder)
        waiter_tid = await conn_id(importer)
        task = asyncio.create_task(
            _ensure_directory(importer, project.id, "/d", {}, [0]))
        await wait_lock_wait(
            poll_session, blocker_tid=holder_tid, waiter_tid=waiter_tid,
        )
        assert not task.done()
        await holder.rollback()
        assert await asyncio.wait_for(task, timeout=5) == d.id


async def test_import_blocks_tree_delete_until_api_committed(
    session, tx_maker, poll_session,
):
    """导入解析目录后、提交前，目录树删除必须被阻塞；提交后删除带走 Api。"""
    _user, project = await _user_project(session, "import-delete")
    await _directory(session, project.id, "d")

    async with tx_maker() as importer, tx_maker() as deleter:
        # 1. 只解析目录（持有目录自身锁），**先不插 Api**：此时若目标目录
        #    没被锁，删除会直接跑完 —— 后面再插 Api 就成孤儿（真缺陷形态）。
        did = await _ensure_directory(importer, project.id, "/d", {}, [0])
        importer_tid = await conn_id(importer)
        deleter_tid = await conn_id(deleter)
        delete_task = asyncio.create_task(delete_directory_tree(
            deleter, directory_id=did, project_id=project.id))
        await wait_lock_wait(
            poll_session, blocker_tid=importer_tid, waiter_tid=deleter_tid,
        )
        assert not delete_task.done()
        # 2. 删除被目录锁挡住期间插入 Api 并提交；删除方锁内重采集会带走它。
        importer.add(Api(
            project_id=project.id, directory_id=did,
            method="GET", path="/late", match_type="exact",
        ))
        await importer.flush()
        await importer.commit()
        await asyncio.wait_for(delete_task, timeout=5)
        await deleter.commit()

    # 零孤儿：删除方在锁内重新采集，把提交后的 Api 一起带走。
    assert await _count(session, Api) == 0
    assert await _count(session, Directory) == 0


async def test_import_rejects_directory_deleted_between_read_and_lock(
    monkeypatch, session, tx_maker,
):
    """解析读命中、锁定读前被删：必须报 notFound，不得返回悬空目录 id。

    这是 ``_ensure_directory`` 里 ``locked is None`` 分支的承重用例：只删该
    分支（保留自身锁）时，本用例在删除后仍返回旧 id，调用方 insert 会造出
    零外键孤儿（0b 探针实测：api_rows=1 / directory_rows=0）。
    """
    from app.routers import port as port_module

    _user, project = await _user_project(session, "import-race-delete")
    d = await _directory(session, project.id, "d")

    reached = asyncio.Event()
    gate = asyncio.Event()
    original = port_module.lock_directory_for_write

    async def gated(session_, directory_id, **kwargs):
        reached.set()
        await gate.wait()
        return await original(session_, directory_id, **kwargs)

    monkeypatch.setattr(port_module, "lock_directory_for_write", gated)

    async with tx_maker() as importer, tx_maker() as deleter:
        import_task = asyncio.create_task(
            _ensure_directory(importer, project.id, "/d", {}, [0]))
        await asyncio.wait_for(reached.wait(), timeout=5)
        # 解析读已命中 d；此时删除方提交，随后放行锁定读。
        await delete_directory_tree(
            deleter, directory_id=d.id, project_id=project.id)
        await deleter.commit()
        gate.set()
        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(import_task, timeout=5)
        assert excinfo.value.key == "errors.directory.notFound"
        await importer.rollback()

    assert await _count(session, Api) == 0
    assert await _count(session, Directory) == 0


async def test_import_after_directory_delete_recreates_parent(session):
    """删除先提交：导入重新建同名目录，Api 挂到新行（不写悬空 id）。"""
    _user, project = await _user_project(session, "import-deleted")
    d = await _directory(session, project.id, "d")
    await delete_directory_tree(
        session, directory_id=d.id, project_id=project.id)
    await session.commit()

    did = await _ensure_directory(session, project.id, "/d", {}, [0])
    api = Api(
        project_id=project.id, directory_id=did,
        method="GET", path="/after", match_type="exact",
    )
    session.add(api)
    await session.flush()
    assert await session.get(Directory, did) is not None
    assert api.directory_id == did
