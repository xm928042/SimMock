"""目录结构只读完整性检查（C 兜底监控）。"""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from app.models.directory import Directory
from scripts.directory_integrity_check import check_directories, exit_code, main
from tests.test_directories import _seed_project, _seed_user

_INDEX = "uq_simmock_directories_project_parent_name"
_TMP_FK_INDEX = "idx_tmp_simmock_dir_project_id"


async def _index_exists(session, index_name: str) -> bool:
    row = (await session.execute(text(
        "SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'simmock_directories' "
        "AND INDEX_NAME = :name LIMIT 1"
    ), {"name": index_name})).scalar_one_or_none()
    return row is not None


@asynccontextmanager
async def _without_dir_unique_index(session):
    """临时移除唯一索引；异常安全地保证还原唯一索引、清掉临时索引与恢复 FK 检查。"""
    try:
        if not await _index_exists(session, _TMP_FK_INDEX):
            await session.execute(text(
                f"ALTER TABLE simmock_directories ADD INDEX {_TMP_FK_INDEX} (project_id)"
            ))
        if await _index_exists(session, _INDEX):
            await session.execute(text(
                f"ALTER TABLE simmock_directories DROP INDEX {_INDEX}"
            ))
        yield
    finally:
        try:
            await session.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            await session.execute(text("DELETE FROM simmock_directories"))
            await session.commit()
            if not await _index_exists(session, _INDEX):
                await session.execute(text(
                    f"ALTER TABLE simmock_directories ADD UNIQUE INDEX {_INDEX} "
                    "(project_id, parent_id, name)"
                ))
            if await _index_exists(session, _TMP_FK_INDEX):
                await session.execute(text(
                    f"ALTER TABLE simmock_directories DROP INDEX {_TMP_FK_INDEX}"
                ))
            await session.commit()
        finally:
            await session.execute(text("SET FOREIGN_KEY_CHECKS=1"))


async def _dir(session, project_id: int, name: str, parent_id: int = 0) -> Directory:
    row = Directory(project_id=project_id, parent_id=parent_id, name=name)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


@pytest.mark.asyncio
async def test_clean_database_reports_no_issues(session):
    user = await _seed_user(session, "chk-clean")
    project = await _seed_project(session, user)
    root = await _dir(session, project.id, "root")
    await _dir(session, project.id, "child", root.id)

    report = await check_directories(session)
    assert report["ok"] is True
    assert report["issues"] == []
    assert report["checked_directories"] == 2
    assert exit_code(report) == 0


@pytest.mark.asyncio
async def test_reports_duplicate_cycle_cross_project_dangling_and_missing_project(session):
    user = await _seed_user(session, "chk-issues")
    a = await _seed_project(session, user, code="chk-a")
    b = await _seed_project(session, user, code="chk-b")
    root = await _dir(session, a.id, "root")
    parent_b = await _dir(session, b.id, "parent-b")

    # 暂时移除唯一索引，模拟历史遗留/索引缺失库（测试库含 project_id 外键，由 helper 异常安全管理临时索引）。
    async with _without_dir_unique_index(session):
        dup1 = await _dir(session, a.id, "Dup", root.id)
        dup2 = await _dir(session, a.id, "dup", root.id)
        cross = await _dir(session, a.id, "cross", parent_b.id)
        dangling = await _dir(session, a.id, "dangling", 999999)
        c1 = await _dir(session, a.id, "c1")
        c2 = await _dir(session, a.id, "c2", c1.id)
        c3 = await _dir(session, a.id, "c3", c2.id)
        c1.parent_id = c3.id
        await session.commit()

        # 模拟项目不存在的根目录（FK 检查关闭仅用于构造测试数据）。
        await session.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        try:
            await session.execute(text(
                "INSERT INTO simmock_directories (project_id, parent_id, name) "
                "VALUES (999999, 0, 'orphan-project')"
            ))
            await session.commit()
        finally:
            await session.execute(text("SET FOREIGN_KEY_CHECKS=1"))

        report = await check_directories(session)
        assert report["ok"] is False
        assert exit_code(report) == 1
        types = {item["type"] for item in report["issues"]}
        assert {
            "duplicate_sibling_name", "parent_cycle", "parent_cross_project",
            "parent_missing", "root_project_missing",
        } <= types, types

        dups = [x for x in report["issues"] if x["type"] == "duplicate_sibling_name"]
        assert {x["directory_id"] for x in dups} == {dup1.id, dup2.id}
        assert set(dups[0]["duplicate_ids"]) == {dup1.id, dup2.id}
        cyc = [x for x in report["issues"] if x["type"] == "parent_cycle"]
        assert {x["directory_id"] for x in cyc} == {c1.id, c2.id, c3.id}
        assert cross.id in {x["directory_id"] for x in report["issues"]
                               if x["type"] == "parent_cross_project"}
        assert dangling.id in {x["directory_id"] for x in report["issues"]
                                  if x["type"] == "parent_missing"}
        assert any(x["type"] == "root_project_missing" for x in report["issues"])
        assert report["counts"]["duplicate_sibling_name"] >= 2
        assert await main([]) == 1


