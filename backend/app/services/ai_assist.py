"""AI 模板助手（2026-08-29 数据银行迭代重点功能）。

产品定位：帮用户生成「业务逻辑匹配的 body 返回体」以及「正确的模板写法」。
用户的真实痛点是记不住 $switch/$repeat 的准确语法——所以本模块的核心设计：

1. 系统提示词由**平台真实能力**动态生成（指令语法 + 函数库元数据来自
   manual.py），保证 AI 教的写法与引擎一致，而不是 AI 记忆里的通用语法。
2. **AI 输出必须本地试运行**：每轮生成后立刻用请求示例上下文真实渲染，
   失败则把错误信息回喂给模型修复，循环最多 max_attempts 轮。
   只有渲染通过的模板才算交付（render_ok=true）。

协议：OpenAI 兼容 /chat/completions（DeepSeek / 通义 / GLM / Kimi / OpenAI
等通用），由 MOCKAPI_AI_* 环境变量配置，未配置时功能关闭。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import AppError, ErrorCode
from app.models.ai_config import AIConfig
from app.services.secret_box import decrypt_secret
import asyncio as _asyncio
import socket as _socket
import time as _time

from app.template.functions.http_fns import _PRIVATE_NETS
from app.template.context import build_default_context
from app.template.engine import render_text
from app.template.errors import TemplateRenderError
from app.template.json_ast import render_json
from app.services.ai_knowledge import (
    function_names_line,
    knowledge_for_error,
    select_functions,
    select_knowledge,
)

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 3
_MAX_TEMPLATE_CHARS = 20_000

# 最近一次上游调用的 usage（评测执行器采集用；生产路径仅赋值无消费）
_last_usage: dict = {}
# 最近一次上游调用的完整原始输出（content 全文 + 思考 reasoning）——
# 进度节点"思考过程"展示用
_last_raw_output: dict = {}

# 生成进度注册表（进程内；key = "project_id:conversation_id"）。
# 前端轮询 /ai/progress 渲染阶段进度条与卡顿判断（2026-08-31 用户需求）。
_generation_status: dict[str, dict] = {}


def _set_progress(key: str | None, stage: str, round_no: int | None = None,
                  max_rounds: int | None = None, note: str | None = None,
                  output: str | None = None, reasoning: str | None = None) -> None:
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
    meta = row.thinking_meta or {}
    if meta.get("supported") is not None or ai_config_id in _probing_ids:
        return  # 已探测 / 探测中
    _probing_ids.add(ai_config_id)
    try:
        from app.services.thinking_probe import probe_thinking

        result = await probe_thinking(settings.base_url, settings.api_key, settings.model)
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


async def _check_outbound_url(url: str) -> tuple[bool, str]:
    """AI 出站地址检查（async，不阻塞事件循环）。

    返回 (ok, reason)。与 step_runner 的 _safe_url 同标准，但：
    - DNS 解析跑线程池（同步 gethostbyname 曾阻塞事件循环 5s，评审第四轮 P1）
    - DNS 失败与私网分别报错（域名拼错 ≠ SSRF 攻击，文案不再误导）
    - MOCKAPI_AI_ALLOW_PRIVATE_URLS=1 时放开私网限制（自托管 LLM 场景，
      该开关仅管理员可配）
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "仅支持 http/https"
    host = parsed.hostname or ""
    if not host:
        return False, "URL 缺少主机名"
    s = get_settings()
    if s.ai_allow_private_urls:
        return True, ""
    try:
        ip_str = await _asyncio.to_thread(_socket.gethostbyname, host)
    except OSError:
        return False, f"域名无法解析：{host}（请检查拼写；这不是私网拦截）"
    import ipaddress as _ipaddress

    ip = _ipaddress.ip_address(ip_str)
    for net in _PRIVATE_NETS:
        if ip in net:
            return (
                False,
                f"{host} 解析到私网/环回地址（SSRF 防护）。自托管 LLM 请由"
                "管理员配置 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1",
            )
    return True, ""


