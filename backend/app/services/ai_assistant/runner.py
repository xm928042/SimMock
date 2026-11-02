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

from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.api import Api
from app.models.example import ApiExample
from app.models.user import User
from app.log_safe import redacted_excerpt
from app.services.ai_assist import (
    _call_llm, get_last_usage, resolve_ai_settings,
)
from app.services.ai_assistant.capabilities import plan_capability
from app.services.ai_assistant.conversations import (
    create_global_conversation, get_owned_conversation,
)
from app.services.ai_assistant.manual_index import ManualSection, search_manual
from app.services.ai_assistant.prompt import MESSAGE_LIMIT, build_messages
from app.services.ai_assistant.query import (
    match_visible_project, query_apis, query_projects, resolve_visible_project,
)
from app.services.ai_usage import record_usage

logger = logging.getLogger(__name__)

TITLE_LIMIT = 50
ERROR_NOT_CONFIGURED = "ai_not_configured"
ERROR_LLM_FAILED = "llm_failed"

# 多轮上下文：最多取最近 10 条（5 轮），总量不超过 6000 字。
# 从最近往回取，超预算就停 —— 一轮长问答吃光预算的话，当前问题会被挤到
# 提示词最末尾之外，模型等于没看到用户在问什么。
HISTORY_LIMIT = 10
HISTORY_CHAR_BUDGET = 6000


@dataclass
class AssistantTurn:
    conversation_id: int
    answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    navigate: dict[str, Any] | None = None
    ai_config_id: int | None = None
    model: str = ""
    error: str | None = None
    # 写能力动作卡（Task 7）：非空时前端渲染确认卡。确定性构造——
    # 模型不参与动作数据的生产（消息正文 JSON 不当指令）。
    action: dict[str, Any] | None = None
    # 降级说明（审计 I-5）：生成类动作"已经开始调模型但没成"时给用户一句
    # 可读的说明，再落到手册指引。与 error 分开：error 会让输入框把草稿退回
    # （send() 返回 false），而这里答案已经送达，不需要用户重发。
    notice: str | None = None


@dataclass
class ActionOutcome:
    """生成类动作的结果：卡片 + 失败原因 + 本轮累计用量。

    三者的分工（审计 I-5）：
    - ``action`` 非空 = 能出卡；空 = 回落手册。
    - ``failure`` 只在**模型已经被调用过**时非空——前提不满足（无项目/
      无示例/无数据源/未授权）不算失败，那是正常的"不猜"，不该打扰用户。
    - ``usage`` 是失败那几轮也要入账的 token（账本失真只会少算）。
    - ``project_id`` 是失败时用量要记到哪个项目（账本按项目归属）。
    """
    action: dict[str, Any] | None
    failure: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    project_id: int | None = None


def _generation_failed_notice(reason: str, locale: str) -> str:
    """把生成失败的原始原因收成一句可展示的说明。

    原因来自模型/引擎层，可能带连接串、密钥或换行；展示前统一脱敏 +
    压成单行 + 截断。用户需要看到"为什么没成"，但不能因此看到配置密钥。

    脱敏两层：``redact_text`` 处理键值对/JSON 形态的凭据，``redact_url``
    逐个处理 URL（剥 userinfo、遮敏感 query）。**host 保留**——"连不上哪个
    地址"是用户唯一能行动的信息；代价是系统级配置的主机名会随失败原因
    暴露给使用者（模型名与配置名本来就随 /config 下发，这是同一档信息）。
    """
    import re as _re

    from app.utils.redact import redact_text, redact_url

    detail = redact_text(str(reason or "")) or ""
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


async def _manual_sections(query: str, locale: str) -> list[ManualSection]:
    """检索手册：纯 CPU 的同步函数，必须离开事件循环。

    直接在协程里调用它，一条长消息就能把整个进程的接口一起卡住（修复前
    8000 字英文实测 23s）。线程池的默认容量足够，检索本身已做 token 去重
    与上限，单次耗时在毫秒级。
    """
    return await run_in_threadpool(search_manual, query, locale)


