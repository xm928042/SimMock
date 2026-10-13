"""upsert_project_writes 泛化（scope 随 item + api_id 限定）的守卫。

P0 钉子：WHERE 谓词漏掉 api_id 维度 = 接口级捕获覆盖同名 global 行、并把
source 悄悄改成「自动写入」——本项目最隐蔽的数据错误（值被换、来源被改，
两条都无声）。本文件的用例全部做**回读验证**，只测"不报错"不算数。
"""
import pytest
from sqlalchemy import select

from app.models.bank_variable import (
    SOURCE_AUTO,
    SOURCE_MANUAL,
    BankVariable,
)
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.project_var_writeback import upsert_project_writes


async def _seed(session, code: str):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _rows(session, project_id: int):
    result = await session.execute(
        select(BankVariable).where(BankVariable.project_id == project_id)
    )
    return result.scalars().all()


@pytest.mark.asyncio
async def test_interface_write_never_touches_global_row(session):
    """接口级写入只命中 interface 槽位：同名 global 行逐字不动（回读验证）。

    谓词漏 api_id 维度时此用例必红（详见报告里的变异验证）：那会找到 global 行
    并把它改成 iv/AUTO —— 用户手写的值没了、来源还被标成"接口写的"。
    """
    _, p = await _seed(session, "scope-iso")
    session.add(BankVariable(project_id=p.id, name="tok", value="gv",
                             scope="global", source=SOURCE_MANUAL))
    await session.commit()

    skipped = await upsert_project_writes(
        session, p.id, {"tok": {"value": "iv", "scope": "interface"}}, api_id=5,
    )
    assert skipped == []
    rows = await _rows(session, p.id)
    assert {(r.name, r.api_id, r.value, r.source, r.scope) for r in rows} == {
        ("tok", None, "gv", SOURCE_MANUAL, "global"),
        ("tok", 5, "iv", SOURCE_AUTO, "interface"),
    }


@pytest.mark.asyncio
async def test_global_write_never_touches_interface_row(session):
    """反向隔离：默认（global）写入不得命中同名 interface 行。"""
    _, p = await _seed(session, "scope-iso-rev")
    session.add(BankVariable(project_id=p.id, name="tok", value="iv",
                             scope="interface", api_id=5, source=SOURCE_AUTO))
    await session.commit()

    skipped = await upsert_project_writes(session, p.id, {"tok": {"value": "gv"}})
    assert skipped == []
    rows = await _rows(session, p.id)
    assert {(r.name, r.api_id, r.value, r.source, r.scope) for r in rows} == {
        ("tok", 5, "iv", SOURCE_AUTO, "interface"),
        ("tok", None, "gv", SOURCE_AUTO, "global"),
    }


@pytest.mark.asyncio
async def test_two_apis_same_name_do_not_collide(session):
    """同名变量在**两个接口**下各占一行：api_id 维度把槽位分开。"""
    _, p = await _seed(session, "scope-two-api")
    await upsert_project_writes(
        session, p.id, {"tok": {"value": "a", "scope": "interface"}}, api_id=1)
    await upsert_project_writes(
        session, p.id, {"tok": {"value": "b", "scope": "interface"}}, api_id=2)
    rows = await _rows(session, p.id)
    assert {(r.api_id, r.value) for r in rows} == {(1, "a"), (2, "b")}


@pytest.mark.asyncio
async def test_interface_without_api_id_is_loud(session):
    """scope=interface 但不传 api_id → 抛 ValueError，**绝不**静默改写 global 槽。

    不加守卫时谓词里的 `api_id == None` 退化成 `IS NULL`：接口级写入会命中同名
    global 行、把它改成 iv/AUTO —— 用户手写的值与来源双双无声被改。这是本项目
    反复咬人的静默降级类，必须 loud（且不是"跳过+warning"那种半静默）。
    """
    _, p = await _seed(session, "scope-noapi")
    session.add(BankVariable(project_id=p.id, name="tok", value="gv",
                             scope="global", source=SOURCE_MANUAL))
    await session.commit()

    with pytest.raises(ValueError):
        await upsert_project_writes(
            session, p.id, {"tok": {"value": "iv", "scope": "interface"}},
        )
    # 回读：global 行逐字未动，也没有插出 interface 行（守卫在建连写之前就拦下）
    rows = await _rows(session, p.id)
    assert {(r.name, r.api_id, r.value, r.source, r.scope) for r in rows} == {
        ("tok", None, "gv", SOURCE_MANUAL, "global"),
    }


@pytest.mark.asyncio
async def test_unchanged_value_not_in_skipped_and_source_flips(session):
    """值没变绝不进 skipped（否则被报成"值过大未写回"）；手动行被同名捕获命中 → source 转自动。"""
    _, p = await _seed(session, "scope-src")
    session.add(BankVariable(project_id=p.id, name="x", value="same",
                             scope="interface", api_id=5, source=SOURCE_MANUAL))
    await session.commit()

    assert await upsert_project_writes(
        session, p.id, {"x": {"value": "same", "scope": "interface"}}, api_id=5,
    ) == []
    row = (await session.execute(
        select(BankVariable).where(BankVariable.name == "x")
    )).scalar_one()
    assert row.value == "same" and row.source == SOURCE_AUTO  # 值同但 source 未自动 → 仍写


@pytest.mark.asyncio
async def test_unchanged_auto_row_is_a_noop(session):
    """值同且 source 已是自动 → 什么都不写，skipped 仍为空（不是"因值过大"）。"""
    _, p = await _seed(session, "scope-noop")
    await upsert_project_writes(session, p.id, {"x": {"value": "same"}})
    assert await upsert_project_writes(session, p.id, {"x": {"value": "same"}}) == []
    rows = await _rows(session, p.id)
    assert len(rows) == 1 and rows[0].value == "same" and rows[0].source == SOURCE_AUTO


@pytest.mark.asyncio
async def test_oversize_is_the_only_skip_reason(session):
    """skipped 只有"值超限"一种原因：超限进 skipped，未超限（值同）不进。"""
    _, p = await _seed(session, "scope-skip")
    skipped = await upsert_project_writes(
        session, p.id, {"big": {"value": "汉" * 30000}})  # 90000 字节 > 65535
    assert [name for name, _ in skipped] == ["big"]
    assert await _rows(session, p.id) == []
    # 同一批里未超限的照写，不进 skipped
    skipped2 = await upsert_project_writes(
        session, p.id, {"small": {"value": "ok"}})
    assert skipped2 == []


@pytest.mark.asyncio
async def test_legacy_callers_unchanged(session):
    """老调用方不传 scope → global；不传 api_id → 与今天逐字等价（19 点 0 红的守卫）。"""
    _, p = await _seed(session, "scope-legacy")
    await upsert_project_writes(session, p.id, {"old": {"value": "1"}})
    row = (await session.execute(
        select(BankVariable).where(BankVariable.name == "old")
    )).scalar_one()
    assert row.scope == "global" and row.api_id is None
    assert row.value == "1" and row.source == SOURCE_AUTO