class AISettings:
    """解析后的生效 AI 配置（数据银行 AI 配置 > 环境变量）。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: int, source: str,
                 ai_config_id: int | None = None,
                 thinking_preferred: str | None = None,
                 thinking_format: str | None = None,
                 thinking_custom: dict | None = None):
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.source = source  # "project_config" | "public_config" | "env"
        self.ai_config_id = ai_config_id
        self.thinking_preferred = thinking_preferred  # off/on（supported 时有值）
        self.thinking_format = thinking_format  # zhipu/qwen/orouter/custom
        self.thinking_custom = thinking_custom  # custom 格式的参数对象 {"off":…,"on":…}


async def resolve_ai_settings(
    session: AsyncSession, project_id: int | None = None
) -> AISettings | None:
    """解析当前生效的 AI 配置。

    优先级：项目激活配置（scope=project & project_id 匹配 & is_active）
    > 公共激活配置（scope=public & is_active）> 环境变量（MOCKAPI_AI_*）。
    无任何配置返回 None。
    """
    if project_id is not None:
        row = (
            await session.execute(
                select(AIConfig)
                .where(
                    AIConfig.scope == "project",
                    AIConfig.project_id == project_id,
                    AIConfig.is_active.is_(True),
                )
                .order_by(AIConfig.id)
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            try:
                key = decrypt_secret(row.api_key_enc)
            except ValueError:
                logger.warning(
                    "AI 配置「%s」(id=%s, scope=project) 解密失败：加密密钥已变更？",
                    row.name, row.id,
                )
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"AI 配置「{row.name}」密文无效（加密密钥已变更？），请重新保存 API Key",
                )
            tm = row.thinking_meta or {}
            return AISettings(
                base_url=row.base_url,
                api_key=key,
                model=row.model,
                timeout_s=row.timeout_s,
                source="project_config",
                ai_config_id=row.id,
                thinking_preferred=tm.get("preferred") if tm.get("supported") else None,
                thinking_format=tm.get("format"),
                thinking_custom=tm.get("custom"),
            )
    public = (
        await session.execute(
            select(AIConfig)
            .where(AIConfig.scope == "public", AIConfig.is_active.is_(True))
            .order_by(AIConfig.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if public is not None:
        try:
            key = decrypt_secret(public.api_key_enc)
        except ValueError:
            logger.warning(
                "AI 配置「%s」(id=%s, scope=public) 解密失败：加密密钥已变更？",
                public.name, public.id,
            )
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"AI 配置「{public.name}」密文无效（加密密钥已变更？），请重新保存 API Key",
            )
        tm = public.thinking_meta or {}
        return AISettings(
            base_url=public.base_url,
            api_key=key,
            model=public.model,
            timeout_s=public.timeout_s,
            source="public_config",
            ai_config_id=public.id,
            thinking_preferred=tm.get("preferred") if tm.get("supported") else None,
            thinking_format=tm.get("format"),
            thinking_custom=tm.get("custom"),
        )
    s = get_settings()
    if s.ai_base_url and s.ai_api_key and s.ai_model:
        return AISettings(
            base_url=s.ai_base_url,
            api_key=s.ai_api_key,
            model=s.ai_model,
            timeout_s=s.ai_timeout_s,
            source="env",
        )
    return None


def ai_enabled() -> bool:
    """环境变量兜底配置是否可用（数据库配置的可用性以 resolve 结果为准）。"""
    s = get_settings()
    return bool(s.ai_base_url and s.ai_api_key and s.ai_model)


def build_system_prompt(intent: str = "", knowledge_text: str = "",
                        ui_lang: str = "zh") -> str:
    """系统提示词（2026-08-31 知识检索版）。

    结构：回复协议（不变）→ 语法速查（细则下沉到知识条目）→
    紧凑函数目录（纯签名一行）→ 按需求检索的知识条目/函数详情。
    相比全量注入：prompt 更小、注意力集中在当前需求相关的细则上。
    """
    scan = intent + " " + knowledge_text
    knowledge = select_knowledge(scan)
    fn_details = select_functions(scan)
    parts = [
        f"""你是 Mock API 平台的响应模板专家。用户会用自然语言描述想要的 Mock 响应，你生成平台的模板。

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
2. 上下文：request.method/path/headers['X-Xxx']/query.foo/body/json(别名 body_json)/form.foo、path_params.id、client_ip
3. JSON 指令：$set 必须是对象第一个 key；$if 的值是表达式本身**不要包 ${{}}**；$switch：值必须是**数组**（分支 {{"$if":..,"$then":..}}，末尾可加 {{"$else":..}}）；$repeat 只在**数组首元素** ["${{repeat(...)}}", 元素...]（循环变量 index/index1/total/first/last，上限 10000）；$raw 原样输出
4. 转义：字面量 "${{" 写作 "$${{"
5. 变量：${{vars.project.xxx}} 数据银行手动变量；${{vars.bank.xxx}} 前置步骤捕获变量；字段缺失建议 default(表达式, 兜底值)
6. 可用函数（签名一览，用法见下方命中的函数详情）：
{function_names_line()}