async def _recent_history(
    session: AsyncSession, conversation_id: int, before_id: int,
) -> list[dict[str, str]]:
    """本会话在 ``before_id`` 之前的往来，按时间正序。

    按 id 排除当前这条而不是「取最后一条再切片」：并发下顺序不保证，
    而当前消息刚刚才 commit，id 是确定的锚点。
    """
    rows = (await session.execute(
        select(AIMessage)
        .where(
            AIMessage.conversation_id == conversation_id,
            AIMessage.id < before_id,
        )
        .order_by(AIMessage.id.desc())
        .limit(HISTORY_LIMIT)
    )).scalars().all()

    picked: list[dict[str, str]] = []
    budget = HISTORY_CHAR_BUDGET
    for row in rows:
        body = (row.content or "").strip()
        if not body or row.role not in ("user", "assistant"):
            continue
        if len(body) > budget:
            break
        budget -= len(body)
        picked.append({"role": row.role, "content": body})
    picked.reverse()
    return picked


async def _c8_target_example(
    session: AsyncSession, api_id: Any, project_id: int,
) -> tuple[Api, ApiExample] | None:
    """上下文 api_id → (接口, 该接口的示例)。

    不猜多个：C8 的写入必须挂到**一个确定**的示例上（孤儿操作是禁的），
    接口下有多个示例时取最早的那个，其余留给后续交互选择。
    返回接口对象是为了卡片能披露「挂到哪个接口的哪个示例」（审计 I-5）。
    """
    if not isinstance(api_id, int):
        return None
    api = (await session.execute(
        select(Api).where(Api.id == api_id, Api.project_id == project_id).limit(1)
    )).scalars().first()
    if api is None:
        return None
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api.id)
        .order_by(ApiExample.id).limit(1)
    )).scalars().first()
    if ex is None:
        return None
    return api, ex


async def _c8_datasource_usable(session: AsyncSession, project, ds) -> bool:
    """单个数据源能否用于 C8（启用 + 项目级准入）。判据的单一入口。

    C8 的两条入口（create 选唯一源 / update 用操作绑定的源）必须过
    **同一道**闸：只按 project_id + is_enabled 选源时，项目管理员在项目级
    禁掉的预设仍会被拿去生成并试跑（审计 I-2）。抽成函数是为了让 update
    分支不必复制一份判据——两处各写一份，将来必然漂移。
    """
    from app.errors import AppError
    from app.services.step_runner import check_datasource_project_access

    if not getattr(ds, "is_enabled", True):
        return False
    if not getattr(ds, "db_type", None):
        return False
    # C8 是 SQL 能力：Redis 没有表结构，选它只会带着空结构调模型、再在
    # 试跑阶段被只读命令白名单拒掉（审计 2026-11-01）。排除后回落手册，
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

    「可用」必须包含**项目级**准入（审计 I-2）：只按 project_id + is_enabled
    选源时，项目管理员在项目级禁掉的预设仍会被 C8 拿去生成并试跑——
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
    但要入账 + 告诉用户为什么降级（审计 I-5）。

    卡片带 payload_kind="sql"：前端据此走 /actions/sql/preview|apply
    （C4/C5 走 /actions/examples/{id}/preview|apply），三条能力不共用一条
    载荷通道——审计 Minor「确认 A 执行 B」的结构性前提。
    """
    from app.deps import can_write_project
    from app.models.project import Project
    from app.services.ai_assistant.authorize import check_grant

    # 可见性闸返回的是「用户真的看得见的 project_id」（不是 ORM 对象）
    project_id = await resolve_visible_project(
        session, user, ctx.get("project_id"),
    )
    if project_id is None:
        return ActionOutcome(None)
    project = await session.get(Project, project_id)
    if project is None:
        return ActionOutcome(None)
    # 写成员闸（审计 I-1）：授权行不会随角色降级失效，生成前必须按**当前**
    # 角色复核。否则被降为 viewer 的人仍能让助手调模型、连库读表结构并试跑
    # （写路径虽然被 apply 拦下，模型成本与数据面已经暴露）。
    if not await can_write_project(session, project, user):
        return ActionOutcome(None)
    found = await _c8_target_example(session, ctx.get("api_id"), project_id)
    if found is None:
        return ActionOutcome(None)
    api, ex = found
    # create / update 之分（2026-10-30）：改已有操作时目标不是「新建一条」，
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

    # 累计口径只覆盖本次生成（审计 I-5）
    reset_usage_total()
    try:
        result = await generate_sql(
            session, datasource, intent=text, user=user,
            current_sql=before_sql or None,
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
        # 目标披露（审计 I-5）：卡片必须能让用户核对「确认的清单」=「要执行
        # 的清单」。只给 id 用户看不懂，这里给服务端查出的名称真值。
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
    """写动作卡的模型用量记账（审计 I-7 / I-5）。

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
            cfg=cfg,
        )
    except Exception:  # noqa: BLE001 — 账本是旁路，失败只告警
        logger.warning(
            "AI 助手动作卡用量记账异常 project=%s", project_id, exc_info=True,
        )


