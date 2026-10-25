"""评论（comments）与 AI 用量（ai_usage）的应用层级联清理。

为什么本文件值得存在：`models/comment.py` 给 project_id / api_id / example_id 声明了
`ON DELETE CASCADE`，给 user_id 声明了 `ON DELETE SET NULL`；`models/ai_usage.py`
同样是 project CASCADE + user SET NULL + ai_config SET NULL。但 `mockapi_schema.sql`
建的生产库**零外键**（无 REFERENCES 权限的共享库场景，见该脚本第 4-5 行），这些
`ondelete=` 在生产库上是**死参数**，模型也没有 relationship 兜底。删项目 / 删接口 /
删模板 / 删用户 / 删 AI 配置时若只靠 DB，就留下一片孤儿行。

孤儿行不是"只是垃圾数据"：`routers/comments.py` 删评论时要 `select(Project)` 取
owner_id 做权限判定，项目已删 → `scalar_one()` 抛 `NoResultFound` → **500 逃逸**
（errors.py 只有 RequestValidationError 与 AppError 两个 handler）。这条已单独用
`test_delete_orphan_comment_*` 钉住。

**为什么必须跑在「无外键」的 MySQL 上**（`mockapi_comment_nofk` 临时库）：
默认测试库（conftest 的 mockapi_test）由 `create_all` 建，7 条外键齐全，DB 会把
删除做掉 —— 应用层写没写都绿。这正是 `tests/test_bank_variable_cascade.py` 里
记过的假绿模式，本文件照同一套办法显式 `ALTER TABLE ... DROP FOREIGN KEY` 把兜底
拿掉，再断言行集。变异验证见文件末尾注释。
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  (把全部模型注册进 Base.metadata)
from app.db import Base, get_session
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_usage import AIUsage
from app.models.api import Api
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.cascade import cascade_delete_apis, cascade_delete_projects

_DB = "mockapi_comment_nofk"
# 要拿掉的 7 条 DB 级兜底：(表, 列)。与 models 里的 ondelete= 一一对应。
_DROP_FKS = (
    ("mockplat_comments", "project_id"),
    ("mockplat_comments", "api_id"),
    ("mockplat_comments", "example_id"),
    ("mockplat_comments", "user_id"),
    ("mockplat_ai_usage", "project_id"),
    ("mockplat_ai_usage", "user_id"),
    ("mockplat_ai_usage", "ai_config_id"),
)
# 每个测试之间清场（模块级库复用，省掉 8 次建库开销）；子表在前。
_TRUNCATE = (
    "mockplat_comments",
    "mockplat_ai_usage",
    "mockplat_ai_configs",
    "mockplat_api_examples",
    "mockplat_apis",
    "mockplat_directories",
    "mockplat_projects",
    "mockplat_users",
)


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——评论级联清理未实跑。"
        )


@pytest.fixture(scope="module")
def nofk_async_url():
    """专用 MySQL 临时库：`create_all` 建表 → DROP 掉 7 条子表外键。"""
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
                name = conn.execute(
                    text(
                        "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
                        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                        "  AND COLUMN_NAME=:c AND REFERENCED_TABLE_NAME IS NOT NULL"
                    ),
                    {"t": table, "c": column},
                ).scalar()
                assert name, (
                    f"{table}.{column} 上没有外键可 drop —— 本文件的前提是"
                    f"「建表时确实有这条 DB 兜底，再显式拿掉」，前提不成立时"
                    f"下面的断言就成了没意义的空转"
                )
                conn.execute(text(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
    finally:
        engine.dispose()
    yield async_url
    asyncio.run(_drop_mysql_db(_DB))


@pytest_asyncio.fixture
async def nofk_session(nofk_async_url):
    engine = create_async_engine(nofk_async_url)
    try:
        async with engine.begin() as conn:
            for table in _TRUNCATE:
                await conn.execute(text(f"DELETE FROM `{table}`"))
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as s:
            yield s
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def client(nofk_session):
    """把 app 的 get_session 依赖换成本测试 session（含 get_current_user 的查库）。

    不这样做，路由会连到 conftest 的 mockapi_test（外键齐全），断言又变成假绿。
    """

    async def _override():
        yield nofk_session

    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_session, None)


# ---------------------------------------------------------------------------
# 铺数据的小工具
# ---------------------------------------------------------------------------


async def _user(session, name: str, *, admin: bool = False) -> User:
    u = User(username=name, password_hash="p", is_admin=admin)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def _project(session, owner: User, code: str) -> Project:
    p = Project(code=code, name=code, owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _api(session, project: Project, path: str) -> Api:
    a = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


async def _example(session, api: Api, name: str = "e1") -> ApiExample:
    e = ApiExample(api_id=api.id, name=name)
    session.add(e)
    await session.commit()
    await session.refresh(e)
    return e


async def _comment(session, project_id: int, *, api_id=None, example_id=None,
                   user_id=None, body="c") -> Comment:
    c = Comment(
        project_id=project_id, api_id=api_id, example_id=example_id,
        user_id=user_id, body=body,
    )
    session.add(c)
    await session.commit()
    await session.refresh(c)
    return c


async def _usage(session, project_id: int, *, user_id=None, ai_config_id=None) -> AIUsage:
    u = AIUsage(
        project_id=project_id, user_id=user_id, ai_config_id=ai_config_id,
        model="m", prompt_tokens=1, completion_tokens=1, total_tokens=2,
    )
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def _binding(session, project: Project, name: str = "b1") -> AIConfig:
    cfg = AIConfig(
        scope="project", project_id=project.id, name=name,
        base_url="http://127.0.0.1:1", model="m", api_key_enc="x",
    )
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return cfg


async def _ids(session, model) -> set[int]:
    return set((await session.execute(select(model.id))).scalars().all())


def _bearer(username: str) -> dict:
    from app.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(username)}"}


# ---------------------------------------------------------------------------
# 服务层：cascade.py 真跑删除（无外键库）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cascade_delete_projects_purges_comments_and_ai_usage(nofk_session):
    """删项目带走它名下**三种挂法**的评论（项目级 / 接口级 / 模板级）与 AI 用量。

    只删本项目的：p2 的评论与用量必须原样留着（谓词写成"删全部"就红）。
    """
    s = nofk_session
    u = await _user(s, "u-c1")
    p1 = await _project(s, u, "cp1")
    p2 = await _project(s, u, "cp2")
    a1 = await _api(s, p1, "/a1")
    e1 = await _example(s, a1)
    a2 = await _api(s, p2, "/a2")

    c_proj = await _comment(s, p1.id, user_id=u.id)              # 项目级
    c_api = await _comment(s, p1.id, api_id=a1.id, user_id=u.id)  # 接口级
    c_ex = await _comment(s, p1.id, api_id=a1.id, example_id=e1.id)  # 模板级
    c_keep = await _comment(s, p2.id, api_id=a2.id, user_id=u.id)
    use1 = await _usage(s, p1.id, user_id=u.id)
    use2 = await _usage(s, p2.id, user_id=u.id)

    await cascade_delete_projects(s, [p1.id])
    await s.commit()

    assert await _ids(s, Comment) == {c_keep.id}, (
        f"删项目后评论行集应为只剩 p2 那条 {c_keep.id}，实际 {await _ids(s, Comment)}；"
        f"（p1 的三条：项目级 {c_proj.id} / 接口级 {c_api.id} / 模板级 {c_ex.id}）"
    )
    assert await _ids(s, AIUsage) == {use2.id}, (
        f"删项目后 AI 用量应只剩 p2 那条 {use2.id}，实际 {await _ids(s, AIUsage)}"
        f"（p1 的 {use1.id} 应被带走）"
    )
    assert p1.id not in await _ids(s, Project)


@pytest.mark.asyncio
async def test_cascade_delete_apis_purges_comments_before_examples(nofk_session):
    """删接口要带走「接口级评论」+「它模板上的评论」，且不能误删别的接口。

    这里钉的是**顺序**：`purge_comments_for_apis` 必须在 `delete(ApiExample)` 之前
    跑 —— 挂在模板上的评论靠 `example_id in (select ... api_id in ...)` 反查，模板
    行没了就查不到。把 cascade.py 里那行调用挪到 delete(ApiExample) 之后，
    c_ex 会残留，本用例立刻红。
    """
    s = nofk_session
    u = await _user(s, "u-c2")
    p = await _project(s, u, "cp3")
    a1 = await _api(s, p, "/a1")
    a2 = await _api(s, p, "/a2")
    e1 = await _example(s, a1)

    c_api = await _comment(s, p.id, api_id=a1.id)
    # 刻意只填 example_id（api_id 留空）：这是合法的第三种挂法（comments.py
    # 只要求两者至少一个），也正是"顺序错了就漏"的形态 —— 若这条同时带
    # api_id，按 api_id 的那趟删除会顺手带走它，把顺序 bug 掩盖掉（实测过）。
    c_ex = await _comment(s, p.id, example_id=e1.id)
    c_keep = await _comment(s, p.id, api_id=a2.id)

    await cascade_delete_apis(s, [a1.id])
    await s.commit()

    assert await _ids(s, Comment) == {c_keep.id}, (
        f"删接口后评论应只剩 a2 那条 {c_keep.id}，实际 {await _ids(s, Comment)}"
        f"（a1 的接口级 {c_api.id} 与模板级 {c_ex.id} 都该被带走；"
        f"若 c_ex 残留，说明清评论被放到了 delete(ApiExample) 之后）"
    )
    assert await _ids(s, ApiExample) == set()


@pytest.mark.asyncio
async def test_cascade_delete_apis_empty_list_is_noop(nofk_session):
    """空列表是 no-op：级联函数都被批量调用，`in_([])` 写错会删全表。"""
    s = nofk_session
    u = await _user(s, "u-c3")
    p = await _project(s, u, "cp4")
    c = await _comment(s, p.id, user_id=u.id)
    await cascade_delete_apis(s, [])
    await s.commit()
    assert await _ids(s, Comment) == {c.id}


# ---------------------------------------------------------------------------
# 路由层：钉「接线」——函数写了但没人调，是永远不会被发现的数据缺口
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_api_route_purges_comments(nofk_session, client):
    """`DELETE /api/v1/apis/{id}`（routers/apis.py）。"""
    s = nofk_session
    u = await _user(s, "u-r1")
    p = await _project(s, u, "cr1")
    a1 = await _api(s, p, "/a1")
    a2 = await _api(s, p, "/a2")
    await _comment(s, p.id, api_id=a1.id)
    keep = await _comment(s, p.id, api_id=a2.id)

    r = await client.delete(f"/api/v1/apis/{a1.id}", headers=_bearer(u.username))
    assert r.status_code == 204, r.text
    assert await _ids(s, Comment) == {keep.id}


@pytest.mark.asyncio
async def test_batch_delete_route_purges_comments(nofk_session, client):
    """`POST /projects/{id}/batch-delete`（routers/tree.py 第一处，按 api_ids 批量）。"""
    s = nofk_session
    u = await _user(s, "u-r2")
    p = await _project(s, u, "cr2")
    a1 = await _api(s, p, "/a1")
    a2 = await _api(s, p, "/a2")
    e1 = await _example(s, a1)
    await _comment(s, p.id, api_id=a1.id)
    # 只挂模板的那条（api_id 为空）同样要在删模板前被清掉
    await _comment(s, p.id, example_id=e1.id)
    keep = await _comment(s, p.id, api_id=a2.id)

    r = await client.post(
        f"/api/v1/projects/{p.id}/batch-delete",
        headers=_bearer(u.username),
        json={"api_ids": [a1.id], "directory_ids": []},
    )
    assert r.status_code == 204, r.text
    assert await _ids(s, Comment) == {keep.id}


@pytest.mark.asyncio
async def test_delete_directory_route_purges_child_api_comments(nofk_session, client):
    """`POST /projects/{id}/batch-delete` 带 directory_ids（tree.py 第二处）。

    这条走的是 `child_api_ids` 那条独立代码路径（按目录递归收集接口），
    与上面按 api_ids 的谓词是两处独立接线。
    """
    s = nofk_session
    u = await _user(s, "u-r3")
    p = await _project(s, u, "cr3")
    d = Directory(project_id=p.id, name="d1", parent_id=None)
    s.add(d)
    await s.commit()
    await s.refresh(d)
    a1 = await _api(s, p, "/a1")
    a1.directory_id = d.id
    await s.commit()
    await _comment(s, p.id, api_id=a1.id)

    r = await client.post(
        f"/api/v1/projects/{p.id}/batch-delete",
        headers=_bearer(u.username),
        json={"api_ids": [], "directory_ids": [d.id]},
    )
    assert r.status_code == 204, r.text
    assert await _ids(s, Comment) == set(), "删目录带走的接口，其评论也该被带走"


@pytest.mark.asyncio
async def test_delete_example_route_purges_comments(nofk_session, client):
    """`DELETE /api/v1/examples/{id}`（routers/examples.py 单个模板删除）。"""
    s = nofk_session
    u = await _user(s, "u-r4")
    p = await _project(s, u, "cr4")
    a1 = await _api(s, p, "/a1")
    e1 = await _example(s, a1, "e1")
    e2 = await _example(s, a1, "e2")
    await _comment(s, p.id, api_id=a1.id, example_id=e1.id)
    keep = await _comment(s, p.id, api_id=a1.id, example_id=e2.id)

    r = await client.delete(f"/api/v1/examples/{e1.id}", headers=_bearer(u.username))
    assert r.status_code == 204, r.text
    assert await _ids(s, Comment) == {keep.id}, (
        "删模板只该带走挂在该模板上的评论（e2 上的那条必须留着）"
    )


@pytest.mark.asyncio
async def test_delete_project_route_purges_comments(nofk_session, client):
    """`DELETE /api/v1/projects/{id}`（routers/projects.py → cascade_delete_projects）。"""
    s = nofk_session
    u = await _user(s, "u-r5")
    p = await _project(s, u, "cr5")
    other = await _project(s, u, "cr6")
    a1 = await _api(s, p, "/a1")
    await _comment(s, p.id, api_id=a1.id)
    keep = await _comment(s, other.id, user_id=u.id)

    r = await client.delete(f"/api/v1/projects/{p.id}", headers=_bearer(u.username))
    assert r.status_code == 204, r.text
    assert await _ids(s, Comment) == {keep.id}


@pytest.mark.asyncio
async def test_delete_user_route_nulls_comment_and_usage_author(nofk_session, client):
    """`DELETE /api/v1/users/{id}`：评论 / 用量行的 user_id 置空（模型 SET NULL）。

    不置空的话，列表里这些行会指向一个不存在的 user_id（渲染成"未知用户"），
    而且 users 表一旦复用该 id，历史评论会挂到新人头上。
    """
    s = nofk_session
    admin = await _user(s, "u-admin", admin=True)
    victim = await _user(s, "u-victim")
    p = await _project(s, victim, "cr7")
    c = await _comment(s, p.id, user_id=victim.id)
    use = await _usage(s, p.id, user_id=victim.id)

    r = await client.delete(f"/api/v1/users/{victim.id}", headers=_bearer(admin.username))
    assert r.status_code == 204, r.text

    await s.refresh(c)
    await s.refresh(use)
    assert c.user_id is None, "删用户后评论的 user_id 必须置空（生产库零外键，DB 不兜底）"
    assert use.user_id is None, "删用户后 AI 用量的 user_id 必须置空"
    assert victim.id not in await _ids(s, User)


@pytest.mark.asyncio
async def test_delete_ai_binding_route_nulls_usage_config(nofk_session, client):
    """`DELETE /projects/{id}/ai-bindings/{bid}`：用量的 ai_config_id 置空。"""
    s = nofk_session
    u = await _user(s, "u-r6")
    p = await _project(s, u, "cr8")
    cfg = await _binding(s, p)
    use = await _usage(s, p.id, user_id=u.id, ai_config_id=cfg.id)

    r = await client.delete(
        f"/api/v1/projects/{p.id}/ai-bindings/{cfg.id}", headers=_bearer(u.username)
    )
    assert r.status_code == 204, r.text

    await s.refresh(use)
    assert use.ai_config_id is None, "删 AI 配置后用量的 ai_config_id 必须置空"
    assert cfg.id not in await _ids(s, AIConfig)


@pytest.mark.asyncio
async def test_delete_system_provider_route_nulls_usage_config(nofk_session, client):
    """`DELETE /ai-providers/{id}`（系统级配置）：用量的 ai_config_id 也要置空。

    系统级配置与项目级 binding 是**两条独立入口**（`ai_providers.py` 与
    `ai_assist.py`）。解析顺序会回落到 scope=system 的配置，所以用量行确实
    可能指向系统配置；漏掉这条入口，生产库（零外键）就留下悬空的 ai_config_id。
    """
    s = nofk_session
    admin = await _user(s, "u-sys", admin=True)
    p = await _project(s, admin, "cr9")
    cfg = AIConfig(
        scope="system", project_id=None, name="sys1",
        base_url="http://127.0.0.1:1", model="m", api_key_enc="x",
    )
    s.add(cfg)
    await s.commit()
    await s.refresh(cfg)
    use = await _usage(s, p.id, user_id=admin.id, ai_config_id=cfg.id)

    r = await client.delete(f"/api/v1/ai-providers/{cfg.id}", headers=_bearer(admin.username))
    assert r.status_code == 200, r.text

    await s.refresh(use)
    assert use.ai_config_id is None, "删系统 provider 后用量的 ai_config_id 必须置空"
    assert cfg.id not in await _ids(s, AIConfig)


# ---------------------------------------------------------------------------
# 孤儿评论：不许 500 逃逸
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_orphan_comment_admin_gets_204_not_500(nofk_session, client):
    """项目已被删（历史遗漏 / 直连库删）的孤儿评论：管理员能删，且不是 500。

    改前 `select(Project).scalar_one()` 对孤儿行抛 NoResultFound —— 这是**未捕获
    异常**，FastAPI 兜底 500，运维只看到"服务器错误"，删不掉也查不出。
    """
    s = nofk_session
    admin = await _user(s, "u-admin2", admin=True)
    orphan = await _comment(s, 999_999, user_id=admin.id, body="orphan")

    r = await client.delete(f"/api/v1/comments/{orphan.id}", headers=_bearer(admin.username))
    assert r.status_code == 204, (
        f"管理员删孤儿评论应 204，实际 {r.status_code}: {r.text}"
    )
    assert orphan.id not in await _ids(s, Comment)


@pytest.mark.asyncio
async def test_delete_orphan_comment_member_gets_404_not_500(nofk_session, client):
    """普通用户删孤儿评论：404（与"非成员与不存在统一 404"同口径，防按 id 枚举）。"""
    s = nofk_session
    u = await _user(s, "u-r7")
    orphan = await _comment(s, 999_998, user_id=u.id, body="orphan2")

    r = await client.delete(f"/api/v1/comments/{orphan.id}", headers=_bearer(u.username))
    assert r.status_code == 404, (
        f"普通用户删孤儿评论应 404（不得 500，也不得放行），实际 {r.status_code}: {r.text}"
    )
    assert orphan.id in await _ids(s, Comment), "404 分支不得真删"


# ---------------------------------------------------------------------------
# 变异验证（人工执行，记录在此供复审）
# ---------------------------------------------------------------------------
# M1 删掉 cascade_delete_projects 里 comments/ai_usage 那两趟 → 用例 1 红
# M2 删掉 cascade_delete_apis 里 purge_comments_for_apis 调用 → 用例 2 红
# M3 把 purge_comments_for_apis 挪到 delete(ApiExample) 之后 → 用例 2 的 c_ex 残留 → 红
# M4 删掉 apis.py / tree.py / examples.py / projects.py / users.py / ai_assist.py
#    任一处接线 → 对应路由用例红
# M5 comments.py 改回 scalar_one() → 孤儿评论两条用例变 500 → 红
