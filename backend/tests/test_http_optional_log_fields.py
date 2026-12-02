"""Unit B: HTTP/optional-step failure logs expose only fixed identifiers/categories."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AppError, ErrorCode
from app.services import step_runner as sr
from tests.test_step_runner_datasource_failure_logs import _capture_warnings

SECRET = "SyntheticSecret_b41"
PATH = "/tmp/SyntheticPath_b42"
CLASS = "SyntheticLeak_b43"


class SyntheticLeak_b43(RuntimeError):
    pass


def _boom() -> Exception:
    return SyntheticLeak_b43(f"{SECRET} path={PATH}")


class _Client:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def request(self, **_kwargs):
        raise self.exc


def _http_op():
    return SimpleNamespace(
        id=11, name="synthetic-op", http_method="POST",
        http_url=f"https://user:{SECRET}@example.com/p?api_key={SECRET}",
        http_headers={"X": "1"}, http_body_format="raw",
    )


def _run_http(monkeypatch, exc: Exception) -> str:
    monkeypatch.setattr(
        sr, "assert_url_allowed",
        lambda _url: ("93.184.216.34", "example.com", 443, "https"),
    )
    monkeypatch.setattr(sr, "apply_body_kwargs", lambda plan, method, headers: ({}, headers))
    monkeypatch.setattr(
        "httpx.Client", lambda **_kw: _Client(exc),
    )
    with _capture_warnings() as buf, pytest.raises(AppError):
        sr._http_request_sync(_http_op(), 1.0, SimpleNamespace())
    return buf.getvalue()


@pytest.mark.asyncio
async def test_http_unknown_exception_has_no_traceback_or_text(monkeypatch):
    text = _run_http(monkeypatch, _boom())
    assert SECRET not in text and CLASS not in text and PATH not in text, text
    assert "Traceback" not in text
    assert "error_type=unknown" in text
    assert "code=errors.step.httpRequestError" in text
    assert "op='synthetic-op'(id=11)" in text
    assert "POST" in text and "example.com" in text


@pytest.mark.asyncio
async def test_http_client_error_uses_category_not_class_name(monkeypatch):
    import httpx

    exc = type("SyntheticLeakH_b44", (httpx.HTTPError,), {})(f"{SECRET}")
    text = _run_http(monkeypatch, exc)
    assert SECRET not in text and "SyntheticLeakH_b44" not in text, text
    assert "error_type=unknown" in text
    assert "code=errors.step.httpRequestFailed" in text


@pytest.mark.asyncio
async def test_optional_step_failure_logs_category_only(monkeypatch):
    op = SimpleNamespace(
        op_type="db_query", name="synthetic-op", sql_text="SELECT 1",
        id=12, timeout_ms=1000,
    )

    async def boom(*_a, **_k):
        raise _boom()

    monkeypatch.setattr(sr, "execute_operation", boom)
    with _capture_warnings() as buf:
        await sr.execute_steps_detailed([(op, None)], [{"required": False}])
    text = buf.getvalue()
    assert SECRET not in text and CLASS not in text and PATH not in text, text
    assert "error_type=unknown" in text
    assert "前置" in text


@pytest.mark.asyncio
async def test_optional_apperror_failure_does_not_log_message(monkeypatch):
    op = SimpleNamespace(
        op_type="db_query", name="plain-op", sql_text="SELECT 1",
        id=13, timeout_ms=1000,
    )

    async def boom(*_a, **_k):
        raise AppError(ErrorCode.BAD_REQUEST, f"{SECRET} at {PATH}")

    monkeypatch.setattr(sr, "execute_operation", boom)
    with _capture_warnings() as buf:
        await sr.execute_steps_detailed([(op, None)], [{"required": False}])
    text = buf.getvalue()
    assert SECRET not in text and PATH not in text, text
    assert "error_type=unknown" in text


def test_http_log_escapes_op_name_and_method(monkeypatch):
    monkeypatch.setattr(
        sr, "assert_url_allowed",
        lambda _u: ("93.184.216.34", "example.com", 443, "https"),
    )
    monkeypatch.setattr("socket.gethostbyname", lambda _h: "93.184.216.34")
    monkeypatch.setattr(sr, "apply_body_kwargs", lambda p, m, h: ({}, h))
    monkeypatch.setattr("httpx.Client", lambda **_kw: _Client(_boom()))
    op = SimpleNamespace(
        id=40, name="op\nINJECTED=1", http_method="POST\nX",
        http_url="https://example.com/x", http_headers={}, http_body_format="raw",
    )
    with _capture_warnings() as buf, pytest.raises(AppError):
        sr._http_request_sync(op, 1.0, SimpleNamespace())
    text = buf.getvalue()
    assert len(text.splitlines()) == 1, text
    assert "INJECTED" in text  # visible only inside the repr escape


@pytest.mark.asyncio
async def test_optional_failure_logs_stable_code(monkeypatch):
    op = SimpleNamespace(
        op_type="db_query", name="plain-op", sql_text="SELECT 1",
        id=41, timeout_ms=1000,
    )

    async def boom(*_a, **_k):
        raise _boom()

    monkeypatch.setattr(sr, "execute_operation", boom)
    with _capture_warnings() as buf:
        await sr.execute_steps_detailed([(op, None)], [{"required": False}])
    assert "code=step_unexpected_error" in buf.getvalue()

    async def app_err(*_a, **_k):
        raise AppError(ErrorCode.BAD_REQUEST, "plain", key="errors.step.queryFailed")

    monkeypatch.setattr(sr, "execute_operation", app_err)
    with _capture_warnings() as buf:
        await sr.execute_steps_detailed([(op, None)], [{"required": False}])
    assert "code='errors.step.queryFailed'" in buf.getvalue()


@pytest.mark.asyncio
async def test_required_step_failure_keeps_category_in_details(monkeypatch):
    op = SimpleNamespace(
        op_type="db_query", name="plain-op", sql_text="SELECT 1",
        id=42, timeout_ms=1000,
    )

    async def boom(*_a, **_k):
        raise _boom()

    monkeypatch.setattr(sr, "execute_operation", boom)
    details: list[dict] = []
    with pytest.raises(RuntimeError):
        await sr.execute_steps_detailed(
            [(op, None)], [{"required": True}], details=details,
        )
    assert details[0]["error"] == "error_type=unknown code=step_unexpected_error"


@pytest.mark.asyncio
async def test_optional_error_key_newline_cannot_forge_log_line(monkeypatch):
    op = SimpleNamespace(
        op_type="db_query", name="plain-op", sql_text="SELECT 1",
        id=43, timeout_ms=1000,
    )

    async def app_err(*_a, **_k):
        raise AppError(
            ErrorCode.BAD_REQUEST, "plain",
            key="errors.step.queryFailed\nINJECTED=1",
        )

    monkeypatch.setattr(sr, "execute_operation", app_err)
    with _capture_warnings() as buf:
        await sr.execute_steps_detailed([(op, None)], [{"required": False}])
    text = buf.getvalue()
    assert len(text.splitlines()) == 1, text
    assert "INJECTED" in text  # only visible inside the repr escape
