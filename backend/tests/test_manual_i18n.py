"""手册按语言取文件（P4 §7）：`?lang` / `Accept-Language` / 回退 / Vary / 缓存。

这些用例**不碰数据库**，但会 import 路由模块（它拉了 app.db 的依赖），
所以跟其它路由测试一样跑在正常 conftest 下。
"""
from __future__ import annotations

import os

import pytest
from starlette.requests import Request
from starlette.responses import Response

from app.routers import template_tools as tt


def _req(accept: str | None = None) -> Request:
    headers = [(b"accept-language", accept.encode())] if accept else []
    return Request({"type": "http", "method": "GET", "path": "/manual", "headers": headers})


async def _call(lang: str | None, accept: str | None = None) -> tuple[dict, Response]:
    resp = Response()
    body = await tt.manual(_req(accept), resp, lang)
    return body, resp


# ---------------- 语言解析 ----------------

@pytest.mark.parametrize(
    "lang, accept, want",
    [
        ("en", None, "en"),
        ("EN-us", None, "en"),
        ("zh", None, "zh-CN"),
        ("zh-TW", None, "zh-CN"),
        (None, "en-US,en;q=0.9", "en"),
        (None, "zh-CN,zh;q=0.9,en;q=0.8", "zh-CN"),
        (None, None, "zh-CN"),
        # ?lang 传了不认识的值 → 按头部走，不猜
        ("fr", "en", "en"),
        ("fr", None, "zh-CN"),
        ("", None, "zh-CN"),
    ],
)
def test_requested_locale(lang, accept, want):
    assert tt._requested_locale(lang, accept) == want


# ---------------- 回退与占位 ----------------

def test_english_falls_back_to_chinese_when_file_missing(tmp_path, monkeypatch):
    (tmp_path / "user-manual.md").write_text("# 用户手册\n\n正文\n", encoding="utf-8")
    monkeypatch.setattr(tt, "_manual_candidates", lambda name: [tmp_path / name])
    monkeypatch.setattr(tt, "_MANUAL_CACHE", {})
    text, served = tt._manual_text("en")
    assert served == "zh-CN", "英文文件缺失时必须如实报告实际语言，别让前端以为切成功了"
    assert text.startswith("# 用户手册")


def test_placeholder_follows_requested_language(tmp_path, monkeypatch):
    monkeypatch.setattr(tt, "_manual_candidates", lambda name: [tmp_path / name])
    monkeypatch.setattr(tt, "_MANUAL_CACHE", {})
    en_text, en_lang = tt._manual_text("en")
    assert en_lang == "zh-CN"
    assert en_text.startswith("# User Manual"), "英文界面掉落中文占位（设计 §7）"
    zh_text, _ = tt._manual_text("zh-CN")
    assert zh_text.startswith("# 用户手册")


def test_english_file_is_preferred_when_present(tmp_path, monkeypatch):
    (tmp_path / "user-manual.md").write_text("# 用户手册\n", encoding="utf-8")
    (tmp_path / "user-manual.en.md").write_text("# User Manual\n", encoding="utf-8")
    monkeypatch.setattr(tt, "_manual_candidates", lambda name: [tmp_path / name])
    monkeypatch.setattr(tt, "_MANUAL_CACHE", {})
    text, served = tt._manual_text("en")
    assert (served, text) == ("en", "# User Manual\n")


def test_cache_invalidates_per_file_by_mtime(tmp_path, monkeypatch):
    en = tmp_path / "user-manual.en.md"
    en.write_text("# User Manual\n", encoding="utf-8")
    monkeypatch.setattr(tt, "_manual_candidates", lambda name: [tmp_path / name])
    monkeypatch.setattr(tt, "_MANUAL_CACHE", {})
    assert tt._manual_text("en")[0] == "# User Manual\n"
    en.write_text("# User Manual v2\n", encoding="utf-8")
    # 同一个秒内的写入可能 mtime 不变：显式推一秒，测的是"按 mtime 失效"而不是时钟精度
    os.utime(en, (en.stat().st_atime, en.stat().st_mtime + 1))
    assert tt._manual_text("en")[0] == "# User Manual v2\n"


# ---------------- 路由契约 ----------------

@pytest.mark.asyncio
async def test_manual_route_reports_lang_and_vary():
    body, resp = await _call("en")
    assert body["format"] == "markdown"
    assert body["lang"] in ("en", "zh-CN")
    assert isinstance(body["content"], str) and body["content"]
    assert resp.headers.get("vary") == "Accept-Language", (
        "同一 URL 的内容随 Accept-Language 变化，缺 Vary 会被缓存串味"
    )


@pytest.mark.asyncio
async def test_manual_route_default_stays_chinese():
    body, _ = await _call(None)
    assert body["lang"] == "zh-CN"
    assert body["content"].lstrip().startswith("# 用户手册")