## 可运行示例（与引擎行为完全一致，务必对齐此写法）
需求：注册响应，返回 username 并拼接欢迎语（欢迎语含字面文本与变量）
输出：
{{"username": "${{request.json.username}}", "welcome": "welcome, ${{request.json.username}}! mail to ${{request.json.email}}"}}
需求：按请求体数量生成订单列表（每条含序号与金额）
输出：
{{"orders": [${{repeat(default(request.json.count, 3))}}, {{"seq": "${{index1}}", "amount": "${{random_int(10, 999)}}"}}]}}
**绝对禁止**（任一写法都会渲染失败）：`request..xxx`（双点号漏容器名）、`request.'xxx'`（点号后跟引号）、把字面文本写进 ${{}} 内部
"""
    ]
    if fn_details:
        parts.append("## 你提到的函数（用法详情）\n" + fn_details + "\n")
    if knowledge:
        parts.append(knowledge + "\n")
    parts.append(
        "## 补充说明\n"
        "template 的值是完整模板字符串（JSON 模板要序列化成字符串放进 JSON）。\n"
        "若需求依赖请求体字段，优先用 request.json.xxx 引用。\n"
    )
    return "".join(parts)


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
    """把模型回复解析成 JSON 对象；失败抛带回复预览的 AppError（可回喂）。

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
            logger.warning("AI 回复被思考过程占满（<think> 未闭合）：%.200s", body)
            raise AppError(
                ErrorCode.BAD_REQUEST,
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
                "AI 回复不是 JSON 对象（type=%s）：%.200s", type(obj).__name__, body
            )
            raise AppError(ErrorCode.BAD_REQUEST, "AI 返回内容不是 JSON 对象")
        return obj
    preview = re.sub(r"\s+", " ", body)[:120]
    logger.warning("AI 回复无法解析为 JSON 对象：%.200s", body)
    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"AI 返回内容无法解析为 JSON（回复预览：{preview}）",
    )


def _extract_template_payload(text: str) -> dict[str, str]:
    """从模型回复里提取 {"template", "explain", "syntax_notes"}。"""
    obj = _parse_reply_object(text)
    template = obj.get("template")
    if not template or not isinstance(template, str):
        logger.warning("AI 模板回复缺少 template 字段：%.200s", text)
        raise AppError(ErrorCode.BAD_REQUEST, "AI 返回缺少 template 字段")
    notes = obj.get("syntax_notes")
    return {
        "template": template[:_MAX_TEMPLATE_CHARS],
        "explain": str(obj.get("explain") or ""),
        "syntax_notes": [
            str(n) for n in notes if isinstance(n, (str, int, float))
        ][:8] if isinstance(notes, list) else [],
    }


