"""Datasource WARN ``error_type`` must be a fixed category, never an arbitrary class name.

Synthetic exception classes carry a sentinel in their *name*; the old code echoed
``type(e).__name__`` into the log, so this file is RED before the mapping exists.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from app.errors import AppError
from app.services import step_runner as sr
from tests.test_step_runner_datasource_failure_logs import _DS, _capture_warnings

LEAK = "SyntheticLeak_c0ffee"


class SyntheticLeak_c0ffee(RuntimeError):
    """Its class name is the payload; the message text must never be used."""


def _pymysql_access_denied() -> Exception:
    cls = type("OperationalError", (RuntimeError,), {})
    return cls(1045, "Access denied for user 'x'")


def _asyncpg_insufficient_privilege() -> Exception:
    cls = type("InsufficientPrivilegeError", (RuntimeError,), {})
    err = cls("permission denied for table t")
    err.sqlstate = "42501"
    return err


class _MysqlCursor:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def execute(self, *_args, **_kwargs):
        raise self.exc

    async def fetchmany(self, _count):
        return []


class _MysqlConn:
    description = [("id",)]

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def cursor(self):
        return _MysqlCursor(self.exc)

    def close(self) -> None:
        pass


class _PgConn:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def fetch(self, *_args, **_kwargs):
        raise self.exc

    async def close(self) -> None:
        pass


async def _mysql_connect_error(monkeypatch, exc: Exception):
    async def connect(**_kwargs):
        raise exc

    monkeypatch.setattr("aiomysql.connect", connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _v: "pw")
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_mysql_query(_DS("mysql"), "SELECT 1", {}, 1000, 10)
    return buf.getvalue()


async def _mysql_query_error(monkeypatch, exc: Exception):
    async def connect(**_kwargs):
        return _MysqlConn(exc)

    monkeypatch.setattr("aiomysql.connect", connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _v: "pw")
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_mysql_query(_DS("mysql"), "SELECT 1", {}, 1000, 10)
    return buf.getvalue()


async def _pg_connect_error(monkeypatch, exc: Exception):
    async def connect(**_kwargs):
        raise exc

    monkeypatch.setattr("asyncpg.connect", connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _v: "pw")
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_pg_query(_DS("postgresql"), "SELECT 1", [], 1000, 10)
    return buf.getvalue()


async def _pg_query_error(monkeypatch, exc: Exception):
    async def connect(**_kwargs):
        return _PgConn(exc)

    monkeypatch.setattr("asyncpg.connect", connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _v: "pw")
    with _capture_warnings() as buf, pytest.raises(AppError):
        await sr._run_pg_query(_DS("postgresql"), "SELECT 1", [], 1000, 10)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_custom_class_name_never_reaches_the_log(monkeypatch):
    text = await _mysql_connect_error(monkeypatch, SyntheticLeak_c0ffee("boom"))
    assert LEAK not in text, text
    assert "error_type=unknown" in text, text
    assert "dialect=mysql" in text and "stage=connect" in text


@pytest.mark.parametrize("runner", [_mysql_connect_error, _pg_connect_error])
@pytest.mark.asyncio
async def test_known_stable_codes_map_to_fixed_categories(monkeypatch, runner):
    if runner is _pg_connect_error:
        text = await runner(monkeypatch, _asyncpg_insufficient_privilege())
        assert "error_type=permission" in text, text
        assert "InsufficientPrivilegeError" not in text
    else:
        text = await runner(monkeypatch, _pymysql_access_denied())
        assert "error_type=permission" in text, text
        # The class name is allowed to coincide with a known type, but the
        # category must be the stable decision, not the raw name.
        assert "error_type=OperationalError" not in text


@pytest.mark.asyncio
async def test_query_execution_error_uses_execution_category(monkeypatch):
    text = await _pg_query_error(monkeypatch, SyntheticLeak_c0ffee("boom"))
    assert LEAK not in text and "error_type=unknown" in text, text
    assert "stage=query_execute" in text


@pytest.mark.parametrize("runner,stage", [
    (_mysql_connect_error, "connect_timeout"),
    (_pg_query_error, "query_timeout"),
])
@pytest.mark.asyncio
async def test_real_timeouts_report_timeout_category(monkeypatch, runner, stage):
    # TimeoutError is classified by its stable type, not by text.
    text = await runner(monkeypatch, asyncio.TimeoutError())
    assert "error_type=timeout" in text, text
    assert re.search(rf"stage={stage}", text), text


def test_category_mapping_uses_stable_attributes_and_mro():
    import httpx
    import redis.exceptions as rexc

    from app.services.step_runner import _datasource_error_category as cat

    Op = type("OperationalError", (RuntimeError,), {})
    assert cat(Op(2003, "x")) == "connection"
    assert cat(Op("1045", "x")) == "permission"  # stringified errno

    class PlainErrno(RuntimeError):
        """非 OperationalError 的合成类：删 errno 表项后 MRO 兜不住。"""

    assert cat(PlainErrno(2003, "x")) == "connection"
    assert cat(PlainErrno("1045", "x")) == "permission"
    Pro = type("ProgrammingError", (RuntimeError,), {})
    assert cat(Pro(1064, "bad sql")) == "execution"
    assert cat(httpx.ConnectError("x")) == "connection"
    assert cat(httpx.ConnectTimeout("x")) == "timeout"

    class SubTimeout(TimeoutError):
        pass

    assert cat(SubTimeout()) == "timeout"
    assert cat(rexc.AuthenticationError("x")) == "permission"

    class Pathological(RuntimeError):
        @property
        def args(self):
            raise ValueError("boom")

    assert cat(Pathological()) == "unknown"


def test_classifier_re_raises_cancellation_instead_of_swallowing_it():
    import asyncio

    from app.services.step_runner import _datasource_error_category as cat

    class Cancelling(RuntimeError):
        @property
        def args(self):
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        cat(Cancelling())


def test_sqlite_error_codes_are_split_without_reading_text():
    """sqlite3 的 OperationalError 既可能是连接失败也可能是查询失败。

    分类只读稳定属性 ``sqlite_errorcode``（CPython 3.11+），绝不读
    ``str(exc)`` 的消息文本；无该属性的合成/旧异常仍按 MRO 兜底（defer）。
    """
    import sqlite3

    from app.services.step_runner import _datasource_error_category as cat

    try:
        sqlite3.connect(":memory:").execute("select * from missing_table")
    except sqlite3.Error as exc:
        assert getattr(exc, "sqlite_errorcode", None) == 1
        assert cat(exc) == "execution"

    try:
        sqlite3.connect("/nonexistent-dir-xyz/db.sqlite")
    except sqlite3.Error as exc:
        assert getattr(exc, "sqlite_errorcode", None) == 14
        assert cat(exc) == "connection"

    class SyntheticSqliteAuth(sqlite3.Error):
        pass

    auth = SyntheticSqliteAuth("x")
    auth.sqlite_errorcode = 23
    assert cat(auth) == "permission"

    class SyntheticSqliteOp(sqlite3.OperationalError):
        pass

    # 有 sqlite_errorcode 但未映射的资源态：固定 unknown，不能继续 MRO
    # 被 OperationalError 兜成 connection。
    for code in (5, 6, 13):
        exc = SyntheticSqliteOp("x")
        exc.sqlite_errorcode = code
        assert cat(exc) == "unknown"

    # 扩展码先取低 8 位归一：READONLY_CANTLOCK/RECOVERY 与 READONLY 同类。
    for code in (1032, 1544):
        exc = SyntheticSqliteOp("x")
        exc.sqlite_errorcode = code
        assert cat(exc) == "permission"
    # CONSTRAINT_UNIQUE 归一后仍走 execution。
    exc = SyntheticSqliteOp("x")
    exc.sqlite_errorcode = 2067
    assert cat(exc) == "execution"

    # 无 sqlite_errorcode 的合成/旧 Python 异常仍按 MRO（记录 defer）。
    assert cat(sqlite3.OperationalError("no such table")) == "connection"
