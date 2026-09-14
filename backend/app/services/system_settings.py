"""系统设置服务（管理员可配的全局开关，存库）。

注册项（SETTING_DEFS，新增全局开关只加一行 + 前端自动渲染）：
- ai_allow_private_urls: bool，允许 AI 出站指向私网/环回地址（自托管 LLM 场景）。
- ai_timeout_s: int，AI 请求超时（秒），页面保存后优先于环境变量。
- login_rate_limit: str，登录限流（N/minute|second|hour）。
- jwt_expires_min: int，登录有效期（分钟），下次登录起生效。

生效优先级：
- ai_allow_private_urls：环境变量 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1 OR 库=true（任一放行即放行）；
  默认 false（SSRF 防护）。
- 其余三项：库里已保存（source=db）即优先于环境变量/默认值（无需重启）；
  未保存时沿用环境变量或默认值。

缺表自愈：开发环境直接跑 uvicorn（没走 alembic）时表可能不存在，
此时读按默认值返回、写先 CREATE TABLE IF NOT EXISTS 再重试，
仅缺表错误走自愈，其它 DB 异常照常抛出。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.system_setting import SystemSetting

logger = logging.getLogger(__name__)

# key -> {type, default(字符串形态), label, description, group, min/max/placeholder(可选)}
SETTING_DEFS: dict[str, dict] = {
    "ai_allow_private_urls": {
        "type": "bool",
        "default": "false",
        "label": "允许 AI 访问私网地址",
        "description": (
            "打开后 AI 助手可请求 127.0.0.1/内网等私网地址，"
            "用于 Ollama / vLLM 等自托管 LLM 场景。默认关闭（SSRF 防护）。"
            "对应环境变量 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1，两处任一打开即生效。"
        ),
        "group": "AI 出站安全",
    },
    "ai_default_proxy": {
        "type": "str",
        "default": "",
        "placeholder": "如 http://127.0.0.1:7890（选填）",
        "label": "AI 全局默认出口代理",
        "description": (
            "AI 出站请求的默认出口代理（部分模型需翻墙或走公司网关时填写）。"
            "单个 AI 配置若单独填写了出口代理则优先用配置的值；"
            "否则用此处全局值，再否则用环境变量 MOCKAPI_AI_PROXY_URL。"
            "留空表示不走代理。"
        ),
        "group": "AI 出站安全",
    },
    "ai_timeout_s": {
        "type": "int",
        "default": "60",
        "min": 5,
        "max": 300,
        "label": "AI 请求超时（秒）",
        "description": (
            "自托管 LLM 首 token 慢时可调大。页面保存后优先于环境变量 "
            "MOCKAPI_AI_TIMEOUT_S（无需重启）；数据银行里 AI 配置自带的超时不受影响。"
        ),
        "group": "AI 出站安全",
    },
    "ai_default_provider_id": {
        "type": "str",
        "default": "",
        "placeholder": "如 1（系统 → AI 供应商预设的 ID，选填）",
        "label": "AI 默认供应商预设",
        "description": (
            "三级设置体系的系统默认层：填供应商预设 ID 后，无项目队列的项目"
            "用该预设的地址/模型发起（Key 仍取环境变量 MOCKAPI_AI_API_KEY）。"
            "留空则跳过本层。预设在「系统设置 → AI 供应商预设」管理。"
        ),
        "group": "AI 出站安全",
    },
    "login_rate_limit": {
        "type": "str",
        "default": "10/minute",
        "placeholder": "如 10/minute、5/second、100/hour",
        "label": "登录限流",
        "description": (
            "同一 IP 登录尝试频率上限，超限返回 429。页面保存后数秒内生效且优先于"
            "环境变量 MOCKAPI_LOGIN_RATE_LIMIT（无需重启）。"
        ),
        "group": "登录安全",
    },
    "jwt_expires_min": {
        "type": "int",
        "default": "720",
        "min": 5,
        "max": 43200,
        "label": "登录有效期（分钟）",
        "description": (
            "登录 Token 有效期，默认 720（12 小时）。页面保存后下次登录起生效"
            "且优先于环境变量 MOCKAPI_JWT_EXPIRES_MIN（无需重启）；已签发 Token 不受影响。"
        ),
        "group": "登录安全",
    },
}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    v = raw.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ValueError(f"非法的布尔值：{raw!r}（应为 true/false）")


def parse_int(raw: str, key: str) -> int:
    meta = SETTING_DEFS[key]
    try:
        v = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(f"「{meta['label']}」应为整数，当前值：{raw!r}")
    lo, hi = meta.get("min"), meta.get("max")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ValueError(f"「{meta['label']}」应在 {lo}~{hi} 之间，当前值：{v}")
    return v


def parse_rate_limit(raw: str) -> str:
    """严格校验限流表达式，返回规范化小写形态，非法抛 ValueError（路由层转 400）。"""
    spec = (raw or "").strip().lower()
    parts = spec.split("/")
    if len(parts) != 2:
        raise ValueError(f"「登录限流」格式应为 次数/单位，如 10/minute，当前值：{raw!r}")
    try:
        limit = int(parts[0])
    except ValueError:
        raise ValueError(f"「登录限流」次数应为整数，当前值：{raw!r}")
    unit = parts[1]
    if limit < 1 or unit not in ("second", "minute", "hour"):
        raise ValueError(
            f"「登录限流」格式应为 次数/second|minute|hour（次数>=1），当前值：{raw!r}"
        )
    return f"{limit}/{unit}"


def parse_proxy_url(raw: str | None, label: str = "出口代理") -> str:
    """校验出口代理地址：空视为未填（返回 ""）；非空必须 http(s):// 开头。非法抛 ValueError。"""
    v = (raw or "").strip()
    if not v:
        return ""
    if not (v.startswith("http://") or v.startswith("https://")):
        raise ValueError(f"「{label}」须以 http:// 或 https:// 开头，当前值：{raw!r}")
    if len(v) > 500:
        raise ValueError(f"「{label}」过长（最多 500 字符）")
    return v


