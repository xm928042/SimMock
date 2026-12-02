"""统一出站安全守门（单一真源）：三步黑白名单 + 可选端口 + IP 归一化与钉死。

所有服务端网络出站路径（AI 调用/探测、模板 HTTP 函数、数据银行 HTTP 步骤、
项目未命中透传、MySQL/Postgres/Redis 数据源、S3 对象存储）共用本模块。

判定规则（优先级从高到低）：
1. **黑名单优先（`outbound_denylist`，始终生效）**：命中即拒绝（公网/内网均拦截）。
2. **公网默认放行**：所有解析 IP 均为公网且未命中黑名单时直接放行。
3. **内网默认拦截，按「总开关 + 白名单」精确放行**：
   - `outbound_allow_private = false`（默认）：内网/环回/保留网段一律拒绝。
   - `outbound_allow_private = true`：要求命中 `outbound_allowlist`（为空一个不放）。
   - 规则条目支持 IPv4 / IPv6 / CIDR / 域名，并可选 `:端口`（IPv6 带端口用 `[::1]:port`）。
   - 禁止 `/0` 全通网段（`0.0.0.0/0`、`::/0`）。
   - 解析全量 A/AAAA 记录并经 `_normalize_ip` 还原内嵌 IPv4（防止 ::ffff:/NAT64/6to4/Teredo
     或“公网 A + 私网 AAAA”绕过）。
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import threading
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from app.errors import I18nValueError

log = logging.getLogger(__name__)

_NAT64_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),      # RFC 6052 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),    # RFC 8215 local-use prefix
)

_PRIVATE_NETS = (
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
)

_DOMAIN_RE = re.compile(
    r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)
_DIGIT_DOT_RE = re.compile(r"^[0-9.]+$")
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})

# 统一出站键名 + 兼容旧键（仅在未迁移库 / 旧环境变量兜底时读取）
_LEGACY_ALLOW_PRIVATE_KEYS = ("http_allow_private", "db_allow_private", "ai_allow_private_urls")
_LEGACY_ALLOWLIST_KEYS = ("http_allowlist", "db_allowlist")


class OutboundBlocked(I18nValueError):
    """命中出站策略拒绝 / 非法地址 / 路径越界。调用方转成 AppError(BAD_REQUEST)。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "private_blocked",
        key: str | None = None,
        **params: object,
    ) -> None:
        super().__init__(key or "errors.outbound.blocked", message, **params)
        self.code = code


@dataclass(frozen=True)
class ParsedOutboundEntry:
    kind: Literal["ip", "cidr", "domain"]
    value: str
    port: int | None
    normalized: str


@dataclass(frozen=True)
class OutboundPolicy:
    allow_private: bool
    allowlist: tuple[str, ...]
    denylist: tuple[str, ...]


def _parse_bool_str(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    v = raw.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise I18nValueError(
        "errors.setting.boolInvalid",
        f"非法的布尔值：{raw!r}（应为 true/false）",
        p1=repr(raw),
    )


_NAT64_WELL_KNOWN_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),      # RFC 6052 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/96"),    # RFC 8215 /96 IPv4-embedded subset only
)
_LOCAL_NAT64_NET = ipaddress.ip_network("64:ff9b:1::/48")
_TEREDO_NET = ipaddress.ip_network("2001::/32")
_COMPAT_V6_NET = ipaddress.ip_network("::/96")


def _normalize_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address):
    """还原可精确解包的 IPv6 内嵌 IPv4（IPv4-mapped / 6to4 / Teredo / /96 NAT64 / 非环回 ::/96）。"""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip.sixtofour is not None:
            return ip.sixtofour
        if ip.teredo is not None:
            return ip.teredo[1]
        if any(ip in net for net in _NAT64_WELL_KNOWN_NETS):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if (
            ip not in (ipaddress.IPv6Address("::"), ipaddress.IPv6Address("::1"))
            and ip in _COMPAT_V6_NET
        ):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _raw_ip_is_non_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        any(ip in net for net in _PRIVATE_NETS)
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_multicast
    )


