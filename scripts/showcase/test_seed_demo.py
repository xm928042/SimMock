import shutil
import tempfile
from pathlib import Path

import pytest

from seed_demo import (
    ApiError, find_by_code, order_template, run_bank_operation, sqlite_path_guard,
)
from showcase_spec import PROJECT_SPECS


@pytest.fixture()
def short_root():
    """macOS 的 pytest tmp_path 本身就可能超过 100 字符，这里用 /tmp 下的短路径。"""
    root = Path(tempfile.mkdtemp(prefix="spg-", dir="/tmp"))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_find_by_code_exact_match():
    projects = [{"id": 1, "code": "showcase-zh-orders"}, {"id": 2, "code": "showcase-en-orders"}]
    assert find_by_code(projects, "showcase-zh-orders")["id"] == 1
    assert find_by_code(projects, "showcase") is None


def test_order_template_has_repeat_if_and_vars():
    body = order_template(PROJECT_SPECS["zh"])
    assert "${repeat(5)}" in body
    assert '"$if"' in body
    assert "vars.interface.order_no" in body
    assert "vars.global.env_name" in body


def test_sqlite_path_guard_rejects_too_long_path(tmp_path):
    long_path = tmp_path / ("x" * 120) / "showcase.db"
    with pytest.raises(ValueError):
        sqlite_path_guard(long_path)


def test_sqlite_path_guard_allows_path_inside_data_dir(short_root):
    root = short_root / "sqlite-data"
    root.mkdir()
    guarded = sqlite_path_guard(root / "showcase.db", str(root))
    assert guarded == str((root / "showcase.db").resolve())


def test_sqlite_path_guard_rejects_path_outside_data_dir(short_root):
    root = short_root / "sqlite-data"
    elsewhere = short_root / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    with pytest.raises(ValueError, match="outside sqlite_data_dir"):
        sqlite_path_guard(elsewhere / "showcase.db", str(root))


class _FailingClient:
    def __init__(self, error):
        self.error = error

    def post(self, path, payload):
        raise self.error


class _OkClient:
    def __init__(self, body):
        self.body = body

    def post(self, path, payload):
        return self.body


def test_bank_run_captures_4xx_as_diagnosable_failure():
    client = _FailingClient(ApiError(403, "forbidden", "/run"))
    executed, error = run_bank_operation(client, project_id=1, op_id=2, api_id=3)
    assert executed is False
    assert "HTTP 403" in error
    assert "forbidden" in error


def test_bank_run_reraises_non_4xx():
    client = _FailingClient(ApiError(500, "boom", "/run"))
    with pytest.raises(ApiError):
        run_bank_operation(client, project_id=1, op_id=2, api_id=3)


def test_bank_run_rejects_empty_capture():
    client = _OkClient({"capture": {}})
    executed, error = run_bank_operation(client, project_id=1, op_id=2, api_id=3)
    assert executed is False
    assert "captured variables empty" in error


def test_bank_run_accepts_real_capture():
    client = _OkClient({"capture": {"order_no": "SO-1001", "order_status": "paid"}})
    executed, error = run_bank_operation(client, project_id=1, op_id=2, api_id=3)
    assert executed is True
    assert error is None
