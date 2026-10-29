"""错误契约的纯逻辑断言（不碰数据库，可 `--noconftest` 单跑）。

对应 spec §6.2 / §5.8：
- `AppError` 新增 `key` / `params`，是**叠加层**：中文 `message` 不动。
- handler 只在有值时附加 `message_key` / `params` —— 未迁移的旧调用点
  响应形状必须与迁移前逐字节一致（否则前端拦截器的兜底会漂）。
- 500 兜底也带 `message_key`。
- `parse_accept_language` 是后端唯一语言入口。
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import AppError, ErrorCode, register_handlers
from app.i18n import DEFAULT, default_example_name, parse_accept_language


# ---------------------------------------------------------------------------
# AppError 形状
# ---------------------------------------------------------------------------


def test_apperror_defaults_keep_old_shape():
    e = AppError(ErrorCode.NOT_FOUND, "missing")
    assert e.key is None
    assert e.params is None


def test_apperror_carries_key_and_params():
    e = AppError(
        ErrorCode.BAD_REQUEST,
        "page_size 不能超过 100",
        key="errors.pagination.pageSizeMax",
        params={"max": 100},
    )
    assert e.key == "errors.pagination.pageSizeMax"
    assert e.params == {"max": 100}
    # 中文 message 逐字保留（keys 是叠加层，不是替换层）
    assert e.message == "page_size 不能超过 100"
    assert str(e) == "page_size 不能超过 100"


# ---------------------------------------------------------------------------
# handler 输出
# ---------------------------------------------------------------------------


def _client() -> TestClient:
    app = FastAPI()
    register_handlers(app)

    @app.get("/plain")
    def plain():
        raise AppError(ErrorCode.NOT_FOUND, "用户不存在")

    @app.get("/keyed")
    def keyed():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "page_size 不能超过 100",
            key="errors.pagination.pageSizeMax",
            params={"max": 100},
        )

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    return TestClient(app, raise_server_exceptions=False)


def test_response_without_key_is_byte_identical_to_before():
    r = _client().get("/plain")
    assert r.status_code == 404
    assert r.json() == {"error": "not_found", "message": "用户不存在"}
    assert set(r.json()) == {"error", "message"}


def test_response_with_key_adds_message_key_and_params():
    r = _client().get("/keyed")
    assert r.status_code == 400
    body = r.json()
    assert body["message"] == "page_size 不能超过 100"
    assert body["message_key"] == "errors.pagination.pageSizeMax"
    assert body["params"] == {"max": 100}


def test_unhandled_500_carries_internal_key():
    r = _client().get("/boom")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "internal_error"
    assert body["message_key"] == "errors.internal.unexpected"


# ---------------------------------------------------------------------------
# Accept-Language 解析
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "header,expected",
    [
        (None, DEFAULT),
        ("", DEFAULT),
        ("zh-CN", "zh-CN"),
        ("zh", "zh-CN"),
        ("zh-TW", "zh-CN"),            # 只有简体目录：变体统一落到 zh-CN
        ("en-US,en;q=0.9,zh;q=0.8", "en"),
        ("zh-CN,zh;q=0.9,en;q=0.8", "zh-CN"),
        ("fr-FR", DEFAULT),            # 不支持的语言 → 回退中文
        ("en;q=0", DEFAULT),           # q=0 是"明确不要"
        ("en;q=abc", DEFAULT),         # 坏 q 值 → 该条视作 q=0
        ("en;q=0.5,zh;q=0.5", "en"),   # 同级取先出现的
        ("  en  ", "en"),
    ],
)
def test_parse_accept_language(header, expected):
    assert parse_accept_language(header) == expected


def test_default_example_name_follows_locale():
    assert default_example_name("en") == "Untitled"
    assert default_example_name("zh-CN") == "默认响应"
