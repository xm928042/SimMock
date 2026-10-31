"""零外键部署下的级联删除契约（**MySQL-only**）。

生产库用 ``mockapi_schema.sql`` 建库时**没有任何外键**（共享库账号无
REFERENCES 权限）。模型的 ``ON DELETE CASCADE/SET NULL`` 在那条路径上是
死参数，应用层必须显式删/置空。本文件在真库上把相关外键 DROP 掉再跑
``cascade_delete_projects``，钉住三件事（第二轮审计 P0-1/P1-2）：

1. ``AICapabilityGrant`` 必须被显式删除（按 project_id 与按会话 id 两条）；
2. ``AIAction`` 的归属键必须显式置空 —— 审计行要比被审计对象活得久；
3. ``AIUsage`` 按 project_id 显式删除（已有行为，防回归）。

本机无 MySQL 时 skip（不是 pass）。
"""
from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ACTIONS = "mockplat_ai_actions"
GRANTS = "mockplat_ai_capability_grants"
USAGE = "mockplat_ai_usage"


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——零外键级联未实跑")


def _drop_fks(conn, table: str, columns: set[str]) -> None:
    rows = conn.execute(text(
        "SELECT CONSTRAINT_NAME, COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "AND REFERENCED_TABLE_NAME IS NOT NULL"), {"t": table}).fetchall()
    dropped = []
    for name, col in rows:
        if col in columns:
            conn.execute(text(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
            dropped.append(col)
    assert set(dropped) == columns, (table, dropped, columns)


def test_zero_fk_cascade_deletes_grants_and_keeps_action_rows():
    _skip_if_no_mysql()
    from tests._mysql_probe import _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_cascade_nofk"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0071")
        engine = sa.create_engine(sync_url)
        with engine.begin() as conn:
            _drop_fks(conn, ACTIONS, {"conversation_id", "project_id"})
            _drop_fks(conn, GRANTS, {"conversation_id", "project_id"})
            _drop_fks(conn, USAGE, {"project_id"})
        engine.dispose()

        async def _run() -> dict:
            from app.models.ai_action import AIAction
            from app.models.ai_capability_grant import AICapabilityGrant
            from app.models.ai_conversation import AIConversation
            from app.models.ai_usage import AIUsage
            from app.models.project import Project
            from app.models.user import User
            from app.services.cascade import cascade_delete_projects

            eng = create_async_engine(async_url)
            Session = async_sessionmaker(eng, expire_on_commit=False)
            async with Session() as session:
                user = User(username="zfk", password_hash="x")
                session.add(user)
                await session.flush()
                proj = Project(code="zfk", name="zfk", owner_id=user.id)
                session.add(proj)
                await session.flush()
                conv = AIConversation(
                    project_id=proj.id, user_id=user.id, scope="global",
                    kind="assistant", title="t")
                global_conv = AIConversation(
                    project_id=None, user_id=user.id, scope="global",
                    kind="assistant", title="g")
                session.add_all([conv, global_conv])
                await session.flush()
                # 项目内会话 + 项目作用域；全局会话 + 项目作用域；
                # 项目内会话 + 全局作用域（三种都要被清掉）
                g1 = AICapabilityGrant(
                    user_id=user.id, conversation_id=conv.id,
                    project_id=proj.id, capability="sql", action="create")
                g2 = AICapabilityGrant(
                    user_id=user.id, conversation_id=global_conv.id,
                    project_id=proj.id, capability="sql", action="create")
                g3 = AICapabilityGrant(
                    user_id=user.id, conversation_id=conv.id,
                    project_id=None, capability="project", action="create")
                action = AIAction(
                    user_id=user.id, conversation_id=conv.id,
                    project_id=proj.id, capability="delete",
                    action_type="applied", status="applied",
                    target_type="project", target_id=proj.id,
                    payload_digest="ab")
                usage = AIUsage(project_id=proj.id, user_id=user.id,
                                model="m", total_tokens=1)
                session.add_all([g1, g2, g3, action, usage])
                await session.flush()
                action_id = action.id

                await cascade_delete_projects(session, [proj.id])
                await session.commit()

                row = (await session.execute(
                    sa.select(AIAction).where(AIAction.id == action_id)
                )).scalars().one()
                grants_left = (await session.execute(
                    sa.select(sa.func.count()).select_from(AICapabilityGrant)
                )).scalar_one()
                usage_left = (await session.execute(
                    sa.select(sa.func.count()).select_from(AIUsage)
                )).scalar_one()
                project_left = await session.get(Project, proj.id)
                result = {
                    "project_left": project_left,
                    "action_project": row.project_id,
                    "action_conversation": row.conversation_id,
                    "grants_left": grants_left,
                    "usage_left": usage_left,
                }
            await eng.dispose()
            return result

        got = asyncio.run(_run())
        assert got["project_left"] is None
        assert got["action_project"] is None, "零外键部署下 AIAction.project_id 未置空"
        assert got["action_conversation"] is None, \
            "零外键部署下 AIAction.conversation_id 未置空"
        assert got["grants_left"] == 0, "零外键部署下能力授权成了孤儿行"
        assert got["usage_left"] == 0
    finally:
        _restore_db_url(old_url)
        from tests._mysql_probe import _drop_mysql_db
        asyncio.run(_drop_mysql_db(db))


def test_partial_fk_ai_delete_project_detaches_action_first():
    """半外键库（会话有 FK、动作没有）：AI 删项目必须先置空动作归属。

    第三轮审计 P2-1：``delete_targets`` 先 ``DELETE Project``，再调
    ``cascade_delete_projects``。有会话 FK 的库里这一步立刻级联删掉会话，
    等 cascade 再按会话子查询找动作行时已经找不到了 —— 动作的
    ``conversation_id`` 留在已删会话上（SET NULL 的 FK 恰好被 DROP 掉）。
    修法是删项目**之前**先 detach；本用例只保留会话 FK、DROP 动作 FK，
    正是能触发该窗口的部署形态。
    """
    _skip_if_no_mysql()
    from tests._mysql_probe import _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_cascade_partialfk"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0071")
        engine = sa.create_engine(sync_url)
        with engine.begin() as conn:
            # 只拿掉动作表的 FK，保留 ai_conversations.project_id 的
            # ON DELETE CASCADE —— 删项目会当场带走会话。
            _drop_fks(conn, ACTIONS, {"conversation_id", "project_id"})
        engine.dispose()

        async def _run() -> dict:
            from app.models.ai_action import AIAction
            from app.models.ai_conversation import AIConversation
            from app.models.project import Project
            from app.models.user import User
            from app.services.ai_assistant.write_actions import (
                build_delete_payload,
                confirm_and_delete_targets,
                delete_impact_snapshot,
                delete_payload_digest,
            )
            from app.services.confirm_token import issue as issue_token

            eng = create_async_engine(async_url)
            Session = async_sessionmaker(eng, expire_on_commit=False)
            async with Session() as session:
                user = User(username="pfk", password_hash="x")
                session.add(user)
                await session.flush()
                proj = Project(code="pfk", name="pfk", owner_id=user.id)
                session.add(proj)
                await session.flush()
                conv = AIConversation(
                    project_id=proj.id, user_id=user.id, scope="global",
                    kind="assistant", title="t")
                session.add(conv)
                await session.flush()
                action = AIAction(
                    user_id=user.id, conversation_id=conv.id,
                    project_id=proj.id, capability="delete",
                    action_type="applied", status="applied",
                    target_type="project", target_id=proj.id,
                    payload_digest="ab")
                session.add(action)
                await session.commit()
                action_id = action.id

                payload = build_delete_payload(
                    target_type="project", target_ids=[proj.id],
                    project_id=proj.id)
                snap = await delete_impact_snapshot(session, payload)
                token = issue_token(
                    delete_payload_digest(payload, snap), None,
                    {"project_id": proj.id,
                     "impact": payload["impact_digest"]}, True,
                )
                ok, err, new_action_id = await confirm_and_delete_targets(
                    session, user=user, conversation_id=conv.id,
                    project_id=proj.id, payload=payload, token=token,
                )
                assert ok is True, err
                await session.commit()

                row = await session.get(AIAction, action_id)
                project_left = await session.get(Project, proj.id)
                result = {
                    "project_left": project_left,
                    "action_project": row.project_id,
                    "action_conversation": row.conversation_id,
                    "new_action_id": new_action_id,
                }
            await eng.dispose()
            return result

        got = asyncio.run(_run())
        assert got["project_left"] is None
        assert got["action_project"] is None
        assert got["action_conversation"] is None, (
            "半外键库删项目后动作行仍指向已删会话（先删项目、后置空的顺序陷阱）"
        )
    finally:
        _restore_db_url(old_url)
        from tests._mysql_probe import _drop_mysql_db
        asyncio.run(_drop_mysql_db(db))
