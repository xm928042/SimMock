#!/usr/bin/env python3
"""目录结构只读完整性检查（C 兜底监控）。

用法（管理端，不进入业务写路径）：
    SIMMOCK_DB_URL=mysql+aiomysql://... python scripts/directory_integrity_check.py

检查项：
1. 同项目/同父/同名重复（索引缺失或历史遗留库）；
2. 父链成环/自环（含多节点环）；
3. 跨项目 parent、悬空 parent（指向不存在目录）；
4. 目录 project_id 指向不存在的项目（含 parent_id=0 的根目录）。

只发 SELECT，不自动修复、不改业务写路径。stdout 为结构化 JSON：
    {"ok": bool, "checked_directories": int, "checked_projects": int,
     "issues": [{type, project_id, directory_id, name, parent_id, suggestion}],
     "counts": {type: count}}

退出码：0=干净；1=发现问题；2=执行错误。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_SUGGESTION = {
    "duplicate_sibling_name": "人工确认保留哪一条，改名或合并后删除多余目录",
    "parent_cycle": "人工断开环上的任一条 parent_id；先备份目录树审计快照",
    "self_cycle": "人工把该目录 parent_id 改为 0 或其它合法父目录",
    "parent_missing": "人工把 parent_id 改为 0 或现有同项目目录",
    "parent_cross_project": "人工把 parent_id 改为同项目目录或 0，并复核目录归属",
    "root_project_missing": "人工恢复/迁移该目录到现有项目，或删除孤儿行",
    "project_missing": "人工恢复/迁移该目录到现有项目，或删除孤儿行",
}


def _issue(kind: str, row: dict, **extra) -> dict:
    item = {
        "type": kind,
        "project_id": row.get("project_id"),
        "directory_id": row.get("id"),
        "name": row.get("name"),
        "parent_id": row.get("parent_id"),
        "suggestion": _SUGGESTION[kind],
    }
    item.update(extra)
    return item


async def check_directories(session: AsyncSession) -> dict:
    """只读扫描目录表；返回结构化报告（不写库、不修复）。"""
    dirs = [dict(row) for row in (await session.execute(text(
        "SELECT id, project_id, parent_id, name "
        "FROM simmock_directories ORDER BY project_id, id"
    ))).mappings().all()]
    project_ids = {
        int(row[0]) for row in (await session.execute(text(
            "SELECT id FROM simmock_projects"
        ))).all()
    }
    by_id = {row["id"]: row for row in dirs}
    issues: list[dict] = []

    # 1) 同项目/同父/同名重复：交给 DB 的列 collation 比较，与 0096 唯一索引/
    #    迁移 GROUP BY 同口径（大小写/尾空格/重音等价），不能退化成 Python 精确串。
    duplicate_keys = (await session.execute(text(
        "SELECT project_id, parent_id, name "
        "FROM simmock_directories "
        "GROUP BY project_id, parent_id, name HAVING COUNT(*) > 1"
    ))).mappings().all()
    for key in duplicate_keys:
        # 不用 GROUP_CONCAT：默认 group_concat_max_len=1024 会静默截断，
        # 301 行同父同名只能拿到前 283 条。按 key 完整 SELECT id（列 collation
        # 等价比较与 GROUP BY/0096 同口径）。
        ids = [
            int(row[0]) for row in (await session.execute(
                text(
                    "SELECT id FROM simmock_directories "
                    "WHERE project_id = :project_id AND parent_id = :parent_id "
                    "AND name = :name ORDER BY id"
                ),
                {
                    "project_id": key["project_id"],
                    "parent_id": key["parent_id"],
                    "name": key["name"],
                },
            )).all()
        ]
        for directory_id in ids:
            row = by_id.get(directory_id)
            if row is not None:
                issues.append(_issue(
                    "duplicate_sibling_name", row, duplicate_ids=ids,
                ))

    # 4) 目录指向不存在的项目（含根目录）。
    for row in dirs:
        if row["project_id"] in project_ids:
            continue
        kind = "root_project_missing" if row["parent_id"] == 0 else "project_missing"
        issues.append(_issue(kind, row))

    # 3) parent 悬空 / 跨项目。
    for row in dirs:
        parent_id = row["parent_id"]
        if parent_id == 0:
            continue
        parent = by_id.get(parent_id)
        if parent is None:
            issues.append(_issue("parent_missing", row))
        elif parent["project_id"] != row["project_id"]:
            issues.append(_issue("parent_cross_project", row))

    # 2) 父链环/自环：只沿「同项目且存在」的 parent 走，跨项目/悬空已在上面报告。
    def parent_of(row: dict) -> int | None:
        parent_id = row["parent_id"]
        if parent_id == 0:
            return None
        parent = by_id.get(parent_id)
        if parent is None or parent["project_id"] != row["project_id"]:
            return None
        return parent_id

    visited: set[int] = set()
    reported_cycles: set[tuple[int, ...]] = set()
    for row in dirs:
        current: int | None = row["id"]
        path: list[int] = []
        index: dict[int, int] = {}
        while current is not None and current not in visited:
            if current in index:
                break
            index[current] = len(path)
            path.append(current)
            nxt = parent_of(by_id[current])
            if nxt is not None and nxt in index:
                cycle = tuple(path[index[nxt]:])
                if len(cycle) > 1 or (len(cycle) == 1 and by_id[cycle[0]]["parent_id"] == cycle[0]):
                    if cycle not in reported_cycles:
                        reported_cycles.add(cycle)
                        for cid in cycle:
                            kind = "self_cycle" if len(cycle) == 1 else "parent_cycle"
                            issues.append(_issue(kind, by_id[cid], cycle_ids=list(cycle)))
                break
            current = nxt
        visited.update(path)

    issues.sort(key=lambda item: (
        item["project_id"] if item["project_id"] is not None else -1,
        item["directory_id"] if item["directory_id"] is not None else -1,
        item["type"],
    ))
    counts = Counter(item["type"] for item in issues)
    return {
        "ok": not issues,
        "checked_directories": len(dirs),
        "checked_projects": len(project_ids),
        "issues": issues,
        "counts": dict(sorted(counts.items())),
    }


def exit_code(report: dict) -> int:
    return 0 if report.get("ok") else 1


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="目录结构只读完整性检查（不修复）")
    return p.parse_args(argv)


async def main(argv: list[str] | None = None) -> int:
    _parse_args(argv)
    db_url = os.environ.get("SIMMOCK_DB_URL")
    if not db_url:
        print("缺少环境变量 SIMMOCK_DB_URL", file=sys.stderr)
        return 2
    engine = None
    try:
        engine = create_async_engine(db_url)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            report = await check_directories(session)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return exit_code(report)
    except Exception as exc:  # noqa: BLE001 - CLI 边界：不含 DSN/敏感信息
        print(f"目录完整性检查执行错误：{type(exc).__name__}", file=sys.stderr)
        return 2
    finally:
        if engine is not None:
            await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
