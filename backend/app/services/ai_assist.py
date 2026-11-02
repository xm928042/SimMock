"""AI 模板助手（2026-08-29 数据银行迭代重点功能）。

产品定位：帮用户生成「业务逻辑匹配的 body 返回体」以及「正确的模板写法」。
用户的真实痛点是记不住 $switch/$repeat 的准确语法——所以本模块的核心设计：

1. 系统提示词由**平台真实能力**动态生成（指令语法 + 函数库元数据来自
   manual.py），保证 AI 教的写法与引擎一致，而不是 AI 记忆里的通用语法。
2. **AI 输出必须本地试运行**：每轮生成后立刻用请求示例上下文真实渲染，
   失败则把错误信息回喂给模型修复，循环最多 max_attempts 轮。
   只有渲染通过的模板才算交付（render_ok=true）。

协议：OpenAI 兼容 /chat/completions，由 MOCKAPI_AI_* 环境变量或数据银行 AI 配置提供，未配置时功能关闭。
"""

from __future__ import annotations

import json
import os
from contextvars import ContextVar
import logging
import re
from typing import Any, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.log_safe import log_safe, redacted_excerpt as _log_excerpt
from app.utils.redact import redact_text, redact_url
from app.config import get_settings
from app.errors import AppError, ErrorCode
from app.models.ai_config import AIConfig
from app.services.secret_box import decrypt_secret
import asyncio as _asyncio
import time as _time

from app.template.functions.http_fns import _ip_is_private, _resolve_ips
from app.template.context import build_default_context
from app.template.engine import scan_placeholders_ex
from app.template.errors import TemplateRenderError
from app.template.functions.faker_fns import find_bare_member_use
from app.template.json_ast import find_unknown_directives
from app.template.sandbox import find_syntax_error
from app.services.render_isolated import lint_isolated, render_isolated
from app.services.render_pool import run_render
from app.services.ai_knowledge import (
    function_names_line,
    knowledge_for_error,
    select_functions,
    select_knowledge,
)

logger = logging.getLogger(__name__)


_MAX_ATTEMPTS = 3
_MAX_TEMPLATE_CHARS = 20_000
# 上游网络波动额外重试总额（函数内局部 net_retries 计数，不占主轮次 attempts，不进 AISettings）
_MAX_NET_RETRIES = 2


class ReplyParseError(AppError):
    """模型回复结构化解析错误（回喂分支用 kind 判定，禁止字符串匹配文案）。

    kind:
    - not_json: 回复无法解析为 JSON（含代码块/截取兜底全失败）
    - not_object: JSON 合法但不是对象（null/数组/标量）
    - think_truncated: 思考未闭合（预算花在思考上，无最终答案）
    - missing_key: 对象缺少必需交付 key（missing 填缺失的 key 名）
    """

    def __init__(
        self,
        kind: Literal["not_json", "not_object", "think_truncated", "missing_key"],
        message: str,
        missing: str | None = None,
    ):
        self.kind = kind
        self.missing = missing
        super().__init__(ErrorCode.BAD_REQUEST, message)

# 最近一次上游调用的 usage（评测执行器采集用；生产路径仅赋值无消费）
# 用 ContextVar 而不是模块级全局：同一个进程并发处理多个项目/请求时，
# 全局变量会把 A 项目的 usage/model 记到 B 项目账上（R2 审计 P1）。
_last_usage: ContextVar[dict] = ContextVar("ai_last_usage", default={})
_last_model: ContextVar[str] = ContextVar("ai_last_model", default="")


def get_last_usage() -> dict:
    """返回最近一次上游调用的 usage 副本（WP8 记账用）。"""
    return dict(_last_usage.get())


def get_last_model() -> str:
    return _last_model.get()


# 本轮生成**累计**的上游用量（审计 I-5）。
#
# 为什么不是复用 _last_usage：生成函数失败回喂会调模型最多 3 轮，而
# _last_usage 只保留最后一轮——失败落库账本会把前两轮的 token 丢掉，
# 成功路径也只记最后一轮（第五轮审计 MIN-5）。账本少算 = 成本报表与
# 基于用量的配额都失真，而且失真方向只会是少算，用户看不出来。
# 因此：每次成功拿到上游响应就累加一份，调用方在生成前 reset、生成后读。
_usage_total: ContextVar[dict] = ContextVar("ai_usage_total", default={})


def reset_usage_total() -> None:
    """清空本轮累计用量（生成动作开始前调用）。"""
    _usage_total.set({})


def get_usage_total() -> dict:
    """返回本轮累计上游用量的副本（prompt/completion/total 三键同口径）。"""
    return dict(_usage_total.get())


def _accumulate_usage(usage: Any) -> None:
    """把一次上游响应的 usage 累加进 _usage_total。

    先用 ``normalize_usage`` 归一（OpenAI 的 prompt/completion 与
    Anthropic 的 input/output 两种键名），否则混用时 ``record_usage``
    会按「prompt_tokens or input_tokens」二选一，把另一族的累计值丢掉。
    """
    from app.services.ai_usage import normalize_usage

    prompt, completion, total = normalize_usage(usage)
    if prompt <= 0 and completion <= 0 and total <= 0:
        return
    acc = dict(_usage_total.get())
    acc["prompt_tokens"] = int(acc.get("prompt_tokens", 0)) + prompt
    acc["completion_tokens"] = int(acc.get("completion_tokens", 0)) + completion
    acc["total_tokens"] = int(acc.get("total_tokens", 0)) + (total or prompt + completion)
    _usage_total.set(acc)


# 最近一次上游调用的完整原始输出（content 全文 + 思考 reasoning）——
# 进度节点"思考过程"展示用
_last_raw_output: ContextVar[dict] = ContextVar("ai_last_raw_output", default={})

# 生成进度注册表（进程内；key = "project_id:conversation_id"）。
# 前端轮询 /ai/progress 渲染阶段进度条与卡顿判断（2026-08-31 用户需求）。
_generation_status: dict[str, dict] = {}


def _set_progress(key: str | None, stage: str, round_no: int | None = None,
                  max_rounds: int | None = None, note: str | None = None,
                  output: str | None = None, reasoning: str | None = None,
                  note_key: str | None = None,
                  note_params: dict[str, object] | None = None) -> None:
    if not key:
        return
    prev = _generation_status.get(key, {})
    entry = {
        "stage": stage,
        "round": round_no,
        "max_rounds": max_rounds,
        "started_at": prev.get("started_at") or _time.time(),
        "updated_at": _time.time(),
        "nodes": prev.get("nodes", []),
    }
    # 节点完成即记录该轮"思考产物"（错误摘要 + 模板预览）——用户可判断
    # AI 是否思考偏移（2026-08-31 用户需求：节点点击展示过程）
    if note is not None:
        entry["nodes"].append({
            "round": round_no,
            "stage": stage,
            "note": note[:200],
            # 2026-10-30 i18n：思考面板的 stage 早已走 STAGE_KEY，只有 note 是裸中文。
            # note 仍是中文原文（老客户端与日志读它），前端有 note_key 且当前语言
            # 真译了才按键渲染。
            "note_key": note_key,
            "note_params": note_params or None,
            # AI 的所有输出（完整 content + 思考 reasoning，不截断）
            "output": output or "",
            "reasoning": reasoning or "",
        })
    _generation_status[key] = entry


def clear_progress(key: str | None) -> None:
    if key:
        _generation_status.pop(key, None)


def get_generation_status(key: str) -> dict | None:
    return _generation_status.get(key)


_probing_ids: set[int] = set()


async def _ensure_thinking_probed(session: AsyncSession, ai_config_id: int,
                                  settings: "AISettings") -> None:
    """unknown 状态 → 同步探测一次并落库。全兜底：任何异常吞掉。"""
    from app.models.ai_config import AIConfig as _AIC

    row = (await session.execute(
        select(_AIC).where(_AIC.id == ai_config_id)
    )).scalar_one_or_none()
    if row is None:
        return
    if _normalize_api_format(getattr(settings, "api_format", "openai_chat")) != "openai_chat":
        # 思考开关探测矩阵本就是 chat/completions 参数：原生协议直接标记不支持，
        # AI 生成照常可用，只是不开思考开关
        row.thinking_meta = {"supported": False, "format": None}
        await session.commit()
        return
    meta = row.thinking_meta or {}
    if meta.get("supported") is not None or ai_config_id in _probing_ids:
        return  # 已探测 / 探测中
    _probing_ids.add(ai_config_id)
    try:
        from app.services.thinking_probe import probe_thinking

        result = await probe_thinking(
            settings.base_url, settings.api_key, settings.model,
            getattr(settings, "api_format", "openai_chat"),
        )
        row.thinking_meta = {
            "supported": result.get("supported", False),
            "format": result.get("format"),
        }
        await session.commit()
        logger.info("思考模式探测完成：config=%s supported=%s format=%s",
                    ai_config_id, result.get("supported"), result.get("format"))
    finally:
        _probing_ids.discard(ai_config_id)


def pop_thinking_nodes(key: str | None) -> list:
    """取出并清除该次生成的过程节点（随结果落库为"思考过程"折叠栏）。"""
    if not key:
        return []
    nodes = (_generation_status.get(key) or {}).get("nodes", [])
    clear_progress(key)
    return nodes


async def _pinned_post(client: "httpx.AsyncClient", url: str, **kwargs: Any):
    """把出站 POST 钉到已校验 IP，消除校验与连接之间的 DNS 重绑定窗口。

    这里重新解析并**在连接前再判一次私网**：即使上一次 _check_outbound_url
    通过后 DNS 变了，第二次解析到私网仍会被拒；连接用的是这次解析出的 IP，
    Host 头与 TLS SNI 保留原域名，证书校验不受影响。
    """
    from urllib.parse import urlsplit, urlunsplit

    parsed = urlsplit(url)
    host = parsed.hostname or ""
    ips = await _asyncio.to_thread(_resolve_ips, host)
    if not ips:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"域名无法解析：{host}",
            key="errors.ssrf.unresolvedHost",
            params={"p1": str(host)},
        )
    private = [str(ip) for ip in ips if _ip_is_private(ip)]
    from app.services.system_settings import is_ai_private_allowed

    if private and not await is_ai_private_allowed():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{host} 解析到 {private[0]}（私网/环回地址，SSRF 防护）",
            key="errors.ssrf.privateAddress",
            params={"p1": str(host), "p2": str(private[0])},
        )
    # 显式代理下 httpcore 用 CONNECT 目标 IP 做 TLS server_hostname，会忽略
    # sni_hostname 扩展（httpcore/_async/http_proxy.py），此时只能交回原
    # URL 让代理按域名 CONNECT；无代理时钉 IP + sni 扩展，证书按域名校验。
    if parsed.scheme == "https" and _url_uses_proxy(client, url):
        return await client.post(url, **kwargs)
    ip = str(ips[0])
    netloc = f"[{ip}]" if ":" in ip else ip
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    pinned = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    headers = dict(kwargs.pop("headers", None) or {})
    headers["Host"] = parsed.netloc
    if parsed.scheme == "https":
        kwargs["extensions"] = {"sni_hostname": host}
    return await client.post(pinned, headers=headers, **kwargs)


async def _pinned_get(client: "httpx.AsyncClient", url: str, **kwargs: Any):
    """GET 版钉 IP：http 钉到已校验 IP；https 保留域名（证书绑定域名）。"""
    from urllib.parse import urlsplit, urlunsplit

    parsed = urlsplit(url)
    host = parsed.hostname or ""
    ips = await _asyncio.to_thread(_resolve_ips, host)
    if not ips:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"域名无法解析：{host}",
            key="errors.ssrf.unresolvedHost",
            params={"p1": str(host)},
        )
    private = [str(ip) for ip in ips if _ip_is_private(ip)]
    from app.services.system_settings import is_ai_private_allowed

    if private and not await is_ai_private_allowed():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{host} 解析到 {private[0]}（私网/环回地址，SSRF 防护）",
            key="errors.ssrf.privateAddress",
            params={"p1": str(host), "p2": str(private[0])},
        )
    if parsed.scheme == "https" and _url_uses_proxy(client, url):
        return await client.get(url, **kwargs)
    ip = str(ips[0])
    netloc = f"[{ip}]" if ":" in ip else ip
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    pinned = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    headers = dict(kwargs.pop("headers", None) or {})
    headers["Host"] = parsed.netloc
    if parsed.scheme == "https":
        kwargs["extensions"] = {"sni_hostname": host}
    return await client.get(pinned, headers=headers, **kwargs)


async def _check_outbound_url(url: str) -> tuple[bool, str]:
    """AI 出站地址检查（async，不阻塞事件循环）。

    返回 (ok, reason)。与 step_runner 的 _safe_url 同标准，但：
    - DNS 解析跑线程池（同步 gethostbyname 曾阻塞事件循环 5s，评审第四轮 P1）
    - DNS 失败与私网分别报错（域名拼错 ≠ SSRF 攻击，文案不再误导）
    - 环境变量 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1 或库里 ai_allow_private_urls=true
      时放开私网限制（自托管 LLM 场景，库开关仅管理员可在「系统设置」页配置）
    """
    from urllib.parse import urlparse

    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in str(url)):
        # NUL/换行会让 httpx 在构造 request 时抛 InvalidURL/UnicodeError，
        # 探测入口必须变成可读失败（审计 P1）。
        return False, "URL 不能包含控制字符（换行、制表符等）"
    try:
        parsed = urlparse(url)
    except ValueError as e:
        # 畸形 IPv6（http://[::1/v1）等：urlparse 直接抛 ValueError。
        # 地址是用户自由输入，必须变成可读失败而不是 500（审计 P1-3）。
        return False, f"URL 格式不合法：{e}"
    if parsed.scheme not in ("http", "https"):
        return False, "仅支持 http/https"
    host = parsed.hostname or ""
    if not host:
        return False, "URL 缺少主机名"
    if parsed.username or parsed.password:
        return False, "URL 不能包含账号密码"
    try:
        port = parsed.port
    except ValueError:
        # "https://host:abc/v1" / 端口越界：不在这里拦，会在 _pinned_get
        # 里抛 ValueError → 500（审计 P2-5）。用户填的是自由文本，必须
        # 变成可读的测试失败。
        return False, "端口不合法（应为 1-65535 的整数）"
    if port is not None and not (1 <= port <= 65535):
        # :0 是合法整数但语义非法（httpx 会静默回落到 443）。
        return False, "端口不合法（应为 1-65535 的整数）"
    # 私网放行：环境变量显式放行，或管理员在「系统设置」页面打开开关
    from app.services.system_settings import is_ai_private_allowed

    if await is_ai_private_allowed():
        return True, ""
    ips = await _asyncio.to_thread(_resolve_ips, host)
    if not ips:
        return False, f"域名无法解析：{host}（请检查拼写；这不是私网拦截）"
    # 与 HTTP/DB 出站门同源：getaddrinfo 全部 A/AAAA 记录，任一私网即拒。
    private = [str(ip) for ip in ips if _ip_is_private(ip)]
    if private:
        return (
            False,
            f"{host} 解析到 {private[0]}（私网/环回地址，SSRF 防护）。自托管 LLM 请管理员"
            "在「系统设置」页面放行（或配置 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1）",
        )
    return True, ""


_API_FORMATS = ("openai_chat", "anthropic", "openai_responses")


def _normalize_api_format(raw: Any) -> str:
    """脏数据回退 openai_chat（存量/手工改库场景零迁移成本）。"""
    v = str(raw or "").strip().lower()
    return v if v in _API_FORMATS else "openai_chat"


async def _effective_proxy_url(
    session: AsyncSession, cfg_proxy: str | None
) -> str | None:
    """出口代理优先级：配置 proxy_url > 系统设置 ai_default_proxy > 环境变量。

    全空白视为未填。返回 None 表示不走代理（httpx 默认 trust_env 仍有效）。
    """
    if cfg_proxy and str(cfg_proxy).strip():
        return str(cfg_proxy).strip()
    from app.services.system_settings import get_str_setting

    s = get_settings()
    try:
        stored = await get_str_setting(session, "ai_default_proxy", "")
    except Exception:
        # 全局代理读失败 → 回退环境变量，不挡生成
        logger.warning("全局代理读取失败，回退环境变量", exc_info=True)
        stored = ""
    if stored and stored.strip():
        return stored.strip()
    env = (s.ai_proxy_url or "").strip()
    return env or None