def _ip_is_private(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判定 IP 是否为内网/环回/保留地址：
    - 隧道/兼容前缀 `::/96`、`2001::/32`(Teredo)、非 `/96` 形态的 `64:ff9b:1::/48`
      直接判私网，杜绝在前缀位夹带内网 IP 或利用隧道绕过；
    - 其余可解包过渡地址（`::ffff:0:0/96`、`64:ff9b::/96`、`64:ff9b:1::/96`、`2002::/16`）
      按内嵌 IPv4 判定；
    - 其它 IP 直接按自身私网/保留段判定。
    """
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _COMPAT_V6_NET or ip in _TEREDO_NET:
            return True
        if ip in _LOCAL_NAT64_NET and ip not in _NAT64_WELL_KNOWN_NETS[1]:
            return True
        if (
            ip.ipv4_mapped is not None
            or ip.sixtofour is not None
            or any(ip in net for net in _NAT64_WELL_KNOWN_NETS)
        ):
            return _raw_ip_is_non_public(_normalize_ip(ip))
    return _raw_ip_is_non_public(ip)


def _resolve_ips(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """解析 host 的全部 IP（A/AAAA 记录）；字面量直接解析，失败返回空列表。"""
    cleaned = (host or "").strip().strip("[]").split("%", 1)[0]
    if not cleaned:
        return []
    try:
        return [ipaddress.ip_address(cleaned)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(cleaned, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError, OSError):
        return []
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            return []
        if ip not in seen:
            seen.add(ip)
            ips.append(ip)
    return ips


def _is_private(host: str) -> bool:
    """解析 host 的全部 IP，解析失败或任一落私网/保留段即视为不安全。"""
    ips = _resolve_ips(host)
    if not ips:
        return True
    return any(_ip_is_private(ip) for ip in ips)


def _is_ip_literal(host: str) -> bool:
    cleaned = (host or "").strip().strip("[]").split("%", 1)[0]
    if not cleaned:
        return False
    try:
        ipaddress.ip_address(cleaned)
        return True
    except ValueError:
        return False


def _parse_port_str(port_str: str) -> int:
    if not re.fullmatch(r"[0-9]+", port_str) or port_str.startswith("0"):
        raise I18nValueError(
            "errors.setting.allowlistBadPort",
            f"非法的端口号：{port_str!r}（应为 1-65535 的整数）",
            p1=repr(port_str),
        )
    port = int(port_str)
    if not (1 <= port <= 65535):
        raise I18nValueError(
            "errors.setting.allowlistBadPort",
            f"非法的端口号：{port_str!r}（应为 1-65535 的整数）",
            p1=repr(port_str),
        )
    return port


def _split_entry_host_port(raw: str) -> tuple[str, int | None]:
    """拆分条目中的主机/网段与可选端口（IPv6 带端口需用 `[::1]:port`）。"""
    v = (raw or "").strip()
    if not v:
        raise I18nValueError("errors.setting.allowlistEmpty", "白名单条目不能为空")
    if (
        any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in v)
        or "://" in v
        or "@" in v
        or "?" in v
        or "#" in v
    ):
        raise I18nValueError(
            "errors.setting.allowlistBadEntry",
            f"非法的规则条目：{v!r}（应为 IP/域名/CIDR，可选 :端口）",
            p1=repr(v),
        )
    if v.startswith("["):
        end = v.find("]")
        if end <= 1:
            raise I18nValueError(
                "errors.setting.allowlistBadEntry",
                f"非法的规则条目：{v!r}（应为 IP/域名/CIDR，可选 :端口）",
                p1=repr(v),
            )
        inner = v[1:end]
        rest = v[end + 1:]
        if not rest:
            return inner, None
        if not rest.startswith(":") or len(rest) == 1:
            raise I18nValueError(
                "errors.setting.allowlistBadEntry",
                f"非法的规则条目：{v!r}（应为 IP/域名/CIDR，可选 :端口）",
                p1=repr(v),
            )
        return inner, _parse_port_str(rest[1:])

    colon_count = v.count(":")
    if colon_count == 0:
        return v, None
    if colon_count == 1:
        host_part, port_str = v.split(":", 1)
        if not host_part or not port_str:
            raise I18nValueError(
                "errors.setting.allowlistBadEntry",
                f"非法的规则条目：{v!r}（应为 IP/域名/CIDR，可选 :端口）",
                p1=repr(v),
            )
        return host_part, _parse_port_str(port_str)
    # 2 个及以上冒号：裸 IPv6 或裸 IPv6 CIDR（无端口）
    return v, None


def parse_outbound_entry_struct(raw: str) -> ParsedOutboundEntry:
    """解析并校验单条出站白/黑名单规则。

    支持：IPv4 / IPv6 / CIDR / 域名，及可选 `:端口`（IPv6 带端口需 `[::1]:8080`）。
    拒绝 `/0` 全通网段、非法端口、纯数字点分非 IP 笔误（如 `127.0.0.1.3425`）。
    """
    host_raw, port = _split_entry_host_port(raw)
    v = host_raw.rstrip(".")
    if not v:
        raise I18nValueError("errors.setting.allowlistEmpty", "白名单条目不能为空")
    if len(v) > 253:
        raise I18nValueError(
            "errors.setting.allowlistTooLong",
            f"白名单条目过长（最多 253 字符）：{v!r}",
            p1=repr(v),
        )
    if "/" in v:
        try:
            net = ipaddress.ip_network(v, strict=False)
        except ValueError:
            raise I18nValueError(
                "errors.setting.allowlistBadCidr",
                f"非法的网段：{v!r}（如 192.168.1.0/24）",
                p1=repr(v),
            ) from None
        if net.prefixlen == 0:
            raise I18nValueError(
                "errors.setting.allowlistWildcardCidr",
                f"禁止使用全通网段：{v!r}",
                p1=repr(v),
            )
        if raw.strip().startswith("[") and net.version != 6:
            raise I18nValueError(
                "errors.setting.allowlistBadCidr",
                f"非法的网段：{v!r}（如 192.168.1.0/24）",
                p1=repr(v),
            )
        norm_host = f"[{net}]" if (net.version == 6 and port is not None) else str(net)
        norm = f"{norm_host}:{port}" if port is not None else norm_host
        return ParsedOutboundEntry("cidr", str(net), port, norm)

    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        ip = None
    if ip is not None:
        if raw.strip().startswith("[") and ip.version != 6:
            raise I18nValueError(
                "errors.setting.allowlistBadIp",
                f"非法的 IP 地址：{v!r}",
                p1=repr(v),
            )
        norm_host = f"[{ip}]" if (ip.version == 6 and port is not None) else str(ip)
        norm = f"{norm_host}:{port}" if port is not None else norm_host
        return ParsedOutboundEntry("ip", str(ip), port, norm)

    if raw.strip().startswith("["):
        raise I18nValueError(
            "errors.setting.allowlistBadIp",
            f"非法的 IP 地址：{v!r}",
            p1=repr(v),
        )
    if _DIGIT_DOT_RE.match(v):
        raise I18nValueError(
            "errors.setting.allowlistBadIp",
            f"非法的 IP 地址：{v!r}",
            p1=repr(v),
        )
    if _DOMAIN_RE.match(v):
        dom = v.lower()
        norm = f"{dom}:{port}" if port is not None else dom
        return ParsedOutboundEntry("domain", dom, port, norm)
    raise I18nValueError(
        "errors.setting.allowlistBadEntry",
        f"非法的规则条目：{raw.strip()!r}（应为 IP/域名/CIDR，可选 :端口）",
        p1=repr(raw.strip()),
    )


def parse_outbound_entry(raw: str) -> str:
    """校验并返回规范化条目字符串；非法抛 I18nValueError。"""
    return parse_outbound_entry_struct(raw).normalized


def parse_list_strict(raw: str) -> list[str]:
    """写路径严格解析（逗号/中文逗号分隔，去重保序）；任一条非法即抛。"""
    out: list[str] = []
    seen: set[str] = set()
    for part in (raw or "").replace("，", ",").split(","):
        v = part.strip()
        if not v:
            continue
        norm = parse_outbound_entry(v)
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def _parse_list_tolerant(raw: str) -> list[str]:
    """判定时刻容错解析：非法条目 warning 后跳过，不去炸运行时主链路。"""
    out: list[str] = []
    seen: set[str] = set()
    for part in (raw or "").replace("，", ",").split(","):
        v = part.strip()
        if not v:
            continue
        try:
            norm = parse_outbound_entry(v)
        except ValueError:
            log.warning("出站规则忽略非法条目：%r", v)
            continue
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def _merge_lists_tolerant(*raws: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in raws:
        for item in _parse_list_tolerant(raw):
            key = item.lower()
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out


def _compile_entries(entries: list[str] | tuple[str, ...]) -> list[ParsedOutboundEntry]:
    compiled: list[ParsedOutboundEntry] = []
    for raw in entries:
        v = (raw or "").strip()
        if not v:
            continue
        try:
            compiled.append(parse_outbound_entry_struct(v))
        except ValueError:
            continue
    return compiled


def _ip_matches_entry(
    target_ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    port: int | None,
    entry: ParsedOutboundEntry,
    domain_cache: dict[str, list[ipaddress.IPv4Address | ipaddress.IPv6Address]],
) -> bool:
    if entry.port is not None and (port is None or port != entry.port):
        return False
    norm_target = _normalize_ip(target_ip)
    if entry.kind == "cidr":
        net = ipaddress.ip_network(entry.value, strict=False)
        if target_ip.version == net.version and target_ip in net:
            return True
        return norm_target.version == net.version and norm_target in net
    if entry.kind == "ip":
        raw_eip = ipaddress.ip_address(entry.value)
        return target_ip == raw_eip or norm_target == _normalize_ip(raw_eip)
    # domain 条目：用全量 getaddrinfo + 原始/归一化双比对，覆盖双栈/IPv6
    if entry.value not in domain_cache:
        domain_cache[entry.value] = _resolve_ips(entry.value)
    return any(
        eip == target_ip or _normalize_ip(eip) == norm_target
        for eip in domain_cache[entry.value]
    )


def _is_allowlisted(
    host: str,
    allowlist: list[str] | tuple[str, ...],
    *,
    port: int | None = None,
) -> bool:
    """目标 host(解析后任一/全部逻辑见调用方)是否命中名单。"""
    if not host or not allowlist:
        return False
    ips = _resolve_ips(host.strip())
    if not ips:
        return False
    compiled = _compile_entries(allowlist)
    if not compiled:
        return False
    cache: dict[str, list[ipaddress.IPv4Address | ipaddress.IPv6Address]] = {}
    return any(
        _ip_matches_entry(ip, port, entry, cache)
        for ip in ips
        for entry in compiled
    )


def assert_host_allowed(
    host: str,
    port: int | None,
    *,
    allow_private: bool,
    allowlist: list[str] | tuple[str, ...],
    denylist: list[str] | tuple[str, ...] | None = None,
    require_all_private_matched: bool = False,
) -> str:
    """三步统一出站判定：黑名单优先 → 公网放行 → 开关 + 白名单放行。

    返回应当钉死的 `pinned_ip: str`（全私网双栈时优先返回命中白名单的 IP）。
    """
    cleaned = (host or "").strip().strip("[]")
    if not cleaned:
        raise OutboundBlocked(
            "目标地址缺少主机名",
            code="invalid_url",
            key="errors.outbound.missingHost",
        )
    if _DIGIT_DOT_RE.match(cleaned):
        try:
            ipaddress.ip_address(cleaned)
        except ValueError:
            raise OutboundBlocked(
                f"目标主机名格式不合法：{cleaned}",
                code="invalid_url",
                key="errors.outbound.invalidHost",
                p1=cleaned,
            ) from None

    ips = _resolve_ips(cleaned)
    if not ips:
        raise OutboundBlocked(
            f"域名无法解析：{cleaned}",
            code="dns_error",
            key="errors.ssrf.unresolvedHost",
            p1=cleaned,
        )

    eff_port = int(port) if port is not None and port > 0 else None
    domain_cache: dict[str, list[ipaddress.IPv4Address | ipaddress.IPv6Address]] = {}

    # 1. 黑名单优先（始终生效：公网/内网均拦截，且支持按端口或主机/CIDR拉黑）
    deny_entries = _compile_entries(denylist or ())
    if deny_entries:
        for ip in ips:
            for entry in deny_entries:
                if _ip_matches_entry(ip, eff_port, entry, domain_cache):
                    raise OutboundBlocked(
                        f"目标地址 {cleaned}（{ip}）命中出站禁止名单，已被拦截",
                        code="denylisted",
                        key="errors.outbound.denylisted",
                        p1=cleaned,
                        p2=str(ip),
                    )

    private_ips = [ip for ip in ips if _ip_is_private(ip)]
    # 2. 公网默认放行
    if not private_ips:
        return str(ips[0])

    # 3. 内网默认禁止；总开关开启后必须命中白名单
    if not allow_private:
        raise OutboundBlocked(
            f"{cleaned} 解析到 {private_ips[0]}（内网/保留地址，SSRF 防护）。"
            "如需访问，请管理员在「系统设置 → 出站安全」开启「允许访问内网地址」并加入允许名单",
            code="private_blocked",
            key="errors.outbound.privateDisabled",
            p1=cleaned,
            p2=str(private_ips[0]),
        )

    allow_entries = _compile_entries(allowlist)
    if not allow_entries:
        raise OutboundBlocked(
            f"{cleaned} 解析到 {private_ips[0]}，但内网允许名单为空（SSRF 防护）",
            code="not_allowlisted",
            key="errors.outbound.notAllowlisted",
            p1=cleaned,
            p2=str(private_ips[0]),
        )

    matched_private = [
        ip for ip in private_ips
        if any(_ip_matches_entry(ip, eff_port, entry, domain_cache) for entry in allow_entries)
    ]

    all_private = len(private_ips) == len(ips)
    if not all_private or require_all_private_matched:
        # 混合（公+私）记录，或无法钉 IP 的场景（如 HTTPS 经代理）：要求每一条私网记录都命中
        if len(matched_private) != len(private_ips):
            unmatched = next(ip for ip in private_ips if ip not in matched_private)
            raise OutboundBlocked(
                f"{cleaned} 解析到 {unmatched}，不在内网允许名单内（SSRF 防护）",
                code="not_allowlisted",
                key="errors.outbound.notAllowlisted",
                p1=cleaned,
                p2=str(unmatched),
            )
    elif not matched_private:
        # 全私网双栈（如 localhost -> [::1, 127.0.0.1]）：至少一条命中即可，并钉死到命中那条
        raise OutboundBlocked(
            f"{cleaned} 解析到 {private_ips[0]}，不在内网允许名单内（SSRF 防护）",
            code="not_allowlisted",
            key="errors.outbound.notAllowlisted",
            p1=cleaned,
            p2=str(private_ips[0]),
        )

    if matched_private:
        return str(matched_private[0])
    return str(ips[0])


def validate_http_url_shape(url: str) -> tuple[str, str, int]:
    """校验 http(s) URL 语法形状并返回 `(scheme, hostname, effective_port)`。"""
    raw = str(url or "").strip()
    if not raw:
        raise OutboundBlocked(
            "URL 不能为空",
            code="invalid_url",
            key="errors.outbound.invalidUrl",
            p1="URL is empty",
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise OutboundBlocked(
            "URL 不能包含控制字符（换行、制表符等）",
            code="invalid_url",
            key="errors.outbound.invalidUrl",
            p1="control characters",
        )
    try:
        parsed = urlsplit(raw)
    except ValueError as e:
        raise OutboundBlocked(
            f"URL 格式不合法：{e}",
            code="invalid_url",
            key="errors.outbound.invalidUrl",
            p1=type(e).__name__,
        ) from e
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise OutboundBlocked(
            "URL 仅支持 http/https 协议",
            code="invalid_url",
            key="errors.outbound.invalidUrl",
            p1="unsupported scheme",
        )
    host = parsed.hostname or ""
    if not host:
        raise OutboundBlocked(
            "URL 缺少主机名",
            code="invalid_url",
            key="errors.outbound.missingHost",
        )
    if parsed.username or parsed.password:
        raise OutboundBlocked(
            "URL 不能包含账号密码",
            code="invalid_url",
            key="errors.outbound.invalidUrl",
            p1="credentials forbidden",
        )
    try:
        port = parsed.port
    except ValueError:
        raise OutboundBlocked(
            "URL 端口不合法（应为 1-65535 的整数）",
            code="invalid_url",
            key="errors.outbound.invalidPort",
        ) from None
    if port is not None and not (1 <= port <= 65535):
        raise OutboundBlocked(
            "URL 端口不合法（应为 1-65535 的整数）",
            code="invalid_url",
            key="errors.outbound.invalidPort",
        )
    if _DIGIT_DOT_RE.match(host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise OutboundBlocked(
                f"目标主机名格式不合法：{host}",
                code="invalid_url",
                key="errors.outbound.invalidHost",
                p1=host,
            ) from None
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    return scheme, host, eff_port


def assert_url_allowed(
    url: str,
    *,
    policy: OutboundPolicy | None = None,
    require_all_private_matched: bool = False,
) -> tuple[str, str, int, str]:
    """校验 HTTP(S) URL 形状 + 出站策略，返回 `(pinned_ip, host, eff_port, scheme)`。"""
    scheme, host, eff_port = validate_http_url_shape(url)
    pol = policy if policy is not None else get_outbound_policy_sync()
    pinned_ip = assert_host_allowed(
        host,
        eff_port,
        allow_private=pol.allow_private,
        allowlist=pol.allowlist,
        denylist=pol.denylist,
        require_all_private_matched=require_all_private_matched,
    )
    return pinned_ip, host, eff_port, scheme


def format_pinned_url(url: str, pinned_ip: str) -> tuple[str, str, str | None]:
    """构造钉住 IP 的连接 URL、原始 Host 头与 HTTPS SNI 主机名（若为域名）。"""
    parsed = urlsplit(str(url or "").strip())
    host = parsed.hostname or ""
    ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    netloc = f"{ip_host}:{parsed.port}" if parsed.port is not None else ip_host
    pinned_url = urlunsplit(
        (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
    )
    host_header = parsed.netloc
    sni = host if parsed.scheme.lower() == "https" and not _is_ip_literal(host) else None
    return pinned_url, host_header, sni


def assert_sqlite_path_allowed(database_name: str, *, data_dir: str) -> None:
    """data_dir 为空 = 不限制（仅告警），非空则必须落在其内。"""
    if not database_name or database_name == ":memory:":
        return
    if not data_dir:
        log.warning(
            "sqlite 数据源未配置 sqlite_data_dir，路径不做限制：%s", database_name
        )
        return
    try:
        root = PathLike_resolve(data_dir)
        target = PathLike_resolve(database_name)
    except (OSError, ValueError, RuntimeError) as e:
        raise OutboundBlocked(
            f"sqlite 路径不可解析：{e}",
            code="sqlite_path_blocked",
            key="errors.outbound.sqliteBadPath",
            p1=type(e).__name__,
        ) from e
    if not str(target).startswith(str(root) + os.sep):
        raise OutboundBlocked(
            f"sqlite 文件路径越出数据目录：{database_name}",
            code="sqlite_path_blocked",
            key="errors.outbound.sqliteOutsideDir",
            p1=database_name,
        )


def PathLike_resolve(path: str):
    from pathlib import Path

    return Path(path).resolve()


# --------------------------------------------------------------------------
# 同步短会话与统一策略读取（db > new env > legacy db > legacy env > fail-closed）
# --------------------------------------------------------------------------

_sync_engine = None
_sync_engine_lock = threading.Lock()


def _get_sync_engine():
    """同步短会话独立引擎（同步模板路径与 threadpool 守门复用）。"""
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
    """同步短会话读 system_setting.value；缺表自愈后重试一次，仍失败 fail-closed（直查 DB 保 SSRF 收紧零延迟）。"""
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
        log.warning("同步读系统设置 %s 失败，尝试自愈建表后重试", key, exc_info=True)
    try:
        with _get_sync_engine().begin() as conn:
            SystemSetting.__table__.create(conn, checkfirst=True)
        return _query()
    except Exception:
        log.warning("同步读系统设置 %s 失败，fail-closed", key, exc_info=True)
        return None


def _read_many_sync(keys: tuple[str, ...]) -> dict[str, str]:
    """单次同步短会话批量读取多个 system_settings 键（直查 DB 保 SSRF 收紧零延迟）。"""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.models.system_setting import SystemSetting

    def _query():
        with Session(_get_sync_engine()) as session:
            rows = session.execute(
                select(SystemSetting.key, SystemSetting.value).where(
                    SystemSetting.key.in_(keys)
                )
            ).all()
            return {k: v for k, v in rows if v is not None}

    try:
        return _query()
    except Exception:
        log.warning("同步批量读系统设置失败，尝试自愈建表后重试", exc_info=True)
    try:
        with _get_sync_engine().begin() as conn:
            SystemSetting.__table__.create(conn, checkfirst=True)
        return _query()
    except Exception:
        log.warning("同步批量读系统设置失败，fail-closed", exc_info=True)
        raise


def _resolve_policy_from_map(stored: dict[str, str]) -> OutboundPolicy:
    from app.config import get_settings

    s = get_settings()

    # 1. allow_private
    if "outbound_allow_private" in stored:
        allow_private = _parse_bool_str(stored["outbound_allow_private"], False)
    elif "SIMMOCK_OUTBOUND_ALLOW_PRIVATE" in os.environ or getattr(s, "outbound_allow_private", False):
        allow_private = bool(getattr(s, "outbound_allow_private", False))
    elif any(k in stored for k in _LEGACY_ALLOW_PRIVATE_KEYS):
        allow_private = any(
            _parse_bool_str(stored[k], False)
            for k in _LEGACY_ALLOW_PRIVATE_KEYS
            if k in stored
        )
    else:
        allow_private = bool(
            getattr(s, "http_allow_private", False)
            or getattr(s, "db_allow_private", False)
            or getattr(s, "ai_allow_private_urls", False)
        )

    # 2. allowlist
    if "outbound_allowlist" in stored:
        allowlist = _parse_list_tolerant(stored["outbound_allowlist"])
    elif "SIMMOCK_OUTBOUND_ALLOWLIST" in os.environ or (getattr(s, "outbound_allowlist", "") or "").strip():
        allowlist = _parse_list_tolerant(getattr(s, "outbound_allowlist", "") or "")
    elif any(k in stored for k in _LEGACY_ALLOWLIST_KEYS):
        allowlist = _merge_lists_tolerant(
            *(stored[k] for k in _LEGACY_ALLOWLIST_KEYS if k in stored)
        )
    else:
        allowlist = _merge_lists_tolerant(
            getattr(s, "http_allowlist", "") or "",
            getattr(s, "db_allowlist", "") or "",
        )

    # 3. denylist
    if "outbound_denylist" in stored:
        denylist = _parse_list_tolerant(stored["outbound_denylist"])
    else:
        denylist = _parse_list_tolerant(getattr(s, "outbound_denylist", "") or "")

    return OutboundPolicy(
        allow_private=allow_private,
        allowlist=tuple(allowlist),
        denylist=tuple(denylist),
    )


_ALL_POLICY_KEYS = (
    "outbound_allow_private",
    "outbound_allowlist",
    "outbound_denylist",
    *_LEGACY_ALLOW_PRIVATE_KEYS,
    *_LEGACY_ALLOWLIST_KEYS,
)


_LAST_KNOWN_DB_DENYLIST: tuple[str, ...] = ()


def _fallback_denylist() -> tuple[str, ...]:
    """DB 读策略失败时保留最近一次 DB denylist 与环境变量 denylist（禁止 fail-open）。"""
    env_items: tuple[str, ...] = ()
    try:
        from app.config import get_settings

        env_items = tuple(
            _parse_list_tolerant(getattr(get_settings(), "outbound_denylist", "") or "")
        )
    except Exception:
        env_items = ()
    return tuple(dict.fromkeys([*_LAST_KNOWN_DB_DENYLIST, *env_items]))


def get_outbound_policy_sync() -> OutboundPolicy:
    """读取统一出站安全策略（同步短会话版）；异常时 fail-closed 并保留 env/最近 DB denylist。"""
    global _LAST_KNOWN_DB_DENYLIST
    try:
        stored = _read_many_sync(_ALL_POLICY_KEYS)
        pol = _resolve_policy_from_map(stored)
        _LAST_KNOWN_DB_DENYLIST = pol.denylist
        return pol
    except Exception:
        log.warning("读取出站安全策略失败，fail-closed", exc_info=True)
        return OutboundPolicy(
            allow_private=False, allowlist=(), denylist=_fallback_denylist(),
        )


async def get_outbound_policy_async() -> OutboundPolicy:
    """读取统一出站安全策略（异步短会话直查 DB，保多 worker SSRF 收紧零延迟）；异常时 fail-closed 并保留 env/最近 DB denylist。"""
    global _LAST_KNOWN_DB_DENYLIST
    try:
        from sqlalchemy import select
        from app.db import SessionLocal
        from app.models.system_setting import SystemSetting

        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(SystemSetting.key, SystemSetting.value).where(
                        SystemSetting.key.in_(_ALL_POLICY_KEYS)
                    )
                )
            ).all()
        stored = {k: v for k, v in rows if v is not None}
        pol = _resolve_policy_from_map(stored)
        _LAST_KNOWN_DB_DENYLIST = pol.denylist
        return pol
    except Exception:
        log.warning("异步读取出站安全策略失败，fail-closed", exc_info=True)
        return OutboundPolicy(
            allow_private=False, allowlist=(), denylist=_fallback_denylist(),
        )


def _read_str(key: str, env_attr: str) -> str:
    from app.config import get_settings

    stored = _read_setting_sync(key)
    if stored is None:
        return str(getattr(get_settings(), env_attr, "") or "")
    return str(stored)


def get_sqlite_data_dir() -> str:
    """sqlite 数据目录（同步短会话版）。读不到返回空串=不限制（仅告警）；DB 读失败仍回落环境变量。"""
    try:
        return _read_str("sqlite_data_dir", "sqlite_data_dir")
    except Exception:
        log.warning("读取 sqlite_data_dir 失败，尝试回落环境配置", exc_info=True)
        try:
            from app.config import get_settings

            return str(getattr(get_settings(), "sqlite_data_dir", "") or "")
        except Exception:  # noqa: BLE001
            return ""


# --------------------------------------------------------------------------
# 兼容读取器（统一收敛到同一套策略）
# --------------------------------------------------------------------------

def is_db_private_allowed() -> bool:
    return get_outbound_policy_sync().allow_private


def get_db_allowlist() -> list[str]:
    return list(get_outbound_policy_sync().allowlist)


def is_http_private_allowed() -> bool:
    return get_outbound_policy_sync().allow_private


def get_http_allowlist() -> list[str]:
    return list(get_outbound_policy_sync().allowlist)
