"""Unit D: bank HTTP failures expose a generic bilingual message + stable key only."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx

import pytest

from app.errors import AppError
from app.services import step_runner as sr
from tests.test_step_runner_datasource_failure_logs import _capture_warnings

SECRET = "SyntheticUrlSecret_d61"
CLASS = "SyntheticHttpLeak_d62"
URL = f"http://user:pass@example.com/p?token={SECRET}"


class SyntheticHttpLeak_d62(Exception):
    pass


class _Client:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def request(self, **_kwargs):
        raise self.exc


def _op():
    return SimpleNamespace(
        id=31, name="synthetic-op", http_method="GET", http_url=URL,
        http_headers={}, http_body_format="raw",
    )


def _raise(monkeypatch, exc: Exception) -> AppError:
    monkeypatch.setattr(
        sr, "assert_url_allowed",
        lambda _u: ("93.184.216.34", "example.com", 80, "http"),
    )
    # Plain-http execution pins the resolved IP before httpx; keep that path
    # deterministic without a real DNS lookup.
    monkeypatch.setattr("socket.gethostbyname", lambda _host: "93.184.216.34")
    monkeypatch.setattr(sr, "apply_body_kwargs", lambda p, m, h: ({}, h))
    monkeypatch.setattr("httpx.Client", lambda **_kw: _Client(exc))
    with _capture_warnings(), pytest.raises(AppError) as ei:
        sr._http_request_sync(_op(), 1.0, SimpleNamespace())
    return ei.value


def _no_internal_text(err: AppError, code: str) -> None:
    wire = json.dumps(
        {"message": err.message, "params": err.params,
         "message_en": getattr(err, "message_en", None)},
        ensure_ascii=False,
    )
    for leaked in (SECRET, CLASS, "user:pass", "example.com", "token="):
        assert leaked not in wire, wire
    assert err.params == {"p1": code}
    assert code in err.message


def test_http_error_generic_contract(monkeypatch):
    exc = type(CLASS, (httpx.HTTPError,), {})(f"failed: {URL}")
    err = _raise(monkeypatch, exc)
    assert err.key == "errors.step.httpRequestFailed"
    _no_internal_text(err, "http_request_failed")


def test_unexpected_http_error_generic_contract(monkeypatch):
    exc = SyntheticHttpLeak_d62(f"failed: {URL}")
    err = _raise(monkeypatch, exc)
    assert err.key == "errors.step.httpRequestError"
    _no_internal_text(err, "http_request_error")


def test_key_templates_are_bilingual_and_use_only_p1():
    from pathlib import Path

    here = Path(__file__).resolve().parents[1]
    catalog = json.loads(
        (here / "scripts/i18n/errors_map.json").read_text(encoding="utf-8")
    )["entries"]
    by_key = {e["key"]: e for e in catalog}
    for key, en_code in (
        ("errors.step.httpRequestFailed", "http_request_failed"),
        ("errors.step.httpRequestError", "http_request_error"),
    ):
        entry = by_key[key]
        assert entry["template"].count("{}") == 1, entry
        assert "{p2}" not in entry["template"], entry
        assert "{p1}" in entry["en"] and "{p2}" not in entry["en"], entry
        assert entry["en"] != entry["template"], entry
        assert "接口" not in entry["en"], entry