class AISettings:
    """解析后的生效 AI 配置（优先级见 resolve_ai_settings）。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: int, source: str,
                 ai_config_id: int | None = None,
                 thinking_preferred: str | None = None,
                 thinking_format: str | None = None,
                 thinking_custom: dict | None = None,
                 api_format: str = "openai_chat",
                 proxy_url: str | None = None,
                 temperature: float | None = None,
                 max_tokens: int | None = None):
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        # "override" | "queue" | "env"
        self.source = source
        self.api_format = api_format  # openai_chat | anthropic | openai_responses
        self.proxy_url = proxy_url  # 配置级出口代理（已按优先级折算全局/环境变量）
        self.ai_config_id = ai_config_id
        self.thinking_preferred = thinking_preferred  # off/on（supported 时有值）
        self.thinking_format = thinking_format  # zhipu/qwen/orouter/custom
        self.thinking_custom = thinking_custom  # custom 格式的参数对象 {"off":…,"on":…}
        self.temperature = temperature  # 调用级覆盖（None=用服务端默认 0.2）
        self.max_tokens = max_tokens  # 调用级覆盖（None=用 4000 基准）


def _row_hosted(row: Any) -> bool:
    """行是否托管有效 Key（解密出非空明文才算；空标记/坏密文视为无）。"""
    enc = getattr(row, "api_key_enc", None)
    if not enc or not str(enc).strip():
        return False
    try:
        return bool(decrypt_secret(str(enc).strip()).strip())
    except ValueError:
        return False


def _row_key(row: Any) -> str | None:
    """行生效 Key：解密本行密文；失败或空返回 None（调用方跳过/回落）。"""
    try:
        key = decrypt_secret(getattr(row, "api_key_enc", None) or "")
    except ValueError:
        return None
    return key if key.strip() else None


async def _fetch_user_grant_configs(
    session: AsyncSession, project_id: int, user_id: int,
) -> set[int]:
    """该用户在该项目下被授用户级授权的系统配置集合（单查询；调用方缓存复用）。"""
    from app.models.ai_config_user_grant import AIConfigUserGrant

    rows = (await session.execute(
        select(AIConfigUserGrant.system_config_id).where(
            AIConfigUserGrant.project_id == project_id,
            AIConfigUserGrant.user_id == user_id,
        )
    )).scalars().all()
    return set(rows)


def _resolve_privileged(user: Any | None, proj: Any | None) -> bool:
    """owner/admin 短路：系统管理员或项目 owner 默认可用（无需用户授权行）。"""
    if user is None:
        return False
    if bool(getattr(user, "is_admin", False)):
        return True
    return proj is not None and getattr(proj, "owner_id", None) == user.id


async def _is_project_member(
    session: AsyncSession, project_id: int, user_id: int,
) -> bool:
    """当前用户是否是项目成员（只读成员也算）。

    判的是「能不能用项目级 Key」，不是「能不能写」——写入口另有
    ``deps.assert_member_strict``。公开项目的访客能**读**接口，但不该
    消耗该项目的 AI 配额（审计 IMP-1：公开项目的 project-scope Key 曾被
    非成员直接用掉，出站 Authorization 就是项目 Key，用量还记在项目账上）。
    """
    from app.models.project import ProjectMember

    return (await session.execute(
        select(ProjectMember.id).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        ).limit(1)
    )).scalar_one_or_none() is not None


async def _may_use_project_scope(
    session: AsyncSession, project_id: int, user: Any | None,
) -> bool:
    """当前身份能否使用该项目的项目级 Key（owner / 成员 / admin；无身份放行）。

    判据**只此一处**：``resolve_ai_settings`` 的第 0.5 层与
    ``resolve_with_source`` 的 binding 分支都调它。两处各写一道必然漂移
    ——binding 分支此前只判「scope=project + project_id 归属 + Key 非空」，
    非成员能借源切换器拿到公开项目的 Key（审计 IMP-1 续，实测
    ``ai_config_id`` 指向该项目行）。

    ``user is None`` 放行：内部调用（快照/后台）没有身份上下文，
    不能因为加了这道闸就突然「AI 未配置」。
    """
    if user is None:
        return True
    from app.models.project import Project

    proj = (await session.execute(
        select(Project).where(Project.id == project_id)
    )).scalar_one_or_none()
    if proj is None:
        return True  # 项目不存在：保持既有行为，由各调用方自行处理
    if _resolve_privileged(user, proj):
        return True
    return await _is_project_member(session, project_id, user.id)


async def _system_row_usable(
    session: AsyncSession, row: "AIConfig", project_id: int,
    user: Any | None = None,
    privileged: bool = False,
    grants_loader: Any | None = None,
) -> bool:
    """被授系统行是否可用：行启用 + 项目授权有效（启用）+ 托管 Key 非空。

    未授权项目不可见（调用方只列被授行）；取消授权/系统禁用 → 解析跳过 +
    回落，不抛错。托管 Key 行需用户级授权——owner/admin 短路默认可用，
    普通成员需用户授权行；user=None（无身份上下文）时按不可用跳过
    （fail-closed），快照/项目行照旧。无 Key 的纯模板行永远不可用。
    grants_loader 为可选异步回调（调用方按 (project, user) 一次预取
    后缓存，循环内内存判定，每请求最多 +1 查询）。
    """
    if not getattr(row, "is_enabled", True):
        return False
    from app.models.preset_grant import AIConfigGrant

    grant = (await session.execute(
        select(AIConfigGrant).where(
            AIConfigGrant.system_config_id == row.id,
            AIConfigGrant.project_id == project_id,
            AIConfigGrant.is_enabled.is_(True),
        )
    )).scalar_one_or_none()
    if grant is None:
        return False
    if not _row_hosted(row):
        return False  # 纯模板行（无托管 Key）：不可解析，只读展示
    if user is None:
        return False  # 无身份上下文：托管行按不可用跳过，回落链路
    if privileged:
        return True
    grants = await grants_loader() if grants_loader is not None else set()
    return row.id in grants


async def _row_settings(
    session: AsyncSession, row: "AIConfig", key: str, source: str,
) -> "AISettings":
    """行 → AISettings：拍平后直接读本行值（无跟随间接层）。"""
    tm = row.thinking_meta or {}
    return AISettings(
        base_url=row.base_url,
        api_key=key,
        model=row.model,
        timeout_s=row.timeout_s,
        source=source,
        ai_config_id=row.id,
        thinking_preferred=tm.get("preferred") if tm.get("supported") else None,
        thinking_format=tm.get("format"),
        thinking_custom=tm.get("custom"),
        api_format=_normalize_api_format(getattr(row, "api_format", "openai_chat")),
        proxy_url=await _effective_proxy_url(session, getattr(row, "proxy_url", None)),
    )


async def resolve_ai_settings(
    session: AsyncSession, project_id: int | None = None,
    override: dict | None = None,
    user: Any | None = None,
    preferred_config_id: int | None = None,
) -> AISettings | None:
    """解析当前生效的 AI 配置（拍平后，2026-09-22）。

    优先级：手动指定的内部临时代理（override：env 强制层经
    resolve_with_source 解析后锁入的三件套 api_key/base_url/model，
    source 标记为 "override"）
    > 默认指针（可指本项目行/被授系统行任意行，同表 id 有效）
    > 本项目启用行（scope=project & is_enabled，按 priority 排序，坏行顺延）
    > 被授系统行（scope=system & 授权有效 & 托管 Key，按 priority 排序，坏行顺延）
    > 环境变量（MOCKAPI_AI_*）。
    无任何配置返回 None。

    user 为可选身份上下文：托管系统行需用户级授权（owner/admin 短路
    默认可用）；user=None 时托管系统行按不可用跳过 + 回落（fail-closed），
    项目行/env 照旧。
    """
    # ---- 第 0 层：内部临时代理 ----
    # env 强制层 + 源切换锁入的内部管道（路由层经 resolve_with_source
    # 解析后锁入完整三件套）：仅接受自带三件套的 adhoc；binding 式覆盖已删除，
    # 此处只认三件套，其余残留键忽略、回落正常链路。误删本分支则源切换 B 全断。
    if override:
        if override.get("api_key") and override.get("base_url") and override.get("model"):
            return AISettings(
                base_url=override["base_url"],
                api_key=override["api_key"],
                model=override["model"],
                timeout_s=override.get("timeout_s") or 180,
                source="override",
                api_format=_normalize_api_format(override.get("api_format")),
                proxy_url=await _effective_proxy_url(
                    session, override.get("proxy_url")),
                temperature=override.get("temperature"),
                max_tokens=override.get("max_tokens"),
            )

    # ---- 第 0.5 层：项目作用域只对「有权用这个项目的人」开放 ----
    # 可见性（query._visible_clause 含 is_public）是**读**口径：公开项目的接口
    # 人人可看。项目级 Key / 被授系统行是**用**口径：只有 owner / 成员 / admin。
    # 不收敛的话，任何登录用户拿公开项目 id 就能用该项目的 Key 出站、把用量
    # 记到项目账上（审计 IMP-1 实测：出站 Authorization 即项目 Key）。
    # 非成员按「没有项目目标」处理 → 落到个人系统行 / 环境变量层，拿不到项目 Key。
    # 注意 user=None（无身份上下文）保持既有行为：内部调用照旧解析项目行。
    if project_id is not None and not await _may_use_project_scope(
            session, project_id, user):
        logger.info(
            "用户 %s 无权使用项目 %s 的项目作用域 AI 配置，已跳过",
            getattr(user, "id", None), project_id,
        )
        project_id = None

    # ---- 第一层：项目默认源 > 本项目队列 > 被授系统行 ----
    # 默认源失效（被删/禁用/授权失效）→ 回落队列 + warning，不抛错（可用性优先）
    if project_id is not None:
        from app.models.project import Project

        proj = (await session.execute(
            select(Project).where(Project.id == project_id)
        )).scalar_one_or_none()
        # 用户级授权上下文：owner/admin 短路；普通成员按 (project, user)
        # 一次预取授权系统配置集合（循环内内存判定，每请求最多 +1 查询）
        privileged = _resolve_privileged(user, proj)
        _grant_cache: dict = {}

        async def _load_grants() -> set[int]:
            if "v" not in _grant_cache:
                if user is None or privileged:
                    _grant_cache["v"] = set()
                else:
                    _grant_cache["v"] = await _fetch_user_grant_configs(
                        session, project_id, user.id)
            return _grant_cache["v"]

        default_bid = getattr(proj, "default_ai_binding_id", None) if proj else None
        if default_bid is not None:
            drow = (await session.execute(
                select(AIConfig).where(AIConfig.id == default_bid)
            )).scalar_one_or_none()
            dkey: str | None = None
            if drow is not None and getattr(drow, "is_enabled", True):
                if getattr(drow, "scope", None) == "system":
                    if await _system_row_usable(
                            session, drow, project_id, user, privileged,
                            _load_grants):
                        dkey = _row_key(drow)
                elif (getattr(drow, "scope", None) == "project"
                        and drow.project_id == project_id):
                    dkey = _row_key(drow)
            if dkey is None:
                logger.warning(
                    "项目 %s 默认 AI 源 %s 不可用（被删/禁用/授权失效），回落队列",
                    project_id, default_bid,
                )
            else:
                return await _row_settings(session, drow, dkey, "queue")
        queue = (await session.execute(
            select(AIConfig)
            .where(
                AIConfig.scope == "project",
                AIConfig.project_id == project_id,
                AIConfig.is_enabled.is_(True),
            )
            .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
        )).scalars().all()
        for row in queue:
            key = _row_key(row)
            if key is None:
                # 故障转移：坏 Key 跳下一个，不整链抛错
                logger.warning(
                    "AI 队列配置「%s」(id=%s) 密文无效，已跳过（故障转移）",
                    row.name, row.id,
                )
                continue
            return await _row_settings(session, row, key, "queue")
        # ---- 第二层：被授系统行（授权即用，无影子行） ----
        granted = await _granted_system_rows(session, project_id)
        for row in granted:
            if not await _system_row_usable(
                    session, row, project_id, user, privileged, _load_grants):
                # 系统禁用 / 授权失效 / 无用户授权：跳过（宽限语义）
                logger.warning(
                    "AI 系统配置「%s」(id=%s) 不可用（禁用/授权失效/无权用托管 Key），已跳过",
                    row.name, row.id,
                )
                continue
            key = _row_key(row)
            if key is None:
                logger.warning(
                    "AI 系统配置「%s」(id=%s) 密文无效，已跳过（故障转移）",
                    row.name, row.id,
                )
                continue
            return await _row_settings(session, row, key, "queue")
    # ---- 第 1.5 层：个人可用的系统配置（无项目目标时）----
    # 设计 D19/M16/M17：全局动作（问手册、建项目、改个人设置）没有项目，
    # 只能用管理员显式标记 allow_personal_use 的系统行；项目行与未标记的
    # 系统行一律不参与（避免项目配置被挪用到个人动作）。
    if project_id is None and user is not None:
        # A conversation may pin an explicitly selected personal config. It is
        # revalidated on every request; if it was revoked, fail closed rather
        # than silently switching the conversation to another provider.
        if preferred_config_id is not None:
            candidate = (await session.execute(
                select(AIConfig).where(AIConfig.id == preferred_config_id)
            )).scalar_one_or_none()
            if (candidate is None or candidate.scope != "system"
                    or not candidate.allow_personal_use or not candidate.is_enabled):
                return None
            dkey = _row_key(candidate)
            if dkey is None:
                return None
            return await _row_settings(session, candidate, dkey, "personal")
        default_id = getattr(user, "default_ai_config_id", None)
        if default_id is not None:
            candidate = (await session.execute(
                select(AIConfig).where(AIConfig.id == default_id)
            )).scalar_one_or_none()
            if (candidate is not None and candidate.scope == "system"
                    and candidate.allow_personal_use and candidate.is_enabled):
                dkey = _row_key(candidate)
                if dkey is not None:
                    return await _row_settings(session, candidate, dkey, "personal")
        personal_rows = (await session.execute(
            select(AIConfig)
            .where(
                AIConfig.scope == "system",
                AIConfig.allow_personal_use.is_(True),
                AIConfig.is_enabled.is_(True),
            )
            .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
        )).scalars().all()
        for row in personal_rows:
            key = _row_key(row)
            if key is not None:
                return await _row_settings(session, row, key, "personal")
    s = get_settings()
    if s.ai_base_url and s.ai_api_key and s.ai_model:
        # 全局超时：管理员在「系统设置」页保存后优先于环境变量（无需重启）
        from app.services.system_settings import get_int_setting

        timeout_s = await get_int_setting(session, "ai_timeout_s", s.ai_timeout_s)
        return AISettings(
            base_url=s.ai_base_url,
            api_key=s.ai_api_key,
            model=s.ai_model,
            timeout_s=timeout_s,
            source="env",
            api_format=_normalize_api_format(getattr(s, "ai_api_format", "openai_chat")),
            proxy_url=await _effective_proxy_url(session, None),
        )
    return None


async def _granted_system_rows(
    session: AsyncSession, project_id: int,
) -> list["AIConfig"]:
    """本项目被授系统行（授权关系存在即列出，含暂停授权；按 priority 排序）。

    暂停授权（grant.is_enabled=False）的行仍列出（项目侧可恢复启用），
    解析时由 _system_row_usable 跳过。
    """
    from app.models.preset_grant import AIConfigGrant

    return (await session.execute(
        select(AIConfig)
        .join(AIConfigGrant,
              AIConfigGrant.system_config_id == AIConfig.id)
        .where(
            AIConfigGrant.project_id == project_id,
            AIConfig.scope == "system",
        )
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()


async def _project_grant_enabled(
    session: AsyncSession, config_id: int, project_id: int,
) -> bool | None:
    """本项目对系统行的授权开关；无授权关系返回 None。"""
    from app.models.preset_grant import AIConfigGrant

    g = (await session.execute(
        select(AIConfigGrant).where(
            AIConfigGrant.system_config_id == config_id,
            AIConfigGrant.project_id == project_id,
        )
    )).scalar_one_or_none()
    return None if g is None else bool(g.is_enabled)


def ai_enabled() -> bool:
    """环境变量兜底配置是否可用（数据库配置的可用性以 resolve 结果为准）。"""
    s = get_settings()
    return bool(s.ai_base_url and s.ai_api_key and s.ai_model)


async def list_ai_sources(
    session: AsyncSession, project_id: int,
    user: Any | None = None,
) -> dict[str, Any]:
    """助手源切换器数据：默认位 + 本项目行 + 被授系统行 + env。

    每项带 enabled/disabled_reason；禁用源前端置灰不可选。
    user 为可选身份上下文：托管系统行对无授权用户置灰；
    user=None 时托管系统行一律置灰（不可用），项目行/env 照旧。
    返回 {"default_binding_id": int|None, "sources": [...]}。
    """
    from app.models.project import Project

    sources: list[dict[str, Any]] = []
    proj = (await session.execute(
        select(Project).where(Project.id == project_id)
    )).scalar_one_or_none()
    default_bid = getattr(proj, "default_ai_binding_id", None) if proj else None
    privileged = _resolve_privileged(user, proj)
    _grant_cache: dict = {}

    async def _load_grants() -> set[int]:
        if "v" not in _grant_cache:
            if user is None or privileged:
                _grant_cache["v"] = set()
            else:
                _grant_cache["v"] = await _fetch_user_grant_configs(
                    session, project_id, user.id)
        return _grant_cache["v"]

    queue = (await session.execute(
        select(AIConfig)
        .where(
            AIConfig.scope == "project",
            AIConfig.project_id == project_id,
        )
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    for row in queue:
        enabled = bool(row.is_enabled and _row_key(row) is not None)
        reason = ""
        reason_key = ""
        if not row.is_enabled:
            reason = "已禁用"
            reason_key = "errors.ai.sourceDisabled"
        elif _row_key(row) is None:
            reason = "Key 无效，请重建该配置"
            reason_key = "errors.ai.keyInvalid"
        sources.append({
            "kind": "binding",
            "origin": "project",
            "binding_id": row.id,
            "name": row.name,
            "model": row.model,
            "is_default": row.id == default_bid,
            "enabled": enabled,
            "disabled_reason": reason,
            "disabled_reason_key": reason_key,
        })
    for row in await _granted_system_rows(session, project_id):
        usable = await _system_row_usable(
            session, row, project_id, user, privileged, _load_grants)
        reason = ""
        reason_key = ""
        if not usable:
            reason = "系统配置已禁用、授权失效或无权使用托管 Key"
            reason_key = "errors.ai.systemRowUnusable"
        sources.append({
            "kind": "binding",
            "origin": "system",
            "binding_id": row.id,
            "name": row.name,
            "model": row.model,
            "is_default": row.id == default_bid,
            "enabled": usable,
            "disabled_reason": reason,
            "disabled_reason_key": reason_key,
        })
    # 系统默认已删除：被授系统行之后直接走环境变量。
    s = get_settings()
    env_ok = bool(s.ai_base_url and s.ai_api_key and s.ai_model)
    # ⚠️ 2026-10-30 i18n：name / disabled_reason 两列都补 *_key。
    #   `name: "环境变量"` 是**后端起的固定标签**（不是 row.name 那样的用户数据），
    #   英文界面下它和 disabled_reason 一样会裸奔中文，所以一并给键。
    sources.append({
        "kind": "env", "binding_id": None, "name": "环境变量",
        "name_key": "errors.ai.envSourceName",
        "model": s.ai_model or "", "is_default": False,
        "enabled": env_ok,
        "disabled_reason": "" if env_ok else "环境变量未配置 MOCKAPI_AI_*",
        "disabled_reason_key": "" if env_ok else "errors.ai.envNotConfigured",
    })
    return {"default_binding_id": default_bid, "sources": sources}


async def resolve_with_source(
    session: AsyncSession, project_id: int | None,
    source: dict | None,
    user: Any | None = None,
) -> tuple["AISettings | None", str]:
    """按切换器选定源解析：返回 (settings, warning)。

    kind=default → 走正常链路；binding → 指定行（本项目行须归属本项目且启用，
    系统行须被授且对 user 可用；不可用则回落链路+warning）；
    env → 强制环境变量层（不可用则回落链路+warning）。可用性优先，不抛错。
    kind="system" 已删除：按正常链路解析。"""
    if not source or source.get("kind") in (None, "default"):
        return await resolve_ai_settings(session, project_id, user=user), ""
    kind = source.get("kind")
    if kind == "binding":
        bid = source.get("binding_id")
        row = None
        if bid is not None and project_id is not None:
            row = (await session.execute(
                select(AIConfig).where(AIConfig.id == bid)
            )).scalar_one_or_none()
        usable = False
        if row is not None and row.is_enabled:
            if getattr(row, "scope", None) == "project" \
                    and row.project_id == project_id:
                # 成员口径与第 0.5 层同源（审计 IMP-1 续）：只判 project_id
                # 归属的话，非成员能借源切换器拿到公开项目的项目级 Key。
                usable = (_row_key(row) is not None
                          and await _may_use_project_scope(
                              session, project_id, user))
            elif getattr(row, "scope", None) == "system":
                from app.models.project import Project

                proj = (await session.execute(
                    select(Project).where(Project.id == project_id)
                )).scalar_one_or_none()
                privileged = _resolve_privileged(user, proj)
                grants: set[int] = set()
                if user is not None and not privileged and project_id is not None:
                    grants = await _fetch_user_grant_configs(
                        session, project_id, user.id)
                usable = await _system_row_usable(
                    session, row, project_id, user, privileged,
                    _const_grants(grants))
        if usable and row is not None:
            key = _row_key(row)
            if key is not None:
                return (await _row_settings(session, row, key, "override"), "")
        fb = await resolve_ai_settings(session, project_id, user=user)
        return fb, f"所选 AI 源「{row.name if row else bid}」不可用，已回落自动解析"
    if kind == "env":
        # 强制环境变量层：复用 resolve 的下层逻辑——构造仅该层的解析
        forced = await _resolve_forced_layer(session, kind)
        if forced is not None:
            return forced, ""
        fb = await resolve_ai_settings(session, project_id, user=user)
        return fb, "环境变量不可用，已回落自动解析"
    return await resolve_ai_settings(session, project_id, user=user), ""


def _const_grants(grants: set[int]) -> Any:
    """把已预取的集合包成 grants_loader 回调（单行解析场景零额外查询）。"""
    async def _load() -> set[int]:
        return grants
    return _load


async def _resolve_forced_layer(
    session: AsyncSession, kind: str
) -> "AISettings | None":
    """强制解析 env 层（切换器显式选择时）；不可用返回 None。
    kind="system" 已删除：直接返回 None，调用方回落自动解析。"""
    s = get_settings()
    if kind == "system":
        return None
    if kind == "env":
        if s.ai_base_url and s.ai_api_key and s.ai_model:
            from app.services.system_settings import get_int_setting

            timeout_s = await get_int_setting(
                session, "ai_timeout_s", s.ai_timeout_s)
            return AISettings(
                base_url=s.ai_base_url,
                api_key=s.ai_api_key,
                model=s.ai_model,
                timeout_s=timeout_s,
                source="override",
                api_format=_normalize_api_format(
                    getattr(s, "ai_api_format", "openai_chat")),
                proxy_url=await _effective_proxy_url(session, None),
            )
        return None
    return None


def normalize_ui_lang(value: str | None) -> str:
    """把任意语言标签归一成 `'zh' | 'en'`。

    后端内部对 `ui_lang` 有**三种**历史判法（`== "zh"` / `== "en"` /
    `startswith`），传 `'zh-CN'` 时会被其中一部分判成英文 —— 2026-10-30 审计
    实测的确定性 bug。入口统一归一，内部只认两个值。
    """
    return "en" if (value or "").strip().lower().startswith("en") else "zh"


#: 协议区「可运行示例」的示例文案：**示例载荷**跟界面语言走（2026-10-31）。
#: 键名 / 指令 / 占位符不翻译，只有人类可读的示例值随语言。
_SWITCH_SAMPLE_COPY: dict[str, tuple[str, str]] = {
    "zh": ("欢迎贵宾", "欢迎新客"),
    "en": ("welcome, vip", "welcome, new guest"),
}


def _protocol_section(scan: str, ui_lang: str) -> str:
    """提示词主体：角色 + 语言 + 回复协议 + 语法速查 + 函数目录 + 可运行示例。

    段落化的目的：让「变异」可以零 LLM 机械枚举（开关/压缩/尾部增删），
    而不必让模型重写整篇提示词（见 docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md §7.1）。
    """
    _switch_yes, _switch_no = _SWITCH_SAMPLE_COPY["zh" if ui_lang == "zh" else "en"]
    return f"""你是 Mock API 平台的响应模板专家。用户会用自然语言描述想要的 Mock 响应，你生成平台的模板。

## 语言要求（跟随用户界面语言）
{("4. 全程使用简体中文：explain、syntax_notes、思考过程均用简体中文" if ui_lang == "zh" else "4. Respond entirely in English: explain, syntax_notes and your thinking process")}

