"""数据源多类型支持测试（任务 B，TDD）。

覆盖：
- 连接层分发：mysql 现状不动；postgres→asyncpg；sqlite→aiosqlite（内存/文件）
- 未知类型 400 + 可用列表
- 只读闸门方言适配：SELECT/WITH 单语句语义不变；postgres $1 占位能过闸门
- 绑定占位方言：mysql %(name)s / postgres $n / sqlite :name（驱动转义，永不拼接）
- CRUD：db_type 白名单 + port 按类型默认（3306/5432/空）

postgres 无服务时相关实跑测试跳过并标 defer（见 test_postgres_live_or_defer）。
"""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.step_runner as sr
from app.errors import AppError
from app.services.step_runner import bind_sql_params, run_db_query, validate_readonly_sql


class _DS:
    """轻量数据源替身（免 DB 落库，直达 run_db_query）。"""

    def __init__(
        self,
        db_type="sqlite",
        host="localhost",
        port=None,
        database_name=":memory:",
        username="u",
        password_enc="x",
        ds_id=1,
    ):
        self.id = ds_id
        self.db_type = db_type
        self.host = host
        self.port = port
        self.database_name = database_name
        self.username = username
        self.password_enc = password_enc


# ---------------------------------------------------------------------------
# 连接层分发
# ---------------------------------------------------------------------------


def test_supported_types_constant():
    assert set(sr.SUPPORTED_DB_TYPES) == {"mysql", "postgres", "sqlite", "redis"}


async def test_unknown_db_type_400_with_available_list():
    ds = _DS(db_type="oracle")
    with pytest.raises(AppError) as ei:
        await run_db_query(ds, "SELECT 1", timeout_ms=2000, max_rows=10)
    assert ei.value.status == 400
    for t in ("mysql", "postgres", "sqlite", "redis"):
        assert t in ei.value.message


async def test_normalize_db_type_case_insensitive():
    assert sr.normalize_db_type("  Postgres ") == "postgres"
    assert sr.normalize_db_type(None) == "mysql"  # 存量空值回落 mysql
    with pytest.raises(AppError):
        sr.normalize_db_type("oracle")


# ---------------------------------------------------------------------------
# sqlite 实跑（aiosqlite，免外部服务）
# ---------------------------------------------------------------------------


async def test_sqlite_memory_select_1():
    ds = _DS(db_type="sqlite", database_name=":memory:")
    result = await run_db_query(ds, "SELECT 1 AS ok", timeout_ms=5000, max_rows=10)
    assert result == {"rows": [{"ok": 1}], "row_count": 1}


async def test_sqlite_file_db_real_table(tmp_path):
    import aiosqlite

    db_file = str(tmp_path / "t.db")
    async with aiosqlite.connect(db_file) as db:
        await db.execute("CREATE TABLE u(id INTEGER PRIMARY KEY, name TEXT)")
        await db.execute("INSERT INTO u(name) VALUES ('a'), ('b'), ('c')")
        await db.commit()
    ds = _DS(db_type="sqlite", database_name=db_file)
    result = await run_db_query(
        ds, "SELECT id, name FROM u ORDER BY id", timeout_ms=5000, max_rows=2
    )
    assert result["row_count"] == 2  # max_rows 生效
    assert result["rows"][0]["name"] == "a"


async def test_sqlite_still_gated_write():
    ds = _DS(db_type="sqlite", database_name=":memory:")
    with pytest.raises(AppError):
        await run_db_query(ds, "DROP TABLE t", timeout_ms=2000, max_rows=10)


async def test_sqlite_binds_driver_escaped(tmp_path):
    import aiosqlite

    db_file = str(tmp_path / "b.db")
    async with aiosqlite.connect(db_file) as db:
        await db.execute("CREATE TABLE u(id INTEGER PRIMARY KEY, name TEXT)")
        await db.execute("INSERT INTO u(name) VALUES ('a'), ('b')")
        await db.commit()
    ds = _DS(db_type="sqlite", database_name=db_file)
    result = await run_db_query(
        ds,
        "SELECT name FROM u WHERE name = :request.query.name",
        timeout_ms=5000,
        max_rows=10,
        binds={"query": {"name": "a"}},
    )
    assert result == {"rows": [{"name": "a"}], "row_count": 1}


# ---------------------------------------------------------------------------
# postgres（无服务时跳过并标 defer）
# ---------------------------------------------------------------------------


async def _pg_available() -> bool:
    try:
        import asyncpg  # noqa: PLC0415
    except ImportError:
        return False
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(
                host="127.0.0.1", port=5432, user="postgres",
                password="postgres", database="postgres", timeout=2,
            ),
            timeout=3,
        )
    except Exception:  # noqa: BLE001 —— 无服务/认证失败都视为不可用
        return False
    try:
        await conn.close()
    except Exception:  # noqa: BLE001
        pass
    return True


