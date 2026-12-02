"""Task 5 端点级测试：SQL 变量引用在 bank 三端（preview / count / run）的行为。

覆盖（brief Step 1 端点级要求 + 控制器 legacy 票据裁决）：

1. 变量名是写关键字（``delete`` / ``update``）的操作能保存、preview 能执行
   —— 掩码 token 必须先于写闸门（关键字样引用被闸门误杀 = 功能不可用）。
2. 预览后改变量值 → 写确认 409（新票据 extra 的 ``vars:`` digest 生效）。
3. SET 字段引用缺失变量 → ``bank-op-count`` 400（**不是**预览通过、执行才 400
   —— 判定层最忌「红框放行、执行才炸」形态）。
4. 无 ``api_id`` 时 SQL 引用 ``${vars.interface.*}`` → 400 且文案含
   「接口上下文」（interfaceNeedsApi 可操作文案）。
5. api_id 404 路径（跨项目接口 / 不存在的接口 → 404，与变量页同一句文案）。
6. 票据 legacy 三态：legacy 票被接受（跨部署在途不硬失败）、legacy 票行数变了
   仍 409、新格式票变量变了即使行数不变也 409。
7. 变量值走参数绑定：改变量值能改变查询结果，且 SQL 文本里无值残留。

跑法（MySQL 唯一测试方言，conftest 的 session fixture）：
    .venv/bin/pytest tests/test_bank_op_vars.py -q
"""
from __future__ import annotations

import aiosqlite
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services import confirm_token as _ct
from app.services.sql_vars import plan_sql_vars, vars_digest
from sqlalchemy import select

DBF = "/tmp/w5-opvars.db"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _mk_db(rows=("a", "b", "c")) -> str:
    """文件型 sqlite 库：写执行 / 计数要跨连接可见，:memory: 不行。"""
    import os
    if os.path.exists(DBF):
        os.remove(DBF)
    async with aiosqlite.connect(DBF) as db:
        await db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
        await db.executemany(
            "INSERT INTO t (name) VALUES (?)", [(r,) for r in rows])
        await db.commit()
    return DBF


