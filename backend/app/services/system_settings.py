"""系统设置服务（管理员可配的全局开关，存库）。

注册项（SETTING_DEFS，新增全局开关只加一行 + 前端自动渲染）：
- ai_allow_private_urls: bool，允许 AI 出站指向私网/环回地址（自托管 LLM 场景）。
- ai_timeout_s: int，AI 请求超时（秒），页面保存后优先于环境变量。
- http_allow_private: bool，允许内网 HTTP 回调进入白名单判定（默认全拦）。
- http_allowlist: str，HTTP 回调白名单（逗号分隔，IP/域名/CIDR）。
- db_allow_private: bool，允许内网数据源进入白名单判定（默认全拦）。
- db_allowlist: str，数据源白名单（逗号分隔，IP/域名/CIDR）。
- sqlite_data_dir: str，sqlite 数据目录；留空=不限制（仅告警）。
- login_rate_limit: str，登录限流（N/minute|second|hour）。
- jwt_expires_min: int，登录有效期（分钟），下次登录起生效。
- single_session: bool，单点登录（开启后同一账号只能在一处登录，新登录挤掉旧登录态）。
- asset_quota_mb: int，项目资源配额（MB，默认 200），资源库上传闸门。
- asset_max_file_mb: int，单文件大小上限（MB，默认 10，**硬顶 11** 不含 12）。
- asset_batch_files: int，单次上传文件数上限（默认 10）。

生效优先级：
- ai_allow_private_urls：环境变量 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1 OR 库=true（任一放行即放行）；
  默认 false（SSRF 防护）。
- http_allow_private / http_allowlist：库里已保存优先，未保存沿用同名环境变量
  （MOCKAPI_HTTP_ALLOW_PRIVATE / MOCKAPI_HTTP_ALLOWLIST）；默认全拦（开关关或名单空）。
- db_allow_private / db_allowlist / sqlite_data_dir：与 HTTP 那两项同口径，走各自
  同名环境变量（MOCKAPI_DB_ALLOW_PRIVATE / MOCKAPI_DB_ALLOWLIST /
  MOCKAPI_SQLITE_DATA_DIR）；默认全拦 / 不限制。
- 其余各项（含三项「资源限制」）：库里已保存（source=db）即优先于环境变量/默认值
  （无需重启）；未保存时沿用环境变量或默认值。三项资源限制无环境变量兜底，
  未保存即按默认值。

缺表自愈：开发环境直接跑 uvicorn（没走 alembic）时表可能不存在，
此时读按默认值返回、写先 CREATE TABLE IF NOT EXISTS 再重试，
仅缺表错误走自愈，其它 DB 异常照常抛出。
"""

from __future__ import annotations

