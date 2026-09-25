"""http_fns SSRF 私网判定单测：验证保留/文档/CGNAT 网段均被阻断。

直接测 _is_private / _safe_url，覆盖先前缺口（0.0.0.0/8、100.64.0.0/10、
文档段 192.0.2.0/24 等），防回归。
"""

from __future__ import annotations

import os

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


def test_safe_url_allows_allowlisted_private(monkeypatch):
    monkeypatch.setattr("app.template.functions.http_fns.get_http_allowlist",
                        lambda: ["192.168.1.50"])
    monkeypatch.setattr("app.template.functions.http_fns.is_http_private_allowed",
                        lambda: True)
    assert _safe_url("http://192.168.1.50:8080/hook") is True


def _allow(monkeypatch, entries, switch=True):
    """白名单门打桩：名单 + 总开关。"""
    monkeypatch.setattr("app.template.functions.http_fns.get_http_allowlist",
                        lambda: list(entries))
    monkeypatch.setattr("app.template.functions.http_fns.is_http_private_allowed",
                        lambda: switch)


def test_safe_url_denies_unlisted_private(monkeypatch):
    _allow(monkeypatch, ["10.9.9.9"])
    assert _safe_url("http://192.168.1.50:8080/hook") is False


def test_safe_url_denies_when_switch_off(monkeypatch):
    _allow(monkeypatch, ["192.168.1.50"], switch=False)
    assert _safe_url("http://192.168.1.50:8080/hook") is False


def test_safe_url_denies_empty_allowlist(monkeypatch):
    _allow(monkeypatch, [])
    assert _safe_url("http://192.168.1.50:8080/hook") is False


def test_safe_url_skips_illegal_entries(monkeypatch):
    """非法条目跳过不整单拒绝：混合名单仍放命中项；纯非法名单一个不放。"""
    _allow(monkeypatch, ["!!!not-an-entry!!!", "192.168.1.50"])
    assert _safe_url("http://192.168.1.50/hook") is True
    _allow(monkeypatch, ["!!!not-an-entry!!!"])
    assert _safe_url("http://192.168.1.50/hook") is False


def test_safe_url_cidr_hit_and_miss(monkeypatch):
    _allow(monkeypatch, ["192.168.1.0/24"])
    assert _safe_url("http://192.168.1.50:9000/hook") is True
    assert _safe_url("http://192.168.2.50/hook") is False


def test_safe_url_domain_entry_resolved(monkeypatch):
    """域名条目按解析后 IP 判定：条目/目标任一形态（域名/IP）同 IP 即命中。"""
    import socket as _socket
    table = {"hook.internal": "192.168.1.50", "other.internal": "192.168.2.9"}

    def _fake(h):
        if h in table:
            return table[h]
        raise _socket.gaierror("mock dns fail")

    monkeypatch.setattr("app.template.functions.http_fns.socket.gethostbyname", _fake)
    _allow(monkeypatch, ["hook.internal"])
    assert _safe_url("http://hook.internal/hook") is True
    assert _safe_url("http://192.168.1.50/hook") is True  # IP 形态命中域名条目
    assert _safe_url("http://other.internal/hook") is False


def test_safe_url_dns_failure_not_allowed(monkeypatch):
    """DNS 解析失败不放：host 不可解析时即使条目同名也不放（解析后 IP 判定）。"""
    import socket as _socket

    def _fail(h):
        raise _socket.gaierror("mock dns fail")

    monkeypatch.setattr("app.template.functions.http_fns.socket.gethostbyname", _fail)
    _allow(monkeypatch, ["gone.invalid"])
    assert _safe_url("http://gone.invalid/hook") is False
    _allow(monkeypatch, ["192.168.1.50"])
    assert _safe_url("http://gone.invalid/hook") is False


def test_safe_url_rejects_non_http_even_allowlisted(monkeypatch):
    """跨协议串扰：file/ftp 不因名单放行；无端口 http 正常放。"""
    _allow(monkeypatch, ["192.168.1.50"])
    assert _safe_url("file:///etc/passwd") is False
    assert _safe_url("ftp://192.168.1.50/x") is False
    assert _safe_url("http://192.168.1.50") is True


def test_safe_url_ipv6_allowlisted(monkeypatch):
    _allow(monkeypatch, ["::1"])
    assert _safe_url("http://[::1]:8080/health") is True
    _allow(monkeypatch, ["2001:db8::/32"])
    assert _safe_url("http://[2001:db8::5]/x") is True
    assert _safe_url("http://[::1]:8080/health") is False


