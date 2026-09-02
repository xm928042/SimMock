"""http_fns SSRF 私网判定单测：验证保留/文档/CGNAT 网段均被阻断。

直接测 _is_private / _safe_url，覆盖先前缺口（0.0.0.0/8、100.64.0.0/10、
文档段 192.0.2.0/24 等），防回归。
"""

from __future__ import annotations

import pytest

from app.template.functions.http_fns import _is_private, _safe_url, http_request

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


def test_http_request_pins_ip_and_keeps_host(monkeypatch):
    """明文 http 域名请求应直连已判定 IP 并保留原域名 Host 头 → 消除 DNS 重绑。"""
    import socket
    from unittest import mock

    monkeypatch.setattr("app.template.functions.http_fns.socket.gethostbyname",
                        lambda h: "8.8.8.8")
    with mock.patch("app.template.functions.http_fns.httpx.Client") as MC:
        client = MC.return_value.__enter__.return_value
        http_request("GET", "http://example.com:8080/api?x=1", timeout=1)
    called = client.request.call_args
    assert called is not None
    url, hdrs = called.args[1], called.kwargs.get("headers", {})
    assert url == "http://8.8.8.8:8080/api?x=1"
    assert hdrs.get("Host") == "example.com:8080"


def test_http_request_rejects_ip_rebound_to_private(monkeypatch):
    """重绑：二次解析落到私网（如 192.168.1.1）必须拒绝请求（None）。"""
    from unittest import mock

    monkeypatch.setattr("app.template.functions.http_fns._is_private", lambda ip: True)
    with mock.patch("app.template.functions.http_fns.httpx.Client") as MC:
        result = http_request("GET", "http://example.com:8080/x", timeout=1)
    assert result is None
    MC.assert_not_called()