"""故障注入（0057，WP6）。

在模板渲染之前把响应替换成故障形态（跳过模板/资源/后置步骤）。`error_rate` 是 0~100
的百分比；未命中概率时返回 None，走正常响应。

刻意不做真实 sleep：`timeout` 立即返回 504，避免公开端点被一个 600000ms
的配置长期占住工作线程；需要「慢」请用延迟策略（delay_strategy）。
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from app.models.example import ApiExample


@dataclass(frozen=True)
class FaultResponse:
    kind: str
    status_code: int
    body: str
    headers: dict[str, str] = field(default_factory=dict)


def _config(example: ApiExample) -> dict[str, Any]:
    return example.fault_config if isinstance(example.fault_config, dict) else {}


def maybe_fault(
    example: ApiExample,
    *,
    rng: Callable[[], float] = random.random,
) -> FaultResponse | None:
    """按 example.fault_type/error_rate 决定是否注入故障。"""
    kind = (example.fault_type or "none").lower()
    if kind == "none":
        return None
    cfg = _config(example)
    rate = cfg.get("error_rate", 100)
    try:
        rate = float(rate)
    except (TypeError, ValueError):
        rate = 100.0
    if rate <= 0:
        return None
    if rate < 100 and rng() * 100.0 >= rate:
        return None

    common = {"X-Mock-Fault": kind, "X-Mock-Fault-Type": kind}
    if kind == "error":
        status = cfg.get("status_code", 500)
        if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
            status = 500
        body = cfg.get("body")
        if not isinstance(body, str):
            body = json.dumps(
                {"error": "mock_fault", "message": "injected error"},
                ensure_ascii=False,
            )
        return FaultResponse(kind, status, body, {**common, "Content-Type": "application/json"})
    if kind == "timeout":
        return FaultResponse(
            kind, 504,
            json.dumps({"error": "mock_fault", "message": "injected timeout"}, ensure_ascii=False),
            {**common, "Content-Type": "application/json"},
        )
    if kind == "abort":
        return FaultResponse(
            kind, 502, "",
            {**common, "Connection": "close", "Content-Length": "0"},
        )
    if kind == "malformed":
        return FaultResponse(
            kind, 200, '{"broken":',
            {**common, "Content-Type": "application/json"},
        )
    return None