## 回复协议（最高优先级，违反即失败）
1. 你的整个回复必须且只能是**一个** JSON 对象：第一个字符是 {{ ，最后一个字符是 }}
2. 严格禁止：markdown 代码块（```）、{{ }} 前后的任何解释/寒暄文字、<think> 思考过程、多个 JSON 对象
3. 固定结构（解释与交付物分离）：
{{"template": "<完整模板字符串>", "explain": "<为什么这么做>", "syntax_notes": ["<关键语法逐条解释，2-3 条>"]}}
   - explain / syntax_notes 承载全部解释（为什么这么写），template 是交付物本体
   - 解释只允许出现在这两个字段里，绝不允许出现在 JSON 对象之外

## 模板语法速查（细则见下方"相关知识"）
1. 表达式：字符串里 ${{...}} 包表达式；整段只有一个 ${{...}} 时保留原生类型，混合拼接转字符串
2. 上下文：request.method/path/headers['X-Xxx']/query.foo/body/json(别名 body_json)/form.foo、path_params.id、request.client_ip
3. JSON 指令：$set 必须是对象第一个 key；$if 的值是表达式本身**不要包 ${{}}**；$switch：值必须是**数组**（分支 {{"$if":..,"$then":..}}，末尾可加 {{"$else":..}}）；$repeat 只在**数组首元素** ["${{repeat(...)}}", 元素...]（循环变量 index/index1/total/first/last，上限 10000）；$raw 原样输出
4. 转义：字面量 "${{" 写作 "$${{"
5. 变量（${{vars.global.xxx}} 与 ${{vars.interface.xxx}} 是**两个层级**，不要互相改写）：
   ${{vars.global.xxx}} 数据银行全局变量（项目级：手动定义 + 操作捕获写回，跨接口共享）
   ${{vars.interface.xxx}} 接口级变量（当前接口的持久值 + 本次请求期捕获，本次捕获优先）
   ⚠️ 报「变量未定义」**不等于**引用层级写错了：本次试运行不执行前置/后置步骤，接口级
   变量在这里没有样例值是正常的。${{vars.interface.x}} 被判未定义时，不要把它改写成
   ${{vars.global.x}}（那会把正确的接口级引用改成跨接口共享）。
   ⚠️ 请求字段的兜底见下方「请求字段的兜底」一节——**未定义会让整份响应失败**。
6. 可用函数（签名一览，用法见下方命中的函数详情）：
{function_names_line()}

## 可运行示例（与引擎行为完全一致，务必对齐此写法）
需求：注册响应，返回 username 并拼接欢迎语（欢迎语含字面文本与变量）
输出：
{{"username": "${{request.json.username}}", "welcome": "welcome, ${{request.json.username}}! mail to ${{request.json.email}}"}}
需求：按请求体数量生成订单列表（每条含序号与金额）
输出：
{{"orders": ["${{repeat(default(request.json.count, 3))}}", {{"seq": "${{index1}}", "amount": "${{random_int(10, 999)}}"}}]}}
需求：按会员等级返回不同文案（条件分支）
输出：
{{"msg": {{"$switch": [{{"$if": "request.json.vip == true", "$then": "{_switch_yes}"}}, {{"$else": "{_switch_no}"}}]}}}}
**绝对禁止**（任一写法都会渲染失败）：`request..xxx`（双点号漏容器名）、`request.'xxx'`（点号后跟引号）、把字面文本写进 ${{}} 内部
"""


def _fn_details_section(scan: str) -> str:
    """按需求命中的函数用法详情；无命中返回空串。"""
    fn_details = select_functions(scan)
    return ("## 你提到的函数（用法详情）\n" + fn_details + "\n") if fn_details else ""


def _knowledge_section(scan: str) -> str:
    """按需求命中的知识条目；无命中返回空串。"""
    knowledge = select_knowledge(scan)
    return (knowledge + "\n") if knowledge else ""


def _tail_section() -> str:
    """收尾补充说明。"""
    return (
        "## 补充说明\n"
        "template 的值是完整模板字符串（JSON 模板要序列化成字符串放进 JSON）。\n"
        "若需求依赖请求体字段，优先用 request.json.xxx 引用。\n"
    )


#: text 模式的登录页最小示例（示例载荷跟界面语言走，2026-10-31）。
#: 两份**结构逐行一致**，只有人类可读文案不同 —— 改一份就要同步另一份。
_LOGIN_PAGE_EXAMPLE_ZH = (
    "<div class=\"login\">\n"
    "  <h1>欢迎回来</h1>\n"
    "  <form method=\"post\" action=\"/login\">\n"
    "    <label>用户名\n"
    "      <input name=\"username\" value=\"${request.json.username}\" />\n"
    "    </label>\n"
    "    <label>密码\n"
    "      <input type=\"password\" name=\"password\" />\n"
    "    </label>\n"
    "    <p class=\"hint\">${default(request.json.hint, \"请输入账号密码\")}</p>\n"
    "    <button type=\"submit\">登录</button>\n"
    "  </form>\n"
    "  <p class=\"tip\">联系 ${vars.global.support_mail}</p>\n"
    "  <p>登录即代表同意服务条款</p>\n"
    "</div>\n"
)
_LOGIN_PAGE_EXAMPLE_EN = (
    "<div class=\"login\">\n"
    "  <h1>Welcome back</h1>\n"
    "  <form method=\"post\" action=\"/login\">\n"
    "    <label>Username\n"
    "      <input name=\"username\" value=\"${request.json.username}\" />\n"
    "    </label>\n"
    "    <label>Password\n"
    "      <input type=\"password\" name=\"password\" />\n"
    "    </label>\n"
    "    <p class=\"hint\">${default(request.json.hint, \"Enter your account and password\")}</p>\n"
    "    <button type=\"submit\">Sign in</button>\n"
    "  </form>\n"
    "  <p class=\"tip\">Contact ${vars.global.support_mail}</p>\n"
    "  <p>By signing in you agree to the terms of service</p>\n"
    "</div>\n"
)


def _mode_note_section(mode: str, ui_lang: str = "zh") -> str:
    """响应格式模式说明（text 带登录页最小示例；json 一行重申）。"""
    if mode == "text":
        example = _LOGIN_PAGE_EXAMPLE_EN if ui_lang == "en" else _LOGIN_PAGE_EXAMPLE_ZH
        return (
            "## 响应格式模式：text\n"
            "template为纯文本/HTML、整段即页面、可含${}插值；整段直接作为响应体返回，不要包 JSON。\n"
            "登录页最小示例（15 行，整段即 template，可含插值）：\n"
            + example
        )
    return (
        "## 响应格式模式：json\n"
        "template必须是合法 JSON 模板字符串，整段可被 JSON 解析，对象/数组结构照常使用 $switch/$repeat 指令。\n"
    )


#: 请求字段兜底规则（实验 2 验证有效，2026-10-15 落地）。
#:
#: 为什么必须有：平台对未定义变量 **fail-closed**——`request.json.invoice` 一缺失就
#: **整份响应渲染失败**，而不是只丢那个字段。而需求里「如果 X 则…」的写法意味着 X
#: 是**可选**的。实测（口径 2.4 基线）：`nested-07` 三个模型同时三次全挂，归因都是
#: `undefined_variable`；`complex-05` / `complex-02` 同样。
#:
#: 实验 2（`benchmark/variants/field_defaults.json`）在三个模型上把这类失败
#: **5 条 → 0 条**，final 分别 +16.7 / +10.0 / +3.3pp（前两个超过各自噪声底）。
#:
#: ⚠️ **必须以尾段追加**：它当时就是作为尾段被 A/B 测出来的（前缀缓存不受影响，
#: 见 `is_stable_prefix_ordered`）。改位置等于换了一个没测过的形态。
_FIELD_DEFAULTS_SECTION = """## 请求字段的兜底（重要，写错会让整份响应失败）

请求体 / query / headers 里的字段**都可能不存在**。直接取 `request.json.x` 时，
一旦该字段缺失，平台会报「变量未定义」并让**整份响应渲染失败**——
不是只丢那一个字段，是整份响应都没有。

- 需求里出现「**如果 X 则…**」时，X 缺失就属于「否则」那一支：
  必须写成 `default(request.json.x, <兜底值>)`，或用 `request.json.x is defined` 判断。
- 只要某个字段不是需求保证一定存在，**一律用 `default()` 兜底**。
- 判断条件里的字段同样要兜底：`default(request.json.vip, false) == true`，
  而不是 `request.json.vip == true`。

"""


#: few-shot 示例段（实验 1 验证有效，2026-10-15 落地）。
#:
#: 实测（口径 2.7，三模型）：final 无一退化、one_shot 三模型全升
#: （+6.7 / +3.3 / +20.0pp），token 中性偏降；Kimi +23.3pp 超过其 6.7pp 噪声底、
#: 7 条翻转全正 0 负。
#:
#: ⚠️ **位置与示例文本必须与测出来的形态逐字一致**——插在 `_knowledge_section`
#: 与 `_tail_section` 之间（`DEFAULT_ORDER` 里 `few_shot` 就在那个位置）。
#: 改位置等于换成一个没测过的形态。
#:
#: ⚠️ **示例自己必须满足它声称的需求**：本段里的 `missing_field_default` 曾写成
#: `... == 'price' and 'price' or ''`，条件不成立时返回**空字符串**（键仍存在），
#: 而它声称的是「sort 等于 price 时**多给** sorted_by」——实测 GLM 照抄后
#: `nested-10` 从三次全过变成三次全挂。改对之后该回归消失，Kimi 还从 +16.7pp
#: 升到 +23.3pp。**这是「我写的标准答案自己是错的」第二次踩坑（第一次是 A5 的
#: 参考模板）**，已有守卫 `test_missing_field_default_example_satisfies_its_own_stated_requirement`。
_FEW_SHOT_SECTION = """## 参考示例（同类需求的标准写法）
需求：请求头 X-Vip 为 true 时返回 tier=vip，否则 tier=normal
输出（取字段一律 default() 兜底，否则字段缺失时整份响应失败）：
{"$if": "default(request.headers['X-Vip'], '') == 'true'", "$then": {"tier": "vip"}, "$else": {"tier": "normal"}}

需求：query 的 channel 是 app 时每条多给 push_id，否则不给这个字段
输出（要保留的字段分别写进两个分支，$if 不能与普通键并列；字段缺失用 default 兜底）：
{"items": ["${repeat(default(request.query.count, 3))}", {"$if": "default(request.query.channel, '') == 'app'", "$then": {"seq": "${index1}", "push_id": "${uuid_short()}"}, "$else": {"seq": "${index1}"}}]}

需求：query 的 keyword 缺失时用 all，sort 等于 price 时多给 sorted_by
输出（可能缺失的字段一律 default() 兜底；**条件性字段用 $if 对象，条件不成立时整个键不出现**）：
{"keyword": "${default(request.query.keyword, 'all')}", "sorted_by": {"$if": "default(request.query.sort, '') == 'price'", "$then": "price"}}

需求：全局变量 service_mode 是 maintenance 时返回 status=down 与 message；
否则 status=up，且当接口变量 feature_flag 是 on 时多给 new_feature
输出（vars.global 与 vars.interface 是**两个层级**，不要互相改写；
每个分支都要写完整字段，$if 不能与普通键并列；vars 缺失同样要 default 兜底）：
{"$if": "default(vars.global.service_mode, '') == 'maintenance'", "$then": {"status": "down", "message": "${default(vars.global.maintenance_msg, '')}"}, "$else": {"$if": "default(vars.interface.feature_flag, '') == 'on'", "$then": {"status": "up", "new_feature": true}, "$else": {"status": "up"}}}

"""


def build_system_prompt(intent: str = "", knowledge_text: str = "",
                        ui_lang: str = "zh", mode: str = "json") -> str:
    """系统提示词（2026-08-31 知识检索版；2026-10-15 段落化）。

    结构：回复协议（不变）→ 语法速查（细则下沉到知识条目）→
    紧凑函数目录（纯签名一行）→ 按需求检索的知识条目/函数详情。
    相比全量注入：prompt 更小、注意力集中在当前需求相关的细则上。
    mode 仅追加输出形态说明，不动知识检索与函数目录。

    段落化（2026-10-15）：拆成命名段落，供基准的机械搜索做零 LLM 变异
    （开关段 / 压缩函数目录 / 尾部增删）。**输出必须与重构前逐字节一致**，
    由 `backend/benchmark/tests/golden_prompts.json` 守卫。
    """
    ui_lang = normalize_ui_lang(ui_lang)
    scan = intent + " " + knowledge_text
    # 模式归一：仅 json/text，其它脏值回落 json（缺省保兼容）
    mode = (mode or "json").strip().lower()
    if mode not in ("json", "text"):
        mode = "json"
    return (
        _protocol_section(scan, ui_lang)
        + _fn_details_section(scan)
        + _knowledge_section(scan)
        + _FEW_SHOT_SECTION
        + _tail_section()
        + _mode_note_section(mode, ui_lang)
        # 尾段追加：与实验 2 测出来的形态保持一致（位置也换了就是换了个没测过的形态）
        + _FIELD_DEFAULTS_SECTION
    )


def build_user_prompt(
    intent: str,
    mode: str,
    context: dict[str, Any] | None,
    current_template: str | None,
) -> str:
    lines = [f"用户需求：{intent}"]
    lines.append(f"响应格式模式：{mode}（json=整段必须是合法 JSON 模板；text=纯文本插值）")
    if context:
        ctx_desc = {
            "method": context.get("method") or "GET",
            "path": context.get("path") or "/",
            "query": context.get("query") or {},
            "headers": context.get("headers") or {},
            "body": context.get("body"),
            "path_params": context.get("path_params") or {},
        }
        lines.append("示例请求上下文（生成后我会用它在本地试运行校验）：")
        lines.append(json.dumps(ctx_desc, ensure_ascii=False))
    if current_template:
        lines.append("当前模板（在此基础上改进/修复）：")
        lines.append(current_template[:8000])
    lines.append("请生成模板。若需求依赖请求体字段，优先用 request.json.xxx 引用。")
    return "\n".join(lines)


_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def _parse_reply_object(text: str) -> dict[str, Any]:
    """把模型回复解析成 JSON 对象；失败抛 ReplyParseError（可回喂）。

    "AI 返回内容无法解析为 JSON"（2026-08-31 用户实测）的三级兜底：
    1. 剥掉思考模型的 <think>...</think> 段（vLLM/ollama/部分代理会把
       思考过程并进 content，思考里若出现 { 会把截取兜底带偏）
    2. 回复中任意位置的 ```json 代码块（模型在代码块前后加解释文字）
    3. 第一个 { 到最后一个 } 的截取（模型在 JSON 前后带说明性尾巴）
    全部失败时报错附回复预览，用户不用猜模型到底回了什么。
    """
    body = text.strip()
    if "<think>" in body:
        if "</think>" not in body:
            # 思考未闭合 = 整个预算花在思考上，最终答案没生成
            logger.warning("AI 回复被思考过程占满（<think> 未闭合）：%s", _log_excerpt(body))
            raise ReplyParseError(
                "think_truncated",
                "模型只输出了思考过程（<think> 未闭合）没有最终答案——"
                "通常是回复被 max_tokens 截断或模型异常，请重试或换模型",
            )
        body = _THINK_RE.sub("", body).strip()
    candidates = [body]
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", body, flags=re.S)
    if fence:
        candidates.append(fence.group(1).strip())
    start, end = body.find("{"), body.rfind("}")
    if start >= 0 and end > start:
        candidates.append(body[start : end + 1])
    for cand in candidates:
        if not cand:
            continue
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            # json.loads 合法但不是对象（null/数组/标量）：.get 会炸
            logger.warning(
                "AI 回复不是 JSON 对象（type=%s）：%s", type(obj).__name__, _log_excerpt(body)
            )
            raise ReplyParseError("not_object", "AI 返回内容不是 JSON 对象")
        return obj
    # 预览会进异常消息 → 用户界面 / SSE / 历史消息，和日志是**两条**出口。
    # 不脱敏的话，日志侧修好了、界面上照样是明文（审计 I-2 的另一个面）。
    # 先截到 4KB 再脱敏：`redact_text` 对 >8KB 输入整段返回 "***"，模型回复
    # 动辄上万字符，顺序反了预览就只剩一个 "***"。
    preview = (redact_text(re.sub(r"\s+", " ", body)[:4096]) or "")[:120]
    logger.warning("AI 回复无法解析为 JSON 对象：%s", _log_excerpt(body))
    raise ReplyParseError(
        "not_json",
        f"AI 返回内容无法解析为 JSON（回复预览：{preview}）",
    )


def _extract_template_payload(text: str, mode: str = "json") -> dict[str, str]:
    """从模型回复里提取 {"template", "explain", "syntax_notes"}。

    信封兜底（实证：瓶颈是 missing_key，裸模板不套信封）：
    missing_key 时若正文自身可用则直接采用，仍走同样 lint/渲染校验，不降质。
    json 模式：正文能解析为 JSON 对象才采用，template 取正文原文
    （围栏/前后缀场景重序列化已解析对象采用）；
    text 模式：取 strip 后正文文本采用。坏信封（空对象/含信封键）不兜底。
    """
    # 模式归一（缺省 json 保兼容）
    mode = (mode or "json").strip().lower()
    if mode not in ("json", "text"):
        mode = "json"
    try:
        obj = _parse_reply_object(text)
    except ReplyParseError as e:
        # text 模式裸 HTML/裸文本：本就不是 JSON（not_json）时才兜底；
        # not_object/think_truncated 照旧抛，避免把 null/数组/截断误收
        if mode == "text" and getattr(e, "kind", None) == "not_json":
            stripped = (text or "").strip()
            if stripped and stripped != "{}":
                cand = stripped
                # 代码块包裹时优先取块内正文，避免把围栏符带进页面
                fence = re.search(r"```(?:html|text)?\s*(.*?)\s*```", stripped, flags=re.S)
                if fence and fence.group(1).strip():
                    cand = fence.group(1).strip()
                # 可用性门：含页面标记或插值才收，纯散文不误收（不降质）
                if ("${" in cand or "<" in cand):
                    # 块内是坏信封 JSON 时不兜底（如 ```{"explain":..}```）
                    try:
                        _maybe = json.loads(cand)
                    except Exception:  # noqa: BLE001 —— 非 JSON 即裸文本，直接可用
                        _maybe = None
                    if not (isinstance(_maybe, dict) and (
                            not _maybe or any(
                                k in _maybe for k in ("template", "explain", "syntax_notes")))):
                        logger.info("AI 模板信封兜底 fallback 采用(mode=text, not_json)：%s", _log_excerpt(cand))
                        return {"template": cand[:_MAX_TEMPLATE_CHARS],
                                "explain": "", "syntax_notes": []}
        raise
    template = obj.get("template")
    if template and isinstance(template, str):
        notes = obj.get("syntax_notes")
        return {
            "template": template[:_MAX_TEMPLATE_CHARS],
            "explain": str(obj.get("explain") or ""),
            "syntax_notes": [
                str(n) for n in notes if isinstance(n, (str, int, float))
            ][:8] if isinstance(notes, list) else [],
        }
    # 缺 key 路径：先记原始错误，再判是否兜底
    _missing = ReplyParseError("missing_key", "AI 返回缺少 template 字段", missing="template")
    # 坏信封不兜底：空对象或含信封键（破信封）照旧 missing_key
    if not obj or any(k in obj for k in ("template", "explain", "syntax_notes")):
        logger.warning("AI 模板回复缺少 template 字段：%s", _log_excerpt(text))
        raise _missing
    stripped = (text or "").strip()
    if not stripped or stripped == "{}":
        logger.warning("AI 模板回复缺少 template 字段：%s", _log_excerpt(text))
        raise _missing
    if mode == "json":
        # json 模式：正文自身能解析为 JSON 对象才采用，template 取正文原文
        try:
            _parsed = json.loads(stripped)
        except Exception:  # noqa: BLE001 —— 正文非 JSON 时可能是围栏/前后缀，退回对象重序列化
            _parsed = None
        if isinstance(_parsed, dict) and _parsed and not any(
                k in _parsed for k in ("template", "explain", "syntax_notes")):
            logger.info("AI 模板信封兜底 fallback 采用(mode=json)：%s", _log_excerpt(stripped))
            return {"template": stripped[:_MAX_TEMPLATE_CHARS],
                    "explain": "", "syntax_notes": []}
        if _parsed is None:
            # 围栏或前后缀场景：已解析对象即裸模板，重序列化为规范 JSON 采用
            logger.info("AI 模板信封兜底 fallback 采用(mode=json, 重序列化)：%s", _log_excerpt(stripped))
            return {"template": json.dumps(obj, ensure_ascii=False)[:_MAX_TEMPLATE_CHARS],
                    "explain": "", "syntax_notes": []}
        logger.warning("AI 模板回复缺少 template 字段：%s", _log_excerpt(text))
        raise _missing
    # text 模式：取 strip 后正文采用（坏信封已在上游排除）
    try:
        _maybe = json.loads(stripped)
    except Exception:  # noqa: BLE001 —— 非 JSON 即裸文本，直接可用
        _maybe = None
    if isinstance(_maybe, dict) and (
            not _maybe or any(k in _maybe for k in ("template", "explain", "syntax_notes"))):
        logger.warning("AI 模板回复缺少 template 字段：%s", _log_excerpt(text))
        raise _missing
    logger.info("AI 模板信封兜底 fallback 采用(mode=text)：%s", _log_excerpt(stripped))
    return {"template": stripped[:_MAX_TEMPLATE_CHARS],
            "explain": "", "syntax_notes": []}


def _validation_ctx_payload(
    context: dict[str, Any] | None, sample_vars: dict[str, Any] | None,
    faker_locale: str | None = None,
) -> dict[str, Any]:
    """AI 自验证渲染的**原料** —— 全是普通数据，可跨进程 pickle。

    ⚠️ **单一真源**（2026-10-17 跨会话复核的同一教训）：`_build_validation_context`
    与子进程重建**都从这里派生**，不许各写一份 —— 两份手抄时删掉其中一边一个字段，
    预览与真跑就会静默分叉（`mock.py` 的 `_ctx_payload` 已经栽过一次）。

    `faker_locale` 必须能**显式**传入：不传就用 `DEFAULT_LOCALE`，而生产链路
    用的是 `project.faker_locale`。两者不一致时，预览通过、线上失败
    （2026-10-15 审计实测：断言硬依赖中文的用例会因此偏乐观 ~11%）。
    """
    context = context or {}
    body = context.get("body")
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False)
    return dict(
        method=context.get("method") or "GET",
        path=context.get("path") or "/",
        headers=context.get("headers") or {},
        query=context.get("query") or {},
        body=body,
        path_params=context.get("path_params") or {},
        client_ip="127.0.0.1",
        vars=sample_vars or {},
        faker_locale=faker_locale,
    )


def _build_validation_context(
    context: dict[str, Any] | None, sample_vars: dict[str, Any] | None,
    faker_locale: str | None = None,
) -> dict[str, Any]:
    """本地试运行的请求上下文（进程内版本，从 `_validation_ctx_payload` 派生）。"""
    return build_default_context(
        **_validation_ctx_payload(context, sample_vars, faker_locale=faker_locale)
    )


# ---- AI 生成数据库查询 SQL（数据银行 · db_query 操作） ----

_MAX_SCHEMA_CHARS = 12_000


def build_sql_system_prompt() -> str:
    return """你是 Mock 平台「数据银行」的 SQL 助手。用户用自然语言描述想查的数据，你生成一条只读 SELECT 语句。

