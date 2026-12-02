"""进程内 Prometheus 指标。

刻意只保留低基数标签：状态码按 2xx/4xx/5xx 归类，不按 path/project 打标签，
避免 Prometheus 时间序列被接口/项目数量撑爆。项目级聚合走
`GET /api/v1/projects/{id}/logs/stats`。
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_http_total: dict[str, int] = {}
_mock_total: dict[str, int] = {}
_duration_sum = 0.0
_duration_count = 0
_render_calls: dict[tuple[str, str], int] = {}
_render_queue_wait_sum: dict[str, float] = {}
_render_exec_sum: dict[str, float] = {}
_mock_rate_limited: dict[str, int] = {}


def status_class(status: int) -> str:
    if 200 <= status < 300:
        return "2xx"
    if 300 <= status < 400:
        return "3xx"
    if 400 <= status < 500:
        return "4xx"
    if 500 <= status < 600:
        return "5xx"
    return "other"


def record(path: str, status: int, duration_s: float) -> None:
    """中间件调用：所有 HTTP 请求计入总量，/mock/ 另计一份。"""
    global _duration_sum, _duration_count
    cls = status_class(status)
    with _lock:
        _http_total[cls] = _http_total.get(cls, 0) + 1
        if path.startswith("/mock/"):
            _mock_total[cls] = _mock_total.get(cls, 0) + 1
        _duration_sum += max(0.0, duration_s)
        _duration_count += 1


def record_render(pool: str, outcome: str, queue_wait_s: float, exec_s: float) -> None:
    """记录一次渲染调用的排队时长、执行时长与结果分类。"""
    with _lock:
        key = (pool, outcome)
        _render_calls[key] = _render_calls.get(key, 0) + 1
        _render_queue_wait_sum[pool] = _render_queue_wait_sum.get(pool, 0.0) + max(
            0.0, queue_wait_s
        )
        _render_exec_sum[pool] = _render_exec_sum.get(pool, 0.0) + max(0.0, exec_s)


def record_mock_rate_limited(reason: str) -> None:
    """记录 /mock 准入控制拒绝次数（reason: 'rate' | 'inflight'）。"""
    with _lock:
        _mock_rate_limited[reason] = _mock_rate_limited.get(reason, 0) + 1


def reset() -> None:
    """测试用：清空计数器。"""
    global _duration_sum, _duration_count
    with _lock:
        _http_total.clear()
        _mock_total.clear()
        _duration_sum = 0.0
        _duration_count = 0
        _render_calls.clear()
        _render_queue_wait_sum.clear()
        _render_exec_sum.clear()
        _mock_rate_limited.clear()


def _line(name: str, value: float | int, labels: str = "") -> str:
    return f"{name}{labels} {value}"


def render(db_up: bool) -> str:
    """生成 Prometheus text exposition。"""
    from app.services import log_writer, render_isolated, render_pool

    with _lock:
        http = dict(_http_total)
        mock = dict(_mock_total)
        dsum = _duration_sum
        dcount = _duration_count
        rcalls = dict(_render_calls)
        qwait = dict(_render_queue_wait_sum)
        execs = dict(_render_exec_sum)
        rate_limited = dict(_mock_rate_limited)

    log_q = log_writer.queue_stats()
    rp = render_pool.pool_stats()
    proc = render_isolated.pool_stats()

    lines = [
        "# HELP simmock_up 进程存活（恒为 1；存活探针见 /api/v1/health）",
        "# TYPE simmock_up gauge",
        "simmock_up 1",
        "# HELP simmock_db_up 数据库可用（1/0，2s 超时）",
        "# TYPE simmock_db_up gauge",
        _line("simmock_db_up", 1 if db_up else 0),
        "# HELP simmock_http_requests_total 平台 HTTP 请求数（按状态类）",
        "# TYPE simmock_http_requests_total counter",
    ]
    for cls in ("2xx", "3xx", "4xx", "5xx", "other"):
        lines.append(
            _line(
                "simmock_http_requests_total",
                http.get(cls, 0),
                f'{{status="{cls}"}}',
            )
        )
    lines += [
        "# HELP simmock_mock_requests_total /mock 公开端点请求数（按状态类）",
        "# TYPE simmock_mock_requests_total counter",
    ]
    for cls in ("2xx", "3xx", "4xx", "5xx", "other"):
        lines.append(
            _line(
                "simmock_mock_requests_total",
                mock.get(cls, 0),
                f'{{status="{cls}"}}',
            )
        )
    lines += [
        "# HELP simmock_http_request_duration_seconds_sum 请求耗时总和（秒）",
        "# TYPE simmock_http_request_duration_seconds_sum counter",
        _line("simmock_http_request_duration_seconds_sum", round(dsum, 6)),
        "# HELP simmock_http_request_duration_seconds_count 请求耗时样本数",
        "# TYPE simmock_http_request_duration_seconds_count counter",
        _line("simmock_http_request_duration_seconds_count", dcount),
        "# HELP simmock_log_queue_size 请求日志异步队列长度",
        "# TYPE simmock_log_queue_size gauge",
        _line("simmock_log_queue_size", int(log_q.get("size", 0))),
        "# HELP simmock_log_dropped_total 队列满丢弃的日志条数",
        "# TYPE simmock_log_dropped_total counter",
        _line("simmock_log_dropped_total", int(log_q.get("dropped", 0))),
        "# HELP simmock_log_flushed_total 已落库日志条数",
        "# TYPE simmock_log_flushed_total counter",
        _line("simmock_log_flushed_total", int(log_q.get("flushed", 0))),
        "# HELP simmock_render_pending 渲染线程池排队数（-1 表示取不到）",
        "# TYPE simmock_render_pending gauge",
        _line("simmock_render_pending", int(rp.get("pending", -1)), '{pool="small"}'),
        _line(
            "simmock_render_pending",
            int((rp.get("large") or {}).get("pending", -1)),
            '{pool="large"}',
        ),
        _line(
            "simmock_render_pending",
            int((rp.get("tool") or {}).get("pending", -1)),
            '{pool="tool"}',
        ),
        "# HELP simmock_render_workers 渲染线程数",
        "# TYPE simmock_render_workers gauge",
        _line("simmock_render_workers", int(rp.get("workers", 0)), '{pool="small"}'),
        _line(
            "simmock_render_workers",
            int((rp.get("large") or {}).get("workers", 0)),
            '{pool="large"}',
        ),
        _line(
            "simmock_render_workers",
            int((rp.get("tool") or {}).get("workers", 0)),
            '{pool="tool"}',
        ),
        "# HELP simmock_render_processes 常驻渲染子进程数",
        "# TYPE simmock_render_processes gauge",
        _line("simmock_render_processes", int(proc.get("workers", 0))),
        "# HELP simmock_render_processes_idle 空闲渲染子进程数",
        "# TYPE simmock_render_processes_idle gauge",
        _line("simmock_render_processes_idle", int(proc.get("idle", 0))),
    ]
    pools_proc = proc.get("pools") or {}
    lines += [
        "# HELP simmock_render_processes_by_pool 按池分类的常驻渲染子进程数",
        "# TYPE simmock_render_processes_by_pool gauge",
    ]
    for p in ("mock", "tool", "large"):
        lines.append(
            _line(
                "simmock_render_processes_by_pool",
                int((pools_proc.get(p) or {}).get("workers", 0)),
                f'{{pool="{p}"}}',
            )
        )
    lines += [
        "# HELP simmock_render_processes_idle_by_pool 按池分类的空闲渲染子进程数",
        "# TYPE simmock_render_processes_idle_by_pool gauge",
    ]
    for p in ("mock", "tool", "large"):
        lines.append(
            _line(
                "simmock_render_processes_idle_by_pool",
                int((pools_proc.get(p) or {}).get("idle", 0)),
                f'{{pool="{p}"}}',
            )
        )
    lines += [
        "# HELP simmock_render_queue_wait_seconds_sum 渲染线程池排队耗时总和（秒）",
        "# TYPE simmock_render_queue_wait_seconds_sum counter",
    ]
    for p in ("small", "large", "tool"):
        lines.append(
            _line(
                "simmock_render_queue_wait_seconds_sum",
                round(qwait.get(p, 0.0), 6),
                f'{{pool="{p}"}}',
            )
        )
    lines += [
        "# HELP simmock_render_exec_seconds_sum 渲染执行耗时总和（秒）",
        "# TYPE simmock_render_exec_seconds_sum counter",
    ]
    for p in ("small", "large", "tool"):
        lines.append(
            _line(
                "simmock_render_exec_seconds_sum",
                round(execs.get(p, 0.0), 6),
                f'{{pool="{p}"}}',
            )
        )
    lines += [
        "# HELP simmock_render_calls_total 渲染调用数（按池与结果分类）",
        "# TYPE simmock_render_calls_total counter",
    ]
    for p in ("small", "large", "tool"):
        for outcome in ("ok", "queue_timeout", "call_timeout", "error"):
            lines.append(
                _line(
                    "simmock_render_calls_total",
                    rcalls.get((p, outcome), 0),
                    f'{{pool="{p}",outcome="{outcome}"}}',
                )
            )
    sc = proc.get("static_cache") or {}
    lines += [
        "# HELP simmock_static_render_cache_hits_total 父进程静态渲染缓存命中数",
        "# TYPE simmock_static_render_cache_hits_total counter",
        _line("simmock_static_render_cache_hits_total", int(sc.get("hits", 0))),
        "# HELP simmock_static_render_cache_misses_total 父进程静态渲染缓存未命中数",
        "# TYPE simmock_static_render_cache_misses_total counter",
        _line("simmock_static_render_cache_misses_total", int(sc.get("misses", 0))),
        "# HELP simmock_static_render_cache_entries 父进程静态渲染缓存条目数",
        "# TYPE simmock_static_render_cache_entries gauge",
        _line("simmock_static_render_cache_entries", int(sc.get("entries", 0))),
        "# HELP simmock_static_render_cache_bytes 父进程静态渲染缓存占用字节",
        "# TYPE simmock_static_render_cache_bytes gauge",
        _line("simmock_static_render_cache_bytes", int(sc.get("bytes", 0))),
        "# HELP simmock_mock_rate_limited_total /mock 准入限流拒绝次数",
        "# TYPE simmock_mock_rate_limited_total counter",
    ]
    for reason in ("rate", "inflight"):
        lines.append(
            _line(
                "simmock_mock_rate_limited_total",
                rate_limited.get(reason, 0),
                f'{{reason="{reason}"}}',
            )
        )
    return "\n".join(lines) + "\n"
