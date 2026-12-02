"""出站头值控制字符策略（2026-11-13 round2 P1-3 纯逻辑守卫）。

不碰 DB、不启 app：`--noconftest` 可跑。

判别力自证（反向改动会让哪条红）：
- 把 TAB 也禁掉 → `test_tab_is_the_only_allowed_c0` 红
- 漏掉 DEL → `test_full_c0_sweep_plus_del` 红
- 上界从 0x1F 改成 0x1E（或 inclusive/exclusive 漂移）
  → `test_boundary_0x20_is_allowed` 红（0x1F 会被误放行/0x20 会被误禁）
- 前端 POLICY 常量与前 / 后端判据不一致 → `test_frontend_policy_matches_backend` 红
"""

from __future__ import annotations

import re
from pathlib import Path

from app.services.http_header_policy import (
    HEADER_VALUE_POLICY,
    has_forbidden_header_value,
    is_forbidden_header_value_char,
)

FRONTEND_TS = (
    Path(__file__).resolve().parents[2] / "frontend/src/utils/tryResolve.ts"
)


def test_policy_constants() -> None:
    assert HEADER_VALUE_POLICY["tab_allowed"] is True
    assert HEADER_VALUE_POLICY["max_c0"] == 0x1F
    assert HEADER_VALUE_POLICY["del"] == 0x7F


def test_tab_is_the_only_allowed_c0() -> None:
    assert is_forbidden_header_value_char("\t") is False
    assert has_forbidden_header_value("a\tb") is False


def test_full_c0_sweep_plus_del() -> None:
    """0x00-0x1F 只放行 TAB；DEL 拒绝；其余可打印字符放行。"""
    for code in range(0x00, 0x20):
        ch = chr(code)
        expected = code != 0x09
        assert is_forbidden_header_value_char(ch) is expected, hex(code)
    assert is_forbidden_header_value_char("\x7f") is True
    assert has_forbidden_header_value("a\x7fb") is True


def test_boundary_0x20_is_allowed() -> None:
    """0x20（空格）是上界之后的第一字符：上界写成 < 0x20 或 <= 0x1E 都会红。"""
    assert is_forbidden_header_value_char(" ") is False
    assert is_forbidden_header_value_char("\x1f") is True


def test_crlf_injection_rejected() -> None:
    assert has_forbidden_header_value("x\r\nX-Admin: 1") is True
    assert has_forbidden_header_value("plain-token-123") is False
    assert has_forbidden_header_value("") is False


def test_frontend_policy_matches_backend() -> None:
    """前端常量是本模块的镜像 —— 两处数值必须一致（改一侧不改另一侧 → 红）。"""
    src = FRONTEND_TS.read_text(encoding="utf-8")
    max_c0 = re.search(r"maxC0:\s*(0x[0-9a-fA-F]+)", src)
    del_code = re.search(r"delCode:\s*(0x[0-9a-fA-F]+)", src)
    assert max_c0 is not None, "前端 HEADER_VALUE_POLICY 缺少 maxC0"
    assert del_code is not None, "前端 HEADER_VALUE_POLICY 缺少 delCode"
    assert int(max_c0.group(1), 16) == HEADER_VALUE_POLICY["max_c0"]
    assert int(del_code.group(1), 16) == HEADER_VALUE_POLICY["del"]