def test_parse_allowlist_strict_and_tolerant():
    from app.template.functions.http_fns import _parse_allowlist, _parse_allowlist_tolerant
    assert _parse_allowlist("192.168.1.50， 10.0.0.0/8 ,,Hook.Internal ") == [
        "192.168.1.50", "10.0.0.0/8", "hook.internal"]
    assert _parse_allowlist("") == []
    with pytest.raises(ValueError):
        _parse_allowlist("192.168.1.50, nope!!!")
    assert _parse_allowlist_tolerant("192.168.1.50, nope!!!,") == ["192.168.1.50"]
    assert _parse_allowlist_tolerant("") == []


def test_http_request_allows_allowlisted_private_http(monkeypatch):
    """明文 http 白名单命中：钉 IP 后仍放行并保留原域名 Host 头。"""
    from unittest import mock

    from app.template.functions import http_fns

    _allow(monkeypatch, ["192.168.1.50"])
    monkeypatch.setattr(http_fns.socket, "gethostbyname", lambda h: "192.168.1.50")
    with mock.patch("app.template.functions.http_fns.httpx.Client") as MC:
        client = MC.return_value.__enter__.return_value
        client.request.return_value = mock.Mock(status_code=200, headers={}, text="ok")
        result = http_request("GET", "http://192.168.1.50:8080/hook", timeout=1)
    assert result is not None and result["status"] == 200
    called = client.request.call_args
    assert called.args[1] == "http://192.168.1.50:8080/hook"
    assert called.kwargs.get("headers", {}).get("Host") == "192.168.1.50:8080"


def test_http_request_rejects_rebound_to_unlisted(monkeypatch):
    """门已过但钉住 IP 重绑到表外私网：复验拦截，不建连。"""
    from unittest import mock

    monkeypatch.setattr("app.template.functions.http_fns._safe_url", lambda url: True)
    monkeypatch.setattr(
        "app.template.functions.http_fns.socket.gethostbyname", lambda h: "192.168.9.9")
    _allow(monkeypatch, ["192.168.1.50"])
    with mock.patch("app.template.functions.http_fns.httpx.Client") as MC:
        result = http_request("GET", "http://hook.internal:8080/x", timeout=1)
    assert result is None
    MC.assert_not_called()


def test_http_request_allows_rebound_within_allowlisted_cidr(monkeypatch):
    """钉住 IP 落在名单网段内：放行。"""
    from unittest import mock

    monkeypatch.setattr("app.template.functions.http_fns._safe_url", lambda url: True)
    monkeypatch.setattr(
        "app.template.functions.http_fns.socket.gethostbyname", lambda h: "192.168.9.9")
    _allow(monkeypatch, ["192.168.0.0/16"])
    with mock.patch("app.template.functions.http_fns.httpx.Client") as MC:
        client = MC.return_value.__enter__.return_value
        client.request.return_value = mock.Mock(status_code=200, headers={}, text="ok")
        result = http_request("GET", "http://hook.internal:8080/x", timeout=1)
    assert result is not None and result["status"] == 200


# 同步短会话直读需真实共享库：sqlite :memory: 跨连接不共享，只在 MySQL 下跑
needs_mysql = pytest.mark.skipif(
    os.environ.get("MOCKAPI_DB_URL", "").startswith("mysql") is False,
    reason="同步短会话直读需 MySQL（sqlite :memory: 跨连接不共享）",
)


@needs_mysql
async def test_sync_readers_end_to_end(session, monkeypatch):
    """同步短会话直读库：开关与名单落库后，未打补丁的原函数读到真实值。"""
    from app.config import get_settings as _gs
    from app.services.system_settings import set_setting
    from app.template.functions.http_fns import get_http_allowlist, is_http_private_allowed

    monkeypatch.delenv("MOCKAPI_HTTP_ALLOW_PRIVATE", raising=False)
    monkeypatch.delenv("MOCKAPI_HTTP_ALLOWLIST", raising=False)
    _gs.cache_clear()
    try:
        assert is_http_private_allowed() is False
        assert get_http_allowlist() == []
        await set_setting(session, "http_allow_private", "true", None)
        await set_setting(session, "http_allowlist", "192.168.1.50", None)
        assert is_http_private_allowed() is True
        assert get_http_allowlist() == ["192.168.1.50"]
    finally:
        _gs.cache_clear()
        # 同步引擎池持有 MySQL 连接会挡住后续测试的 DDL：主动释放
        from app.template.functions import http_fns as _hf

        eng, _hf._sync_engine = _hf._sync_engine, None
        if eng is not None:
            eng.dispose()