import ipaddress
import logging
import re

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
            "自托管 LLM（Ollama/vLLM）填内网地址时打开。默认关闭。"
            "环境变量=1 同样生效。"
        ),
        "group": "出站安全",
    },
    "ai_default_proxy": {
        "type": "str",
        "default": "",
        "placeholder": "如 http://127.0.0.1:7890（选填）",
        "label": "AI 全局默认出口代理",
        "description": (
            "无单配置代理时用此值，否则用环境变量。"
            "留空不走代理。"
        ),
        "group": "出站安全",
    },
    "ai_timeout_s": {
        "type": "int",
        "default": "180",
        "min": 5,
        "max": 300,
        "label": "AI 请求超时（秒）",
        "description": (
            "思考模型出首 token 慢，适当调大。"
            "已保存时覆盖单配置超时。"
        ),
        "group": "出站安全",
    },
    "http_allow_private": {
        "type": "bool",
        "default": "false",
        "label": "允许内网回调",
        "description": (
            "打开后内网回调进入白名单判定，命中才放行。默认关闭。"
            "库里已保存优先，未保存沿用环境变量。"
        ),
        "group": "出站安全",
    },
    "http_allowlist": {
        "type": "str",
        "default": "",
        "placeholder": "如 192.168.1.50, 192.168.1.0/24（逗号分隔）",
        "label": "HTTP 回调白名单",
        "description": (
            "IP/域名/CIDR 三形态，端口不参与判定。为空时一个不放。"
            "非法条目保存时拒绝，判定时刻跳过。"
        ),
        "group": "出站安全",
    },
    # 数据源守门独立于 HTTP 回调：开关与名单各一份，避免把数据库地址挂到
    # "HTTP 回调白名单"名下（存量自托管部署的库就在环回，运维反直觉）。
    "db_allow_private": {
        "type": "bool",
        "default": "false",
        "label": "允许内网数据源",
        "description": (
            "打开后内网数据源地址进入白名单判定，命中才放行。默认关闭。"
            "库里已保存优先，未保存沿用环境变量。"
        ),
        "group": "出站安全",
    },
    "db_allowlist": {
        "type": "str",
        "default": "",
        "placeholder": "如 127.0.0.1, 10.0.0.0/8（逗号分隔）",
        "label": "数据源白名单",
        "description": (
            "IP/域名/CIDR 三形态，端口不参与判定。为空时一个不放。"
            "非法条目保存时拒绝，判定时刻跳过。"
            "域名按 IPv4（A 记录）解析，AAAA-only 的内网库请直接写 IP 或网段。"
        ),
        "group": "出站安全",
    },
    "sqlite_data_dir": {
        "type": "str",
        "default": "",
        "placeholder": "留空=不限制（仅告警）；如 /var/lib/mockapi/sqlite",
        "label": "sqlite 数据目录",
        "description": (
            "填写后 sqlite 数据源的 database_name 必须落在该目录内，"
            "否则拒绝执行。留空表示不限制，仅在命中可疑路径时记告警。"
        ),
        "group": "出站安全",
    },
    "login_rate_limit": {
        "type": "str",
        "default": "10/minute",
        "placeholder": "如 10/minute、5/second、100/hour",
        "label": "登录限流",
        "description": (
            "同一 IP 登录频率上限，超限 429。"
            "保存后数秒生效。"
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
            "下次登录起生效，已签发 Token 不变。"
            "默认 720 分钟。"
        ),
        "group": "登录安全",
    },
    "single_session": {
        "type": "bool",
        "default": "false",
        "label": "单点登录",
        "description": (
            "开启后同一账号只能在一处登录：新登录会把原登录挤下线。"
            "关闭后多处登录互不影响。改动不影响已登录会话，下次登录起生效。"
        ),
        "group": "登录安全",
    },
    # 资源限制（2026-09-30）：资源库上传闸门。三项都是 int，
    # 复用既有的 parse_int 范围校验；前端 SystemSettingsView 是
    # v-for="g in groups" 通用渲染，新增分组零前端改动。
    "asset_quota_mb": {
        "type": "int",
        "default": "200",
        "min": 1,
        "max": 10240,
        "label": "项目资源配额（MB）",
        "description": (
            "单个项目可占用的资源总量，按原始字节计（实际入库 base64 约 ×1.33）。"
            "调小后不自动删已有资源，也不阻断已有资源返回，只拦新上传；"
            "超限的项目在资源库页会有红色提示。"
        ),
        "group": "资源限制",
    },
    "asset_max_file_mb": {
        "type": "int",
        "default": "10",
        "min": 1,
        # 硬顶 11，不是 12：base64 存 MEDIUMTEXT，12MB 恰好超上限 1 字节
        "max": 11,
        "label": "单文件大小上限（MB）",
        "description": (
            "上传单个文件的上限。最高 11MB —— 内容以 base64 存 MEDIUMTEXT，"
            "12MB 编码后恰好超出 16777215 字节 1 字节会插入失败。"
        ),
        "group": "资源限制",
    },
    "asset_batch_files": {
        "type": "int",
        "default": "10",
        "min": 1,
        "max": 50,
        "label": "单次上传文件数上限",
        "description": (
            "一次最多传几个文件。单次请求总量上界 = 本项 × 单文件上限，"
            "调小任一项即收紧。"
        ),
        "group": "资源限制",
    },
    "log_cleanup_enabled": {
        "type": "bool",
        "default": "true",
        "label": "启用日志保留自动清理",
        "description": (
            "开启后每天按各项目的日志保留期清理过期日志。"
            "关闭后只能手动点「清理过期日志」。"
        ),
        "group": "日志清理",
    },
    "log_cleanup_interval_h": {
        "type": "int",
        "default": "24",
        "min": 1,
        "max": 168,
        "label": "清理周期（小时）",
        "description": "两次自动清理之间的间隔，默认 24 小时。",
        "group": "日志清理",
    },
    "log_cleanup_batch": {
        "type": "int",
        "default": "5000",
        "min": 100,
        "max": 50000,
        "label": "每批删除条数",
        "description": (
            "分批 DELETE 的单批上限；越大越快但单次持锁越久。"
            "千万级日志建议保持 5000 左右。"
        ),
        "group": "日志清理",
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


# 单 label 主机名（允许单段如 localhost；多段需每段 1~63 字符、首尾非连字符）
_DOMAIN_RE = re.compile(
    r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)


def parse_allowlist_entry(raw: str) -> str:
    """校验出站白名单单条目，返回规范化形态；非法抛 ValueError（路由层转 400）。

    三形态：IP（如 192.168.1.50 / ::1）、网段（如 192.168.1.0/24）、
    域名（如 webhook.internal，不含端口与 scheme，端口不参与判定）。
    HTTP 回调白名单与数据源白名单共用本解析，保证两套门接受同一批写法。
    """
    v = (raw or "").strip().rstrip(".")
    if not v:
        raise ValueError("白名单条目不能为空")
    if len(v) > 253:
        raise ValueError(f"白名单条目过长（最多 253 字符）：{v!r}")
    if "/" in v:
        try:
            return str(ipaddress.ip_network(v, strict=False))
        except ValueError:
            raise ValueError(f"非法的网段：{v!r}（如 192.168.1.0/24）")
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        pass
    if re.fullmatch(r"[0-9.]+", v):
        # 纯数字点分却不是合法 IP（如 999.1.1.1）：多为笔误，拒绝而非当域名存成死条目
        raise ValueError(f"非法的 IP 地址：{v!r}")
    if _DOMAIN_RE.match(v):
        return v.lower()
    raise ValueError(f"非法的白名单条目：{v!r}（应为 IP/域名/CIDR，不含端口）")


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
        elif key == "http_allow_private" and stored is None and s.http_allow_private:
            effective, source = True, "env"
        elif key == "http_allowlist" and stored is None and s.http_allowlist:
            effective, source = s.http_allowlist, "env"
        elif key == "db_allow_private" and stored is None and s.db_allow_private:
            effective, source = True, "env"
        elif key == "db_allowlist" and stored is None and s.db_allowlist:
            effective, source = s.db_allowlist, "env"
        elif key == "sqlite_data_dir" and stored is None and s.sqlite_data_dir:
            effective, source = s.sqlite_data_dir, "env"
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
    elif key in ("http_allowlist", "db_allowlist"):
        # 逗号分隔存库：逐条严格校验（非法整单 400），空串视为清空。
        # 两份名单共用一套解析口径，但存进不同的 key——判定时各读各的。
        text = raw if isinstance(raw, str) else str(raw)
        norm = ",".join(
            parse_allowlist_entry(p) for p in text.replace("，", ",").split(",") if p.strip()
        )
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


async def get_bool_setting(session: AsyncSession, key: str, fallback: bool) -> bool:
    """读 bool 项：库里合法则用库值，否则回退 fallback（任何异常都 fail-safe）。"""
    try:
        stored = await get_stored_value(session, key)
        if stored is None:
            return fallback
        return parse_bool(stored, fallback)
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