## 回复协议（最高优先级，违反即失败）
1. 你的整个回复必须且只能是**一个** JSON 对象：第一个字符是 { ，最后一个字符是 }
2. 严格禁止：markdown 代码块（```）、{ } 前后的任何解释/寒暄文字、<think> 思考过程、多个 JSON 对象
3. 固定结构（解释与交付物分离）：
{{"sql": "<完整 SELECT 语句>", "explain": "<为什么这么写>", "capture_suggestions": [{{"var": "变量名", "path": "$.rows[0].列名"}}]}}
   - explain 承载解释（为什么这么写），sql 是交付物本体，解释绝不许出现在 JSON 之外
   - capture_suggestions 是从查询结果提取银行变量的建议（0-3 条），path 固定以 $.rows 开头

## 硬性规则（违反即失败）
1. 只能生成单条 SELECT 语句；禁止 INSERT/UPDATE/DELETE/DDL 等任何写操作
2. 不允许多语句（除结尾分号外不能出现其他分号）
3. 只使用下方表结构清单里真实存在的表和列，不要编造
4. 结果确定性优先：加合理 LIMIT（默认不超过 50），列明需要的列而不是 SELECT *
5. 过滤条件里的参数用具体示例值即可（运行时由使用者按需调整）
6. **列名就是需求里点名的那个名字**（实测三模型全挂的一条，2026-10-15）：
   - 需求说「返回项目 id」，输出列名就必须是 `id`；**只写 `project_id` 或
     `api_id` 不算**，要写成 `project_id AS id`（`AS` 只写在 SELECT 列表里）
   - **除需求点名的名字外，不要自己加前缀**（`api_path`、`project_name` 这类不对）；
     需求本身点名 `project_id` 时就照写，不要改成 `id`
   - 需求点了几个列就返回几个，**不要多给没点名的列**
   - ⚠️ **`GROUP BY` 一律写原列名**，不要写 SELECT 里的别名——写了会撞上同名列，
     MySQL 只给 Warning 却**静默换了分组语义**（实测：15 行变 50 行）
"""


def _extract_sql_payload(text: str, mode: str = "json") -> dict[str, Any]:
    """提取 {"sql", "explain", "capture_suggestions"}（mode 仅保兼容，SQL 兜底看语句形态）。

    信封兜底：missing_key/not_json 时若正文自身像裸 SELECT 则直接采用，
    坏信封（空对象/含信封键）不兜底照旧 missing_key。
    """
    try:
        obj = _parse_reply_object(text)
    except ReplyParseError as e:
        # 裸 SQL 本就不是 JSON（not_json）时按语句形态兜底；其它 kind 照旧抛
        if getattr(e, "kind", None) == "not_json":
            cand = (text or "").strip()
            fence = re.search(r"```(?:sql)?\s*(.*?)\s*```", cand,
                              flags=re.S | re.IGNORECASE)
            if fence and fence.group(1).strip():
                cand = fence.group(1).strip()
            if cand and re.match(r"(?i)\s*SELECT\b", cand):
                logger.info("AI SQL 信封兜底 fallback 采用(not_json)：%s", _log_excerpt(cand))
                return {"sql": cand.strip()[:8000], "explain": "",
                        "capture_suggestions": []}
        raise
    sql = obj.get("sql")
    if sql and isinstance(sql, str):
        capture = obj.get("capture_suggestions") or []
        return {
            "sql": sql.strip()[:8000],
            "explain": str(obj.get("explain") or ""),
            "capture_suggestions": capture if isinstance(capture, list) else [],
        }
    _missing = ReplyParseError("missing_key", "AI 返回缺少 sql 字段", missing="sql")
    # 坏信封不兜底：空对象或含信封键照旧 missing_key
    if not obj or any(k in obj for k in ("sql", "explain", "capture_suggestions")):
        logger.warning("AI SQL 回复缺少 sql 字段：%s", _log_excerpt(text))
        raise _missing
    # 非信封 JSON 对象：仅当正文像 SELECT 才采用，否则仍 missing_key
    cand = (text or "").strip()
    if cand and re.match(r"(?i)\s*SELECT\b", cand):
        logger.info("AI SQL 信封兜底 fallback 采用(missing_key)：%s", _log_excerpt(cand))
        return {"sql": cand.strip()[:8000], "explain": "",
                "capture_suggestions": []}
    logger.warning("AI SQL 回复缺少 sql 字段：%s", _log_excerpt(text))
    raise _missing


# 缺 key 回喂附带的最小结构示例（只追加一次；纯格式参考，不含业务内容）
# JSON 例保留给 json 模式；text 模式改用 HTML 例（按 mode 切换）
_TEMPLATE_SHAPE_EXAMPLE_ZH = (
    '{"template": "{\\"hello\\": \\"${request.query.name}\\"}", '
    '"explain": "回显 name 参数", '
    '"syntax_notes": ["request.query 取查询参数"]}'
)
_TEMPLATE_SHAPE_EXAMPLE_EN = (
    '{"template": "{\\"hello\\": \\"${request.query.name}\\"}", '
    '"explain": "Echo the name parameter", '
    '"syntax_notes": ["request.query reads query params"]}'
)
# text 模式缺 key 回喂示例：template 为 HTML 页（整段即页面）
_TEMPLATE_SHAPE_EXAMPLE_TEXT_ZH = (
    '{"template": "<div>hello ${request.query.name}</div>", '
    '"explain": "回显 name 参数", '
    '"syntax_notes": ["request.query 取查询参数"]}'
)
_TEMPLATE_SHAPE_EXAMPLE_TEXT_EN = (
    '{"template": "<div>hello ${request.query.name}</div>", '
    '"explain": "Echo the name parameter", '
    '"syntax_notes": ["request.query reads query params"]}'
)
_SQL_SHAPE_EXAMPLE_ZH = (
    '{"sql": "SELECT id, name FROM users LIMIT 20", '
    '"explain": "按需求取列并限行", '
    '"capture_suggestions": []}'
)


def _parse_refeed_text(
    e: AppError,
    *,
    ui_lang: str = "zh",
    with_example: bool = False,
    shape_example_zh: str = "",
    shape_example_en: str = "",
    required_zh: str = "",
    required_en: str = "",
    optional_zh: str = "",
    optional_en: str = "",
    missing_default: str = "template",
) -> str:
    """按解析失败类型生成回喂话术（kind 判定，不匹配文案）。

    - missing_key：点名缺失 key 并要求重发完整对象；with_example 时附最小结构示例。
    - 其余（not_json/not_object/think_truncated）：通用话术，要求只输出一个 JSON 对象。
    - 模板链路跟随 ui_lang（zh/en）；SQL 链路暂只中文，传默认 zh。
    """
    is_en = (ui_lang or "zh").strip().lower() == "en"
    kind = getattr(e, "kind", None)
    if kind == "missing_key":
        missing = getattr(e, "missing", None) or missing_default
        if is_en:
            text = (
                f'Your reply was valid JSON but is missing the required field "{missing}". '
                f"Resend the complete object with {required_en}; {optional_en}."
            )
        else:
            text = (
                f'你的回复是合法 JSON，但缺少必需字段 "{missing}"。'
                f"请重发完整对象，必需含 {required_zh}，{optional_zh}。"
            )
        if with_example:
            example = shape_example_en if is_en else shape_example_zh
            if example:
                if is_en:
                    text += f" Minimal shape (format reference only): {example}"
                else:
                    text += f"最小结构示例（仅格式参考）：{example}"
        return text
    if is_en:
        return (
            f"Your reply could not be parsed: {e.message}. "
            "Reply with exactly one JSON object only — "
            "no explanations, no code fences, no thinking trace."
        )
    return (
        f"你的回复无法解析：{e.message}。"
        "请严格只输出一个 JSON 对象，不要任何解释文字、代码块或思考过程。"
    )


def _schema_digest_sql(db_type: str) -> str | None:
    """表结构探测语句（与 run_db_query 的方言分发同口径）。

    2026-11-01 实测：固定发 information_schema.COLUMNS 时，SQLite 数据源
    直接报 no such table，统一助手只能回落手册并显示「查询执行失败」。
    redis 没有表结构，返回 None 由调用方给出明确说明。
    """
    if db_type == "sqlite":
        # pragma_table_list（SQLite 3.37+）能区分 table/view/shadow/virtual：
        # 视图要收（MySQL/Postgres 的 information_schema 同样包含视图），
        # FTS 的 _data/_idx/_content 等影子表要排除，虚拟表本身保留。
        # 保留前缀用 ESCAPE 写，避免 LIKE 里 `_` 当通配符误杀 sqliteX_*。
        return (
            "SELECT t.name AS TABLE_NAME, p.name AS COLUMN_NAME, "
            "p.type AS COLUMN_TYPE FROM pragma_table_list AS t "
            "JOIN pragma_table_info(t.name) AS p "
            "WHERE t.schema = 'main' "
            "AND t.type IN ('table', 'view', 'virtual') "
            "AND t.name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
            "ORDER BY t.name, p.cid LIMIT 500"
        )
    if db_type == "postgres":
        # 别名必须加引号：Postgres 会把未引用的标识符折成小写，
        # 解析层按 TABLE_NAME/COLUMN_NAME/COLUMN_TYPE 取值。
        # current_schemas(false) 覆盖 search_path 的全部真实 schema，
        # 只取第一个（current_schema()）会漏掉 public / 租户 schema 的表。
        # table_schema 必须进 SELECT：search_path 含多个 schema 时，
        # 同名表（public.users 与 tenant.users）不带 schema 会并成一行。
        return (
            'SELECT table_schema AS "TABLE_SCHEMA", '
            'table_name AS "TABLE_NAME", column_name AS "COLUMN_NAME", '
            'data_type AS "COLUMN_TYPE" FROM information_schema.columns '
            "WHERE table_schema = ANY(current_schemas(false)) "
            "ORDER BY table_schema, table_name, ordinal_position LIMIT 500"
        )
    if db_type == "redis":
        return None
    return (
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE FROM "
        "information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION LIMIT 500"
    )


async def _fetch_schema_digest(session: AsyncSession, datasource: Any) -> str:
    """从数据源拉取表结构摘要（按方言，限 500 行），供 AI 上下文。"""
    from app.services.step_runner import normalize_db_type, run_db_query

    db_type = normalize_db_type(getattr(datasource, "db_type", None))
    schema_sql = _schema_digest_sql(db_type)
    if schema_sql is None:
        return "（Redis 数据源没有 SQL 表结构）"
    result = await run_db_query(datasource, schema_sql, timeout_ms=5000, max_rows=500)
    rows = result.get("rows", [])
    if not rows:
        return "（未读取到表结构——数据库可能为空）"
    lines: list[str] = []
    cur_table = ""
    cols: list[str] = []
    for r in rows:
        # 分组键带 schema（Postgres 多 schema 同名表）：public.users 与
        # tenant.users 并成一行会让模型写出错对象的 SQL，试跑还可能
        # 静默命中另一个同名表。mysql/sqlite 无该列，退化成表名分组。
        schema = r.get("TABLE_SCHEMA")
        table = f"{schema}.{r['TABLE_NAME']}" if schema else str(r["TABLE_NAME"])
        if table != cur_table:
            if cur_table:
                lines.append(f"- {cur_table}({', '.join(cols)})")
            cur_table = table
            cols = []
        # 无类型列（SQLite 允许 CREATE TABLE t(x)）不要留下 `x ` 的
        # 尾随空格；模型会把空类型当成信息缺失，而不是当字符串处理。
        typ = str(r["COLUMN_TYPE"] or "").strip()
        cols.append(f"{r['COLUMN_NAME']} {typ}".rstrip())
    if cur_table:
        lines.append(f"- {cur_table}({', '.join(cols)})")
    text = "\n".join(lines)
    # 截断必须对模型可见（审计 2026-11-01）：原实现直接 [:12000] 会从
    # 半个列名中间硬切，也没有任何提示，模型会把被截掉的表当成不存在。
    # 行数提示拼在最末：字符截断按整行切会吃掉先拼的提示，两者都在时
    # 「500 行上限」这个信息也会丢。
    notes: list[str] = []
    if len(rows) >= 500:
        notes.append("（表结构达到 500 行上限，可能仍有未列出的表或列）")
    if len(text) > _MAX_SCHEMA_CHARS:
        marker = "\n（表结构过长，已截断；未列出的表不代表不存在）"
        budget = max(0, _MAX_SCHEMA_CHARS - len(marker))
        cut = text[:budget]
        if "\n" in cut:
            cut = cut.rsplit("\n", 1)[0]
        text = cut + marker
    if notes:
        text += "\n" + notes[0]
    return text


# ---------------------------------------------------------------------------
# C5：前置步骤（pre_steps）生成
# ---------------------------------------------------------------------------
# 与 C4/C8 的关键差别：这里**不是自由生成**。pre_steps 的元素是
# {"op_id": N, ...}，N 必须指向本项目真实存在的数据银行操作——模型只能
# 「从清单里挑并排序」，不能发明操作。因此模型输出要过两道门：
#   1. 形状校验 + op_id 白名单（本模块，失败回喂修复）；
#   2. 落卡前再归一一次（runner，同一个纯函数）。
# 第二道不是冗余：任何绕过 generate_pre_steps 的路径（测试桩、将来新增的
# 调用方）都会在第一道之外，只有落卡处复核才能保证「卡上的 op_id 一定真」。

_PRE_STEPS_SHAPE_EXAMPLE_ZH = (
    '{"steps": [{"op_id": 5, "required": true}, '
    '{"op_id": 7, "required": false, "fallback": {"order_id": 0}}], '
    '"explain": "先查订单拿到 order_id，再查用户"}'
)


def build_pre_steps_system_prompt(ui_lang: str = "zh") -> str:
    lang_note = "英文" if ui_lang == "en" else "中文"
    return (
        "你是 MockPlatform 的前置步骤编排助手。用户希望某个接口示例在渲染响应"
        "之前，先按顺序执行若干「数据银行操作」把变量准备好。\n"
        "任务：从用户给出的「可用操作清单」里挑选并排序。\n\n"
        "## 硬性规则（违反即失败）\n"
        "1. 只能使用清单里出现过的 op_id，**绝不编造**；清单里没有的操作就是不存在的\n"
        "2. 同一 op_id 最多出现一次；总步数不超过 10\n"
        "3. 顺序即执行顺序：被后续步骤依赖的产出，必须排在前面\n"
        "4. required=false 只用于「失败也能继续」的可选步骤，可附 fallback 兜底常量\n"
        "5. 只输出**一个** JSON 对象：第一个字符是 { ，最后一个字符是 }；"
        "禁止 Markdown 代码块与任何解释性前后缀\n\n"
        "## 回复结构\n"
        f"{_PRE_STEPS_SHAPE_EXAMPLE_ZH}\n\n"
        f"explain 用{lang_note}写一句话说明排序理由。"
        '没有任何操作适合时输出 {"steps": [], "explain": "原因"}。'
    )


def _format_op_catalog(ops: list[Any]) -> str:
    """把本项目的操作清单压成模型可读的短行（每行一个 op_id）。

    脱敏口径与数据银行列表页**同一套**（``routers/bank.py`` 的
    ``_operation_for_list``）：正文里的口令/签名、URL 里的 query 都要掩码。
    不脱敏就是权限倒置——只读成员在列表页看到的是 ``token='***'``，
    让 AI 生成前置步骤却能把明文送进模型，还可能被回显到 explain 里
    （审计 I-1）。
    """
    lines: list[str] = []
    for op in ops:
        name = getattr(op, "name", "") or ""
        op_type = getattr(op, "op_type", "") or ""
        if op_type == "db_query":
            masked = redact_text(getattr(op, "sql_text", None) or "") or ""
            detail = re.sub(r"\s+", " ", masked)[:200]
        else:
            detail = (
                f"{getattr(op, 'http_method', None) or 'GET'} "
                f"{redact_url(getattr(op, 'http_url', None) or '')}"
            )[:200]
        lines.append(f"- op_id={op.id}｜{name}｜{op_type}｜{detail}")
    return "\n".join(lines)


def _extract_pre_steps_payload(text: str) -> dict[str, Any]:
    """解析 {"steps": [...], "explain": ...}；形状不对抛 ReplyParseError（可回喂）。"""
    obj = _parse_reply_object(text)
    if "steps" not in obj:
        raise ReplyParseError("missing_key", 'AI 回复缺少 "steps" 字段')
    steps = obj.get("steps")
    if not isinstance(steps, list):
        raise ReplyParseError("bad_shape", '"steps" 必须是数组')
    return {"steps": steps, "explain": str(obj.get("explain") or "")[:1000]}


def _normalize_pre_steps(
    raw: Any, allowed_ids: set[int],
) -> list[dict[str, Any]]:
    """把模型给的步骤归一成可落库的形状；任何越界都抛 AppError（不静默丢弃）。

    为什么「编造的 op_id」要报错而不是过滤掉：过滤会让用户拿到一份
    「看起来是模型选的、实际少了步骤」的清单，且没有任何提示——比失败更糟。

    合法化只做两件幂等的事：重复 op_id 去重、非法 fallback 值丢弃。
    """
    from app.services.ai_assistant.write_actions import MAX_PRE_STEPS

    if not isinstance(raw, list):
        raise ReplyParseError("bad_shape", '"steps" 必须是数组')
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ReplyParseError("bad_shape", "每个前置步骤必须是 JSON 对象")
        op_id = item.get("op_id")
        if isinstance(op_id, str):
            # isdigit() 对 '²' 这类上标数字也返回 True，而 int('²') 抛
            # ValueError——它不是 AppError，会一路逃逸成 500（审计 M-1）。
            raw = op_id.strip()
            if raw.isascii() and raw.isdigit():
                op_id = int(raw)
        if isinstance(op_id, bool) or not isinstance(op_id, int):
            raise ReplyParseError("bad_shape", "前置步骤缺少整数 op_id")
        if op_id not in allowed_ids:
            # 不是形状问题而是「引用了一个不存在/不属于本项目的操作」：
            # 仍然抛可回喂错误，让模型自己改正一次。
            raise ReplyParseError(
                "unknown_op",
                f"op_id={op_id} 不在可用操作清单内（不得编造 id）",
            )
        if op_id in seen:
            continue
        seen.add(op_id)
        step: dict[str, Any] = {"op_id": op_id}
        required = item.get("required")
        if isinstance(required, bool):
            if not required:
                step["required"] = False
        elif isinstance(required, str):
            # 模型常把布尔写成字符串。只认明确的真/假词——把 "false"
            # 当 truthy 会让「可选步骤」静默变成必需步骤（失败即 500），
            # 这种语义漂移比报错难查得多。
            word = required.strip().lower()
            if word in ("false", "0", "no"):
                step["required"] = False
            elif word not in ("true", "1", "yes", ""):
                raise ReplyParseError("bad_shape", "required 必须是布尔值")
        elif required is not None:
            raise ReplyParseError("bad_shape", "required 必须是布尔值")
        fallback = item.get("fallback")
        if isinstance(fallback, dict) and fallback:
            clean = {
                str(k): v for k, v in fallback.items()
                if isinstance(v, (str, int, float, bool)) or v is None
            }
            if clean:
                step["fallback"] = clean
        out.append(step)
    if len(out) > MAX_PRE_STEPS:
        raise ReplyParseError(
            "too_many", f"前置步骤最多 {MAX_PRE_STEPS} 条，收到 {len(out)} 条")
    return out


async def generate_pre_steps(
    session: AsyncSession,
    project_id: int,
    intent: str,
    *,
    allowed_ids: set[int],
    catalog: str,
    current_steps: list[dict] | None = None,
    target: str = "",
    max_attempts: int = _MAX_ATTEMPTS,
    is_disconnected: Any = None,
    attempt_logger: Any = None,
    override: dict | None = None,
    user: Any | None = None,
    ui_lang: str = "zh",
) -> dict[str, Any]:
    """C5：从**本项目已有操作**里挑选并排序前置步骤。

    返回 {"steps", "explain", "error", "attempts"}。steps 为空 = 失败
    （空清单不当作「清空前置步骤」——那是删除能力，不是生成能力）。
    """
    settings = await resolve_ai_settings(session, project_id, override, user)
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 助手未启用：请在「项目设置 → AI 与数据」添加 AI 供应商配置"
            "（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
            key="errors.ai.assistDisabledProject",
        )
    if not intent or not intent.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST, "intent 不能为空",
            key="errors.ai.intentRequired",
        )
    max_attempts = max(1, min(max_attempts, 5))

    # 释放连接（同 assist/generate_sql：LLM 长调用不占池）
    await session.commit()
    messages: list[dict[str, str]] = [
        {"role": "system", "content": build_pre_steps_system_prompt(ui_lang)}
    ]
    messages.append({
        "role": "user",
        "content": (
            f"用户需求：{intent}\n\n"
            f"目标接口示例：{target or '（未指定）'}\n\n"
            "现有前置步骤（可能要在此基础上调整）："
            f"{json.dumps(current_steps or [], ensure_ascii=False)}\n\n"
            f"可用操作清单（只能从这里选 op_id）：\n{catalog}\n"
        ),
    })

    attempts = 0
    net_retries = 0
    last_error: str | None = None
    steps: list[dict[str, Any]] = []
    explain = ""
    while attempts < max_attempts:
        if is_disconnected is not None and await is_disconnected():
            raise GenerationCancelled()
        try:
            content = await _call_llm(settings, messages)
        except AIUpstreamError as e:
            if not e.retryable:
                raise AppError(
                    ErrorCode.UPSTREAM,
                    e.message + "；该错误重试不会好转，请先在「项目设置 → AI 与数据」修正",
                    message_en=e.message
                    + "; retrying will not help — fix it under Project Settings → AI & Data",
                    key="errors.ai.upstreamNotRetryableProject",
                    params={"p1": str(e.message)},
                )
            if is_disconnected is not None and await is_disconnected():
                raise GenerationCancelled()
            net_retries += 1
            if net_retries > _MAX_NET_RETRIES:
                last_error = e.message + f"（上游网络波动，已额外重试{_MAX_NET_RETRIES}次）"
                logger.warning(
                    "AI 前置步骤上游网络连续失败：project_id=%s net_retries=%s err=%s",
                    project_id, net_retries, _log_excerpt(e.message),
                )
                break
            last_error = e.message
            continue
        attempts += 1
        try:
            parsed = _extract_pre_steps_payload(content)
            steps = _normalize_pre_steps(parsed["steps"], allowed_ids)
            explain = parsed["explain"]
            if attempt_logger is not None:
                attempt_logger(
                    attempts, None, _last_usage.get().copy(),
                    dict(_last_raw_output.get()))
            return {
                "steps": steps, "explain": explain,
                "error": None, "attempts": attempts,
            }
        except ReplyParseError as e:
            last_error = e.message
            logger.warning(
                "AI 前置步骤回复不可用（第 %s/%s 轮）：%s",
                attempts, max_attempts, _log_excerpt(content),
            )
            messages.append({"role": "assistant", "content": content})
            messages.append({
                "role": "user",
                "content": (
                    f"上面的输出不可用：{e.message}\n"
                    "请只输出符合结构的 JSON 对象："
                    f"{_PRE_STEPS_SHAPE_EXAMPLE_ZH}\n"
                    "op_id 只能取自给定的可用操作清单。"
                ),
            })
            continue
    logger.warning(
        "AI 前置步骤生成最终失败：attempts=%s net_retries=%s project_id=%s err=%.500s",
        attempts, net_retries, project_id, last_error,
    )
    return {
        "steps": [], "explain": explain,
        "error": last_error, "attempts": attempts,
    }


async def generate_sql(
    session: AsyncSession,
    datasource: Any,
    intent: str,
    max_attempts: int = _MAX_ATTEMPTS,
    history: list[dict[str, str]] | None = None,
    is_disconnected: Any = None,
    prompt_variant: str = "current",
    attempt_logger: Any = None,
    override: dict | None = None,
    user: Any | None = None,
    current_sql: str | None = None,
) -> dict[str, Any]:
    """AI 生成只读 SQL 并在选定数据源上真实试运行校验（失败回喂修复）。

    override 为源切换锁入的内部临时代理（路由层经 resolve_with_source 锁入）；
    user 为可选身份上下文（托管 Key 活引用行需用户级授权）。
    attempts 口径为有效语义轮次：上游网络波动另有总额预算（_MAX_NET_RETRIES），
    不占主轮次（纯网络耗尽时 attempts 可为 0，凭 error 后缀与取消区分）。
    """
    from app.services.step_runner import run_db_query, validate_readonly_sql

    settings = await resolve_ai_settings(
        session, datasource.project_id, override, user)
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 助手未启用：请在「数据银行 → AI 配置」添加并激活 AI 供应商配置"
            "（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
            key="errors.ai.assistDisabledBank",
        )
    if not intent or not intent.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "intent 不能为空",
            key="errors.ai.intentRequired",
        )
    max_attempts = max(1, min(max_attempts, 5))

    schema = await _fetch_schema_digest(session, datasource)
    # 释放连接（同 assist：LLM 长调用不占池）
    await session.commit()
    messages: list[dict[str, str]] = [
        {"role": "system", "content": build_sql_system_prompt()}
    ]
    for h in history or []:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": str(h["content"])[:8000]})
    messages.append(
        {
            "role": "user",
            "content": (
                f"用户需求：{intent}\n\n"
                f"数据源「{datasource.name}」的表结构：\n{schema}"
                + (
                    f"\n\n现有 SQL（在此基础上按需求修改，不要从零重写）：\n"
                    f"{current_sql}"
                    if current_sql else ""
                )
            ),
        }
    )

    attempts = 0
    # 上游网络波动额外重试计数（总额，不占主轮次 attempts；见 _MAX_NET_RETRIES）
    net_retries = 0
    # 缺 key 示例是否已追加过（只追加一次，避免重复税）
    example_appended = False
    last_error: str | None = None
    last_sql = ""
    explain = ""
    suggestions: list = []
    while attempts < max_attempts:
        if is_disconnected is not None and await is_disconnected():
            raise GenerationCancelled()
        try:
            content = await _call_llm(settings, messages)
        except AIUpstreamError as e:
            if not e.retryable:
                raise AppError(
                    ErrorCode.UPSTREAM,
                    e.message + "；该错误重试不会好转，请先在「数据银行 → AI 配置」修正",
                    # 上游错误体是英文原文（`_upstream_detail` 取的 provider 文案），
                    # 英文版只需要换掉我们自己那句尾巴（2026-10-30 审计 P0-2）。
                    message_en=e.message
                    + "; retrying will not help — fix it under Data Bank → AI configuration",
                    key="errors.ai.upstreamNotRetryableBank",
                    params={"p1": str(e.message)},
                )
            # 上游网络波动：先响应停止再耗预算；不占主轮次、不污染 messages
            if is_disconnected is not None and await is_disconnected():
                raise GenerationCancelled()
            net_retries += 1
            if net_retries > _MAX_NET_RETRIES:
                last_error = e.message + f"（上游网络波动，已额外重试{_MAX_NET_RETRIES}次）"
                logger.warning(
                    "AI SQL 上游网络连续失败：datasource_id=%s net_retries=%s err=%s",
                    getattr(datasource, "id", None), net_retries,
                    _log_excerpt(e.message),
                )
                break
            last_error = e.message
            continue
        attempts += 1
        try:
            parsed = _extract_sql_payload(content)
        except AppError as e:
            logger.warning(
                "AI SQL 回复无法解析（第 %s/%s 轮）：%s",
                attempts, max_attempts, _log_excerpt(content),
            )
            last_error = e.message
            messages.append({"role": "assistant", "content": content})
            show_example = (
                getattr(e, "kind", None) == "missing_key"
                and attempts >= 2 and not example_appended
            )
            messages.append(
                {
                    "role": "user",
                    "content": _parse_refeed_text(
                        e,
                        with_example=show_example,
                        shape_example_zh=(
                            _SQL_SHAPE_EXAMPLE_ZH + "（仅格式参考，表名与字段以表结构清单为准）"
                        ),
                        required_zh='"sql"（单条 SELECT 语句）',
                        optional_zh='"explain"/"capture_suggestions" 尽量补齐',
                        missing_default="sql",
                    ),
                }
            )
            example_appended = example_appended or show_example
            continue
        last_sql = parsed["sql"]
        explain = parsed["explain"]
        suggestions = parsed["capture_suggestions"]
        try:
            # 只读闸门 + 在选定数据源上真实执行（行数上限兜底）
            validate_readonly_sql(last_sql)
            _max_rows = 20
            result = await run_db_query(datasource, last_sql, timeout_ms=8000, max_rows=_max_rows)
            # ⚠️ 必须回传 usage：原先**声明了 attempt_logger 却从不调用**，
            # 于是 SQL 面的 `rounds` 恒为空 → `summarize_tokens` 恒返回 0，
            # **token 统计永远是 0**（2026-10-15 实跑发现：GLM 的 SQL 基线
            # token_in=0，任何 token 对比都无法做）。与 `prompt_variant` 那个
            # 死参数同一类错——**声明了却没用**。
            if attempt_logger is not None:
                attempt_logger(attempts, None, _last_usage.get().copy(), dict(_last_raw_output.get()))
            return {
                "sql": last_sql,
                "explain": explain,
                "capture_suggestions": suggestions,
                # 回传实际行数上限：判定层的「触顶即 inconclusive」必须与它同源，
                # 否则两处魔数错位会造成行数断言假通过（2026-10-15 复验 M3）
                "row_cap": _max_rows,
                "run_ok": True,
                "sample_rows": result.get("rows", []),
                "row_count": result.get("row_count", 0),
                "error": None,
                "attempts": attempts,
            }
        except AppError as e:
            if attempt_logger is not None:
                attempt_logger(attempts, e.message, _last_usage.get().copy(), dict(_last_raw_output.get()))
            logger.warning(
                "AI SQL 试运行失败（第 %s/%s 轮）：sql=%s err=%s",
                attempts, max_attempts, log_safe(last_sql), log_safe(e.message, 300),
            )
            last_error = e.message
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "AI SQL 试运行异常（第 %s/%s 轮）：sql=%s err=%s",
                attempts, max_attempts, log_safe(last_sql), log_safe(e, 300),
            )
            last_error = f"{type(e).__name__}: {e}"
        messages.append({"role": "assistant", "content": content})
        messages.append(
            {
                "role": "user",
                "content": (
                    f"上面的 SQL 在数据源本地试运行失败：{last_error}\n"
                    "请修正（保持只读 SELECT、不编造表列），重新只输出 "
                    '{"sql": ..., "explain": ..., "capture_suggestions": ...}。'
                ),
            }
        )
    logger.warning(
        "AI SQL 生成最终失败：attempts=%s net_retries=%s datasource_id=%s err=%.500s",
        attempts, net_retries, getattr(datasource, "id", None), last_error,
    )
    return {
        "sql": last_sql,
        "explain": explain,
        "capture_suggestions": suggestions,
        "row_cap": 20,
        "run_ok": False,
        "sample_rows": [],
        "row_count": 0,
        "error": last_error,
        "attempts": attempts,
    }


def _iter_json_strings(node: Any):
    """（递归）JSON 结构里所有**字符串值**（已解码）。`$raw` 子树跳过（引擎不求值）。"""
    if isinstance(node, dict):
        if "$raw" in node:
            return
        for v in node.values():
            yield from _iter_json_strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_json_strings(v)
    elif isinstance(node, str):
        yield node


def _iter_strings_in_raw(node: Any):
    """`$raw` **子树里**的所有字符串（含嵌套容器里的）。

    ⚠️ 为什么不是"只取 `$raw` 的直接值"（2026-10-17 第 6 轮审计 F3）：`$raw` 的值是
    **容器**时（`{"$raw": {"v": "${my_fn()}"}}`），引擎照样整棵原样输出、不求值，
    而只取直接值的那版拿不到里面的字符串 → 文本规则（`lint_unknown_function` /
    `lint_request_double_dot` / `find_bare_member_use`）仍会钻进子树误报。
    """
    if isinstance(node, dict):
        if "$raw" in node:
            yield from _iter_all_strings(node["$raw"])
        for v in node.values():
            yield from _iter_strings_in_raw(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_strings_in_raw(v)


def _iter_all_strings(node: Any):
    """（递归）结构里出现的所有字符串（含对象的键）。"""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str):
                yield k
            yield from _iter_all_strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_all_strings(v)


def _iter_raw_values(node: Any):
    """遍历 `$raw` 的值（引擎原样输出、不求值）。"""
    if isinstance(node, dict):
        if "$raw" in node:
            yield node["$raw"]
        for v in node.values():
            yield from _iter_raw_values(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_raw_values(v)


def _find_unquoted_expr(template: str) -> str | None:
    """找出**不在 JSON 字符串里**的 `${`——模型常把表达式写成裸值。

    实测（2026-10-15，Kimi-K2.6 三轮都栽在这）：
      `"vip_user": ${request.json.vip == true}`  ← 值位置没引号
    JSON 解析把 `{` 当对象开头 → 报「缺少有效的 JSON 值（可能多了逗号…）」，
    而错误信息完全没指出真因，模型三轮都改不对。
    """
    in_str = False
    esc = False
    for i, ch in enumerate(template):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "$" and template[i + 1 : i + 2] == "{" and template[i - 1 : i] != "$":
            return template[max(0, i - 14) : i + 24]
    return None


def _dropping_directive(node: dict) -> str | None:
    """这个对象里有没有「会**提前返回**、把兄弟键一起吞掉」的指令？返回它的名字。

    引擎语义（`app/template/json_ast.py`，逐条实测）：
    - `$raw`    → 立刻返回 `obj["$raw"]`，兄弟键**必丢**
    - `$switch` → 立刻返回命中分支（或 `_REMOVE`），兄弟键**必丢**
    - `$if` + `$then` → 条件为真时返回 `$then`，兄弟键**必丢**
    - `$if` **无** `$then` → 条件为真时**保留**兄弟键；条件为假且无 `$else` 时整个对象消失
      （`_REMOVE`）。lint 无法在静态阶段求值条件，所以这一支**不判违规**
      （M7 的既定决策，见 `test_lint_if_without_then_is_not_sibling_violation`）。
    """
    if "$raw" in node:
        return "$raw"
    if "$switch" in node:
        return "$switch"
    if "$if" in node and "$then" in node:
        return "$if"
    return None


def _iter_if_conditions(node: Any) -> list[str]:
    """递归收集所有 `$if` / `$switch[].$if` 的**条件串**（它们是裸表达式）。

    ⚠️ `$raw` 子树**不求值**（引擎原样输出，实测
    `{"$raw": {"$if": "1 == == 2"}}` → `{"$if": "1 == == 2"}`），所以既不该收它
    自己的条件，也不该往下走 —— 否则 `$raw` 里的字面文案被当表达式校验，
    渲染正常的模板被判错（2026-10-17 第 5 轮审计 N-3）。
    """
    out: list[str] = []
    if isinstance(node, dict):
        if "$raw" in node:
            return out
        if isinstance(node.get("$if"), str):
            out.append(node["$if"])
        if isinstance(node.get("$switch"), list):
            out += [
                b["$if"] for b in node["$switch"]
                if isinstance(b, dict) and isinstance(b.get("$if"), str)
            ]
        for v in node.values():
            out += _iter_if_conditions(v)
    elif isinstance(node, list):
        for v in node:
            out += _iter_if_conditions(v)
    return out


def _find_bad_directive_shape(node: Any) -> tuple[str, str, str] | None:
    """找出 `$switch` 不是数组 / `$set` 不是对象的节点（引擎会报 `*_invalid`）。

    ⚠️ `$raw` 子树不求值（实测 `{"$raw": {"$switch": 5}}` → `{"$switch": 5}`），
    里面的坏形状引擎不会报 —— 静态拦它就是和引擎对不上（第 5 轮审计 N-3）。
    """
    if isinstance(node, dict):
        if "$raw" in node:
            return None
        if "$switch" in node and not isinstance(node["$switch"], list):
            return ("$switch", "$switch", "数组")
        if "$set" in node and not isinstance(node["$set"], dict):
            return ("$set", "$set", "对象")
        for k, v in node.items():
            found = _find_bad_directive_shape(v)
            if found:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_bad_directive_shape(v)
            if found:
                return found
    return None


def _find_orphan_branch_keys(
    node: Any, in_switch_branch: bool = False
) -> tuple[str, str] | None:
    """找出**没有 `$if` / `$switch` 陪着的** `$then` / `$else`。

    引擎语义（`json_ast._eval_object`，2026-10-17 第 6 轮审计 F7 实测）：
    `$then` / `$else` 只在 `$if` / `$switch` 的处理分支里被消费，**孤零零出现时被当成
    未知指令直接跳过、不报错**：

        {"$then": 1, "a": 2}       -> {"a": 2}     （$then 静默消失）
        {"$then": {"secret": 1}}   -> {}           （**整个 payload 消失**）
        {"$else": 1, "a": 2}       -> {"a": 2}

    这是"引擎静默给错值"的典型 —— 静态必须大声。
    ⚠️ `$switch` 分支里的 `{"$else": ...}` 是**合法**的，靠 `in_switch_branch` 放过。
    """
    if isinstance(node, dict):
        # ⚠️ `$raw` 的**值**引擎整棵原样输出、不求值（`_eval_object` 直接 deepcopy 返回）
        # —— 里面的 `$then` / `$set` 是**字面数据**，不是指令。
        # 2026-10-17 第 7 轮审计 ①：这两条新规则忘了跳过它，于是
        # `{"$raw": {"$then": 1}}` 引擎 200 而 lint 报错（合法模板被 AI 回路的门拦下）。
        if "$raw" in node:
            return None
        if not in_switch_branch:
            has_if = "$if" in node
            has_switch = isinstance(node.get("$switch"), list)
            if "$then" in node and not has_if:
                return ("$then", "$if")
            if "$else" in node and not has_if and not has_switch:
                return ("$else", "$if")
        for k, v in node.items():
            if k == "$switch" and isinstance(v, list):
                for br in v:
                    found = _find_orphan_branch_keys(br, True)
                    if found:
                        return found
                continue
            found = _find_orphan_branch_keys(v)
            if found:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_orphan_branch_keys(v)
            if found:
                return found
    return None


def _find_repeat_missing_template(node: Any, path: str = "$") -> str | None:
    """找"数组首元素是整串 `${repeat(...)}`、但后面没有模板元素"的位置。

    引擎在 `json_ast._expand_repeat` 里抛 `repeat_missing_template`；
    `_walk_validate`（`/template/validate`）有这个检查，但 `lint_template` 原来没有 ——
    结果是 **AI lint 说 OK、编辑器不画线、真跑 500**（第 16 轮审计 P3-5）。

    ⚠️ 必须修在 `lint_template` 里，不能只靠 `validate_template`：后者现在走子进程
    （`render_isolated`），子进程起不来时整条校验失效；lint 是纯静态的，
    是 AI 链**唯一不依赖子进程**的检查点。
    """
    from app.template.json_ast import _parse_repeat_directive

    if isinstance(node, dict):
        for k, v in node.items():
            # ⚠️ **指令子树必须走进去**（第 17 轮审计 P2-2）：`$then` / `$else` /
            #    `$switch` 的分支 / `$set` 的值**都会被引擎渲染** —— 一律跳过等于
            #    "lint 说 OK、真跑 500"。遍历规则照抄 `template_tools._walk_validate`
            #    （两个静态检查点必须同口径；那边早就走对了，我这边漏了）。
            #    只有 `$raw` / `$if` 条件这类"值不参与常规渲染"的才跳过。
            if k in ("$then", "$else"):
                subs = [(v, f"{path}.{k}")]
            elif k == "$set" and isinstance(v, dict):
                subs = [(vv, f"{path}.$set.{vk}") for vk, vv in v.items()]
            elif k == "$switch" and isinstance(v, list):
                subs = [(br, f"{path}.$switch[{i}]") for i, br in enumerate(v)]
            elif isinstance(k, str) and k.startswith("$"):
                continue          # `$raw` / `$if` 条件：值不参与常规渲染
            else:
                subs = [(v, f"{path}.{k}")]
            for _sub, _subpath in subs:
                r = _find_repeat_missing_template(_sub, _subpath)
                if r is not None:
                    return r
    elif isinstance(node, list):
        if (
            len(node) < 2
            and node
            and isinstance(node[0], str)
            and _parse_repeat_directive(node[0]) is not None
        ):
            return f"{path}[0]"
        for i, v in enumerate(node):
            r = _find_repeat_missing_template(v, f"{path}[{i}]")
            if r is not None:
                return r
    return None


def _find_set_not_first(node: Any) -> str | None:
    """`$set` 不是对象的**第一个**键 → 引擎静默忽略它（局部变量根本没声明）。

    引擎语义：`_eval_object` 只在 `$set` 是第一个键时才声明局部变量。实测
    `{"a": 2, "$set": {"x": 1}}` → `{"a": 2}`（`$set` 被当普通未知键跳过，不报错）；
    后面若有人写 `${x}` 就会拿到"变量未定义"这种**指向错误位置**的报错。
    """
    if isinstance(node, dict):
        if "$raw" in node:      # 同上：`$raw` 子树不求值
            return None
        keys = list(node)
        if "$set" in keys and keys[0] != "$set":
            return keys[0]
        # ⚠️ `$switch` 分支里的 `$set` **无论排第几都不生效**（2026-10-17 第 7 轮审计 ④）：
        # 分支 dict 由 `_eval_switch` 直接读 `$if`/`$then`，**从不经过** `_eval_object`
        # —— 所以分支里的 `$set` 一次都不执行（引用了它的 `${变量}` 会报未定义；
        # 不引用则连错都没有，`$set` 里的副作用白写）。用哨兵值把它标出来。
        if isinstance(node.get("$switch"), list):
            for br in node["$switch"]:
                if isinstance(br, dict) and "$set" in br:
                    return _SET_IN_SWITCH_BRANCH
        for v in node.values():
            found = _find_set_not_first(v)
            if found:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_set_not_first(v)
            if found:
                return found
    return None


#: `_find_set_not_first` 的哨兵返回值：`$switch` 分支里的 `$set`（不生效）。
_SET_IN_SWITCH_BRANCH = "\x00switch-branch-set\x00"


def _find_dropped_sibling_keys(node: Any) -> tuple[str, list[str]] | None:
    """找出「指令与普通键并列」的对象里那些会被静默丢掉的键。

    ⚠️ 原实现只认 `$if` + `$then`，于是 `$switch` / `$raw` 的**同样后果**被放行
    （2026-10-16 全局审计实测）：

        {"$switch": [{"$else": 1}], "b": 2}  ->  '1'   （b 消失，lint 放行）
        {"$raw": 5, "b": 2}                  ->  '5'   （b 消失，lint 放行）

    这是「跑成功但结果错」的典型，必须靠 lint 拦。规则**键名**仍叫
    `lint_if_sibling_keys` —— 那是外部契约（`ai_knowledge` 的反馈映射表与
    benchmark 断言都按它取），改名会静默断掉回喂链路；这里只拓宽判据。
    """
    if isinstance(node, dict):
        drop = _dropping_directive(node)
        if drop is not None:
            extra = [k for k in node if not str(k).startswith("$")]
            if extra:
                return drop, extra
            if drop == "$raw":
                # `$raw` 的**兄弟**要判（上面已判），但 `$raw` 的**值**不求值 ——
                # 里面的键既不参与渲染也不是指令，进去扫是误报（第 5 轮审计 N-3）。
                # 其余兄弟此刻已被丢掉，也不必再进。
                return None
        for v in node.values():
            found = _find_dropped_sibling_keys(v)
            if found:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_dropped_sibling_keys(v)
            if found:
                return found
    return None
    return []


#: `${...}` 区间。不处理表达式内部含花括号的写法（罕见）；
#: 这类写法拿不到归一化，会以「变量未定义」的形式暴露，不会静默出错。
_EXPR_SPAN = re.compile(r"\$\{[^{}]*\}")


def normalize_template(template: str) -> str:
    """把 `${}` **内部**的 `request..x` 归一成 `request.json.x`。

    作用域必须限制在 `${}` 内：引擎的 `normalize_request_shorthand` 也只作用于
    `${}` 内部。原先 `re.sub` 打整份模板文本，会把**字面文案**里的
    `request..foo` 一起改写——服务出去的字节与模型输出不同（静默数据污染，
    2026-10-15 实测确认）。
    """
    def _fix(span: str) -> str:
        return re.sub(r"\brequest\.\.([A-Za-z_][A-Za-z0-9_]*)", r"request.json.\1", span)

    return _EXPR_SPAN.sub(lambda m: _fix(m.group(0)), template)



def _shielded_text(template: str) -> str:
    """屏蔽「引擎不求值」的区域，供纯文本规则扫描用。

    - `$${` 是转义，渲染出字面量 `${`，里面不是表达式
    - `$raw` 的值原样输出，引擎不求值

    2026-10-15 审计发现：`lint_request_double_dot` 与 `lint_request_quote` 原先跑在
    **未屏蔽**的文本上，于是 `$${request..x}` / `{"$raw": "...request..x..."}` 这类
    渲染正常的字面文案被误拒——同一位置的另 4 条规则都走了屏蔽，结论相反。
    """
    out = re.sub(r"\$\$\{[^}]*\}", "\x00ESC\x00", template)
    return _shield_raw_regions(out)


#: 模板原文里的 `$raw` **键**（后跟冒号）。
_RAW_KEY_RE = re.compile(r'"\$raw"\s*:\s*')


def _json_value_end(text: str, i: int) -> int:
    """从 `text[i]` 开始的一个 JSON 值，到哪里结束（返回**不含**的下标）。

    只做词法：字符串按转义规则找收尾引号；容器按括号配对（配对时跳过字符串）；
    标量读到分隔符。不求值、不要求整段是合法 JSON。
    """
    n = len(text)
    if i >= n:
        return i
    ch = text[i]
    # ⚠️ 扫不到收尾/配对时返回 `i`（= **不屏蔽**），不能返回 `n`（文末）
    # （2026-10-17 第 8 轮审计 ③，我上一轮引入的回归）：`$raw` 值里的括号漏写一个时，
    # 屏蔽会一路吃到文末 —— 后面**所有**文本规则（`request..` / 非内置函数…）全部静默失效，
    # 而基线在这些形态上全报得出来。本项目口径是"漏判方向必须大声"：
    # 拿不准就**不屏蔽**（宁可误报这个 `$raw` 内容，也不让真错被吞掉）。
    if ch == '"':
        j = i + 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                return j + 1
            j += 1
        return i
    if ch in "{[":
        depth = 0
        j = i
        while j < n:
            c = text[j]
            if c == '"':
                nj = _json_value_end(text, j)
                # ⚠️ **必须防"无进展"**（2026-10-17 第 10 轮审计 P0-1，我上一轮引入的**死循环**）：
                # 未闭合字符串时上面那支现在 `return i`（= 原样返回起点），于是这里
                # `j = nj` 不动 → `continue` → 又进同一个 `"` → **无限循环**。
                # `_shield_raw_regions` 只被 `lint_template` 调，而它在 async 端点里
                # **同步直调** → 一次请求就能把整个事件循环卡死（实测 3 种形态全挂）。
                # 判不了就不屏蔽（与本项目"漏判方向必须大声"的口径一致）。
                if nj <= j:
                    return i
                j = nj
                continue
            if c in "{[":
                depth += 1
            elif c in "}]":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        return i
    j = i
    while j < n and text[j] not in ",}] \t\r\n":
        j += 1
    return j


def _shield_raw_regions(text: str) -> str:
    """把每个 `$raw` 的**值区间**抹成空格（**位置屏蔽**，不是全文替换）。

    ⚠️ 为什么不能 `str.replace(值, " ")`（2026-10-17 第 7 轮审计 ③）：那是**全文**替换 ——
    `$raw` 里出现过的串，在模板**别处**的同名串也被一起抹掉，于是真正的错误被静默放行：

        {"ok": {"$raw": {"note": ["my_fn()"]}}, "bad": "${my_fn()}"}
        基线：报 lint_unknown_function（`${my_fn()}` 确实用了非内置函数）
        全文替换版：None —— 因为 `my_fn()` 被当成 `$raw` 内容抹掉了

    位置屏蔽只动 `$raw` 值自己那一段，别处不受影响。值区间用词法找（见 `_json_value_end`），
    所以不依赖 `json.loads` 成功 —— 坏 JSON 模板也能屏蔽。
    """
    out = list(text)
    for m in _RAW_KEY_RE.finditer(text):
        start = m.end()
        end = _json_value_end(text, start)
        for k in range(start, min(end, len(out))):
            if out[k] != "\n":          # 换行留着，免得把行号搅乱
                out[k] = " "
    return "".join(out)

def lint_template(template: str, mode: str = "json") -> str | None:
    """渲染前强校验：规则扫描历史高发语法错误，命中返回精准错误消息。

    比 jinja2 的 "expected name or number" 更有指向性——直接指出模板中的
    坏片段与修正版字符串（2026-08-31 基准实测：simple-02 三轮一字不差
    重复 request.. 双点号，泛化错误消息无法让模型自纠）。

    `mode`：**`json` 专属规则不能用在 text 模板上**（2026-10-15 审计实测）。
    `lint_unquoted_expression` 是个「JSON 引号状态机」，判的是 `${...}` 是否落在
    双引号之间；text 模板里 `<div>${request.json.x}</div>` 本来就不该有引号，
    于是 5/5 真实 text 模板被误拒——连 `assist` 自己喂给模型的 text few-shot
    示例都被拒，而引擎全部渲染正常。text 模式因此 100% 生成失败。
    """
    # 只扫 `${}` 内：字面文案里的 `request..` 不是语法错误（引擎也不改它）。
    # ⚠️ 还要**屏蔽引擎不求值的区域**（`$raw` 的值、`$${` 转义）——实测
    # `$${request..x}` / `{"$raw": "...request..x..."}` 渲染正常却被误拒，
    # 而同一位置的另 4 条规则都走了屏蔽，结论相反（2026-10-15 审计发现）。
    _expr_text = " ".join(_EXPR_SPAN.findall(_shielded_text(template)))
    bad_double = re.findall(r"\brequest\.\.[A-Za-z_][A-Za-z0-9_]*", _expr_text)
    if bad_double:
        frag = bad_double[0]
        fixed = frag.replace("request..", "request.json.")
        return (
            f"[lint_request_double_dot] 模板中的表达式 `{frag}` 非法：request 后"
            f"漏写一级容器名（json/headers/query/form）。正确写法：`{fixed}`。"
            "请全文搜索 request.. 并全部按此修正"
        )
    bad_quote = re.findall(r"\brequest\.[\"'][A-Za-z_][A-Za-z0-9_]*", _shielded_text(template))
    if bad_quote:
        frag = bad_quote[0]
        key = re.search("[\"']([A-Za-z_][A-Za-z0-9_]*)", frag).group(1)
        return (
            f"[lint_request_quote] 模板中的表达式 `{frag}` 非法：点号后不能跟引号。"
            f"正确写法：`request.json['{key}']` 或 `request.json.{key}`"
        )
    # 0) 裸表达式：值位置没包引号（确定性 JSON 错误，实测弱模型高频犯）。
    #    ⚠️ 只对 json 模式成立——text 模式的「值位置」概念根本不存在。
    if mode != "text":
        _unq = _find_unquoted_expr(template)
        if _unq:
            return (
                f"[lint_unquoted_expression] 表达式必须写在**引号内**。坏片段：`{_unq}`。"
                "值位置写 `${...}` 会让 JSON 解析把 `{` 当成对象开头，报「缺少有效的 JSON 值」。"
                '正确写法：把整个表达式用引号包起来，如 `"${request.json.x}"`'
            )
    # ---- 以下三条来自 2026-10-15 基准校准阶段的实测陷阱（每条都有回归测试）----
    # 1) $if 与普通键并列：引擎只返回 $then 子树，**静默丢掉兄弟键**且不报错。
    #    v1 基准的 complex-05 就栽在这里，却被判 render_ok=True。
    _parsed_for_cond: Any = None
    try:
        _parsed = json.loads(template)
        _parsed_for_cond = _parsed
    except Exception:  # noqa: BLE001 —— 非 JSON 模板由渲染层报错，这里不抢
        _parsed = None
    if _parsed is not None:
        # 未知指令（像指令笔误的 `$` 键）：引擎抛 `unknown_directive`。
        # 判据与引擎**共用** `json_ast.looks_like_directive_typo` —— 静态侧不同口径
        # 就是「lint 说 OK、真跑 500」那种不 sound 的判定（2026-10-17 审计实测）。
        _unknown = find_unknown_directives(_parsed)
        if _unknown:
            _p, _k = _unknown[0]
            return (
                f"[lint_unknown_directive] 未知指令 `{_k}`（位置 `{_p}`）：像是指令名的笔误。"
                "支持的指令：$if / $then / $else / $set / $switch / $raw。"
                "数组循环要写成数组首元素 `\"${repeat(...)}\"`（**没有 `$repeat` 这个对象层指令**）。"
                "确实要原样输出这个 `$` 键，把它包进 `$raw`（`$raw` 的值不参与渲染）。"
            )
        # `$switch` / `$set` 的形状：引擎抛 `switch_invalid` / `set_invalid`，
        # 而 lint 原来一条都不报（`_walk_validate` 有、lint 没有 —— 两个静态检查点不一致）
        _bad_shape = _find_bad_directive_shape(_parsed)
        if _bad_shape:
            _p2, _k2, _want = _bad_shape
            return (
                f"[lint_directive_shape] `{_k2}` 的值必须是**{_want}**（位置 `{_p2}`）——"
                "引擎会直接报错。`$switch` 的分支形如 "
                '`{"$if": 条件, "$then": 结果}`，末尾可加 `{"$else": 结果}`。'
            )

        _orphan = _find_orphan_branch_keys(_parsed)
        if _orphan:
            _k3, _need = _orphan
            return (
                f"[lint_orphan_branch_key] `{_k3}` 孤零零出现（这个对象里没有 `{_need}`）——"
                "引擎会把它当未知指令**直接跳过**，既不报错也不生效"
                '（`{"$then": ...}` 单独出现时整个对象渲染成 `{}`）。'
                f"`{_k3}` 只在 `$if` / `$switch` 的分支里才有意义。"
            )

        _repeat_missing = _find_repeat_missing_template(_parsed)
        if _repeat_missing:
            return (
                f"[lint_repeat_missing_template] 数组首元素是 `${{repeat(...)}}`，"
                f"但后面没有模板元素（位置 `{_repeat_missing}`）——引擎会直接报错。"
                '正确写法：`["${repeat(n)}", 元素模板, ...]`，**至少要有 1 个模板元素**；'
                "只要一条就不要用 `$repeat`，直接写那个元素即可。"
            )

        _not_first = _find_set_not_first(_parsed)
        if _not_first == _SET_IN_SWITCH_BRANCH:
            return (
                "[lint_set_in_switch_branch] `$switch` 的分支里写 `$set` **不会生效**"
                "（分支对象不参与局部变量声明，与排在第几个键无关）：要声明变量请写进"
                "分支的 `$then` 里 —— 否则引用了它的 `${变量}` 会报「变量未定义」，"
                "不引用则连错都没有。"
            )
        if _not_first:
            return (
                f"[lint_set_not_first] `$set` 不是对象的第一个键（第一个是 `{_not_first}`）"
                "—— 引擎只在 `$set` 是**第一个键**时才声明局部变量，否则**静默忽略**它，"
                "后面的 `${变量名}` 会报「变量未定义」这种指向错误位置的错。"
                "把 `$set` 挪到对象第一个键。"
            )

        _sib = _find_dropped_sibling_keys(_parsed)
        if _sib:
            _drop, _keys = _sib
            names = "、".join(f"`{k}`" for k in _keys[:3])
            # ⚠️ 文案必须点名**真正触发的指令**：原来一律说"只返回 `$then` 的内容"，
            # 而 `$switch` / `$raw` 根本没有 `$then`（2026-10-16 全局审计：判据拓宽到
            # 三个指令后，文案得跟着说准，否则把用户指向一个不存在的字段）。
            return (
                f"[lint_if_sibling_keys] 指令与普通键并列（{names}）：引擎遇到 `{_drop}` 会"
                "**直接返回它的结果**，同一对象里的其它键被**静默丢掉**且不报错。"
                f"正确写法：把要保留的键移出这个对象（`{_drop}` 的分支节点里），"
                f"或让整个对象就只有 `{_drop}`。"
            )
    # 纯文本规则扫描用文本：屏蔽「引擎不求值」的区域，避免误伤（2026-10-15 三轮对抗验证）
    #   - `$${` 是转义，渲染出字面量 `${`，里面的内容不是表达式
    #   - `$raw` 的值原样输出，引擎不求值
    _scan_text = _shielded_text(template)

    # 2b) `${faker.name}`（漏括号）与 `${faker.nosuch}`（拼错）：引擎抛
    #     `method_not_called` / `unknown_faker_member` —— 静态侧同口径。
    # ⚠️ 判据要覆盖**任意值位置**，不能只匹配整串 `${faker.X}`：
    # `${faker.name|default('x')}` / `${[faker.name]}` / `${faker.name or 'x'}` /
    # `${faker.name|upper}` 在引擎里**都会**抛 `method_not_called`（包装对象被当值用），
    # 而旧正则一条都不覆盖（2026-10-17 审计实测"引擎报错但静态放行"）。
    for _m in re.finditer(r"\$\{([^{}]*)\}", _scan_text):
        _member = find_bare_member_use(_m.group(1))
        if _member:
            return (
                f"[lint_faker_member_not_called] `faker.{_member}` 少了调用或写错了："
                f"方法要写成 `${{faker.{_member}()}}`；属性（如 `faker.locale`）可以直接用；"
                "名字不存在时到函数库面板查可用方法。"
            )

    # 2) （已移除）`request.<容器>.<dict方法>` 撞名规则。
    #    2026-10-16：这个**陷阱已在平台侧消除**——`sandbox.py` 的
    #    `MockSandboxedEnvironment.getattr` / `getitem` 让 Mapping 上的属性访问与
    #    下标访问都**优先取字段**，`request.json.items` 现在拿到的是字段值而不是方法对象
    #    （且缺键时是 Undefined 而非方法对象，`default()` 能兜住）。
    #    陷阱没了，这条 lint 就从「抓错」变成了「误报」，必须同步删掉
    #    （否则模型写对了也会被拦下来重生成）。
    #    这是模板面**一次未过的头号模式**（Deepseek/GLM 最近两轮 11 次里 4 次），
    #    加提示词警告无效（lint 段 A/B 证伪：8% vs 9%）——
    #    **让陷阱不可能发生，比反复提醒别踩更有效。**

    # 3) random_str 的第二个参数是**字符集**不是范围：'0-9' 里的 `-` 会被当成普通字符，
    #    产出的字符串混进 `-`（实测 199-00090-- 这类垃圾值），而渲染不报错。
    #    只在「整串由 X-Y 形状的片段组成」时才判违规（'abc-def' 是合法字符集，不拦）。
    _charset = re.search(r"random_str\(\s*[^,)]+,\s*['\"]([^'\"]+)['\"]\s*\)", _scan_text)
    if _charset and re.fullmatch(r"(?:[0-9A-Za-z]-[0-9A-Za-z])+", _charset.group(1)):
        _cs = _charset.group(1)
        return (
            f"[lint_random_str_charset] `random_str` 的第二个参数是**字符集**不是范围："
            f"`{_cs}` 里的 `-` 会被当成一个普通字符，产出的字符串会混进 `-`。"
            "要数字请写 `'0123456789'`，要十六进制写 `'0123456789abcdef'`；"
            "随机手机号直接用 `faker.mobile()`。"
        )
    # 3b) 点号访问带连字符的键：`request.json.user-id` 会被解析成
    #     `request.json.user` 减 `id`，报出「变量未定义：request.json.user」这种
    #     **完全误导**的错误（真正的问题是 `-`）。正确写法是方括号。
    _dash = re.search(
        r"request\.(?:json|query|headers|form)\.([A-Za-z_][A-Za-z0-9_]*-[A-Za-z0-9_-]*)",
        _scan_text,
    )
    if _dash:
        _k = _dash.group(1)
        _head = _k.split("-")[0]
        return (
            f"[lint_dot_path_dash] `request.json.{_k}` 里的 `-` 不是合法属性名字符："
            f"引擎会把它当成减号，报出「变量未定义：request.json.{_head}」这种**误导性**错误。"
            f"正确写法：`request.json['{_k}']`"
        )
    # 4) 表达式是 **Python 语法**：`&&` / `||` / `? :` 都是确定性语法错误。
    #    实测：`&&` → unexpected char '&'；`cond ? x : y` → unexpected char '?'。
    #    **`$if` / `$switch` 的条件值也要扫**——那正是模型最常写 `&&` 的地方
    #    （2026-10-15 三轮对抗验证：原先只扫 `${}`，条件里的运算符全部漏报）。
    _exprs = list(re.findall(r"\$\{(.*?)\}", _scan_text, flags=re.S))
    if _parsed is not None:
        _exprs.extend(_iter_if_conditions(_parsed))
    for _expr in _exprs:
        # 先剥掉字符串字面量，避免把 'what?' 这类内容误判成三目
        _stripped = re.sub(r"'[^']*'|\"[^\"]*\"", "", _expr)
        for _bad, _fix in (("&&", "and"), ("||", "or")):
            if _bad in _stripped:
                return (
                    f"[lint_js_operator] 表达式里的 `{_bad}` 不是平台语法："
                    f"平台表达式是 **Python 语法**，请改用 `{_fix}`。"
                )
        if re.search(r"\S\s*\?\s*\S", _stripped) and ":" in _stripped:
            return (
                "[lint_js_operator] 表达式里的 `? :`（JS 三目）不是平台语法："
                "平台表达式是 **Python 语法**，请改用 `x if 条件 else y`，"
                "或用 `$switch` / `$if` 指令做分支。"
            )

    from app.template.manual import list_functions as _lf

    known = {fn["name"] for fn in _lf()}
    # 合法顶层：注册函数 + 已知命名空间（faker.phone() 的顶层是 faker）
    # JSON 指令名（repeat/if/switch 等不作为 ${} 函数，但放行避免误拦——
    # 模型在回喂下已改用正确数组首元素形态）
    allowed = known | {"request", "path", "path_params", "vars", "faker",
                       "repeat", "if", "then", "else", "switch", "set", "raw"}
    bad_fn = [
        m.group(1)
        # ⚠️ 必须扫 `_scan_text`（屏蔽区）而不是原文：`$raw` 的值引擎**不求值**、
        # `$${` 是转义 —— 两者里的"函数调用"都是字面量，扫原文会**误拒**渲染正常的模板
        # （2026-10-16 全局审计：这是同一函数里 8 条规则中**唯一**没走屏蔽区的一条，
        # 而 `_shielded_text` 的 docstring 自己就写着"同一位置的另 4 条规则都走了屏蔽"）。
        for m in re.finditer(r"\$\{\s*([A-Za-z_]\w*)\s*\(", _scan_text)
        if m.group(1) not in allowed
    ]
    if bad_fn:
        names = ", ".join(sorted(set(bad_fn))[:3])
        allowed = ", ".join(sorted(known))
        return (
            f"[lint_unknown_function] 模板调用了非内置函数：`{names}`。"
            f"只能使用下列内置函数：{allowed}。不要使用函数的内部实现路径"
        )

    # 条件串（`$if` / `$switch[].$if` 的值）是**裸表达式**、没有 `${}`，
    # 所以基于 `${}` 的规则扫不到它们。放在**所有具体规则之后**：
    # `lint_js_operator` 那条也扫条件，它的文案更精准，必须优先。
    if _parsed_for_cond is not None:
        for _cond in _iter_if_conditions(_parsed_for_cond):
            _cm = find_bare_member_use(_cond)
            if _cm:
                return (
                    f"[lint_faker_member_not_called] 条件里的 `faker.{_cm}` 少了调用："
                    f"要写成 `faker.{_cm}()`（条件位置是裸表达式，不写括号会静默判真）。"
                )
            _csyn = find_syntax_error(_cond)
            if _csyn:
                _csyn_zh, _ = _csyn
                # 中文半自带「表达式语法错误：」框架，别再套一遍（会重复）
                return f"[lint_expression_syntax] 条件 `{_cond}` —— {_csyn_zh}。"

    # 2c) 表达式语法错：引擎抛 `template_syntax_error`。**静态可判且不会误报** ——
    #     只编译不求值。放在具体规则之后，让 `lint_js_operator` 那类更精准的文案先出。
    # ⚠️ JSON 模板必须扫 **json.loads 解码后**的字符串，不能扫原文（2026-10-17 第 5 轮
    # 审计 FP-4）：JSON 字符串里的 `\"` / `\\n` 是**转义**，引擎先解码再求值，静态却
    # 拿带反斜杠的原文去编译 ——
    #     {"v": "${faker(\"en_US\").ein()}"}   引擎 200，lint 报 template_syntax_error
    # 合法模板被判错（静态判定对引擎不 sound）。解码后两者一致；
    # 只有**解析不出 JSON** 的模板（值位置裸表达式那种）才退回原文扫描。
    if mode == "json" and _parsed is not None:
        # ⚠️ 取表达式要用引擎的扫描器（`scan_placeholders_ex`，引号 / 嵌套花括号感知），**不能**用
        # 非贪婪正则 `\$\{(.*?)\}`（2026-10-17 第 6 轮审计 ③，我上一轮引入的回归）：
        # 表达式里只要出现字符串字面量内的 `}`，正则就在那里截断 →
        #   `{"v": "${ '}' }"}`        引擎 200，lint 报"表达式语法错误：` '`"
        #   `{"v": "${ {'a':1}['a'] }"}` 同上（停在第一个 `}`）
        # 而且 `/template/validate` 走的是同一个引擎扫描器 → **两个静态检查点结论相反**，
        # 正是这一轮想消灭的那类不 sound。这里只把**输入**换成解码后的字符串值。
        # ⚠️ 用 `scan_placeholders_ex` 而不是静默版（第 16 轮审计 P1）：
        #    预算耗尽时静默版会**少扫**，其后的表达式一律按字面量 —— 等于
        #    "lint 说 OK、真跑 500"。截断本身是对的（防 DoS），问题在**静默**。
        #    实测最小复现 138 字符：`"${"*67 + "${1+}"` 静默版返回 None。
        _syntax_exprs: list[str] = []
        for _sv in _iter_json_strings(_parsed):
            _spans, _trunc = scan_placeholders_ex(_sv)
            if _trunc:
                return (
                    "[lint_scan_truncated] 模板里有过多未闭合的 `${`，静态检查已中止 —— "
                    "**后面的表达式没有被检查**。请先修掉这些未闭合的 `${`"
                    "（常见原因：该写字面量 `$${` 的地方写成了 `${`，或漏了 `}`）。"
                )
            _syntax_exprs.extend(
                _expr for _s0, _e0, _expr in _spans if _expr is not None
            )
    else:
        _spans, _trunc = scan_placeholders_ex(_scan_text)
        if _trunc:
            return (
                "[lint_scan_truncated] 模板里有过多未闭合的 `${`，静态检查已中止 —— "
                "**后面的表达式没有被检查**。请先修掉这些未闭合的 `${`"
                "（常见原因：该写字面量 `$${` 的地方写成了 `${`，或漏了 `}`）。"
            )
        _syntax_exprs = [_expr0 for _s0, _e0, _expr0 in _spans if _expr0 is not None]
    for _expr0 in _syntax_exprs:
        _syn = find_syntax_error(_expr0)
        if _syn:
            _syn_zh, _ = _syn
            return (
                # 中文半自带「表达式语法错误：」框架，别再套一遍（会重复）
                f"[lint_expression_syntax] 表达式 `{_expr0}` —— {_syn_zh}。"
                "表达式用 **Python 语法**（不是 JS）：`and` / `or` / `x if c else y`。"
            )

    return None


def validate_template(
    template: str, mode: str, context: dict[str, Any] | None,
    sample_vars: dict[str, Any] | None = None,
    faker_locale: str | None = None,
) -> tuple[bool, str | None, str | None]:
    """本地试运行：真实渲染模板，返回 (render_ok, sample_output, error_message)。

    `faker_locale` 透传到上下文：不传用 DEFAULT_LOCALE，与生产
    （`project.faker_locale`）可能不一致（2026-10-15 审计 B3）。
    """
    # ⚠️ **在子进程里渲染**（2026-10-17 第 15 轮审计实测）：原先这里是进程内
    #    `render_json`，跑在**事件循环线程**上 —— `${request.json.a ** request.json.b}`
    #    （sample body 里 a/b 是大数）实测 **20 s 未返回** → 整个后端事件循环冻结，
    #    所有用户一起卡。真跑链已经隔离，AI 自验证链漏了。
    payload = _validation_ctx_payload(context, sample_vars, faker_locale=faker_locale)
    # ⚠️ **json 模式要先自己判 JSON 合法性**：子进程走的是
    #    `render_body_with_fallback`，它对非法 JSON 会**回退到 text 渲染**
    #    （那是真跑链的正确语义），而校验器的语义是**判失败**
    #    （"模板不是合法 JSON"）。不做这一步，非法 JSON 会变成 `ok=True`
    #    —— 预览绿、上线 500（第 15 轮自查实测：`validate_template('not json',
    #    'json', {})` 曾返回 `(True, 'not json at all', None)`）。
    if mode == "json":
        try:
            json.loads(template)
        except json.JSONDecodeError as e:
            return False, None, f"模板不是合法 JSON：{e}"
    try:
        out = render_isolated({
            "template": template,
            "is_json_mode": mode == "json",
            "ctx": payload,
        })
        return True, out, None
    except TemplateRenderError as e:
        if mode == "json" and e.code == "json_parse_error":
            # 不是合法 JSON → 也许用户要的是文本；按 json 模式直接判失败
            return False, None, f"模板不是合法 JSON：{e}"
        return False, None, f"[{e.code}] {e}"
    except Exception as e:  # noqa: BLE001 —— 校验器把一切异常转为可回喂的错误信息
        return False, None, f"{type(e).__name__}: {e}"


def _probe_prefix(base_url: str) -> str:
    """连通性测试的前缀归一化：兼容"前缀"和"完整地址"两种填法。

    - https://api.example.com/v1 → 本身就是前缀
    - https://api.example.com/v1/chat/completions → 去掉后缀还原前缀
    调用方按探测方式开关（probe_mode）拼接真实端点：所填即所测，不盲猜版本段。
    """
    base = (base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/messages", "/responses", "/models"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base.rstrip("/")


def _protocol_endpoint(base_url: str, api_format: str) -> str:
    """按协议拼真实端点（前缀已由 _probe_prefix 归一化，不做版本盲猜）。"""
    prefix = _probe_prefix(base_url)
    if api_format == "anthropic":
        return prefix + "/messages"
    if api_format == "openai_responses":
        return prefix + "/responses"
    return prefix + "/chat/completions"


def _protocol_headers(api_format: str, api_key: str) -> dict:
    if api_format == "anthropic":
        return {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
    return {"Authorization": f"Bearer {api_key}"}


def _protocol_label(api_format: str) -> str:
    return {
        "openai_chat": "OpenAI 对话",
        "anthropic": "Anthropic",
        "openai_responses": "OpenAI Responses",
    }.get(api_format, "OpenAI 对话")


def _client_for(proxy_url: str | None, timeout_s: int) -> "httpx.AsyncClient":
    """构造出站 client：有代理则走 AsyncHTTPTransport（httpx 0.27 无 proxy 直传参数）。

    无显式代理时保留 trust_env（容器级 HTTP(S)_PROXY 继续有效），但把
    「是否走环境代理」记到 client 上：走代理时钉 IP 的 SNI 会被 httpcore
    忽略，_pinned_post/get 改回原 URL。

    代理合法性在此处再守一次：写入入口（配置页/系统设置）虽已用 parse_proxy_url
    校验，但环境变量 MOCKAPI_AI_PROXY_URL 未经该入口。非法值在此抛 400 业务错，
    而不是让 httpx 内部 ValueError/ImportError 逃逸成 500。
    """
    if proxy_url and str(proxy_url).strip():
        proxy = str(proxy_url).strip()
        if not (proxy.startswith("http://") or proxy.startswith("https://")):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"出口代理地址无效（须以 http:// 或 https:// 开头）：{proxy[:60]}。"
                "请检查 AI 配置的出口代理、系统设置全局代理或 MOCKAPI_AI_PROXY_URL 环境变量",
                key="errors.ai.badProxyUrl",
                params={"p1": str(proxy[:60])},
            )
        transport = httpx.AsyncHTTPTransport(proxy=proxy)
        client = httpx.AsyncClient(transport=transport, timeout=timeout_s)
        client._mockapi_via_proxy = True
        client._mockapi_proxy_mode = "explicit"
        return client
    client = httpx.AsyncClient(timeout=timeout_s)
    # httpx 默认 trust_env；环境代理存在时 CONNECT 目标用 IP 会丢 SNI，
    # 与显式 proxy_url 同样处理：不钉 IP，交回域名给代理。
    # 注意这里只是「环境里存在代理变量」，具体某个 URL 是否走代理由
    # _url_uses_proxy 按 httpx 的实际 mounts（含 NO_PROXY）判定——否则
    # 只设 HTTP_PROXY 时 HTTPS 目标也会被跳过钉 IP（审计 P1-4）。
    if any(os.environ.get(k) for k in (
        "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
        "ALL_PROXY", "all_proxy",
    )):
        client._mockapi_via_proxy = True
        client._mockapi_proxy_mode = "env"
    return client


class _FailingClient:
    """`_client_for` 构造失败时的替身，把构造错误推迟到第一次请求。

    连通测试里 `async with _client_for(...)` 的构造发生在 try 之外：非法代理
    前缀抛 AppError、httpx 内部抛 ValueError，都会穿透成 500，弹窗只看到
    「服务器错误」。改用 `_client_for_probe` 后，构造错误由本替身在 get/post
    时抛出，交给既有 except 分支转成测试结果（审计 P0）。
    """

    def __init__(self, exc: BaseException):
        self._exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def get(self, *args, **kwargs):
        raise self._exc

    async def post(self, *args, **kwargs):
        raise self._exc


def _client_for_probe(proxy_url: str | None, timeout_s: int):
    """探活用 client：构造失败不抛，返回一个请求时才失败的替身。"""
    try:
        return _client_for(proxy_url, timeout_s)
    except AppError as e:
        return _FailingClient(e)
    except Exception as e:  # noqa: BLE001 - 探活必须把任何构造失败变成结果
        return _FailingClient(
            AppError(
                ErrorCode.BAD_REQUEST,
                f"创建 HTTP 客户端失败：{type(e).__name__}: {e}",
                key="errors.ai.clientCreateFailed",
                params={
                    "p1": str(type(e).__name__),
                    # 异常原文可能夹带中文（i18n 守卫）；界面只给中性类名，
                    # 完整信息保留在上面的 message 与日志里。
                    "p2": str(type(e).__name__),
                },
            )
        )


def _url_uses_proxy(client: Any, url: str) -> bool:
    """这个 URL 是否真的会走代理（按 httpx 的 mounts + NO_PROXY 判定）。

    旧实现只看 client 上的布尔标记，而标记只表示「环境里存在任一 proxy
    变量」：仅设 HTTP_PROXY 时 HTTPS 目标并不走代理，却被当成走代理，
    钉 IP 被跳过，DNS 重绑定窗口重开（审计 P1-4）。
    """
    mode = getattr(client, "_mockapi_proxy_mode", None)
    if mode == "explicit":
        return True
    if mode != "env":
        return False
    try:
        target = httpx.URL(url)
        for pattern, transport in getattr(client, "_mounts", {}).items():
            if pattern.matches(target):
                return transport is not None
    except Exception:  # noqa: BLE001 - 判定失败时保守地按「走代理」处理
        return True
    return False


def _extract_anthropic_content(data: Any) -> str:
    """Anthropic /messages：content[] 中 type=text 块拼接。"""
    if not isinstance(data, dict):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应格式异常：响应体不是 JSON 对象",
            key="errors.ai.badResponseNotObject",
        )
    blocks = data.get("content")
    if not isinstance(blocks, list):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应格式异常：缺少 content 数组",
            key="errors.ai.badResponseNoContentArray",
        )
    parts = [
        b.get("text", "")
        for b in blocks
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    text = "".join(parts).strip()
    if not text:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应缺少文本内容（content 中无 text 块）",
            key="errors.ai.emptyTextAnthropic",
        )
    return text


def _extract_responses_content(data: Any) -> str:
    """OpenAI /responses：output[] → message → output_text 拼接，兼容易 output_text 聚合字段。"""
    if not isinstance(data, dict):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应格式异常：响应体不是 JSON 对象",
            key="errors.ai.badResponseNotObject",
        )
    parts: list[str] = []
    output = data.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "message":
                for b in item.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "output_text" \
                            and isinstance(b.get("text"), str):
                        parts.append(b["text"])
            elif item.get("type") == "output_text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
    agg = data.get("output_text")
    if not parts and isinstance(agg, str) and agg.strip():
        parts.append(agg)
    text = "".join(parts).strip()
    if not text:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应缺少文本内容（output 中无文本块）",
            key="errors.ai.emptyTextResponses",
        )
    return text


def _extract_content_for(api_format: str, data: Any) -> str:
    if api_format == "anthropic":
        return _extract_anthropic_content(data)
    if api_format == "openai_responses":
        return _extract_responses_content(data)
    return _extract_chat_content(data)


# Anthropic 协议的 max_tokens 是**必填**参数，所以"用户不填"这一档必须给个值。
# 取 128000（2026-10-13 用户指定，与当前主流模型的输出量级一致）。
#
# ⚠️ 这里**刻意不维护"型号 → 上限"表**：那种表会随型号发布持续过期，而过期的
#    表现是"明明模型支持，我们却发一个保守值"或"明知超限还发上去"。
#    改用**运行时兜底**：上游以 400 拒绝当前预算（_MAX_TOKENS_TOO_LARGE_RE 命中）
#    就降到 _MAX_TOKENS_FALLBACK 重试一次。于是：
#      · 模型接受 128000 → 拿到最大预算（"不填"尽可能接近真不限制）
#      · 模型不接受       → 自动降到 8192，仍然成功，只是多一次请求
#    两种情况下用户都不会看到一个归错因的错。
_ANTHROPIC_DEFAULT_MAX_TOKENS = 128_000
_MAX_TOKENS_FALLBACK = 8192


def validate_ai_base_url(value: str, field: str = "AI 服务地址") -> str:
    """保存期只做形状校验（scheme/host/凭据），不做 DNS/私网判断。

    私网是否放行取决于运行时的全局开关（ai_allow_private_urls），保存时
    不能一刀切拒绝本地 Ollama；但 file://、gopher://、带 userinfo 的地址
    没有合法上游语义，应在落库前拒绝，避免把脏数据留给运行时。
    """
    from urllib.parse import urlparse

    v = str(value or "").strip()
    if not v:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{field}不能为空（或全空白）",
            key="errors.ai.fieldRequired",
            params={"p1": str(field)},
        )
    # 控制字符（含 \x00、换行）不是合法 URL 的一部分：httpx 会在构造
    # request 时抛 InvalidURL/UnicodeError，保存期不拦就会留到运行时报 500。
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in v):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{field}不能包含控制字符（换行、制表符等）",
            key="errors.ai.fieldHasControlChars",
            params={"p1": str(field)},
        )
    try:
        parsed = urlparse(v)
    except ValueError as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{field}格式不合法：{e}",
            key="errors.ai.fieldMalformedUrl",
            # 异常原文可能夹带非界面语言（i18n 守卫：params 不得带中文）；
            # 界面只展示中性类名，完整原文仍在 message 里供排查。
            params={"p1": str(field), "p2": str(type(e).__name__)},
        ) from e
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{field}必须是 http(s) URL",
            key="errors.ai.fieldNotHttpUrl",
            params={"p1": str(field)},
        )
    if parsed.username or parsed.password:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"{field}不能包含账号密码",
            key="errors.ai.fieldHasCredentials",
            params={"p1": str(field)},
        )
    return v