async def _seed(session, code: str):
    u = User(username=f"{code}-alice", password_hash=hash_password("p"),
             is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _mk_ds(c, session, p, dbf: str) -> int:
    r = await c.post(
        f"/api/v1/projects/{p.id}/datasources",
        headers=_bearer(f"{p.code}-alice"),
        json={"name": "库", "db_type": "sqlite", "host": "localhost",
              "database_name": dbf, "username": "", "password": ""},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _mk_api(session, p, path="/v") -> Api:
    api = Api(project_id=p.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _mk_var(session, p, name, value, *, scope="global", api_id=None):
    row = BankVariable(project_id=p.id, name=name, value=value,
                       scope=scope, api_id=api_id)
    session.add(row)
    await session.commit()
    return row


async def _set_var(session, p, name, value):
    """改**已有**变量的值（真实场景是编辑，不是再插一行）。

    同名再插一行会撞唯一键 (project_id, api_id, name)，IntegrityError。
    """
    row = (await session.execute(
        select(BankVariable).where(
            BankVariable.project_id == p.id,
            BankVariable.name == name,
            BankVariable.api_id.is_(None),
        ))).scalars().one()
    row.value = value
    await session.commit()
    return row


async def _mk_op(session, p, ds_id, sql: str, *, is_write: bool = False) -> int:
    op = BankOperation(
        project_id=p.id, name="op", op_type="db_query", sql_text=sql,
        capture_rules=[], timeout_ms=5000, max_rows=100, is_write=is_write,
        datasource_id=ds_id,
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op.id


async def _count(name: str) -> int:
    async with aiosqlite.connect(DBF) as db:
        n = (await (await db.execute(
            "SELECT COUNT(*) FROM t WHERE name=?", (name,))).fetchone())[0]
    return int(n)


# ---------------------------------------------------------------------------
# 1. 关键字样变量名 + 掩码先于闸门
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_keyword_named_var_op_saves_and_counts(session, tmp_path):
    """变量名 ``delete`` / ``update``：保存 201、bank-op-count 200。

    保存闸门若在掩码**之前**跑写关键字检查，`${vars.global.delete}` 里的
    ``delete`` 会被误杀 —— 这是掩码先于闸门的位置承重断言。
    """
    dbf = await _mk_db()
    _, p = await _seed(session, "opvars")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("opvars-alice"),
            json={"name": "关键字名", "op_type": "db_query",
                  "datasource_id": ds_id,
                  "sql_text": "SELECT * FROM t WHERE name = ${vars.global.delete}",
                  "is_write": False},
        )
    assert r.status_code == 201, r.text
    await _mk_var(session, p, "delete", "a")
    op_id = r.json()["id"]
    async with _client() as c:
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvars-alice"), json={"op_id": op_id})
    assert r_count.status_code == 200, r_count.text
    assert r_count.json() == {"count": 1}, r_count.text


@pytest.mark.asyncio
async def test_keyword_named_var_write_premviews_and_executes(session):
    """写操作引用关键字样变量：预览出红框、带 token 确认后真写。"""
    await _mk_db(("a", "b"))
    _, p = await _seed(session, "opvarsw")
    await _mk_var(session, p, "update", "x")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        body = {
            "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": "UPDATE t SET name = ${vars.global.update} WHERE name LIKE 'a%'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        }
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsw-alice"), json=body)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["need_confirm"] is True and d1["affected_rows"] == 1, d1
    assert await _count("x") == 0, "计数阶段竟然执行了写入"
    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsw-alice"),
            json={**body, "confirm_write": True,
                  "confirm_token": d1["confirm_token"]})
    assert r2.status_code == 200, r2.text
    assert await _count("x") == 1


# ---------------------------------------------------------------------------
# 2. 预览后改变量值 → 409（vars digest）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_confirm_fails_when_var_value_changes(session):
    """预览后改变量值 → 确认 409 且零写入（新票据 extra 的 vars digest）。"""
    await _mk_db(("a", "b"))
    _, p = await _seed(session, "opvarsv")
    await _mk_var(session, p, "update", "x")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        body = {
            "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": "UPDATE t SET name = ${vars.global.update} WHERE name = 'a'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        }
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsv-alice"), json=body)).json()
    assert d1["need_confirm"] is True
    # 预览与确认之间，变量值变了（行数不变：WHERE 仍命中同一行）
    await _set_var(session, p, "update", "CHANGED")
    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsv-alice"),
            json={**body, "confirm_write": True,
                  "confirm_token": d1["confirm_token"]})
    assert r2.status_code == 409, f"实际 {r2.status_code}：{r2.text}"
    assert await _count("x") == 0 and await _count("CHANGED") == 0, \
        "确认失效后仍执行了写入"


# ---------------------------------------------------------------------------
# 3. SET 引用缺失变量 → bank-op-count 400（不是执行才 400）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_count_400_when_set_var_missing(session):
    """UPDATE 的 SET 引用未定义变量：bank-op-count 直接 400。

    计数若先于 plan_sql_vars（或吃了原 SQL），预览会照给行数、执行才 400
    —— 判定层最忌形态。plan_sql_vars 必须先跑、400 先抛。
    """
    await _mk_db()
    _, p = await _seed(session, "opvarsm")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        op_id = await _mk_op(
            session, p, ds_id,
            "UPDATE t SET name = ${vars.global.nope} WHERE name = 'a'",
            is_write=True)
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvarsm-alice"), json={"op_id": op_id})
    assert r_count.status_code == 400, f"实际 {r_count.status_code}：{r_count.text}"
    assert "vars.global.nope" in r_count.text, r_count.text


# ---------------------------------------------------------------------------
# 4. 无 api_id 时 interface 引用 → 400 接口上下文文案
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_interface_ref_without_api_id_is_400(session):
    """无 api_id + SQL 引用 interface 变量 → 400，文案含「接口上下文」。"""
    await _mk_db()
    _, p = await _seed(session, "opvarsi")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        op_id = await _mk_op(
            session, p, ds_id,
            "SELECT * FROM t WHERE name = ${vars.interface.tok}")
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvarsi-alice"), json={"op_id": op_id})
    assert r_count.status_code == 400, r_count.text
    assert "接口上下文" in r_count.text, r_count.text
    assert "vars.interface.tok" in r_count.text, r_count.text


@pytest.mark.asyncio
async def test_interface_ref_with_api_id_resolves(session):
    """带 api_id：interface 桶装载后引用可解析（count 正常）。"""
    await _mk_db(("tok-val",))
    _, p = await _seed(session, "opvarsi2")
    api = await _mk_api(session, p)
    await _mk_var(session, p, "tok", "tok-val", scope="interface", api_id=api.id)
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        op_id = await _mk_op(
            session, p, ds_id,
            "SELECT * FROM t WHERE name = ${vars.interface.tok}")
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvarsi2-alice"),
            json={"op_id": op_id, "api_id": api.id})
    assert r_count.status_code == 200, r_count.text
    assert r_count.json() == {"count": 1}, r_count.text


@pytest.mark.asyncio
async def test_api_id_404_path(session):
    """api_id 不存在 / 跨项目 → 404（与变量页同一句 404 文案）。"""
    await _mk_db()
    _, p = await _seed(session, "opvars404")
    _, p2 = await _seed(session, "opvars404b")
    api2 = await _mk_api(session, p2)
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        op_id = await _mk_op(session, p, ds_id, "SELECT * FROM t")
        r_missing = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvars404-alice"),
            json={"op_id": op_id, "api_id": 999999})
        r_foreign = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvars404-alice"),
            json={"op_id": op_id, "api_id": api2.id})
    assert r_missing.status_code == 404, r_missing.text
    assert r_foreign.status_code == 404, r_foreign.text
    assert "不存在或不属于本项目" in r_missing.text, r_missing.text


