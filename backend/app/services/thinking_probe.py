"""思考模式探测器（2026-08-31 用户需求）。

首次使用某 AI 配置时自动探测该模型是否支持思考开关参数：
- 4 种已知格式 × 关闭/开启 各发一次最小探测请求（max_tokens=1）
- 并行执行、单请求 5s 超时、一切异常吞掉——**探测绝不影响生成**
- 结果写入 AIConfig.thinking_meta：{"supported", "format", "preferred"}

已知格式（预设；新格式走 AI 配置自定义模板，后续扩展）：
- zhipu:  {"thinking": {"type": "enabled/disabled"}}（智谱/方舟 V3.1+）
- qwen:   {"enable_thinking": true/false}（DashScope）
- orouter: {"reasoning": {"enabled": true/false}}（OpenRouter 式）
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# 单个探测请求超时与总体上限（并行 → 总耗时 ≈ 单请求上限）
PROBE_TIMEOUT_S = 5

# 探测矩阵：format -> (关闭参数, 开启参数)
PROBE_MATRIX: dict[str, dict[str, dict]] = {
    "zhipu": {
        "off": {"thinking": {"type": "disabled"}},
        "on": {"thinking": {"type": "enabled"}},
    },
    "qwen": {
        "off": {"enable_thinking": False},
        "on": {"enable_thinking": True},
    },
    "orouter": {
        "off": {"reasoning": {"enabled": False}},
        "on": {"reasoning": {"enabled": True}},
    },
}


def _probe_payload(model: str, extra: dict) -> dict:
    """最小探测请求：messages 必须含 'json' 词（json_object 模式供应商要求）。"""
    return {
        "model": model,
        "messages": [
            {"role": "user", "content": '返回 json: {"ok": 1}'},
        ],
        "max_tokens": 1,
        **extra,
    }


async def probe_thinking(base_url: str, api_key: str, model: str) -> dict[str, Any]:
    """探测思考开关支持情况。任何异常都被吞掉——绝不影响生成。

    返回：{"supported": bool, "format": str|None, "probed": {...各格式结果...}}
    """
    base = (base_url or "").rstrip("/")
    url = f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    probed: dict[str, dict[str, bool]] = {}

    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S) as client:

        async def try_one(fmt: str, extra: dict) -> None:
            try:
                r = await client.post(
                    url, headers=headers,
                    json=_probe_payload(model, extra),
                )
                probed.setdefault(fmt, {})[
                    "on" if extra is PROBE_MATRIX[fmt]["on"] else "off"
                ] = (r.status_code == 200)
            except Exception:  # noqa: BLE001 —— 网络/超时/解析：记失败不抛出
                probed.setdefault(fmt, {})[
                    "on" if extra is PROBE_MATRIX[fmt]["on"] else "off"
                ] = False

        await asyncio.gather(*(try_one(f, e) for f, m in PROBE_MATRIX.items() for e in m.values()))

    # 判定：某格式 off 与 on 都 200 → 该格式支持开关
    supported_format = next(
        (f for f, r in probed.items() if r.get("off") and r.get("on")), None
    )
    result: dict[str, Any] = {
        "supported": supported_format is not None,
        "format": supported_format,
        "probed": {f: dict(v) for f, v in probed.items()},
    }
    logger.info(
        "思考模式探测：%s model=%s → supported=%s format=%s",
        base, model, result["supported"], result["format"],
    )
    return result