def _is_missing_table(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "no such table" in msg  # sqlite
        or "doesn't exist" in msg  # mysql 1146
        or "does not exist" in msg  # postgres relation "..." does not exist
        or "undefined table" in msg
        or "undefinedtable" in msg
    )


async def _ensure_table(session: AsyncSession) -> None:
    """CREATE TABLE IF NOT EXISTS（开发环境未跑迁移时的自愈）。"""
    conn = await session.connection()  # AsyncConnection
    await conn.run_sync(lambda sync_conn: SystemSetting.__table__.create(sync_conn, checkfirst=True))


async def get_stored_value(session: AsyncSession, key: str) -> str | None:
    """读库里原始字符串；表不存在时自愈建表后返回 None（按默认值处理）。"""
    try:
        row = (await session.execute(select(SystemSetting).where(SystemSetting.key == key))).scalar_one_or_none()
        return row.value if row else None
    except (OperationalError, ProgrammingError, DBAPIError) as e:
        if not _is_missing_table(e):
            raise
        await session.rollback()
        try:
            await _ensure_table(session)
        except Exception:
            logger.warning("系统设置表自愈建表失败", exc_info=True)
        return None


def _coerce(key: str, stored: str | None):
    """按 type 把库值/默认值转成 bool|int|str（非法库值回退默认值，不炸页面）。"""
    meta = SETTING_DEFS[key]
    raw = stored if stored is not None else meta["default"]
    try:
        if meta["type"] == "bool":
            return parse_bool(raw, False)
        if meta["type"] == "int":
            return parse_int(raw, key)
        return raw
    except ValueError:
        logger.warning("系统设置 %s 库值非法(%r)，回退默认值", key, raw)
        if meta["type"] == "bool":
            return parse_bool(meta["default"], False)
        if meta["type"] == "int":
            return int(meta["default"])
        return meta["default"]  # pragma: no cover - str型永不抛ValueError，防御性回退


async def get_effective_settings(session: AsyncSession) -> list[dict]:
    """返回全部注册项：库值 + 生效值 + 来源（db/env/default），供管理页渲染。"""
    s = get_settings()
    items: list[dict] = []
    for key, meta in SETTING_DEFS.items():
        stored = await get_stored_value(session, key)
        if key == "ai_allow_private_urls" and s.ai_allow_private_urls:
            effective, source = True, "env"
        elif stored is not None:
            effective, source = _coerce(key, stored), "db"
        else:
            effective, source = _coerce(key, None), "default"
        items.append(
            {
                "key": key,
                "type": meta["type"],
                "label": meta["label"],
                "description": meta["description"],
                "group": meta.get("group", "通用"),
                "min": meta.get("min"),
                "max": meta.get("max"),
                "placeholder": meta.get("placeholder", ""),
                "value": stored if stored is not None else meta["default"],
                "effective": effective,
                "source": source,
            }
        )
    return items


