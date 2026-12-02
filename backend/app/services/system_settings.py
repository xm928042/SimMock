"""系统设置服务（管理员可配的全局开关，存库）。

注册项（SETTING_DEFS，新增全局开关只加一行 + 前端自动渲染）：
- outbound_allow_private: bool，允许出站请求访问内网/环回地址（仍需命中统一允许名单）。
- outbound_allowlist: str，全局统一内网允许名单（逗号分隔，IP/CIDR/域名，支持可选 :端口）。
- outbound_denylist: str，全局统一出站禁止名单（最高优先级，公网与内网均生效）。
- ai_default_proxy: str，AI 全局默认出口代理（http(s)://）。
- sqlite_data_dir: str，sqlite 数据目录；留空=不限制（仅告警）。
- login_rate_limit: str，登录限流（N/minute|second|hour）。
- jwt_expires_min: int，登录有效期（分钟），下次登录起生效。
- single_session: bool，单点登录（开启后同一账号只能在一处登录，新登录挤掉旧登录态）。
- asset_quota_mb: int，项目资源配额（MB，默认 200），资源库上传闸门。
- asset_max_file_mb: int，单文件大小上限（MB，默认 10，**硬顶 11** 不含 12）。
- asset_batch_files: int，单次上传文件数上限（默认 10）。
- （已将旧 ai_allow_private_urls / http_allow_private / http_allowlist /
  db_allow_private / db_allowlist 统一收敛为 outbound_* 三项配置。）

生效优先级：
- outbound_allow_private / outbound_allowlist / outbound_denylist：
  库里已保存优先，未保存沿用同名环境变量（SIMMOCK_OUTBOUND_*），再未设置才回退旧版环境变量；默认全拦（SSRF 防护）。
- sqlite_data_dir：库里已保存优先，未保存沿用环境变量（SIMMOCK_SQLITE_DATA_DIR）；默认不限制。
- 其余各项：库里已保存（source=db）即优先于环境变量/默认值（无需重启）。

缺表自愈：开发环境直接跑 uvicorn（尚未导入 simmock_schema.sql）时表可能不存在，
此时读按默认值返回、写先 CREATE TABLE IF NOT EXISTS 再重试，
仅缺表错误走自愈，其它 DB 异常照常抛出。
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit

from sqlalchemy import event, select
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from app.config import get_settings
from app.errors import I18nValueError
from app.models.system_setting import SystemSetting
from app.services.outbound_guard import (
    _merge_lists_tolerant,
    get_outbound_policy_async,
    parse_list_strict,
    parse_outbound_entry,
)

logger = logging.getLogger(__name__)

# 单条消息附图默认上限。上传闸门、绑定闸门、/assistant/config 前端限选
# 与 API 响应模型默认值共用此常量，避免多处手写 default 后漂移。
DEFAULT_IMAGE_PER_MESSAGE_MAX = 6

# 进程内全表字典缓存（simmock_system_settings 仅数十行；短 TTL + 本实例写监听失效）
_SETTINGS_CACHE_TTL_S = max(
    0.0, int(os.getenv("SIMMOCK_SETTINGS_CACHE_TTL_MS", "5000")) / 1000.0
)
_cache_lock = threading.Lock()
_cache_map: dict[str, str] | None = None
_cache_expires_at: float = 0.0
_cache_epoch: int = 0
_RAW_WRITE_KW_RE = re.compile(
    r"\b(?:insert|update|delete|replace|truncate|drop|alter|create)\b",
    re.IGNORECASE,
)


def clear_cache() -> None:
    """清空进程内系统设置字典缓存并递增写失效代际。"""
    global _cache_map, _cache_expires_at, _cache_epoch
    with _cache_lock:
        _cache_map = None
        _cache_expires_at = 0.0
        _cache_epoch += 1


def current_epoch() -> int:
    """返回当前系统设置缓存代际，防止 flush~commit 窗口并发读回填旧值。"""
    with _cache_lock:
        return _cache_epoch


def get_cached_map() -> dict[str, str] | None:
    """命中且未过期时返回全表键值浅拷贝；未命中返回 None。"""
    global _cache_map, _cache_expires_at
    if _SETTINGS_CACHE_TTL_S <= 0:
        return None
    now = time.monotonic()
    with _cache_lock:
        if _cache_map is None or _cache_expires_at <= now:
            _cache_map = None
            _cache_expires_at = 0.0
            return None
        return dict(_cache_map)


def put_cached_map(
    mapping: dict[str, str], *, expected_epoch: int | None = None
) -> None:
    """写入全表键值快照；若期间发生写失效（epoch 变化）则放弃回填。"""
    global _cache_map, _cache_expires_at
    if _SETTINGS_CACHE_TTL_S <= 0:
        return
    with _cache_lock:
        if expected_epoch is not None and _cache_epoch != expected_epoch:
            return
        _cache_map = dict(mapping)
        _cache_expires_at = time.monotonic() + _SETTINGS_CACHE_TTL_S


@event.listens_for(Session, "do_orm_execute")
def _invalidate_settings_on_bulk(state) -> None:
    if getattr(state, "is_update", False) or getattr(state, "is_delete", False):
        tables: set[str] = set()
        stmt = getattr(state, "statement", None)
        stmt_table = getattr(stmt, "table", None)
        if getattr(stmt_table, "name", None):
            tables.add(stmt_table.name)
        mapper = getattr(state, "mapper", None)
        local_table = getattr(mapper, "local_table", None)
        if getattr(local_table, "name", None):
            tables.add(local_table.name)
        for m in getattr(state, "all_mappers", None) or ():
            lt = getattr(m, "local_table", None)
            if getattr(lt, "name", None):
                tables.add(lt.name)
        if tables and SystemSetting.__tablename__ not in tables:
            return
        sess = getattr(state, "session", None)
        if sess is not None:
            sess.info["_settings_cache_dirty"] = True
        clear_cache()
    elif isinstance(getattr(state, "statement", None), TextClause):
        sql_text = state.statement.text
        if SystemSetting.__tablename__ in sql_text.lower() and _RAW_WRITE_KW_RE.search(sql_text):
            sess = getattr(state, "session", None)
            if sess is not None:
                sess.info["_settings_cache_dirty"] = True
            clear_cache()


@event.listens_for(Session, "after_flush")
def _invalidate_settings_on_flush(session: Session, flush_context) -> None:
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        if isinstance(obj, SystemSetting):
            session.info["_settings_cache_dirty"] = True
            clear_cache()
            return


@event.listens_for(Session, "after_commit")
def _invalidate_settings_on_commit(session: Session) -> None:
    if session.info.pop("_settings_cache_dirty", False):
        clear_cache()


@event.listens_for(Session, "after_soft_rollback")
def _invalidate_settings_on_rollback(session: Session, previous_transaction) -> None:
    if session.info.pop("_settings_cache_dirty", False):
        clear_cache()

# key -> {type, default(字符串形态), label, description, group, min/max/placeholder(可选)}
SETTING_DEFS: dict[str, dict] = {
    "outbound_allow_private": {
        "type": "bool",
        "default": "false",
        "label": "允许出站访问内网",
        "label_en": "Allow outbound access to internal addresses",
        "description": (
            "开启后允许 AI（系统级与个人级）、HTTP 回调、数据源（DB/Redis）、"
            "回退代理与 S3 存储访问内网/环回地址；仍需命中统一允许名单且未被禁止名单命中。"
            "关闭时所有内网出站一律拒绝（SSRF 防护）。"
        ),
        "description_en": (
            "When on, AI (system and personal), HTTP callbacks, data sources (DB/Redis), "
            "fallback proxy, and S3 storage may reach internal/loopback addresses if matched in "
            "the allowlist and not matched by the denylist. When off, all internal outbound targets are blocked (SSRF protection)."
        ),
        "group": "出站安全",
        "group_en": "Outbound security",
    },
    "outbound_allowlist": {
        "type": "str",
        "default": "",
        "placeholder": "如 127.0.0.1:3425, 192.168.1.0/24, ollama.internal（逗号分隔）",
        "placeholder_en": "e.g. 127.0.0.1:3425, 192.168.1.0/24, ollama.internal (comma-separated)",
        "label": "出站允许名单",
        "label_en": "Outbound allowlist",
        "description": (
            "全局统一内网允许名单（覆盖 AI、HTTP、数据源、回退代理、S3）。"
            "支持 IP、CIDR 或域名，均可附带 :端口（IPv6 用 [::1]:8080）。"
            "为空时不放行任何内网地址；拒绝 /0 等全网段通配。"
        ),
        "description_en": (
            "Unified internal allowlist shared by AI, HTTP, data sources, fallback proxy, and S3. "
            "Accepts IP, CIDR, or hostname with optional :port (use [::1]:8080 for IPv6). "
            "Empty means allow none; /0 wildcards are rejected."
        ),
        "group": "出站安全",
        "group_en": "Outbound security",
    },
    "outbound_denylist": {
        "type": "str",
        "default": "",
        "placeholder": "如 169.254.169.254, 10.0.0.0/8, metadata.internal:80（逗号分隔）",
        "placeholder_en": "e.g. 169.254.169.254, 10.0.0.0/8, metadata.internal:80 (comma-separated)",
        "label": "出站禁止名单",
        "label_en": "Outbound denylist",
        "description": (
            "最高优先级黑名单，同时对公网与内网地址生效（命中即拒绝，优先于允许名单与公网默认放行）。"
            "支持 IP、CIDR 或域名，均可附带 :端口。"
        ),
        "description_en": (
            "Highest-priority denylist applied to both public and internal targets "
            "(rejects immediately, overriding allowlist and default public allow). "
            "Accepts IP, CIDR, or hostname with optional :port."
        ),
        "group": "出站安全",
        "group_en": "Outbound security",
    },
    "ai_default_proxy": {
        "type": "str",
        "default": "",
        "placeholder": "如 http://127.0.0.1:7890（选填）",
        "placeholder_en": "e.g. http://127.0.0.1:7890 (optional)",
        "label": "AI 全局默认出口代理",
        "label_en": "Default outbound proxy for AI",
        "description": (
            "无单配置代理时用此值，否则用环境变量。"
            "留空不走代理。"
        ),
        "description_en": "Used when an individual AI configuration has no proxy of its own; otherwise the environment variable wins. Leave empty to use no proxy.",
        "group": "出站安全",
        "group_en": "Outbound security",
    },
    "sqlite_data_dir": {
        "type": "str",
        "default": "",
        "placeholder": "留空=不限制（仅告警）；如 /var/lib/simmock/sqlite",
        "placeholder_en": "Empty = unrestricted (warn only); e.g. /var/lib/simmock/sqlite",
        "label": "sqlite 数据目录",
        "label_en": "SQLite data directory",
        "description": (
            "填写后 sqlite 数据源的 database_name 必须落在该目录内，"
            "否则拒绝执行。留空表示不限制，仅在命中可疑路径时记告警。"
        ),
        "description_en": "When set, a SQLite data source's database_name must fall inside this directory or the query is refused. Leave empty for no restriction; a warning is logged only when a suspicious path is hit.",
        "group": "出站安全",
        "group_en": "Outbound security",
    },
    "mock_allow_write_steps": {
        "type": "bool",
        "default": "false",
        "label": "允许 Mock 步骤执行数据库写入",
        "label_en": "Allow mock steps to execute database writes",
        "description": (
            "开启后，Mock 端点才允许执行带「允许写入」的数据银行前后置步骤；"
            "同时要求调用方在 X-Mock-Token 或 Authorization 请求头携带具备 write 权限的"
            "项目 API Token 或项目写成员登录凭据。默认关闭。"
        ),
        "description_en": (
            "When on, mock endpoints may execute data-bank pre/post steps marked as write operations, "
            "provided the caller supplies a project API Token with write scope or a project writer JWT "
            "via X-Mock-Token or Authorization. Disabled by default."
        ),
        "group": "出站安全",
        "group_en": "Outbound security",
    },
    "login_rate_limit": {
        "type": "str",
        "default": "10/minute",
        "placeholder": "如 10/minute、5/second、100/hour",
        "placeholder_en": "e.g. 10/minute, 5/second, 100/hour",
        "label": "登录限流",
        "label_en": "Login rate limit",
        "description": (
            "同一 IP 登录频率上限，超限 429。"
            "保存后数秒生效。"
        ),
        "description_en": "Per-IP ceiling on login attempts; exceeding it returns 429. Takes effect a few seconds after saving.",
        "group": "登录安全",
        "group_en": "Login security",
    },
    "jwt_expires_min": {
        "type": "int",
        "default": "720",
        "min": 5,
        "max": 43200,
        "label": "登录有效期（分钟）",
        "label_en": "Session lifetime (minutes)",
        "description": (
            "下次登录起生效，已签发 Token 不变。"
            "默认 720 分钟。"
        ),
        "description_en": "Applies from the next login; tokens already issued are unchanged. Defaults to 720 minutes.",
        "group": "登录安全",
        "group_en": "Login security",
    },
    "single_session": {
        "type": "bool",
        "default": "false",
        "label": "单点登录",
        "label_en": "Single session",
        "description": (
            "开启后同一账号只能在一处登录：新登录会把原登录挤下线。"
            "关闭后多处登录互不影响。改动不影响已登录会话，下次登录起生效。"
        ),
        "description_en": "When on, an account can be signed in from one place only: a new login kicks the previous one out. When off, multiple sign-ins do not affect each other. The change does not affect existing sessions; it applies from the next login.",
        "group": "登录安全",
        "group_en": "Login security",
    },
    "log_cleanup_enabled": {
        "type": "bool",
        "default": "true",
        "label": "启用日志保留自动清理",
        "label_en": "Enable automatic log retention cleanup",
        "description": (
            "开启后每天按各项目的日志保留期清理过期日志。"
            "关闭后只能手动点「清理过期日志」。"
        ),
        "description_en": "When on, expired logs are cleaned daily according to each project's retention period. When off, the only way to clean is to click Clean expired logs manually.",
        "group": "日志清理",
        "group_en": "Log cleanup",
    },
    "log_cleanup_interval_h": {
        "type": "int",
        "default": "24",
        "min": 1,
        "max": 168,
        "label": "清理周期（小时）",
        "label_en": "Cleanup interval (hours)",
        "description": "两次自动清理之间的间隔，默认 24 小时。",
        "description_en": "Time between two automatic cleanups. Defaults to 24 hours.",
        "group": "日志清理",
        "group_en": "Log cleanup",
    },
    "log_cleanup_batch": {
        "type": "int",
        "default": "5000",
        "min": 100,
        "max": 50000,
        "label": "每批删除条数",
        "label_en": "Rows deleted per batch",
        "description": (
            "分批 DELETE 的单批上限；越大越快但单次持锁越久。"
            "千万级日志建议保持 5000 左右。"
        ),
        "description_en": "Upper bound on a single batched DELETE. Larger is faster but holds the lock longer; for logs in the tens of millions, keep it around 5000.",
        "group": "日志清理",
        "group_en": "Log cleanup",
    },
    # 统一存储层：storage.py 按这两个
    # backend 键决定资源库/AI 图片的新写入落在哪个后端；切换只影响新写入，
    # 旧行按自己 source 照常读写。S3 型后端覆盖阿里云 OSS 与自建 MinIO
    # （两者都走 S3 协议，endpoint 指向各自服务地址）。access/secret 走
    # /admin/storage-credentials 加密端点，不入本表（GET 有效值列表永不含密文）。
    "avatar_storage_backend": {
        "type": "backend",
        "default": "db",
        "label": "头像存储后端",
        "label_en": "Avatar storage backend",
        "description": (
            "个人头像的存放位置：db=数据库（默认）、local=服务器本地磁盘、"
            "s3=S3 兼容对象存储（OSS/MinIO）。切换只影响新上传。"
        ),
        "description_en": "Where user avatars are stored: db (default), local disk, or S3-compatible object storage (OSS/MinIO). Switching affects new uploads only.",
        "group": "存储",
        "group_en": "Storage",
    },
    "asset_storage_backend": {
        "type": "backend",
        "default": "db",
        "label": "资源库存储后端",
        "label_en": "Asset storage backend",
        "description": (
            "资源库新上传的存放位置：db=数据库（默认）、local=服务器本地磁盘、"
            "s3=S3 兼容对象存储（OSS/MinIO）。切换只影响新上传，"
            "已有资源按各自来源照常读写。"
        ),
        "description_en": "Where newly uploaded assets are stored: db (default), local disk, or S3-compatible object storage (OSS/MinIO). Switching affects new uploads only; existing assets keep reading and writing from their own source.",
        "group": "存储",
        "group_en": "Storage",
    },
    # AI 图片：
    # 不再单独成 Tab；块内总开关第一、存储后端紧随其后，关闭时其余行由前端隐藏。
    "ai_image_enabled": {
        "type": "bool",
        "default": "true",
        "label": "启用 AI 图片",
        "label_en": "Enable AI images",
        "description": (
            "总开关。关闭后前端隐藏图片入口，后端拒绝上传；"
            "已上传的图片仍可正常读取。"
        ),
        "description_en": "Master switch. When off, the frontend hides the image entry points and the backend rejects uploads; already-uploaded images remain readable.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_storage_backend": {
        "type": "backend",
        "default": "local",
        "label": "AI 图片存储后端",
        "label_en": "AI image storage backend",
        "description": (
            "AI 助手图片的存放位置：local=服务器本地磁盘（默认）、db=数据库、"
            "s3=S3 兼容对象存储（OSS/MinIO）。切换只影响新图片。"
        ),
        "description_en": "Where AI assistant images are stored: local disk (default), database, or S3-compatible object storage (OSS/MinIO). Switching affects new images only.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_retention_days": {
        "type": "int",
        "default": "7",
        "min": 1,
        "max": 365,
        "label": "图片保留天数",
        "label_en": "Image retention (days)",
        "description": (
            "图片上传后保留的天数，到期由定时清理删除；"
            "历史消息中显示「图片已过期清理」。"
        ),
        "description_en": "How many days an uploaded image is kept; the scheduled cleanup deletes it after that, and history shows that the image has expired.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_cleanup_interval_h": {
        "type": "int",
        "default": "24",
        "min": 1,
        "max": 720,
        "label": "清理执行间隔（小时）",
        "label_en": "Cleanup interval (hours)",
        "description": "后台过期清理循环的执行间隔，改后下一轮生效。",
        "description_en": "How often the background expiry cleanup runs; changes take effect on the next cycle.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_cleanup_batch": {
        "type": "int",
        "default": "200",
        "min": 1,
        "max": 5000,
        "label": "每批清理条数",
        "label_en": "Cleanup batch size",
        "description": (
            "每次清理最多处理的图片行数；越大越快但单次持锁越久，"
            "单条失败只记日志并在下轮重试。"
        ),
        "description_en": "Maximum number of image rows handled per cleanup pass. Larger is faster but holds the lock longer; a failed row is logged and retried next cycle.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_per_message_max": {
        "type": "int",
        "default": str(DEFAULT_IMAGE_PER_MESSAGE_MAX),
        "min": 1,
        "max": 10,
        "label": "单条消息图片数上限",
        "label_en": "Images per message",
        "description": "单条消息最多包含几张图片；上传请求与发送时都会校验，超过直接拒绝。",
        "description_en": "Maximum images in one message; enforced on upload requests and again when sending.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_per_request_max": {
        "type": "int",
        "default": "8",
        "min": 1,
        "max": 32,
        "label": "每次请求附图上限",
        "label_en": "Images per request",
        "description": (
            "一次模型调用最多附带几张图片（当前消息 + 历史回填）；"
            "超出时优先保留当前消息，更早的历史图片不再附上。"
        ),
        "description_en": "Maximum images attached to one model call (current message plus history backfill). The current message wins; older history images are omitted when the budget is exhausted.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_session_quota_mb": {
        "type": "int",
        "default": "100",
        "min": 1,
        "max": 10240,
        "label": "单会话图片配额（MB）",
        "label_en": "Per-conversation image quota (MB)",
        "description": (
            "发送消息绑定图片时的单会话配额；超限拒绝发送，"
            "未绑定的图片仍可重试。"
        ),
        "description_en": "Per-conversation quota enforced when images are bound to a message. Over-quota sends are rejected; unbound images can be retried.",
        "group": "存储",
        "group_en": "Storage",
    },
    "ai_image_user_quota_mb": {
        "type": "int",
        "default": "500",
        "min": 1,
        "max": 51200,
        "label": "单用户图片配额（MB）",
        "label_en": "Per-user image quota (MB)",
        "description": (
            "单个用户全部未清理图片的存储上限，上传即校验；"
            "超限请先清理旧图片。"
        ),
        "description_en": "Storage ceiling for all of one user's unexpired images, checked at upload time; clean up old images when over quota.",
        "group": "存储",
        "group_en": "Storage",
    },
    "storage_s3_endpoint": {
        "type": "str",
        "default": "",
        "placeholder": "如 https://oss-cn-hangzhou.aliyuncs.com",
        "placeholder_en": "e.g. https://oss-cn-hangzhou.aliyuncs.com",
        "label": "S3 服务地址（endpoint）",
        "label_en": "S3 endpoint",
        "description": (
            "S3 兼容服务地址（阿里云 OSS / MinIO 等），须以 http(s):// 开头。"
            "仅当某个存储后端选了 s3 时使用。"
        ),
        "description_en": "Address of the S3-compatible service (Alibaba Cloud OSS, MinIO, ...); must start with http(s)://. Used only when a storage backend is set to s3.",
        "group": "存储",
        "group_en": "Storage",
    },
    "storage_s3_bucket": {
        "type": "str",
        "default": "",
        "placeholder": "如 simmock",
        "placeholder_en": "e.g. simmock",
        "label": "S3 存储桶（bucket）",
        "label_en": "S3 bucket",
        "description": "对象存储桶名（3-63 字符，小写字母/数字/连字符）。",
        "description_en": "Bucket name (3-63 characters; lowercase letters, digits, hyphens).",
        "group": "存储",
        "group_en": "Storage",
    },
    "storage_s3_region": {
        "type": "str",
        "default": "",
        "placeholder": "如 cn-hangzhou / us-east-1",
        "placeholder_en": "e.g. cn-hangzhou / us-east-1",
        "label": "S3 区域（region）",
        "label_en": "S3 region",
        "description": (
            "签名用区域标识；OSS 填如 cn-hangzhou，MinIO 通常填 us-east-1。"
        ),
        "description_en": "Region used for request signing; e.g. cn-hangzhou for OSS, usually us-east-1 for MinIO.",
        "group": "存储",
        "group_en": "Storage",
    },
    "storage_s3_path_prefix": {
        "type": "str",
        "default": "",
        "placeholder": "如 simmock/prod（留空=桶根）",
        "placeholder_en": "e.g. simmock/prod (empty = bucket root)",
        "label": "S3 路径前缀",
        "label_en": "S3 path prefix",
        "description": (
            "对象键的公共前缀（多级目录），留空直接放桶根。"
        ),
        "description_en": "Common prefix for object keys (nested folders allowed); leave empty to use the bucket root.",
        "group": "存储",
        "group_en": "Storage",
    },
    # 资源限制：资源库上传闸门。三项都是 int，
    # 复用既有的 parse_int 范围校验。
    # 用户裁决：并入「存储」组——管理员心智是「项目文件相关
    # 都去存储 Tab」；原「资源限制」组消失，Tab 顺序由 SETTING_DEFS 插入序
    # 决定，故三项放在存储键之后，Tab 内顺序 = 放哪 → 怎么连 → 放多少。
    "asset_quota_mb": {
        "type": "int",
        "default": "200",
        "min": 1,
        "max": 10240,
        "label": "项目资源配额（MB）",
        "label_en": "Project asset quota (MB)",
        "description": (
            "单个项目可占用的资源总量，按原始字节计（实际入库 base64 约 ×1.33）。"
            "调小后不自动删已有资源，也不阻断已有资源返回，只拦新上传；"
            "超限的项目在资源库页会有红色提示。"
        ),
        "description_en": "Total assets a single project may occupy, counted in raw bytes (stored base64 is about 1.33× that). Lowering it does not delete existing assets or block them from being returned; it only blocks new uploads. Projects over quota show a red notice on the asset library page.",
        "group": "存储",
        "group_en": "Storage",
    },
    "asset_max_file_mb": {
        "type": "int",
        "default": "10",
        "min": 1,
        # 硬顶 11，不是 12：base64 存 MEDIUMTEXT，12MB 恰好超上限 1 字节
        "max": 11,
        "label": "单文件大小上限（MB）",
        "label_en": "Per-file size limit (MB)",
        "description": (
            "上传单个文件的上限。最高 11MB —— 内容以 base64 存 MEDIUMTEXT，"
            "12MB 编码后恰好超出 16777215 字节 1 字节会插入失败。"
        ),
        "description_en": "Ceiling for a single uploaded file. The maximum is 11 MB: content is stored as base64 in a MEDIUMTEXT, and 12 MB encodes to exactly 1 byte over the 16,777,215-byte limit, which would fail the insert.",
        "group": "存储",
        "group_en": "Storage",
    },
    "asset_batch_files": {
        "type": "int",
        "default": "10",
        "min": 1,
        "max": 50,
        "label": "单次上传文件数上限",
        "label_en": "Files per upload batch",
        "description": (
            "一次最多传几个文件。单次请求总量上界 = 本项 × 单文件上限，"
            "调小任一项即收紧。"
        ),
        "description_en": "How many files may be uploaded at once. The upper bound on total request size = this value × the per-file limit; lowering either tightens it.",
        "group": "存储",
        "group_en": "Storage",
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
    raise I18nValueError(
        "errors.setting.boolInvalid",
        f"非法的布尔值：{raw!r}（应为 true/false）",
        p1=repr(raw),
    )


def parse_int(raw: str, key: str) -> int:
    meta = SETTING_DEFS[key]
    try:
        v = int(str(raw).strip())
    except (TypeError, ValueError):
        raise I18nValueError(
            "errors.setting.notInteger",
            f"「{meta['label']}」应为整数，当前值：{raw!r}",
            p1=meta.get("label_en") or meta["label"],
            p2=repr(raw),
        )
    lo, hi = meta.get("min"), meta.get("max")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise I18nValueError(
            "errors.setting.outOfRange",
            f"「{meta['label']}」应在 {lo}~{hi} 之间，当前值：{v}",
            p1=meta.get("label_en") or meta["label"],
            p2=lo,
            p3=hi,
            p4=v,
        )
    return v


def parse_rate_limit(raw: str) -> str:
    """严格校验限流表达式，返回规范化小写形态，非法抛 ValueError（路由层转 400）。"""
    spec = (raw or "").strip().lower()
    parts = spec.split("/")
    if len(parts) != 2:
        raise I18nValueError(
            "errors.setting.rateFormat",
            f"「登录限流」格式应为 次数/单位，如 10/minute，当前值：{raw!r}",
            p1=repr(raw),
        )
    try:
        limit = int(parts[0])
    except ValueError:
        raise I18nValueError(
            "errors.setting.rateCount",
            f"「登录限流」次数应为整数，当前值：{raw!r}",
            p1=repr(raw),
        )
    unit = parts[1]
    if limit < 1 or unit not in ("second", "minute", "hour"):
        raise I18nValueError(
            "errors.setting.rateUnit",
            f"「登录限流」格式应为 次数/second|minute|hour（次数>=1），当前值：{raw!r}",
            p1=repr(raw),
        )
    return f"{limit}/{unit}"


_DIGIT_DOT_RE = re.compile(r"^[0-9.]+$")
_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_S3_REGION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _has_control_chars(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def parse_proxy_url(raw: str | None, label: str = "出口代理", label_en: str | None = None) -> str:
    """校验出口代理地址：空视为未填（返回 ""）；非空须为合法 http(s):// URL。非法抛 ValueError。"""
    v = (raw or "").strip()
    if not v:
        return ""
    if not (v.startswith("http://") or v.startswith("https://")):
        raise I18nValueError(
            "errors.setting.proxyScheme",
            f"「{label}」须以 http:// 或 https:// 开头，当前值：{raw!r}",
            p1=label_en or label,
            p2=repr(raw),
        )
    if len(v) > 500:
        raise I18nValueError(
            "errors.setting.proxyTooLong",
            f"「{label}」过长（最多 500 字符）",
            p1=label_en or label,
        )
    if _has_control_chars(v):
        raise I18nValueError(
            "errors.setting.proxyInvalid",
            f"「{label}」包含非法控制字符：{raw!r}",
            p1=label_en or label,
            p2=repr(raw),
        )
    try:
        parsed = urlsplit(v)
        port = parsed.port
    except ValueError:
        raise I18nValueError(
            "errors.setting.proxyInvalid",
            f"「{label}」地址或端口格式非法：{raw!r}",
            p1=label_en or label,
            p2=repr(raw),
        )
    host = (parsed.hostname or "").strip().rstrip(".")
    if not host or parsed.query or parsed.fragment or (port is not None and not (1 <= port <= 65535)):
        raise I18nValueError(
            "errors.setting.proxyInvalid",
            f"「{label}」地址格式非法：{raw!r}",
            p1=label_en or label,
            p2=repr(raw),
        )
    if _DIGIT_DOT_RE.fullmatch(host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise I18nValueError(
                "errors.setting.proxyInvalid",
                f"「{label}」包含非法 IP 地址：{raw!r}",
                p1=label_en or label,
                p2=repr(raw),
            )
    return v


def parse_allowlist_entry(raw: str) -> str:
    """兼容入口：委托给 outbound_guard.parse_outbound_entry 校验单条目（支持可选 :端口）。"""
    return parse_outbound_entry(raw)


def parse_s3_endpoint(raw: str | None) -> str:
    v = (raw or "").strip()
    if not v:
        return ""
    if not (v.startswith("http://") or v.startswith("https://")) or len(v) > 500 or _has_control_chars(v):
        raise I18nValueError(
            "errors.setting.s3EndpointInvalid",
            f"「S3 服务地址」格式非法（须以 http:// 或 https:// 开头）：{raw!r}",
            p1=repr(raw),
        )
    try:
        parsed = urlsplit(v)
        port = parsed.port
    except ValueError:
        raise I18nValueError(
            "errors.setting.s3EndpointInvalid",
            f"「S3 服务地址」端口非法：{raw!r}",
            p1=repr(raw),
        )
    host = (parsed.hostname or "").strip().rstrip(".")
    if (
        not host
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or (port is not None and not (1 <= port <= 65535))
    ):
        raise I18nValueError(
            "errors.setting.s3EndpointInvalid",
            f"「S3 服务地址」格式非法：{raw!r}",
            p1=repr(raw),
        )
    if _DIGIT_DOT_RE.fullmatch(host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise I18nValueError(
                "errors.setting.s3EndpointInvalid",
                f"「S3 服务地址」包含非法 IP 地址：{raw!r}",
                p1=repr(raw),
            )
    return v.rstrip("/")


def parse_s3_bucket(raw: str | None) -> str:
    v = (raw or "").strip()
    if not v:
        return ""
    if not _S3_BUCKET_RE.fullmatch(v) or ".." in v:
        raise I18nValueError(
            "errors.setting.s3BucketInvalid",
            f"「S3 存储桶」格式非法（3-63 字符，小写字母/数字/连字符）：{raw!r}",
            p1=repr(raw),
        )
    return v


def parse_s3_region(raw: str | None) -> str:
    v = (raw or "").strip()
    if not v:
        return ""
    if not _S3_REGION_RE.fullmatch(v):
        raise I18nValueError(
            "errors.setting.s3RegionInvalid",
            f"「S3 区域」格式非法：{raw!r}",
            p1=repr(raw),
        )
    return v


def parse_s3_path_prefix(raw: str | None) -> str:
    v = (raw or "").strip()
    if not v:
        return ""
    if _has_control_chars(v) or "\\" in v or len(v) > 200:
        raise I18nValueError(
            "errors.setting.s3PrefixInvalid",
            f"「S3 路径前缀」格式非法：{raw!r}",
            p1=repr(raw),
        )
    cleaned = v.strip("/")
    if not cleaned:
        return ""
    parts = cleaned.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise I18nValueError(
            "errors.setting.s3PrefixInvalid",
            f"「S3 路径前缀」不能包含路径穿越或空段：{raw!r}",
            p1=repr(raw),
        )
    return "/".join(parts)


def parse_sqlite_data_dir(raw: str | None) -> str:
    v = (raw or "").strip()
    if not v:
        return ""
    if _has_control_chars(v) or len(v) > 500:
        raise I18nValueError(
            "errors.setting.sqliteDirInvalid",
            f"「sqlite 数据目录」包含非法字符：{raw!r}",
            p1=repr(raw),
        )
    normalized = v.replace("\\", "/")
    if ".." in [seg for seg in normalized.split("/") if seg]:
        raise I18nValueError(
            "errors.setting.sqliteDirInvalid",
            f"「sqlite 数据目录」不能包含 .. 路径段：{raw!r}",
            p1=repr(raw),
        )
    return os.path.normpath(v)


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


async def load_all_stored_values(session: AsyncSession) -> dict[str, str]:
    """一次查询读取全部系统设置键值（带短 TTL + epoch 校验；本事务未 flush/未提交写时跳过缓存）。"""
    sync_sess = getattr(session, "sync_session", session)
    has_pending = any(
        isinstance(obj, SystemSetting)
        for attr in ("new", "dirty", "deleted")
        for obj in getattr(sync_sess, attr, ()) or ()
    )
    if has_pending:
        await session.flush()
    info = getattr(sync_sess, "info", None)
    is_dirty = bool(isinstance(info, dict) and info.get("_settings_cache_dirty"))
    ep: int | None = None
    if not is_dirty:
        cached = get_cached_map()
        if cached is not None:
            return cached
        ep = current_epoch()
    try:
        rows = (
            await session.execute(select(SystemSetting.key, SystemSetting.value))
        ).all()
        mapping = {k: v for k, v in rows if v is not None}
        if not is_dirty:
            put_cached_map(mapping, expected_epoch=ep)
        return mapping
    except (OperationalError, ProgrammingError, DBAPIError) as e:
        if not _is_missing_table(e):
            raise
        await session.rollback()
        try:
            await _ensure_table(session)
        except Exception:
            logger.warning("系统设置表自愈建表失败", exc_info=True)
        return {}


async def get_stored_value(session: AsyncSession, key: str) -> str | None:
    """读库里原始字符串；表不存在时自愈建表后返回 None（按默认值处理）。"""
    vals = await load_all_stored_values(session)
    return vals.get(key)


def _coerce(key: str, stored: str | None):
    """按 type 把库值/默认值转成 bool|int|str（非法库值回退默认值，不炸页面）。"""
    meta = SETTING_DEFS[key]
    raw = stored if stored is not None else meta["default"]
    try:
        if meta["type"] == "bool":
            return parse_bool(raw, False)
        if meta["type"] == "int":
            return parse_int(raw, key)
        if meta["type"] == "backend":
            # 与写路径同口径：精确匹配，非法库值回退默认（不炸页面）
            v = str(raw)
            if v not in ("db", "local", "s3"):
                raise ValueError(v)
            return v
        return raw
    except ValueError:
        logger.warning("系统设置 %s 库值非法(%r)，回退默认值", key, raw)
        if meta["type"] == "bool":
            return parse_bool(meta["default"], False)
        if meta["type"] == "int":
            return int(meta["default"])
        return meta["default"]  # pragma: no cover - str型永不抛ValueError，防御性回退


async def get_effective_settings(session: AsyncSession) -> list[dict]:
    """返回全部注册项：库值 + 生效值 + 来源（db/env/default），供管理页渲染。

        中英双列同时返回（`label`/`label_en`、`description`/`description_en`、
        `group`/`group_en`、`placeholder`/`placeholder_en`）：界面上这些都
        只返中文等于英文界面整页漏译。为什么不走 message_key：
        这些是内容而非错误码，且新增注册项时把中英写在一处，比另维护一张键表
        更不容易漏 —— 译名与定义同文件，评审时一眼能看到缺没缺。
    """
    s = get_settings()
    all_vals = await load_all_stored_values(session)
    items: list[dict] = []
    # 兼容未迁移的旧库键（DB outbound_* 为空时读取）
    legacy_priv_vals = {
        k: all_vals.get(k)
        for k in ("ai_allow_private_urls", "http_allow_private", "db_allow_private")
    }
    legacy_list_vals = {
        k: all_vals.get(k)
        for k in ("http_allowlist", "db_allowlist")
    }
    def _safe_legacy_bool(v: str | None) -> bool:
        try:
            return parse_bool(v, False)
        except ValueError:
            return False

    for key, meta in SETTING_DEFS.items():
        stored = all_vals.get(key)
        if key == "outbound_allow_private":
            if stored is not None:
                effective, source = _coerce(key, stored), "db"
            elif "SIMMOCK_OUTBOUND_ALLOW_PRIVATE" in os.environ or s.outbound_allow_private:
                effective, source = bool(s.outbound_allow_private), "env"
            elif any(v is not None for v in legacy_priv_vals.values()):
                effective = any(_safe_legacy_bool(v) for v in legacy_priv_vals.values() if v is not None)
                source = "db"
            elif s.ai_allow_private_urls or s.http_allow_private or s.db_allow_private:
                effective, source = True, "env"
            else:
                effective, source = _coerce(key, None), "default"
        elif key == "outbound_allowlist":
            if stored is not None:
                effective, source = _coerce(key, stored), "db"
            elif "SIMMOCK_OUTBOUND_ALLOWLIST" in os.environ or s.outbound_allowlist.strip():
                effective, source = ",".join(_merge_lists_tolerant(s.outbound_allowlist)), "env"
            elif any(v is not None for v in legacy_list_vals.values()):
                effective = ",".join(
                    _merge_lists_tolerant(*(v for v in legacy_list_vals.values() if v))
                )
                source = "db"
            elif s.http_allowlist.strip() or s.db_allowlist.strip():
                effective = ",".join(_merge_lists_tolerant(s.http_allowlist, s.db_allowlist))
                source = "env"
            else:
                effective, source = _coerce(key, None), "default"
        elif key == "outbound_denylist":
            if stored is not None:
                effective, source = _coerce(key, stored), "db"
            elif "SIMMOCK_OUTBOUND_DENYLIST" in os.environ or s.outbound_denylist.strip():
                effective, source = ",".join(_merge_lists_tolerant(s.outbound_denylist)), "env"
            else:
                effective, source = _coerce(key, None), "default"
        elif key == "sqlite_data_dir" and stored is None and s.sqlite_data_dir:
            effective, source = s.sqlite_data_dir, "env"
        elif key == "mock_allow_write_steps" and stored is None and (
            "SIMMOCK_MOCK_ALLOW_WRITE_STEPS" in os.environ or s.mock_allow_write_steps
        ):
            effective, source = bool(s.mock_allow_write_steps), "env"
        elif stored is not None:
            effective, source = _coerce(key, stored), "db"
        else:
            effective, source = _coerce(key, None), "default"
        item = {
            "key": key,
            "type": meta["type"],
            "label": meta["label"],
            "label_en": meta.get("label_en") or meta["label"],
            "description": meta["description"],
            "description_en": meta.get("description_en") or meta["description"],
            "group": meta.get("group", "通用"),
            "group_en": meta.get("group_en") or meta.get("group", "通用"),
            "min": meta.get("min"),
            "max": meta.get("max"),
            "placeholder": meta.get("placeholder", ""),
            "placeholder_en": meta.get("placeholder_en") or meta.get("placeholder", ""),
            "value": stored if stored is not None else meta["default"],
            "effective": effective,
            "source": source,
        }
        items.append(item)
    return items


async def set_setting(session: AsyncSession, key: str, value: str, user_id: int | None) -> dict:
    """校验 + 落库（upsert）。key 未注册或值非法直接抛 ValueError（路由层转 400）。"""
    meta = SETTING_DEFS.get(key)
    if meta is None:
        raise I18nValueError(
            "errors.setting.unknownKey",
            f"未知的配置项：{key}",
            p1=str(key),
        )
    raw = value.strip() if isinstance(value, str) else value
    if meta["type"] == "bool":
        parsed = parse_bool(raw if isinstance(raw, str) else str(raw), False)  # 非法直接抛
        norm = "true" if parsed else "false"
        effective: bool | int | str = parsed
    elif meta["type"] == "int":
        effective = parse_int(raw, key)  # 非法/越界直接抛
        norm = str(effective)
    elif meta["type"] == "backend":
        # 枚举精确匹配，不做大小写/空白归一：静默改写会掩盖手工 PUT 的笔误
        # （设置页下拉只产 db/local/s3，此处宽松只会养成脏数据）。
        v = str(raw)
        if v not in ("db", "local", "s3"):
            raise I18nValueError(
                "errors.setting.backendInvalid",
                f"「{meta['label']}」应为 db/local/s3 之一，当前值：{raw!r}",
                p1=meta.get("label_en") or meta["label"],
                p2=repr(raw),
            )
        norm = v
        effective = v
    elif key == "login_rate_limit":
        norm = parse_rate_limit(raw)  # 非法直接抛
        effective = norm
    elif key == "ai_default_proxy":
        norm = parse_proxy_url(
            raw if isinstance(raw, str) else str(raw),
            "AI 全局默认出口代理",
            meta.get("label_en") or None,
        )
        effective = norm
    elif key in ("outbound_allowlist", "outbound_denylist"):
        # 逗号分隔存库：逐条严格校验（非法整单 400），空串视为清空。
        text = raw if isinstance(raw, str) else str(raw)
        norm = ",".join(parse_list_strict(text))
        effective = norm
    elif key == "storage_s3_endpoint":
        norm = parse_s3_endpoint(raw if isinstance(raw, str) else str(raw))
        effective = norm
    elif key == "storage_s3_bucket":
        norm = parse_s3_bucket(raw if isinstance(raw, str) else str(raw))
        effective = norm
    elif key == "storage_s3_region":
        norm = parse_s3_region(raw if isinstance(raw, str) else str(raw))
        effective = norm
    elif key == "storage_s3_path_prefix":
        norm = parse_s3_path_prefix(raw if isinstance(raw, str) else str(raw))
        effective = norm
    elif key == "sqlite_data_dir":
        norm = parse_sqlite_data_dir(raw if isinstance(raw, str) else str(raw))
        effective = norm
    else:
        # 当前注册表无其它 str 型：bool/int/backend/专属分支已全覆盖，此为防御兜底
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
            raise I18nValueError(
                "errors.setting.tableUnavailable",
                "系统设置表不可用（缺少建表权限？请先导入 simmock_schema.sql 初始化数据库）",
            )
    if row is None:
        row = SystemSetting(key=key, value=norm, updated_by=user_id)
        session.add(row)
    else:
        row.value = norm
        row.updated_by = user_id
    await session.commit()
    clear_cache()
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
    """出站是否放行内网（兼容入口，统一走 outbound_guard.get_outbound_policy_async）。"""
    try:
        policy = await get_outbound_policy_async()
        return policy.allow_private
    except Exception:
        logger.warning("读取统一出站内网开关失败，fail-closed", exc_info=True)
        return False
