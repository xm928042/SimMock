#!/usr/bin/env python3
"""Mock 端点轻量压测脚本（零额外依赖，仅用 httpx）。

用途：16 项优化前后的基线对比。不参与 CI，不碰数据库。

示例：
    cd backend
    .venv/bin/python scripts/bench_mock.py \
        --url http://127.0.0.1:8000/mock/demo/hello \
        --concurrency 20 --duration 10

输出：总请求数、RPS、成功/失败、P50/P95/P99、状态码分布。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter


async def _one(client, url: str, method: str, headers: dict[str, str], body: str | None):
    started = time.perf_counter()
    try:
        resp = await client.request(method, url, headers=headers, content=body)
        elapsed = (time.perf_counter() - started) * 1000.0
        return resp.status_code, elapsed, None
    except Exception as exc:  # noqa: BLE001 —— 压测脚本要把错误计入，不中断
        elapsed = (time.perf_counter() - started) * 1000.0
        return None, elapsed, f"{type(exc).__name__}: {exc}"


async def _worker(client, args, deadline: float, out: list):
    while time.perf_counter() < deadline:
        out.append(await _one(client, args.url, args.method, args.headers, args.body))


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


async def main_async(args) -> int:
    import httpx

    headers = {}
    for item in args.header or []:
        if ":" not in item:
            raise SystemExit(f"--header 需要 Name:Value 形式：{item!r}")
        k, v = item.split(":", 1)
        headers[k.strip()] = v.strip()

    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    timeout = httpx.Timeout(args.timeout)
    async with httpx.AsyncClient(limits=limits, timeout=timeout, follow_redirects=False) as client:
        # 预热：避免把 TCP/TLS 握手算进第一波
        for _ in range(min(5, args.concurrency)):
            await _one(client, args.url, args.method, headers, args.body)

        deadline = time.perf_counter() + args.duration
        buckets: list[list] = [[] for _ in range(args.concurrency)]
        started = time.perf_counter()
        await asyncio.gather(*[
            _worker(client, args, deadline, buckets[i]) for i in range(args.concurrency)
        ])
        wall = time.perf_counter() - started

    results = [item for bucket in buckets for item in bucket]
    ok = [r for r in results if r[0] is not None and 200 <= r[0] < 400]
    bad = [r for r in results if r[0] is None or not (200 <= r[0] < 400)]
    latencies = [r[1] for r in results]
    status_counts = Counter(r[0] if r[0] is not None else "error" for r in results)

    report = {
        "url": args.url,
        "method": args.method,
        "concurrency": args.concurrency,
        "duration_s": round(wall, 3),
        "requests": len(results),
        "rps": round(len(results) / wall, 2) if wall > 0 else 0.0,
        "ok": len(ok),
        "bad": len(bad),
        "error_rate": round(len(bad) / len(results), 4) if results else 0.0,
        "latency_ms": {
            "min": round(min(latencies), 2) if latencies else 0.0,
            "p50": round(_pct(latencies, 50), 2),
            "p95": round(_pct(latencies, 95), 2),
            "p99": round(_pct(latencies, 99), 2),
            "max": round(max(latencies), 2) if latencies else 0.0,
            "mean": round(statistics.fmean(latencies), 2) if latencies else 0.0,
        },
        "status": {str(k): v for k, v in status_counts.items()},
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    return 0 if not bad else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock 端点轻量压测")
    parser.add_argument("--url", required=True, help="完整 mock URL")
    parser.add_argument("--method", default="GET")
    parser.add_argument("--header", action="append", help="可重复，Name:Value")
    parser.add_argument("--body", default=None, help="请求体原文")
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--duration", type=float, default=10.0, help="秒")
    parser.add_argument("--timeout", type=float, default=30.0, help="单请求超时秒")
    parser.add_argument("--output", default=None, help="把 JSON 报告写入文件")
    args = parser.parse_args()
    if args.concurrency < 1:
        raise SystemExit("--concurrency 必须 >= 1")
    if args.duration <= 0:
        raise SystemExit("--duration 必须 > 0")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
