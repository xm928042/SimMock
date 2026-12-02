"""思考模式探测器。

首次使用某 AI 配置时自动探测该模型是否支持思考开关参数：
4 种已知格式 × 关闭/开启 各发一次最小探测请求（max_tokens=1）
并行执行、单请求 5s 超时、一切异常吞掉——**探测绝不影响生成**
结果写入 AIConfig.thinking_meta：{"supported", "format", "preferred"}

已知格式（预设；新格式走 AI 配置自定义模板，后续扩展）：
zhipu: {"thinking": {"type": "enabled/disabled"}}（智谱/方舟 V3.1+）
qwen: {"enable_thinking": true/false}（DashScope）
orouter: {"reasoning": {"enabled": true/false}}（OpenRouter 式）
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)


async def _ensure_probe_allowed(
    base_url: str, api_key: str, *, public_only: bool = False,
) -> str:
    """探测入口守卫（S3）：空 Key 直接 400；出站地址过 SSRF 检查。

    返回待探测的 /chat/completions 全地址。拦截时抛 400 业务错
    （调用方透出，不吞成"不支持"），文案保持通用不带供应商名。
    ``public_only=True``（非管理员个人配置）时同时压过全局私网放行开关。
    """
    if not (api_key or "").strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "API Key 不能为空（或全空白）",
            key="errors.ai.emptyKey",
        )
    from app.services.ai_assist import _check_outbound_url, _protocol_endpoint

    url = _protocol_endpoint(base_url, "openai_chat")

    ok, reason = await _check_outbound_url(url, public_only=public_only)
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 服务地址不可用：{reason}",
            key="errors.ai.endpointUnavailable",
            params={"p1": str(reason)},
        )
    return url


async def _ensure_url_allowed(url: str, *, public_only: bool = False) -> None:
    """单 URL 守卫（供 _probe_one 直调复用；拦截抛 400）。"""
    from app.services.ai_assist import _check_outbound_url

    ok, reason = await _check_outbound_url(url, public_only=public_only)
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 服务地址不可用：{reason}",
            key="errors.ai.endpointUnavailable",
            params={"p1": str(reason)},
        )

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


async def probe_thinking(
    base_url: str, api_key: str, model: str, api_format: str = "openai_chat",
    *, public_only: bool = False,
) -> dict[str, Any]:
    """探测思考开关支持情况。探测本身的异常被吞掉——绝不影响生成；
    但空 Key / SSRF 拦截属配置错误，直接抛 400（调用方透出）。

    返回：{"supported": bool, "format": str|None, "probed": {...各格式结果...}}

    探测矩阵本就是 chat/completions 参数：非对话协议直接返回不支持
    （AI 生成照常可用，只是不开思考开关）。
    """
    if str(api_format or "").strip().lower() != "openai_chat":
        # 非对话协议不探测，但空 Key 仍属配置错误
        if not (api_key or "").strip():
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "API Key 不能为空（或全空白）",
                key="errors.ai.emptyKey",
            )
        return {"supported": False, "format": None, "probed": {}}
    url = await _ensure_probe_allowed(base_url, api_key, public_only=public_only)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    probed: dict[str, dict[str, bool]] = {}

    # 钉 IP：预检通过后 DNS 可能重绑定，实际请求必须再校验一次。
    from app.services.ai_assist import _client_for, _pinned_post

    async with _client_for(None, PROBE_TIMEOUT_S) as client:
        client._simmock_public_only = public_only

        async def try_one(fmt: str, extra: dict) -> None:
            try:
                r = await _pinned_post(
                    client, url, headers=headers,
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
    if supported_format:
        result: dict[str, Any] = {
            "supported": True,
            "format": supported_format,
            "probed": {f: dict(v) for f, v in probed.items()},
        }
        logger.info(
            "思考模式探测（预设命中）：%s model=%s format=%s",
            url, model, supported_format,
        )
        return result

    # 4 预设全失败 → AI 兜底：问模型自身的思考参数文档，实测把关后采用
    logger.info("思考模式探测：4 预设全失败，尝试 AI 兜底生成参数文档 model=%s", model)
    custom = await ai_fallback_params(
        base_url, api_key, model, public_only=public_only)
    if custom is None:
        result = {
            "supported": False, "format": None,
            "probed": {f: dict(v) for f, v in probed.items()},
        }
        logger.info("思考模式探测：AI 兜底也未找到可用参数 model=%s", model)
        return result

    # 实测把关：AI 给的参数必须 off/on 双探测 200 才采信（防幻觉）
    off_ok = await _probe_one(
        url, api_key, model, custom.get("off", {}), public_only=public_only)
    on_ok = await _probe_one(
        url, api_key, model, custom.get("on", {}), public_only=public_only)
    if not (off_ok and on_ok):
        result = {
            "supported": False, "format": None,
            "probed": {f: dict(v) for f, v in probed.items()},
            "ai_fallback_rejected": {"off": off_ok, "on": on_ok},
        }
        logger.info("思考模式探测：AI 兜底参数实测未通过 model=%s", model)
        return result

    result = {
        "supported": True,
        "format": "custom",
        "custom": {"off": custom["off"], "on": custom["on"]},
        "probed": {f: dict(v) for f, v in probed.items()},
    }
    logger.info("思考模式探测：AI 兜底参数实测通过 model=%s format=custom", model)
    return result


async def _probe_one(
    url: str, api_key: str, model: str, extra: dict, *,
    public_only: bool = False,
) -> bool:
    """单次探测：参数 + 最小请求 → 200 即通过。异常 = 失败。

    出站前过 SSRF 检查：被拦截直接返回 False（不发起请求）；
    空 Key 同样返回 False（调用方入口已 400，此处兜底不抛错）。
    与主链路一致：预检通过后仍钉 IP 发送，防止 DNS 重绑定。
    """
    if not (api_key or "").strip():
        return False
    try:
        await _ensure_url_allowed(url, public_only=public_only)
    except AppError:
        return False
    try:
        from app.services.ai_assist import _client_for, _pinned_post

        async with _client_for(None, PROBE_TIMEOUT_S) as client:
            client._simmock_public_only = public_only
            r = await _pinned_post(
                client, url,
                headers={"Authorization": f"Bearer {api_key}",
                         "Content-Type": "application/json"},
                json=_probe_payload(model, extra),
            )
            return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def _parse_ai_params(content: str) -> dict | None:
    """解析 AI 输出的参数文档 → {"off": 参数, "on": 参数}；结构不符返回 None。"""
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(content[start : end + 1])
    except json.JSONDecodeError:
        return None
    if obj.get("none"):
        return None
    off, on = obj.get("disable_params"), obj.get("enable_params")
    if not isinstance(off, dict) or not isinstance(on, dict):
        return None
    return {"off": off, "on": on}


async def ai_fallback_params(
    base_url: str, api_key: str, model: str, *, public_only: bool = False,
) -> dict | None:
    """AI 兜底：问模型自身"如何开关思考模式"，返回 {"off": 参数, "on": 参数} 或 None。

    AI 输出必须实测验证后才采信（防幻觉）；失败返回 None（不影响生成）。
    出站前过 SSRF 检查：被拦截/空 Key 返回 None（不发起请求）。
    """
    if not (api_key or "").strip():
        return None
    from app.services.ai_assist import _protocol_endpoint

    endpoint = _protocol_endpoint(base_url, "openai_chat")
    try:
        await _ensure_url_allowed(endpoint, public_only=public_only)
    except AppError:
        return None
    system = (
        '你是 API 文档专家。请输出调用模型时控制思考模式（reasoning/thinking）'
        '开关的请求参数。只输出一个 JSON 对象，不要任何解释：\n'
        '{"disable_params": <关闭思考的参数对象>, "enable_params": <开启思考的参数对象>}\n'
        '示例：{"disable_params": {"thinking": {"type": "disabled"}}, '
        '"enable_params": {"thinking": {"type": "enabled"}}}\n'
        '若该模型没有思考开关，输出 {"none": true}'
    )
    try:
        from app.services.ai_assist import _client_for, _pinned_post

        async with _client_for(None, 60) as client:
            client._simmock_public_only = public_only
            r = await _pinned_post(
                client, endpoint,
                headers={"Authorization": f"Bearer {api_key}",
                         "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": system}],
                    "max_tokens": 500,
                    "temperature": 0,
                },
            )
            if r.status_code != 200:
                return None
            data = r.json()
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except Exception:  # noqa: BLE001
        return None
    return _parse_ai_params(content)
