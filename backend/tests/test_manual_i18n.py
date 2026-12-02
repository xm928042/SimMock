"""手册按语言取文件（P4 §7）：`?lang` / `Accept-Language` / 回退 / Vary / 缓存。

这些用例**不碰数据库**，但会 import 路由模块（它拉了 app.db 的依赖），
所以跟其它路由测试一样跑在正常 conftest 下。
"""
from __future__ import annotations

import os
from pathlib import Path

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
        ("zh_CN", None, "zh-CN"),
        ("yue-HK", None, "zh-CN"),
        (None, "en-US,en;q=0.9", "en"),
        (None, "zh-CN,zh;q=0.9,en;q=0.8", "zh-CN"),
        (None, "ja-JP,zh-CN;q=0.9", "zh-CN"),
        (None, "ja-JP", "en"),
        (None, None, "en"),
        # ?lang 传了不认识的值 → 按头部走，不猜；无头部兜底 en
        ("fr", "zh-CN", "zh-CN"),
        ("fr", "en", "en"),
        ("fr", None, "en"),
        ("", None, "en"),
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
async def test_manual_route_default_falls_back_to_english():
    body, _ = await _call(None)
    assert body["lang"] == "en"
    assert body["content"].lstrip().startswith("# ")

@pytest.mark.asyncio
async def test_manual_route_accept_language_zh_returns_chinese():
    body, _ = await _call(None, "zh-CN")
    assert body["lang"] == "zh-CN"
    assert body["content"].lstrip().startswith("# 用户手册")


# ---------------- 打包与部署（P4 设计 §313） ----------------

ROOT = Path(__file__).resolve().parents[2]


def _dockerignore_rules() -> list[str]:
    p = ROOT / ".dockerignore"
    if not p.exists():
        return []
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def test_english_manual_is_shipped_in_the_image():
    """容器内必须拿得到英文手册，否则英文请求静默回退中文（设计 §313）。

    判据不是"文件存在"（那在本仓库里永远为真），而是**两件事同时成立**：
    Dockerfile 真的 COPY 了 docs，且 .dockerignore 没有把英文手册排除掉。
    只测文件存在的话，有人加一条 `docs/*.md` 排除规则时本测试照样绿，
    而线上英文界面已经掉回中文。
    """
    dockerfile = ROOT / "Dockerfile"
    assert dockerfile.exists(), "找不到 Dockerfile"
    copy_lines = [ln.strip() for ln in dockerfile.read_text(encoding="utf-8").splitlines()
                  if ln.strip().upper().startswith("COPY ") and " docs" in ln]
    assert copy_lines, "Dockerfile 没有 COPY docs —— 手册不会进镜像"

    rules = _dockerignore_rules()
    offenders = [
        r for r in rules
        if r.rstrip("/").endswith("user-manual.en.md")
        or (r.rstrip("/") == "docs")
        or r.startswith("docs/*")
    ]
    assert not offenders, f".dockerignore 排掉了英文手册：{offenders}"


def test_english_manual_exists_for_the_route():
    """接口回退链的最后一环：文件真的在仓库里。"""
    assert (ROOT / "docs" / "user-manual.en.md").exists(), "缺 docs/user-manual.en.md"
