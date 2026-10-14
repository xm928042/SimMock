"""BankVariable 的应用层级联清理（app/services/cascade.py）。

为什么本文件值得存在：0051 之后 `api_id` **不带外键**（2026-10-13 裁决——MySQL
拒绝「STORED 生成列基列 + CASCADE 外键」）。接口删除的清理因此从「FK 兜底 +
应用层」降级为**唯一依赖应用层**：`cascade.py` 少删一趟不会有任何报错，接口没了、
它的 interface 变量行还在，而 `api_key` 生成列里存的正是那个已不存在的 api_id ——
新接口复用同一个 id 时，这些孤儿会出现在**别人**的接口变量列表里
（与 0042 快照表「孤儿浮现在新项目」同一个失效模式，见 cascade.py 里那段注释）。

**为什么必须跑在「没有子表外键」的 MySQL 上**（`mockapi_cascade_nofk` 临时库）：
`cascade.py` 的 docstring 写明它存在的理由是「共享 MySQL 无 REFERENCES 权限、
DDL 不建外键」——那时级联**只剩应用层**。而在默认测试库里 `project_id` 与
`api_examples.api_id` 都带 `ON DELETE CASCADE`，DB 会把删除做掉，应用层写没写
都绿。**实测（变异验证）**：删掉 `cascade_delete_projects` 里那趟按 project_id
的删除、以及 `cascade_delete_apis` 里那趟 ApiExample 删除，在带 FK 的库上测试
**仍全绿** —— 那是假绿，守不住这条「唯一防线」。所以本文件建库后显式
`ALTER TABLE ... DROP FOREIGN KEY`，把 DB 兜底拿掉再断言。

（不用 SQLite 模拟无 FK 形态：应用自身存储的 SQLite 正在移除，本文件测的是
应用自身存储域，不该依赖 SQLite 建表能力。）

本文件不重复 cascade.py docstring 的顺序契约，只断言最终行集。
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  (把全部模型注册进 Base.metadata)
from app.db import Base
from app.main import app
from app.models.api import Api
from app.models.directory import Directory
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.cascade import cascade_delete_apis, cascade_delete_projects

_DB = "mockapi_cascade_nofk"
# 要拿掉的两条 DB 级兜底（(表, 列)）：删项目 → 变量行、删接口 → 响应行。
# api_id 本身已无外键（本次裁决），不在列表里。
_DROP_FKS = (
    ("mockplat_bank_variables", "project_id"),
    ("mockplat_api_examples", "api_id"),
)


def _skip_if_no_mysql() -> None:
    """本机没有可达的 MySQL 就 skip，别让环境缺失长成测试失败。"""
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——级联清理未实跑。"
            "需本地起 MySQL 8（127.0.0.1:13306）后重跑。"
        )


@pytest.fixture(scope="module")
def nofk_async_url():
    """专用 MySQL 临时库：`create_all` 建表 → **DROP 掉两处子表外键**。

    用 `create_all` 而不是 alembic：本文件测的是 cascade.py 的行为，不测迁移；
    且 create_all 建的库与 conftest 默认测试库同形。
    （历史：这里一度**还必须**绕开 alembic —— 0051 曾 DROP 过捕获快照表而
    cascade.py 仍会删它一趟，走 alembic 建库会让 `cascade_delete_projects`
    直接 1146 报错。那张表与它的清理行已在三期 Task 11 / 迁移 0052 同批退役，
    「绕行」这条理由随之消失；但「不测迁移」这条仍成立，故建库方式不变。）
    """
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _recreate_mysql_db
    from tests.test_migrations import _mysql_urls

    asyncio.run(_recreate_mysql_db(_DB))
    async_url, sync_url = _mysql_urls(_DB)
    engine = create_engine(sync_url)
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            for table, column in _DROP_FKS:
                name = conn.execute(text(
                    "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                    "  AND COLUMN_NAME=:c AND REFERENCED_TABLE_NAME IS NOT NULL"),
                    {"t": table, "c": column}).scalar()
                assert name, (
                    f"{table}.{column} 上没有外键可 drop —— 本文件的前提是"
                    f"「建表时确实有这条 DB 兜底，再显式拿掉」，前提不成立时"
                    f"下面的断言就成了没意义的空转")
                conn.execute(text(
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
    finally:
        engine.dispose()
    yield async_url
    asyncio.run(_drop_mysql_db(_DB))


@pytest_asyncio.fixture
async def nofk_session(nofk_async_url):
    """模块级库上的**每测试干净** session（模块库复用，省掉 4 次建库开销）。"""
    engine = create_async_engine(nofk_async_url)
    try:
        # 子表在前，避免撞上仍保留的其它外键
        async with engine.begin() as conn:
            for table in ("mockplat_bank_variables", "mockplat_api_examples",
                          "mockplat_apis", "mockplat_projects", "mockplat_users"):
                await conn.execute(text(f"DELETE FROM `{table}`"))
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as s:
            yield s
    finally:
        await engine.dispose()


async def _user_and_projects(session, codes=("cv1", "cv2")):
    """一个用户 + 若干项目（同一个 owner，免得再铺一层 fixture）。"""
    u = User(username=f"u-{codes[0]}", password_hash="p")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    projects = []
    for code in codes:
        p = Project(code=code, name=code, owner_id=u.id)
        session.add(p)
        await session.commit()
        await session.refresh(p)
        projects.append(p)
    return u, projects


async def _api(session, project_id: int, path: str) -> Api:
    a = Api(project_id=project_id, method="GET", path=path, match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


async def _variable(session, **kw) -> BankVariable:
    kw.setdefault("source", "手动")
    v = BankVariable(**kw)
    session.add(v)
    await session.commit()
    await session.refresh(v)
    return v


async def _api_row_count(session, api_id: int) -> int:
    """Api 行是否还在（走真 SQL 计数，不信 session 身份映射）。

    为什么不用 ``session.get``：测试 session 是 expire_on_commit=False，且
    ``_api()`` 已经把对象放进身份映射，``session.get`` 会**直接返回缓存对象**
    而不查库 —— 接口被删了它照样"在"。计数查询没有这层缓存。
    """
    return (await session.execute(
        select(func.count()).select_from(Api).where(Api.id == api_id)
    )).scalar_one()


async def _all_variables(session) -> list[tuple]:
    """(name, value, scope, api_id)，按 id 排序 —— 行集断言用。"""
    res = await session.execute(
        select(BankVariable.name, BankVariable.value,
               BankVariable.scope, BankVariable.api_id)
        .order_by(BankVariable.id)
    )
    return [(r[0], r[1], r[2], r[3]) for r in res.all()]


# ---------------------------------------------------------------------------
# alembic 建到 head 的库：cascade 不得撞上"表不存在"（DDL 与代码同步进退的守卫）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def alembic_head_urls():
    """alembic 一路升到 **head** 的 MySQL 临时库。

    与上面 `nofk_async_url` 的 `create_all` 库刻意不同：`create_all` 只看模型，
    **跑不出 alembic 独有的 DDL 差异**。2026-10-13 的真实回归正是这样漏掉的 ——
    0051 曾 DROP `mockplat_bank_operation_capture_cache`，而 `cascade.py` /
    `capture_cache.py` 仍在引用它：alembic 建的库上删项目直接 1146，create_all
    建的测试库却全绿（模型还在 metadata 里，表被建回来）。

    ⚠️ **env 切换窗口必须窄到只包住那次 `command.upgrade`**（reviewer 要求写明，
    且这里真踩过）：alembic 的 env.py **无条件**用 `get_settings().db_url` 覆盖
    Config 里的 url，所以要让迁移跑在临时库上，只能临时改写全局 `MOCKAPI_DB_URL`
    并清 `get_settings` 的 lru_cache。而 conftest 的 `session` fixture 在 MySQL 下
    会 `create_async_engine(get_settings().db_url)` —— **在 fixture 调用时读当时的
    settings**。切换窗口一旦拖到模块结束才还原，同模块后面所有用 `session` 的用例
    都会连到这张临时库，实测症状是
    `Duplicate entry 'u-cv1' for key 'mockplat_users.username'`。

    作用域仍是 **module 级**（不是函数级）：函数级会让 `asyncio.run(...)` 与
    pytest-asyncio 的 loop 管理打架（实测 `RuntimeError: There is no current event
    loop in thread 'MainThread'`），而本 fixture 的建库/删库只能在 setup 里同步跑。
    要再拓宽用途，得改成不碰全局环境变量的做法（例如让 env.py 允许 Config 覆盖
    url），否则串味是必然的。
    """
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    from alembic import command

    db = "mockapi_cascade_mighead"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        command.upgrade(_make_alembic_cfg(async_url), "head")
    finally:
        # 立刻还原，别拖到模块结束 —— 见 docstring 里那个实测症状
        _restore_db_url(old_url)
    try:
        yield async_url, sync_url
    finally:
        asyncio.run(_drop_mysql_db(db))


@pytest.mark.asyncio
async def test_cascade_delete_projects_on_alembic_head_db(alembic_head_urls):
    """在 **alembic 建到 head** 的库上删项目：不得因为"某张表不存在"而炸。

    守住的具体断层（历史）：`cascade.py` 曾 `delete(BankOperationCaptureCache)`，
    而那张表的 DROP 一度被裁决移出 0051（与 capture_cache 代码层删除同批，
    三期 Task 11 的 0052）—— DDL 与"碰这张表的代码"错位时，这条会以 1146 变红，
    而 create_all 路径**看不见**那类回归（表在模型里，照样被建出来）。
    该表与其清理行已在 Task 11 / 0052 同批退役，那条断层不复存在。本用例仍然
    保留：判据本身是「在 alembic 建到 head 的库上删项目，不得因为某张表不存在
    而炸」，而迁移链每加一版都是一次新的错位机会。

    顺带断言变量行确实被清掉（本文件的主线不变量）。
    """
    async_url, _ = alembic_head_urls
    engine = create_async_engine(async_url)
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as s:
            u, (p,) = await _user_and_projects(s, codes=("cv1",))
            a = await _api(s, p.id, "/a1")
            await _variable(s, project_id=p.id, name="g", value="gv",
                            scope="global")
            await _variable(s, project_id=p.id, name="i", value="iv",
                            scope="interface", api_id=a.id)
            # 不包 pytest.raises：这里要的就是"**不**炸"。1146 会让本条直接失败，
            # 错误信息里带着表名，指向很清楚。
            await cascade_delete_projects(s, [p.id])
            await s.commit()
            assert await _all_variables(s) == [], (
                "alembic head 库上删项目后变量行还在")
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 删接口：只动该接口的 interface 行
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cascade_delete_apis_removes_only_that_apis_interface_rows(nofk_session):
    """删 api1 必须带走 api1 的 interface 行，且**只**带走它自己的。

    守的不变量：bank_variables 零外键（级联全靠 cascade.py）。漏删 = 接口没了、
    变量行还在，孤儿静默出现在新接口的列表里；删多了 = 顺手把别的接口的变量
    或项目的 global 变量一起清了，同样是静默的数据丢失。

    用例里 a1/a2 各有一行 **同名** 'tok'（不同 api_key 槽位，三元唯一约束允许
    共存）—— 这条顺带把「同名跨接口共存」的事实钉在级联测试里：如果谁把删行
    谓词从 api_id 改成 name，这一行就会以"删掉了 a2 的同名行"的形式变红。
    """
    s = nofk_session
    _, (p,) = await _user_and_projects(s, codes=("cv1",))
    a1 = await _api(s, p.id, "/a1")
    a2 = await _api(s, p.id, "/a2")
    await _variable(s, project_id=p.id, name="tok", value="iface1",
                    scope="interface", api_id=a1.id)
    await _variable(s, project_id=p.id, name="only1", value="v1",
                    scope="interface", api_id=a1.id)
    await _variable(s, project_id=p.id, name="tok", value="iface2",
                    scope="interface", api_id=a2.id)
    await _variable(s, project_id=p.id, name="g", value="gv",
                    scope="global")

    await cascade_delete_apis(s, [a1.id])
    await s.commit()

    assert await _all_variables(s) == [
        ("tok", "iface2", "interface", a2.id),   # 别的接口的同名行还在
        ("g", "gv", "global", None),             # global 行不受接口删除影响
    ], "删接口的清理范围不对（多删/少删，零外键下都不会报错，只会静默脏数据）"


@pytest.mark.asyncio
async def test_cascade_delete_apis_also_removes_that_apis_examples(nofk_session):
    """删接口要连它的响应一起带走（api_examples 同样是零 FK 的应用层级联）。

    这条原先由 cascade_delete_projects 里内联的一段负责，本轮的清理改动把它
    抽成了 cascade_delete_apis —— 抽错了（比如忘了这趟）不会有任何报错，只会
    留下指向已删接口的响应行。
    """
    s = nofk_session
    _, (p,) = await _user_and_projects(s, codes=("cv1",))
    a1 = await _api(s, p.id, "/a1")
    a2 = await _api(s, p.id, "/a2")
    s.add_all([
        ApiExample(api_id=a1.id, name="e1"),
        ApiExample(api_id=a2.id, name="e2"),
    ])
    await s.commit()

    await cascade_delete_apis(s, [a1.id])
    await s.commit()

    left = (await s.execute(
        select(ApiExample.name).order_by(ApiExample.id))).scalars().all()
    assert list(left) == ["e2"], "删接口没带走它的 api_examples"


@pytest.mark.asyncio
async def test_cascade_delete_apis_empty_list_is_noop(nofk_session):
    """空 api_ids 不得误删任何变量。

    意图记录，非变异守卫（与 test_cascade.py 的空列表用例同款）：SQLAlchemy 2.0
    把 IN () 展开为恒假表达式，删掉早退守卫本用例仍绿。留着是把「空入参是
    no-op」写进代码，免得后来者去推 `IN ()` 的方言展开。
    """
    s = nofk_session
    _, (p,) = await _user_and_projects(s, codes=("cv1",))
    a1 = await _api(s, p.id, "/a1")
    await _variable(s, project_id=p.id, name="tok", value="v",
                    scope="interface", api_id=a1.id)

    await cascade_delete_apis(s, [])
    await s.commit()

    assert len(await _all_variables(s)) == 1


# ---------------------------------------------------------------------------
# 删项目：两个 scope 的行都要走
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cascade_delete_projects_removes_both_scopes_only_for_that_project(
    nofk_session,
):
    """删项目必须带走该项目的 global 行 **和** interface 行，不动别的项目。

    两个 scope 都要断：``cascade_delete_apis`` 的谓词是 ``api_id``，只覆盖
    interface 行；global 行（api_id 为 NULL）落在它的谓词之外，靠
    ``cascade_delete_projects`` 里那条按 project_id 的删除兜住。少写那一趟，
    global 变量会整批滞留 —— 而 global 行恰恰是手工建的那批，最容易攒。
    """
    s = nofk_session
    _, (p1, p2) = await _user_and_projects(s)
    a1 = await _api(s, p1.id, "/p1a")
    a2 = await _api(s, p2.id, "/p2a")
    await _variable(s, project_id=p1.id, name="g", value="p1-g",
                    scope="global")
    await _variable(s, project_id=p1.id, name="i", value="p1-i",
                    scope="interface", api_id=a1.id)
    await _variable(s, project_id=p2.id, name="g", value="p2-g",
                    scope="global")
    await _variable(s, project_id=p2.id, name="i", value="p2-i",
                    scope="interface", api_id=a2.id)

    await cascade_delete_projects(s, [p1.id])
    await s.commit()

    assert await _all_variables(s) == [
        ("g", "p2-g", "global", None),
        ("i", "p2-i", "interface", a2.id),
    ], ("删项目后行集不对：项目 1 的 global 行滞留（missing 那一趟 project_id "
        "删除）或项目 2 的行被误删")


# ---------------------------------------------------------------------------
# 接线：删接口的 5 条路由必须真的调 purge（否则函数写好没人调 = 数据正确性缺口）
# ---------------------------------------------------------------------------


def _bearer(username: str) -> dict:
    from app.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_named_vars(session, p, a1, a2):
    """a1 / a2 各一行**同名** interface 变量 + 一行 global。

    同名是刻意的：三元唯一约束允许「两个接口各自同名」（不同 api_key 槽位），
    所以「删 a1 只该带走 a1 那行」这条断言才咬得住 —— 按 name 删的实现会连
    a2 的行一起带走，立刻变红。
    """
    await _variable(session, project_id=p.id, name="tok", value="iface1",
                    scope="interface", api_id=a1.id)
    await _variable(session, project_id=p.id, name="tok", value="iface2",
                    scope="interface", api_id=a2.id)
    await _variable(session, project_id=p.id, name="g", value="gv",
                    scope="global")


def _assert_a1_purged(rows, a2_id):
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("tok", "iface2", "interface", a2_id),
        ("g", "gv", "global", None),
    ], ("删接口没带走它的 interface 变量行（孤儿行的 api_key 槽位会被后续拿到"
        "同一个 id 的新接口继承），或误删了别的接口/global 的行")


@pytest.mark.asyncio
async def test_delete_api_route_purges_interface_variables(session):
    """`DELETE /api/v1/apis/{id}`（routers/apis.py）必须带走该接口的 interface 行。

    为什么走**路由**而不是直调 purge 函数：函数写好了但没人调，就是一个谁都
    不会发现的数据正确性缺口（复审实测过「函数存在、调用方为零」）。这条钉的是
    **接线** —— 把 apis.py 里那行调用删掉，它立刻红。
    """
    u, (p,) = await _user_and_projects(session, codes=("cv1",))
    a1 = await _api(session, p.id, "/a1")
    a2 = await _api(session, p.id, "/a2")
    await _seed_named_vars(session, p, a1, a2)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/apis/{a1.id}", headers=_bearer(u.username))
    assert r.status_code == 204, r.text

    _assert_a1_purged(await _all_variables(session), a2.id)


@pytest.mark.asyncio
async def test_batch_delete_route_purges_interface_variables(session):
    """`POST /projects/{id}/batch-delete`（routers/tree.py）同样要接线。

    这条路由按**批量** api_ids 删，走的是 `.in_(...)` 那条谓词 —— 与单删是两处
    独立代码，各自都可能漏调。
    """
    u, (p,) = await _user_and_projects(session, codes=("cv1",))
    a1 = await _api(session, p.id, "/a1")
    a2 = await _api(session, p.id, "/a2")
    await _seed_named_vars(session, p, a1, a2)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/api/v1/projects/{p.id}/batch-delete",
                         headers=_bearer(u.username),
                         json={"api_ids": [a1.id], "directory_ids": []})
    assert r.status_code == 204, r.text

    _assert_a1_purged(await _all_variables(session), a2.id)


@pytest.mark.asyncio
async def test_delete_directory_route_purges_interface_variables(session):
    """`DELETE /api/v1/directories/{id}`（routers/directories.py）也必须接线。

    为什么这条单独钉：这是第四条删接口的路径，而且它的 api_ids 不是入参给的，
    是**递归收集目录子树下所有 API** 算出来的（`_collect_descendant_ids` +
    `Api.directory_id.in_(ids)`）。接线漏了不会有任何报错 —— 目录连同接口一起
    消失了，可它的 interface 变量行还在，而 api_key 生成列里存的正是那个已不
    存在的 api_id：新接口拿到同一个 id 时，孤儿会出现在**别人**的接口变量列表里
    （与 cascade.py docstring 记的失效模式同一个）。

    复审用隔离变异矩阵实测过这个缺口：把 directories.py 里那行 purge 置空，
    当时的 7 条用例**全绿**。本用例把子目录也算进去（API 挂在根目录下的子目录里），
    顺带覆盖"递归收集出来的 api_ids 真的喂给了 purge"。
    """
    u, (p,) = await _user_and_projects(session, codes=("cv1",))
    root = Directory(project_id=p.id, parent_id=0, name="group")
    session.add(root)
    await session.commit()
    await session.refresh(root)
    child = Directory(project_id=p.id, parent_id=root.id, name="inner")
    session.add(child)
    await session.commit()
    await session.refresh(child)

    a_in = await _api(session, p.id, "/in")      # 挂在**子目录**里（走递归收集）
    a_out = await _api(session, p.id, "/out")    # 子树之外，变量必须留着
    a_in.directory_id = child.id
    await session.commit()
    await _seed_named_vars(session, p, a_in, a_out)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/directories/{root.id}",
                           headers=_bearer(u.username))
    assert r.status_code == 204, r.text

    _assert_a1_purged(await _all_variables(session), a_out.id)
    assert await _api_row_count(session, a_in.id) == 0, "目录子树里的接口该被删掉"
    assert await _api_row_count(session, a_out.id) == 1, "子树之外的接口不该被动"


@pytest.mark.asyncio
async def test_import_overwrite_route_purges_old_api_interface_variables(session):
    """`POST /projects/{id}/import` 的 overwrite 策略（routers/port.py）同样要接线。

    这条的语义与其余几条**不同**，值得单独钉：overwrite 不是"改旧行"，而是
    删掉旧 Api 再 `session.add(api)` 建一个**新 id** 的行。所以 old 的 interface
    变量若不在这里带走就成了孤儿 —— 而且是最隐蔽的一种：接口还在、path 也没变，
    接口列表看上去一切正常，只有变量列表里多出一份归属已不存在 api_id 的行。

    断言口径与其它接线用例一致（同名 tok 只许带走被覆盖那条、global 与别的接口
    的行原样留着）。
    """
    u, (p,) = await _user_and_projects(session, codes=("cv1",))
    a_old = await _api(session, p.id, "/imp")
    a_keep = await _api(session, p.id, "/keep")
    await _seed_named_vars(session, p, a_old, a_keep)

    payload = {
        "schema_version": 1,
        "directories": [],
        "apis": [{"directory_path": "", "method": "GET", "path": "/imp",
                  "name": "新", "examples": []}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/import",
            headers=_bearer(u.username),
            json={"data": payload, "conflict_strategy": "overwrite"},
        )
    assert r.status_code == 200, r.text
    # 前提校验：走的确实是"删旧立新"，不是原地改名（否则本用例测的就不是覆盖语义）
    assert r.json()["apis_overwritten"] == 1, r.text

    _assert_a1_purged(await _all_variables(session), a_keep.id)
    assert await _api_row_count(session, a_old.id) == 0, "覆盖后旧 Api 行不该还在"
