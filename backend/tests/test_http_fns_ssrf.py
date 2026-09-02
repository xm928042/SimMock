"""http_fns SSRF 私网判定单测：验证保留/文档/CGNAT 网段均被阻断。

直接测 _is_private / _safe_url，覆盖先前缺口（0.0.0.0/8、100.64.0.0/10、
文档段 192.0.2.0/24 等），防回归。
"""

from __future__ import annotations

import pytest

from app.template.functions.http_fns import _is_private, _safe_url

# (host, 预期 _is_private)
PRIVATE_CASES = [
    # RFC1918 / 回环 / link-local（原有）
    ("10.0.0.1", True),
    ("172.16.0.1", True),
    ("192.168.1.100", True),
    ("127.0.0.1", True),
    ("169.254.1.1", True),
    # 补齐段（本改动新增）
    ("0.0.0.5", True),  # 0.0.0.0/8 unspecified/local
    ("100.64.0.1", True),  # 100.64.0.0/10 CGNAT
    ("100.127.255.254", True),  # CGNAT 上界
    ("198.18.0.1", True),  # 基准测试段
    ("192.0.2.1", True),  # 文档 TEST-NET-1
    ("198.51.100.1", True),  # 文档 TEST-NET-2
    ("203.0.113.1", True),  # 文档 TEST-NET-3
    # IPv6
    ("::1", True),
    ("fe80::1", True),  # IPv6 link-local
    ("2001:db8::1", True),  # IPv6 文档段
]

PUBLIC_CASES = [
    ("8.8.8.8", False),
    ("1.1.1.1", False),
    ("114.114.114.114", False),
]


@pytest.mark.parametrize("host,expected", PRIVATE_CASES)
def test_is_private_blocks_reserved_nets(host: str, expected: bool):
    assert _is_private(host) is expected, f"{host} 应判定私网"


@pytest.mark.parametrize("host,expected", PUBLIC_CASES)
def test_is_private_allows_public(host: str, expected: bool):
    assert _is_private(host) is expected, f"{host} 应判定公网"


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1/x",
        "http://192.168.1.1/x",
        "http://100.64.0.5/x",
        "http://0.0.0.3/x",
        "http://[::1]:8080/health",
    ],
)
def test_safe_url_rejects_private(url: str):
    assert _safe_url(url) is False, f"{url} 应被 SSRF 拒绝"


def test_safe_url_rejects_non_http():
    assert _safe_url("file:///etc/passwd") is False
    assert _safe_url("ftp://10.0.0.1/") is False


def test_safe_url_accepts_public_host():
    assert _safe_url("http://example.com/x") is True