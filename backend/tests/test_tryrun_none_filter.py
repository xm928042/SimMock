"""试运行写回：**零命中**（值 = None）不许覆写既有全局值（P1-1，spec §5.1 裁决 3）。

## 改动前的实测后果

一条零命中的 global 规则（JSONPath 写错、库里没那个字段——**最常见的用户错误**）
在用户点「写入变量」（无接口上下文时渲染成「写入全局」）时：

    written = {'gtok': None}         ← 报成"已写入"
    库里 gtok = None                 ← 用户手填的 GOOD 没了

`split_captures`/`capture_values` 对零命中给的是 `{name: None}`（不是"没有这一
项"），而 `_write_project_vars` 组 writes 时没滤 None，`upsert_project_writes`
的「只写变化值」判据（值不同 **或** source 还不是自动写入）两条都成立 → 覆写。

## 判别力自证

- 去掉 writes 的 `if value is not None` 滤除 → 本文件两条都红（库里变 NULL、
  `written` 里出现 None）。**实测过**：见 phase1-fix-report.md 的变异输出。
- 只滤 writes 不滤 `written` → 第二条（"不许报成已写入"）红。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.secret_box import encrypt_secret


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


async def _seed_op(session, project, sql: str, rules: list) -> BankOperation:
    ds = DataSource(project_id=project.id, name="ds", db_type="sqlite",
                    host="localhost", port=None, database_name=":memory:",
                    username="", password_enc=encrypt_secret("pwd"))
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(project_id=project.id, name="op", op_type="db_query",
                       datasource_id=ds.id, sql_text=sql, capture_rules=rules)
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


async def _value_of(session, project, name: str):
    return (await session.execute(
        select(BankVariable.value).where(
            BankVariable.project_id == project.id,
            BankVariable.name == name,
            BankVariable.api_id.is_(None),
        )
    )).scalar_one()


@pytest.mark.asyncio
async def test_tryrun_zero_hit_does_not_null_existing_global(session):
    """零命中的 global 规则：既有值原样不动，且**不许**报成"已写入"。"""
    _, p = await _seed(session, "trynone")
    session.add(BankVariable(project_id=p.id, name="gtok", value="GOOD",
                             scope="global"))
    await session.commit()
    op = await _seed_op(
        session, p, "SELECT 1 AS gtok",
        rules=[{"var": "gtok", "path": "$.rows[9].gtok", "scope": "global"}])

    from app.routers.bank import _write_project_vars
    # 4 元组（2026-10-14 二期）：interface 两桶在前、global 两桶在后。
    # `write_global=True` 必传：本文件钉的是**全局**写回路径，而新的缺省是
    # False（接口级写入与它解耦，见 _write_project_vars 的签名说明）。
    iface_w, iface_s, written, skipped = await _write_project_vars(
        session, p.id, op, {"rows": [{"gtok": "x"}]}, write_global=True)

    assert iface_w == {} and iface_s == [], (
        "这条操作只有 global 规则，interface 两桶不该有东西：" + repr((iface_w, iface_s))
    )
    assert await _value_of(session, p, "gtok") == "GOOD", (
        "零命中把既有全局值覆写成 NULL 了（数据丢失）"
    )
    assert written == {}, "零命中的项被报成「已写入」：" + repr(written)
    assert skipped == [], (
        "skipped 只有「值超限」一种原因（spec §5.1 裁决 2）：" + repr(skipped)
    )


@pytest.mark.asyncio
async def test_tryrun_mixed_hit_and_miss_only_writes_the_hit(session):
    """一次试运行里"命中一条 + 零命中一条"：只有命中的那条动库。

    这条比上一条更接近真实用法（用户加了一条新规则、老规则 JSONPath 写错），
    也顺带钉住「滤 None 没把命中项一起滤掉」——只删掉整个 writes 赋值那种
    "修复"会让这条红。
    """
    _, p = await _seed(session, "trymix")
    session.add(BankVariable(project_id=p.id, name="good", value="OLD",
                             scope="global"))
    session.add(BankVariable(project_id=p.id, name="miss", value="KEEP",
                             scope="global"))
    await session.commit()
    op = await _seed_op(
        session, p, "SELECT 'v' AS good",
        rules=[
            {"var": "good", "path": "$.rows[0].good", "scope": "global"},
            {"var": "miss", "path": "$.rows[9].miss", "scope": "global"},
        ])

    from app.routers.bank import _write_project_vars
    iface_w, iface_s, written, skipped = await _write_project_vars(
        session, p.id, op, {"rows": [{"good": "v"}]}, write_global=True)

    assert iface_w == {} and iface_s == [], repr((iface_w, iface_s))
    assert written == {"good": "v"}, written
    assert skipped == [], skipped
    assert await _value_of(session, p, "good") == "v"
    assert await _value_of(session, p, "miss") == "KEEP", (
        "零命中的那条把同名既有值覆写了"
    )