@pytest.mark.asyncio
async def test_cli_clean_returns_0_and_structured_json(session, capsys):
    import json
    from scripts.directory_integrity_check import main

    user = await _seed_user(session, "chk-cli")
    project = await _seed_project(session, user, code="chk-cli")
    await _dir(session, project.id, "root")

    assert await main([]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["issues"] == []


def test_missing_db_url_returns_2(monkeypatch):
    import asyncio
    from scripts.directory_integrity_check import main

    monkeypatch.delenv("SIMMOCK_DB_URL", raising=False)
    assert asyncio.run(main([])) == 2


@pytest.mark.asyncio
async def test_checker_is_read_only(session):
    from sqlalchemy import event

    user = await _seed_user(session, "chk-readonly")
    project = await _seed_project(session, user, code="chk-readonly")
    await _dir(session, project.id, "root")

    statements: list[str] = []

    def _before(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    bind = session.sync_session.get_bind()
    event.listen(bind, "before_cursor_execute", _before)
    try:
        report = await check_directories(session)
    finally:
        event.remove(bind, "before_cursor_execute", _before)
    assert report["ok"] is True and report["issues"] == []
    assert statements
    assert all(s.strip().upper().startswith("SELECT") for s in statements), statements


@pytest.mark.asyncio
async def test_empty_database_is_clean(session):
    report = await check_directories(session)
    assert report["ok"] is True
    assert report["issues"] == []
    assert report["checked_directories"] == 0
    assert exit_code(report) == 0


@pytest.mark.asyncio
async def test_self_cycle_is_reported_as_self_cycle(session):
    user = await _seed_user(session, "chk-self")
    project = await _seed_project(session, user, code="chk-self")
    row = await _dir(session, project.id, "self")
    row.parent_id = row.id
    await session.commit()

    report = await check_directories(session)
    issues = [x for x in report["issues"] if x["type"] == "self_cycle"]
    assert {x["directory_id"] for x in issues} == {row.id}
    assert issues[0]["suggestion"]


@pytest.mark.asyncio
async def test_two_node_cycle_reports_both_nodes(session):
    user = await _seed_user(session, "chk-two")
    project = await _seed_project(session, user, code="chk-two")
    a = await _dir(session, project.id, "a")
    b = await _dir(session, project.id, "b")
    a.parent_id = b.id
    b.parent_id = a.id
    await session.commit()

    report = await check_directories(session)
    issues = [x for x in report["issues"] if x["type"] == "parent_cycle"]
    assert {x["directory_id"] for x in issues} == {a.id, b.id}
    assert all(x["cycle_ids"] == sorted([a.id, b.id]) for x in issues)


@pytest.mark.asyncio
async def test_500_deep_chain_is_clean_and_not_recursion_limited(session):
    from sqlalchemy import text

    user = await _seed_user(session, "chk-deep")
    project = await _seed_project(session, user, code="chk-deep")
    start = 10000
    rows = [
        {
            "id": start + i,
            "project_id": project.id,
            "parent_id": start + i - 1 if i else 0,
            "name": f"deep-{i}",
        }
        for i in range(500)
    ]
    await session.execute(text(
        "INSERT INTO simmock_directories (id, project_id, parent_id, name) "
        "VALUES (:id, :project_id, :parent_id, :name)"
    ), rows)
    await session.commit()

    report = await check_directories(session)
    assert report["ok"] is True
    assert report["checked_directories"] == 500
    assert report["issues"] == []


def test_invalid_db_url_returns_2_without_traceback(monkeypatch, capsys):
    import asyncio
    from scripts.directory_integrity_check import main

    monkeypatch.setenv("SIMMOCK_DB_URL", "not-a-url")
    assert asyncio.run(main([])) == 2
    captured = capsys.readouterr()
    assert "not-a-url" not in captured.out
    assert "not-a-url" not in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.asyncio
async def test_301_duplicates_are_not_truncated_by_group_concat_limit(session):
    """301 行同父同名不得被 group_concat_max_len=1024 静默截断。"""
    from sqlalchemy import text

    user = await _seed_user(session, "chk-301")
    project = await _seed_project(session, user, code="chk-301")
    async with _without_dir_unique_index(session):
        rows = [
            {"project_id": project.id, "parent_id": 0, "name": "same"}
            for _ in range(301)
        ]
        await session.execute(text(
            "INSERT INTO simmock_directories (project_id, parent_id, name) "
            "VALUES (:project_id, :parent_id, :name)"
        ), rows)
        await session.commit()

        report = await check_directories(session)
        issues = [
            x for x in report["issues"]
            if x["type"] == "duplicate_sibling_name"
        ]
        assert report["checked_directories"] == 301
        assert report["counts"]["duplicate_sibling_name"] == 301
        assert len(issues) == 301
        assert all(len(x["duplicate_ids"]) == 301 for x in issues)
        assert len({x["directory_id"] for x in issues}) == 301