async def _account_generation_failure(
    session: AsyncSession, user: User, outcome: ActionOutcome,
    notice: str | None, locale: str,
) -> str | None:
    """生成失败回落手册时的两件事：入账 + 给用户一句说明（审计 I-5）。

    ``failure`` 为空表示前提不满足（无项目/无示例/无数据源/未授权）——
    那是正常的「不猜」，模型根本没被调用，不该给用户弹降级说明。

    判据必须是 ``is None`` 而不是真值：``raise asyncio.TimeoutError()`` 这类
    无消息异常 ``str(exc) == ""``，按真值判会把「模型调过但失败」重新当成
    「前提不满足」——I-5 修的洞原样回来（不入账、不提示）。

    此前这两件事都没做：模型被调用最多 3 轮、token 一条不记，用户只看到
    一段手册问答，以为助手"答非所问"（spec §10 / Review Focus 5 要求
    「生成失败 → 给手动路径，不假装已生成」）。
    """
    if outcome.failure is None:
        return notice
    await _record_action_usage(
        session, user, outcome.project_id, usage=outcome.usage or None,
    )
    return _generation_failed_notice(outcome.failure, locale)


async def _write_action(
    session: AsyncSession,
    user: User,
    conv,
    plan,
    text: str,
    ctx: dict[str, Any],
    locale: str = "zh-CN",
) -> ActionOutcome:
    """确定性构造写能力动作卡（不调模型；C4/C5 例外，见下）。

    返回 action=None = 意图命中但目标/授权状态无法给出卡片 → 回落手册问答。
    C6：查 create 授权 → 未授权给 grant 卡；已授权给表单确认卡
    （code/name 提取自消息，缺什么上层知道是 None——卡片展示表单状态）。
    C7：本版本先引导手册（目标定位需要展开清单交互，P3 后续任务）。
    C4/C5：走 _template_action / _pre_steps_action，它们**调模型**，
    因此还会带回 failure 与 usage（审计 I-5）。
    """
    from app.services.ai_assistant.authorize import check_grant

    if plan.capability == "create_project":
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
    # C7（Task 8 接线）：按对象类型 + 关键词定位目标，唯一匹配才给 delete 卡。
    # C7 无授权落库（D8 每次现问）——卡上不带 grant 五元组，前端 apply 流程
    # 走 preview→issueConfirmToken→apply，每次都重新确认。
    # 定位只认唯一匹配（D15 不猜）：零个或多个匹配 → None 回手册让用户点名。
    if plan.capability == "delete_targets":
        return ActionOutcome(await _delete_action(session, user, conv, plan, ctx))
    # C4：模板生成（审计后接线）。与 C8 同一套前提顺序：可见项目 → 写身份
    # → 目标示例 → 授权 → 生成。任一前提缺 → None 回落手册（不猜）。
    if plan.capability == "generate_template":
        return await _template_action(
            session, user, conv, plan, text, ctx, locale)
    # C5：前置步骤生成。模型只能从本项目已有操作里挑 id——落卡前回查真值。
    if plan.capability == "generate_pre_steps":
        return await _pre_steps_action(
            session, user, conv, plan, text, ctx, locale)
    return ActionOutcome(None)


