"""模型选择：把 mockplat_ai_configs 的一行转成 assist()/generate_sql() 的 override 三件套。

runner 用它实现 --provider <name|id|all>，从而对多个模型跑同一批用例。
"""

from __future__ import annotations

from typing import Any

from app.services.secret_box import decrypt_secret


def build_override(row: Any) -> dict:
    """行 → override。缺 Key/模型名时抛 ValueError（坏行不该进评测）。"""
    key = decrypt_secret(row.api_key_enc) if getattr(row, "api_key_enc", None) else ""
    if not key:
        raise ValueError(f"配置 {getattr(row, 'name', '?')} 没有可用 API Key")
    if not getattr(row, "model", None):
        raise ValueError(f"配置 {getattr(row, 'name', '?')} 没有模型名")
    return {
        "api_key": key,
        "base_url": row.base_url,
        "model": row.model,
        "api_format": getattr(row, "api_format", None) or "openai_chat",
        "timeout_s": getattr(row, "timeout_s", None) or 180,
        "proxy_url": getattr(row, "proxy_url", None),
        "temperature": getattr(row, "temperature", None),
        "max_tokens": getattr(row, "max_tokens", None),
    }


async def list_providers(session: Any) -> list[Any]:
    """列出全部**可用**的 AI 配置行（启用 + 有 Key）。

    过滤 api_key_enc 非空：池里有纯模板行（如 system 行）没有 Key，
    不过滤会让 --provider all 在 build_override 处抛 ValueError 而整轮崩掉。
    """
    from sqlalchemy import select

    from app.models.ai_config import AIConfig

    rows = (await session.execute(
        select(AIConfig)
        .where(AIConfig.is_enabled == 1, AIConfig.api_key_enc.isnot(None))
        .order_by(AIConfig.id)
    )).scalars().all()
    return list(rows)


def safe_name(row: Any) -> str:
    """结果文件名用的安全名（去掉路径非法字符）。"""
    raw = f"{getattr(row, 'id', 0)}-{getattr(row, 'name', 'unknown')}"
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in raw)


async def pick_provider(session: Any, selector: str) -> list[Any]:
    """按 selector 选行：'all' → 全部；数字 → 按 id；其它 → 按名称精确匹配。"""
    rows = await list_providers(session)
    if selector == "all":
        return rows
    if selector.isdigit():
        return [r for r in rows if r.id == int(selector)]
    matched = [r for r in rows if r.name == selector]
    if not matched:
        names = ", ".join(sorted(r.name for r in rows))
        raise ValueError(f"没有名为 {selector!r} 的配置。可用：{names}")
    return matched


def route_variants(model: str) -> list[str]:
    """同一模型的多条链路：`cn:X` ↔ `global:X`（实测前缀互换可切换，2026-10-15）。

    `cn:` 路由会被网关限流（429 queue.full），`global:` 路由正常——
    双路由 + 自动切换是用户要求的可用性设计。
    """
    if model.startswith("cn:"):
        return [model, "global:" + model[3:]]
    if model.startswith("global:"):
        return [model, "cn:" + model[7:]]
    return [model]


def override_for_model(base_override: dict, model: str) -> dict:
    """基于主 override 换一个模型名（其余连接信息不变）。"""
    return {**base_override, "model": model}
