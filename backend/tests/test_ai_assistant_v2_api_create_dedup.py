"""V2 api.create 的确定性去重闸门（真实 LLM E2E，项目 82 实测）。

模型只看到预算裁剪后的项目清单时，会按可见的编号继续生成，
撞上未看见的既有 method+path（POST /random/010，id 533）。执行器必须
在落库前做服务端判定：同一 project 下 method+path 相同 → `api_exists`
并带 existing id；不同 method 或不同项目照旧允许。

既有行为说明：产品路由（POST /projects/{id}/apis）仍允许同 method+path
（历史数据本身就有这类行）；本闸只约束 AI 执行路径。
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings

from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.tools import ApiCreateInput, build_registry
from app.services.ai_assistant.v2.workflow import WorkflowError


async def _user(session, tag: str) -> User:
    user = User(username=f"dedup-{tag}-{uuid.uuid4().hex[:6]}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User, tag: str) -> Project:
    project = Project(code=f"dedup-{tag}-{uuid.uuid4().hex[:6]}", name=tag,
                      owner_id=owner.id)
    session.add(project)
    await session.flush()
    return project


async def _api(session, project: Project, method: str, path: str) -> Api:
    row = Api(project_id=project.id, directory_id=0, method=method, path=path,
              match_type="exact", name=path)
    session.add(row)
    await session.flush()
    return row


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


async def _count(session) -> int:
    return (await session.execute(select(func.count()).select_from(Api))).scalar_one()


async def test_duplicate_method_path_rejected_with_existing_id(session):
    user = await _user(session, "dup")
    project = await _project(session, user, "dup")
    existing = await _api(session, project, "POST", "/random/010")
    before = await _count(session)

    with pytest.raises(WorkflowError) as excinfo:
        await _definition(build_registry(session, user), "api.create").executor(
            ApiCreateInput(project_id=project.id, method="POST",
                           path="/random/010", name="随机接口 10"),
        )
    assert excinfo.value.code == "api_exists"
    detail = excinfo.value.detail or {}
    assert detail.get("existing_api_id") == existing.id
    assert "POST /random/010" in str(detail.get("message"))
    assert str(existing.id) in str(detail.get("message"))
    assert detail.get("message_en")
    assert await _count(session) == before, "重复请求不得落库"


async def test_same_path_different_method_is_allowed(session):
    user = await _user(session, "method")
    project = await _project(session, user, "method")
    await _api(session, project, "POST", "/orders")
    before = await _count(session)

    out = await _definition(build_registry(session, user), "api.create").executor(
        ApiCreateInput(project_id=project.id, method="GET", path="/orders"),
    )
    assert out["method"] == "GET" and out["path"] == "/orders"
    assert await _count(session) == before + 1


async def test_same_method_path_in_other_project_is_allowed(session):
    user = await _user(session, "cross")
    project_a = await _project(session, user, "a")
    project_b = await _project(session, user, "b")
    await _api(session, project_a, "GET", "/shared")
    before = await _count(session)

    out = await _definition(build_registry(session, user), "api.create").executor(
        ApiCreateInput(project_id=project_b.id, method="GET", path="/shared"),
    )
    assert out["project_id"] == project_b.id
    assert await _count(session) == before + 1


async def test_method_case_insensitive_before_duplicate_check(session):
    """输入 method 先归一化为大写再比对（POST 与 post 是同一接口）。"""
    user = await _user(session, "case")
    project = await _project(session, user, "case")
    await _api(session, project, "POST", "/case")
    before = await _count(session)

    with pytest.raises(WorkflowError) as excinfo:
        await _definition(build_registry(session, user), "api.create").executor(
            ApiCreateInput(project_id=project.id, method="post", path="/case"),
        )
    assert excinfo.value.code == "api_exists"
    assert await _count(session) == before


# ---------------------------------------------------------------------------
# H5：并发竞窗——项目行锁把 check-then-insert 串行化
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def tx_maker():
    """非 AUTOCOMMIT 会话工厂：每个 session 持有真实事务与行锁。"""
    engine = create_async_engine(get_settings().db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_concurrent_same_method_path_only_one_wins(session, tx_maker):
    """双连接并发：恰一条成功、另一条 api_exists、库里只有一行、无 1213。"""
    user = await _user(session, "race")
    project = await _project(session, user, "race")
    payload = dict(project_id=project.id, method="GET", path="/race")

    async def attempt(sess):
        registry = build_registry(sess, user)
        try:
            out = await registry.get("api.create").executor(
                ApiCreateInput(**payload))
            await sess.commit()
            return ("ok", out)
        except WorkflowError as exc:
            await sess.rollback()
            return ("workflow_error", exc.code)
        except OperationalError as exc:  # 1213 / 锁超时都不允许出现
            await sess.rollback()
            return ("operational_error", str(exc.orig))
        except Exception as exc:  # noqa: BLE001 - 归类给断言
            await sess.rollback()
            return ("other_error", type(exc).__name__)

    async with tx_maker() as s1, tx_maker() as s2:
        results = await asyncio.wait_for(
            asyncio.gather(attempt(s1), attempt(s2)), timeout=15)

    outcomes = [r[0] for r in results]
    assert outcomes.count("ok") == 1, results
    assert outcomes.count("workflow_error") == 1, results
    error = next(r for r in results if r[0] == "workflow_error")
    assert error[1] == "api_exists"
    assert "operational_error" not in outcomes, results
    assert await _count(session) == 1, "并发下只能落一行"