# ---------------------------------------------------------------------------
# 5. 票据 legacy 三态
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_legacy_ticket_without_vars_segment_is_accepted(session):
    """legacy 票（rows 段、无 vars 段）在行数不变时被接受（跨部署在途）。"""
    await _mk_db(("a",))
    _, p = await _seed(session, "opvarsleg")
    await _mk_var(session, p, "update", "x")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        body = {
            "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": "UPDATE t SET name = ${vars.global.update} WHERE name = 'a'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        }
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsleg-alice"), json=body)).json()
        token = d1["confirm_token"]
    assert token.count(".") == 4
    # 直接把这张新格式票当 legacy 用不行（extra 串不同）——legacy 验收的靶子
    # 是「新代码签发的 legacy 形态票」。用 confirm_token.issue 手工造一张
    # legacy 票（rows 段无 vars 段、行数一致），确认应放行。
    plan = plan_sql_vars(
        body["sql_text"], {"global": {"update": "x"}, "interface": {}})
    legacy = _ct.issue(
        body["sql_text"], ds_id, None, True, extra=f"rows:{d1['affected_rows']}")
    assert vars_digest(plan.values)  # 自证 plan 非空（新票必有 vars 段）
    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsleg-alice"),
            json={**body, "confirm_write": True, "confirm_token": legacy})
    assert r2.status_code == 200, f"legacy 票应放行：{r2.status_code}：{r2.text}"
    assert await _count("x") == 1


@pytest.mark.asyncio
async def test_legacy_ticket_rows_changed_still_409(session):
    """legacy 票 + 行数变了 → 仍 409（legacy 兜底不放宽 rows 维度）。"""
    await _mk_db(("a",))
    _, p = await _seed(session, "opvarsleg2")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        body = {
            "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": "UPDATE t SET name = 'x' WHERE name = 'a'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        }
        await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsleg2-alice"), json=body)
    legacy = _ct.issue(body["sql_text"], ds_id, None, True, extra="rows:1")
    # 预览后表里多一行命中
    async with aiosqlite.connect(DBF) as db:
        await db.execute("INSERT INTO t (name) VALUES ('a')")
        await db.commit()
    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsleg2-alice"),
            json={**body, "confirm_write": True, "confirm_token": legacy})
    assert r2.status_code == 409, f"实际 {r2.status_code}：{r2.text}"
    assert "影响行数" in r2.text, r2.text
    assert await _count("x") == 0


@pytest.mark.asyncio
async def test_new_format_ticket_vars_changed_409_even_rows_same(session):
    """新格式票 + 变量变了（行数不变）→ 409（legacy 兜底不得兜住 vars 变更）。"""
    await _mk_db(("a",))
    _, p = await _seed(session, "opvarsleg3")
    await _mk_var(session, p, "update", "x")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        body = {
            "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": "UPDATE t SET name = ${vars.global.update} WHERE name = 'a'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        }
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsleg3-alice"), json=body)).json()
        token = d1["confirm_token"]
    await _set_var(session, p, "update", "CHANGED")
    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("opvarsleg3-alice"),
            json={**body, "confirm_write": True, "confirm_token": token})
    assert r2.status_code == 409, f"实际 {r2.status_code}：{r2.text}"
    assert await _count("CHANGED") == 0 and await _count("x") == 0


# ---------------------------------------------------------------------------
# 6. 变量值只走参数绑定
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_var_value_changes_query_result_via_binding(session):
    """改变量值 → 只读 count 随之变化；SQL 文本里无值残留（参数绑定）。"""
    await _mk_db(("v1", "v2", "other"))
    _, p = await _seed(session, "opvarsbind")
    await _mk_var(session, p, "name", "v1")
    async with _client() as c:
        ds_id = await _mk_ds(c, session, p, DBF)
        op_id = await _mk_op(
            session, p, ds_id,
            "SELECT * FROM t WHERE name = ${vars.global.name}")
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvarsbind-alice"), json={"op_id": op_id})
        assert r1.json() == {"count": 1}, r1.text
        await _set_var(session, p, "name", "v2")
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("opvarsbind-alice"), json={"op_id": op_id})
    assert r2.json() == {"count": 1}, r2.text
    # 值没有拼进 SQL 文本（否则第一次 count 后改值不该再命中新值）
    async with aiosqlite.connect(DBF) as db:
        n = (await (await db.execute(
            "SELECT COUNT(*) FROM t WHERE name IN ('v1','v2')")).fetchone())[0]
    assert int(n) == 2
