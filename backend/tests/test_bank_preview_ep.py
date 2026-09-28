"""草稿试运行预览接口（bank-operations/preview）的端点级测试。

守卫次序是承重项：``bank.py`` 的 ``_require_binds`` docstring 明文写着
「位置承重：必须排在授权 403 / 写守卫 400 之后——未授权调用方不该从错误
文案里读出『这条 SQL 缺哪个占位』（信息泄露）」。本文件逐条钉住次序。

与 test_bank.py 同款 fixture 风格（_seed / _bearer / _client / session）。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text as _text

from app.db import engine
from app.main import app
from app.models.bank_operation import BankOperation
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password

TBL = "pv_tgt"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str = "pvdemo", username: str = "alice"):
    u = User(username=username, password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


def _ds_target() -> dict:
    """自建源连接参数跟随 MOCKAPI_DB_URL。

    建表走 app.db.engine（即 MOCKAPI_DB_URL 指向的库），数据源若硬编码库名，
    两者会分叉 —— 表建在 A 库、数据源连 B 库，row_count 恒为 0。
    conftest 的 _init_db 只重建应用连接那张库的表，管不到这里连出去的库。
    """
    import os
    from urllib.parse import urlparse

    u = urlparse(os.environ.get("MOCKAPI_DB_URL", ""))
    return {
        "host": u.hostname or "127.0.0.1",
        "port": u.port or 13306,
        "database_name": (u.path or "/mockapi").lstrip("/"),
        "username": u.username or "mockuser",
        "password": u.password or "mockpass",
    }


async def _mk_ds(session, project, user) -> int:
    """建一个连到测试库的自建源，返回 ds_id。"""
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/datasources",
            headers=_bearer("alice"),
            json={"name": "自建测库", **_ds_target()},
        )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _mk_table(rows=("u1", "u2", "u3")) -> None:
    async with engine.begin() as conn:
        await conn.execute(_text(f"DROP TABLE IF EXISTS `{TBL}`"))
        await conn.execute(_text(
            f"CREATE TABLE `{TBL}` (id INT PRIMARY KEY AUTO_INCREMENT, name VARCHAR(20))"))
        for r in rows:
            await conn.execute(_text(f"INSERT INTO `{TBL}` (name) VALUES ('{r}')"))


async def _count(name: str) -> int:
    async with engine.begin() as conn:
        res = await conn.execute(
            _text(f"SELECT COUNT(*) FROM `{TBL}` WHERE name = :n"), {"n": name})
        return int(res.scalar())


async def _names() -> list[str]:
    async with engine.begin() as conn:
        res = await conn.execute(_text(f"SELECT name FROM `{TBL}` ORDER BY id"))
        return [r[0] for r in res.fetchall()]


needs_mysql = pytest.mark.skipif(
    engine.dialect.name != "mysql", reason="需要 MySQL 真实执行路径")


# ---------------------------------------------------------------------------
# 只读预览
# ---------------------------------------------------------------------------

@needs_mysql
async def test_preview_readonly_returns_result(session):
    """草稿只读：能跑出结果，且**不落库**。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"SELECT name FROM `{TBL}` ORDER BY id",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 200, r.text
    rows = r.json()["result"]["rows"]
    assert [x["name"] for x in rows] == ["u1", "u2", "u3"]

    # 关键：草稿预览绝不创建操作记录
    ops = (await session.execute(select(BankOperation))).scalars().all()
    assert len(ops) == 0, "preview 竟然落库了操作记录"


@needs_mysql
async def test_preview_never_persists_even_repeatedly(session):
    """连续预览 10 次后操作表仍为空。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        for _ in range(10):
            r = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/preview",
                headers=_bearer("alice"),
                json={"op_type": "db_query", "datasource_id": ds,
                      "sql_text": f"SELECT name FROM `{TBL}` LIMIT 1",
                      "timeout_ms": 5000, "max_rows": 10, "is_write": False},
            )
            assert r.status_code == 200, r.text
    ops = (await session.execute(select(BankOperation))).scalars().all()
    assert len(ops) == 0


@needs_mysql
async def test_preview_applies_capture_rules_with_regex(session):
    """试运行要用当前草稿的捕获规则（含 regex），否则验不出正则对不对。"""
    await _mk_table(("Bearer eyJabc.def",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={
                "op_type": "db_query", "datasource_id": ds,
                "sql_text": f"SELECT name FROM `{TBL}`",
                "timeout_ms": 5000, "max_rows": 10, "is_write": False,
                "capture_rules": [
                    {"var": "jwt", "path": "$.rows[0].name",
                     "regex": r"Bearer\s+(\S+)"},
                ],
            },
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture"] == {"jwt": "eyJabc.def"}


# ---------------------------------------------------------------------------
# 守卫次序（信息泄露回归）
# ---------------------------------------------------------------------------

@needs_mysql
async def test_preview_unauthorized_gets_403_not_placeholder_400(session):
    """未授权调用方拿到的必须是 403，不能是点名占位的 400。

    这是 bank.py:_require_binds docstring 里「位置承重」所防的那条泄露：
    未授权方不该从错误文案里读出「这条 SQL 缺哪个占位」。

    构造真正的未授权：数据源属于**别的项目**，用 A 项目的成员去 preview。
    跨项目的源先撞 _get_project_datasource 的 404（不泄露存在性）——
    关键是绝不能先撞点名占位的 400。
    """
    _, p_a = await _seed(session, "proja")
    ds = await _mk_ds(session, p_a, "alice")   # ds 属于 proja

    _, p_b = await _seed(session, "projb", username="bob")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p_b.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={
                "op_type": "db_query", "datasource_id": ds,
                # 含 :request.* 占位 —— 若占位检查排在归属/授权之前，这里会先撞 400
                "sql_text": "SELECT * FROM t WHERE id = :request.query.id",
                "timeout_ms": 5000, "max_rows": 10, "is_write": False,
            },
        )
    assert r.status_code in (403, 404), f"实际 {r.status_code}：{r.text}"
    assert "绑定占位" not in r.text, "占位检查排到了归属/授权前面 —— 信息泄露"


@needs_mysql
async def test_preview_bind_check_fires_for_authorized(session):
    """授权通过后占位检查必须照常触发（否则守卫被挪到前面了）。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": "SELECT * FROM t WHERE id = :request.query.id",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400
    assert "绑定占位" in r.text and "request.query.id" in r.text


