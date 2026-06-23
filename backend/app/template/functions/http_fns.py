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
from urllib.parse import urlparse

import httpx

# 默认黑名单 IP 段
_PRIVATE_NETS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
]


def _is_private(host: str) -> bool:
    """解析 host 的 IP，落在私网/回环段视为不安全。"""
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
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(
                method.upper(),
                url,
                headers=headers,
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