async def test_postgres_live_or_defer():
    if not await _pg_available():
        pytest.skip("defer: 无 postgres 服务（本地/CI 未起 pg），待环境就绪后补跑实执行")
    ds = _DS(
        db_type="postgres", host="127.0.0.1", port=5432,
        database_name="postgres", username="postgres", password_enc="x",
    )
    # password_enc 是替身占位，真实连接前替换为明文等价物：
    from app.services.secret_box import encrypt_secret  # noqa: PLC0415

    ds.password_enc = encrypt_secret("postgres")
    result = await run_db_query(ds, "SELECT 1 AS ok", timeout_ms=5000, max_rows=10)
    assert result == {"rows": [{"ok": 1}], "row_count": 1}


async def test_postgres_driver_missing_hint():
    try:
        import asyncpg  # noqa: PLC0415, F401
    except ImportError:
        ds = _DS(db_type="postgres", host="127.0.0.1", port=5432,
                 database_name="pg", username="u", password_enc="x")
        with pytest.raises(AppError) as ei:
            await run_db_query(ds, "SELECT 1", timeout_ms=2000, max_rows=10)
        assert ei.value.status == 400
        assert "asyncpg" in ei.value.message
    else:
        pytest.skip("asyncpg 已安装，缺驱动提示分支不适用")


# ---------------------------------------------------------------------------
# 闸门方言适配：语义不变 + $1 兼容
# ---------------------------------------------------------------------------


def test_gate_allows_postgres_dollar_placeholders():
    # postgres 绑定占位 $1 必须能过闸门（绑定走驱动转义，永不拼接）
    assert validate_readonly_sql("SELECT * FROM t WHERE id = $1")
    assert validate_readonly_sql("SELECT * FROM t WHERE a = $1 AND b = $2")


def test_gate_still_single_select_with_cte():
    assert validate_readonly_sql("WITH c AS (SELECT 1 AS n) SELECT n FROM c")


# ---------------------------------------------------------------------------
# 绑定占位方言
# ---------------------------------------------------------------------------


def test_bind_mysql_named_style_unchanged():
    sql, params = bind_sql_params(
        "SELECT * FROM t WHERE id = :request.query.id",
        {"query": {"id": 5}},
    )
    assert sql == "SELECT * FROM t WHERE id = %(rb0)s"
    assert params == {"rb0": 5}


def test_bind_postgres_dollar_style():
    sql, params = bind_sql_params(
        "SELECT * FROM t WHERE id = :request.query.id AND n = :request.query.n",
        {"query": {"id": 5, "n": "x"}},
        "postgres",
    )
    assert sql == "SELECT * FROM t WHERE id = $1 AND n = $2"
    assert params == [5, "x"]


def test_bind_sqlite_named_style():
    sql, params = bind_sql_params(
        "SELECT * FROM t WHERE id = :request.query.id",
        {"query": {"id": 5}},
        "sqlite",
    )
    assert sql == "SELECT * FROM t WHERE id = :rb0"
    assert params == {"rb0": 5}


def test_bind_unknown_dialect_400():
    with pytest.raises(AppError):
        bind_sql_params("SELECT :request.query.id", {"query": {"id": 1}}, "oracle")


# ---------------------------------------------------------------------------
# CRUD：db_type 白名单 + port 按类型默认
# ---------------------------------------------------------------------------


def _bearer(username: str) -> dict:
    from app.security import create_access_token  # noqa: PLC0415

    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, code: str):
    from app.models.project import Project  # noqa: PLC0415
    from app.models.user import User  # noqa: PLC0415
    from app.security import hash_password  # noqa: PLC0415

    u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


def _client():
    from app.main import app  # noqa: PLC0415

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _ds_payload(**over):
    base = {
        "name": "库",
        "host": "127.0.0.1",
        "database_name": "db",
        "username": "u",
        "password": "p",
    }
    base.update(over)
    return base


async def test_create_mysql_defaults_unchanged(session):
    _, p = await _seed(session, "dst-mysql")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"), json=_ds_payload(),
        )
    assert r.status_code == 201, r.text
    assert r.json()["db_type"] == "mysql"
    assert r.json()["port"] == 3306


async def test_create_postgres_defaults_port_5432(session):
    _, p = await _seed(session, "dst-pg")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"), json=_ds_payload(db_type="postgres"),
        )
    assert r.status_code == 201, r.text
    assert r.json()["db_type"] == "postgres"
    assert r.json()["port"] == 5432


async def test_create_sqlite_port_nullable(session):
    _, p = await _seed(session, "dst-lite")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"),
            json=_ds_payload(db_type="sqlite", database_name=":memory:"),
        )
    assert r.status_code == 201, r.text
    assert r.json()["db_type"] == "sqlite"
    assert r.json()["port"] is None


async def test_create_unknown_db_type_400_with_list(session):
    _, p = await _seed(session, "dst-oracle")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"), json=_ds_payload(db_type="oracle"),
        )
    assert r.status_code == 400, r.text
    for t in ("mysql", "postgres", "sqlite"):
        assert t in r.text