async def set_setting(session: AsyncSession, key: str, value: str, user_id: int | None) -> dict:
    """校验 + 落库（upsert）。key 未注册或值非法直接抛 ValueError（路由层转 400）。"""
    meta = SETTING_DEFS.get(key)
    if meta is None:
        raise ValueError(f"未知的配置项：{key}")
    raw = value.strip() if isinstance(value, str) else value
    if meta["type"] == "bool":
        parsed = parse_bool(raw if isinstance(raw, str) else str(raw), False)  # 非法直接抛
        norm = "true" if parsed else "false"
        effective: bool | int | str = parsed
    elif meta["type"] == "int":
        effective = parse_int(raw, key)  # 非法/越界直接抛
        norm = str(effective)
    elif key == "login_rate_limit":
        norm = parse_rate_limit(raw)  # 非法直接抛
        effective = norm
    elif key == "ai_default_proxy":
        norm = parse_proxy_url(raw if isinstance(raw, str) else str(raw), "AI 全局默认出口代理")
        effective = norm
    else:
        # 当前注册表无其它 str 型：bool/int/专属分支已全覆盖，此为防御兜底
        norm = str(raw)  # pragma: no cover
        effective = norm  # pragma: no cover
    try:
        row = (await session.execute(select(SystemSetting).where(SystemSetting.key == key))).scalar_one_or_none()
    except (OperationalError, ProgrammingError, DBAPIError) as e:
        if not _is_missing_table(e):
            raise
        await session.rollback()
        try:
            await _ensure_table(session)  # 并发建表竞态（表已存在）也忽略，重查为准
        except Exception:
            logger.warning("系统设置表自愈建表失败", exc_info=True)
        try:
            row = (await session.execute(select(SystemSetting).where(SystemSetting.key == key))).scalar_one_or_none()
        except (OperationalError, ProgrammingError, DBAPIError):
            raise ValueError("系统设置表不可用（缺少建表权限？请先执行 alembic upgrade head）")
    if row is None:
        row = SystemSetting(key=key, value=norm, updated_by=user_id)
        session.add(row)
    else:
        row.value = norm
        row.updated_by = user_id
    await session.commit()
    return {"key": key, "value": row.value, "effective": effective, "source": "db"}


async def get_int_setting(session: AsyncSession, key: str, fallback: int) -> int:
    """读 int 项：库里合法则用库值，否则回退 fallback（任何异常都 fail-safe）。"""
    try:
        stored = await get_stored_value(session, key)
        if stored is None:
            return fallback
        return parse_int(stored, key)
    except Exception:
        logger.warning("读取系统设置 %s 失败，回退 %r", key, fallback, exc_info=True)
        return fallback


async def get_str_setting(session: AsyncSession, key: str, fallback: str) -> str:
    """读 str 项：库里有值则用库值（login_rate_limit 非法时回退），否则 fallback。"""
    try:
        stored = await get_stored_value(session, key)
        if stored is None:
            return fallback
        if key == "login_rate_limit":
            return parse_rate_limit(stored)
        return stored
    except Exception:
        logger.warning("读取系统设置 %s 失败，回退 %r", key, fallback, exc_info=True)
        return fallback


async def is_ai_private_allowed() -> bool:
    """AI 出站是否放行私网（供无 session 的 _check_outbound_url 调用）。

    环境变量显式放行时免 DB 查询；否则开短会话读库里开关。
    任何异常都 fail-closed（返回 False，保持 SSRF 防护）。
    """
    try:
        if get_settings().ai_allow_private_urls:
            return True
        from app.db import SessionLocal

        async with SessionLocal() as session:
            stored = await get_stored_value(session, "ai_allow_private_urls")
        return parse_bool(stored, False) if stored is not None else False
    except Exception:
        logger.warning("读取 ai_allow_private_urls 失败，fail-closed", exc_info=True)
        return False
