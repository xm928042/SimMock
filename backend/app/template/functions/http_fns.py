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
import logging
import socket
import threading
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

logger = logging.getLogger(__name__)

# SSRF 阻断的私/保留网段清单。除 RFC1918 / 回环 / link-local 外，补封：
# - 0.0.0.0/8            unspecified/local 源地址（可被利用探测）
# - 100.64.0.0/10        CGNAT 共享地址空间
# - 198.18.0.0/15        基准测试网段
# - 192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24  文档保留段
# - fe80::/10            IPv6 link-local
# - 2001:db8::/32        IPv6 文档段
_NAT64_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),      # RFC 6052 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),    # RFC 8215 local-use prefix
)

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


def _normalize_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address):
    """把 IPv6 里内嵌的 IPv4 还原出来，避免用外层 IPv6 段绕过私网判定。

    覆盖 IPv4-mapped（::ffff:a.b.c.d）、IPv4-compatible（::a.b.c.d）、
    NAT64（64:ff9b::/96）、6to4（2002::/16）与 Teredo（2001::/32）：
    这些地址在路由层最终落到内嵌 IPv4，只比对外层 IPv6 段会全部漏放。
    """
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip.sixtofour is not None:
            return ip.sixtofour
        if ip.teredo is not None:
            return ip.teredo[1]
        if any(ip in net for net in _NAT64_NETS):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if ip in ipaddress.ip_network("::/96"):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _ip_is_private(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip = _normalize_ip(ip)
    return (
        any(ip in net for net in _PRIVATE_NETS)
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_multicast
    )


def _resolve_ips(host: str) -> list:
    """host 的全部 IP（getaddrinfo 的 A/AAAA 记录），解析失败返回空列表。"""
    try:
        return [ipaddress.ip_address(host.split("%", 1)[0])]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError, OSError):
        return []
    ips = []
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            ips.append(ipaddress.ip_address(raw))
        except ValueError:
            return []
    return ips


def _is_private(host: str) -> bool:
    """解析 host 的 IP，落在私网/回环/保留段视为不安全。

    对域名用 getaddrinfo 取**全部** A/AAAA 记录，任一落在私网即拒绝：
    只查一条 A 记录会让"公网 A + 私网 AAAA"的域名绕过。
    注：判定后 httpx 建连时会再次独立 DNS 解析——DNS 重绑（TOCTOU）
    攻击仍有极小窗口；明文 http 已通过钉 IP 消除，https 由 TLS 证书兜底。
    """
    ips = _resolve_ips(host)
    if not ips:
        return True
    return any(_ip_is_private(ip) for ip in ips)


def _safe_url(url: str) -> bool:
    """SSRF 防护：只允许 http/https；公网 host 直通；私网 host 需总开关开且命中白名单。"""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if not parsed.hostname:
        return False
    if _is_private(parsed.hostname):
        return private_host_allowed(parsed.hostname)
    return True


_sync_engine = None
_sync_engine_lock = threading.Lock()


def _get_sync_engine():
    """同步短会话用的独立引擎（同步模板路径无法复用 async SessionLocal）。

    asyncio.run 在事件循环线程（mock.py 直接同步渲染）会抛 RuntimeError，
    跨线程复用 async 引擎又有连接-loop 绑定问题；故从同名配置派生同步引擎：
    mysql+aiomysql→mysql+pymysql。应用自身存储只支持 MySQL（见 config.py 的
    db_url 校验），故这里没有别的方言分支。进程内单例、线程安全。
    """
    global _sync_engine
    if _sync_engine is None:
        with _sync_engine_lock:
            if _sync_engine is None:
                from sqlalchemy import create_engine

                from app.config import get_settings

                url = get_settings().db_url
                if url.startswith("mysql+aiomysql://"):
                    url = "mysql+pymysql://" + url[len("mysql+aiomysql://"):]
                _sync_engine = create_engine(
                    url, pool_recycle=300, pool_size=2, max_overflow=2
                )
    return _sync_engine


def _read_setting_sync(key: str) -> str | None:
    """同步短会话读 system_setting.value；失败自愈建表（checkfirst）后重试一次。

    仍失败返回 None（调用方 fail-closed），绝不抛异常。
    """
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.models.system_setting import SystemSetting

    def _query():
        with Session(_get_sync_engine()) as session:
            return session.execute(
                select(SystemSetting.value).where(SystemSetting.key == key)
            ).scalar_one_or_none()

    try:
        return _query()
    except Exception:
        logger.warning("同步读系统设置 %s 失败，尝试自愈建表后重试", key, exc_info=True)
    try:
        with _get_sync_engine().begin() as conn:
            SystemSetting.__table__.create(conn, checkfirst=True)
        return _query()
    except Exception:
        logger.warning("同步读系统设置 %s 失败，fail-closed", key, exc_info=True)
        return None


def is_http_private_allowed() -> bool:
    """内网回调总开关（同步短会话版，供同步模板路径调用）。

    库里已保存优先，未保存沿用环境变量 MOCKAPI_HTTP_ALLOW_PRIVATE；
    任何异常 fail-closed（False，保持 SSRF 防护）。
    """
    try:
        stored = _read_setting_sync("http_allow_private")
        if stored is not None:
            from app.services.system_settings import parse_bool

            return parse_bool(stored, False)
        from app.config import get_settings

        return bool(get_settings().http_allow_private)
    except Exception:
        logger.warning("读取 http_allow_private 失败，fail-closed", exc_info=True)
        return False


