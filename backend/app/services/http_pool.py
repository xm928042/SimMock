"""进程内按 (event loop, sni_hostname) 复用的共享 httpx.AsyncClient 连接池。

设计约束：
- **零跨请求 Cookie 串漏**：禁用 Cookie 存储（`_NoOpCookieJar`），防止项目 A
  收到的 ``Set-Cookie`` 泄漏给后续项目 B 或匿名 mock 请求。
- **SNI 隔离**：``httpcore`` 底层连接池按 ``(scheme, host, port)`` 复用，
  不区分 ``extensions["sni_hostname"]``；按 ``sni_hostname`` 独立分池，防止
  同 IP 不同域名复用错误的 TLS SNI 会话。
- **事件循环隔离**：按 ``id(loop)`` 分桶并绑定每轮上限（LRU 淘汰触发异步关闭），
  兼容 ``pytest-asyncio`` 每用例重建事件循环。
"""

from __future__ import annotations

import asyncio
import http.cookiejar
import weakref
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator

import httpx

_MAX_CLIENTS_PER_LOOP = 64
_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=20,
    keepalive_expiry=30.0,
)


class _NoOpCookieJar(http.cookiejar.CookieJar):
    """拒绝提取与写入任何 Set-Cookie，确保多租户共享池无状态。"""

    def extract_cookies(self, response, request) -> None:  # type: ignore[override]
        return

    def set_cookie(self, cookie) -> None:  # type: ignore[override]
        return

    def add_cookie_header(self, request) -> None:  # type: ignore[override]
        return


@dataclass
class _PooledClient:
    client: httpx.AsyncClient
    inflight: int = 0
    evicted: bool = False


_pools: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, OrderedDict[str, _PooledClient]]" = (
    weakref.WeakKeyDictionary()
)


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        limits=_LIMITS,
        cookies=_NoOpCookieJar(),
    )


async def _close_entry_if_idle(entry: _PooledClient) -> None:
    if entry.evicted and entry.inflight <= 0 and not entry.client.is_closed:
        try:
            await entry.client.aclose()
        except Exception:  # noqa: BLE001
            pass


async def _checkout_entry(
    sni_hostname: str | None = None,
    *,
    track_inflight: bool,
) -> _PooledClient:
    loop = asyncio.get_running_loop()
    sni_key = sni_hostname or ""
    bucket = _pools.get(loop)
    if bucket is None:
        bucket = OrderedDict()
        _pools[loop] = bucket

    entry = bucket.get(sni_key)
    if entry is not None and not entry.evicted and not entry.client.is_closed:
        bucket.move_to_end(sni_key)
        if track_inflight:
            entry.inflight += 1
        return entry

    entry = _PooledClient(
        client=_new_client(),
        inflight=1 if track_inflight else 0,
        evicted=False,
    )
    bucket[sni_key] = entry
    bucket.move_to_end(sni_key)

    evicted_idle: list[_PooledClient] = []
    while len(bucket) > _MAX_CLIENTS_PER_LOOP:
        _, evicted = bucket.popitem(last=False)
        evicted.evicted = True
        if evicted.inflight <= 0:
            evicted_idle.append(evicted)

    for idle in evicted_idle:
        await _close_entry_if_idle(idle)

    return entry


@asynccontextmanager
async def acquire_shared_async_client(
    sni_hostname: str | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    """按引用计数借用共享 AsyncClient，LRU 淘汰仅标记待关，避免强杀在途请求。"""
    entry = await _checkout_entry(sni_hostname, track_inflight=True)
    try:
        yield entry.client
    finally:
        entry.inflight = max(0, entry.inflight - 1)
        await _close_entry_if_idle(entry)


async def get_shared_async_client(sni_hostname: str | None = None) -> httpx.AsyncClient:
    """获取当前事件循环与指定 SNI 对应的共享 AsyncClient（无引用计数兼容入口）。"""
    entry = await _checkout_entry(sni_hostname, track_inflight=False)
    return entry.client


async def close_shared_clients(*, current_loop_only: bool = False) -> None:
    """关闭共享连接池（lifespan 停机或测试 teardown 调用）。"""
    if current_loop_only:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        bucket = _pools.pop(loop, None)
        if not bucket:
            return
        for entry in list(bucket.values()):
            entry.evicted = True
            await _close_entry_if_idle(entry)
        return

    all_buckets = list(_pools.values())
    _pools.clear()
    for bucket in all_buckets:
        for entry in list(bucket.values()):
            entry.evicted = True
            await _close_entry_if_idle(entry)
