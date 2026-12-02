"""Datasource failure WARN logs: field allow-list, never SQL/binds/exc text.

The client-facing AppError contract is unchanged.  Only the log record is
narrowed to stable operational fields so a driver error cannot echo SQL or
bound values into the log pipeline.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.errors import AppError, ErrorCode
from app.services import step_runner as sr

SQL_SENTINEL = "SECRET_SQL_SENTINEL"
BIND_SENTINEL = "SECRET_BIND_SENTINEL"
EXC_SENTINEL = "SECRET_EXC_SENTINEL"
HOST_SENTINEL = "host-secret.invalid"
DB_SENTINEL = "db_secret_name"


class _DS(SimpleNamespace):
    id = 42
    db_type = "mysql"
    host = HOST_SENTINEL
    port = 3306
    database_name = DB_SENTINEL
    username = "user"
    password_enc = ""

    def __init__(self, db_type: str) -> None:
        super().__init__(db_type=db_type)


@contextmanager
def _capture_warnings():
    logger = logging.getLogger("app.services.step_runner")
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(levelname)s|%(message)s"))
    old_level, old_propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    logger.propagate = False
    try:
        yield buf
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate


def _fields(text: str, *, dialect: str, stage: str, error_type: str, code: str) -> None:
    assert "datasource_id=42" in text, text
    assert f"dialect={dialect}" in text, text
    assert f"stage={stage}" in text, text
    assert re.search(r"elapsed_ms=\d+", text), text
    assert f"error_type={error_type}" in text, text
    assert f"code={code}" in text, text
    for leaked in (
        SQL_SENTINEL, BIND_SENTINEL, EXC_SENTINEL,
        "SELECT", HOST_SENTINEL, DB_SENTINEL,
    ):
        assert leaked not in text, (leaked, text)


class _Cursor:
    description = [("id",), ("name",)]
    rowcount = 1

    def __init__(self, failure: str | None) -> None:
        self.failure = failure

    async def execute(self, sql, params=None):
        if self.failure == "timeout":
            raise asyncio.TimeoutError()
        if self.failure == "error":
            raise RuntimeError(
                f"{EXC_SENTINEL} sql={sql} binds={params}"
            )

    async def fetchmany(self, count):
        return [(1, "ok")]


class _MySQLConn:
    def __init__(self, failure: str | None) -> None:
        self.failure = failure
        self.closed = False

    async def cursor(self):
        return _Cursor(self.failure)

    def close(self):
        self.closed = True


class _PGConn:
    def __init__(self, failure: str | None) -> None:
        self.failure = failure
        self.closed = False

    async def fetch(self, sql, *args, timeout=None):
        if self.failure == "timeout":
            raise asyncio.TimeoutError()
        if self.failure == "error":
            raise RuntimeError(f"{EXC_SENTINEL} sql={sql} binds={args}")
        return [{"id": 1, "name": "ok"}]

    async def close(self):
        self.closed = True


async def _run_mysql(monkeypatch, failure: str | None) -> dict:
    async def _connect(**_kwargs):
        if failure == "connect_timeout":
            raise asyncio.TimeoutError()
        if failure == "connect_error":
            raise RuntimeError(f"{EXC_SENTINEL} at {HOST_SENTINEL}/{DB_SENTINEL}")
        return _MySQLConn(failure)

    monkeypatch.setattr("aiomysql.connect", _connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _value: "pw")
    ds = _DS("mysql")
    return await sr._run_mysql_query(
        ds, f"SELECT {SQL_SENTINEL} FROM t WHERE x=:request.query.x",
        {"x": BIND_SENTINEL}, 1000, 10,
    )


async def _run_pg(monkeypatch, failure: str | None) -> dict:
    async def _connect(**_kwargs):
        if failure == "connect_timeout":
            raise asyncio.TimeoutError()
        if failure == "connect_error":
            raise RuntimeError(f"{EXC_SENTINEL} at {HOST_SENTINEL}/{DB_SENTINEL}")
        return _PGConn(failure)

    monkeypatch.setattr("asyncpg.connect", _connect)
    monkeypatch.setattr(sr, "decrypt_secret", lambda _value: "pw")
    ds = _DS("postgresql")
    return await sr._run_pg_query(
        ds, f"SELECT {SQL_SENTINEL} FROM t WHERE x=$1",
        [BIND_SENTINEL], 1000, 10,
    )


_RUNNERS = {"mysql": _run_mysql, "postgresql": _run_pg}


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["mysql", "postgresql"])
@pytest.mark.parametrize("failure,stage,error_type,code,message_key,message", [
    ("connect_timeout", "connect_timeout", "timeout",
     "errors.step.connectTimeout", "errors.step.connectTimeout", "连接数据源超时"),
    ("connect_error", "connect", "unknown",
     "errors.step.datasourceConnectFailed",
     "errors.step.datasourceConnectFailed", "数据源连接失败"),
    ("timeout", "query_timeout", "timeout",
     "errors.step.queryTimeoutHint", "errors.step.queryTimeoutHint", "查询超时"),
    ("error", "query_execute", "unknown",
     "errors.step.queryFailed", "errors.step.queryFailed", "查询执行失败"),
])
async def test_failure_warn_is_field_allowlisted_and_client_error_is_unchanged(
    monkeypatch, dialect, failure, stage, error_type, code, message_key, message,
):
    with _capture_warnings() as buf:
        with pytest.raises(AppError) as ei:
            await _RUNNERS[dialect](monkeypatch, failure)
    err = ei.value
    assert err.status == 400
    assert err.code_enum is ErrorCode.BAD_REQUEST
    assert err.key == message_key
    assert message in err.message
    for leaked in (SQL_SENTINEL, BIND_SENTINEL, EXC_SENTINEL, HOST_SENTINEL, DB_SENTINEL):
        assert leaked not in err.message
    text = buf.getvalue()
    _fields(text, dialect=dialect, stage=stage, error_type=error_type, code=code)


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["mysql", "postgresql"])
async def test_non_failure_path_logs_no_warning(monkeypatch, dialect):
    with _capture_warnings() as buf:
        result = await _RUNNERS[dialect](monkeypatch, None)
    assert result == {"rows": [{"id": 1, "name": "ok"}], "row_count": 1}
    assert buf.getvalue() == ""