def _looks_degenerate(text: str) -> bool:
    """检测模型是否陷入**重复死循环**（degenerate repetition）。

    为什么需要它：2026-10-13 去掉 max_tokens 的强制上限后（改成"用户不填就不限制"），
    模型少了那道硬停止条件。某些 prompt 会让模型反复输出同一段内容，一直生成到它
    自己的输出上限为止 —— 那是几万 token 的垃圾，既慢又贵，而且解析必失败，
    用户看到的是一个莫名的 JSON 解析错，真正的原因（模型疯了）反被埋掉。

    ⚠️ 判据**不能**用压缩率（第一版就是这么写的，实测误杀）：JSON 本身就高度可压缩
       （重复的 key、相似的元素结构），一段 8000 字节的合法 JSON 压完能到 60:1 以上，
      与死循环的压缩率无法区分。实测 `'{"a0":1},' * 800` 这种合法内容被判成死循环。

    现在的判据是**逐字相同的行连续重复**：
      ① 有换行时：最长一段"连续且完全相同的行"超过阈值。死循环的典型形态就是同一行
         复读几百遍；而合法 JSON 数组的元素之间有 `,`、key 往往带下标，不会逐字相同。
      ② 无换行时（模型复读一整行不带换行，或单字符爆炸）：看**去重后的字符种类数**。
         正常文本再重复也用得上几十个字符；`'z' * 40000` 只有 1 种。

    两个判据都要求"内容已经很长"——短回复不可能是死循环，也给合法短内容零误伤。
    """
    if not text:
        return False
    n = len(text)
    if n < 4000:
        return False

    lines = text.split("\n")
    if len(lines) > 1:
        # ① 最长连续相同行（忽略纯空白行：缩进/空行重复是排版不是死循环）
        best = cur = 1
        for i in range(1, len(lines)):
            prev, now = lines[i - 1].strip(), lines[i].strip()
            if now and now == prev:
                cur += 1
                if cur > best:
                    best = cur
            else:
                cur = 1
        if best >= 20:
            return True

    # ② 无换行（或换行很少）时的字符多样性。
    #    ⚠️ 阈值刻意压到 4（第一版是 8，实测贴边误杀）：一段紧凑 JSON 哪怕 key 很
    #    少，也必然用到引号/括号/数字/字母 —— 8 种是可能的。而真正的单字符爆炸
    #    （'z'*40000）只有 1 种、双字符循环 2 种。**宁可漏判，不可误杀**：
    #    漏判的代价是多等一会儿拿到垃圾再报解析错，误杀的代价是合法模板被拒。
    if len(lines) <= 3:
        if len(set(text)) <= 4:
            return True
    return False


