"""一次助手回合：路由 → 检索/查询 → 模型 → 落库 → 用量。

配置解析按「动作目标」走（设计 D19）：
- 查接口 = 有项目目标 → 项目链；
- 问手册 / 列项目 / 跳转 = 无项目目标 → 个人可用的系统配置。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.errors import AppError, ErrorCode
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.example import ApiExample
from app.models.user import User
from app.log_safe import (
    clear_request_sensitive_tokens, mask_request_sensitive, redacted_excerpt,
    set_request_sensitive_tokens,
)
from app.services.ai_assist import (
    _call_llm, get_last_usage, resolve_ai_settings,
)
from app.services.ai_assistant.capabilities import Plan, plan_capability_with_page
from app.services.ai_assistant.conversations import (
    create_global_conversation, get_owned_conversation,
)
from app.services.ai_assistant.log_diagnosis import (
    diagnose_call_logs, guard_log_answer, render_fact_answer,
)
from app.services.ai_assistant.manual_index import (
    ManualSection, search_manual, section_by_anchor, strip_slug_marker,
)
from app.services.ai_assistant.page_state import page_state_hints
from app.services.ai_assistant.permissions import (
    ACTION_LABELS, ACTION_LABELS_EN, PERMISSION_ACTIONS,
    PERMISSION_SETTINGS_HINT_EN, PERMISSION_SETTINGS_HINT_ZH, PermissionAction,
    UserAIPermissions, action_allowed, action_for_capability, missing_actions,
    permission_denied_message,
)
from app.services.ai_assistant.prompt import MESSAGE_LIMIT, build_messages
from app.services.ai_assistant.v2.planner import budget_for_domain
from app.services.ai_assistant.v2.task_facts import (
    build_task_facts,
    cap_task_facts_text,
)
from app.services.ai_assistant.query import (
    match_visible_project, query_apis, query_projects, resolve_visible_project,
)
from app.services.ai_image_binding import bind_images
from app.services.ai_multimodal import (
    annotate_history_without_vision,
    prepare_current_images,
    prepare_history_images,
)
from app.services.ai_usage import record_usage
from app.services.system_settings import (
    DEFAULT_IMAGE_PER_MESSAGE_MAX, get_int_setting,
)

logger = logging.getLogger(__name__)

TITLE_LIMIT = 50
ERROR_NOT_CONFIGURED = "ai_not_configured"
ERROR_LLM_FAILED = "llm_failed"
# 表单模式的降级说明：异常原文可能带请求级 generation_hint / current_sql，
# 因此固定 failure 不拼接 str(exc)，也不走通用 notice 的「base：原因」拼接。
FORM_MODE_FAILURE_NOTICE = "生成未完成，已改为手册指引"

# 多轮上下文：最多取最近 10 条（5 轮），总量不超过 6000 字。
# 从最近往回取，超预算就停 —— 一轮长问答吃光预算的话，当前问题会被挤到
# 提示词最末尾之外，模型等于没看到用户在问什么。
HISTORY_LIMIT = 10
HISTORY_CHAR_BUDGET = 6000


def _apply_output_budget(settings: Any, capability: str | None) -> None:
    """杠杆 5：把回答路径的输出上限夹到域预算。

        只从「未设置 / 更大」往预算值夹；用户显式配置了更小的上限时保留原值
        （用户更严格的选择不该被预算门放宽）。数据型的 spec 只限 prompt 与
        调用次数，``completion_tokens is None`` 时不动 settings。
    """
    domain = "data" if capability == "query_call_logs" else "answer"
    limit = budget_for_domain(domain).completion_tokens
    if limit is None:
        return
    current = getattr(settings, "max_tokens", None)
    if current is None or current > limit:
        settings.max_tokens = limit


@dataclass
class AssistantTurn:
    conversation_id: int
    answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    navigate: dict[str, Any] | None = None
    ai_config_id: int | None = None
    model: str = ""
    error: str | None = None
    # 写能力动作卡：非空时前端渲染确认卡。确定性构造
    # 模型不参与动作数据的生产（消息正文 JSON 不当指令）。
    action: dict[str, Any] | None = None
    # 降级说明：生成类动作"已经开始调模型但没成"时给用户一句
    # 可读的说明，再落到手册指引。与 error 分开：error 会让输入框把草稿退回
    # （send() 返回 false），而这里答案已经送达，不需要用户重发。
    notice: str | None = None
    # 计划目标披露——targets 是模型申报的目标条目，
    # context_usage 是它对托盘条目的用途归类。前端徽标渲染 + meta 持久化
    # （历史恢复后徽标仍在）。派生申报数据不参与任何写动作判定。
    plan_targets: list[dict[str, Any]] = field(default_factory=list)
    plan_context_usage: list[dict[str, Any]] = field(default_factory=list)
    # 本轮因服务端权限关闭而被拒的动作（固定顺序、已去重）。
    # 非空时 action 必为 None，正文是固定人工步骤提示；前端据此渲染
    # 「去开启」入口，历史恢复通过 AIMessage.meta.permission_denied。
    permission_denied: list[PermissionAction] = field(default_factory=list)


@dataclass
class ActionOutcome:
    """生成类动作的结果：卡片 + 失败原因 + 本轮累计用量。

        三者的分工：
        ``action`` 非空 = 能出卡；空 = 回落手册。
        ``failure`` 只在**模型已经被调用过**时非空——前提不满足（无项目/
          无示例/无数据源/未授权）不算失败，那是正常的"不猜"，不该打扰用户。
        ``usage`` 是失败那几轮也要入账的 token（账本失真只会少算）。
        ``project_id`` 是失败时用量要记到哪个项目（账本按项目归属）。
    """
    action: dict[str, Any] | None
    failure: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    project_id: int | None = None
    # 表单模式专用：固定降级说明不经 _generation_failed_notice 拼接异常原文。
    notice: str | None = None


def _scope_boundary_answer(locale: str) -> str:
    """明确拒绝类请求的固定边界说明：一句结束，不追加能力或建议。"""
    if (locale or "").lower().startswith("en"):
        return "That request is outside what I can help with."
    return "这个请求超出我能协助的范围。"


def _capability_overview_answer(
    section: ManualSection,
    permissions: UserAIPermissions | None,
    *,
    locale: str,
) -> str:
    """能力总览：手册 23.1 的能力清单 + 当前权限快照。

    确定性回答，不调模型、不设 citations。能力清单以手册为唯一真源；
    写操作段只消费 ``permissions``，与权限门/提示词同口径（None = 全关）。
    """
    english = (locale or "").lower().startswith("en")
    snapshot = (
        permissions if isinstance(permissions, UserAIPermissions)
        else UserAIPermissions(False, False, False, False)
    )
    enabled = [a for a in PERMISSION_ACTIONS if action_allowed(snapshot, a)]
    disabled = [a for a in PERMISSION_ACTIONS if not action_allowed(snapshot, a)]
    labels = ACTION_LABELS_EN if english else ACTION_LABELS
    enabled_sep = ", " if english else " · "
    disabled_sep = ", " if english else "、"
    lines = [
        "### What I can help with" if english else "### 我可以帮你做这些事",
        "",
        "#### Look things up and explain" if english else "#### 查与解释",
        "",
        section.body.strip(),
        "",
        "---",
        "",
        "#### Write operations" if english else "#### 执行写操作",
        "",
    ]
    if enabled:
        lines.append(
            ("- **Enabled**: " if english else "- **已开启**：")
            + enabled_sep.join(labels[a] for a in enabled)
        )
        lines.append(
            "- **How it runs**: I first show the plan and its impact scope; "
            "I execute only after you confirm."
            if english else
            "- **执行方式**：我会先给出操作计划并展示影响范围，你确认后才执行。"
        )
    if disabled:
        lines.append(
            ("- **Not enabled**: " if english else "- **未开启**：")
            + disabled_sep.join(labels[a] for a in disabled)
        )
    if not enabled:
        lines.append(
            "- **Current state**: no write permissions are enabled; "
            "I give manual steps only."
            if english else
            "- **当前状态**：所有写操作权限均未开启，我只给人工步骤。"
        )
    if disabled:
        lines.append(
            f"- **To enable**: open {PERMISSION_SETTINGS_HINT_EN}."
            if english else
            f"- **开启方式**：打开 {PERMISSION_SETTINGS_HINT_ZH}。"
        )
    return "\n".join(lines)


def _generation_failed_notice(reason: str, locale: str) -> str:
    """把生成失败的原始原因收成一句可展示的说明。

    原因来自模型/引擎层，可能带连接串、密钥或换行；展示前统一脱敏 +
    压成单行 + 截断。用户需要看到"为什么没成"，但不能因此看到配置密钥。

    脱敏三层：``mask_request_sensitive`` 替换本轮登记的请求级原文（C4/C8
    在生成窗口内登记）；``redact_text`` 处理键值对/JSON 形态的凭据；
    ``redact_url`` 逐个处理 URL（剥 userinfo、遮敏感 query）。**host 保留**
    ——"连不上哪个地址"是用户唯一能行动的信息；代价是系统级配置的主机名会
    随失败原因暴露给使用者（模型名与配置名本来就随 /config 下发，这是同一
    档信息）。
    """
    import re as _re

    from app.utils.redact import redact_text, redact_url

    detail = mask_request_sensitive(str(reason or ""))
    detail = redact_text(detail) or ""
    detail = _re.sub(r"https?://\S+", lambda m: redact_url(m.group(0)) or "", detail)
    detail = " ".join(detail.split())[:200]
    if str(locale or "").lower().startswith("en"):
        base = "Generation did not complete — here is the manual guide instead"
    else:
        base = "生成未完成，已改为手册指引"
    return f"{base}：{detail}" if detail else base


async def _persist(
    session: AsyncSession, conv: AIConversation, *,
    answer: str, meta: dict[str, Any],
) -> AIMessage:
    message = AIMessage(
        conversation_id=conv.id, role="assistant",
        content=answer, meta=meta,
    )
    session.add(message)
    conv.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(message)
    return message


# 动作卡正文模板。卡片本身
# 只是动作来源，正文要能独立说明「这张卡在等用户确认什么、对象是谁」——
# 历史恢复后卡片不重挂时，用户至少还读得懂这一轮发生过什么。
_ACTION_CARD_ANSWER = {
    "grant": (
        "需要你的授权才能继续「{name}」，授权后会自动继续。",
        "Authorization is required for “{name}”. It continues automatically after approval.",
    ),
    "project": (
        "已生成项目「{name}」的创建确认卡，请核对后确认。",
        "A creation confirmation card for project “{name}” is ready — review and confirm.",
    ),
    "delete": (
        "已生成「{name}」的删除影响确认卡，请核对目标与影响后确认。",
        "A deletion confirmation card for “{name}” is ready — review the targets and impact before confirming.",
    ),
    "diff": (
        "已生成「{name}」的变更确认卡，请核对前后差异后确认。",
        "A change confirmation card for “{name}” is ready — review the diff before confirming.",
    ),
}
_ACTION_CARD_FALLBACK = {
    "zh": "已生成操作确认卡，请核对后确认。",
    "en": "An action confirmation card is ready — review and confirm.",
}


def _action_target_name(action: dict[str, Any]) -> str:
    """动作卡要展示的对象名（服务端真值，优先于任何 id）。

    不同能力的载荷字段不同：C4/C8 是 example_name/name，C7 是 targets[].name，
    C6 是 name/code。只认非空字符串，避免把 None/int 拼进文案。
    """
    for key in ("name", "example_name", "project_name", "datasource_name"):
        value = action.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:100]
    targets = action.get("targets")
    if isinstance(targets, list):
        for item in targets:
            if not isinstance(item, dict):
                continue
            value = item.get("name")
            if isinstance(value, str) and value.strip():
                return value.strip()[:100]
    code = action.get("code")
    if isinstance(code, str) and code.strip():
        return code.strip()[:100]
    return ""


def action_card_answer(action: dict[str, Any], locale: str = "zh-CN") -> str:
    """动作卡消息正文：非空、含目标名；没有可读名称时也有兜底句。"""
    kind = str(action.get("kind") or "diff")
    is_en = str(locale or "").lower().startswith("en")
    zh, en = _ACTION_CARD_ANSWER.get(kind, _ACTION_CARD_ANSWER["diff"])
    template = en if is_en else zh
    name = _action_target_name(action)
    if not name:
        return _ACTION_CARD_FALLBACK["en" if is_en else "zh"]
    return template.format(name=name)


async def persist_action_card(
    session: AsyncSession, conv: AIConversation, action: dict[str, Any], *,
    locale: str = "zh-CN",
) -> AIMessage:
    """动作卡的唯一落库入口：正文由 action_card_answer 生成。

    两处调用点（写动作 / SQL 生成）都必须走这里，禁止再出现
    ``answer=""``——那会在历史恢复后留下空气泡（验收 66 前置）。
    """
    return await _persist(
        session, conv,
        answer=action_card_answer(action, locale),
        meta={"kind": "action_card", "action": action},
    )


async def _manual_sections(query: str, locale: str) -> list[ManualSection]:
    """检索手册：纯 CPU 的同步函数，必须离开事件循环。

    直接在协程里调用它，一条长消息就能把整个进程的接口一起卡住（修复前
    8000 字英文实测 23s）。线程池的默认容量足够，检索本身已做 token 去重
    与上限，单次耗时在毫秒级。
    """
    return await run_in_threadpool(search_manual, query, locale)


async def _manual_section(anchor: str, locale: str) -> ManualSection | None:
    """按锚点取单节（固定回答用）；与检索一样离开事件循环。"""
    return await run_in_threadpool(section_by_anchor, anchor, locale)


async def _recent_history(
    session: AsyncSession, conversation_id: int, before_id: int | None = None,
) -> list[dict[str, Any]]:
    """本会话在 ``before_id`` 之前的往来，按时间正序。

    按 id 排除当前这条而不是「取最后一条再切片」：并发下顺序不保证，
    而当前消息刚刚才 commit，id 是确定的锚点。``before_id=None`` 表示
    取全部（V2 在消息落库前规划，没有当前 id 需要排除）。

    带图消息额外保留 ``image_ids``（来自 ``meta.image_ids``）；纯文本行
    形状与改造前逐字一致。

    末尾附加一条**服务端事实**（role=assistant，带 ``server_task_facts=True``，
    P0-3）：本会话最近任务的真实落库结果。planner 只认这个结构化标记，不再
    靠文本前缀——用户复述的前缀不会挤掉真实事实。planner 与问答共用这份
    history，因此两条路径都能看到「上一轮到底建了什么」；事实为空时不追加，
    返回形状对既有调用方兼容。content 再过一次 ``MAX_FACT_CHARS`` 硬裁到
    （runner 是防御层：任何来源都不能绕过注入文本上限）。
    """
    stmt = select(AIMessage).where(AIMessage.conversation_id == conversation_id)
    if before_id is not None:
        stmt = stmt.where(AIMessage.id < before_id)
    rows = (await session.execute(
        stmt.order_by(AIMessage.id.desc()).limit(HISTORY_LIMIT)
    )).scalars().all()

    picked: list[dict[str, Any]] = []
    budget = HISTORY_CHAR_BUDGET
    for row in rows:
        body = (row.content or "").strip()
        if not body or row.role not in ("user", "assistant"):
            continue
        if len(body) > budget:
            break
        budget -= len(body)
        item: dict[str, Any] = {"role": row.role, "content": body}
        meta = row.meta if isinstance(row.meta, dict) else {}
        raw_ids = meta.get("image_ids")
        if isinstance(raw_ids, list):
            ids = [
                int(i) for i in raw_ids
                if isinstance(i, int) and not isinstance(i, bool)
            ]
            if ids:
                item["image_ids"] = ids
        picked.append(item)
    picked.reverse()
    # P0-3：事实只按「会话归属人」过滤——会话 user_id 为 NULL 的存量行
    # 不属于任何人（模型 docstring 口径），此时宁可不注入也不能跨用户带出。
    conv_user_id = (await session.execute(
        select(AIConversation.user_id).where(
            AIConversation.id == conversation_id)
    )).scalar_one_or_none()
    if isinstance(conv_user_id, int) and not isinstance(conv_user_id, bool):
        facts = await build_task_facts(session, conversation_id, conv_user_id)
        if facts.text:
            picked.append({
                "role": "assistant",
                "content": cap_task_facts_text(facts.text),
                # 结构化标记：planner 只认这一条。文本前缀可被模型复述伪造，
                # 键只能由服务端在这里写入。
                "server_task_facts": True,
            })
    return picked


async def _recent_template_target(
    session: AsyncSession, conversation_id: int, user_id: int,
) -> int | None:
    """本会话最近一次 V2 创建响应模板落在哪个 API 上。

        「你可以替我修改吗」这类追问常常从项目页发出，context 里只有
        project_id、没有 api_id；但上一轮 V2 任务的步骤输出记着
        ``{"id": <example_id>, "api_id": <api_id>}``。没有它，C4 追问就算
        判定为改写也找不到目标，只能回手册让用户手改。
        只认**本用户、本会话、已完成**的任务；后续写动作仍走
        resolve_visible_project + can_write_project + grant 三道闸，这里只
        提供「改哪个接口」的线索，不构成授权。
    """
    row = (await session.execute(
        select(AIWorkflowStep)
        .join(AIWorkflowTask, AIWorkflowTask.id == AIWorkflowStep.task_id)
        .where(
            AIWorkflowTask.conversation_id == conversation_id,
            AIWorkflowTask.user_id == user_id,
            AIWorkflowTask.status == "completed",
            AIWorkflowStep.tool_name == "api_example.create",
            AIWorkflowStep.status == "completed",
        )
        .order_by(AIWorkflowStep.id.desc())
        .limit(1)
    )).scalars().first()
    if row is None:
        return None
    output = row.output_json or {}
    api_id = output.get("api_id")
    if isinstance(api_id, int) and not isinstance(api_id, bool):
        return api_id
    return None


async def _c8_target_example(
    session: AsyncSession, api_id: Any, project_id: int,
    example_id: Any = None,
) -> tuple[Api, ApiExample] | None:
    """上下文 api_id → (接口, 该接口的示例)。

        不猜多个：C8 的写入必须挂到**一个确定**的示例上（孤儿操作是禁的），
        优先级：显式 ``example_id``→ 默认示例
        （mock 实际命中的那个，也是 V2 创建模板时刚设为默认的那条）→ 最早。
        显式 example_id 不属于该接口时**回落默认**（校验是归属不是拒绝：
        用户切了示例编辑器，selection 里带的还是旧 id，不该让整轮失败）。
        返回接口对象是为了卡片能披露「挂到哪个接口的哪个示例」。
    """
    if not isinstance(api_id, int):
        return None
    api = (await session.execute(
        select(Api).where(Api.id == api_id, Api.project_id == project_id).limit(1)
    )).scalars().first()
    if api is None:
        return None
    if type(example_id) is int and example_id > 0:
        explicit = (await session.execute(
            select(ApiExample).where(
                ApiExample.id == example_id, ApiExample.api_id == api.id,
            ).limit(1)
        )).scalars().first()
        if explicit is not None:
            return api, explicit
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api.id)
        .order_by(ApiExample.is_default.desc(), ApiExample.id).limit(1)
    )).scalars().first()
    if ex is None:
        return None
    return api, ex


async def _c8_datasource_usable(session: AsyncSession, project, ds) -> bool:
    """单个数据源能否用于 C8（启用 + 项目级准入）。判据的单一入口。

        C8 的两条入口（create 选唯一源 / update 用操作绑定的源）必须过
        **同一道**闸：只按 project_id + is_enabled 选源时，项目管理员在项目级
        禁掉的预设仍会被拿去生成并试跑。抽成函数是为了让 update
        分支不必复制一份判据——两处各写一份，将来必然漂移。
    """
    from app.errors import AppError
    from app.services.step_runner import check_datasource_project_access

    if not getattr(ds, "is_enabled", True):
        return False
    if not getattr(ds, "db_type", None):
        return False
    # C8 是 SQL 能力：Redis 没有表结构，选它只会带着空结构调模型、再在
    # 试跑阶段被只读命令白名单拒掉。排除后回落手册，
    # 与「无唯一可用源」同口径。这里**不用** normalize_db_type：脏 db_type
    # 会让它抛 AppError，而这个函数没有调用方接——旧路径里脏类型会在
    # generate_sql 内部抛出并被 _sql_action 降级为手册，不能把抛出点
    # 提前到无人接的位置。白名单外的类型留给后面那条链路按原样报错。
    if str(getattr(ds, "db_type", "")).strip().lower() == "redis":
        return False
    try:
        await check_datasource_project_access(session, project, ds)
    except AppError:
        # 项目级未准入 = 预期结果，静默排除（不刷日志）
        return False
    except Exception:  # noqa: BLE001 — 闸本身故障：排除该源，但必须可查
        logger.warning(
            "数据源 %s「%s」准入检查异常，本次按不可用处理",
            ds.id, getattr(ds, "name", ""), exc_info=True,
        )
        return False
    return True


async def _c8_target_operation(
    session: AsyncSession, project_id: int, ctx_op_id: Any, keyword: str,
):
    """定位「要改的那个操作」：ctx.operation_id 优先，其次按名称唯一匹配。

    ctx 是前端随手给的、不可信——给了 id 就必须回查归属；归属不符直接
    返回 None，**不回落**关键词匹配（否则「指错 id 反而改到同名操作」，
    比失败更难发现）。没给 id 时按名称唯一匹配，零个或多个都不猜。
    """
    from app.models.bank_operation import BankOperation

    if ctx_op_id is not None:
        if isinstance(ctx_op_id, bool) or not isinstance(ctx_op_id, int):
            return None
        op = await session.get(BankOperation, ctx_op_id)
        if op is None or op.project_id != project_id:
            return None
        return op
    rows = (await session.execute(
        select(BankOperation).where(BankOperation.project_id == project_id)
    )).scalars().all()
    hits = [o for o in rows if o.name and o.name in (keyword or "")]
    return hits[0] if len(hits) == 1 else None


async def _c8_datasource(session: AsyncSession, project):
    """项目内**可用**数据源：唯一才用。

        多个不猜（用户没说是哪个库）→ 返回 None 让上层回落手册引导。
        C8 生成要真连库试运行，选错源的代价是用户拿到一份跑不通的 SQL。

        「可用」必须包含**项目级**准入：只按 project_id + is_enabled
        选源时，项目管理员在项目级禁掉的预设仍会被 C8 拿去生成并试跑
        人类路径（run/test/预览）走的是 check_datasource_project_access，
        C8 不能绕过同一道闸。过滤后再判唯一：被拒的源不参与「多源」计数。
    """
    from app.models.data_source import DataSource

    rows = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == project.id,
            DataSource.is_enabled.is_(True),
        )
    )).scalars().all()
    usable = []
    for ds in rows:
        if await _c8_datasource_usable(session, project, ds):
            usable.append(ds)
    return usable[0] if len(usable) == 1 else None


async def _sql_action(
    session: AsyncSession, user: User, conv, plan, text: str, ctx: dict[str, Any],
) -> ActionOutcome:
    """C8 接线：解析目标 → 授权 → 生成 SQL → diff 卡。

        返回 action=None 且 failure=None = 前提不满足（无项目/无接口/无示例/
        无唯一数据源）→ 上层回落手册，与 C4/C5 的「缺目标不猜」同口径。
        action=None 且 failure 非空 = 模型已经调过但没成——同样回落手册，
        但要入账 + 告诉用户为什么降级。

        卡片带 payload_kind="sql"：前端据此走 /actions/sql/preview|apply
        （C4/C5 走 /actions/examples/{id}/preview|apply），三条能力不共用一条
        载荷通道——Minor「确认 A 执行 B」的结构性前提。
    """
    from app.deps import can_write_project
    from app.models.project import Project
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.v1_shutdown import generation_allowed

    # 域 4 生成门：数据银行关闭 V1 生成时不出 C8 卡（回落手册）。
    # fallback 仍允许生成，写门在 preview/签票/apply/undo 各自拦。
    if not await generation_allowed(session, "bank_operation"):
        return ActionOutcome(None)

    # 统一入口 数据银行操作弹窗的 page_state 走独立表单模式；
    # 经典 C8 保持下面的 grant / apply 路径逐字不变。
    ps = ctx.get("_page_state")
    if isinstance(ps, dict) and ps.get("kind") == "bank_op":
        return await _form_sql_action(session, user, conv, text, ctx, ps)

    # 可见性闸返回的是「用户真的看得见的 project_id」（不是 ORM 对象）
    project_id = await resolve_visible_project(
        session, user, ctx.get("project_id"),
    )
    if project_id is None:
        return ActionOutcome(None)
    project = await session.get(Project, project_id)
    if project is None:
        return ActionOutcome(None)
    # 写成员闸：授权行不会随角色降级失效，生成前必须按**当前**
    # 角色复核。否则被降为 viewer 的人仍能让助手调模型、连库读表结构并试跑
    # （写路径虽然被 apply 拦下，模型成本与数据面已经暴露）。
    if not await can_write_project(session, project, user):
        return ActionOutcome(None)
    found = await _c8_target_example(session, ctx.get("api_id"), project_id)
    if found is None:
        return ActionOutcome(None)
    api, ex = found
    # create / update 之分：改已有操作时目标不是「新建一条」，
    # 而是某个已存在的 BankOperation。授权键、载荷字段、before 全都跟着变。
    sql_mode = plan.args.get("sql_mode") or "create"
    target_op = None
    if sql_mode == "update":
        target_op = await _c8_target_operation(
            session, project_id, ctx.get("operation_id"),
            plan.args.get("keyword") or text,
        )
        if target_op is None:
            # 指不到「唯一那个操作」就不猜：改错对象的代价比失败大。
            return ActionOutcome(None)
    datasource = None
    if target_op is not None and target_op.datasource_id:
        from app.models.data_source import DataSource as _DS

        bound = await session.get(_DS, target_op.datasource_id)
        if (bound is not None and bound.project_id == project_id
                and await _c8_datasource_usable(session, project, bound)):
            datasource = bound
    if datasource is None:
        datasource = await _c8_datasource(session, project)
    if datasource is None:
        return ActionOutcome(None)

    grant_action = "update" if sql_mode == "update" else "create"
    if not await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=project_id, capability="sql", action=grant_action,
    ):
        # 先问授权再生成：生成要真连库试运行，没授权就跑是白烧 token 与连接。
        return ActionOutcome({
            "kind": "grant", "capability": "sql", "action": grant_action,
            "example_id": ex.id, "project_id": project_id,
        })

    from app.services.ai_assist import generate_sql, get_usage_total, reset_usage_total

    # generate_sql 内部会 commit 释放连接，之后 ORM 可能过期——先取局部量。
    before_sql = (target_op.sql_text or "") if target_op is not None else None
    op_id = target_op.id if target_op is not None else None
    op_name = (target_op.name or "") if target_op is not None else ""

    # 累计口径只覆盖本次生成
    reset_usage_total()
    try:
        result = await generate_sql(
            session, datasource, intent=text, user=user,
            current_sql=before_sql or None,
            # 项目链为空时沿用会话里选中的个人模型（与主链路同口径）。
            preferred_config_id=getattr(conv, "selected_config_id", None),
        )
    except Exception as exc:  # noqa: BLE001 — 生成层的错误一律降级为手册
        logger.warning("C8 生成失败，回落手册：%s", redacted_excerpt(exc))
        # 模型可能已经调过（多轮回喂）——失败也入账，并说明为什么降级。
        return ActionOutcome(None, str(exc), get_usage_total(), project_id)
    usage = get_usage_total()
    sql = str((result or {}).get("sql") or "").strip()
    if not sql:
        return ActionOutcome(
            None, str((result or {}).get("error") or "模型未产出可用 SQL"), usage,
            project_id)
    return ActionOutcome({
        "kind": "diff",
        "capability": "sql",
        "payload_kind": "sql",
        "action": grant_action,
        "project_id": project_id,
        # 目标披露：卡片必须能让用户核对「确认的清单」=「要执行
        "project_name": project.name,
        "api_path": api.path,
        "example_name": ex.name,
        "datasource_name": datasource.name,
        "example_id": ex.id,
        "operation_id": op_id,
        "datasource_id": datasource.id,
        # 操作名：改已有操作时用它的现名（改名不是本能力的意图）；
        # 新建时取用户原话（人类 name 限 100，这里取前 50 留余量）。
        "name": op_name or (text.strip()[:50] or "AI 生成的 SQL 操作"),
        "before": before_sql,
        "after": sql,
        "explain": (result or {}).get("explain"),
        "run_ok": (result or {}).get("run_ok"),
    }, usage=usage, project_id=project_id)


async def _record_action_usage(
    session: AsyncSession, user: User, project_id: int | None,
    usage: dict[str, Any] | None = None,
) -> None:
    """写动作卡的模型用量记账。

        与人类模板助手同一套旁路记账（get_last_model + resolve_config_for_model）；
        记账失败不影响动作本身——卡片已经落库，用户不该因为账本问题失败。

        ``usage`` 缺省回落到 ``get_last_usage()``：生成类动作传**本轮累计**
        （多轮回喂把每轮都算上），确定性卡片（grant/form）没有模型调用，不传。
    """
    from app.services.ai_assist import get_last_model
    from app.services.ai_usage import record_usage, resolve_config_for_model

    try:
        model_used = get_last_model() or ""
        cfg = (
            await resolve_config_for_model(session, project_id, model_used)
            if project_id is not None and model_used else None
        )
        await record_usage(
            session, project_id=project_id, user_id=user.id,
            model=model_used,
            usage=get_last_usage() if usage is None else usage,
            cfg=cfg, purpose="generation",
        )
    except Exception:  # noqa: BLE001 — 账本是旁路，失败只告警
        logger.warning(
            "AI 助手动作卡用量记账异常 project=%s", project_id, exc_info=True,
        )


async def _account_generation_failure(
    session: AsyncSession, user: User, outcome: ActionOutcome,
    notice: str | None, locale: str,
) -> str | None:
    """生成失败回落手册时的两件事：入账 + 给用户一句说明。

        ``failure`` 为空表示前提不满足（无项目/无示例/无数据源/未授权）
        那是正常的「不猜」，模型根本没被调用，不该给用户弹降级说明。

        判据必须是 ``is None`` 而不是真值：``raise asyncio.TimeoutError()`` 这类
        无消息异常 ``str(exc) == ""``，按真值判会把「模型调过但失败」重新当成
        「前提不满足」——I-5 修的洞原样回来（不入账、不提示）。

        此前这两件事都没做：模型被调用最多 3 轮、token 一条不记，用户只看到
        一段手册问答，以为助手"答非所问"。
    """
    if outcome.failure is None:
        return notice
    await _record_action_usage(
        session, user, outcome.project_id, usage=outcome.usage or None,
    )
    if outcome.notice is not None:
        return outcome.notice
    return _generation_failed_notice(outcome.failure, locale)


async def _write_action(
    session: AsyncSession,
    user: User,
    conv,
    plan,
    text: str,
    ctx: dict[str, Any],
    locale: str = "zh-CN",
    history: list[dict[str, str]] | None = None,
) -> ActionOutcome:
    """确定性构造写能力动作卡（不调模型；C4/C5 例外，见下）。

        返回 action=None = 意图命中但目标/授权状态无法给出卡片 → 回落手册问答。
        C6：查 create 授权 → 未授权给 grant 卡；已授权给表单确认卡
        （code/name 提取自消息，缺什么上层知道是 None——卡片展示表单状态）。
        C7：本版本先引导手册。
        C4/C5：走 _template_action / _pre_steps_action，它们**调模型**，
        因此还会带回 failure 与 usage。
    """
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.v1_shutdown import generation_allowed

    if plan.capability == "create_project":
        # 域 7 生成门：项目域 v2_only 时不出 V1 建项目卡（回落手册/问答）。
        # fallback 仍允许生成，写门在 projects/apply、签票与撤销三处各自拦。
        if not await generation_allowed(session, "project"):
            return ActionOutcome(None)
        granted = await check_grant(
            session, user_id=user.id, conversation_id=conv.id,
            project_id=None, capability="project", action="create",
        )
        if not granted:
            return ActionOutcome({
                "kind": "grant",
                "capability": "project",
                "action": "create",
                "code": plan.args.get("code"),
                "name": plan.args.get("name"),
            })
        return ActionOutcome({
            "kind": "project",
            "capability": "project",
            "action": "create",
            "code": plan.args.get("code"),
            "name": plan.args.get("name"),
        })
    # C7：按对象类型 + 关键词定位目标，唯一匹配才给 delete 卡。
    # C7 无授权落库（D8 每次现问）——卡上不带 grant 五元组，前端 apply 流程
    # 走 preview→issueConfirmToken→apply，每次都重新确认。
    # 定位只认唯一匹配（D15 不猜）：零个或多个匹配 → None 回手册让用户点名。
    if plan.capability == "delete_targets":
        return ActionOutcome(await _delete_action(session, user, conv, plan, ctx))
    # C4：模板生成。与 C8 同一套前提顺序：可见项目 → 写身份
    # → 目标示例 → 授权 → 生成。任一前提缺 → None 回落手册（不猜）。
    if plan.capability == "generate_template":
        # 目标来自 plan.args（capabilities 的显式门产物），不是裸 ctx
        # 前端 context 不再发顶层 api_id，目标只经 target_client_id 解析进来。
        return await _template_action(
            session, user, conv, plan, text,
            {**ctx, "api_id": plan.args.get("api_id")}, locale, history=history)
    # C5：前置步骤生成。模型只能从本项目已有操作里挑 id——落卡前回查真值。
    if plan.capability == "generate_pre_steps":
        return await _pre_steps_action(
            session, user, conv, plan, text,
            {**ctx, "api_id": plan.args.get("api_id")}, locale)
    return ActionOutcome(None)


def _selection_or_target_example_id(ctx: dict[str, Any]) -> int | None:
    """C4 目标示例 id 的取序：target_example_id → 选区 example_id。

        多示例时 selection 必须带 example_id，C4 以它为准。
        bundle 已校验过选区 example_id 与 client_id 归属（context_bundle），
        这里只做类型守卫；不属于该接口的情况由 _c8_target_example 回落默认。
    """
    for key in ("target_example_id", "selection_example_id"):
        value = ctx.get(key)
        if type(value) is int and value > 0:
            return value
    return None


def _bounded_syntax_notes(value: Any) -> list[str]:
    """C4 卡片语法说明：每项最多 500 字符、最多 20 条。

        诊断字段不能因为模型的异常输出把整张卡撑爆；非列表一律按空处理。
    """
    if not isinstance(value, list):
        return []
    return [str(item)[:500] for item in value[:20]]


def _bounded_sample_output(value: Any) -> str:
    """C4 卡片试运行样本：字符串截 4000；非字符串按 JSON/文本兜底。"""
    if isinstance(value, str):
        return value[:4000]
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)[:4000]
    except (TypeError, ValueError):
        return str(value)[:4000]


def _card_attempts(value: Any) -> int:
    """C4 卡片生成轮次：取整数；坏值按 0 兜底（失败关闭优于 500）。"""
    return _card_int(value)


def _card_int(value: Any) -> int:
    """卡片整数字段（attempts/row_count）：取整数，坏值按 0 兜底。

        与 ``_card_attempts`` 共用一份判据，避免 C4/C8 两处各写一个 int()
        兜底后漂移。
    """
    try:
        return int(value)
    except Exception:  # noqa: BLE001 — 坏 __int__ 不能变成卡片构造期的 500
        return 0


def _bounded_sample_rows(value: Any) -> list[Any]:
    """C8 卡片试运行样本：最多 20 行，递归把字符串截到 500。

    模型/驱动返回的行里可能嵌套 dict/list（JSON 列），只在顶层截长度
    会把卡片撑爆；非列表入参按空列表收敛，坏形状不炸卡。当前递归路径
    上的容器加 ``seen`` 环检测与 8 层深度上限，避免循环 JSON 值爆栈。
    """
    if not isinstance(value, list):
        return []

    def clip(item: Any, seen: set[int], depth: int = 0) -> Any:
        if isinstance(item, str):
            return item[:500]
        if isinstance(item, dict):
            item_id = id(item)
            if item_id in seen or depth >= 8:
                return ""
            seen.add(item_id)
            try:
                return {
                    str(key): clip(val, seen, depth + 1)
                    for key, val in item.items()
                }
            finally:
                seen.remove(item_id)
        if isinstance(item, (list, tuple)):
            item_id = id(item)
            if item_id in seen or depth >= 8:
                return ""
            seen.add(item_id)
            try:
                return [clip(val, seen, depth + 1) for val in item]
            finally:
                seen.remove(item_id)
        if item is None or type(item) in (int, float, bool):
            return item
        # 驱动可能返回 Decimal/datetime/bytes，JSON 列序列化会直接 500。
        # 卡片只做诊断展示，统一压成有界字符串。
        return str(item)[:500]

    return [clip(row, set()) for row in value[:20]]


def _bounded_capture_suggestions(value: Any) -> list[dict[str, str]]:
    """C8 卡片变量建议：只做结构归一，最多 3 条。

        每条须为 dict 且 ``var`` / ``path`` trim 后均为非空字符串；字符串截
        500，坏结构项丢弃。**不按变量名正则或 ``$.rows`` 前缀筛**：合法性
        标注的唯一真源是前端 planCaptureMerge / toSuggestion，后端再筛会让
        「名称无效 / 格式无效」行静默消失。
    """
    if not isinstance(value, list):
        return []
    result: list[dict[str, str]] = []
    for item in value:
        if len(result) >= 3:
            break
        if not isinstance(item, dict):
            continue
        var, path = item.get("var"), item.get("path")
        if not (isinstance(var, str) and isinstance(path, str)):
            continue
        var, path = var.strip(), path.strip()
        if not var or not path:
            continue
        result.append({"var": var[:500], "path": path[:500]})
    return result


async def _form_sql_action(
    session: AsyncSession, user: User, conv, text: str,
    ctx: dict[str, Any], ps: dict[str, Any],
) -> ActionOutcome:
    """C8 表单模式：数据银行操作弹窗的 page_state 为真源。

        与经典 C8 的差别：不要求示例、不查 grant（只生成不落库）、不产出
        C8 apply 用的 ``payload_digest``；显式 id 一律严格回查归属，失败关闭。
        ``plan.args["sql_mode"]`` 只是路由副产物，create/update 一律以
        ``page_state.operation_id`` 是否显式有效为权威（Controller 裁决 9）。
    """
    from app.deps import can_write_project
    from app.models.bank_operation import BankOperation
    from app.models.data_source import DataSource
    from app.models.project import Project

    # 真值判定而非 `is True`：直接调用方给脏值时也失败关闭。
    if ps.get("readonly"):
        return ActionOutcome(None)
    # 页面 project_id 是表单模式真源；类型/正整数与归属都要严判，不回落
    # 到 ctx（坏页面 project_id 必须失败关闭，不能拿托盘项目生成到别处）。
    page_project_id = ps.get("project_id")
    if type(page_project_id) is not int or page_project_id <= 0:
        return ActionOutcome(None)
    project_id = await resolve_visible_project(session, user, page_project_id)
    if project_id is None:
        return ActionOutcome(None)
    project = await session.get(Project, project_id)
    if project is None or not await can_write_project(session, project, user):
        return ActionOutcome(None)

    # 显式披露 id：只查真值，不调用 _c8_target_example（它有「回落默认示例」
    # 语义，与表单模式的失败关闭相反）。卡片 example_id 恒为 null。
    page_api_id, page_example_id = ps.get("api_id"), ps.get("example_id")
    for explicit_id in (page_api_id, page_example_id):
        if explicit_id is not None and (
                type(explicit_id) is not int or explicit_id <= 0):
            return ActionOutcome(None)
    api_path, example_name = None, None
    if page_api_id is not None:
        api = (await session.execute(
            select(Api).where(
                Api.id == page_api_id, Api.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if api is None:
            return ActionOutcome(None)
        api_path = api.path
        if page_example_id is not None:
            ex = (await session.execute(
                select(ApiExample).where(
                    ApiExample.id == page_example_id,
                    ApiExample.api_id == api.id,
                ).limit(1)
            )).scalars().first()
            if ex is None:
                return ActionOutcome(None)
            example_name = ex.name
    elif page_example_id is not None:
        # 只给 example_id 却没有 api_id：无法判定归属，失败关闭。
        return ActionOutcome(None)

    # operation_id 显式给出 → update；缺省 → create；显式无效 → 失败关闭。
    # 绝不调用 _c8_target_operation 的「按名称唯一匹配」回落；
    # plan.args["sql_mode"] 只是预路由副产物，本函数一律不读（裁决 9）。
    raw_op_id = ps.get("operation_id")
    target_op = None
    if raw_op_id is not None:
        if type(raw_op_id) is not int or raw_op_id <= 0:
            return ActionOutcome(None)
        target_op = await session.get(BankOperation, raw_op_id)
        if target_op is None or target_op.project_id != project_id:
            return ActionOutcome(None)
    sql_mode = "update" if target_op is not None else "create"

    current_sql = ps.get("current_sql")
    if not isinstance(current_sql, str):
        current_sql = ""
    before_sql = current_sql
    if sql_mode == "update" and not before_sql:
        before_sql = target_op.sql_text or ""
    # 表单模式卡片的操作名取页面缓冲区（未保存的改名也要与用户所见一致）；
    # 页面没给名字时 update 退回操作现名，create 退回用户原话。
    page_name = ps.get("name")
    op_name = (page_name if isinstance(page_name, str) else "").strip()
    if not op_name and sql_mode == "update":
        op_name = target_op.name or ""

    # 数据源：显式 id 严格回查；缺省时 update 用操作绑定源，create 用项目
    # 内唯一可用源。两条都过 _c8_datasource_usable（内含项目级准入）。
    raw_ds_id = ps.get("datasource_id")
    datasource = None
    if raw_ds_id is not None:
        if type(raw_ds_id) is not int or raw_ds_id <= 0:
            return ActionOutcome(None)
        candidate = await session.get(DataSource, raw_ds_id)
        if (candidate is None or candidate.project_id != project_id
                or not await _c8_datasource_usable(session, project, candidate)):
            return ActionOutcome(None)
        datasource = candidate
    elif sql_mode == "update":
        bound_id = target_op.datasource_id
        if type(bound_id) is int and bound_id > 0:
            bound = await session.get(DataSource, bound_id)
            if (bound is not None and bound.project_id == project_id
                    and await _c8_datasource_usable(session, project, bound)):
                datasource = bound
    else:
        datasource = await _c8_datasource(session, project)
    if datasource is None:
        return ActionOutcome(None)

    # 请求级 generation_hint 只拼进 intent（C8 专用标签），不写 current_sql、
    # 不进试运行入参、不落库。经典 C8 不走这段，字段形状保持不变。
    intent = text
    hint = ctx.get("_generation_hint")
    if isinstance(hint, str) and hint.strip():
        intent = intent + "\n\n【补充示例 / 上下文】\n" + hint

    from app.services.ai_assist import generate_sql, get_usage_total, reset_usage_total

    # generate_sql 内部会 commit 释放连接，之后 ORM 可能过期——先取局部量。
    project_name = project.name
    ds_id, ds_name = datasource.id, datasource.name
    op_id = target_op.id if target_op is not None else None
    page_token = ps.get("page_token")
    # 请求级载荷可能被模型回显到生成回复、解析错误与日志里。生成期间登记
    # 完整原文片段，让 log_safe/_log_excerpt/错误预览统一替换；finally 清掉，
    # 不能把本轮片段泄漏到同 worker 的下一次请求。
    sensitive = [before_sql]
    if isinstance(hint, str):
        sensitive.append(hint)
    set_request_sensitive_tokens(sensitive, tokenize=True)
    reset_usage_total()
    try:
        result = await generate_sql(
            session, datasource, intent=intent, user=user,
            current_sql=before_sql or None,
            preferred_config_id=getattr(conv, "selected_config_id", None),
        )
    except Exception as exc:  # noqa: BLE001 — 生成层错误一律降级为手册
        # 请求级 generation_hint / current_sql 不能随异常原文进日志或 meta；
        # 表单模式只记异常类型，给用户的降级说明也固定，不带任何原文。
        logger.warning(
            "C8 表单模式生成失败，回落手册：type=%s", type(exc).__name__,
        )
        return ActionOutcome(
            None, FORM_MODE_FAILURE_NOTICE,
            get_usage_total(), project_id, FORM_MODE_FAILURE_NOTICE,
        )
    finally:
        clear_request_sensitive_tokens()
    usage = get_usage_total()
    sql = str((result or {}).get("sql") or "").strip()
    if not sql:
        # result.error 来自模型/引擎层，即使已在生成层掩码也不再回显原文：
        # 固定说明既覆盖抛异常，也覆盖「无 SQL，仅返回 error」的全部出口。
        logger.warning(
            "C8 表单模式生成失败，回落手册：type=%s", "empty_sql",
        )
        return ActionOutcome(
            None, FORM_MODE_FAILURE_NOTICE,
            usage, project_id, FORM_MODE_FAILURE_NOTICE,
        )
    return ActionOutcome({
        "kind": "diff",
        "capability": "sql",
        "payload_kind": "sql",
        "action": sql_mode,
        "project_id": project_id,
        "project_name": project_name,
        "api_path": api_path,
        "example_name": example_name,
        "datasource_name": ds_name,
        "example_id": None,
        "operation_id": op_id,
        "datasource_id": ds_id,
        "name": op_name or (text.strip()[:50] or "AI 生成的 SQL 操作"),
        "before": before_sql,
        "after": sql,
        "explain": (result or {}).get("explain"),
        "run_ok": (result or {}).get("run_ok"),
        "apply_target": "bank_op",
        "page_token": page_token if isinstance(page_token, str) else "",
        "sample_rows": _bounded_sample_rows((result or {}).get("sample_rows")),
        "row_count": _card_int((result or {}).get("row_count")),
        "capture_suggestions": _bounded_capture_suggestions(
            (result or {}).get("capture_suggestions")),
        "attempts": _card_int((result or {}).get("attempts")),
    }, usage=usage, project_id=project_id)


async def _template_action(
    session: AsyncSession, user: User, conv, plan, text: str,
    ctx: dict[str, Any], locale: str = "zh-CN",
    history: list[dict[str, str]] | None = None,
) -> ActionOutcome:
    """C4 接线：生成响应模板并给出可确认的 diff 卡。

        前提顺序（任一缺 → None 回落手册，不猜）：
        1. 上下文 project_id 收敛成「用户真的看得见的项目」；
        2. 当前身份对该项目有写权限——授权行不随角色降级失效；
        3. ``api_id`` 定位到唯一示例（多示例取最早，其余留给后续交互）；
        4. 未授权 → **只发 grant 卡**，不白跑模型（授权键 response_template/update，
           与 ``preview_template_apply`` 同口径——C4 一律 update）；
        5. 已授权 → 调 service 层 ``assist()`` 生成。

        统一入口 ``ctx["_page_state"]`` 是示例编辑器状态时，页面为真源
        只读页面直接拒绝；显式 api / example 必须回查归属，不符即失败关闭；正文、
        格式、选区、变量覆盖 DB 默认值；卡片额外带页面绑定与诊断字段。

        不复用旧模板助手路由：那条路径会新建 ``kind="template"`` 的 AIConversation，
        把助手会话与模板助手会话搅在一起。
    """
    from pydantic import ValidationError

    from app.deps import can_write_project
    from app.models.project import Project
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.page_state import (
        ExampleEditorPageState, sample_vars_for_prompt,
    )
    from app.services.ai_assistant.v1_shutdown import generation_allowed

    # 域 3 生成门：工作台关闭 V1 生成时不出 C4 卡（回落手册）。
    # fallback 仍允许生成，写门在 preview/签票/apply/undo 各自拦。
    if not await generation_allowed(session, "workbench"):
        return ActionOutcome(None)

    # 统一入口 ctx["_page_state"] 是 parse_page_state(...).state 的
    # model_dump() dict（/stream 入口已解析），这里一律按 dict 取值。只认
    # 示例编辑器；bank_op 的 page_state 归 C8，不影响经典 C4。
    ps = ctx.get("_page_state")
    if not (isinstance(ps, dict) and ps.get("kind") == "example_editor"):
        ps = None
    sample_vars: dict[str, dict[str, str]] | None = None
    if ps is not None:
        # 只读页面不生成。路由层已不让页面先验升级意图，这里是第二道闸：
        # 消息本身明确要求生成时也会走到 _template_action。
        if ps.get("readonly"):
            return ActionOutcome(None)
        try:
            sample_vars = sample_vars_for_prompt(
                ExampleEditorPageState.model_validate(ps))
        except ValidationError as exc:
            # 只记录异常类型/字段名，不带 current_body 或异常原文里的值。
            fields = sorted({str(err.get("loc", ("?",))[0])
                             for err in exc.errors()})
            logger.warning(
                "C4 page_state 校验失败，失败关闭：type=%s fields=%s",
                type(exc).__name__, ",".join(fields) or "?",
            )
            return ActionOutcome(None)
        except Exception as exc:  # noqa: BLE001 — 生成样本变量的意外不能打成 500
            # 保留兜底：直接调用 _template_action 时，非 Pydantic 异常同样
            # 回落手册；日志只留异常类型与字段名，绝不回显页面正文/异常值。
            logger.warning(
                "C4 sample_vars_for_prompt 异常，失败关闭：type=%s field=sample_vars",
                type(exc).__name__,
            )
            return ActionOutcome(None)

    # 页面状态里的 project_id 与 routing_ctx 合并后的值同源；直接调用
    # _template_action 时也能只靠 page_state 定位。
    project_id = await resolve_visible_project(
        session, user,
        ps.get("project_id") if ps is not None else ctx.get("project_id"),
    )
    if project_id is None:
        return ActionOutcome(None)
    project = await session.get(Project, project_id)
    if project is None:
        return ActionOutcome(None)
    if not await can_write_project(session, project, user):
        return ActionOutcome(None)

    # page_state 的 api_id / example_id 优先于托盘/历史目标。
    # 显式 id 必须回查归属：不存在、不属于项目/接口一律失败关闭，不回落
    # 其它目标（用户正在编辑的对象不能被替换）。
    page_api_id = ps.get("api_id") if ps is not None else None
    page_example_id = ps.get("example_id") if ps is not None else None
    for explicit_id in (page_api_id, page_example_id):
        if explicit_id is not None and (
                type(explicit_id) is not int or explicit_id <= 0):
            return ActionOutcome(None)
    api_lookup_id = (
        page_api_id if page_api_id is not None else ctx.get("api_id"))
    if page_example_id is not None:
        found = await _c8_target_example(session, api_lookup_id, project_id)
        if found is None:
            return ActionOutcome(None)
        api, _default_ex = found
        explicit = (await session.execute(
            select(ApiExample).where(
                ApiExample.id == page_example_id,
                ApiExample.api_id == api.id,
            ).limit(1)
        )).scalars().first()
        if explicit is None:
            return ActionOutcome(None)
        ex = explicit
    else:
        found = await _c8_target_example(
            session, api_lookup_id, project_id,
            example_id=_selection_or_target_example_id(ctx),
        )
        if found is None:
            return ActionOutcome(None)
        api, ex = found

    granted = await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=project_id, capability="response_template", action="update",
    )
    if not granted:
        return ActionOutcome({
            "kind": "grant",
            "capability": "response_template",
            "action": "update",
            "project_id": project_id,
            "example_id": ex.id,
        })

    # assist() 内部会 commit 释放连接（LLM 长调用不占池），之后 ORM 对象
    # 可能过期——先把卡片要用的值取成局部量，避免 commit 后 lazy load。
    # 有 page_state 时 before 取未保存的编辑器缓冲区（diff 必须与
    # 用户所见一致），mode 跟随页面声明的 json/text。
    before_body = ex.response_body
    generation_mode = "json"
    if ps is not None:
        raw_body = ps.get("current_body")
        before_body = raw_body if isinstance(raw_body, str) else ""
        raw_mode = ps.get("response_format")
        generation_mode = raw_mode if raw_mode in ("json", "text") else "json"
    example_id, example_name = ex.id, ex.name
    api_method, api_path = api.method, api.path
    project_name = project.name

    from app.services.ai_assist import assist, get_usage_total, reset_usage_total

    # 追问句本身常不含「改什么」（「你可以替我修改吗」「再丰富一点」）。
    # 只把当前句交给模型等于让它自由发挥；附上最近两轮往返，让「继续改」
    # 有上下文。只对追问路径注入（history 非空），明确的模板指令不额外
    # 携带历史，避免无谓的 token。
    intent = text
    if history:
        snippets = [
            f"{'用户' if item.get('role') == 'user' else '助手'}："
            f"{(item.get('content') or '').strip()[:500]}"
            for item in history[-4:]
            if item.get("role") in ("user", "assistant")
            and (item.get("content") or "").strip()
        ]
        if snippets:
            intent = (
                f"{text}\n\n"
                "（以下是本会话最近的对话，用来理解这次要改什么；"
                "只提取需求，不要把助手的历史回答当成模板内容。）\n"
                + "\n".join(snippets)
            )
    # 参考 bundle 注入——托盘里除目标外的可见 api 条目摘要（方法+路径）
    # 并入 intent。「参考 A 改 B」场景下生成层必须能看到 A 的内容，不只靠模型猜。
    bundle = ctx.get("context_bundle") or {}
    target_id = ctx.get("api_id")
    ref_lines = []
    for entry in bundle.get("items") or []:
        if (entry.get("kind") != "api" or entry.get("missing")
                or entry.get("bundle") is None):
            continue
        raw = next((
            it for it in (ctx.get("_raw_items") or [])
            if it.get("client_id") == entry.get("client_id")
        ), None)
        entry_api_id = raw.get("id") if raw else None
        if entry_api_id == target_id:
            continue
        info = entry["bundle"]
        ref_lines.append(
            f"- {info.get('method')} {info.get('path')}（{info.get('name')}）"
        )
    if ref_lines:
        intent = (
            intent
            + "\n\n（用户在上下文里附带了以下其他接口，若本句提到「参考/像/"
            "照着」某个接口，参照它们的写法：）\n"
            + "\n".join(ref_lines)
        )

    # 选区锚点：用户在响应模板里选中了一段，要求生成
    # 尽量只改选中区域。选区只收窄指令，不做服务端局部替换（宽松生成 +
    # 选区外变更检测已裁决）。
    # page_state 的选区优先于托盘 bundle；两者是同一条锚点，
    # 只取一条路径，避免同一段选区被拼两次。
    sel = None
    if ps is not None:
        page_sel = ps.get("selection")
        if (isinstance(page_sel, dict)
                and isinstance(page_sel.get("text"), str) and page_sel["text"]):
            sel = page_sel
    if sel is None:
        sel = (ctx.get("context_bundle") or {}).get("selection")
    if isinstance(sel, dict) and isinstance(sel.get("text"), str) and sel["text"]:
        intent = (
            intent
            + f"\n\n（用户在响应模板中选中了以下内容，本次修改尽量只改选中区域：\n"
              f"{sel['text'][:2000]}）"
        )

    # 生成前补充示例只进提示词，不写入 current_template / sample_vars。
    # generation_hint 在 /stream 入口已截到 4000；空白视为未提供。
    hint = ctx.get("_generation_hint")
    if isinstance(hint, str) and hint.strip():
        intent = (
            intent
            + "\n\n【补充示例（仅作结构与上下文参考，不要原样返回）】\n"
            + hint
        )

    # 累计口径只覆盖「本次生成」：先清零，避免把上一轮/上一条
    # 对话的 token 算进这张卡。
    # 请求级载荷（页面缓冲区 / 补充示例 / 选区 / 变量值）可能被模型回显到
    # 生成回复、解析错误与日志里。生成期间登记完整原文片段，让 log_safe /
    # 错误预览统一替换；finally 清掉，不能把本轮片段泄漏到同 worker 的
    # 下一次请求。与 C8 表单模式同一机制，不另写替换器。
    # assist() 的提示词只带 current_template[:8000]：正文更长时模型可见的是
    # 截断前缀，既不等于完整串，tokenize 也产不出 CJK 词元——必须同口径
    # 另登记前缀。短正文时 dict.fromkeys 去重，不会多登记一次。
    sensitive: list[str] = [before_body, before_body[:8000]]
    if isinstance(hint, str) and hint.strip():
        sensitive.append(hint)
    if isinstance(sel, dict) and isinstance(sel.get("text"), str):
        sensitive.append(sel["text"])
    for fields in (sample_vars or {}).values():
        if isinstance(fields, dict):
            sensitive.extend(v for v in fields.values() if isinstance(v, str))
    set_request_sensitive_tokens(sensitive, tokenize=True)
    reset_usage_total()
    try:
        try:
            result = await assist(
                session, project_id,
                intent=intent,
                mode=generation_mode,
                context={
                    "method": api_method, "path": api_path,
                    "query": {}, "headers": {}, "body": None, "path_params": {},
                },
                current_template=before_body,
                sample_vars=sample_vars,
                ui_lang="en" if str(locale).lower().startswith("en") else "zh",
                user=user,
                # 项目链为空时沿用会话里选中的个人模型（与主链路同口径）。
                preferred_config_id=getattr(conv, "selected_config_id", None),
            )
        except Exception as exc:  # noqa: BLE001 — 生成层异常一律降级到手册
            # 与 C8 同口径：assist 抛非 AppError 时不能把整轮打成 500。
            logger.warning("C4 生成失败，回落手册：%s", redacted_excerpt(exc))
            # token 仍生效时先掩码再作为 failure：notice/meta 会直接拼接它。
            return ActionOutcome(
                None, mask_request_sensitive(str(exc)),
                get_usage_total(), project_id,
            )
        usage = get_usage_total()
        template = result.get("template") or ""
        if not template:
            # 生成失败（模型 / 解析 / 试运行全挂）：不造一张空 diff 卡让用户
            # 确认，回手册让 assist 的可读错误自己浮上来。
            reason = str(result.get("error") or "模型未产出可用模板")
            return ActionOutcome(
                None, mask_request_sensitive(reason), usage, project_id,
            )
    finally:
        clear_request_sensitive_tokens()
    # 选区外变更检测——检测失败不炸卡，空列表兜底。
    from app.services.ai_assistant.selection_diff import outside_changes
    try:
        detected = outside_changes(before_body, template, sel)
    except Exception as exc:  # noqa: BLE001 — 检测是提示性功能
        logger.warning("选区外变更检测失败：%s", redacted_excerpt(exc))
        detected = []
    card = {
        "kind": "diff",
        "capability": "response_template",
        "action": "update",
        "payload_kind": "response_body",
        "project_id": project_id,
        "project_name": project_name,
        "api_path": f"{api_method} {api_path}",
        "example_id": example_id,
        "example_name": example_name,
        "before": before_body,
        "after": template,
        "explain": result.get("explain") or "",
        "render_ok": result.get("render_ok"),
        # render_state 三态：deferred 不得显示为完整成功；
        # render_ok 仅兼容保留，前端后续按 render_state 展示。
        "render_state": result.get("render_state"),
        "outside_changes": detected,
    }
    if ps is not None:
        # 页面绑定字段。前端据此把 after 写回编辑器缓冲区（未保存），
        # page_token 用于同一实体的多实例消歧；诊断字段有界，避免卡片撑爆。
        page_token = ps.get("page_token")
        card.update({
            "apply_target": "example_editor",
            # 的 cardIdentity 严格比对实体 id：卡片缺 api_id 会被
            # 前端读成 null，与提供方有值的 api_id 判为不匹配、写回按钮全禁用。
            "api_id": api.id,
            "page_token": page_token if isinstance(page_token, str) else "",
            "syntax_notes": _bounded_syntax_notes(result.get("syntax_notes")),
            "sample_output": _bounded_sample_output(result.get("sample_output")),
            "attempts": _card_attempts(result.get("attempts")),
        })
    return ActionOutcome(card, usage=usage, project_id=project_id)


async def _pre_steps_action(
    session: AsyncSession, user: User, conv, plan, text: str,
    ctx: dict[str, Any], locale: str = "zh-CN",
) -> ActionOutcome:
    """C5 接线：从本项目已有数据银行操作里挑并排序前置步骤，出 diff 卡。

        前提顺序（任一缺 → None 回落手册，不猜）：
        1. 上下文 project_id 收敛成用户真的看得见的项目；
        2. 当前身份有写权限；
        3. ``api_id`` 定位到唯一示例；
        4. **项目里有可用操作**——没有候选就不调模型（不白跑，也不给空卡）；
        5. 未授权 → 只发 grant 卡（授权键 pre_steps/update，与
           ``preview_template_apply`` 同口径）；
        6. 已授权 → 生成；**落卡前再归一一次**（op_id 必须回查本项目真值）。

        与 C4 的差别：这里模型不是自由生成，而是「从清单里选 id + 排序」。
        因此生成物必须过白名单校验——模型编造的 op_id 一律不落卡。
    """
    from sqlalchemy import select as _select

    from app.deps import can_write_project
    from app.errors import AppError
    from app.models.bank_operation import BankOperation
    from app.models.project import Project
    from app.services.ai_assist import (
        _format_op_catalog, _normalize_pre_steps, generate_pre_steps,
        get_usage_total, reset_usage_total,
    )
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.v1_shutdown import generation_allowed

    # 域 5 生成门：前后置步骤关闭 V1 生成时不出 C5 卡（回落手册）。
    # fallback 仍允许生成，写门在 preview/签票/apply/undo 各自拦。
    if not await generation_allowed(session, "steps"):
        return ActionOutcome(None)

    project_id = await resolve_visible_project(
        session, user, ctx.get("project_id"))
    if project_id is None:
        return ActionOutcome(None)
    project = await session.get(Project, project_id)
    if project is None:
        return ActionOutcome(None)
    if not await can_write_project(session, project, user):
        return ActionOutcome(None)
    found = await _c8_target_example(session, ctx.get("api_id"), project_id)
    if found is None:
        return ActionOutcome(None)
    api, ex = found

    ops = (await session.execute(
        _select(BankOperation)
        .where(BankOperation.project_id == project_id)
        .order_by(BankOperation.id)
    )).scalars().all()
    if not ops:
        # 没有候选操作：没有可选项就不猜，也不浪费一次模型调用。
        return ActionOutcome(None)
    allowed_ids = {op.id for op in ops}
    catalog = _format_op_catalog(list(ops))
    # 披露用：op_id → 名字。卡片上只给裸数字等于没披露（C4/C8 同口径，
    # ）——用户无法核对「7 是不是查订单」。必须在 commit 前取，
    # generate_pre_steps 内部会 commit 让 ORM 过期。
    step_names = {op.id: (op.name or "") for op in ops}

    granted = await check_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=project_id, capability="pre_steps", action="update",
    )
    if not granted:
        return ActionOutcome({
            "kind": "grant",
            "capability": "pre_steps",
            "action": "update",
            "project_id": project_id,
            "example_id": ex.id,
        })

    # generate_pre_steps 内部会 commit 释放连接，之后 ORM 对象可能过期——
    # 先取成局部量（与 C4 同一个坑）。
    before_steps = list(ex.pre_steps or [])
    example_id, example_name = ex.id, ex.name
    api_method, api_path = api.method, api.path
    project_name = project.name

    # 累计口径只覆盖本次生成
    reset_usage_total()
    try:
        result = await generate_pre_steps(
            session, project_id,
            intent=text,
            allowed_ids=allowed_ids,
            catalog=catalog,
            current_steps=before_steps,
            target=f"{api_method} {api_path}｜示例 {example_name}",
            ui_lang="en" if str(locale).lower().startswith("en") else "zh",
            user=user,
            # 项目链为空时沿用会话里选中的个人模型（与主链路同口径）。
            preferred_config_id=getattr(conv, "selected_config_id", None),
        )
    except Exception as exc:  # noqa: BLE001 — 生成层异常一律降级到手册
        # 与 C8 同口径：模型/解析层的意外不能把整轮打成 500。C4/C5 此前
        # 都没有这层兜底，一个非 AppError 就能穿透到 SSE。
        logger.warning("C5 生成失败，回落手册：%s", redacted_excerpt(exc))
        # 模型可能已经调过（多轮回喂）——失败也入账，并说明为什么降级。
        return ActionOutcome(None, str(exc), get_usage_total(), project_id)
    usage = get_usage_total()
    # 落卡前最后一道门：模型输出是 untrusted 的，op_id 必须回查本项目真值。
    # 与 generate_pre_steps 内部共用同一个纯函数（判据单一入口），
    # 但这里不能省——测试桩/将来的新调用方都绕过第一道。
    try:
        steps = _normalize_pre_steps(result.get("steps") or [], allowed_ids)
    except AppError:
        logger.warning(
            "C5 生成结果未通过 op_id 白名单，不落卡：project_id=%s example_id=%s",
            project_id, ex.id,
        )
        return ActionOutcome(
            None, "模型给出的操作不在本项目可用清单里，未生成卡片", usage,
            project_id)
    if not steps:
        # 空清单不当作「清空前置步骤」——那是删除能力，不是生成能力。
        return ActionOutcome(
            None, str(result.get("error") or "模型未产出可用的前置步骤"), usage,
            project_id)
    return ActionOutcome({
        "kind": "diff",
        "capability": "pre_steps",
        "action": "update",
        "payload_kind": "pre_steps",
        "project_id": project_id,
        "project_name": project_name,
        "api_path": f"{api_method} {api_path}",
        "example_id": example_id,
        "example_name": example_name,
        "before": json.dumps(before_steps, ensure_ascii=False, indent=2),
        "after": json.dumps(steps, ensure_ascii=False, indent=2),
        # 确认清单的可读形态：顺序即执行顺序，名字让用户能核对。
        "steps_detail": [
            {"op_id": s["op_id"], "name": step_names.get(s["op_id"], ""),
             "required": s.get("required", True)}
            for s in steps
        ],
        "explain": result.get("explain") or "",
    }, usage=usage, project_id=project_id)


async def _delete_action(
    session: AsyncSession,
    user: User,
    conv,
    plan,
    ctx: dict[str, Any],
) -> dict[str, Any] | None:
    """C7 delete 卡：关键词定位目标（唯一匹配），卡片带目标清单 + 摘要。"""
    from app.models.api import Api
    from app.models.bank_variable import BankVariable
    from app.models.project import Project
    from app.services.ai_assistant.v1_shutdown import delete_generation_allowed

    keyword = (plan.args.get("keyword") or "").strip()
    obj_type = plan.args.get("object_type")
    if not keyword or obj_type is None:
        return None
    # 定位先收敛到「用户可见」的项目集：ctx.project_id 是前端
    # 随手传的，不可信——project 分支全库按 code 查会把他人的项目组装成
    # delete 卡（泄露 id/name），变量/接口分支未校验的 project_id 可用来
    # 探测他人项目里「是否存在名为 X 的资产」。收敛不到可见项目 → 无卡。
    from app.services.ai_assistant.query import resolve_visible_project

    project_id = await resolve_visible_project(
        session, user, ctx.get("project_id"),
    )
    targets: list[dict[str, Any]] = []
    if obj_type == "project":
        # project 定位只搜**用户拥有的**项目（与删除口径 require_owner
        # 同源，C-2）：别人的项目连卡都不给，不泄露存在性。
        rows = (await session.execute(
            select(Project).where(
                Project.code == keyword, Project.owner_id == user.id,
            ).limit(2)
        )).scalars().all()
        if len(rows) != 1:
            return None
        targets = [{"id": rows[0].id, "type": "project", "name": rows[0].name}]
    elif obj_type == "bank_variable":
        if project_id is None:
            return None
        rows = (await session.execute(
            select(BankVariable).where(
                BankVariable.project_id == project_id,
                BankVariable.name == keyword,
            ).limit(2)
        )).scalars().all()
        if len(rows) != 1:
            return None
        targets = [{"id": rows[0].id, "type": "bank_variable", "name": rows[0].name}]
    elif obj_type == "api":
        if project_id is None:
            return None
        rows = (await session.execute(
            select(Api).where(
                Api.project_id == project_id,
                Api.path == keyword,
            ).limit(2)
        )).scalars().all()
        if len(rows) != 1:
            return None
        targets = [{"id": rows[0].id, "type": "api", "name": rows[0].path}]
    else:
        return None
    # 域 2 生成门：按目标所属域逐个判（D1），任一域关闭 V1 生成
    # → 不出卡（回落手册）。写门在 preview/confirm-token/apply 各自再拦。
    if not await delete_generation_allowed(session, targets):
        return None
    # project 类型的卡回填目标项目 id 作 project_id：preview/apply 端点拿它
    # load_project_or_404 + owner 校验（无它前端传 0 → 404 死路）。
    card_project_id = (targets[0]["id"] if obj_type == "project"
                       else project_id)
    return {
        "kind": "delete",
        "capability": "delete",
        "action": "delete",
        "target_type": obj_type,
        "targets": targets,
        "project_id": card_project_id,
    }


async def run_assistant_turn(
    session: AsyncSession,
    user: User,
    *,
    conversation_id: int | None,
    message: str,
    locale: str,
    context: dict[str, Any] | None = None,
    selected_config_id: int | None = None,
    selected_config_provided: bool = False,
    target_api_id: int | None = None,
    target_example_id: int | None = None,
    context_bundle: dict[str, Any] | None = None,
    raw_items: list[dict[str, Any]] | None = None,
    image_ids: list[int] | None = None,
    page_state: dict[str, Any] | None = None,
    generation_hint: str | None = None,
    permissions: UserAIPermissions | None = None,
) -> AssistantTurn:
    ctx = dict(context or {})
    # 统一入口 页面状态与生成补充说明是派生态，只供路由与动作分支
    # （C4/C8）消费。落库前由 ctx_for_persist 剔除，绝不进入消息上下文。
    if page_state is not None:
        ctx["_page_state"] = page_state
    if generation_hint is not None:
        ctx["_generation_hint"] = generation_hint
    # 总开关：上传完成后、管理员关闭开关的窄窗口里，已上传图片也不能经
    # 旧前端或绕过 DOM 的调用绑定到本条消息。必须早于会话创建/绑图。
    from app.services.ai_image_gate import reject_current_images_if_disabled
    await reject_current_images_if_disabled(session, image_ids)
    # 显式目标门 + bundle 注入：派生数据放 ctx 供路由/写动作使用，
    # 但**剥离后再持久化**（AIMessage.context 只存白名单上下文）。
    if target_api_id is not None:
        ctx["target_api_id"] = target_api_id
    if target_example_id is not None:
        ctx["target_example_id"] = target_example_id
    if context_bundle is not None:
        ctx["context_bundle"] = context_bundle
        # 选区 id 提出来供 C4 的示例定位（_selection_or_target_example_id）
        sel = context_bundle.get("selection")
        if isinstance(sel, dict) and type(sel.get("example_id")) is int:
            ctx["selection_example_id"] = sel["example_id"]
    if raw_items:
        ctx["_raw_items"] = raw_items
    ctx_for_persist = {
        k: v for k, v in ctx.items()
        if k not in ("target_api_id", "target_example_id", "context_bundle",
                     "_raw_items", "selection_example_id",
                     # 统一入口 页面状态与生成补充说明只供本轮路由 /
                     # 动作消费，消息上下文里不留任何副本（含 hint 原文）。
                     "_page_state", "_generation_hint")
    }
    text = message or ""

    if conversation_id is None:
        conv = await create_global_conversation(
            session, user_id=user.id, title=text.strip()[:TITLE_LIMIT],
            selected_config_id=selected_config_id,
        )
    else:
        conv = await get_owned_conversation(
            session, conversation_id=conversation_id, user_id=user.id,
        )
        if selected_config_provided:
            conv.selected_config_id = selected_config_id
            await session.commit()

    requested_image_ids = [int(i) for i in (image_ids or [])]
    # 修复轮 B：视觉门必须在任何持久化之前。这里先用全局链快速挡掉
    # 「明确不支持视觉」的配置；按动作目标解析出的 settings 若也不支持，
    # 下方的精确门会 rollback 掉本事务里的用户消息与图片绑定。
    if requested_image_ids:
        early_settings = await resolve_ai_settings(
            session, None, user=user,
            preferred_config_id=conv.selected_config_id,
        )
        if early_settings is None or not getattr(early_settings, "supports_vision", False):
            raise AppError(
                ErrorCode.VISION_UNSUPPORTED,
                "当前模型不支持图片输入，请换用支持视觉的模型或移除图片",
                key="errors.ai.visionUnsupported",
            )
    current = AIMessage(
        conversation_id=conv.id, role="user",
        content=text[:MESSAGE_LIMIT], context=ctx_for_persist or None,
    )
    # R2-3：带图时用户消息与图片绑定都推迟到最终 plan 定稿之后。重判
    # 历史只需要 before_id=None（此刻 session 里没有当前消息）。
    # 统一入口 页面 hints 并入路由上下文（页面显式目标优先于托盘），
    # 但只存在于 routing_ctx——ctx 本身不追加这些键，持久化口径不受影响。
    page_hints = page_state_hints(page_state)
    routing_ctx = {**ctx, **page_hints}
    plan = plan_capability_with_page(
        text, routing_ctx, page_state=page_hints,
    )
    # 手册问答是「没有命中任何能力」的兜底，不代表用户真的在问知识。
    # 先取一次本会话往来再判一次：C4 追问（「你可以替我修改吗」）要靠
    # 历史补目标，否则会被问句门排掉、回一句「我不能直接改」。
    # 取到的历史复用给下面的提示词构建，不重复查库。
    turn_history: list[dict[str, str]] | None = None
    # 只有「手册兜底重判为 C4」的追问才把历史带进生成提示词：明确指令
    # （「帮我生成响应模板」）不需要，额外的上下文只是白花 token。
    followup_history: list[dict[str, str]] | None = None
    if plan.capability == "manual_answer":
        turn_history = await _recent_history(session, conv.id, before_id=None)
        if turn_history:
            # 显式目标门——上一轮 V2 建过模板**不再**自动恢复目标
            # （_recent_template_target 的调用点已删，函数留给 V2 内部）。
            # 「你可以替我修改吗」这类追问在无 target_api_id 时回手册引导
            # 用户先把接口加进托盘再点「添加上下文」——宁可多一步，不猜接口
            plan = plan_capability_with_page(
                text, routing_ctx, history=turn_history,
                page_state=page_hints,
            )
            if plan.capability == "generate_template":
                followup_history = turn_history
    # R2-3：最终 plan 定稿后（含 manual_answer → generate_template 重判）再
    # 统一挡掉所有不调模型/走动作卡的能力。此时图片已绑定在同一事务里，
    # rollback 后 400 不留消息与绑定；早门只覆盖未重判的 plan 会漏图。
    if requested_image_ids and plan.capability in (
        "navigate", "create_project", "delete_targets",
        "generate_template", "generate_pre_steps", "generate_sql",
    ):
        await session.rollback()
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前操作不支持附带图片，请移除图片后再发送",
            key="errors.ai.imageInvalid",
        )
    # 最终 plan 通过带图判据后才落用户消息并绑定图片（同一事务）
    session.add(current)
    await session.flush()
    if requested_image_ids:
        try:
            await bind_images(
                session,
                user_id=user.id,
                image_ids=requested_image_ids,
                conversation_id=conv.id,
                message_row=current,
                per_message_max=await get_int_setting(
                    session, "ai_image_per_message_max",
                    DEFAULT_IMAGE_PER_MESSAGE_MAX,
                ),
            )
        except ValueError:
            await session.rollback()
            raise
    await session.commit()
    await session.refresh(current)
    # 统一入口 服务端权限强制层。必须在任何动作分支（_write_action /
    # _delete_action / _sql_action）之前判定——这些分支才会调模型、连数据源
    # 读表结构或写动作卡；拒绝时只落一条固定人工步骤回答，不生成动作、
    # 不读数据源，也不把 page_state / generation_hint 写进 prompt / meta。
    denied_action = action_for_capability(plan.capability)
    denied = (
        missing_actions(permissions, [denied_action])
        if denied_action is not None else []
    )
    if denied:
        answer = permission_denied_message(denied, locale=locale)
        await _persist(
            session, conv, answer=answer,
            meta={"permission_denied": denied},
        )
        return AssistantTurn(
            conversation_id=conv.id, answer=answer,
            permission_denied=denied,
        )
    if plan.capability == "refuse":
        # 固定边界回答：不检索手册、不调模型、不携带 citations，避免
        # 拒绝后继续展示无关小节或能力建议。
        answer = _scope_boundary_answer(locale)
        await _persist(session, conv, answer=answer, meta={"boundary": True})
        return AssistantTurn(conversation_id=conv.id, answer=answer)
    if plan.capability == "capability_overview":
        # 能力总览是确定性回答：手册 23.1 的能力清单 + 权限快照。
        # 不调模型、不设 citations——模型按手册小节写会把「依据 23.1」
        # 带进正文，检索到的无关小节也会全部变成参考手册 chip。
        overview_section = await _manual_section("ai-assistant-capability", locale)
        if overview_section is not None:
            answer = _capability_overview_answer(
                overview_section, permissions, locale=locale,
            )
            await _persist(
                session, conv, answer=answer,
                meta={"capability_overview": True},
            )
            return AssistantTurn(conversation_id=conv.id, answer=answer)
        # 手册缺节时退回普通手册问答，不把能力问题变成空回答。
        plan = Plan("manual_answer", {"query": text})
    sections = []
    query_result: list[dict[str, Any]] | None = None
    diagnosis_result: dict[str, Any] | None = None
    navigate: dict[str, Any] | None = None
    target_project_id: int | None = None
    # 生成类动作降级时给用户的说明。默认 None = 没有降级。
    notice: str | None = None

    if plan.capability == "manual_answer":
        sections = await _manual_sections(plan.args.get("query", text), locale)
    elif plan.capability == "query_projects":
        query_result = await query_projects(
            session, user, plan.args.get("keyword", text),
        )
    elif plan.capability == "query_apis":
        # context.project_id 由前端随手给，不可信：先收敛成「用户真的看得见
        # 的项目」，再拿它解析 AI 配置与记用量。否则任何登录用户传一个别人
        # 的 project_id，就能用该项目自己的 Key 跑模型，成本记进别人的账。
        target_project_id = await resolve_visible_project(
            session, user, plan.args.get("project_id"),
        )
        # 按名字解析只影响**查谁**，不影响**用谁的 Key**：在项目列表页问
        # 「订单中心的接口」仍是全局动作（spec D19：配置跟着动作目标走）。
        # 若拿解析出的项目去解析 AI 配置，用户没有该项目的 AI 授权时连问
        # 都不能问了，而他要的只是一份接口清单。
        lookup_project_id = target_project_id
        api_keyword = plan.args.get("keyword", text)
        if lookup_project_id is None:
            # 没有项目上下文（最常见：在项目列表页打开悬浮球）→ 按消息里的
            # 项目名找唯一匹配；零个或多个都不猜，交给模型说「请到项目页问」。
            lookup_project_id = await match_visible_project(
                session, user, api_keyword,
            )
            # 这个关键词已经用于定位项目，不能再拿去过滤接口：「订单中心」
            # 匹配不到该项目里的「订单列表」，会把查到的结果又清空。
            api_keyword = ""
        query_result = await query_apis(
            session, user, lookup_project_id, api_keyword,
        )
    elif plan.capability == "query_call_logs":
        # 平台调用日志诊断：默认跨全部可见项目。只有用户明确说「这个项目 /
        # 这个接口」时，diagnose 才读 routing_ctx 并在可见集合内收窄；全局
        # 问题即使前端带着 project_id/api_id 也不会被它们带偏。
        diagnosis = await diagnose_call_logs(
            session, user,
            text=text,
            args=plan.args,
            context=routing_ctx,
            locale=locale,
        )
        diagnosis_result = diagnosis.payload
        if diagnosis.scope_kind in ("project", "api", "log"):
            # 配置解析/用量记账跟着显式目标走；全局诊断不占项目账。
            target_project_id = diagnosis.target_project_id
    elif plan.capability == "navigate":
        navigate = {"route": plan.args.get("route")}
    elif plan.capability in ("create_project", "delete_targets",
                             "generate_template", "generate_pre_steps"):
        outcome = await _write_action(
            session, user, conv, plan, text, routing_ctx, locale,
            history=followup_history,
        )
        if outcome.action is not None:
            # 写动作卡不需要模型：确认卡本身就是给用户的「回答」。
            # 正文由 action_card_answer 生成（含目标名），不得为空串。
            await persist_action_card(
                session, conv, outcome.action, locale=locale,
            )
            # C4/C5 的 diff 卡是模型产物，用量同样要入账；
            # 传**本轮累计**而不是最后一轮。
            if outcome.action.get("kind") == "diff":
                await _record_action_usage(
                    session, user, outcome.project_id or outcome.action.get("project_id"),
                    usage=outcome.usage or None,
                )
            return AssistantTurn(conversation_id=conv.id, action=outcome.action)
        # action 为 None：意图命中但目标不可用 → 回落手册问答引导
        notice = await _account_generation_failure(
            session, user, outcome, notice, locale)
        sections = await _manual_sections(plan.args.get("query", text), locale)
    elif plan.capability == "generate_sql":
        # C8 与上面三个不同：生成要调模型（并真连库试运行），所以单独一条。
        outcome = await _sql_action(session, user, conv, plan, text, routing_ctx)
        if outcome.action is not None:
            await persist_action_card(
                session, conv, outcome.action, locale=locale,
            )
            # 用量记账：SQL 生成也是模型调用，此前先 return
            # 导致 token 不入账，成本报表与基于用量的配额都会少算。
            if outcome.action.get("kind") == "diff":
                await _record_action_usage(
                    session, user, outcome.project_id or outcome.action.get("project_id"),
                    usage=outcome.usage or None,
                )
            return AssistantTurn(conversation_id=conv.id, action=outcome.action)
        notice = await _account_generation_failure(
            session, user, outcome, notice, locale)
        sections = await _manual_sections(text, locale)

    turn = AssistantTurn(conversation_id=conv.id, navigate=navigate)
    # 模型申报的目标/用途随 turn 走（徽标 + meta 持久化）。
    turn.plan_targets = [
        item.model_dump() for item in getattr(plan, "targets", None) or []
    ]
    turn.plan_context_usage = [
        item.model_dump() for item in getattr(plan, "context_usage", None) or []
    ]
    # 生成失败降级说明：答案照常给，但用户得知道"为什么没生成"。
    turn.notice = notice

    if navigate is not None:
        # 导航不需要模型：前端按 route 直接跳，文案走 i18n
        await _persist(session, conv, answer="", meta={"navigate": navigate})
        return turn

    settings = await resolve_ai_settings(
        session, target_project_id, user=user,
        # 项目链有可用行时 preferred 不参与；项目链为空时沿用会话里
        # 选中的个人模型（建完项目后继续对话不再掉回「未配置」）。
        preferred_config_id=conv.selected_config_id,
    )
    if settings is None:
        # 调用日志诊断是确定性只读能力：没有可用模型时也要给出事实回答，
        # 明明宣传了「分析调用记录」——又是一种「说支持、实际不支持」。
        if plan.capability == "query_call_logs" and diagnosis_result is not None:
            answer = render_fact_answer(diagnosis_result, locale)
            turn.answer = answer
            await _persist(session, conv, answer=answer, meta={"diagnosis": True})
            return turn
        turn.error = ERROR_NOT_CONFIGURED
        await _persist(session, conv, answer="", meta={
            "error": turn.error, **({"notice": turn.notice} if turn.notice else {}),
        })
        return turn

    turn.ai_config_id = settings.ai_config_id
    turn.model = settings.model
    # 按本轮动作目标解析出的配置再判一次；导航/确认卡等早返回在这之前，
    # 所以带图请求不会「绑了图却不调模型」。
    if requested_image_ids and not getattr(settings, "supports_vision", False):
        await session.rollback()
        raise AppError(
            ErrorCode.VISION_UNSUPPORTED,
            "当前模型不支持图片输入，请换用支持视觉的模型或移除图片",
            key="errors.ai.visionUnsupported",
        )
    turn.citations = [
        {"anchor": s.anchor, "title": strip_slug_marker(s.title), "locale": locale}
        for s in sections
    ]

    history = (turn_history if turn_history is not None
               else await _recent_history(session, conv.id, before_id=current.id))
    request_image_limit = await get_int_setting(
        session, "ai_image_per_request_max", 8,
    )
    if getattr(settings, "supports_vision", False):
        history = await prepare_history_images(
            session, history=history,
            current_ids=requested_image_ids, conversation_id=conv.id,
            limit=request_image_limit,
        )
        current_parts = await prepare_current_images(
            session, image_ids=requested_image_ids,
            conversation_id=conv.id, message_id=current.id,
            user_id=user.id, limit=request_image_limit,
        )
    else:
        # 仅历史带图：不报错，只注明「当前模型不支持图片」
        history = annotate_history_without_vision(history)
        current_parts = []

    # 通用问答的 PAGE CONTEXT 只接受公开上下文：`_page_state` / `_generation_hint`
    # 是生成分支的派生态（C4/C8 已从 routing_ctx 拿到），绝不能喂给普通回答
    # 的模型——否则 hint 原文会被当页面上下文，20k 的编辑器正文也会挤掉
    # 原有 items/selection。routing_ctx 是副本，不受此处剥离影响。
    prompt_ctx = {
        k: v for k, v in ctx.items()
        if k not in ("_page_state", "_generation_hint")
    }
    if plan.capability == "query_call_logs":
        # 诊断结果里已有项目/接口名称与统计；页面上下文只会让模型把全局问题
        # 误读成「当前项目 59 / 接口 459」，也会用 8k bundle 挤掉诊断块和用户
        # 正文。这里只保留 route（<100 字）作背景。
        for key in (
            "project_id", "api_id", "target_api_id", "target_example_id",
            "example_id", "context_bundle", "items", "selection",
            "selection_example_id", "_raw_items", "image_ids",
        ):
            prompt_ctx.pop(key, None)
    messages = build_messages(
        message=text, locale=locale, context=prompt_ctx,
        sections=sections, query_result=query_result,
        diagnosis_result=diagnosis_result,
        history=history, images=current_parts,
        permissions=permissions,
    )
    # 杠杆 5：回答路径的输出预算（只夹本次调用；settings 是每轮新解析的）。
    _apply_output_budget(settings, plan.capability)
    try:
        answer = await _call_llm(settings, messages)
    except Exception:  # noqa: BLE001 - 上游/网络异常都要转成可展示的错误码
        logger.exception("助手回合调用模型失败 conv=%s", conv.id)
        turn.error = ERROR_LLM_FAILED
        await _persist(session, conv, answer="", meta={
            "error": turn.error, **({"notice": turn.notice} if turn.notice else {}),
        })
        return turn

    if plan.capability == "query_call_logs" and diagnosis_result is not None:
        # 实拍缺陷的最后一道闸：数据已经查到，模型仍若以「没有日志数据源 /
        # 没有权限」拒答，就用确定性事实回答替换。
        answer = guard_log_answer(answer, diagnosis_result, locale)
    turn.answer = answer
    meta = {
        "citations": turn.citations,
        "ai_config_id": turn.ai_config_id,
        "model": turn.model,
    }
    # 降级说明要跟着落库：刷新后重新拉历史仍得看到"为什么没生成"。
    if turn.notice:
        meta["notice"] = turn.notice
    # 目标申报落 meta（历史恢复后徽标仍在）。
    if turn.plan_targets:
        meta["plan_targets"] = turn.plan_targets
    if turn.plan_context_usage:
        meta["plan_context_usage"] = turn.plan_context_usage
    await _persist(session, conv, answer=answer, meta=meta)

    cfg: AIConfig | None = None
    if turn.ai_config_id is not None:
        cfg = await session.get(AIConfig, turn.ai_config_id)
    await record_usage(
        session,
        project_id=target_project_id,
        user_id=user.id,
        model=turn.model,
        usage=get_last_usage(),
        cfg=cfg,
        purpose="answer",
    )
    return turn
