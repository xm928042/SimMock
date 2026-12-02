"""外键覆盖率护栏：每删一个「父」行，全库不许留下指向它的孤儿行。

**为什么需要这个文件**：模型里 38 条 ``ForeignKey(..., ondelete=...)`` 仅用于
ORM 元数据及测试建表；而 ``simmock_schema.sql``（生产部署路径）明写不建外键
（无 REFERENCES 权限的共享库），那些 ``ondelete=`` 在生产库上是**死参数**，模型
也没有 relationship 兜底。于是「删父行时子行怎么办」完全取决于应用层有没有写。
漏写不会报错 —— 只会安静地攒孤儿行，直到某天列表里冒出「未知用户」「不存在的
数据源」「已删项目的历史版本」。

**怎么保证不是假绿**：本文件在专用库里 ``create_all`` 建表后，把 information_schema
里**所有**外键 ``DROP`` 掉（断言 >= 38 条，防止正则/查询退化后空转），把测试库
降级成和生产库一样的「零外键」形态。任何一处清理没写，下面的断言都会红。

**断言方式**：不逐个硬编码「应该剩几行」，而是遍历 ``Base.metadata`` 里每一条外键，
跑一遍反连接计数（``col IS NOT NULL AND NOT EXISTS (parent)``）。新增表/新增外键
自动纳入检查，不需要改这个文件 —— 这是它比"再写一堆行集断言"更耐用的原因。
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, delete, exists, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  (把全部模型注册进 Base.metadata)
from app.db import Base, get_session
from app.main import app
from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_config_user_pref import AIConfigUserPref
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_usage import AIUsage
from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.project_token import ProjectApiToken
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.user import User
from app.services.cascade import cascade_delete_apis, cascade_delete_projects

_DB = "simmock_fk_orphan"

# 每个用例之间清场（模块级库复用）；子表在前，避免 DELETE 顺序无关但更易读。
_TRUNCATE = (
    "simmock_example_versions",
    "simmock_upstream_snapshots",
    "simmock_comments",
    "simmock_ai_actions",
    "simmock_ai_capability_grants",
    "simmock_ai_messages",
    "simmock_ai_conversations",
    "simmock_ai_usage",
    "simmock_ai_config_user_prefs",
    "simmock_ai_config_user_grants",
    "simmock_ai_configs",
    "simmock_datasource_user_grants",
    "simmock_datasource_preset_grants",
    "simmock_data_sources",
    "simmock_datasource_presets",
    "simmock_bank_operations",
    "simmock_bank_variables",
    "simmock_api_examples",
    "simmock_apis",
    "simmock_assets",
    "simmock_directories",
    "simmock_audit_logs",
    "simmock_project_tokens",
    "simmock_project_members",
    "simmock_projects",
    "simmock_users",
)


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——外键覆盖率未实跑。"
        )


@pytest.fixture(scope="module")
def nofk_async_url():
    """专用库：create_all 建表 → DROP 掉**全部**外键（模拟零外键生产库）。"""
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _mysql_urls, _recreate_mysql_db

    asyncio.run(_recreate_mysql_db(_DB))
    async_url, sync_url = _mysql_urls(_DB)
    engine = create_engine(sync_url)
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    "SELECT TABLE_NAME, CONSTRAINT_NAME FROM information_schema."
                    "TABLE_CONSTRAINTS WHERE TABLE_SCHEMA=DATABASE() "
                    "AND CONSTRAINT_TYPE='FOREIGN KEY'"
                )
            ).all()
            assert len(rows) >= 38, (
                f"只查到 {len(rows)} 条外键（期望 >= 38）—— 本文件的前提是"
                f"「建表时外键齐全，再显式全部拿掉」，前提不成立时下面的断言"
                f"就退化成没意义的空转"
            )
            for table, name in rows:
                conn.execute(text(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
    finally:
        engine.dispose()
    yield async_url
    asyncio.run(_drop_mysql_db(_DB))


@pytest_asyncio.fixture
async def session(nofk_async_url):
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
async def client(session):
    async def _override():
        yield session

    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_session, None)


async def assert_no_orphans(session) -> None:
    """全库反连接扫描：任何非空外键值找不到父行即失败。

    遍历的是 ``Base.metadata`` 而不是硬编码清单 —— 将来加表加外键自动覆盖。
    """
    bad: list[str] = []
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            column = fk.parent
            parent = fk.column
            orphan = select(1).select_from(parent.table).where(parent == column)
            stmt = (
                select(func.count())
                .select_from(table)
                .where(column.is_not(None), ~exists(orphan))
            )
            count = (await session.execute(stmt)).scalar_one()
            if count:
                bad.append(
                    f"{table.name}.{column.name} → "
                    f"{parent.table.name}.{parent.name}: {count} 行孤儿"
                )
    assert not bad, "删除父行后留下孤儿引用：\n  " + "\n  ".join(bad)


def _bearer(username: str) -> dict:
    from app.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(username)}"}


# ---------------------------------------------------------------------------
# 铺一个「什么都有一份」的项目：每条外键都至少有一行
# ---------------------------------------------------------------------------


class Universe:
    def __init__(self) -> None:
        self.admin: User | None = None
        self.victim: User | None = None
        self.project: Project | None = None
        self.api: Api | None = None
        self.example: ApiExample | None = None
        self.directory: Directory | None = None
        self.datasource: DataSource | None = None
        self.preset: DataSourcePreset | None = None
        self.operation: BankOperation | None = None
        self.conversation: AIConversation | None = None
        self.global_conversation: AIConversation | None = None
        self.config: AIConfig | None = None


async def _universe(session) -> Universe:
    u = Universe()
    u.admin = User(username="fk-admin", password_hash="p", is_admin=True)
    u.victim = User(username="fk-victim", password_hash="p")
    session.add_all([u.admin, u.victim])
    await session.commit()
    await session.refresh(u.admin)
    await session.refresh(u.victim)

    p = Project(code="fkp", name="fk", owner_id=u.admin.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    u.project = p

    d = Directory(project_id=p.id, name="dir")
    session.add(d)
    await session.commit()
    await session.refresh(d)
    u.directory = d

    a = Api(project_id=p.id, method="GET", path="/fk", match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    u.api = a

    ex = ApiExample(api_id=a.id, name="e1")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    u.example = ex

    session.add(ExampleVersion(example_id=ex.id, version_no=1, snapshot={},
                               created_by=u.victim.id))
    session.add(Comment(project_id=p.id, api_id=a.id, example_id=ex.id,
                        user_id=u.victim.id, body="c"))
    session.add(UpstreamSnapshot(project_id=p.id, api_id=a.id, example_id=ex.id,
                                 status_code=200))
    session.add(BankVariable(project_id=p.id, name="v"))
    session.add(Asset(project_id=p.id, name="x", mime="text/plain", filename="x.txt"))
    session.add(ProjectMember(project_id=p.id, user_id=u.victim.id))
    session.add(AuditLog(project_id=p.id, user_id=u.victim.id, username="fk-victim",
                         action="update", resource_type="api"))
    session.add(ProjectApiToken(project_id=p.id, name="t", token_hash="h" * 32))

    # AI：个人配置（属 victim）+ 系统域配置（个人授权）+ 用量 + 会话 + 消息
    cfg = AIConfig(scope="personal", owner_user_id=u.victim.id, name="cfg",
                   base_url="http://127.0.0.1:1", model="m", api_key_enc="x")
    sys_cfg = AIConfig(scope="system", name="sys",
                       base_url="http://127.0.0.1:1", model="m", api_key_enc="x")
    session.add_all([cfg, sys_cfg])
    await session.commit()
    await session.refresh(cfg)
    await session.refresh(sys_cfg)
    u.config = cfg

    session.add(AIUsage(project_id=p.id, user_id=u.victim.id, ai_config_id=cfg.id,
                        model="m", prompt_tokens=1, completion_tokens=1,
                        total_tokens=2))
    session.add(AIConfigUserGrant(system_config_id=sys_cfg.id,
                                  user_id=u.victim.id, granted_by=u.admin.id))

    # 数据银行：预设 + 项目数据源（引用预设）+ 两条授权 + 操作 + 会话
    preset = DataSourcePreset(name="preset", db_type="mysql", host="h", port=3306,
                              database_name="db", username="u")
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    u.preset = preset

    ds = DataSource(project_id=p.id, preset_id=preset.id, name="ds", db_type="mysql",
                    host="h", port=3306, database_name="db", username="u",
                    password_enc="x")
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    u.datasource = ds

    session.add(DataSourcePresetGrant(preset_id=preset.id, project_id=p.id))
    session.add(DataSourceUserGrant(preset_id=preset.id, project_id=p.id,
                                    user_id=u.victim.id))

    op = BankOperation(project_id=p.id, name="op", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT 1")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    u.operation = op

    conv = AIConversation(project_id=p.id, title="c", op_id=op.id)
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    u.conversation = conv
    session.add(AIMessage(conversation_id=conv.id, role="user", content="hi"))

    # AI 代办：能力授权挂在会话上（project_id 可为 NULL），动作审计行同时挂
    # 用户/会话/项目三条归属。第三轮审计 P2-4：这些行此前不在全集里，删会话 /
    # 删用户漏清理时孤儿扫描空转，测试全绿。
    gconv = AIConversation(project_id=None, user_id=u.victim.id,
                           scope="global", kind="assistant", title="g")
    session.add(gconv)
    await session.commit()
    await session.refresh(gconv)
    u.global_conversation = gconv
    session.add(AIMessage(conversation_id=gconv.id, role="user", content="g"))
    session.add_all([
        # 项目会话 + 项目作用域
        AICapabilityGrant(user_id=u.victim.id, conversation_id=conv.id,
                          project_id=p.id, capability="response_template",
                          action="create"),
        # 全局会话 + 项目作用域（删项目要按 project_id 清）
        AICapabilityGrant(user_id=u.victim.id, conversation_id=gconv.id,
                          project_id=p.id, capability="project", action="create"),
        # 全局会话 + 账户级（只随会话/用户失效）
        AICapabilityGrant(user_id=u.victim.id, conversation_id=gconv.id,
                          project_id=None, capability="project", action="create"),
        AIAction(user_id=u.victim.id, conversation_id=conv.id, project_id=p.id,
                 capability="delete", action_type="applied", status="applied",
                 target_type="api", target_id=a.id),
    ])

    await session.commit()
    return u


# ---------------------------------------------------------------------------
# 场景：每个「父」删一次，全库不许有孤儿
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_project_leaves_no_orphans(session):
    """删项目：16 条指向 projects 的外键全部要有交代（删或置空）。"""
    u = await _universe(session)
    await cascade_delete_projects(session, [u.project.id])
    await session.commit()
    await assert_no_orphans(session)
    # AI 配置已无 project_id：删项目既不能带走系统配置，也不能删个人配置
    assert (await session.execute(
        select(func.count()).select_from(AIConfig)
    )).scalar_one() == 2, "删项目误删了 AI 配置（两级化后它们都不再挂项目）"
    # 预设同理
    assert (await session.execute(
        select(func.count()).select_from(DataSourcePreset)
    )).scalar_one() == 1, "删项目把系统级数据源预设删了"


@pytest.mark.asyncio
async def test_delete_api_leaves_no_orphans(session):
    """删接口：模板 / 模板版本 / 评论 / 变量 / 快照都要跟着走。"""
    u = await _universe(session)
    await cascade_delete_apis(session, [u.api.id])
    await session.commit()
    await assert_no_orphans(session)


@pytest.mark.asyncio
async def test_delete_example_route_leaves_no_orphans(session, client):
    """删模板（路由）：历史版本与评论必须清（example_versions 曾整片漏删）。"""
    u = await _universe(session)
    r = await client.delete(f"/api/v1/examples/{u.example.id}",
                            headers=_bearer("fk-admin"))
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)


@pytest.mark.asyncio
async def test_delete_directory_route_leaves_no_orphans(session, client):
    """删目录（路由）：子树里的模板历史版本必须清（example_versions 曾整片漏删）。"""
    u = await _universe(session)
    # 把接口挂到目录下，让删除路径走「递归收集子树」而不是根目录直删。
    u.api.directory_id = u.directory.id
    await session.commit()
    r = await client.delete(
        f"/api/v1/directories/{u.directory.id}", headers=_bearer("fk-admin"))
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)


@pytest.mark.asyncio
async def test_batch_delete_examples_route_leaves_no_orphans(session, client):
    """批量删模板（路由）：同上，另一条独立路径。"""
    u = await _universe(session)
    r = await client.post(
        f"/api/v1/apis/{u.api.id}/examples/batch-delete",
        json={"ids": [u.example.id]},
        headers=_bearer("fk-admin"),
    )
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)


@pytest.mark.asyncio
async def test_delete_user_route_leaves_no_orphans(session, client):
    """删用户：9 条指向 users 的外键 —— CASCADE 的删行、SET NULL 的置空。"""
    u = await _universe(session)
    # 0089 零外键偏好表：没有外键替我们级联，删号必须显式清。
    sys_id = (await session.execute(
        select(AIConfig.id).where(AIConfig.scope == "system")
    )).scalar_one()
    session.add(AIConfigUserPref(
        user_id=u.victim.id, system_config_id=sys_id, is_enabled=False))
    await session.commit()
    r = await client.delete(f"/api/v1/users/{u.victim.id}",
                            headers=_bearer("fk-admin"))
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)
    assert (await session.execute(
        select(func.count()).select_from(AIConfigUserPref)
    )).scalar_one() == 0, "删用户没清掉系统配置的本人启停偏好（零外键库无级联）"
    # 版本历史要比创建者活得久：created_by 置空，行还在
    assert (await session.execute(
        select(func.count()).select_from(ExampleVersion)
    )).scalar_one() == 1, "删用户把模板版本历史一起删了（应只置空 created_by）"


@pytest.mark.asyncio
async def test_delete_datasource_preset_route_leaves_no_orphans(session, client):
    """删预设（选项 A）：系统行删除、操作解绑；项目自建行与授权行清理干净。"""
    u = await _universe(session)
    r = await client.delete(f"/api/v1/datasource-presets/{u.preset.id}",
                            headers=_bearer("fk-admin"))
    assert r.status_code == 200, r.text
    await assert_no_orphans(session)
    assert (await session.execute(
        select(DataSource).where(DataSource.id == u.datasource.id)
    )).scalar_one_or_none() is None, "选项 A 下系统行应随预设删除"
    await session.refresh(u.operation)
    assert u.operation.datasource_id is None, "引用系统行的操作必须解绑"


@pytest.mark.asyncio
async def test_delete_datasource_route_nulls_operation_ref(session, client):
    """删数据源：操作的 datasource_id 必须置空（SET NULL 语义）。

    2026-11-16 起系统数据源（preset_id 非空）项目侧不可删，这里改用项目自建源。
    """
    u = await _universe(session)
    mine = DataSource(
        project_id=u.project.id, name="mine", db_type="sqlite",
        host="127.0.0.1", port=None, database_name=":memory:", username="-",
        password_enc="x",
    )
    session.add(mine)
    await session.commit()
    await session.refresh(mine)
    op0 = (await session.execute(
        select(BankOperation).where(BankOperation.id == u.operation.id)
    )).scalar_one()
    op0.datasource_id = mine.id
    await session.commit()
    r = await client.delete(
        f"/api/v1/projects/{u.project.id}/datasources/{mine.id}",
        headers=_bearer("fk-admin"),
    )
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)
    op = (await session.execute(
        select(BankOperation).where(BankOperation.id == u.operation.id)
    )).scalar_one_or_none()
    assert op is not None and op.datasource_id is None, (
        "删数据源后操作行的 datasource_id 仍指向已删行（孤儿）"
    )


@pytest.mark.asyncio
async def test_delete_ai_conversation_route_leaves_no_orphans(session, client):
    """删 AI 会话：消息必须跟着删（否则整段对话正文永久残留）。"""
    u = await _universe(session)
    r = await client.delete(
        f"/api/v1/projects/{u.project.id}/ai/conversations/{u.conversation.id}",
        headers=_bearer("fk-admin"),
    )
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)
    assert (await session.execute(
        select(func.count()).select_from(AIMessage)
        .where(AIMessage.conversation_id == u.conversation.id)
    )).scalar_one() == 0, "删会话后消息行还在（孤儿）"


@pytest.mark.asyncio
async def test_delete_global_conversation_route_leaves_no_orphans(session, client):
    """删全局会话（统一入口路径）：消息/能力授权/动作归属一并清。

    项目会话与用户删除已覆盖；这条是第三条独立入口 —— 共用原语后仍要
    逐入口钉住，避免某条入口绕过 helper。
    """
    u = await _universe(session)
    r = await client.delete(
        f"/api/v1/ai/assistant/conversations/{u.global_conversation.id}",
        headers=_bearer("fk-victim"),
    )
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)
    assert (await session.execute(
        select(func.count()).select_from(AIMessage)
    )).scalar_one() == 1, "全局会话的消息没删干净或误删了项目会话的消息"


@pytest.mark.asyncio
async def test_delete_bank_operation_route_leaves_no_orphans(session, client):
    """删操作资产：绑定的会话与消息一起走（这条路径原本就已实现，钉住它别退化）。"""
    u = await _universe(session)
    r = await client.delete(
        f"/api/v1/projects/{u.project.id}/bank-operations/{u.operation.id}",
        headers=_bearer("fk-admin"),
    )
    assert r.status_code == 204, r.text
    await assert_no_orphans(session)


@pytest.mark.asyncio
async def test_delete_ai_provider_route_leaves_no_orphans(session, client):
    """删系统 AI 配置：授权行删掉、用量的 ai_config_id 置空、本人偏好清掉。"""
    u = await _universe(session)
    sys_id = (await session.execute(
        select(AIConfig.id).where(AIConfig.scope == "system")
    )).scalar_one()
    # 让用量也指向系统配置，覆盖 ai_usage.ai_config_id 这条 SET NULL
    await session.execute(
        text("UPDATE simmock_ai_usage SET ai_config_id = :cid"), {"cid": sys_id}
    )
    session.add(AIConfigUserPref(
        user_id=u.victim.id, system_config_id=sys_id, is_enabled=False))
    await session.commit()
    r = await client.delete(f"/api/v1/ai-providers/{sys_id}",
                            headers=_bearer("fk-admin"))
    assert r.status_code == 200, r.text
    await assert_no_orphans(session)
    assert (await session.execute(
        select(func.count()).select_from(AIConfigUserPref)
    )).scalar_one() == 0, "删系统配置没清掉用户侧启停偏好（零外键库无级联）"


@pytest.mark.asyncio
async def test_orphan_scan_itself_detects_a_real_orphan(session):
    """反向验证：手工造一条孤儿，扫描器必须抓到。

    没有这条，扫描器自己写错（比如 exists 写反、条件恒真）时，上面 10 个用例
    会集体假绿。
    """
    u = await _universe(session)
    await session.execute(
        text("UPDATE simmock_comments SET user_id = 999999 WHERE project_id = :pid"),
        {"pid": u.project.id},
    )
    await session.commit()
    with pytest.raises(AssertionError, match="simmock_comments.user_id"):
        await assert_no_orphans(session)


# ---------------------------------------------------------------------------
# create_comment：校验父行时必须**锁住**父行
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_create_comment_waits_for_api_row_lock(session, nofk_async_url):
    """别人正持着 Api 行锁时，create_comment 必须等（=它真的取了锁）。

    这是「校验父行 → 插入评论」之间那个窗口的正面证据：如果 create_comment 只
    做一致性读（不加锁），下面这条 SELECT 根本不会跟别人的 X 锁冲突，插入会
    直接成功。改成普通 SELECT 后本用例必然变红。
    """
    from app.routers.comments import CommentCreate, create_comment

    u = await _universe(session)
    # rollback 会把 ORM 实例标记为过期，之后再读属性会在 async 上下文里触发
    # 同步惰性加载（MissingGreenlet）。先把要用到的 id 取出来。
    api_id = u.api.id
    project_id = u.project.id
    admin_id = u.admin.id

    other = create_async_engine(nofk_async_url)
    try:
        async with async_sessionmaker(other, expire_on_commit=False)() as holder:
            # 对方先拿住这一行的写锁，且不提交
            await holder.execute(
                select(Api.id).where(Api.id == api_id).with_for_update()
            )
            # 让本会话的等锁时间缩到 1 秒，别把用例拖成 50 秒
            await session.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
            try:
                with pytest.raises(OperationalError) as excinfo:
                    await create_comment(
                        CommentCreate(body="并发", api_id=api_id),
                        u.project,
                        u.admin,
                        session,
                    )
                assert "1205" in str(excinfo.value) or "Lock wait timeout" in str(
                    excinfo.value
                ), f"期望等锁超时 1205，实际：{excinfo.value}"
            finally:
                await session.rollback()
            await holder.rollback()

        # 锁放开之后同一调用必须正常成功（证明上面失败是锁、不是别的错）
        project = await session.get(Project, project_id)
        admin = await session.get(User, admin_id)
        created = await create_comment(
            CommentCreate(body="并发", api_id=api_id), project, admin, session
        )
        assert created.id is not None
        await assert_no_orphans(session)
    finally:
        await other.dispose()


@pytest.mark.asyncio
async def test_create_comment_on_vanished_example_is_400(session):
    """模板在两次查询之间被删掉：必须是 400，不能是 500。

    改前最后一步用 ``scalar_one()`` 取 ``ApiExample.api_id``，模板行不在了就抛
    ``NoResultFound`` → 逃逸成 500。
    """
    from app.errors import AppError
    from app.routers.comments import CommentCreate, create_comment

    u = await _universe(session)
    await session.execute(delete(ApiExample).where(ApiExample.id == u.example.id))
    await session.commit()

    with pytest.raises(AppError) as excinfo:
        await create_comment(
            CommentCreate(body="x", example_id=u.example.id), u.project, u.admin, session
        )
    assert "example_id" in str(excinfo.value)


# ---------------------------------------------------------------------------
# record_usage：旁路 session 不能写出悬空引用
# ---------------------------------------------------------------------------
def _patch_usage_session(monkeypatch, nofk_async_url):
    import app.services.ai_usage as ai_usage

    engine = create_async_engine(nofk_async_url)
    monkeypatch.setattr(
        ai_usage, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    return ai_usage, engine


@pytest.mark.asyncio
async def test_record_usage_drops_row_when_project_gone(session, nofk_async_url,
                                                       monkeypatch):
    """生成期间项目被删：这条用量整体丢弃，不留悬空 project_id。"""
    ai_usage, engine = _patch_usage_session(monkeypatch, nofk_async_url)
    try:
        u = await _universe(session)
        await session.execute(delete(AIUsage))
        await session.execute(delete(Project).where(Project.id == u.project.id))
        await session.commit()

        row = await ai_usage.record_usage(
            session,
            project_id=u.project.id,
            user_id=u.victim.id,
            model="m",
            usage={"total_tokens": 5},
        )
        assert row is None
        left = (await session.execute(
            select(func.count()).select_from(AIUsage)
        )).scalar_one()
        assert left == 0, "项目已不存在，不该写进任何用量行"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_record_usage_nulls_missing_user_and_config(session, nofk_async_url,
                                                          monkeypatch):
    """用户/配置被删：按 ON DELETE SET NULL 语义置空，token 与成本照常保留。"""
    ai_usage, engine = _patch_usage_session(monkeypatch, nofk_async_url)
    try:
        from app.routers.users import _purge_user_references

        u = await _universe(session)
        victim_id = u.victim.id
        admin_id = u.admin.id
        config_id = u.config.id
        await session.execute(delete(AIUsage))
        await session.execute(delete(AIConfig).where(AIConfig.id == config_id))
        # 走真实删用户路径（而不是裸 delete(User)），否则会自己造出一堆与本用例
        # 无关的孤儿，让最后那条 assert_no_orphans 变成噪音。
        await _purge_user_references(session, victim_id, transfer_owner_to=admin_id)
        await session.execute(delete(User).where(User.id == victim_id))
        await session.commit()

        row = await ai_usage.record_usage(
            session,
            project_id=u.project.id,
            user_id=u.victim.id,
            model="m",
            usage={"prompt_tokens": 3, "completion_tokens": 4},
            cfg=u.config,
        )
        assert row is not None, "token 数是真数据，不该整条丢掉"
        assert row.user_id is None
        assert row.ai_config_id is None
        assert row.total_tokens == 7
        await assert_no_orphans(session)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_record_usage_keeps_refs_when_parents_alive(session, nofk_async_url,
                                                          monkeypatch):
    """正常路径不能被上面的保护误伤。"""
    ai_usage, engine = _patch_usage_session(monkeypatch, nofk_async_url)
    try:
        u = await _universe(session)
        await session.execute(delete(AIUsage))
        await session.commit()

        row = await ai_usage.record_usage(
            session,
            project_id=u.project.id,
            user_id=u.victim.id,
            model="m",
            usage={"total_tokens": 9},
            cfg=u.config,
        )
        assert row is not None
        assert row.user_id == u.victim.id
        assert row.ai_config_id == u.config.id
        assert row.total_tokens == 9
        await assert_no_orphans(session)
    finally:
        await engine.dispose()