def _is_truncated_for(api_format: str, data: Any) -> bool:
    """各协议截断判定：chat 看 finish_reason；anthropic 看 stop_reason；responses 看 status。"""
    if not isinstance(data, dict):
        return False
    if api_format == "anthropic":
        return data.get("stop_reason") == "max_tokens"
    if api_format == "openai_responses":
        return data.get("status") == "incomplete"
    return _is_truncated(data)


_AUTH_REJECTION_KEYWORDS = (
    # 英文：上游把 Key/额度/权限问题包装成 400 时的常见字样
    "free tier", "unauthor", "invalid api key", "incorrect api key",
    "authentication", "permission", "forbidden", "api key", "apikey",
    "invalid_token", "expired",
    # 中文：额度/鉴权类字样
    "额度", "欠费", "鉴权", "无权", "未授权", "过期", "密钥",
)


def _looks_like_auth_rejection(summary: str) -> bool:
    """上游 400 摘要是否更像 Key/授权问题而非模型名错误。"""
    low = (summary or "").lower()
    return any(k in low for k in _AUTH_REJECTION_KEYWORDS)


def _summarize_upstream_body(
    resp: "httpx.Response", limit: int = 300,
    mask: "Any | None" = None,
) -> str:
    """把上游错误响应提炼成一句人话，绝不原样倾倒整页 HTML。

    ``mask`` 在**截断之前**作用于完整文本：长 Key 被先截断就再也匹配不到，
    剩下的密钥材料会原样出现在 detail 里（审计 P1-1）。
    """
    def _cut(s: str) -> str:
        return (mask(s) if mask else s)[:limit]

    try:
        ct = resp.headers.get("content-type", "")
    except Exception:  # noqa: BLE001
        ct = ""
    try:
        text = (resp.text or "").strip()
    except Exception:  # noqa: BLE001
        text = ""
    if not text:
        return "空响应"
    head = text[:15].lower()
    if "html" in (ct or "").lower() or head.startswith(("<!doctype", "<html")):
        return "返回了网页（HTML）而非 API 响应：地址可能填的是官网/控制台地址，而非 API Base URL"
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return _cut(str(err["message"]))
        if isinstance(err, str) and err.strip():
            return _cut(err.strip())
        for key in ("message", "msg", "detail"):
            if data.get(key):
                return _cut(str(data[key]))
    return _cut(re.sub(r"\s+", " ", text))


def _mask_secret(text: str, secret: str | None) -> str:
    """把上游回显的凭据从摘要里抹掉。

    上游常把请求里的 Key 原样回显（"Incorrect API key provided: sk-..."），
    而这段摘要会经 ``detail`` 直接展示给**项目成员**（连通测试只要求成员
    身份，不要求管理员）。Key 在配置接口里是 write-only 的，不该从这条
    侧路漏出去。``redact_text`` 只认 ``key=value`` / JSON 结构，认不出裸的
    高熵串，所以这里按「我们刚发出去的那个 Key」做精确替换。
    """
    if not secret:
        return text
    import base64 as _b64
    import json as _json
    import re as _re
    from urllib.parse import quote as _quote, quote_plus as _quote_plus

    forms: set[str] = {secret}
    try:
        escaped = _json.dumps(secret)
        forms.add(escaped)
        forms.add(escaped[1:-1])
    except (TypeError, ValueError):  # pragma: no cover - str 恒可序列化
        pass
    try:
        b64 = _b64.b64encode(secret.encode("utf-8")).decode("ascii")
        forms.add(b64)
        # 上游常把 base64 的 padding 去掉后回显
        forms.add(b64.rstrip("="))
    except Exception:  # pragma: no cover
        pass
    try:
        # Key 进过 URL（query/header）时，上游可能按百分号编码回显
        forms.add(_quote(secret, safe=""))
        forms.add(_quote_plus(secret, safe=""))
    except Exception:  # pragma: no cover
        pass
    if len(secret) >= 16:
        # 上游截断回显（前 N 位 + *** + 后 4 位）：前缀仍是密钥材料
        forms.add(secret[:12])
    for form in sorted((f for f in forms if f), key=len, reverse=True):
        text = text.replace(form, "***")
    # 换行/空格拆分的 Key：逐字符之间允许少量空白。上游有时把 Key
    # 按行宽折断（"sk-liv\ne-..."），精确匹配完全失效（审计 P0-2）。
    # 0-3 个空白字符足以覆盖换行/空格，也避免跨全文乱匹配。
    # 短 Key 不做这条：逐字符匹配会命中大量正常文本，把摘要洗成乱码。
    if len(secret) >= 8:
        split_pat = r"\s{0,3}".join(_re.escape(ch) for ch in secret)
        split_flags = _re.IGNORECASE if secret.isascii() else 0
        text = _re.sub(split_pat, "***", text, flags=split_flags)
        if len(secret) >= 16:
            # 省略号截断（前 8 位 + … + 后 4 位）
            ellipsis_pat = (
                _re.escape(secret[:8]) + r"[\s\S]{0,8}" + _re.escape(secret[-4:])
            )
            text = _re.sub(ellipsis_pat, "***", text, flags=split_flags)
    if len(secret) >= 8 and secret.isascii():
        # 大小写变形（Key 本身可能被上游 uppercase 后回显）
        text = _re.sub(_re.escape(secret), "***", text, flags=_re.IGNORECASE)
    return text


