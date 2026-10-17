"""ASGI 请求体大小上限（2026-10-18 并发实测）。

背景：FastAPI 0.115 在 `solve_dependencies`（鉴权）**之前**就
`await request.body()` 读完整个请求体，Pydantic 的 `max_length` 只在读完之后
才校验。所以 `/api/v1/template/preview` 的 1MB 上限挡不住 500MB body 先进内存。

判别力：
- 去掉中间件的 Content-Length 快拒 → 第一条红；
- 去掉 receive 累计计数 → 第二条（chunked）红；
- 把路径匹配去掉 → 第一条会被真实 app 返回 401 而不是 413。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.body_limit import BodyLimitMiddleware
from app.main import app

LIMIT = 1024


def _wrapped():
    return BodyLimitMiddleware(
        app,
        path_limits=[("/api/v1/template/", LIMIT)],
        default_limit=None,
    )


@pytest.mark.asyncio
async def test_content_length_over_limit_rejected_before_auth():
    """带 Content-Length 的超大 body：413，且**不是** 401（说明鉴权前就拒了）。"""
    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post("/api/v1/template/preview", content=b"x" * (LIMIT + 1))
    assert r.status_code == 413, r.text
    assert r.json()["error"] == "payload_too_large"


@pytest.mark.asyncio
async def test_chunked_over_limit_rejected():
    """没有 Content-Length（chunked）：按实际收到的字节累计拒绝。"""
    async def _gen():
        for _ in range(4):
            yield b"x" * 512

    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post("/api/v1/template/preview", content=_gen())
    assert r.status_code == 413, r.text
    assert r.json()["error"] == "payload_too_large"


@pytest.mark.asyncio
async def test_small_body_passes_through_to_auth():
    """没超限就照常进 app：没有 token 时应当是 401，而不是被 413 误杀。"""
    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post("/api/v1/template/preview", json={"template": "x"})
    assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_other_paths_not_limited():
    """未匹配的路径不受影响（默认不限：资源批量上传合法地可达数百 MB）。"""
    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post("/api/v1/no-such-endpoint", content=b"x" * (LIMIT + 1))
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_body_exactly_at_limit_passes_through():
    """**边界样本**：恰好等于上限必须放行（`>` 不是 `>=`）。

    M6 变异验证（2026-10-18）：把预读累计从 `total > limit` 改成 `total >= limit`
    后原有 4 条全绿 —— 正好等于上限的请求被静默拒绝，没有任何测试红。这里
    两种形态各补一个：Content-Length 恰好等于、chunked 累计恰好等于。
    """
    # ① Content-Length 恰好等于上限
    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers={"content-length": str(LIMIT)},
            content=b"x" * LIMIT,
        )
    # 断言"没被 413 拦"：422 说明 body 已通过中间件到达 Pydantic
    # （坏 JSON），401 说明走到了鉴权 —— 两者都证明中间件放行了。
    assert r.status_code != 413, f"恰好等于上限被 413 拦了：{r.text}"
    assert r.status_code in (401, 422), r.text

    # ② chunked 累计恰好等于上限（4 × 256）
    async def _gen():
        for _ in range(4):
            yield b"x" * 256

    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post("/api/v1/template/preview", content=_gen())
    assert r.status_code != 413, f"chunked 恰好等于上限被 413 拦了：{r.text}"
    assert r.status_code in (401, 422), r.text


@pytest.mark.asyncio
async def test_body_one_byte_over_limit_rejected():
    """边界另一侧：上限 + 1 个字节必须拒（与上一条合钉住比较符的方向）。"""
    async with AsyncClient(
        transport=ASGITransport(app=_wrapped()), base_url="http://test"
    ) as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers={"content-length": str(LIMIT + 1)},
            content=b"x" * (LIMIT + 1),
        )
    assert r.status_code == 413, r.text


# ---------------------------------------------------------------------------
# 接线守卫：中间件**必须真的装在 create_app() 上**（2026-10-18 对抗审计 P0-1）
# ---------------------------------------------------------------------------
#
# 上面 6 条全部自己 new 了一个 `BodyLimitMiddleware(...)` 包在 app 外面跑，所以
# 验的是"中间件类本身正确"。审计实测：把 `main.py` 的 `_setup_body_limit(app)`
# 整行删掉、把路径前缀写成 `/api/v9/template/`、或把 config 默认 8 改成 0，
# **6 条全绿** —— 生产中 `/template/preview` 完全无防护而测试说没问题。
#
# 判别力（逐条对冲对应的接线变异）：
#   M5' 删 `_setup_body_limit(app)`        → test_production_app_rejects_oversized_body 红
#   M8' 路径前缀写错                       → 同上红
#   M10' config 默认 8 改成 0              → 同上红（阈值断言跟着变）
#   M11' 反向：把上限调到极小误杀正常请求  → test_production_app_allows_normal_body 红


@pytest.mark.asyncio
async def test_production_app_rejects_oversized_body():
    """**生产 app**（不打 wrapper）上，超大 body 必须 413。"""
    from app.config import get_settings

    limit_mb = get_settings().template_max_body_mb
    assert limit_mb > 0, "这个端点若被关成 0，下面的断言就失去意义"

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            "/api/v1/template/preview",
            content=b"x" * (limit_mb * 1024 * 1024 + 1024),
        )
    assert r.status_code == 413, f"生产 app 没拦住超大 body：{r.status_code} {r.text}"
    assert r.json()["error"] == "payload_too_large"


@pytest.mark.asyncio
async def test_production_app_allows_normal_body():
    """反向守卫：正常大小的 body 不许被 413 误杀（防"为了防住而把上限调成 1KB"）。"""
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/api/v1/template/preview", json={"template": "x"})
    assert r.status_code != 413, f"正常 body 被 413 误杀：{r.text}"
    # 没有 token：应走到鉴权（401），证明 body 已放行到 app
    assert r.status_code == 401, r.text