# ---------------------------------------------------------------------------
# 权限：preview 跑的是调用方自拟的 SQL，必须 require_member_strict
# ---------------------------------------------------------------------------

async def test_preview_requires_member_strict(session):
    """非项目成员（含公开项目访客）不得预览。

    理由：run_operation 的权限模型建立在「只能跑别人已审核过的操作」上，
    而 preview 跑的是**调用方自拟的 SQL**；且 check_datasource_access 对
    自建源（preset_id is None）直接放行（step_runner.py:2039-2041）。
    """
    owner = User(username="owner", password_hash=hash_password("p"), is_admin=False)
    outsider = User(username="outsider", password_hash=hash_password("p"), is_admin=False)
    session.add_all([owner, outsider])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(outsider)
    p = Project(code="priv", name="priv", owner_id=owner.id, is_public=True)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("outsider"),
            json={"op_type": "db_query", "datasource_id": 1,
                  "sql_text": "SELECT 1 AS ok",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 403, f"实际 {r.status_code}：{r.text}"


# ---------------------------------------------------------------------------
# 写操作：凭票执行，不是先问后做
# ---------------------------------------------------------------------------

@needs_mysql
async def test_write_needs_confirm_then_executes(session):
    """第一次只计数不执行，第二次带 token 才真写。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'x' WHERE name LIKE 'u%'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["need_confirm"] is True
    assert d1["affected_rows"] == 3
    assert d1["confirm_token"]
    # 关键：此刻数据库一个字节都没变
    assert await _count("x") == 0, "计数阶段竟然执行了写入"

    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={**body, "confirm_write": True, "confirm_token": d1["confirm_token"]})
    assert r2.status_code == 200, r2.text
    assert await _count("x") == 3


@needs_mysql
async def test_confirm_token_single_use_prevents_double_write(session):
    """同一个 token 重复提交 → 409，不产生第二次写入。"""
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'dup' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)).json()
    b2 = {**body, "confirm_write": True, "confirm_token": d1["confirm_token"]}
    async with _client() as c:
        r_ok = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=b2)
        r_again = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=b2)
    assert r_ok.status_code == 200
    assert r_again.status_code == 409, "同一 token 被接受了两次"
    assert await _count("dup") == 1


@needs_mysql
async def test_confirm_token_rejects_changed_sql(session):
    """红框之后改了 SQL → 409。红框不能是假的。"""
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'a' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)).json()
    changed = {**body,
               "sql_text": f"UPDATE `{TBL}` SET name = 'b' WHERE name = 'u1'",
               "confirm_write": True, "confirm_token": d1["confirm_token"]}
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=changed)
    assert r.status_code == 409, f"实际 {r.status_code}：{r.text}"
    assert await _count("b") == 0, "改了 SQL 还执行了 —— 红框形同虚设"


@needs_mysql
async def test_insert_reports_count_unavailable(session):
    """INSERT 的 derive_count_sql 会 400 —— 不能因此让整个 preview 失败。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"INSERT INTO `{TBL}` (name) VALUES ('n1')",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True,
                  "confirm_write": True},
        )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["need_confirm"] is True
    assert d["count_unavailable"] is True
    assert d["affected_rows"] is None


# ---------------------------------------------------------------------------
# 错误路径不许 500 逃逸
# ---------------------------------------------------------------------------

@needs_mysql
async def test_preview_bad_sql_reports_400_not_500(session):
    """SQL 语法错 → 400 留在框内，不许整页倾倒堆栈。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": "SELECT * FROM no_such_table_xyz",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400, f"实际 {r.status_code}：{r.text}"
    assert "Traceback" not in r.text
    assert len(r.text) < 2000, "错误响应过长"


async def test_preview_http_missing_url_is_400(session):
    """URL 缺失 → 400，且文案面向用户而非内部字段名（规格 §8 硬性条款）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "http_request", "http_method": "GET",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400
    assert "请先填写 URL" in r.text
    # 不许把内部字段名抛给用户
    assert "http_url" not in r.text


@needs_mysql
async def test_preview_sql_gate_rejects_write_without_switch(session):
    """is_write=false 时 UPDATE 必须被只读闸门拒绝（草稿也不能绕过）。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"UPDATE `{TBL}` SET name = 'z' WHERE id = 1",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400
    assert await _names() == ["u1", "u2", "u3"], "只读闸门被绕过了"