def _mask_result(result: dict[str, Any], secret: str | None) -> dict[str, Any]:
    """连通测试的统一出口：所有可能回显上游文本的字段都过脱敏。

    ``models`` / ``url`` / ``tried`` 也必须脱敏——上游可以把 Key 放进
    模型名或 URL query 里，旧实现只洗 ``detail``（审计 P0-1）。
    """
    if not secret:
        return result
    out = dict(result)
    out["detail"] = _mask_secret(str(out.get("detail") or ""), secret)
    if len(secret) < 8:
        # 短 Key 对 url/models 做子串替换会把普通字母一起打码
        # （Key="k" 会把 "muse-spark" 洗成 "muse-spar***"，模型列表直接不可用）。
        # 真实 Key 都 >= 8；短 Key 的泄漏面由 detail 兜住即可。
        return out
    out["url"] = _mask_secret(str(out.get("url") or ""), secret)
    out["tried"] = [
        _mask_secret(str(u), secret) for u in (out.get("tried") or [])
    ]
    out["models"] = [
        _mask_secret(str(m), secret) for m in (out.get("models") or [])
    ]
    return out


def _json_body(resp: "httpx.Response") -> Any:
    """尽力解析响应体；HTML / 空 body 一律返回 None（不是 JSON）。"""
    try:
        return resp.json()
    except Exception:  # noqa: BLE001 - 上游 200 也可能是登录页/错误页
        return None


def _completion_body_ok(api_format: str, body: Any) -> tuple[bool, str]:
    """200 只证明 HTTP 成功：网关错误 JSON / 登录页 / 空 body 都不算连通。

    2026-10-31 审计实测：只查「容器非空」时，``choices:[{}]``、``choices:["x"]``、
    ``content:[{}]``、``output:[]`` 都会被判成连通。探测的价值是「这个模型
    真的能回答」，必须校验**内容形状**。注意探测用 max_tokens=1：合法的
    空文本（finish_reason=length）不能算失败。
    """
    if not isinstance(body, dict):
        return False, "响应体不是 JSON（可能是网关错误页或登录页）"
    if body.get("error"):
        return False, "响应体是错误信息"

    if api_format == "anthropic":
        blocks = body.get("content")
        if not isinstance(blocks, list) or not blocks:
            return False, "响应不是对话结果（缺少 content）"
        if body.get("stop_reason") == "error":
            return False, "响应以 error 结束"
        usable = any(
            isinstance(b, dict) and b.get("type") in ("text", "tool_use")
            for b in blocks
        )
        if not usable:
            return False, "响应 content 中没有文本或工具调用块"
        return True, ""

    if api_format == "openai_responses":
        if body.get("status") in ("failed", "cancelled"):
            return False, f"响应状态为 {body.get('status')}"
        output = body.get("output")
        if not isinstance(output, list) or not output:
            return False, "响应不是 Responses 结果（缺少非空 output 数组）"
        if not all(isinstance(item, dict) for item in output):
            return False, "响应 output 数组含非对象元素"
        if any(item.get("type") == "error" for item in output):
            return False, "响应 output 中含错误项"
        return True, ""

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return False, "响应不是对话结果（缺少 choices）"
    first = choices[0]
    if not isinstance(first, dict):
        return False, "响应 choices[0] 不是对象"
    if first.get("error"):
        return False, "响应 choices[0] 是错误信息"
    finish = first.get("finish_reason")
    if finish == "error":
        return False, "响应以 error 结束"
    message = first.get("message")
    if not isinstance(message, dict):
        message = first.get("delta")
    if not isinstance(message, dict):
        return False, "响应 choices[0] 缺少 message/delta"
    has_text = isinstance(message.get("content"), str)
    has_tool = bool(message.get("tool_calls") or message.get("function_call"))
    if not (has_text or has_tool):
        return False, "响应 message 中既没有文本也没有工具调用"
    return True, ""


class AIUpstreamError(AppError):
    """上游 AI 供应商返回非 200。

    与配置错误（BAD_REQUEST）区分开：前端能根据 HTTP 502 + 上游状态码
    判断"不是我填错了参数，而是供应商侧的问题/配置内容无效"。

    retryable 语义：
    - False（上游 4xx，除 429）：确定性错误——Key/模型名/参数无效，
      重试不会有不同结果，生成循环应立即终止并给出修改配置的指引
    - True（上游 5xx / 429 / 网络抖动）：可回喂重试
    """

    def __init__(self, upstream_status: int, message: str):
        self.upstream_status = upstream_status
        self.retryable = upstream_status == 0 or upstream_status >= 500 or upstream_status == 429
        super().__init__(ErrorCode.UPSTREAM, message)


def _upstream_detail(status: int, body: str) -> str:
    """尽量从上游错误体提取可读信息（OpenAI 兼容格式 error.message 优先）。"""
    try:
        obj = json.loads(body)
        # body 可能是 "null"/"[...]"（网关/CDN 错误页），非 dict 直接透传原文
        if not isinstance(obj, dict):
            return body[:300]
        err = obj.get("error")
        msg = (err.get("message") if isinstance(err, dict) else None) or obj.get("message")
        if msg:
            return str(msg)[:300]
    except Exception:  # noqa: BLE001
        pass
    return body[:300]


def _extract_chat_content(data: Any) -> str:
    """从 chat/completions 响应体提取文本内容。

    防御三种供应商畸形响应（2026-08-31 排查 dict NoneType 同类问题）：
    - 响应体是数组/字符串 → TypeError 逃逸成 500
    - choices 为空 → IndexError（原已覆盖）
    - message 为 null / content 为 null（tool_calls 场景）→ None 下游 .strip() 崩
    """
    if not isinstance(data, dict):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应格式异常：响应体不是 JSON 对象",
            key="errors.ai.badResponseNotObject",
        )
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 服务响应格式异常：{e}",
            key="errors.ai.badResponse",
            params={"p1": str(e)},
        )
    if not isinstance(content, str) or not content.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应缺少文本内容（choices[0].message.content 为空或非文本）",
            key="errors.ai.emptyTextChat",
        )
    return content


def _is_truncated(data: Any) -> bool:
    """上游返回 finish_reason=length 说明回复被 max_tokens 截断。

    截断的 JSON 必然解析失败，与其烧完 3 轮回喂重试，不如立即给出
    精确报错（用户看到"无法解析"却不知道是输出太长被掐断——2026-08-31 实测）。
    """
    if not isinstance(data, dict):
        return False
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0].get("finish_reason") == "length"
    return False


# 供应商不认识 response_format 参数时的 400 报错特征（字段名/术语）
_JSON_MODE_UNSUPPORTED_RE = re.compile(
    r"response_format|json_object|json[_ ]mode", re.IGNORECASE
)

# 上游抱怨 max_tokens 太大时的常见字样（Anthropic / OpenAI 兼容都有）。
# 命中就降到 _MAX_TOKENS_FALLBACK 重试一次 —— 否则"用户不填"在低上限型号上必 400。
_MAX_TOKENS_TOO_LARGE_RE = re.compile(
    r"max_tokens|max_output_tokens|maximum.*token|token.*too large|"
    r"less than or equal to|unsupported.*value.*max", re.IGNORECASE
)


def _cur_max_tokens_key(payload: dict[str, Any]) -> str | None:
    """payload 里当前用哪个键表达 token 预算（三种协议键名不同）。"""
    for k in ("max_tokens", "max_output_tokens"):
        if k in payload:
            return k
    return None


async def _call_llm(settings: AISettings, messages: list[dict[str, str]]) -> str:
    # 出站前过 SSRF 检查（异步，不阻塞事件循环；区分 DNS 失败与私网）
    api_format = _normalize_api_format(getattr(settings, "api_format", "openai_chat"))
    # 所填即所得：全协议单 URL（前缀归一 + 固定端点），不做版本盲猜；
    # 空/空白 base 直接空候选（存量脏数据文案“base_url 无效或为空”不变）
    endpoint = _protocol_endpoint(settings.base_url, api_format)
    raw_candidates = [endpoint] if (settings.base_url or "").strip() and endpoint else []
    candidates: list[str] = []
    reason = "base_url 无效或为空"
    for u in raw_candidates:
        ok, reason = await _check_outbound_url(u)
        if ok:
            candidates.append(u)
    if not candidates:
        # 候选为空：可能是全部被拦（reason 有值）或 base_url 无效根本没进循环
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 服务地址不可用：{reason}（base_url={settings.base_url}）",
            key="errors.ai.endpointUnavailableWithBase",
            params={"p1": str(reason), "p2": str(settings.base_url)},
        )
    last_status = 0
    last_text = ""
    tried: list[str] = []
    # max_tokens 降级只做一次（与 response_format 降级同一条规矩：防无限重试）
    _max_tokens_downgraded = False
    # token 预算（2026-10-13 改为"用户不填就不限制"）：
    #   ① benchmark 覆盖（只在跑基准评测时有值，生产路径恒 None）
    #   ② AIConfig.max_tokens —— 用户在 AI 配置页自己设的；**None = 不限制**
    # 不再有"回落 4000"这一级：那个硬编码基准是拿 20 条标准用例调出来的，
    # 遇到真实重负载（尤其思考模型的思考 token 也计入预算）频繁撞墙，而用户
    # 无权调整。2026-10-13 按用户要求改成"不填=不限制、填多少限多少"。
    max_tokens = (globals().get("_benchmark_max_tokens")
                  or getattr(settings, "max_tokens", None))
    temperature = getattr(settings, "temperature", None)
    if temperature is None:
        temperature = 0.2
    if api_format == "anthropic":
        # 无 response_format：JSON 约束走纯提示词（系统提示词本身已强制单 JSON 对象）。
        # Anthropic 只接受 user/assistant 进 messages：system 必须走顶层 system 参数，
        # 否则上游 400（invalid role）。空 system 则不传该键。
        _sys = "\n".join(
            m.get("content", "") for m in messages if m.get("role") == "system"
        )
        payload: dict[str, Any] = {
            "model": settings.model,
            "messages": [
                {"role": m.get("role"), "content": m.get("content", "")}
                for m in messages
                if m.get("role") in ("user", "assistant")
            ],
            "temperature": temperature,
            # ⚠️ Anthropic 的 max_tokens 是**必填**参数，不传直接 400，所以这一档
            #    无法真正"不限制"。None 时给 8192 —— Claude 全系（3.5 Sonnet 的
            #    上限正好是它，3.7/4 更高）都接受的值，不会因为"超过上限"被拒。
            #    想要更大就在 AI 配置里显式填。
            "max_tokens": (max_tokens if max_tokens is not None
                           else _ANTHROPIC_DEFAULT_MAX_TOKENS),
        }
        if _sys.strip():
            payload["system"] = _sys
    elif api_format == "openai_responses":
        # system 消息折入 instructions，其余直传；输出上限走 max_output_tokens
        instructions = "\n".join(
            m.get("content", "") for m in messages if m.get("role") == "system"
        )
        payload = {
            "model": settings.model,
            "instructions": instructions,
            "input": [
                {"role": m.get("role"), "content": m.get("content", "")}
                for m in messages
                if m.get("role") in ("user", "assistant")
            ],
        }
        # max_output_tokens 是**可选**参数：None（用户没填）= 不放这个键，
        # 让模型用它自己的默认输出上限 —— 这才是真正的"不限制"。
        if max_tokens is not None:
            payload["max_output_tokens"] = max_tokens
    else:
        payload = {
            "model": settings.model,
            "messages": messages,
            "temperature": temperature,
            # max_tokens 同样是可选参数：None = 不放，用模型默认输出上限。
            # （历史上这里写死 4000 —— 2000 曾让长模板回复被截断成非法 JSON、
            # 用户实测"无法解析"后提到 4000；现已改为用户可配 + 不填即不限制。）
            # 协议层强制 JSON 输出（OpenAI 兼容供应商广泛支持），从源头禁掉
            # 散文/思考块；不支持的供应商见下方 400 自动降级逻辑
            "response_format": {"type": "json_object"},
        }
        # 可选参数：None（用户没填）= 不放，用模型默认输出上限
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
    benchmark_thinking = globals().get("_benchmark_thinking")
    # 思考注入是 chat/completions 私有参数：仅 OpenAI 对话协议携带，
    # 否则会污染 Anthropic/Responses 请求体导致上游 400
    if benchmark_thinking and api_format == "openai_chat":
        payload["thinking"] = {"type": benchmark_thinking}
    # 生产：配置已探测支持思考开关且用户选了 preferred → 按已验证格式注入。
    # 任何异常 → 无参数降级（探测失败的模型本就走无参数路径）
    preferred = (settings.__dict__.get("thinking_preferred")
                 or getattr(settings, "thinking_preferred", None))
    fmt = getattr(settings, "thinking_format", None)
    # 思考开关仅 OpenAI 对话协议生效（探测矩阵本就是 chat/completions 参数）
    if api_format == "openai_chat" and preferred in ("off", "on") and fmt:
        if fmt == "custom":
            # AI 兜底实测通过的参数对象直接注入
            custom = (settings.__dict__.get("thinking_custom")
                      or getattr(settings, "thinking_custom", {}))
            extra = (custom or {}).get(preferred)
            if extra:
                payload.update(extra)
        else:
            from app.services.thinking_probe import PROBE_MATRIX
            extra = PROBE_MATRIX.get(fmt, {}).get(preferred)
            if extra:
                payload.update(extra)
    headers = _protocol_headers(api_format, settings.api_key)
    proxy_url = getattr(settings, "proxy_url", None)
    async with _client_for(proxy_url, settings.timeout_s) as client:
        for url in candidates:
            tried.append(url)
            t0 = _time.time()
            try:
                resp = await _pinned_post(client, url, json=payload, headers=headers)
            except httpx.HTTPError as e:
                last_status, last_text = 0, f"{type(e).__name__}: {e}"
                logger.warning(
                    "AI 上游请求异常：model=%s url=%s elapsed=%.1fs err=%s",
                    settings.model, redact_url(url), _time.time() - t0,
                    _log_excerpt(last_text),
                )
                continue
            if (
                resp.status_code == 400
                and "response_format" in payload
                and _JSON_MODE_UNSUPPORTED_RE.search(resp.text)
            ):
                # 该供应商不认识 response_format=json_object：降级为纯提示词
                # 约束重试一次（payload 已 pop，同 URL 不会再触发本分支）
                logger.warning(
                    "上游不支持 response_format=json_object，降级重试：url=%s detail=%s",
                    redact_url(url), _log_excerpt(resp.text),
                )
                payload.pop("response_format")
                try:
                    resp = await _pinned_post(client, url, json=payload, headers=headers)
                except httpx.HTTPError as e:
                    last_status, last_text = 0, f"{type(e).__name__}: {e}"
                    continue
            if (
                resp.status_code == 400
                and not _max_tokens_downgraded
                and _MAX_TOKENS_TOO_LARGE_RE.search(resp.text)
                and _cur_max_tokens_key(payload) is not None
            ):
                # 请求的 token 预算超过该型号上限（最典型：Anthropic 不填时发 128000，
                # 而 Claude 3.5 Sonnet 只认 8192）。降到安全值重试一次。
                # ⚠️ 没有这一道，"用户不填"在低上限型号上是**必错**而非"降级可用"。
                _k = _cur_max_tokens_key(payload)
                payload[_k] = _MAX_TOKENS_FALLBACK
                _max_tokens_downgraded = True
                logger.warning(
                    "上游拒绝当前 max_tokens（%s），降级到 %s 重试：url=%s detail=%s",
                    _k, _MAX_TOKENS_FALLBACK, redact_url(url), _log_excerpt(resp.text),
                )
                try:
                    resp = await _pinned_post(client, url, json=payload, headers=headers)
                except httpx.HTTPError as e:
                    last_status, last_text = 0, f"{type(e).__name__}: {e}"
                    continue
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except (ValueError, json.JSONDecodeError) as e:
                    logger.warning(
                        "AI 上游 200 但响应体非 JSON：model=%s url=%s err=%s",
                        settings.model, url, e,
                    )
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        f"AI 服务响应格式异常：{e}",
                        key="errors.ai.badResponse",
                        params={"p1": str(e)},
                    )
                if _is_truncated_for(api_format, data):
                    logger.warning(
                        "AI 回复被 max_tokens 截断（finish_reason=length）：model=%s url=%s",
                        settings.model, url,
                    )
                    # 2026-10-13：去掉"逐级升档试过"的说法 —— 升档已按用户要求移除，
                    # 现在填了多少就是多少，没有隐含的加码。文案说清两件事：
                    # ① 当前预算（没填=不限制，那就是模型自己的上限）；
                    # ② 能动的那两个旋钮（AI 配置里的 token 预算 / 简化需求）。
                    _cur = str(max_tokens) if max_tokens is not None else "不限制（用模型自身上限）"
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "AI 回复因 max_tokens 上限被截断（finish_reason=length），"
                        f"无法构成完整 JSON——当前预算：{_cur}。"
                        "可在 AI 配置里调大该配置的 token 预算，或简化需求/分步生成",
                        key="errors.ai.truncatedByMaxTokens",
                        params={"p1": str(_cur)},
                    )
                _last_usage.set(data.get("usage") or {})
                # 累计口径（审计 I-5）：这里是**唯一**拿到上游用量的地方，
                # 累加必须挂在这，才能覆盖到「解析失败 → 回喂重试」的那些轮次——
                # attempt_logger 只在成功/试运行失败时回调，解析失败那几轮不回调。
                _accumulate_usage(data.get("usage"))
                _last_model.set(str(data.get("model") or settings.model or ""))
                try:
                    content = _extract_content_for(api_format, data)
                except AppError:
                    _last_raw_output.set({"content": "", "reasoning": None})
                    raise
                # 死循环防护（2026-10-13）：模型反复输出同一段内容时，宁可当场报一个
                # 说得清的错，也别把几万 token 的垃圾往解析器里送。
                # ⚠️ 只在"确实生成了很多"时判：短回复不可能是死循环（见 min_len）。
                if _looks_degenerate(content or ""):
                    logger.warning(
                        "AI 输出陷入重复死循环，已中止：model=%s len=%s",
                        settings.model, len(content or ""),
                    )
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "AI 输出陷入重复（同一段内容反复生成），已中止。"
                        "这通常是需求描述有歧义或触发了模型的退化生成 —— "
                        "请把需求写得更具体，或分步生成",
                        key="errors.ai.outputRepetition",
                    )
                reasoning = None
                if api_format == "openai_chat":
                    msg0 = (data.get("choices") or [{}])[0]
                    msg0 = msg0.get("message") if isinstance(msg0, dict) else None
                    if isinstance(msg0, dict):
                        reasoning = msg0.get("reasoning_content")
                _last_raw_output.set({
                    "content": content,
                    "reasoning": reasoning,
                })
                logger.info(
                    "AI 上游调用成功：model=%s url=%s elapsed=%.1fs",
                    settings.model, url, _time.time() - t0,
                )
                return content
            last_status, last_text = resp.status_code, resp.text[:300]
    readable = _upstream_detail(last_status, last_text)
    if last_status == 0:
        # 连接层失败（超时/断连/拒连）：多为链路或供应商侧波动；频繁 ReadTimeout
        # 通常是模型生成慢（思考模型/长输出），调大 AI 配置的超时可解
        readable += (
            "——连接失败（超时、断连或拒连）。若频繁超时，可能是模型生成慢，"
            "可在 AI 配置里调大超时；若经网关/代理中转，请检查网关与代理状态"
        )
    if last_status == 404:
        readable += "——模型或接入点可能不存在：请核对模型名/接入点 ID 是否正确"
    if last_status in (401, 403):
        readable += "——API Key 无效或未授权，请到 AI 配置里核对"
    if last_status == 400 and _looks_like_auth_rejection(readable):
        # 上游把 Key/额度/权限问题包装成 400（如免费额度限制、网关渠道凭证失效）：
        # 与联通测试同口径，直接指向 Key/授权而非模型名（2026-09-13 用户实测
        # OpenCode free tier 400 走生成路径时仍裸抛上游英文）
        readable += (
            "——模型名本身无误，上游提示偏向 Key/授权问题，请检查 API Key 是否有效、"
            "有无欠费或免费额度限制；若经网关中转，也可能是网关侧渠道凭证失效"
        )
    logger.warning(
        "AI 上游调用失败：status=%s model=%s tried=%s detail=%.300s",
        last_status, settings.model, tried, readable,
    )
    raise AIUpstreamError(
        last_status,
        f"上游 AI 服务返回 {last_status}：{readable}（请求地址：{tried[0] if tried else ''}）",
    )