async def _template_action(
    session: AsyncSession, user: User, conv, plan, text: str,
    ctx: dict[str, Any], locale: str = "zh-CN",
) -> ActionOutcome:
    """C4 接线：生成响应模板并给出可确认的 diff 卡。

    前提顺序（任一缺 → None 回落手册，不猜）：
    1. 上下文 project_id 收敛成「用户真的看得见的项目」；
    2. 当前身份对该项目有写权限——授权行不随角色降级失效（审计 I-1 同口径）；
    3. ``api_id`` 定位到唯一示例（多示例取最早，其余留给后续交互）；
    4. 未授权 → **只发 grant 卡**，不白跑模型（授权键 response_template/update，
       与 ``preview_template_apply`` 同口径——C4 一律 update）；
    5. 已授权 → 调 service 层 ``assist()`` 生成。

    不复用 ``/ai/template-assist`` 路由：那条路径会新建 ``kind="template"``
    的 AIConversation，把助手会话与模板助手会话搅在一起。
    """
    from app.deps import can_write_project
    from app.models.project import Project
    from app.services.ai_assistant.authorize import check_grant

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
    before_body = ex.response_body
    example_id, example_name = ex.id, ex.name
    api_method, api_path = api.method, api.path
    project_name = project.name

    from app.services.ai_assist import assist, get_usage_total, reset_usage_total

    # 累计口径只覆盖「本次生成」（审计 I-5）：先清零，避免把上一轮/上一条
    # 对话的 token 算进这张卡。
    reset_usage_total()
    try:
        result = await assist(
            session, project_id,
            intent=text,
            mode="json",
            context={
                "method": api_method, "path": api_path,
                "query": {}, "headers": {}, "body": None, "path_params": {},
            },
            current_template=before_body,
            ui_lang="en" if str(locale).lower().startswith("en") else "zh",
            user=user,
        )
    except Exception as exc:  # noqa: BLE001 — 生成层异常一律降级到手册
        # 与 C8 同口径（审计 M-1）：assist 抛非 AppError 时不能把整轮打成 500。
        logger.warning("C4 生成失败，回落手册：%s", redacted_excerpt(exc))
        # 模型已经调用过（可能多轮）——失败也要入账，并告诉用户为什么降级。
        return ActionOutcome(None, str(exc), get_usage_total(), project_id)
    usage = get_usage_total()
    template = result.get("template") or ""
    if not template:
        # 生成失败（模型 / 解析 / 试运行全挂）：不造一张空 diff 卡让用户
        # 确认，回手册让 assist 的可读错误自己浮上来。
        reason = str(result.get("error") or "模型未产出可用模板")
        return ActionOutcome(None, reason, usage, project_id)
    return ActionOutcome({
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
    }, usage=usage, project_id=project_id)