def _build_validation_context(
    context: dict[str, Any] | None, sample_vars: dict[str, Any] | None
) -> dict[str, Any]:
    context = context or {}
    body = context.get("body")
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False)
    return build_default_context(
        method=context.get("method") or "GET",
        path=context.get("path") or "/",
        headers=context.get("headers") or {},
        query=context.get("query") or {},
        body=body,
        path_params=context.get("path_params") or {},
        client_ip="127.0.0.1",
        vars=sample_vars or {},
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
"""


def _extract_sql_payload(text: str) -> dict[str, Any]:
    obj = _parse_reply_object(text)
    sql = obj.get("sql")
    if not sql or not isinstance(sql, str):
        logger.warning("AI SQL 回复缺少 sql 字段：%.200s", text)
        raise AppError(ErrorCode.BAD_REQUEST, "AI 返回缺少 sql 字段")
    capture = obj.get("capture_suggestions") or []
    return {
        "sql": sql.strip()[:8000],
        "explain": str(obj.get("explain") or ""),
        "capture_suggestions": capture if isinstance(capture, list) else [],
    }


async def _fetch_schema_digest(session: AsyncSession, datasource: Any) -> str:
    """从数据源拉取表结构摘要（information_schema，限 500 行），供 AI 上下文。"""
    from app.services.step_runner import run_db_query

    schema_sql = (
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE FROM "
        "information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION LIMIT 500"
    )
    result = await run_db_query(datasource, schema_sql, timeout_ms=5000, max_rows=500)
    rows = result.get("rows", [])
    if not rows:
        return "（未读取到表结构——数据库可能为空）"
    lines: list[str] = []
    cur_table = ""
    cols: list[str] = []
    for r in rows:
        if r["TABLE_NAME"] != cur_table:
            if cur_table:
                lines.append(f"- {cur_table}({', '.join(cols)})")
            cur_table = str(r["TABLE_NAME"])
            cols = []
        cols.append(f"{r['COLUMN_NAME']} {r['COLUMN_TYPE']}")
    if cur_table:
        lines.append(f"- {cur_table}({', '.join(cols)})")
    return "\n".join(lines)[:_MAX_SCHEMA_CHARS]


async def generate_sql(
    session: AsyncSession,
    datasource: Any,
    intent: str,
    max_attempts: int = _MAX_ATTEMPTS,
    history: list[dict[str, str]] | None = None,
    is_disconnected: Any = None,
    prompt_variant: str = "current",
    attempt_logger: Any = None,
) -> dict[str, Any]:
    """AI 生成只读 SQL 并在选定数据源上真实试运行校验（失败回喂修复）。"""
    from app.services.step_runner import run_db_query, validate_readonly_sql

    settings = await resolve_ai_settings(session, datasource.project_id)
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 助手未启用：请在「数据银行 → AI 配置」添加并激活 AI 供应商配置"
            "（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
        )
    if not intent or not intent.strip():
        raise AppError(ErrorCode.BAD_REQUEST, "intent 不能为空")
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
            ),
        }
    )

    attempts = 0
    last_error: str | None = None
    last_sql = ""
    explain = ""
    suggestions: list = []
    while attempts < max_attempts:
        attempts += 1
        if is_disconnected is not None and await is_disconnected():
            raise GenerationCancelled()
        try:
            content = await _call_llm(settings, messages)
        except AIUpstreamError as e:
            if not e.retryable:
                raise AppError(
                    ErrorCode.UPSTREAM,
                    e.message + "；该错误重试不会好转，请先在「数据银行 → AI 配置」修正",
                )
            last_error = e.message
            continue
        try:
            parsed = _extract_sql_payload(content)
        except AppError as e:
            logger.warning(
                "AI SQL 回复无法解析（第 %s/%s 轮）：%.200s",
                attempts, max_attempts, content,
            )
            last_error = e.message
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {"role": "user", "content": f"你的回复无法解析：{e.message}。请严格只输出一个 JSON 对象。"}
            )
            continue
        last_sql = parsed["sql"]
        explain = parsed["explain"]
        suggestions = parsed["capture_suggestions"]
        try:
            # 只读闸门 + 在选定数据源上真实执行（行数上限兜底）
            validate_readonly_sql(last_sql)
            result = await run_db_query(datasource, last_sql, timeout_ms=8000, max_rows=20)
            return {
                "sql": last_sql,
                "explain": explain,
                "capture_suggestions": suggestions,
                "run_ok": True,
                "sample_rows": result.get("rows", []),
                "row_count": result.get("row_count", 0),
                "error": None,
                "attempts": attempts,
            }
        except AppError as e:
            logger.warning(
                "AI SQL 试运行失败（第 %s/%s 轮）：sql=%.200s err=%s",
                attempts, max_attempts, last_sql, e.message,
            )
            last_error = e.message
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "AI SQL 试运行异常（第 %s/%s 轮）：sql=%.200s err=%s",
                attempts, max_attempts, last_sql, e,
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
        "AI SQL 生成最终失败：attempts=%s datasource_id=%s err=%.500s",
        attempts, getattr(datasource, "id", None), last_error,
    )
    return {
        "sql": last_sql,
        "explain": explain,
        "capture_suggestions": suggestions,
        "run_ok": False,
        "sample_rows": [],
        "row_count": 0,
        "error": last_error,
        "attempts": attempts,
    }


def lint_template(template: str) -> str | None:
    """渲染前强校验：规则扫描历史高发语法错误，命中返回精准错误消息。

    比 jinja2 的 "expected name or number" 更有指向性——直接指出模板中的
    坏片段与修正版字符串（2026-08-31 基准实测：simple-02 三轮一字不差
    重复 request.. 双点号，泛化错误消息无法让模型自纠）。
    """
    bad_double = re.findall(r"\brequest\.\.[A-Za-z_][A-Za-z0-9_]*", template)
    if bad_double:
        frag = bad_double[0]
        fixed = frag.replace("request..", "request.json.")
        return (
            f"[lint_request_double_dot] 模板中的表达式 `{frag}` 非法：request 后"
            f"漏写一级容器名（json/headers/query/form）。正确写法：`{fixed}`。"
            "请全文搜索 request.. 并全部按此修正"
        )
    bad_quote = re.findall(r"\brequest\.[\"'][A-Za-z_][A-Za-z0-9_]*", template)
    if bad_quote:
        frag = bad_quote[0]
        key = re.search("[\"']([A-Za-z_][A-Za-z0-9_]*)", frag).group(1)
        return (
            f"[lint_request_quote] 模板中的表达式 `{frag}` 非法：点号后不能跟引号。"
            f"正确写法：`request.json['{key}']` 或 `request.json.{key}`"
        )
    # 函数名白名单：${ident(...)} 的 ident 必须是注册函数（DS 实测会幻觉出
    # faker_fns._FakerNamespace 这类内部对象路径，3 轮回喂无法自纠——
    # 基准 adversarial-05）。只拦"调用"顶层标识符，faker.* / request.* 等
    # 属性访问不误伤。
    from app.template.manual import list_functions as _lf

    known = {fn["name"] for fn in _lf()}
    # 合法顶层：注册函数 + 已知命名空间（faker.phone() 的顶层是 faker）
    # JSON 指令名（repeat/if/switch 等不作为 ${} 函数，但放行避免误拦——
    # 模型在回喂下已改用正确数组首元素形态）
    allowed = known | {"request", "path", "path_params", "vars", "faker",
                       "repeat", "if", "then", "else", "switch", "set", "raw"}
    bad_fn = [
        m.group(1)
        for m in re.finditer(r"\$\{\s*([A-Za-z_]\w*)\s*\(", template)
        if m.group(1) not in allowed
    ]
    if bad_fn:
        names = ", ".join(sorted(set(bad_fn))[:3])
        allowed = ", ".join(sorted(known))
        return (
            f"[lint_unknown_function] 模板调用了非内置函数：`{names}`。"
            f"只能使用下列内置函数：{allowed}。不要使用函数的内部实现路径"
        )
    return None


def validate_template(
    template: str, mode: str, context: dict[str, Any] | None,
    sample_vars: dict[str, Any] | None = None,
) -> tuple[bool, str | None, str | None]:
    """本地试运行：真实渲染模板，返回 (render_ok, sample_output, error_message)。"""
    ctx = _build_validation_context(context, sample_vars)
    try:
        if mode == "json":
            try:
                out = render_json(template, ctx)
            except TemplateRenderError as e:
                if e.code == "json_parse_error":
                    # 不是合法 JSON → 也许用户要的是文本；按 json 模式直接判失败
                    return False, None, f"模板不是合法 JSON：{e}"
                raise
        else:
            out = render_text(template, ctx)
        return True, out, None
    except TemplateRenderError as e:
        return False, None, f"[{e.code}] {e}"
    except Exception as e:  # noqa: BLE001 —— 校验器把一切异常转为可回喂的错误信息
        return False, None, f"{type(e).__name__}: {e}"


def _chat_url_candidates(base_url: str) -> list[str]:
    """根据 base_url 生成 chat/completions 的候选 URL（按尝试顺序）。

    兼容三种填写习惯（参考 CC-switch 常见供应商）：
    - 已含 /chat/completions → 直接用
    - 已含版本段（/v1 /v3 /v4 /api/paas/v4 ...）→ 拼 /chat/completions
    - 只有 origin 或无版本段 → 依次尝试 /v1、/v3、/v4 版本段
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return []
    if base.endswith("/chat/completions"):
        return [base]
    candidates = [base + "/chat/completions"]
    has_version = re.search(r"/(v\d+|v\d+beta|paas/v\d+)(/|$)", base)
    if not has_version:
        for v in ("/v1", "/v3", "/v4"):
            candidates.append(base + v + "/chat/completions")
    seen: set[str] = set()
    return [u for u in candidates if not (u in seen or seen.add(u))]


def _models_url_candidates(base_url: str) -> list[str]:
    """连通性测试用的 /models 候选（同 _chat_url_candidates 规则）。"""
    return [u.replace("/chat/completions", "/models") for u in _chat_url_candidates(base_url)]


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
        raise AppError(ErrorCode.BAD_REQUEST, "AI 服务响应格式异常：响应体不是 JSON 对象")
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise AppError(ErrorCode.BAD_REQUEST, f"AI 服务响应格式异常：{e}")
    if not isinstance(content, str) or not content.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 服务响应缺少文本内容（choices[0].message.content 为空或非文本）",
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


async def _call_llm(settings: AISettings, messages: list[dict[str, str]]) -> str:
    # 出站前过 SSRF 检查（异步，不阻塞事件循环；区分 DNS 失败与私网）
    candidates: list[str] = []
    reason = "base_url 无效或为空"
    for u in _chat_url_candidates(settings.base_url):
        ok, reason = await _check_outbound_url(u)
        if ok:
            candidates.append(u)
    if not candidates:
        # 候选为空：可能是全部被拦（reason 有值）或 base_url 无效根本没进循环
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 服务地址不可用：{reason}（base_url={settings.base_url}）",
        )
    last_status = 0
    last_text = ""
    tried: list[str] = []
    # 基准评测可覆盖 max_tokens/thinking（benchmark/runner.py 设置；
    # 生产路径无覆盖 → 默认 4000、不带 thinking 参数，行为不变）
    # 基准评测落地（docs/superpowers/reports/2026-08-31-ai-benchmark-report.md）：
    # 常规 4000（token 基线）；截断时动态升 8000 重试（见下方 finish_reason
    # 分支）——粗筛数据显示截断仅发生在少数大输出用例，动态升档比恒 8000
    # 省 token 约 35% 且通过率一致
    max_tokens = globals().get("_benchmark_max_tokens") or 4000
    payload = {
        "model": settings.model,
        "messages": messages,
        "temperature": 0.2,
        # 2000 曾让长模板回复被截断成非法 JSON（用户实测"无法解析"），
        # 提到 4000；模板本体上限 _MAX_TEMPLATE_CHARS=20000 字符仍由本地校验兜底
        "max_tokens": max_tokens,
        # 协议层强制 JSON 输出（OpenAI 兼容供应商广泛支持），从源头禁掉
        # 散文/思考块；不支持的供应商见下方 400 自动降级逻辑
        "response_format": {"type": "json_object"},
    }
    benchmark_thinking = globals().get("_benchmark_thinking")
    if benchmark_thinking:
        payload["thinking"] = {"type": benchmark_thinking}
    # 生产：配置已探测支持思考开关且用户选了 preferred → 按已验证格式注入。
    # 任何异常 → 无参数降级（探测失败的模型本就走无参数路径）
    preferred = (settings.__dict__.get("thinking_preferred")
                 or getattr(settings, "thinking_preferred", None))
    fmt = getattr(settings, "thinking_format", None)
    if preferred in ("off", "on") and fmt:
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
    headers = {"Authorization": f"Bearer {settings.api_key}"}
    async with httpx.AsyncClient(timeout=settings.timeout_s) as client:
        for url in candidates:
            tried.append(url)
            try:
                resp = await client.post(url, json=payload, headers=headers)
            except httpx.HTTPError as e:
                last_status, last_text = 0, f"{type(e).__name__}: {e}"
                continue
            if (
                resp.status_code == 400
                and "response_format" in payload
                and _JSON_MODE_UNSUPPORTED_RE.search(resp.text)
            ):
                # 该供应商不认识 response_format=json_object：降级为纯提示词
                # 约束重试一次（payload 已 pop，同 URL 不会再触发本分支）
                logger.warning(
                    "上游不支持 response_format=json_object，降级重试：url=%s detail=%.200s",
                    url, resp.text,
                )
                payload.pop("response_format")
                try:
                    resp = await client.post(url, json=payload, headers=headers)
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
                    raise AppError(ErrorCode.BAD_REQUEST, f"AI 服务响应格式异常：{e}")
                if _is_truncated(data) and "thinking" not in payload.get("_retried", ""):
                    # 动态升档：常规 4000 截断 → 8000 重试一次（思考模型思考
                    # token 计入预算且不可控，复杂需求需要更大额度）。
                    # _retried 标记防止无限重试；重试仍截断则走原报错
                    payload["max_tokens"] = 8000
                    payload["_retried"] = "8000"
                    logger.info(
                        "AI 回复截断，动态升档 max_tokens→8000 重试：model=%s",
                        settings.model,
                    )
                    resp = await client.post(url, json=payload, headers=headers)
                    if resp.status_code != 200:
                        logger.warning(
                            "AI 升档重试仍失败：status=%s detail=%.200s",
                            resp.status_code, resp.text,
                        )
                        raise AppError(
                            ErrorCode.BAD_REQUEST,
                            "AI 回复因 max_tokens 上限被截断（finish_reason=length），"
                            "升档 8000 重试仍截断——请简化需求或分步生成",
                        )
                    data = resp.json()
                if _is_truncated(data):
                    logger.warning(
                        "AI 回复被 max_tokens 截断（finish_reason=length）：model=%s url=%s",
                        settings.model, url,
                    )
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "AI 回复因 max_tokens 上限被截断（finish_reason=length），"
                        "无法构成完整 JSON——请简化需求或分步生成后重试",
                    )
                global _last_usage, _last_raw_output
                _last_usage = data.get("usage") or {}
                try:
                    content = _extract_chat_content(data)
                except AppError:
                    msg0 = (data.get("choices") or [{}])[0].get("message") or {}
                    _last_raw_output = {"content": "", "reasoning": msg0.get("reasoning_content")}
                    raise
                msg0 = (data.get("choices") or [{}])[0].get("message") or {}
                _last_raw_output = {
                    "content": content,
                    "reasoning": msg0.get("reasoning_content"),
                }
                return content
            last_status, last_text = resp.status_code, resp.text[:300]
    readable = _upstream_detail(last_status, last_text)
    if last_status == 404:
        readable += "——模型或接入点可能不存在：方舟请填接入点 ID（ep-xxx）或 doubao-* 模型名"
    if last_status in (401, 403):
        readable += "——API Key 无效或未授权，请到 AI 配置里核对"
    logger.warning(
        "AI 上游调用失败：status=%s model=%s tried=%s detail=%.300s",
        last_status, settings.model, tried, readable,
    )
    raise AIUpstreamError(
        last_status,
        f"上游 AI 服务返回 {last_status}：{readable}（已尝试路径：{tried}）",
    )