def get_http_allowlist() -> list[str]:
    """读 HTTP 回调白名单（同步短会话版）。库里已保存优先，否则沿用环境变量。

    非法条目 warning 后跳过（不整单拒绝）；任何异常 fail-closed（[]）。
    """
    try:
        stored = _read_setting_sync("http_allowlist")
        if stored is None:
            from app.config import get_settings

            stored = get_settings().http_allowlist
        return _parse_allowlist_tolerant(stored)
    except Exception:
        logger.warning("读取 http_allowlist 失败，fail-closed", exc_info=True)
        return []


def _parse_allowlist(raw: str) -> list[str]:
    """严格解析白名单原文（逗号/中文逗号分隔）；非法条目抛 ValueError。"""
    from app.services.system_settings import parse_allowlist_entry

    out = []
    for part in (raw or "").replace("，", ",").split(","):
        v = part.strip()
        if v:
            out.append(parse_allowlist_entry(v))
    return out


def _parse_allowlist_tolerant(raw: str) -> list[str]:
    """判定时刻的容错解析：非法条目 warning 后跳过，不整单拒绝。"""
    from app.services.system_settings import parse_allowlist_entry

    out = []
    for part in (raw or "").replace("，", ",").split(","):
        v = part.strip()
        if not v:
            continue
        try:
            out.append(parse_allowlist_entry(v))
        except ValueError:
            logger.warning("HTTP 回调白名单忽略非法条目：%r", v)
    return out


def _resolve_ip(host: str):
    """host 转 IP：字面量直接解析，否则 DNS；失败返回 None。"""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.gethostbyname(host))
    except (socket.gaierror, ValueError):
        return None


def _is_allowlisted(host: str, allowlist: list[str]) -> bool:
    """白名单命中判定：host 解析后 IP 与条目比对（IP 相等 / 网段包含 / 域名解析后相等）。

    host 解析失败（DNS 失败）直接不放；非法条目跳过（先经统一校验，
    语法非法连 DNS 都不发起）；端口不参与判定（调用方传 parsed.hostname，已去端口）。
    """
    if not host or not allowlist:
        return False
    hip = _resolve_ip(host.strip())
    if hip is None:
        return False
    from app.services.system_settings import parse_allowlist_entry

    for entry in allowlist:
        e = (entry or "").strip()
        if not e:
            continue
        try:
            norm = parse_allowlist_entry(e)
        except ValueError:
            continue  # 非法条目跳过（写路径/tolerant 解析已 warning）
        if "/" in norm:
            try:
                if hip in ipaddress.ip_network(norm, strict=False):
                    return True
            except TypeError:
                continue  # v4/v6 混用不匹配，跳过该条
            continue
        try:
            if hip == ipaddress.ip_address(norm):
                return True
            continue
        except ValueError:
            pass
        eip = _resolve_ip(norm)
        if eip is not None and hip == eip:
            return True
    return False


def _allowed_hosts() -> list[str] | None:
    """私网回调总开关关 → None；开 → 当前白名单（可能为空列表）。

    返回 None 与返回 [] 语义不同（关 vs 开了但名单为空），调用方必须区分，
    故不用「空列表即关闭」的写法。
    """
    if not is_http_private_allowed():
        return None
    return get_http_allowlist()


def private_host_allowed(host: str) -> bool:
    """请求**前**的私网 host 是否被显式放行：总开关开 **且** host 命中白名单。

    这是 `_safe_url` 用的那道判据。
    """
    allow = _allowed_hosts()
    return allow is not None and _is_allowlisted(host, allow)


def private_pin_allowed(ip: str, host: str) -> bool:
    """明文 http 钉住 IP 后**复验**：钉住的 IP 或原 host 命中白名单即放行。

    与 `private_host_allowed` 的区别是判据对象：`_safe_url` 判的是请求前的
    host，这里判的是**实际要连的 IP** —— 两次 DNS 之间可能重绑（TOCTOU），
    所以必须用同一个总开关 + 同一份白名单再验一次；两者取或是因名单里可能
    写的是域名（条目域名与 host 各自解析后比对，见 `_is_allowlisted`）。

    三条明文 http 路径（`http_request`、`_safe_url`、`step_runner`）共用本
    函数，避免「一处查白名单、另一处不查」再次分叉。
    """
    allow = _allowed_hosts()
    if allow is None:
        return False
    return _is_allowlisted(ip, allow) or _is_allowlisted(host, allow)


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
    json: Any = None,
    data: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """通用 HTTP 调用入口；任何异常一律返回 None。

    关键字参数名与顺序**照手册**（`http_request(method, url, json=None, data=None,
    headers=None, timeout=3)`）——教了就得能用。参数名 `json` 只在本函数内遮蔽
    json 模块，函数体不使用该模块。
    """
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
        if _is_private(ip) and not private_pin_allowed(ip, parsed.hostname):
            # _safe_url 已放行的私网命中（白名单）在此复验：钉住的 IP 仍需命中名单，
            # 否则视为 DNS 重绑到表外私网而拒绝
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
                json=json,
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
        "POST", url, json=json, data=data, headers=headers, timeout=timeout
    )


def export() -> dict[str, object]:
    return {
        "http_get": http_get,
        "http_post": http_post,
        "http_request": http_request,
    }
