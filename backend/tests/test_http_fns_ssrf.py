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
    # 内嵌 IPv4：外层 IPv6 段看似公网，实际路由到私网
    ("::ffff:127.0.0.1", True),  # IPv4-mapped 回环
    ("::ffff:192.168.1.1", True),  # IPv4-mapped RFC1918
    ("64:ff9b::7f00:1", True),  # NAT64 → 127.0.0.1
    ("64:ff9b::c0a8:101", True),  # NAT64 → 192.168.1.1
    ("64:ff9b:1::7f00:1", True),  # NAT64 local-use → 127.0.0.1
    ("2002:7f00:1::1", True),  # 6to4 → 127.0.0.1
    ("2002:c0a8:101::1", True),  # 6to4 → 192.168.1.1
    ("2001:0000:4136:e378:8000:63bf:3fff:fdd2", True),  # Teredo → 192.0.2.45
]

PUBLIC_CASES = [
    ("8.8.8.8", False),
    ("1.1.1.1", False),
    ("114.114.114.114", False),
    ("::ffff:8.8.8.8", False),  # IPv4-mapped 公网
    ("64:ff9b::808:808", False),  # NAT64 → 8.8.8.8
    ("64:ff9b:1::808:808", False),  # NAT64 local-use → 8.8.8.8
    ("2002:808:808::1", False),  # 6to4 → 8.8.8.8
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


def _dns(monkeypatch, table, seen=None):
    """把 DNS 解析入口换成本地表：``{"host": "ip"}``，表外主机一律 gaierror。

    为什么必须有它：`_safe_url` 判私网靠 `gethostbyname` 的**实际返回值**，
    而那个值由运行环境的 DNS 决定。本机（及若干容器/代理网络）是通配解析器，
    连 RFC 6761 保留、永不解析的 `.invalid` 都回一个 `198.18.0.0/15` 地址——
    那个段在 `ipaddress` 里算私有，于是"公网域名"在某些机器上被判私网、
    在另一些机器上正常，测试结论随环境漂移。解析入口钉死后，
    判定的前提（解析成功/失败/落哪个段）由用例自己给，而不是去问 DNS。
    """
    import socket as _socket

    def _fake(host):
        if seen is not None:
            seen.append(host)
        if host not in table:
            raise _socket.gaierror(f"mock dns fail: {host}")
        return table[host]

    def _fake_getaddrinfo(host, port, *args, **kwargs):
        ip = _fake(host)
        family = _socket.AF_INET6 if ":" in ip else _socket.AF_INET
        return [(family, _socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    monkeypatch.setattr("app.template.functions.http_fns.socket.gethostbyname", _fake)
    monkeypatch.setattr("app.template.functions.http_fns.socket.getaddrinfo", _fake_getaddrinfo)


def test_safe_url_accepts_public_host(monkeypatch):
    """公网 host 直通 _safe_url：域名解析到公网段时不该被 SSRF 门拦下。

    原意图不变（公网 host 被接受），只把"解析到公网"这一前提从环境搬进用例：
    example.com 由桩解析到 8.8.8.8，不要求这台机器的真 DNS 恰好这么答。
    """
    seen: list[str] = []
    _dns(monkeypatch, {"example.com": "8.8.8.8"}, seen)
    assert _safe_url("http://example.com/x") is True
    assert "example.com" in seen, "判定必须真的走 DNS 解析口，否则本条恒绿"

    # 反向对照：同一个解析入口下落到保留段就必须拒——否则上面的"放行"可能
    # 来自"什么都不拦"（桩没生效 / 判定被写死成 True），钉不住被测行为
    _dns(monkeypatch, {"example.com": "198.18.0.1"})
    assert _safe_url("http://example.com/x") is False


def test_http_request_pins_ip_and_keeps_host(monkeypatch):
    """明文 http 域名请求应直连已判定 IP 并保留原域名 Host 头 → 消除 DNS 重绑。"""
    from unittest import mock

    monkeypatch.setattr("app.template.functions.http_fns.socket.gethostbyname",
                        lambda h: "8.8.8.8")
    monkeypatch.setattr("app.template.functions.http_fns._is_private", lambda h: False)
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


# 2026-10-13：此处原有 `needs_mysql` 守卫（同步短会话直读需要真实共享库，
# sqlite :memory: 跨连接不共享）。测试基线已是 MySQL 唯一方言，守卫恒真，
# 删掉让下面这条端到端用例真跑。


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

# ---------------------------------------------------------------------------
# 白名单判据本身：private_host_allowed（请求前）与 private_pin_allowed（钉 IP 复验）
#
# 抽这两个函数是因为「一处查白名单、另一处不查」已经真实发生过一次（明文 http
# 的钉 IP 路径），故语义要在这里钉死，任何一条路径改回自己写判据都会被这组抓住。
# ---------------------------------------------------------------------------

def _allow2(monkeypatch, entries, switch=True):
    monkeypatch.setattr("app.template.functions.http_fns.get_http_allowlist",
                        lambda: list(entries))
    monkeypatch.setattr("app.template.functions.http_fns.is_http_private_allowed",
                        lambda: switch)


def test_private_pin_allowed_switch_off_is_false_even_if_listed(monkeypatch):
    """总开关关：名单里写了也一律不放（开关是前置条件，不是并列条件）。"""
    from app.template.functions.http_fns import private_pin_allowed

    _allow2(monkeypatch, ["192.168.1.50"], switch=False)
    assert private_pin_allowed("192.168.1.50", "192.168.1.50") is False


def test_private_pin_allowed_switch_on_but_empty_list_is_false(monkeypatch):
    """开了开关但名单为空：不放（None 与 [] 必须区分开）。"""
    from app.template.functions.http_fns import private_pin_allowed

    _allow2(monkeypatch, [], switch=True)
    assert private_pin_allowed("192.168.1.50", "192.168.1.50") is False


def test_private_pin_allowed_matches_pinned_ip_or_host(monkeypatch):
    """钉住的 IP 命中 / 原 host 命中，两者取或；都不命中则拒。

    三例刻意让「哪一侧命中」可分辨：例 1 只 ip 侧命中、例 2 只 host 侧命中
    （钉住的是另一个 IP）、例 3 两侧都不命中。
    """
    from app.template.functions.http_fns import private_pin_allowed

    # 逐 host 的 DNS 桩：否则「解析失败/解析到表外」这类例子里 host 侧会
    # 因为桩把一切都解析成同一个 IP 而意外命中（本测试第一版就栽在这）。
    _dns = {"hook.internal": "10.0.0.5"}
    monkeypatch.setattr("socket.gethostbyname",
                        lambda h: _dns.get(h, "10.9.9.9"))
    # 例 1：名单写 IP，钉住的正是它 → ip 侧命中
    _allow2(monkeypatch, ["10.0.0.5"])
    assert private_pin_allowed("10.0.0.5", "hook.internal") is True
    # 例 2：名单写域名，钉住的是别的 IP → ip 侧不中，host 侧中
    _allow2(monkeypatch, ["hook.internal"])
    assert private_pin_allowed("10.0.0.99", "hook.internal") is True
    # 例 3：两侧都不在名单里 → 拒
    _allow2(monkeypatch, ["10.0.0.5"])
    assert private_pin_allowed("10.0.0.99", "evil.internal") is False


def test_private_host_allowed_needs_switch_and_list(monkeypatch):
    """请求前那道判据：开关开 + host 命中，缺一不可。"""
    from app.template.functions.http_fns import private_host_allowed

    _allow2(monkeypatch, ["192.168.1.50"], switch=True)
    assert private_host_allowed("192.168.1.50") is True
    _allow2(monkeypatch, ["192.168.1.50"], switch=False)
    assert private_host_allowed("192.168.1.50") is False
    _allow2(monkeypatch, ["10.9.9.9"], switch=True)
    assert private_host_allowed("192.168.1.50") is False
