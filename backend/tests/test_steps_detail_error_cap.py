"""Unit C: steps_detail error is category+code or a bounded AppError message."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AppError, ErrorCode
from app.services import step_runner as sr

SECRET = "SyntheticDetailSecret_c51"
PATH = "/tmp/SyntheticDetailPath_c52"
CLASS = "SyntheticDetailLeak_c53"


class SyntheticDetailLeak_c53(RuntimeError):
    pass


def _op(name="plain-op"):
    return SimpleNamespace(
        op_type="db_query", name=name, sql_text="SELECT 1", id=21, timeout_ms=1000,
    )


async def _details(monkeypatch, exc: Exception):
    async def boom(*_a, **_k):
        raise exc

    monkeypatch.setattr(sr, "execute_operation", boom)
    _bank, _writes, details = await sr.execute_steps_detailed(
        [(_op(), None)], [{"required": False}],
    )
    assert len(details) == 1
    return details[0]


@pytest.mark.asyncio
async def test_non_apperror_is_category_and_stable_code(monkeypatch):
    exc = SyntheticDetailLeak_c53(f"{SECRET} path={PATH}")
    entry = await _details(monkeypatch, exc)
    assert entry["error"] == "error_type=unknown code=step_unexpected_error"
    assert SECRET not in entry["error"] and CLASS not in entry["error"]
    assert PATH not in entry["error"]


@pytest.mark.asyncio
async def test_long_apperror_message_is_truncated_to_500(monkeypatch):
    message = SECRET + "x" * 600
    entry = await _details(
        monkeypatch, AppError(ErrorCode.BAD_REQUEST, message),
    )
    assert len(entry["error"]) == 500
    assert entry["error"].startswith(SECRET)


@pytest.mark.asyncio
async def test_short_apperror_message_is_unchanged(monkeypatch):
    entry = await _details(
        monkeypatch, AppError(ErrorCode.BAD_REQUEST, "short reason"),
    )
    assert entry["error"] == "short reason"


@pytest.mark.asyncio
async def test_chinese_apperror_message_truncated_preserves_text(monkeypatch):
    message = "中文原因：" + "测" * 800
    entry = await _details(
        monkeypatch, AppError(ErrorCode.BAD_REQUEST, message),
    )
    assert len(entry["error"]) == 500
    assert entry["error"].startswith("中文原因：")
