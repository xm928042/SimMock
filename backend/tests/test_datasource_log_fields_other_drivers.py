"""Unit A: sqlite/redis/write-path failure WARN use the fixed field set only."""
from __future__ import annotations

import asyncio
import re

import pytest

from app.errors import AppError
from app.services import step_runner as sr
from tests.test_step_runner_datasource_failure_logs import _DS, _capture_warnings

SQL = "SyntheticSql_s31"
BINDS = "SyntheticBind_s32"
EXC_TEXT = "SyntheticExcText_s33"
PATH = "/tmp/SyntheticPath_s34.db"
HOST = "synthetic-host.invalid"
CMD_KEY = "SyntheticKey_s35"
CLASS_LEAK = "SyntheticLeak_s36"


class SyntheticLeak_s36(RuntimeError):
    pass


def _boom() -> Exception:
    return SyntheticLeak_s36(f"{EXC_TEXT} sql={SQL} binds={BINDS}")


class _SQLiteConn:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute(self, *_a, **_k):
        raise self.exc

    async def commit(self):
        raise self.exc

    async def fetchmany(self, _n):
        raise self.exc


def _ds(db_type: str, *, name: str | None = None) -> _DS:
    ds = _DS(db_type)
    ds.database_name = name if name is not None else PATH
    ds.host = HOST
    return ds


def _assert_fixed(text: str, *, dialect: str, stage: str, code: str, category: str):
    assert f"datasource_id={_ds('x').id}" in text, text
    assert f"dialect={dialect}" in text, text
    assert f"stage={stage}" in text, text
    assert re.search(r"elapsed_ms=\d+", text), text
    assert f"error_type={category}" in text, text
    assert f"code={code}" in text, text
    for leaked in (SQL, BINDS, EXC_TEXT, PATH, HOST, CLASS_LEAK, CMD_KEY):
        assert leaked not in text, (leaked, text)


@pytest.mark.asyncio
async def test_sqlite_write_failure_fields(monkeypatch):
    monkeypatch.setattr("aiosqlite.connect", lambda *_a, **_k: _SQLiteConn(_boom()))
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_sqlite_write(_ds("sqlite"), f"INSERT {SQL}", {"x": BINDS}, 1000)
    _assert_fixed(buf.getvalue(), dialect="sqlite", stage="write_execute",
                  code="errors.step.writeFailed", category="unknown")


@pytest.mark.asyncio
async def test_sqlite_query_failure_fields(monkeypatch):
    monkeypatch.setattr("aiosqlite.connect", lambda *_a, **_k: _SQLiteConn(_boom()))
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_sqlite_query(_ds("sqlite"), f"SELECT {SQL}", {"x": BINDS}, 1000, 10)
    _assert_fixed(buf.getvalue(), dialect="sqlite", stage="query_execute",
                  code="errors.step.queryFailed", category="unknown")


def test_sqlite_timeout_helper_fields():
    with _capture_warnings() as buf:
        sr._sqlite_timeout_error(
            _ds("sqlite").id, 0.1, 37, action="查询",
            stage="query_timeout", code="errors.step.queryTimeoutHint",
        )
    _assert_fixed(buf.getvalue(), dialect="sqlite", stage="query_timeout",
                  code="errors.step.queryTimeoutHint", category="timeout")


class _Redis:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def execute_command(self, *_a):
        raise self.exc

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_redis_failure_fields_keep_only_command_family(monkeypatch):
    monkeypatch.setattr("redis.asyncio.Redis", lambda **_k: _Redis(_boom()))
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr.run_redis_query(_ds("redis", name="0"), f"GET {CMD_KEY}", 1000, 10, _checked=True)
    text = buf.getvalue()
    _assert_fixed(text, dialect="redis", stage="query_execute",
                  code="errors.step.datasourceConnectFailed", category="unknown")
    assert "command=GET" in text


@pytest.mark.asyncio
async def test_redis_timeout_fields(monkeypatch):
    monkeypatch.setattr(
        "redis.asyncio.Redis", lambda **_k: _Redis(asyncio.TimeoutError()),
    )
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr.run_redis_query(_ds("redis", name="0"), f"GET {CMD_KEY}", 1000, 10, _checked=True)
    _assert_fixed(buf.getvalue(), dialect="redis", stage="query_timeout",
                  code="errors.step.queryTimeout", category="timeout")


class _MysqlCursor:
    async def execute(self, *_a):
        raise _boom()


class _MysqlConn:
    def close(self):
        pass

    async def cursor(self):
        return _MysqlCursor()


@pytest.mark.asyncio
async def test_mysql_write_failure_fields(monkeypatch):
    async def connect(**_kwargs):
        return _MysqlConn()

    monkeypatch.setattr("aiomysql.connect", connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _v: "pw")
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_mysql_write(_ds("mysql", name="db"), f"UPDATE {SQL}", {}, 1000)
    _assert_fixed(buf.getvalue(), dialect="mysql", stage="write_execute",
                  code="errors.step.writeFailed", category="unknown")


class _PgConn:
    async def execute(self, *_a, **_k):
        raise _boom()

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_pg_write_failure_fields(monkeypatch):
    async def connect(**_kwargs):
        return _PgConn()

    monkeypatch.setattr("asyncpg.connect", connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _v: "pw")
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_pg_write(_ds("postgresql", name="db"), f"UPDATE {SQL}", [], 1000)
    _assert_fixed(buf.getvalue(), dialect="postgresql", stage="write_execute",
                  code="errors.step.writeFailed", category="unknown")