async def test_connectivity(base_url: str, api_key: str, model: str = "") -> dict[str, Any]:
    """分级探测配置可用性，把三类配置错误（地址/Key/模型名）区分开。
    出站候选过 SSRF 私网检查（与 step_runner 同标准）。

    1) GET /models：无 token 消耗；200 = 完全可用并返回模型列表；
       部分供应商（如火山方舟）无此端点 → 进入 2)
    2) POST chat/completions 探测（max_tokens=1，消耗 1 token）：
       200 = 可用；401/403 = Key 无效；400 = 路径可达但模型名被拒；
       404 = 路径不对，换下一个候选
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    tried: list[str] = []
    last_note = ""
    model_candidates: list[str] = []
    chat_candidates: list[str] = []
    block_reason = ""
    for u in _models_url_candidates(base_url):
        ok, reason = await _check_outbound_url(u)
        if ok:
            model_candidates.append(u)
        elif not block_reason:
            block_reason = reason
    for u in _chat_url_candidates(base_url):
        ok, reason = await _check_outbound_url(u)
        if ok:
            chat_candidates.append(u)
        elif not block_reason:
            block_reason = reason
    if not model_candidates and not chat_candidates:
        return {
            "ok": False, "url": "", "models": [], "tried": [],
            "detail": f"API 地址不可用：{block_reason}",
        }
    async with httpx.AsyncClient(timeout=20) as client:
        for url in model_candidates:
            tried.append(url)
            try:
                resp = await client.get(url, headers=headers)
            except httpx.HTTPError as e:
                last_net = f"{type(e).__name__}: {e}"
                continue
            if resp.status_code == 200:
                models: list[str] = []
                try:
                    data = resp.json()
                    items = data.get("data") or data.get("models") or []
                    # items 可能是字符串/对象（网关错误页伪装 200）：逐元素容错，
                    # 不能让单个畸形元素把整个模型列表清空（原先 except 一票否决）
                    if isinstance(items, list):
                        for m in items:
                            if isinstance(m, dict):
                                name = m.get("id") or m.get("name")
                                if name:
                                    models.append(str(name))
                            elif isinstance(m, str) and m.strip():
                                models.append(m.strip())
                        models = models[:20]
                except Exception:  # noqa: BLE001
                    models = []
                return {"ok": True, "url": url, "models": models, "tried": tried, "detail": ""}
        # /models 全部不可用 → chat/completions 探测
        for url in chat_candidates:
            tried.append(url)
            payload = {
                "model": model or "gpt-4o-mini",
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            }
            try:
                resp = await client.post(url, json=payload, headers=headers)
            except httpx.HTTPError as e:
                return {
                    "ok": False, "url": "", "models": [], "tried": tried,
                    "detail": f"网络错误：{type(e).__name__}: {e}",
                }
            if resp.status_code == 200:
                return {
                    "ok": True, "url": url, "models": [], "tried": tried,
                    "detail": "连通成功（该供应商不提供 /models，已用最小对话探测验证）",
                }
            if resp.status_code in (401, 403):
                return {
                    "ok": False, "url": url, "models": [], "tried": tried,
                    "detail": f"路径可达但鉴权失败（{resp.status_code}）：请检查 API Key 是否正确/有效",
                }
            if resp.status_code == 400:
                return {
                    "ok": False, "url": url, "models": [], "tried": tried,
                    "detail": f"路径可达但请求被拒（400）：请检查模型名「{model}」是否正确。响应：{resp.text[:200]}",
                }
            last_note = f"{resp.status_code} {resp.text[:200]}"
    return {
        "ok": False, "url": "", "models": [], "tried": tried,
        "detail": (
            f"所有候选路径均不可用（最后响应：{last_note}）；请核对 API 地址的版本段"
            "（DeepSeek=https://api.deepseek.com/v1，火山方舟=https://ark.cn-beijing.volces.com/api/v3，"
            "GLM=https://open.bigmodel.cn/api/paas/v4）"
        ),
    }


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
) -> dict[str, Any]:
    """生成模板 + 本地试运行校验 + 失败回喂修复的完整闭环。

    配置解析：数据银行 AI 配置（项目激活 > 公共激活）> 环境变量。
    history：会话历史（[{role, content}]），支持会话式继续修复。
    返回 {template, explain, syntax_notes, render_ok, sample_output, error, attempts}。
    只有 render_ok=True 才代表模板已经本地真实渲染通过。

    is_disconnected：可选异步回调（每轮循环开始检查客户端是否已断开），
    断开则抛 GenerationCancelled——"停止生成"的后端协作式取消。
    """
    settings = await resolve_ai_settings(session, project_id)
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 助手未启用：请在「数据银行 → AI 配置」添加并激活 AI 供应商配置"
            "（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
        )
    if not intent or not intent.strip():
        raise AppError(ErrorCode.BAD_REQUEST, "intent 不能为空")
    mode = mode if mode in ("json", "text") else "json"
    max_attempts = max(1, min(max_attempts, 5))

    # 历史/配置的读查询在此已完成：提交以释放连接，避免 LLM 长调用
    # （最长 5 轮 × timeout_s × 候选 URL）期间占死连接池（pool_size=5）
    await session.commit()
    messages: list[dict[str, str]] = [
        {"role": "system", "content": build_system_prompt(intent=intent, ui_lang=ui_lang)}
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
    last_error: str | None = None
    prev_err: str | None = None
    last_template: str | None = None
    last_syntax_notes: list[str] = []
    explain = ""
    while attempts < max_attempts:
        attempts += 1
        _set_progress(status_key, "generating", attempts, max_attempts)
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
                )
            # 上游 5xx / 429 / 网络：可重试（不追加重复 user 消息，
            # 避免产生连续同 role 序列；原指令仍在历史中）
            last_error = e.message
            continue
        try:
            parsed = _extract_template_payload(content)
        except AppError as e:
            # 模型输出不是合法 JSON：回喂要求严格输出 JSON（不算致命）
            logger.warning(
                "AI 模板回复无法解析（第 %s/%s 轮）：%.200s",
                attempts, max_attempts, content,
            )
            last_error = e.message
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {"role": "user", "content": f"你的回复无法解析：{e.message}。请严格只输出一个 JSON 对象，不要任何解释文字。"}
            )
            continue
        last_template = parsed["template"]
        explain = parsed["explain"]
        last_syntax_notes = parsed.get("syntax_notes", [])
        _set_progress(status_key, "validating", attempts, max_attempts,
                      note=f"第 {attempts} 轮生成结果（校验中）",
                      output=_last_raw_output.get("content"),
                      reasoning=_last_raw_output.get("reasoning"))
        # 强校验：渲染前 lint 高发语法错误。双点号（request..）为确定性
        # 错误（模板语法中永远非法、27+ 轮实测唯一合理解释是漏写 json），
        # 自动修正后继续渲染——用户批准的 A 方案（2026-09-01）
        lint_err = lint_template(last_template or "")
        if lint_err and "lint_request_double_dot" in lint_err:
            last_template = re.sub(
                r"\brequest\.\.([A-Za-z_][A-Za-z0-9_]*)", r"request.json.\1",
                last_template,
            )
            lint_err = lint_template(last_template)  # 复检（引号等其他形态仍拦）
        if lint_err:
            ok, sample_output, err = False, None, lint_err
        else:
            ok, sample_output, err = validate_template(
                last_template, mode, context, sample_vars
            )
        if ok:
            if attempt_logger is not None:
                attempt_logger(attempts, None, _last_usage.copy(), dict(_last_raw_output))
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
            attempt_logger(attempts, err, _last_usage.copy(), dict(_last_raw_output))
        last_error = err
        # 回喂：真实渲染错误交模型修复。enhanced 变体两层策略（2026-08-31
        # 基准分析产出）：①错误签名→知识条目强制映射（关键词检索对错误
        # 文本全盲）；②同错升级——连续同错时注入含可运行示例的基础条目
        hint_block = ""
        _set_progress(status_key, "repairing", attempts, max_attempts,
                      note=f"第 {attempts} 轮校验失败：{err}",
                      output=_last_raw_output.get("content"),
                      reasoning=_last_raw_output.get("reasoning"))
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
        messages.append(
            {
                "role": "user",
                "content": (
                    f"上面的模板在平台本地试运行报错：{err}\n"
                    + hint_block
                    + "请根据系统提示里的平台语法修正（注意 $if 不包 ${}、"
                    "$switch 用数组分支、$repeat 放数组首元素），"
                    '重新只输出 {"template": ..., "explain": ...}。'
                ),
            }
        )
        prev_err = err
    thinking_nodes = pop_thinking_nodes(status_key)
    logger.warning(
        "AI 模板生成最终失败：attempts=%s mode=%s project_id=%s err=%.500s",
        attempts, mode, project_id, last_error,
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