async def _probe_connectivity(
    base_url: str, api_key: str, model: str = "", probe_mode: str = "auto",
    api_format: str = "openai_chat", proxy_url: str | None = None,
) -> dict[str, Any]:
    """分级探测配置可用性，把三类配置错误（地址/Key/模型名）区分开。
    出站地址过 SSRF 私网检查（与 step_runner 同标准）。

    只测用户填写的地址本身，不盲猜其它版本段。探测方式由 probe_mode 开关控制
    （AI 配置页"连通测试"下拉框，默认 auto）：

    - auto  ：GET /models（免费）→ 200 **再补一次** POST chat/completions
              （max_tokens=1，约 1 token）确认这个模型真的能回答；
              部分供应商无 /models 端点 → 直接走对话探测
    - models ：只 GET /models，一分钱 token 不花；非 200 即判失败
    - chat   ：只 POST chat/completions（max_tokens=1，约 1 token），跳过 /models，
              适合明确没有 /models 的供应商

    **auto 为什么不能止步于 /models**：`/models` 200 只证明「地址通、Key 对」，
    不证明「这个模型能用」。2026-10-31 实测：DeepSeek V4.1 Flash 的 `/models`
    恒 200，chat 恒 429 `insufficient_quota`——旧逻辑据此判可用，管理员看到
    绿色，用户每次提问都失败。想零成本只验地址与 Key，选 `models`。

    为何必须拼接后缀：base_url 存的是"前缀"而非完整接口（OpenAI 兼容协议规定
    /models、/chat/completions 两个端点路径），光测裸前缀一定是 404/HTML，
    测不出任何东西；开关只能选"测哪个端点"，不能"不拼"。
    """
    mode = str(probe_mode or "").strip().lower()
    if mode not in ("auto", "models", "chat"):
        # 不能把非法值静默降级成 auto：用户以为选了「零成本」，实际发了
        # 一次 1-token 对话探测（审计 P2-2）。
        return {
            "ok": False, "url": "", "models": [], "tried": [],
            "detail": f"未知的探测方式「{probe_mode}」，可选：auto / models / chat",
        }
    api_format = _normalize_api_format(api_format)
    headers = _protocol_headers(api_format, api_key)
    tried: list[str] = []

    def _summary(r: "httpx.Response") -> str:
        """上游错误摘要：先脱敏再截断（长 Key 被截断后无法再匹配）。"""
        return _summarize_upstream_body(
            r, 300, mask=lambda s: _mask_secret(s, api_key))
    if api_format in ("anthropic", "openai_responses"):
        if mode == "models":
            # 原生协议没有 /models：不能静默改发 POST（那会烧 token，
            # 与「仅模型列表、零成本」的承诺矛盾）。
            return {
                "ok": False, "url": "", "models": [], "tried": [],
                "detail": "该协议没有 /models 端点，「仅模型列表」探测不适用；"
                          "请把探测方式切回「自动」或「仅对话探测」",
            }
        # 原生协议无 /models：单发最小 POST 探测（约 1~2 token）
        endpoint = _protocol_endpoint(base_url, api_format)
        ok, reason = await _check_outbound_url(endpoint)
        if not ok:
            return {
                "ok": False, "url": "", "models": [], "tried": [],
                "detail": f"API 地址不可用：{reason}",
            }
        tried.append(endpoint)
        # 文案里的模型名要与实际请求一致：model 为空时请求用了协议默认值，
        # 旧文案会显示「模型名「」」（审计 P2-4）。
        effective_model = model or (
            "claude-3-5-sonnet-latest" if api_format == "anthropic"
            else "gpt-4o-mini"
        )
        if api_format == "anthropic":
            payload: dict[str, Any] = {
                "model": effective_model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            }
        else:
            payload = {
                "model": effective_model,
                "input": [{"role": "user", "content": "ping"}],
                "max_output_tokens": 1,
            }
        async with _client_for_probe(proxy_url, 20) as client:
            try:
                resp = await _pinned_post(client, endpoint, json=payload, headers=headers)
            except AppError as e:
                # 预检通过后 DNS 变了 / 端口非法等：钉 IP 的二次校验抛
                # AppError（审计 P2-1）。这里要变成测试结果，而不是让
                # 异常走 axios 拦截器绕过测试弹窗。
                return {
                    "ok": False, "url": "", "models": [], "tried": tried,
                    "detail": f"API 地址不可用：{e.message}",
                }
            except httpx.HTTPError as e:
                return {
                    "ok": False, "url": "", "models": [], "tried": tried,
                    "detail": f"网络错误：请求 {endpoint} 失败"
                    f"（{type(e).__name__}: {e}），请检查地址是否可达/代理是否正确",
                }
            if resp.status_code == 200:
                body = _json_body(resp)
                if isinstance(body, dict) and body.get("error"):
                    return {
                        "ok": False, "url": endpoint, "models": [], "tried": tried,
                        "detail": f"返回 200 但上游返回错误：{_summary(resp)}",
                    }
                valid, why = _completion_body_ok(api_format, body)
                if not valid:
                    return {
                        "ok": False, "url": endpoint, "models": [], "tried": tried,
                        "detail": f"返回 200 但{why}，请检查接入地址是否被网关/登录页拦截",
                    }
                return {
                    "ok": True, "url": endpoint, "models": [], "tried": tried,
                    "detail": "连通成功（最小对话探测验证）",
                }
            if resp.status_code in (401, 403):
                return {
                    "ok": False, "url": endpoint, "models": [], "tried": tried,
                    "detail": f"路径可达但鉴权失败（{resp.status_code}）："
                    "请检查 API Key 是否正确/有效",
                }
            if resp.status_code == 429:
                # 与 openai_chat 分支同口径：429 是额度/限流，不是「地址填错了」。
                summary429 = _summary(resp)
                return {
                    "ok": False, "url": endpoint, "models": [], "tried": tried,
                    "detail": (
                        f"上游限流或额度耗尽（429）：{summary429}。"
                        "请检查该模型的额度/频率限制；若上游给了重置时间，等它过去再测。"
                    ),
                }
            if resp.status_code == 400:
                summary400 = _summary(resp)
                if _looks_like_auth_rejection(summary400):
                    return {
                        "ok": False, "url": endpoint, "models": [], "tried": tried,
                        "detail": (
                            f"路径可达但上游拒绝对话（400）：模型名「{effective_model}」本身无误，"
                            f"上游提示偏向 Key/授权问题（{summary400}），请检查 API Key 是否有效、"
                            "有无欠费或免费额度限制；若经网关中转，也可能是网关侧渠道凭证失效。"
                        ),
                    }
                return {
                    "ok": False, "url": endpoint, "models": [], "tried": tried,
                    "detail": (
                        f"路径可达但请求被拒（400）：请检查模型名「{effective_model}」是否正确。"
                        f"上游提示：{summary400}"
                    ),
                }
            summary = _summary(resp)
            return {
                "ok": False, "url": "", "models": [], "tried": tried,
                "detail": f"连通失败：{endpoint} 返回 {resp.status_code}（{summary}）。"
                "请核对 API 地址是否与所选协议匹配（地址栏应为该协议的 Base URL 前缀）",
            }
    prefix = _probe_prefix(base_url)
    models_url, chat_url = prefix + "/models", prefix + "/chat/completions"
    want_models = mode in ("auto", "models")
    want_chat = mode in ("auto", "chat")
    for u in [u for u, w in ((models_url, want_models), (chat_url, want_chat)) if w]:
        ok, reason = await _check_outbound_url(u)
        if not ok:
            return {
                "ok": False, "url": "", "models": [], "tried": [],
                "detail": f"API 地址不可用：{reason}",
            }
    models_note = ""
    models_list: list[str] = []
    #: `/models` 是否真的过了。auto 模式下它**只是前提**，不是结论——
    #: 2026-10-31 实测：DeepSeek V4.1 Flash 的 `/models` 恒 200，chat 恒 429
    #: `insufficient_quota`，旧逻辑据此判「可用」，管理员看到绿色、用户每次提问都失败。
    models_ok = False
    if want_models:
        async with _client_for_probe(proxy_url, 20) as client:
            try:
                resp = await _pinned_get(client, models_url, headers=headers)
            except AppError as e:
                resp = None
                models_note = f"API 地址不可用：{e.message}"
            except httpx.HTTPError as e:
                resp = None
                models_note = (
                    f"网络错误（{type(e).__name__}）：请求 {models_url} 失败，"
                    "请检查地址是否可达/有无拼写错误"
                )
            tried.append(models_url)
            if resp is not None:
                if resp.status_code == 200:
                    data = _json_body(resp)
                    if not isinstance(data, dict):
                        models_note = (
                            f"{models_url} 返回 200 但响应体不是 JSON"
                            "（可能是网关错误页或登录页）"
                        )
                    else:
                        items = data.get("data")
                        if not isinstance(items, list):
                            # 有的网关把列表放在 models 下（audit P1）。
                            alt = data.get("models")
                            if isinstance(alt, list):
                                items = alt
                        if not isinstance(items, list):
                            models_note = (
                                f"{models_url} 返回 200 但不是模型列表"
                                "（缺少 data/models 数组）"
                            )
                        else:
                            # items 可能是字符串/对象（网关错误页伪装 200）：
                            # 逐元素容错，单个畸形元素不清空整个列表。
                            for m in items:
                                if isinstance(m, dict):
                                    name = m.get("id") or m.get("name") or m.get("slug")
                                    if name:
                                        models_list.append(str(name))
                                elif isinstance(m, str) and m.strip():
                                    models_list.append(m.strip())
                            models_list = models_list[:20]
                            if models_list:
                                models_ok = True
                            else:
                                # 空数组 / 全是畸形元素：200 不等于有模型。
                                # 旧逻辑据此判「通过」，管理员看到绿色却选不到模型。
                                models_note = (
                                    f"{models_url} 返回 200 但模型列表为空"
                                    "（或所有元素都缺少 id/name），无法确认上游模型"
                                )
                else:
                    models_note = f"{models_url} 返回 {resp.status_code}：{_summary(resp)}"
        if mode == "models":
            # 仅模型列表模式：不花 token 做 chat 探测，非 200 即判失败
            if models_ok:
                return {
                    "ok": True, "url": models_url, "models": models_list,
                    "tried": tried, "detail": "",
                }
            return {
                "ok": False, "url": "", "models": [], "tried": tried,
                "detail": (
                    f"连通失败（探测方式为「仅模型列表」，未消耗 token）：{models_note}。"
                    "若该供应商本就没有 /models，请把探测方式切回「自动」或「仅对话探测」再测"
                ),
            }
    # auto（/models 不可用，或过了但要验模型能不能回答）或 chat 模式 → chat/completions 探测
    if want_chat:
        effective_model = model or "gpt-4o-mini"
        payload = {
            "model": effective_model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        }
        tried.append(chat_url)
        # /models 已经过了时，先说清哪一步过的，否则管理员会被引去改地址
        # （额度耗尽曾被说成"填成了控制台地址"）。前缀只陈述事实、不下结论：
        # 早先写死「地址与 Key 可达，问题出在该模型上」，可 401/403（Key 不对）、
        # 404（对话端点路径不对）、网络错误（根本不可达）都会撞上这句，
        # 于是同一条消息前半句说"可达"、后半句叫你"检查地址是否可达"。
        passed = "/models 通过，但对话探测失败：" if models_ok else ""
        async with _client_for_probe(proxy_url, 20) as client:
            try:
                resp = await _pinned_post(client, chat_url, json=payload, headers=headers)
            except AppError as e:
                return {
                    "ok": False, "url": "", "models": [], "tried": tried,
                    "detail": passed + f"API 地址不可用：{e.message}",
                }
            except httpx.HTTPError as e:
                return {
                    "ok": False, "url": "", "models": [], "tried": tried,
                    "detail": passed + f"网络错误：请求 {chat_url} 失败（{type(e).__name__}: {e}），请检查地址是否可达/有无拼写错误",
                }
            if resp.status_code == 200:
                body = _json_body(resp)
                if isinstance(body, dict) and body.get("error"):
                    return {
                        "ok": False, "url": chat_url, "models": [], "tried": tried,
                        "detail": passed + f"返回 200 但上游返回错误：{_summary(resp)}",
                    }
                valid, why = _completion_body_ok("openai_chat", body)
                if not valid:
                    return {
                        "ok": False, "url": chat_url, "models": [], "tried": tried,
                        "detail": passed + f"返回 200 但{why}，请检查接入地址是否被网关/登录页拦截",
                    }
                if models_ok:
                    # 不写「模型列表…通过」：列表本身走 models 字段。
                    return {
                        "ok": True, "url": chat_url, "models": models_list,
                        "tried": tried,
                        "detail": "连通成功（地址与 Key 可达，该模型可正常回答）",
                    }
                if mode == "chat":
                    detail_ok = "连通成功（最小对话探测通过）"
                elif models_note:
                    # /models 失败（如 500）不等于「供应商不提供」——别把
                    # 上一步的真实原因说反（审计 P2-4）。
                    detail_ok = f"连通成功（对话探测通过；/models 未通过：{models_note}）"
                else:
                    detail_ok = "连通成功（该供应商不提供 /models，已用最小对话探测验证）"
                return {
                    "ok": True, "url": chat_url, "models": [], "tried": tried,
                    "detail": detail_ok,
                }
            if resp.status_code in (401, 403):
                return {
                    "ok": False, "url": chat_url, "models": [], "tried": tried,
                    "detail": passed + f"路径可达但鉴权失败（{resp.status_code}）：请检查 API Key 是否正确/有效",
                }
            if resp.status_code == 429:
                # 429 与地址无关：旧逻辑落到下面的通用分支，文案指向"控制台地址"。
                summary429 = _summary(resp)
                detail429 = passed + (
                    f"上游限流或额度耗尽（429）：{summary429}。"
                    "请检查该模型的额度/频率限制；若上游给了重置时间，等它过去再测。"
                )
                if models_note:
                    # 通用分支会追加这一行；提前 return 不能把它弄丢
                    # （/models 也失败时，那一步的原因同样要能看见）。
                    detail429 += f"\n/models 探测：{models_note}"
                return {
                    "ok": False, "url": chat_url, "models": [], "tried": tried,
                    "detail": detail429,
                }
            if resp.status_code == 400:
                return {
                    "ok": False, "url": chat_url, "models": [], "tried": tried,
                    "detail": passed + (
                        f"路径可达但请求被拒（400）：请检查模型名「{effective_model}」是否正确。"
                        f"上游提示：{_summary(resp)}"
                    ),
                }
            summary = _summary(resp)
            if resp.status_code == 404:
                hint = (
                    # /models 过了就说明版本段是对的（同一前缀），别再叫用户改它
                    "同一前缀下 /models 已通过，版本段是对的；请确认该供应商的"
                    "对话端点是否就是 /chat/completions（有的网关只代理 /models）"
                    if models_ok else
                    "地址路径不存在：请核对 API 地址的版本段/后缀是否正确"
                    "（应与供应商文档中的 API Base URL 完全一致），注意不要多拼 /chat/completions"
                )
            else:
                hint = (
                    # /models 已通过：再叫用户「核对地址是否填成了控制台」
                    # 就是自相矛盾（审计 P2-4）。
                    "地址与 /models 已通过，问题不在接入地址；请检查上游返回内容"
                    "或网关策略" if models_ok else
                    "请核对 API 地址是否填成了官网/控制台地址，或联系供应商确认接入地址"
                )
            detail = passed + f"连通失败：{chat_url} 返回 {resp.status_code}（{summary}）。{hint}"
            if models_note:
                detail += f"\n/models 探测：{models_note}"
            return {
                "ok": False, "url": "", "models": [], "tried": tried,
                "detail": detail,
            }
    # 不可达防御：mode="models" 已在上方提前返回（非 200 即判失败），
    # 能落到这里则 want_chat 必为 True。保留兜底返回，避免未来重构漏分支时抛 None。
    return {
        "ok": False, "url": "", "models": [], "tried": tried,
        "detail": f"连通失败：{models_note or '未执行任何探测'}",
    }  # pragma: no cover - 防御性兜底，mode="models"已提前返回


async def test_connectivity(
    base_url: str, api_key: str, model: str = "", probe_mode: str = "auto",
    api_format: str = "openai_chat", proxy_url: str | None = None,
) -> dict[str, Any]:
    """连通测试公开入口：任何异常转成 ``ok=False``，所有回显统一脱敏。

    探测函数内部只覆盖了网络/地址类异常；URL 解析、编码、client 构造等
    仍可能抛出别的异常，经路由层变成 500，前端只看到「服务器错误」而拿
    不到任何可行动信息。这里兜底，并在唯一出口对 detail/url/tried/models
    做一次脱敏（审计 P0）。
    """
    try:
        result = await _probe_connectivity(
            base_url, api_key, model, probe_mode, api_format, proxy_url)
    except _asyncio.CancelledError:
        raise
    except AppError as e:
        result = {
            "ok": False, "url": "", "models": [], "tried": [],
            "detail": f"连通测试失败：{e.message}",
        }
    except Exception as e:  # noqa: BLE001 - 探活不能把异常漏成 500
        result = {
            "ok": False, "url": "", "models": [], "tried": [],
            "detail": f"连通测试失败：{type(e).__name__}: {e}",
        }
    return _mask_result(result, api_key)


class GenerationCancelled(Exception):
    """客户端断开/停止导致的生成中止（router 捕获后落"已停止"标记）。"""


async def assist(
    session: AsyncSession,
    project_id: int,
    intent: str,
    mode: str = "json",
    context: dict[str, Any] | None = None,
    current_template: str | None = None,
    sample_vars: dict[str, Any] | None = None,
    max_attempts: int = _MAX_ATTEMPTS,
    history: list[dict[str, str]] | None = None,
    is_disconnected: Any = None,
    prompt_variant: str = "enhanced",
    attempt_logger: Any = None,
    status_key: str | None = None,
    ui_lang: str = "zh",
    faker_locale: str | None = None,
    override: dict | None = None,
    user: Any | None = None,
) -> dict[str, Any]:
    """生成模板 + 本地试运行校验 + 失败回喂修复的完整闭环。

    配置解析：数据银行 AI 配置（项目激活 > 公共激活）> 环境变量。
    override 为源切换锁入的内部临时代理；user 为可选身份上下文
    （托管 Key 活引用行需用户级授权）。

    配置解析：数据银行 AI 配置（项目激活 > 公共激活）> 环境变量。
    history：会话历史（[{role, content}]），支持会话式继续修复。
    返回 {template, explain, syntax_notes, render_ok, sample_output, error, attempts}。
    只有 render_ok=True 才代表模板已经本地真实渲染通过。
    attempts 口径为有效语义轮次：上游网络波动另有总额预算（_MAX_NET_RETRIES），
    不占主轮次（纯网络耗尽时 attempts 可为 0，凭 error 后缀与取消区分）。

    is_disconnected：可选异步回调（每轮循环开始检查客户端是否已断开），
    断开则抛 GenerationCancelled——"停止生成"的后端协作式取消。
    """
    settings = await resolve_ai_settings(session, project_id, override, user)
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 助手未启用：请在「项目设置 → AI 与数据」添加 AI 供应商配置"
            "（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
            key="errors.ai.assistDisabledProject",
        )
    if not intent or not intent.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "intent 不能为空",
            key="errors.ai.intentRequired",
        )
    mode = mode if mode in ("json", "text") else "json"
    max_attempts = max(1, min(max_attempts, 5))

    # 历史/配置的读查询在此已完成：提交以释放连接，避免 LLM 长调用
    # （最长 主轮次 × timeout_s，另有总额网络重试；见 _MAX_NET_RETRIES）期间占死连接池（pool_size=5）
    await session.commit()
    messages: list[dict[str, str]] = [
        {"role": "system", "content": build_system_prompt(intent=intent, ui_lang=ui_lang, mode=mode)}
    ]
    # 会话历史（继续修复场景）：注入到本轮用户输入之前
    for h in history or []:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": str(h["content"])[:8000]})
    messages.append(
        {
            "role": "user",
            "content": build_user_prompt(intent, mode, context, current_template),
        }
    )

    attempts = 0
    # 上游网络波动额外重试计数（总额，不占主轮次 attempts；见 _MAX_NET_RETRIES）
    net_retries = 0
    # 缺 key 示例是否已追加过（只追加一次，避免重复税）
    example_appended = False
    last_error: str | None = None
    prev_err: str | None = None
    last_template: str | None = None
    last_syntax_notes: list[str] = []
    explain = ""
    while attempts < max_attempts:
        if is_disconnected is not None and await is_disconnected():
            raise GenerationCancelled()
        try:
            content = await _call_llm(settings, messages)
        except AIUpstreamError as e:
            if not e.retryable:
                # 上游 4xx（Key/模型名/参数无效）：重试不会有不同结果，
                # 立即终止并指明去改配置——消除"经常报错"的重试轰炸
                raise AppError(
                    ErrorCode.UPSTREAM,
                    e.message + "；该错误重试不会好转，请先在「数据银行 → AI 配置」修正",
                    # 上游错误体是英文原文（`_upstream_detail` 取的 provider 文案），
                    # 英文版只需要换掉我们自己那句尾巴（2026-10-30 审计 P0-2）。
                    message_en=e.message
                    + "; retrying will not help — fix it under Data Bank → AI configuration",
                    key="errors.ai.upstreamNotRetryableBank",
                    params={"p1": str(e.message)},
                )
            # 上游 5xx / 429 / 网络：可重试（不追加重复 user 消息，
            # 避免产生连续同 role 序列；原指令仍在历史中）。
            # 先响应停止再耗预算；不占主轮次、不污染 messages；刷新进度防 stalled 误报。
            if is_disconnected is not None and await is_disconnected():
                raise GenerationCancelled()
            net_retries += 1
            if net_retries > _MAX_NET_RETRIES:
                last_error = e.message + f"（上游网络波动，已额外重试{_MAX_NET_RETRIES}次）"
                logger.warning(
                    "AI 模板上游网络连续失败：project_id=%s net_retries=%s err=%s",
                    project_id, net_retries, _log_excerpt(e.message),
                )
                break
            last_error = e.message
            _set_progress(status_key, "generating", attempts, max_attempts)
            continue
        attempts += 1
        _set_progress(status_key, "generating", attempts, max_attempts)
        try:
            parsed = _extract_template_payload(content, mode=mode)
        except AppError as e:
            # 解析失败回喂（不算致命）：按 kind 精准话术，缺 key 第二轮起附最小示例
            logger.warning(
                "AI 模板回复无法解析（第 %s/%s 轮）：%s",
                attempts, max_attempts, _log_excerpt(content),
            )
            last_error = e.message
            messages.append({"role": "assistant", "content": content})
            show_example = (
                getattr(e, "kind", None) == "missing_key"
                and attempts >= 2 and not example_appended
            )
            # 回喂示例按 mode 切：text 用 HTML 例，json 用既有 JSON 例
            _shape_zh = (_TEMPLATE_SHAPE_EXAMPLE_TEXT_ZH if mode == "text"
                         else _TEMPLATE_SHAPE_EXAMPLE_ZH)
            _shape_en = (_TEMPLATE_SHAPE_EXAMPLE_TEXT_EN if mode == "text"
                         else _TEMPLATE_SHAPE_EXAMPLE_EN)
            messages.append(
                {
                    "role": "user",
                    "content": _parse_refeed_text(
                        e,
                        ui_lang=ui_lang,
                        with_example=show_example,
                        shape_example_zh=_shape_zh,
                        shape_example_en=_shape_en,
                        required_zh='"template"（完整模板字符串）',
                        required_en='"template" (the full template string)',
                        optional_zh='"explain"/"syntax_notes" 尽量补齐',
                        optional_en='include "explain"/"syntax_notes" as well',
                        missing_default="template",
                    ),
                }
            )
            example_appended = example_appended or show_example
            continue
        last_template = parsed["template"]
        explain = parsed["explain"]
        last_syntax_notes = parsed.get("syntax_notes", [])
        _set_progress(status_key, "validating", attempts, max_attempts,
                      note=f"第 {attempts} 轮生成结果（校验中）",
                      note_key="aiAssist.thinkRoundValidating",
                      note_params={"p1": attempts},
                      output=_last_raw_output.get().get("content"),
                      reasoning=_last_raw_output.get().get("reasoning"))
        # 强校验：渲染前 lint 高发语法错误。双点号（request..）为确定性
        # 错误（模板语法中永远非法、27+ 轮实测唯一合理解释是漏写 json），
        # 自动修正后继续渲染——用户批准的 A 方案（2026-09-01）
        # ⚠️ **走子进程**（第 15 轮）：`lint_template` 内部 `find_syntax_error` →
        #    `compile_expression`，而 **Jinja 在编译期做常量折叠、真的会执行表达式**
        #    （实测 `'a' * (10**8 if true else 1)` 峰值 457 MB，闸只拦住字面量那一族，
        #    `if`/过滤器/下标 包装的仍然放行）。它是 `assist()` 的**第一个**检查点 ——
        #    卡住就等于整个 AI 链卡住。
        #    `to_thread` 只能保住事件循环、**杀不掉**卡住的线程；`lint_isolated`
        #    在子进程里跑，有硬超时可以 kill。
        # ⚠️ **必须兜住**（第 15 轮自查）：`run_render(lint_isolated, ...)` 在子进程
        #    启动失败 / 崩溃时抛 `TemplateRenderError` —— 它**不是 `AppError`**，
        #    而这里不在任何 try 块内（上面的 try 只覆盖 `resolve_ai_settings`），
        #    异常会直接逃出 `assist()` → 端点 500。
        #    用户看到的是「服务器内部错误」而不是「AI 生成失败」，且**重试不会好转**
        #    （配置缺失 / 资源不足是环境问题）。
        #    ⚠️ 不能"退回进程内 lint"来降级：`lint_template` 会 `compile_expression`，
        #    Jinja 编译期常量折叠**真的会执行表达式**（`'a' * (10**8)` 457MB）——
        #    退回进程内等于把 DoS 面重新打开。正确做法是 fail-closed + 明确文案。
        try:
            lint_err = await run_render(
                lint_isolated, last_template or "", mode,
                template_size=len(last_template or ""),
            )
            if lint_err and "lint_request_double_dot" in lint_err:
                last_template = normalize_template(last_template)
                lint_err = await run_render(
                    lint_isolated, last_template, mode,
                    template_size=len(last_template or ""),
                )  # 复检
        except TemplateRenderError as e:
            _origin = getattr(e, "origin", None)
            logger.error(
                "AI 模板校验子进程不可用：project_id=%s origin=%s code=%s err=%.300s",
                project_id, _origin, e.code, e,
            )
            last_error = (
                f"[{e.code}] 渲染/校验子进程不可用：{e}。"
                "这是**部署/启动环境**问题（**不是模板问题**），重试不会好转；"
                "请检查服务端配置（是否从 backend/ 目录启动、配置是否已 export）"
                "或联系管理员。"
            )
            # 环境问题**不消耗剩余轮次**：再试一次也起不来，白烧 LLM 调用
            break
        if lint_err:
            ok, sample_output, err = False, None, lint_err
        else:
            # ⚠️ **必须 `to_thread`**（第 15 轮自查）：`validate_template` 现在在**子进程**
            #    里渲染（有 10 s 硬超时可 kill），但它是**同步阻塞**的 —— 直接在 async
            #    上下文里调会把事件循环占住最多 10 s，等于只把"无限冻结"换成"10 s 冻结"。
            #    卸载到线程池后，事件循环在渲染期间照常服务其它请求。
            ok, sample_output, err = await _asyncio.to_thread(
                validate_template,
                last_template, mode, context, sample_vars,
                faker_locale=faker_locale,
            )
        if ok:
            if attempt_logger is not None:
                attempt_logger(attempts, None, _last_usage.get().copy(), dict(_last_raw_output.get()))
            thinking_nodes = pop_thinking_nodes(status_key)
            return {
                "thinking_nodes": thinking_nodes,
                "template": last_template,
                "explain": explain,
                "syntax_notes": parsed.get("syntax_notes", []),
                "render_ok": True,
                "sample_output": sample_output,
                "error": None,
                "attempts": attempts,
            }
        logger.warning(
            "AI 模板试运行失败（第 %s/%s 轮）：mode=%s err=%.500s",
            attempts, max_attempts, mode, err,
        )
        if attempt_logger is not None:
            attempt_logger(attempts, err, _last_usage.get().copy(), dict(_last_raw_output.get()))
        last_error = err
        # 回喂：真实渲染错误交模型修复。enhanced 变体两层策略（2026-08-31
        # 基准分析产出）：①错误签名→知识条目强制映射（关键词检索对错误
        # 文本全盲）；②同错升级——连续同错时注入含可运行示例的基础条目
        hint_block = ""
        _set_progress(status_key, "repairing", attempts, max_attempts,
                      note=f"第 {attempts} 轮校验失败：{err}",
                      note_key="aiAssist.thinkRoundFailed",
                      # p2 是引擎的渲染错误原文（中文诊断），与 note 的其余部分不同源
                      note_params={"p1": attempts, "p2": err},
                      output=_last_raw_output.get().get("content"),
                      reasoning=_last_raw_output.get().get("reasoning"))
        if prompt_variant == "enhanced":
            same_as_prev = err == prev_err
            hint = knowledge_for_error(err)
            if hint is None:
                hint = select_knowledge(f"{err} {last_template or ''}", max_items=1)
            if same_as_prev and attempts >= 2 and not hint:
                hint = knowledge_for_error("template_syntax_error placeholder")
            if hint:
                hint_block = f"\n相关语法细则（务必遵守）：\n{hint}\n"
        messages.append({"role": "assistant", "content": content})
        # 修复提示必须**按 mode 给**：`$if`/`$switch`/`$repeat` 是 JSON 结构指令，
        # text 模式里不适用——把 JSON 话术喂给 text 模板会误导模型去包引号
        # （2026-10-15 审计：text 模式 100% 失败，部分原因就是回喂话术是错的）。
        _fix_zh = (
            "请根据系统提示里的平台语法修正（text 模板直接写 ${表达式}，"
            "不要给表达式加引号，也没有 $if/$switch/$repeat 这些结构指令），"
            if mode == "text" else
            "请根据系统提示里的平台语法修正（注意 $if 不包 ${}、"
            "$switch 用数组分支、$repeat 放数组首元素），"
        )
        messages.append(
            {
                "role": "user",
                "content": (
                    f"上面的模板在平台本地试运行报错：{err}\n"
                    + hint_block
                    + _fix_zh
                    + '重新只输出 {"template": ..., "explain": ...}。'
                ),
            }
        )
        prev_err = err
    thinking_nodes = pop_thinking_nodes(status_key)
    logger.warning(
        "AI 模板生成最终失败：attempts=%s net_retries=%s mode=%s project_id=%s err=%.500s",
        attempts, net_retries, mode, project_id, last_error,
    )
    return {
        "thinking_nodes": thinking_nodes,
        "template": last_template,
        "explain": explain,
        "syntax_notes": last_syntax_notes,
        "render_ok": False,
        "sample_output": None,
        "error": last_error,
        "attempts": attempts,
    }