async def _pre_steps_action(
    session: AsyncSession, user: User, conv, plan, text: str,
    ctx: dict[str, Any], locale: str = "zh-CN",
) -> ActionOutcome:
    """C5 接线：从本项目已有数据银行操作里挑并排序前置步骤，出 diff 卡。

    前提顺序（任一缺 → None 回落手册，不猜）：
    1. 上下文 project_id 收敛成用户真的看得见的项目；
    2. 当前身份有写权限（授权行不随角色降级失效，审计 I-1 同口径）；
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
    # 审计 I-4）——用户无法核对「7 是不是查订单」。必须在 commit 前取，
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

    # 累计口径只覆盖本次生成（审计 I-5）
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
        )
    except Exception as exc:  # noqa: BLE001 — 生成层异常一律降级到手册
        # 与 C8 同口径：模型/解析层的意外不能把整轮打成 500。C4/C5 此前
        # 都没有这层兜底（审计 M-1），一个非 AppError 就能穿透到 SSE。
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

    keyword = (plan.args.get("keyword") or "").strip()
    obj_type = plan.args.get("object_type")
    if not keyword or obj_type is None:
        return None
    # 定位先收敛到「用户可见」的项目集（审计 I-6）：ctx.project_id 是前端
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
) -> AssistantTurn:
    ctx = context or {}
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

    current = AIMessage(
        conversation_id=conv.id, role="user",
        content=text[:MESSAGE_LIMIT], context=ctx or None,
    )
    session.add(current)
    await session.commit()
    await session.refresh(current)

    plan = plan_capability(text, ctx)
    sections = []
    query_result: list[dict[str, Any]] | None = None
    navigate: dict[str, Any] | None = None
    target_project_id: int | None = None
    # 生成类动作降级时给用户的说明（审计 I-5）。默认 None = 没有降级。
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
    elif plan.capability == "navigate":
        navigate = {"route": plan.args.get("route")}
    elif plan.capability in ("create_project", "delete_targets",
                             "generate_template", "generate_pre_steps"):
        outcome = await _write_action(session, user, conv, plan, text, ctx, locale)
        if outcome.action is not None:
            # 写动作卡不需要模型：确认卡本身就是给用户的「回答」
            await _persist(session, conv, answer="", meta={"action": outcome.action})
            # C4/C5 的 diff 卡是模型产物，用量同样要入账（审计 I-7 同口径）；
            # 传**本轮累计**而不是最后一轮（审计 I-5 / MIN-5）。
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
        outcome = await _sql_action(session, user, conv, plan, text, ctx)
        if outcome.action is not None:
            await _persist(session, conv, answer="", meta={"action": outcome.action})
            # 用量记账（审计 I-7）：SQL 生成也是模型调用，此前先 return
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
    # 生成失败降级说明（审计 I-5）：答案照常给，但用户得知道"为什么没生成"。
    turn.notice = notice

    if navigate is not None:
        # 导航不需要模型：前端按 route 直接跳，文案走 i18n
        await _persist(session, conv, answer="", meta={"navigate": navigate})
        return turn

    settings = await resolve_ai_settings(
        session, target_project_id, user=user,
        preferred_config_id=conv.selected_config_id if target_project_id is None else None,
    )
    if settings is None:
        turn.error = ERROR_NOT_CONFIGURED
        await _persist(session, conv, answer="", meta={
            "error": turn.error, **({"notice": turn.notice} if turn.notice else {}),
        })
        return turn

    turn.ai_config_id = settings.ai_config_id
    turn.model = settings.model
    turn.citations = [
        {"anchor": s.anchor, "title": s.title, "locale": locale}
        for s in sections
    ]

    messages = build_messages(
        message=text, locale=locale, context=ctx,
        sections=sections, query_result=query_result,
        history=await _recent_history(session, conv.id, before_id=current.id),
    )
    try:
        answer = await _call_llm(settings, messages)
    except Exception:  # noqa: BLE001 - 上游/网络异常都要转成可展示的错误码
        logger.exception("助手回合调用模型失败 conv=%s", conv.id)
        turn.error = ERROR_LLM_FAILED
        await _persist(session, conv, answer="", meta={
            "error": turn.error, **({"notice": turn.notice} if turn.notice else {}),
        })
        return turn

    turn.answer = answer
    meta = {
        "citations": turn.citations,
        "ai_config_id": turn.ai_config_id,
        "model": turn.model,
    }
    # 降级说明要跟着落库：刷新后重新拉历史仍得看到"为什么没生成"。
    if turn.notice:
        meta["notice"] = turn.notice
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
    )
    return turn
