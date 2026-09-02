"""HTTP 调用函数。

设计：
- 同步 httpx.Client，方便在同步模板里直接调用
- 默认超时 3 秒；用户可在调用时覆盖
- SSRF 黑名单：localhost、127.0.0.0/8、169.254.0.0/16、内网 RFC1918 段
- 失败统一返回 None（不抛异常），避免一个模板调用挂掉整个响应

返回结构：dict 形式 {status, headers, text, json}
- text 一定有
- json 仅当响应 Content-Type 是 application/json 且解析成功时存在，否则为 None
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

# SSRF 阻断的私/保留网段清单。除 RFC1918 / 回环 / link-local 外，补封：
# - 0.0.0.0/8            unspecified/local 源地址（可被利用探测）
# - 100.64.0.0/10        CGNAT 共享地址空间
# - 198.18.0.0/15        基准测试网段
# - 192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24  文档保留段
# - fe80::/10            IPv6 link-local
# - 2001:db8::/32        IPv6 文档段
_PRIVATE_NETS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("2001:db8::/32"),
]


def _is_private(host: str) -> bool:
    """解析 host 的 IP，落在私网/回环/保留段视为不安全。

    注：对域名执行 gethostbyname 判定私网后，httpx 建连时会再次独立
    DNS 解析——DNS 重绑（TOCTOU）攻击有极小窗口可绕过此判定；彻底消除
    需让 httpx 使用判定时的同一 IP（自定义 transport），属独立工程。
    """
    try:
        # 直接 IP 字面量
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.gethostbyname(host))
        except (socket.gaierror, ValueError):
            # DNS 查不到 → 当作不安全
            return True
    return any(ip in net for net in _PRIVATE_NETS)


def _safe_url(url: str) -> bool:
    """简单 SSRF 防护：只允许 http/https + 公网 host。"""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if not parsed.hostname:
        return False
    return not _is_private(parsed.hostname)


def _normalize(response: httpx.Response) -> dict[str, Any]:
    body_text = response.text
    body_json: Any = None
    ctype = response.headers.get("content-type", "")
    if "application/json" in ctype.lower():
        try:
            body_json = response.json()
        except Exception:
            body_json = None
    return {
        "status": response.status_code,
        "headers": dict(response.headers),
        "text": body_text,
        "json": body_json,
    }


def http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    data: Any = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """通用 HTTP 调用入口；任何异常一律返回 None。"""
    if not _safe_url(url):
        return None
    hdrs = dict(headers or {})
    eff_url = url
    parsed = urlparse(url)
    # 消除明文 http 场景的 DNS 重绑（TOCTOU）：先解析 host 复验公网，再直连
    # 该 IP 并保留原域名 Host 头。http 无 SNI/证书依赖，可安全钉住 IP；
    # https 保持 httpx 默认（重绑窗口由 TLS 证书校验兜底，另需 SNI 原域名）。
    if parsed.scheme == "http" and parsed.hostname:
        try:
            ip = socket.gethostbyname(parsed.hostname)
        except socket.gaierror:
            return None
        if _is_private(ip):
            return None
        netloc = ip if parsed.port is None else f"{ip}:{parsed.port}"
        eff_url = urlunparse(
            (
                parsed.scheme,
                netloc,
                parsed.path,
                parsed.params,
                parsed.query,
                parsed.fragment,
            )
        )
        hdrs.setdefault("Host", parsed.netloc)
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(
                method.upper(),
                eff_url,
                headers=hdrs,
                json=json_body,
                data=data,
            )
        return _normalize(response)
    except Exception:
        return None


def http_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    return http_request("GET", url, headers=headers, timeout=timeout)


def http_post(
    url: str,
    json: Any = None,
    data: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    return http_request(
        "POST", url, headers=headers, json_body=json, data=data, timeout=timeout
    )


def export() -> dict[str, object]:
    return {
        "http_get": http_get,
        "http_post": http_post,
        "http_request": http_request,
    }
