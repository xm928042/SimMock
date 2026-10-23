"""未命中透传与录制（WP7）。

只在项目显式配置 `fallback_upstream.enabled=true` 时启用；公开端点匿名可触发，
所以这里的安全边界比模板 HTTP 函数更窄：

- 只允许 http/https，禁止 URL 账号信息；base_url 在保存时已校验；
- 运行时复用 http_fns 的 SSRF 白名单（`_safe_url` / `_is_private`）；
- 不跟随重定向（3xx 原样返回，避免跳转到内网）；
- 剥离 hop-by-hop、Host、Content-Length、Cookie、Authorization（除非配置显式保留）；
- 10s 默认超时、2MB 响应截断；错误只返回 vendor-neutral 文案，不倾倒上游页面。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.template.functions.http_fns import _is_private, _safe_url
from app.utils.redact import redact_path

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_RECORD_BODY_CHARS = 1_000_000
_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
    "cookie", "authorization",
}


class ProxyError(Exception):
    """透传失败；调用方转成 502 + vendor-neutral 文案。"""


@dataclass
class ProxyResult:
    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool = False


def config_of(project: Project) -> dict[str, Any] | None:
    cfg = getattr(project, "fallback_upstream", None)
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return None
    return cfg


def _check_url(cfg: dict[str, Any]) -> tuple[str, str, str | None]:
    """校验并返回 (pinned_base, Host 头, SNI 主机名)。

    仅校验不钉 IP 会留下 TOCTOU：校验时 DNS 返回公网、httpx 连接时返回
    127.0.0.1。这里在同一个线程里解析出 IP，并把 URL 主机替换成该 IP；
    原始域名放进 Host 头（https 再通过 sni_hostname 扩展保留证书校验）。
    """
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise ProxyError("未配置透传地址")
    if not _safe_url(base):
        raise ProxyError("透传地址未通过出站校验")
    parsed = httpx.URL(base)
    host = parsed.host
    if host and _is_private(host) and not cfg.get("allow_private"):
        raise ProxyError("透传地址命中私网且项目未允许")
    from app.template.functions.http_fns import _resolve_ips

    ips = _resolve_ips(host or "")
    if not ips:
        raise ProxyError("透传地址无法解析")
    private = [str(ip) for ip in ips if _is_private(str(ip))]
    if private and not cfg.get("allow_private"):
        raise ProxyError("透传地址命中私网且项目未允许")
    pinned_ip = str(ips[0])
    pinned = parsed.copy_with(host=pinned_ip)
    # https 也钉 IP：Host 头 + sni_hostname 扩展保留域名证书校验；关闭
    # trust_env 后没有代理路径，扩展不会被 httpcore 的 CONNECT 逻辑忽略。
    host_header = parsed.netloc.decode() if isinstance(parsed.netloc, bytes) else parsed.netloc
    return str(pinned), host_header, (parsed.host if parsed.scheme == "https" else None)


def _forward_headers(headers: dict[str, str], cfg: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (headers or {}).items():
        if k.lower() in _HOP_BY_HOP:
            continue
        out[k] = str(v)
    # 配置里的 headers 最后覆盖；若显式配置了 Authorization 才保留。
    for k, v in (cfg.get("headers") or {}).items():
        out[str(k)] = str(v)
    return out


#: 实时透传必须剥掉的上游响应头：
#: - set-cookie：否则上游可在平台域种 Cookie（录制路径早已剥，实时路径漏了）
#: - location：3xx 不跟随，原样回传会把平台变成开放重定向跳板
#: - access-control-allow-origin：CORS 由 ProjectCorsMiddleware 统一裁决，
#:   透传会叠加出重复 ACAO，浏览器直接拒绝
_RESPONSE_HEADER_DENY = frozenset({
    # date/server 由本服务/前置代理生成：上游同名头会造成 Date 多值
    # （RFC 7231 要求单值）并泄漏上游 Server 横幅。
    "date", "server", "x-powered-by", "x-aspnet-version", "x-aspnetmvc-version",
    "set-cookie", "set-cookie2", "location", "access-control-allow-origin",
    "access-control-allow-credentials", "access-control-expose-headers",
    "access-control-allow-methods", "access-control-allow-headers",
    "access-control-max-age",
})


def _response_headers(headers: httpx.Headers) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in headers.items():
        lower = k.lower()
        if lower in _HOP_BY_HOP or lower in ("content-encoding",):
            continue
        if lower in _RESPONSE_HEADER_DENY:
            continue
        out[k] = v
    return out


async def forward(
    project: Project,
    *,
    method: str,
    path: str,
    query: dict[str, Any] | None,
    headers: dict[str, str],
    body: bytes | None,
) -> ProxyResult | None:
    """按项目配置透传；未启用返回 None。"""
    cfg = config_of(project)
    if cfg is None:
        return None
    # `_safe_url` 内部可能做同步 DNS 解析；放到线程里，避免公开 mock 端点
    # 被一个慢解析卡住整个事件循环。
    base, host_header, sni = await asyncio.to_thread(_check_url, cfg)
    url = f"{base}{path}"
    if query:
        url = str(httpx.URL(url).copy_merge_params(query))
    timeout = float(cfg.get("timeout_s") or 10)
    send_body = body if method.upper() not in ("GET", "HEAD") else None
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout), follow_redirects=False,
            trust_env=False,
        ) as client:
            fwd_headers = _forward_headers(headers, cfg)
            fwd_headers["Host"] = host_header
            extensions = {"sni_hostname": sni} if sni else None
            async with client.stream(
                method.upper(), url, headers=fwd_headers, content=send_body,
                extensions=extensions,
            ) as resp:
                chunks: list[bytes] = []
                total = 0
                truncated = False
                async for chunk in resp.aiter_bytes():
                    if total + len(chunk) > MAX_RESPONSE_BYTES:
                        chunks.append(chunk[: MAX_RESPONSE_BYTES - total])
                        truncated = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                out_headers = _response_headers(resp.headers)
                out_headers["X-Mock-Fallback"] = "upstream"
                if truncated:
                    out_headers["X-Mock-Truncated"] = "1"
                return ProxyResult(
                    status=resp.status_code,
                    headers=out_headers,
                    body=b"".join(chunks),
                    truncated=truncated,
                )
    except (httpx.TimeoutException, httpx.HTTPError) as e:
        raise ProxyError(f"上游请求失败：{type(e).__name__}") from e


async def record_example(
    session: AsyncSession,
    *,
    project: Project,
    api: Api,
    method: str,
    path: str,
    result: ProxyResult,
) -> ApiExample | None:
    """把透传响应录成该 API 下的默认 Stub；同 api+状态+正文幂等。"""
    text = result.body.decode("utf-8", errors="replace")[:MAX_RECORD_BODY_CHARS]
    from app.services.example_defaults import lock_api_for_write

    # 与 examples/log_to_example 同锁序：先锁父 API 并确认存在，避免并发删
    # 接口时 clear_other_defaults 拿到空集后 INSERT 撞外键 1452（R5 P2-8）。
    # 录制是响应后的副作用：接口已被删就放弃录制，不能把已取到的透传响应
    # 替换成 404（R6 P3-4）。
    try:
        await lock_api_for_write(session, api.id)
    except AppError:
        return None
    existing = (
        await session.execute(
            select(ApiExample).where(
                ApiExample.api_id == api.id,
                ApiExample.is_recorded.is_(True),
                ApiExample.status_code == result.status,
                ApiExample.response_body == text,
            ).limit(1).with_for_update()
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    fmt = "json"
    try:
        json.loads(text)
    except (ValueError, TypeError):
        fmt = "text"
    headers = {
        k: v for k, v in result.headers.items()
        if k.lower() not in (
            "content-length", "x-mock-fallback", "x-mock-truncated",
            # 录制 Stub 会长期对 mock 客户端回放，不能把上游会话 Cookie 一起存下来
            "set-cookie",
        )
    }
    from app.services.example_defaults import clear_other_defaults

    # 录制 Stub 设为默认：必须先清掉同 API 其它默认，否则命中排序按
    # created_at 升序，旧默认永远压住新录制，用户看到"录制成功"但线上不变。
    await clear_other_defaults(session, api.id, keep_id=None)
    ex = ApiExample(
        api_id=api.id,
        name=f"录制 {method.upper()} {redact_path(path) or api.path}"[:100],
        status_code=result.status,
        response_headers=headers,
        response_body=text,
        response_format=fmt,
        is_default=True,
        is_recorded=True,
    )
    session.add(ex)
    try:
        await session.commit()
    except Exception:  # noqa: BLE001 —— 录制失败不能影响已经返回的透传响应
        await session.rollback()
        log.warning("录制 Stub 失败 project=%s api=%s", project.id, api.id, exc_info=True)
        return None
    await session.refresh(ex)
    return ex
