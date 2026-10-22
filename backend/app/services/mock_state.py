"""场景解析与有状态 Mock 计数器（0057，WP6）。

- 场景来源优先级：请求头（项目 `scenario_header`）> query `__scenario` >
  项目 `active_scenario`；空串/空白等价于「默认场景」。
- 计数器只由命中模板的 `state_ops` 更新；更新用 MySQL 原子 upsert，
  并发请求不会丢增量。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.counter import MockCounter
from app.models.example import ApiExample
from app.models.project import Project

SCENARIO_MAX_CHARS = 50
SCENARIO_QUERY_KEY = "__scenario"


def normalize_scenario(value: Any) -> str | None:
    """去空白、截断保护；非字符串/空串返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:SCENARIO_MAX_CHARS]


def resolve_scenario(
    project: Project,
    headers: dict[str, str],
    query: dict[str, str],
) -> str | None:
    """按「请求头 > query > 项目默认」解析本次请求场景。"""
    header_name = (project.scenario_header or "X-Mock-Scenario").strip()
    if header_name:
        for key, value in headers.items():
            if str(key).lower() == header_name.lower():
                scenario = normalize_scenario(value)
                if scenario:
                    return scenario
    scenario = normalize_scenario(query.get(SCENARIO_QUERY_KEY))
    if scenario:
        return scenario
    return normalize_scenario(project.active_scenario)


def scenario_key(scenario: str | None) -> str:
    """数据库里的场景键：默认场景用空串（主键列不允许 NULL）。"""
    return scenario or ""


def state_names(example: ApiExample) -> list[str]:
    ops = example.state_ops if isinstance(example.state_ops, list) else []
    names: list[str] = []
    for item in ops:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            name = item["name"]
            if name not in names:
                names.append(name)
    return names


async def apply_state_ops(
    session: AsyncSession,
    *,
    project_id: int,
    scenario: str | None,
    example: ApiExample,
) -> None:
    """按 state_ops 顺序原子更新计数器；一条 SQL 一个操作（最多 10 条）。"""
    ops = example.state_ops if isinstance(example.state_ops, list) else []
    if not ops:
        return
    key = scenario_key(scenario)
    for item in ops:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        op = item.get("op")
        value = item.get("value")
        if not isinstance(name, str) or op not in ("inc", "set"):
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        stmt = mysql_insert(MockCounter).values(
            project_id=project_id, scenario=key, name=name, value=value,
        )
        if op == "inc":
            stmt = stmt.on_duplicate_key_update(
                value=MockCounter.value + stmt.inserted.value,
            )
        else:
            stmt = stmt.on_duplicate_key_update(value=stmt.inserted.value)
        await session.execute(stmt)
    await session.commit()


async def load_state(
    session: AsyncSession,
    *,
    project_id: int,
    scenario: str | None,
    names: list[str] | None = None,
) -> dict[str, int]:
    """读取计数器，返回模板可直接用的 `{name: int}`。"""
    stmt = select(MockCounter.name, MockCounter.value).where(
        MockCounter.project_id == project_id,
        MockCounter.scenario == scenario_key(scenario),
    )
    if names:
        stmt = stmt.where(MockCounter.name.in_(names))
    rows = (await session.execute(stmt)).all()
    return {str(name): int(value or 0) for name, value in rows}
