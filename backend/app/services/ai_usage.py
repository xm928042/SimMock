"""AI 用量记账（WP8）。

上游 usage 字段在不同协议下命名不同：
- OpenAI chat/responses：prompt_tokens / completion_tokens / total_tokens
- Anthropic：input_tokens / output_tokens
统一归一后落 `mockplat_ai_usage`，成本按配置的「美元/百万 token」单价计算。
记账是旁路：任何异常只记 warning，不影响生成结果。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.models.ai_config import AIConfig
from app.models.ai_usage import AIUsage
from app.models.project import Project
from app.models.user import User

logger = logging.getLogger(__name__)


def normalize_usage(usage: dict[str, Any] | None) -> tuple[int, int, int]:
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    total = int(usage.get("total_tokens") or (prompt + completion))
    return max(prompt, 0), max(completion, 0), max(total, 0)


def _cost(prompt: int, completion: int, cfg: AIConfig | None) -> Decimal | None:
    if cfg is None:
        return None
    inp = cfg.input_price_per_1m
    out = cfg.output_price_per_1m
    if inp is None and out is None:
        return None
    return (
        Decimal(prompt) * Decimal(str(inp or 0))
        + Decimal(completion) * Decimal(str(out or 0))
    ) / Decimal(1_000_000)


async def record_usage(
    session: AsyncSession,
    *,
    project_id: int | None,
    user_id: int | None,
    model: str,
    usage: dict[str, Any] | None,
    cfg: AIConfig | None = None,
) -> AIUsage | None:
    prompt, completion, total = normalize_usage(usage)
    if total <= 0:
        return None
    row = AIUsage(
        project_id=project_id,
        user_id=user_id,
        ai_config_id=cfg.id if cfg is not None else None,
        model=(model or "")[:100],
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cost_usd=_cost(prompt, completion, cfg),
    )
    # 独立 session：记账不能 commit/rollback 调用方业务事务（否则会把调用方
    # 其它未提交变更一起提交，失败时又一起回滚）。用量是旁路，失败只告警。
    #
    # 代价是这条 INSERT 与调用方的业务事务不原子：AI 生成跑到一半时项目/用户/
    # 配置被删掉，我们仍会写出悬空引用。生产库零外键（见 mockapi_schema.sql
    # 文件头）没人兜底，所以这里在写入前用**这个 session 自己**再确认一次父行：
    #   - 项目没了 → 整条记账丢掉（用量离开项目没有意义）；
    #   - 用户/配置没了 → 按模型声明的 ON DELETE SET NULL 语义置空，保住 token
    #     数与成本这两列真正有价值的数字。
    # 窗口没有被完全关闭（确认与 INSERT 之间仍有微秒级间隙），这是刻意的取舍：
    # 给项目行加 FOR SHARE 会与调用方自己可能持有的写锁互等（自死锁），代价远
    # 大于一条用量行的价值。
    try:
        async with SessionLocal() as usage_session:
            # 全局动作（project_id 为 NULL）没有父项目可查，直接落账；
            # 若照旧无条件查 Project.id == None，会必然取不到而静默丢行。
            if row.project_id is not None:
                alive = (await usage_session.execute(
                    select(Project.id).where(Project.id == row.project_id)
                )).scalar_one_or_none()
                if alive is None:
                    logger.info(
                        "AI 用量丢弃：项目 %s 已不存在（生成期间被删）", row.project_id
                    )
                    return None
            if row.user_id is not None:
                if (await usage_session.execute(
                    select(User.id).where(User.id == row.user_id)
                )).scalar_one_or_none() is None:
                    row.user_id = None
            if row.ai_config_id is not None:
                if (await usage_session.execute(
                    select(AIConfig.id).where(AIConfig.id == row.ai_config_id)
                )).scalar_one_or_none() is None:
                    row.ai_config_id = None
            usage_session.add(row)
            await usage_session.commit()
            await usage_session.refresh(row)
    except Exception as exc:  # pragma: no cover - 旁路失败不影响生成
        logger.warning("AI 用量记账失败 project=%s: %s", project_id, exc)
        return None
    return row


async def resolve_config_for_model(
    session: AsyncSession, project_id: int, model: str
) -> AIConfig | None:
    """按项目 + 模型名找一行配置，用于取单价；找不到返回 None。

    先找项目配置，再回落到系统配置（scope=system）：只查 project 会让
    全局 Key 的调用 cost_usd 永远为空，成本报表长期缺块。
    """
    if not model:
        return None
    row = (
        await session.execute(
            select(AIConfig)
            .where(
                AIConfig.project_id == project_id,
                AIConfig.model == model,
                AIConfig.scope == "project",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        return row
    return (
        await session.execute(
            select(AIConfig)
            .where(
                AIConfig.project_id.is_(None),
                AIConfig.model == model,
                AIConfig.scope == "system",
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def usage_summary(
    session: AsyncSession, project_id: int, days: int = 30
) -> dict[str, Any]:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    rows = (
        await session.execute(
            select(
                AIUsage.model,
                func.count(AIUsage.id),
                func.coalesce(func.sum(AIUsage.prompt_tokens), 0),
                func.coalesce(func.sum(AIUsage.completion_tokens), 0),
                func.coalesce(func.sum(AIUsage.total_tokens), 0),
                func.coalesce(func.sum(AIUsage.cost_usd), 0),
            )
            .where(AIUsage.project_id == project_id, AIUsage.created_at >= since)
            .group_by(AIUsage.model)
            .order_by(func.sum(AIUsage.total_tokens).desc())
        )
    ).all()
    by_model = [
        {
            "model": r[0],
            "calls": int(r[1]),
            "prompt_tokens": int(r[2]),
            "completion_tokens": int(r[3]),
            "total_tokens": int(r[4]),
            "cost_usd": float(r[5] or 0),
        }
        for r in rows
    ]
    return {
        "days": days,
        "calls": sum(m["calls"] for m in by_model),
        "total_tokens": sum(m["total_tokens"] for m in by_model),
        "cost_usd": round(sum(m["cost_usd"] for m in by_model), 6),
        "by_model": by_model,
    }
