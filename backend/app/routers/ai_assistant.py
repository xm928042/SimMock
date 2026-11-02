"""全局 AI 助手路由（不挂项目）。

前缀 ``/ai/assistant``，由 main.py 以 ``/api/v1`` 挂载。
P1 只有会话管理；能力路由与 SSE 在后续任务加入本文件。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.project import Project
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings
from app.deps import assert_member_strict, load_project_or_404
from app.services.ai_assistant import conversations as conv_service
from sqlalchemy import select as _sa_select

from app.services.ai_assistant.authorize import authorize_grant, check_grant
from app.models.bank_operation import BankOperation
from app.services.ai_assistant.write_actions import (
    assert_c8_datasource,
    build_delete_payload,
    build_pre_steps_payload,
    build_project_payload,
    build_sql_operation_payload,
    build_template_payload,
    c4_payload_digest,
    confirm_and_apply_sql_operation,
    confirm_and_apply_template,
    delete_impact_snapshot,
    delete_payload_digest,
    sql_payload_digest,
    template_payload_digest,
    undo_template_apply,
)
from app.services.ai_assistant.write_actions import MAX_PRE_STEPS
from app.services.ai_assistant.write_actions import (
    load_example_target as _load_example_target,
)
from app.services.ai_assistant.write_actions import (
    deletion_impact_preview as _deletion_impact_preview,
)
from app.services.ai_assistant.write_actions import (
    confirm_and_create_project as _confirm_and_create_project,
)
from app.services.ai_assistant.write_actions import (
    confirm_and_delete_targets as _confirm_and_delete_targets,
)
from app.services.ai_assistant.write_actions import (
    undo_project_create as _undo_project_create,
)
from app.services.ai_assistant.write_actions import (
    undo_sql_operation as _undo_sql_operation,
)
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.ai_assistant.query import resolve_visible_project
from app.errors import AppError, ErrorCode
from app.services.confirm_token import issue as issue_token
from app.services.confirm_token import TTL_SECONDS as _TTL_SECONDS

router = APIRouter(prefix="/ai/assistant", tags=["ai-assistant"])

def _api_example_model():
    from app.models.example import ApiExample

    return ApiExample


def _api_model():
    from app.models.api import Api

    return Api


_ApiExampleModel = _api_example_model()
_ApiModel = _api_model()



class ConversationCreate(BaseModel):
    title: str | None = None
    selected_config_id: int | None = None


class ConversationRename(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ConversationModelSelection(BaseModel):
    selected_config_id: int | None = None


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    created_at: datetime
    updated_at: datetime
    selected_config_id: int | None = None


class AssistantStreamRequest(BaseModel):
    conversation_id: int | None = None
    # 不设上限（Task 1 实测决策保留）：超长粘贴 422 会丢草稿。资源上界改在
    # 路由入口截断（审计 C1）：收下请求立刻截到 MESSAGE_LIMIT 再进 runner，
    # 窗口函数/分词永远只见到 4000 字。1MB 粘贴实测从卡 5s 降到毫秒级。
    message: str = Field(min_length=1)
    locale: str = "zh-CN"
    context: dict[str, Any] = Field(default_factory=dict)
    selected_config_id: int | None = None


class AssistantConfigRead(BaseModel):
    configured: bool
    name: str | None = None
    model: str | None = None
    source: str | None = None


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    meta: dict | None = None
    created_at: datetime


@router.post(
    "/conversations", status_code=status.HTTP_201_CREATED,
    response_model=ConversationRead,
)
async def create_conversation(
    payload: ConversationCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    if payload.selected_config_id is not None:
        row = await session.get(AIConfig, payload.selected_config_id)
        if (row is None or row.scope != "system"
                or not row.allow_personal_use or not row.is_enabled):
            raise AppError(ErrorCode.BAD_REQUEST, "该 AI 配置未开放个人使用")
    return await conv_service.create_global_conversation(
        session, user_id=current_user.id, title=payload.title or "",
        selected_config_id=payload.selected_config_id,
        selected_config_provided="selected_config_id" in payload.model_fields_set,
    )



@router.patch(
    "/conversations/{conversation_id}", response_model=ConversationRead,
)
async def rename_conversation(
    conversation_id: int,
    payload: ConversationRename,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    return await conv_service.rename_global_conversation(
        session, conversation_id=conversation_id,
        user_id=current_user.id, title=payload.title,
    )

@router.put(
    "/conversations/{conversation_id}/model",
    response_model=ConversationRead,
)
async def select_conversation_model(
    conversation_id: int,
    payload: ConversationModelSelection,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    if payload.selected_config_id is not None:
        row = await session.get(AIConfig, payload.selected_config_id)
        if (row is None or row.scope != "system"
                or not row.allow_personal_use or not row.is_enabled):
            raise AppError(ErrorCode.BAD_REQUEST, "该 AI 配置未开放个人使用")
    return await conv_service.set_global_conversation_model(
        session, conversation_id=conversation_id, user_id=current_user.id,
        selected_config_id=payload.selected_config_id,
)


@router.get("/conversations", response_model=list[ConversationRead])
async def list_conversations(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    q: str = "",
    limit: int = 50,
):
    return await conv_service.list_global_conversations(
        session, user_id=current_user.id, query=q, limit=limit,
    )


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageRead],
)
async def list_messages(
    conversation_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    return await conv_service.list_messages(
        session, conversation_id=conversation_id, user_id=current_user.id,
    )


@router.get("/config", response_model=AssistantConfigRead)
async def get_assistant_config(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    project_id: int | None = None,
):
    """当前用户做某类动作时会用到的配置（面板顶部展示）。

    project_id 可选（审计 I-6）：带项目上下文时按项目作用域解析——C8 生成
    走项目级配置，而面板只看个人/全局配置的话，「只配了项目级」的用户会
    看到发送被禁用，同一项目里的助手其实能工作（功能不可达）。
    传入值先收敛成「用户真的看得见的项目」，不可见一律按无项目处理，
    免得拿别人的 project_id 探测其配置是否存在。
    """
    target = await resolve_visible_project(session, current_user, project_id)
    settings = await resolve_ai_settings(session, target, user=current_user)
    if settings is None:
        return AssistantConfigRead(configured=False)
    name = None
    if settings.ai_config_id is not None:
        row = await session.get(AIConfig, settings.ai_config_id)
        name = row.name if row is not None else None
    return AssistantConfigRead(
        configured=True, name=name, model=settings.model, source=settings.source,
    )


@router.post("/stream")
async def assistant_stream(
    payload: AssistantStreamRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
    """SSE：上游整段返回，本端点按 80 字符分块下发（与模板助手同一口径）。"""
    # 入口截断（审计 C1）：MESSAGE_LIMIT 口径，保留尾部（长粘贴的有效提问
    # 在后半段）。截断在进 runner 前完成——检索窗口函数、分词、持久化
    # 全部只见到 4000 字；同时保住 Task 1 实测决策「超长粘贴不 422」。
    from app.services.ai_assistant.prompt import MESSAGE_LIMIT

    text = payload.message
    if len(text) > MESSAGE_LIMIT:
        text = text[-MESSAGE_LIMIT:]
    # The V1 navigation/query path uses the same strict page-context allowlist
    # as the V2 planner. Never forward arbitrary client context into the runner.
    from app.services.ai_assistant.v2.planner import _safe_page_context
    safe_context = _safe_page_context(payload.context)
    if payload.selected_config_id is not None:
        selected_row = await session.get(AIConfig, payload.selected_config_id)
        if (selected_row is None or selected_row.scope != "system"
                or not selected_row.allow_personal_use or not selected_row.is_enabled):
            raise AppError(ErrorCode.BAD_REQUEST, "所选 AI 配置已不可用，请重新选择")
    turn = await run_assistant_turn(
        session, current_user,
        conversation_id=payload.conversation_id,
        message=text,
        locale=payload.locale,
        context=safe_context,
        selected_config_id=payload.selected_config_id,
        selected_config_provided="selected_config_id" in payload.model_fields_set,
    )

    async def gen():
        yield "event: open\ndata: {}\n\n"
        for i in range(0, len(turn.answer), 80):
            chunk = turn.answer[i:i + 80]
            yield (
                "event: delta\ndata: "
                + json.dumps({"delta": chunk}, ensure_ascii=False)
                + "\n\n"
            )
            await asyncio.sleep(0)
        done = {
            "conversation_id": turn.conversation_id,
            "answer": turn.answer,
            "citations": turn.citations,
            "navigate": turn.navigate,
            "ai_config_id": turn.ai_config_id,
            "model": turn.model,
            "error": turn.error,
            "action": turn.action,
            # 生成降级说明（审计 I-5）：前端作为「提示行」渲染，不是错误态
            "notice": turn.notice,
        }
        yield "event: done\ndata: " + json.dumps(done, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.delete(
    "/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_conversation(
    conversation_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    await conv_service.delete_global_conversation(
        session, conversation_id=conversation_id, user_id=current_user.id,
    )


# ---------------------------------------------------------------------------
# 写操作动作端点（P2 Task 3：C4 响应模板的 preview / apply / undo）
#
# 契约：客户端只传 conversation_id + response_body；载荷由服务端构造
# （example_id 来自路径、project_id 来自模板归属）——授权键与目标键同源，
# 客户端没有任何缝隙把「授权的项目」和「写入的目标」错位（D15）。
# ---------------------------------------------------------------------------


class ConfirmTokenRequest(BaseModel):
    """签票请求：标识 + preview 给的摘要；服务端重构载荷比对后签发。"""

    conversation_id: int
    kind: str  # template | project | delete
    example_id: int | None = None
    response_body: str | None = None
    code: str | None = None
    name: str | None = None
    description: str | None = None
    project_id: int | None = None
    target_type: str | None = None
    target_ids: list[int] | None = None
    names: list[str] | None = None
    # C5（M-3 接线）：pre_steps 载荷与 response_body 二选一。
    pre_steps: list[dict] | None = None
    # C8（M-3 接线）：SQL 操作签票。
    sql_text: str | None = None
    datasource_id: int | None = None
    bind_example_id: int | None = None
    operation_id: int | None = None
    payload_digest: str


class GrantRequest(BaseModel):
    conversation_id: int
    project_id: int | None = None
    capability: str
    action: str


class ProjectFormRequest(BaseModel):
    conversation_id: int
    code: str
    name: str
    description: str | None = None
    confirm_token: str | None = None


class DeletePreviewRequest(BaseModel):
    conversation_id: int
    project_id: int
    target_type: str
    target_ids: list[int]


class DeleteApplyRequest(DeletePreviewRequest):
    names: list[str] | None = None
    confirm_token: str | None = None


class TemplateApplyRequest(BaseModel):
    conversation_id: int
    # C4/C5 二选一（M-3 接线）：response_body → 模板改正文，pre_steps
    # → 前置步骤。同时给或都不给由端点校验拒绝（不猜）。
    response_body: str | None = Field(default=None, max_length=2_000_000)
    pre_steps: list[dict] | None = None
    confirm_token: str | None = None


class SqlPreviewRequest(BaseModel):
    """C8 预览：operation_id 有 → update；否则 create（必须 bind_example_id）。

    name / datasource_id 在 update 时可省（= 不声明变更）；声明了就必须
    与库中当前值一致（preview 与服务层各自比对），否则 400——update 只
    改 SQL，不能让确认卡显示「换名/换源」而实际不动（审计 Important 6）。
    name 的长度/非空与人类 schema（OperationBase: min_length=1,
    max_length=100）同口径：超长此前拖到 apply 才炸成 500（String(100)）。
    """

    conversation_id: int
    project_id: int
    name: str | None = Field(None, min_length=1, max_length=100)
    datasource_id: int | None = None
    sql_text: str = Field(min_length=1, max_length=100_000)
    bind_example_id: int | None = None
    operation_id: int | None = None


class SqlApplyRequest(SqlPreviewRequest):
    confirm_token: str | None = None


class UndoRequest(BaseModel):
    conversation_id: int


def _template_payload_kind(
    response_body: str | None, pre_steps: list[dict] | None,
) -> str:
    """C4/C5 载荷类型：恰好一个非空，返回对应 capability（与
    confirm_and_apply_template 的「按载荷内容路由」同口径）。"""
    has_body = response_body is not None
    has_steps = pre_steps is not None
    if has_body == has_steps:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "response_body 与 pre_steps 必须且只能提供一个",
            key="errors.aiAssistant.invalidForm",
        )
    return "pre_steps" if has_steps else "response_template"


async def _build_pre_steps_or_400(
    *, session: AsyncSession, example_id: int, project_id: int,
    pre_steps: list[dict] | None,
) -> dict:
    """build_pre_steps_payload 的 400 口径包装 + **归属闸**（审计 C-1）。

    服务层抛 ValueError 是既定契约（纯函数好单测），端点必须转 400——
    此前三处直接调用，>10 步时未捕获 → 500 internal_error。

    归属闸（2026-10-30 审计 C-1）：生成侧的白名单只保护「模型产出」那
    一份载荷；preview / 签票 / apply 收的是**客户端 HTTP body**。此前它们
    只查步数，于是项目 A 的成员能直接 POST 项目 B 的操作 id——三道门全过
    （RBAC/授权/票据都只看 A），落库后 A 的公开 mock 执行前置步骤时按
    (id, project_id=A) 查不到 → 永久 500，而他从没有过 B 的任何权限。

    「不存在」与「不属于本项目」合并成同一个 400 文案：分开报就变成
    跨项目 id 的存在性 oracle。
    """
    from sqlalchemy import select as _sel

    from app.models.bank_operation import BankOperation

    steps = pre_steps or []
    # 形状先钉死：op_id 非正整数会静默落进 JSON 列，执行时才 500。
    ids: set[int] = set()
    for s in steps:
        if not isinstance(s, dict):
            raise AppError(ErrorCode.BAD_REQUEST, "前置步骤元素必须是对象",
                           key="errors.aiAssistant.invalidForm")
        op_id = s.get("op_id")
        if isinstance(op_id, bool) or not isinstance(op_id, int) or op_id <= 0:
            raise AppError(ErrorCode.BAD_REQUEST,
                           "前置步骤的 op_id 必须是正整数",
                           key="errors.aiAssistant.invalidForm")
        ids.add(op_id)
    try:
        built = build_pre_steps_payload(
            example_id=example_id, project_id=project_id,
            pre_steps=steps,
        )
    except ValueError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, str(exc),
                       key="errors.aiAssistant.invalidForm") from exc
    if ids:
        rows = (await session.execute(
            _sel(BankOperation.id).where(
                BankOperation.project_id == project_id,
                BankOperation.id.in_(ids),
            )
        )).scalars().all()
        if set(rows) != ids:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "前置步骤引用的操作不存在或不属于当前项目",
                key="errors.aiAssistant.invalidForm",
            )
    return built


def _build_sql_payload_from_request(payload) -> dict:
    """C8 载荷构造（签票与 preview 共用；字段缺失显式 400 不猜）。

    operation_id 有 → update；否则 create（必须 bind_example_id，
    不允许建孤儿操作——brief 明文）。只读闸门在 build 内部
    （validate_readonly_sql 同源）。
    """
    if payload.project_id is None:
        raise AppError(ErrorCode.BAD_REQUEST, "缺少项目 ID",
                       key="errors.aiAssistant.invalidForm")
    creating = payload.operation_id is None
    # create 必须带齐 name/datasource_id（建行不可缺列）；update 允许缺省
    # （= 不声明变更），但声明了就要与库中值一致——由 preview / 服务层比对。
    required = ("name", "datasource_id", "sql_text") if creating else ("sql_text",)
    for field in required:
        if getattr(payload, field, None) is None:
            raise AppError(ErrorCode.BAD_REQUEST, f"缺少 {field}",
                           key="errors.aiAssistant.invalidForm",
                           # f-string 有 1 个插槽 → 守卫要求 p1..pN
                           # 一一对应，缺了英文模板会漏出 {p1} 原文；
                           # 值必须 str/repr 包装，否则非字符串会 500。
                           params={"p1": str(field)})
    try:
        return build_sql_operation_payload(
            project_id=payload.project_id,
            name=payload.name,
            datasource_id=payload.datasource_id,
            sql_text=payload.sql_text,
            bind_example_id=payload.bind_example_id,
            operation_id=payload.operation_id,
            creating=creating,
        )
    except ValueError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, str(exc),
                       key="errors.aiAssistant.invalidForm") from exc


async def _delete_target_names(
    session: AsyncSession, target_type: str, project_id: int | None,
    target_ids: list[int],
) -> list[str]:
    """服务端重查删除目标的实时名称（审计 I-5）。

    preview / 签票 / apply 三处的名称快照同源：都是「此刻查库」——
    名称进载荷摘要，比对才真的转起来（客户端传的 names 不参与）。
    缺失目标按空串占位（存在性由 preview / 重读各自把关）。
    """
    names: list[str] = []
    if target_type == "project":
        rows = (await session.execute(
            _sa_select(Project).where(Project.id.in_(target_ids))
        )).scalars().all()
        by_id = {r.id: r.name for r in rows}
    elif target_type == "api":
        rows = (await session.execute(
            _sa_select(_ApiModel).where(_ApiModel.id.in_(target_ids))
        )).scalars().all()
        by_id = {r.id: r.path for r in rows}
    elif target_type == "bank_variable":
        from app.models.bank_variable import BankVariable as _BV

        rows = (await session.execute(
            _sa_select(_BV).where(_BV.id.in_(target_ids))
        )).scalars().all()
        by_id = {r.id: r.name for r in rows}
    else:
        return names
    return [by_id.get(tid, "") for tid in sorted(set(target_ids))]


async def _conversation_of(
    session: AsyncSession, conversation_id: int, user: User,
):
    """装载会话并确认归属；不存在/不是你的都按 404（不泄露存在性）。"""
    conv = await conv_service.get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user.id,
    )
    if conv is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "会话不存在",
            key="errors.aiAssistant.conversationNotFound",
        )
    return conv


# ---------------------------------------------------------------------------
# 授权签发 + C6/C7 动作端点（Task 7：前端确认卡的数据源）
#
# 契约与 C4 相同：载荷由服务端构造——授权键（project_id / conversation_id）
# 与目标键同源，客户端没有任何缝隙把「授权的项目」和「写入的目标」错位。
# ---------------------------------------------------------------------------


@router.post("/actions/grant")
async def grant_capability(
    payload: GrantRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """用户在授权卡上点「同意」→ 签发本会话的代办授权（幂等）。

    RBAC 先于授权：项目级 capability 要求当前用户是该项目的可写成员；
    账户级（project_id=None）仅要求登录。delete 拒收（D8：删除不落
    长期授权，每次现问），白名单外 capability/action 422。
    """
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    if payload.project_id is not None:
        project = await load_project_or_404(session, payload.project_id)
        await assert_member_strict(session, project, current_user)
    try:
        await authorize_grant(
            session, user_id=current_user.id, conversation_id=conv.id,
            project_id=payload.project_id,
            capability=payload.capability, action=payload.action,
        )
    except ValueError as exc:
        # 400（项目错误码体系无 422）：capability/action 不被接受
        #（delete 不落授权 D8、白名单外 capability）。
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.grantRejected",
        ) from exc
    await session.commit()
    return {"granted": True}


@router.post("/actions/projects/preview")
async def preview_project_create(
    payload: ProjectFormRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C6 预览：未授权 → requires_grant（不给摘要）；已授权 → 摘要+表单回显。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    granted = await check_grant(
        session, user_id=current_user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    if not granted:
        return {"requires_grant": True}
    try:
        built = build_project_payload(
            code=payload.code, name=payload.name,
            description=payload.description,
        )
    except ValueError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.invalidForm",
        ) from exc
    return {
        "requires_grant": False,
        "payload_digest": c4_payload_digest(built),
        "form": {"code": payload.code, "name": payload.name,
                 "description": payload.description},
    }


@router.post("/actions/projects/apply")
async def apply_project_create(
    payload: ProjectFormRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C6 执行：服务端构造载荷 → 两道门（create 授权 + 票据）→ 建行 → 审计。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    try:
        built = build_project_payload(
            code=payload.code, name=payload.name,
            description=payload.description,
        )
    except ValueError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.invalidForm",
        ) from exc
    ok, err, action_id = await _confirm_and_create_project(
        session, user=current_user, conversation_id=conv.id,
        payload=built, token=payload.confirm_token,
    )
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST, err or "执行被拒绝",
            key="errors.aiAssistant.applyRejected",
        )
    # 与 POST /projects 同一张审计表；username 前缀区分来源（M2）
    from app.services.audit_writer import write_audit

    from app.models.ai_action import AIAction as _AA

    action = await session.get(_AA, action_id)
    project_id = action.target_id if action is not None else None
    await write_audit(
        session,
        # None 透传（审计 C-3）：列本身 nullable + FK SET NULL——创建动作
        # 发生时项目刚建出来，用 0 会静默落脏数据（0 不是任何项目的 id）。
        project_id=project_id,
        user=f"ai:{current_user.username}"[:50],
        action="create",
        resource_type="project",
        resource_id=project_id,
        resource_name=payload.name,
        snapshot_before=None,
        snapshot_after={"code": payload.code, "name": payload.name,
                        "via": "ai_assistant"},
    )
    await session.commit()
    return {"applied": True, "action_id": action_id,
            "project_id": project_id}


@router.post("/actions/confirm-token")
async def issue_confirm_token(
    payload: ConfirmTokenRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """签发确认票据（Task 7 补齐 Task 3 遗留的签发面——审计 M3）。

    安全设计：客户端**只传载荷标识 + 它从 preview 拿到的摘要**；服务端按
    标识**重新构造**载荷并重算摘要，与客户端传来的比对——不一致即拒签。
    于是票据永远绑定「服务端确认过的载荷」：前端无法给任意内容签票
    （摘要只是数字摘要，签发必须能还原出载荷本身才有意义）。
    RBAC 与授权门在签发时就过一遍：preview 可以看到 requires_grant，
    但没有授权就没有票据。
    """
    conv = await _conversation_of(session, payload.conversation_id, current_user)

    if payload.kind == "template":
        if not payload.example_id:
            raise AppError(
                ErrorCode.BAD_REQUEST, "缺少目标模板 ID",
                key="errors.aiAssistant.invalidForm",
            )
        ex = (await session.execute(
            _sa_select(_ApiExampleModel).where(
                _ApiExampleModel.id == payload.example_id).limit(1)
        )).scalars().first()
        if ex is None:
            raise AppError(ErrorCode.NOT_FOUND,
                           f"响应模板 {payload.example_id} 不存在",
                           key="errors.example.notFound",
                           params={"p1": str(payload.example_id)})
        api = (await session.execute(
            _sa_select(_ApiModel).where(_ApiModel.id == ex.api_id).limit(1)
        )).scalars().first()
        if api is None:
            raise AppError(ErrorCode.NOT_FOUND,
                           f"API {ex.api_id} 不存在",
                           key="errors.api.notFound",
                           params={"p1": str(ex.api_id)})
        project = await load_project_or_404(session, api.project_id)
        await assert_member_strict(session, project, current_user)
        # C4/C5 载荷类型按内容路由（M-3 接线）：授权键与载荷摘要都跟着
        # capability 走——response_template 的授权不能给 pre_steps 签票。
        kind = _template_payload_kind(
            payload.response_body, payload.pre_steps,
        )
        if not await check_grant(
            session, user_id=current_user.id, conversation_id=conv.id,
            project_id=project.id, capability=kind,
            action="update",
        ):
            raise AppError(ErrorCode.FORBIDDEN, "本会话未获得修改授权",
                           key="errors.aiAssistant.grantRejected")
        if kind == "pre_steps":
            built = await _build_pre_steps_or_400(
                session=session,
                example_id=ex.id, project_id=project.id,
                pre_steps=payload.pre_steps,
            )
        else:
            built = build_template_payload(
                example_id=ex.id, project_id=project.id,
                response_body=payload.response_body or "",
            )
        # 摘要含 pre-image（审计 I-4）：预览之后有人改过这条模板，
        # 重算的摘要就对不上 → 400「请重新预览」，而不是拿旧卡去覆盖。
        digest = template_payload_digest(built, ex)
        if digest != payload.payload_digest:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "载荷与预览不一致，请重新预览",
                key="errors.aiAssistant.actionExpired",
            )
        token = issue_token(
            digest, None, {"example_id": ex.id, "project_id": project.id}, True,
        )
        return {"token": token, "expires_in": _TTL_SECONDS}

    if payload.kind == "project":
        if not payload.code:
            raise AppError(ErrorCode.BAD_REQUEST, "缺少项目编码",
                           key="errors.aiAssistant.invalidForm")
        if not await check_grant(
            session, user_id=current_user.id, conversation_id=conv.id,
            project_id=None, capability="project", action="create",
        ):
            raise AppError(ErrorCode.FORBIDDEN, "本会话未获得创建项目授权",
                           key="errors.aiAssistant.grantRejected")
        try:
            built = build_project_payload(
                code=payload.code, name=payload.name or "",
                description=payload.description,
            )
        except ValueError as exc:
            raise AppError(ErrorCode.BAD_REQUEST, str(exc),
                           key="errors.aiAssistant.invalidForm") from exc
        digest = c4_payload_digest(built)
        if digest != payload.payload_digest:
            raise AppError(
                ErrorCode.BAD_REQUEST, "载荷与预览不一致，请重新预览",
                key="errors.aiAssistant.actionExpired",
            )
        token = issue_token(digest, None, {"account": current_user.id}, True)
        return {"token": token, "expires_in": _TTL_SECONDS}

    if payload.kind == "delete":
        if not payload.target_type or not payload.target_ids:
            raise AppError(ErrorCode.BAD_REQUEST, "缺少删除目标",
                           key="errors.aiAssistant.deleteTypeRejected")
        # RBAC：删除目标所在项目的可写成员才能拿到票据。
        # project 类型目标（审计 C-2）：目标本身就是项目，仅校验
        # payload.project_id 的成员资格不够——目标项目的归属必须单独校验，
        # 口径对齐人类删除（require_owner）：不是你的项目不给票。
        if payload.target_type == "project":
            owned = (await session.execute(
                _sa_select(Project).where(
                    Project.id.in_(payload.target_ids),
                    Project.owner_id == current_user.id,
                )
            )).scalars().all()
            if len(owned) != len(set(payload.target_ids)):
                raise AppError(
                    ErrorCode.NOT_FOUND, "目标不存在",
                    key="errors.aiAssistant.deleteTargetNotFound",
                )
            # 名称按 id 升序（I-5 补遗）：与 build_delete_payload 内部
            # sorted(set(ids)) 并行——SQL 行序不保证，InnoDB 主键序只是巧合。
            live_names = [p.name for p in
                          sorted(owned, key=lambda r: r.id)]
        elif payload.project_id is not None:
            project = await load_project_or_404(session, payload.project_id)
            await assert_member_strict(session, project, current_user)
            # 实时名称服务端重查（审计 I-5）：与 preview/apply 同源——
            # 名称快照进 digest，比对才真的转起来。
            live_names = await _delete_target_names(
                session, payload.target_type, payload.project_id,
                payload.target_ids,
            )
        else:
            live_names = []
        # 载荷校验（第四轮审计 P1-3）：类型不在白名单时 build_delete_payload
        # 抛 ValueError；此前在 try 外 → 500 而不是 400。
        try:
            built = build_delete_payload(
                target_type=payload.target_type,
                target_ids=payload.target_ids,
                project_id=payload.project_id,
                names=live_names,
            )
        except ValueError as exc:
            raise AppError(
                ErrorCode.BAD_REQUEST, str(exc),
                key="errors.aiAssistant.deleteTypeRejected",
            ) from exc
        # 摘要绑级联子项身份（审计 P0-1）：只绑目标 id 时，预览后新增的
        # 示例会被一起删掉，用户确认的是「1 个示例」实际删了 2 个。
        _impact = await delete_impact_snapshot(session, built)
        digest = delete_payload_digest(built, _impact)
        if digest != payload.payload_digest:
            raise AppError(
                ErrorCode.BAD_REQUEST, "载荷与预览不一致，请重新预览",
                key="errors.aiAssistant.actionExpired",
            )
        token = issue_token(
            digest, None,
            {"project_id": payload.project_id,
             "impact": built["impact_digest"]},
            True,
        )
        return {"token": token, "expires_in": _TTL_SECONDS}

    if payload.kind == "sql":
        # C8 签票（M-3 接线）：载荷由服务端按入参重建，摘要与 preview 比对。
        # 授权键跟 create/update 分开（spec D7 能力×动作分开授权）。
        built = _build_sql_payload_from_request(payload)
        project = await load_project_or_404(session, built["project_id"])
        await assert_member_strict(session, project, current_user)
        action_kind = "create" if built["creating"] else "update"
        if not await check_grant(
            session, user_id=current_user.id, conversation_id=conv.id,
            project_id=project.id, capability="sql", action=action_kind,
        ):
            raise AppError(
                ErrorCode.FORBIDDEN, "本会话未获得 SQL 操作授权",
                key="errors.aiAssistant.grantRejected")
        # 摘要含 pre-image（审计 P0-2/P0-3）：签票时就要绑定「被覆盖的
        # 那一版」，否则签票后并发改成 C，apply 会写回 B、C 静默丢失。
        if built["creating"]:
            ex_row, why = await _load_example_target(
                session, built["bind_example_id"], project.id)
            if ex_row is None:
                raise AppError(
                    ErrorCode.BAD_REQUEST, why or "挂接目标不可用",
                    key="errors.aiAssistant.invalidForm")
            digest = sql_payload_digest(built, ex=ex_row)
        else:
            op = (await session.execute(
                _sa_select(BankOperation).where(
                    BankOperation.id == built["operation_id"],
                    BankOperation.project_id == project.id,
                ).limit(1)
            )).scalars().first()
            if op is None:
                raise AppError(
                    ErrorCode.NOT_FOUND, "目标操作不存在",
                    key="errors.aiAssistant.deleteTargetNotFound")
            digest = sql_payload_digest(built, op=op)
        if digest != payload.payload_digest:
            raise AppError(
                ErrorCode.BAD_REQUEST, "载荷与预览不一致，请重新预览",
                key="errors.aiAssistant.actionExpired",
            )
        ctx = ({"project_id": project.id,
                "bind_example_id": built["bind_example_id"]}
               if built["creating"]
               else {"project_id": project.id,
                     "operation_id": built["operation_id"]})
        token = issue_token(digest, None, ctx, True)
        return {"token": token, "expires_in": _TTL_SECONDS}

    raise AppError(ErrorCode.BAD_REQUEST, "未知动作类型",
                   key="errors.aiAssistant.invalidForm")


@router.post("/actions/delete/preview")
async def preview_delete(
    payload: DeletePreviewRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C7 影响范围预览（D10）：目标 + 关联计数 + 可恢复性。"""
    # 只为校验会话归属与存在性；返回值本端点用不到。
    await _conversation_of(session, payload.conversation_id, current_user)
    try:
        impact = await _deletion_impact_preview(
            session, user=current_user, project_id=payload.project_id,
            target_type=payload.target_type, target_ids=payload.target_ids,
        )
    except LookupError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND, str(exc),
            key="errors.aiAssistant.deleteTargetNotFound",
        ) from exc
    except ValueError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.deleteTypeRejected",
        ) from exc
    # 载荷摘要一并下发：签票时客户端回传它，服务端重构比对（同 C4/C6）。
    # names 进摘要（审计 I-5）：preview 已查出实时名称——名称快照必须
    # 进 digest，确认时点与执行时点才绑定同一份名称（改名后旧票作废，
    # 名称比对这道 D15 第 3 道才真的转起来）。签票与 apply 的 names 都
    # 由服务端重查，客户端传不传都不参与（不可信输入）。
    # 载荷校验（第四轮审计 P1-3）：target_ids 为空 / 类型不在白名单时
    # build_delete_payload 抛 ValueError；此前不在 try 内 → 500。
    try:
        built = build_delete_payload(
            target_type=payload.target_type,
            target_ids=payload.target_ids,
            project_id=payload.project_id,
            # 名称按 target_id 升序对齐（I-5 补遗）：build_delete_payload 去重排序
            # ids，names 必须与 sorted(ids) 一一对应（targets 是 SQL 行序，多目标
            # 时不保证；按 id 排后两边 digest 输入才是同一份）。
            names=[t["name"] for t in
                   sorted(impact["targets"], key=lambda x: x["id"])],
        )
    except ValueError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.deleteTypeRejected",
        ) from exc
    impact["payload_digest"] = delete_payload_digest(
        built, await delete_impact_snapshot(session, built))
    return impact


@router.post("/actions/delete/apply")
async def apply_delete(
    payload: DeleteApplyRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C7 执行：每次都要票据（D8）；载荷由服务端构造（ID+名称快照）。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    # RBAC 门（审计 C-1）：票据只绑定签发时刻的状态，验证不携带成员资格
    # ——被移出成员在 TTL 内的重放必须在这里被挡（每次执行都重新过 RBAC，
    # 与 C4 apply、undo 同一口径）。project 目标的归属校验在服务层（C-2）。
    if payload.project_id is not None:
        project = await load_project_or_404(session, payload.project_id)
        await assert_member_strict(session, project, current_user)
    # 名称快照服务端重查（审计 I-5）：preview/签票/apply 三处同源——
    # 客户端传的 names 不参与构造（不可信输入），digest 三方一致才放行。
    live_names = await _delete_target_names(
        session, payload.target_type, payload.project_id, payload.target_ids,
    )
    try:
        built = build_delete_payload(
            target_type=payload.target_type,
            target_ids=payload.target_ids,
            project_id=payload.project_id,
            names=live_names,
        )
    except ValueError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.deleteTypeRejected",
        ) from exc
    ok, err, action_id = await _confirm_and_delete_targets(
        session, user=current_user, conversation_id=conv.id,
        project_id=payload.project_id, payload=built,
        token=payload.confirm_token,
    )
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST, err or "执行被拒绝",
            key="errors.aiAssistant.applyRejected",
        )
    # 删除留痕在 confirm_and_delete_targets 内部完成（第五轮审计 P1）：
    # 审计行与删除同一事务，全量快照只存一份并由 write_audit 统一瘦身。
    await session.commit()
    return {"applied": True, "action_id": action_id,
            "target_type": payload.target_type}


@router.post("/actions/sql/preview")
async def preview_sql_operation(
    payload: SqlPreviewRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C8 预览（M-3 接线）：算载荷摘要 + 更新时的 before SQL；未授权返回
    requires_grant。只读约束由 build_sql_operation_payload 内的真闸门
    （validate_readonly_sql）承担。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    built = _build_sql_payload_from_request(payload)
    project = await load_project_or_404(session, built["project_id"])
    await assert_member_strict(session, project, current_user)
    action_kind = "create" if built["creating"] else "update"
    granted = await check_grant(
        session, user_id=current_user.id, conversation_id=conv.id,
        project_id=project.id, capability="sql", action=action_kind,
    )
    if not granted:
        return {"requires_grant": True}
    before = None
    target = {
        "project_id": project.id,
        "operation_id": built["operation_id"],
        "bind_example_id": built["bind_example_id"],
        "name": built.get("name"),
        "datasource_id": built.get("datasource_id"),
    }
    op = None
    ex_row = None
    effective_ds_id = built.get("datasource_id")
    if not built["creating"]:
        op = (await session.execute(
            _sa_select(BankOperation).where(
                BankOperation.id == built["operation_id"],
                BankOperation.project_id == project.id,
            ).limit(1)
        )).scalars().first()
        if op is None:
            raise AppError(ErrorCode.NOT_FOUND, "目标操作不存在",
                           key="errors.aiAssistant.deleteTargetNotFound")
        # C8 是「SQL 操作」能力：命中的必须是 db_query。把 sql_text 写进
        # http_request 操作会留下 op_type 与字段自相矛盾的脏行（人类 PUT
        # 按 op_type 校验字段，AI 路径此前不校验）。
        if op.op_type != "db_query":
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "更新只支持 SQL 查询操作（db_query）",
                key="errors.aiAssistant.invalidForm",
            )
        # update 只改 SQL（审计 Important 6）：载荷里声明了 name/datasource
        # 就必须与库中一致，否则「确认卡显示换名换源、执行只改 SQL」。
        if built.get("name") is not None and built["name"] != op.name:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "更新只支持修改 SQL 文本，名称与当前值不一致",
                key="errors.aiAssistant.invalidForm",
            )
        if (built.get("datasource_id") is not None
                and built["datasource_id"] != op.datasource_id):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "更新只支持修改 SQL 文本，数据源与当前值不一致",
                key="errors.aiAssistant.invalidForm",
            )
        before = op.sql_text
        # 真值下发（审计 Minor 9）：执行清单里的 name/datasource 只能来自
        # 服务端，不能信客户端请求体。
        target["name"] = op.name
        target["datasource_id"] = op.datasource_id
        effective_ds_id = built.get("datasource_id") or op.datasource_id
    else:
        # 挂接目标预检（审计 M-2）：preview 只回显 id 时，跨项目/已删除的
        # 目标也会显示「预览通过」，到 apply 才 400。这里与 apply 同源校验
        # 存在性 + 归属 + 10 步上限，并把服务端解析出的示例名下发。
        bind_example_id = built.get("bind_example_id")
        if not isinstance(bind_example_id, int):
            raise AppError(
                ErrorCode.BAD_REQUEST, "缺少挂接目标（bind_example_id）",
                key="errors.aiAssistant.invalidForm",
            )
        ex_row, why = await _load_example_target(
            session, bind_example_id, project.id,
        )
        if ex_row is None:
            raise AppError(
                ErrorCode.BAD_REQUEST, why or "挂接目标不可用",
                key="errors.aiAssistant.invalidForm",
            )
        if len(list(ex_row.pre_steps or [])) >= MAX_PRE_STEPS:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"该示例的前置步骤已达上限（{MAX_PRE_STEPS} 条），无法再挂接",
                key="errors.aiAssistant.invalidForm",
                params={"p1": str(MAX_PRE_STEPS)},
            )
        target["example_name"] = ex_row.name
    # 数据源编辑闸（审计 Critical 1）：人类建/改操作走的正是这一段
    if effective_ds_id is not None:
        await assert_c8_datasource(session, project, effective_ds_id, current_user)
    return {
        "requires_grant": False,
        # 摘要含 pre-image（审计 P0-2/P0-3）：与签票/apply 同一入口。
        "payload_digest": (
            sql_payload_digest(built, op=op) if not built["creating"]
            else sql_payload_digest(built, ex=ex_row)
        ),
        "creating": bool(built["creating"]),
        "target": target,
        "before": before,
        "after": built["sql_text"],
    }


@router.post("/actions/sql/apply")
async def apply_sql_operation(
    payload: SqlApplyRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C8 执行（M-3 接线）：RBAC → 服务层（授权 → 票据 → 建/改）→ 审计。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    built = _build_sql_payload_from_request(payload)
    project = await load_project_or_404(session, built["project_id"])
    await assert_member_strict(session, project, current_user)
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=current_user, conversation_id=conv.id,
        project_id=project.id, payload=built,
        token=payload.confirm_token,
    )
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST, err or "执行被拒绝",
            key="errors.aiAssistant.applyRejected",
        )
    # 业务审计（同人类路径一张表）：before/after 从 AIAction 行取——
    # 服务层写库后 ORM 已污染，与 M-2 同一教训。
    from app.models.ai_action import AIAction as _AA
    from app.services.audit_writer import write_audit

    _act = await session.get(_AA, action_id)
    _snap_b = dict((_act.snapshot_before if _act is not None else None) or {})
    _snap_a = dict((_act.snapshot_after if _act is not None else None) or {})
    _creating = bool(built["creating"])
    await write_audit(
        session,
        project_id=project.id,
        user=f"ai:{current_user.username}"[:50],
        # create 必须记 create（审计 Important 4）：此前一律记 update，
        # 审计里「新建」与「修改」分不开，对账失去意义。
        action="create" if _creating else "update",
        resource_type="bank_operation",
        # 不写 0 哨兵：0 不是任何操作的真 id，落库只会制造脏数据。
        resource_id=(_act.target_id if _act is not None else None),
        # 名称取服务端写入的真值（AIAction 快照），不信客户端载荷
        resource_name=str(_snap_a.get("name") or ""),
        snapshot_before=(
            None if _creating else
            {"sql_text": _snap_b.get("sql_text"), "via": "ai_assistant"}
        ),
        snapshot_after={"sql_text": _snap_a.get("sql_text"),
                        "via": "ai_assistant"},
    )
    await session.commit()
    op_id = (built.get("operation_id") if not built["creating"]
             else built.get("operation_id_out"))
    return {"action_id": action_id, "applied": True,
            "operation_id": op_id}


@router.post("/actions/examples/{example_id}/preview")
async def preview_template_apply(
    example_id: int,
    payload: TemplateApplyRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C4/C5 预览：算载荷摘要 + diff 材料；未授权返回 requires_grant。

    M-3 接线：载荷类型按 response_body / pre_steps 二选一路由（C5 从这里
    起走与 C4 同一条 preview → 签票 → apply 链），授权键跟着 capability 走。
    """
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    kind = _template_payload_kind(payload.response_body, payload.pre_steps)
    from app.models.example import ApiExample as _Ex
    from sqlalchemy import select as _select

    ex = (await session.execute(
        _select(_Ex).where(_Ex.id == example_id).limit(1)
    )).scalars().first()
    if ex is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"响应模板 {example_id} 不存在",
            key="errors.example.notFound",
            params={"p1": str(example_id)},
        )
    from sqlalchemy import select as _sel

    from app.models.api import Api as _Api

    api = (await session.execute(
        _sel(_Api).where(_Api.id == ex.api_id).limit(1)
    )).scalars().first()
    if api is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"API {ex.api_id} 不存在",
            key="errors.api.notFound",
            params={"p1": str(ex.api_id)},
        )
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    granted = await check_grant(
        session, user_id=current_user.id, conversation_id=conv.id,
        project_id=project.id, capability=kind, action="update",
    )
    if not granted:
        return {"requires_grant": True}
    if kind == "pre_steps":
        built = await _build_pre_steps_or_400(
            session=session,
            example_id=ex.id, project_id=project.id,
            pre_steps=payload.pre_steps,
        )
        before = ex.pre_steps
        after = payload.pre_steps
    else:
        built = build_template_payload(
            example_id=ex.id, project_id=project.id,
            response_body=payload.response_body or "",
        )
        before = ex.response_body
        after = payload.response_body
    return {
        "requires_grant": False,
        # 与签票/apply 同一口径（含 pre-image）：客户端把这份摘要原样回传，
        # 服务端三次重算都带上当时的库内旧值，任一窗口内的并发修改都会露馅。
        "payload_digest": template_payload_digest(built, ex),
        "target": {"example_id": ex.id, "name": ex.name,
                   "project_id": project.id},
        "before": before,
        "after": after,
        "kind": kind,
    }


@router.post("/actions/examples/{example_id}/apply")
async def apply_template(
    example_id: int,
    payload: TemplateApplyRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """C4 接受执行：两道门 + 载荷构造 + 服务层校验全走 write_actions。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    from sqlalchemy import select as _sel

    from app.models.api import Api as _Api
    from app.models.example import ApiExample as _Ex

    ex = (await session.execute(
        _sel(_Ex).where(_Ex.id == example_id).limit(1)
    )).scalars().first()
    if ex is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"响应模板 {example_id} 不存在",
            key="errors.example.notFound",
            params={"p1": str(example_id)},
        )
    api = (await session.execute(
        _sel(_Api).where(_Api.id == ex.api_id).limit(1)
    )).scalars().first()
    if api is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"API {ex.api_id} 不存在",
            key="errors.api.notFound",
            params={"p1": str(ex.api_id)},
        )
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    kind = _template_payload_kind(payload.response_body, payload.pre_steps)
    if kind == "pre_steps":
        built = await _build_pre_steps_or_400(
            session=session,
            example_id=ex.id, project_id=project.id,
            pre_steps=payload.pre_steps,
        )
    else:
        built = build_template_payload(
            example_id=ex.id, project_id=project.id,
            response_body=payload.response_body or "",
        )
    ok, err, action_id = await confirm_and_apply_template(
        session, user=current_user, conversation_id=conv.id,
        project_id=project.id, payload=built, token=payload.confirm_token,
    )
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            err or "执行被拒绝",
            key="errors.aiAssistant.applyRejected",
        )
    # AI 代办的业务审计：与人类保存同一张审计表，username 前缀区分来源（M2）。
    # before/after 都从 AIAction 行取（审计 M-2）：confirm_and_apply_template
    # 已给 ex.response_body 赋新值——此刻读 ORM 拿到的是 after，before/after
    # 会双双失真成新值；action.snapshot_before 是赋值前记下的真 before。
    from app.services.audit_writer import write_audit

    from app.models.ai_action import AIAction as _AA

    _act = await session.get(_AA, action_id)
    _snap_b = dict((_act.snapshot_before if _act is not None else None) or {})
    _snap_a = dict((_act.snapshot_after if _act is not None else None) or {})
    # 快照键跟着 capability 走（M-3 接线）：pre_steps 动作没有 response_body。
    _key = "pre_steps" if kind == "pre_steps" else "response_body"
    await write_audit(
        session,
        project_id=project.id,
        user=f"ai:{current_user.username}"[:50],
        action="update",
        resource_type="example",
        resource_id=ex.id,
        resource_name=ex.name,
        snapshot_before={_key: _snap_b.get(_key), "via": "ai_assistant"},
        snapshot_after={_key: _snap_a.get(_key), "via": "ai_assistant"},
    )
    await session.commit()
    return {"action_id": action_id, "applied": True}


@router.post("/actions/{action_id}/undo")
async def undo_action(
    action_id: int,
    payload: UndoRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """一次性撤销：归属校验（user/conversation/project）在服务层。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    # 项目归属取自动作行本身：请求方无需（也不允许）指定项目
    from sqlalchemy import select as _sel

    from app.models.ai_action import AIAction as _AA

    action = (await session.execute(
        _sel(_AA).where(_AA.id == action_id).limit(1)
    )).scalars().first()
    if action is None or action.conversation_id != conv.id or action.user_id != current_user.id:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "撤销目标不存在或不属于当前会话",
            key="errors.aiAssistant.undoNotFound",
        )
    # 成员资格（审计 I3）：被移出项目后不得再撤销该项目内的写动作。
    # project 级动作（建项目）project_id 为空、项目本身即目标，跳过；
    # 其余按 action.project_id 校验——action 不可伪造（归属已验），这是
    # 足够的定位键。
    if action.project_id is not None:
        project = await load_project_or_404(session, action.project_id)
        await assert_member_strict(session, project, current_user)
    # 按 capability 分派撤销实现：project 创建 → 删项目；
    # response_template / pre_steps → 恢复 before；sql → 删操作/恢复 SQL。
    # 分支必须穷举 capability（审计 I-2）："sql" 落模板撤销会按 target_id
    # 去查 ApiExample（BankOperation.id 撞号时甚至误改无辜模板）——
    # 未知 capability 显式拒绝，绝不摸黑回落。
    if action.capability == "project":
        ok, err = await _undo_project_create(
            session, user=current_user, conversation_id=conv.id,
            action_id=action_id,
        )
    elif action.capability == "sql":
        ok, err = await _undo_sql_operation(
            session, user=current_user, conversation_id=conv.id,
            project_id=action.project_id, action_id=action_id,
        )
    elif action.capability in ("response_template", "pre_steps"):
        ok, err = await undo_template_apply(
            session, user=current_user, conversation_id=conv.id,
            project_id=action.project_id, action_id=action_id,
        )
    else:
        return {"undone": False, "error": f"未知动作类型 {action.capability}"}
    if not ok:
        raise AppError(
            ErrorCode.CONFLICT,
            err or "撤销被拒绝",
            key="errors.aiAssistant.undoRejected",
        )
    # 撤销也是一次删除/回滚，必须留痕（与 apply 同一约束，username ai: 前缀）。
    # 名称/内容从动作行自身的 payload / snapshot_before 取（撤销时项目还没删）。
    from app.services.audit_writer import write_audit
    from app.services.recycle import RESTORE_BLOCKED_KEY

    audit_user = f"ai:{current_user.username}"[:50]
    if action.capability == "project":
        # 项目级动作 project_id=None（项目本身就是目标）；FK 上 SET NULL，
        # 删除项目这条审计的生命周期独立于被删项目（audit_log 模型注释口径）。
        await write_audit(
            session, project_id=None,
            user=audit_user, action="delete",
            resource_type="project", resource_id=action.target_id,
            resource_name=str((action.payload or {}).get("name") or ""),
            snapshot_before={"undone_action_id": action_id,
                             "via": "ai_assistant",
                             RESTORE_BLOCKED_KEY: "ai_undo_marker"},
            snapshot_after=None,
        )
    elif action.capability == "sql":
        # SQL 撤销的审计（审计 Important 4）：此前落进下面 example 分支，
        # 记成 `update example <op_id>`——对象类型与 id 都指错，还能被
        # /audit/{id}/restore 当成示例去还原，制造二次误导审计。
        # create 的撤销是**删操作行**，所以记 delete；update 的撤销是回滚
        # SQL，记 update。名称从 AIAction 快照取（create 撤销后行已不在）。
        _creating = bool((action.payload or {}).get("creating"))
        _after = dict(action.snapshot_after or {})
        await write_audit(
            session, project_id=action.project_id,
            user=audit_user,
            action="delete" if _creating else "update",
            resource_type="bank_operation", resource_id=action.target_id,
            resource_name=str(_after.get("name") or ""),
            snapshot_before={"undone_action_id": action_id,
                             "via": "ai_assistant",
                             RESTORE_BLOCKED_KEY: "ai_undo_marker"},
            snapshot_after=(
                None if _creating else
                {"sql_text": (action.snapshot_before or {}).get("sql_text"),
                 "via": "ai_assistant"}
            ),
        )
    else:
        # 恢复目标 = action.snapshot_before 全量（审计 I-4）：C4 恢复
        # response_body、C5 恢复 pre_steps——快照本身就是这次撤销恢复的
        # 内容，引用它而不是硬编码某个键（C5 动作没有 response_body 键，
        # 硬编码会让审计 after 记 null，回答不了「恢复了什么」）。
        before = dict(action.snapshot_before or {})
        example_name = str(before.pop("example_name", "") or "")
        await write_audit(
            session, project_id=action.project_id,
            user=audit_user, action="update",
            resource_type="example", resource_id=action.target_id,
            resource_name=example_name,
            snapshot_before={"undone_action_id": action_id,
                             "via": "ai_assistant",
                             RESTORE_BLOCKED_KEY: "ai_undo_marker"},
            snapshot_after={**before, "via": "ai_assistant"},
        )
    await session.commit()
    return {"undone": True}


# ---------------------------------------------------------------------------
# AI Assistant V2 workflow API. V1 assistant routes are retained only as
# implementation history during the current development branch; the frontend
# is switched to these task-oriented endpoints.
# ---------------------------------------------------------------------------
from app.models.ai_workflow import AIWorkflowTask
from app.services.ai_assistant.v2.workflow import (
    WorkflowError as V2WorkflowError,
    approve_step as v2_approve_step,
    list_tasks as v2_list_tasks,
    owned_task as v2_owned_task,
    request_cancel as v2_request_cancel,
    step_approval_digest as v2_step_approval_digest,
    task_steps as v2_task_steps,
)


class V2StepRead(BaseModel):
    step_key: str
    tool_name: str
    status: str
    input: dict[str, Any]
    depends_on: list[str] = Field(default_factory=list)
    output: dict[str, Any] | None = None
    error_code: str | None = None
    approval_digest: str | None = None
    attempts: int


class V2TaskRead(BaseModel):
    id: int
    request_text: str
    plan: dict[str, Any]
    goal: str
    summary: str
    status: str
    project_id: int | None
    created_at: datetime
    updated_at: datetime
    steps: list[V2StepRead] = Field(default_factory=list)
    clarifications: list[dict[str, Any]] = Field(default_factory=list)


class V2StepApproval(BaseModel):
    digest: str = Field(min_length=64, max_length=64)


def _v2_task_status(task: AIWorkflowTask) -> str:
    return task.status


async def _v2_task_response(session: AsyncSession, task: AIWorkflowTask) -> V2TaskRead:
    steps = await v2_task_steps(session, task_id=task.id)
    return V2TaskRead(
        id=task.id, request_text=task.request_text, plan=task.plan_json,
        goal=task.goal, summary=task.summary, status=task.status,
        project_id=task.project_id, created_at=task.created_at,
        updated_at=task.updated_at,
        clarifications=(task.plan_json or {}).get('clarifications', []),
        steps=[V2StepRead(
            step_key=s.step_key, tool_name=s.tool_name, status=s.status,
            input=s.input_json, depends_on=s.dependency_keys or [], output=s.output_json, error_code=s.error_code,
            approval_digest=(
                v2_step_approval_digest(task, s)
                if task.status != "needs_clarification"
                and s.status in {"pending", "awaiting_approval"}
                else None
            ),
            attempts=s.attempts,
        ) for s in steps],
    )


@router.get("/v2/tasks", response_model=list[V2TaskRead])
async def list_v2_tasks(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    conversation_id: int | None = None,
):
    tasks = await v2_list_tasks(
        session, user_id=current_user.id, conversation_id=conversation_id,
    )
    return [await _v2_task_response(session, task) for task in tasks]


@router.get("/v2/tasks/{task_id}", response_model=V2TaskRead)
async def get_v2_task(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在") from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/cancel", response_model=V2TaskRead)
async def cancel_v2_task(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    try:
        task = await v2_request_cancel(
            session, task_id=task_id, user_id=current_user.id
        )
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "当前任务无法取消") from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/steps/{step_key}/approve", response_model=V2TaskRead)
async def approve_v2_task_step(
    task_id: int,
    step_key: str,
    payload: V2StepApproval,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    try:
        await v2_approve_step(
            session, task_id=task_id, step_key=step_key,
            user_id=current_user.id, digest=payload.digest,
        )
        task = await v2_owned_task(
            session, task_id=task_id, user_id=current_user.id
        )
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "任务步骤审批失败") from exc
    return await _v2_task_response(session, task)


class V2PlanRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    project_id: int | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    locale: str = "zh-CN"
    selected_config_id: int | None = None


class V2PlanResponse(BaseModel):
    task: V2TaskRead
    conversation_id: int
    plan: dict[str, Any]
    issues: list[dict[str, Any]] = Field(default_factory=list)


@router.post("/v2/plan", response_model=V2PlanResponse)
async def plan_v2_task(
    payload: V2PlanRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Turn natural language into a reviewed, durable V2 task plan."""
    from app.services.ai_assistant.v2.planner import (
        _safe_page_context, build_planner_messages, parse_and_review_plan,
    )
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import create_task as create_v2_task
    from app.services.ai_assist import _call_llm, get_last_model, get_last_usage
    from app.services.ai_usage import record_usage

    conversation = None
    if payload.selected_config_id is not None:
        selected_row = await session.get(AIConfig, payload.selected_config_id)
        if (selected_row is None or selected_row.scope != "system"
                or not selected_row.allow_personal_use or not selected_row.is_enabled):
            raise AppError(ErrorCode.BAD_REQUEST, "所选 AI 配置已不可用，请重新选择")
    if payload.conversation_id is not None:
        conversation = await conv_service.get_owned_conversation(
            session, conversation_id=payload.conversation_id, user_id=current_user.id
        )
        if "selected_config_id" in payload.model_fields_set:
            conversation.selected_config_id = payload.selected_config_id
            await session.commit()
    else:
        conversation = await conv_service.create_global_conversation(
            session, user_id=current_user.id, title=payload.message[:50],
            selected_config_id=payload.selected_config_id,
        )
    target = await resolve_visible_project(session, current_user, payload.project_id)
    if payload.project_id is not None and target is None:
        raise AppError(ErrorCode.FORBIDDEN, "无权访问指定项目")
    settings = await resolve_ai_settings(
        session, target,
        user=current_user,
        preferred_config_id=conversation.selected_config_id if target is None else None,
    )
    if settings is None:
        raise AppError(ErrorCode.BAD_REQUEST, "请先配置可用的 AI 模型")
    registry = build_registry(session, current_user)
    safe_context = _safe_page_context({**payload.context, "project_id": target})
    messages = build_planner_messages(
        request=payload.message,
        context=safe_context,
        registry=registry,
        locale=payload.locale,
    )
    try:
        raw = await _call_llm(settings, messages)
        cfg = await session.get(AIConfig, settings.ai_config_id) if settings.ai_config_id else None
        await record_usage(
            session, project_id=target, user_id=current_user.id,
            model=get_last_model() or settings.model,
            usage=get_last_usage(), cfg=cfg,
        )
        plan, review = parse_and_review_plan(raw, registry=registry, locale=payload.locale)
    except Exception as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "AI 任务规划失败，请调整描述后重试") from exc
    task = await create_v2_task(
        session, user_id=current_user.id, conversation_id=conversation.id,
        project_id=target, plan=plan, request_text=payload.message,
        context=safe_context,
    )
    # V2 planning is part of the global assistant conversation, not an isolated
    # task page. Persist both turns so history switching can restore the prompt
    # and the generated plan summary alongside the durable task record.
    session.add(AIMessage(
        conversation_id=conversation.id,
        role="user",
        content=payload.message,
        context=safe_context,
    ))
    session.add(AIMessage(
        conversation_id=conversation.id,
        role="assistant",
        content=plan.summary,
        context=safe_context,
        ai_config_id=settings.ai_config_id,
        meta={"workflow_task_id": task.id, "workflow_status": task.status,
              "goal": task.goal},
    ))
    conversation.updated_at = datetime.now().astimezone()
    await session.commit()
    if review.blocking_errors:
        # Persist invalid proposals as blocked tasks so the original prompt, plan
        # and diagnostics remain editable instead of disappearing in an HTTP error.
        task.status = "blocked"
        for step in await v2_task_steps(session, task_id=task.id):
            step.status = "blocked"
            issue = next(
                (item for item in review.blocking_errors
                 if item.step_id in {step.step_key, "__task__"}),
                None,
            )
            step.error_code = issue.code if issue else "plan_validation_failed"
        await session.commit()
        await session.refresh(task)
    return V2PlanResponse(
        task=await _v2_task_response(session, task),
        conversation_id=conversation.id,
        plan=plan.model_dump(mode="json", by_alias=True),
        issues=[{
            "step_id": issue.step_id, "code": issue.code,
            "path": list(issue.path), "message": issue.message,
            "severity": issue.severity,
        } for issue in review.issues],
    )


@router.post("/v2/tasks/{task_id}/run", response_model=V2TaskRead)
async def run_v2_task_step(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Run at most one ready step; callers poll task state between steps."""
    from app.deps import can_write_project
    from app.models.api import Api
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import (
        WorkflowError, execute_next_step,
    )

    task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    registry = build_registry(session, current_user)

    async def authorize_step(task_row, step_row, validated_input):
        definition = registry.get(step_row.tool_name)
        if definition is None:
            raise WorkflowError("tool_unavailable")
        project_id = getattr(validated_input, "project_id", None)
        if project_id is None and getattr(validated_input, "api_id", None) is not None:
            api = await session.get(Api, validated_input.api_id)
            if api is None:
                raise WorkflowError("api_not_found")
            project_id = api.project_id
        if definition.requires_project:
            project = await session.get(Project, project_id) if project_id else None
            if project is None or not await can_write_project(session, project, current_user):
                raise WorkflowError("project_write_forbidden")
        if task_row.conversation_id is None:
            raise WorkflowError("conversation_missing")
        if definition.capability and not await check_grant(
            session, user_id=current_user.id,
            conversation_id=task_row.conversation_id,
            project_id=project_id,
            capability=definition.capability, action="create",
        ):
            raise WorkflowError("capability_grant_required")

    try:
        task = await execute_next_step(
            session, task_id=task_id, user_id=current_user.id,
            worker_id=f"request-user-{current_user.id}",
            registry=registry, authorize=authorize_step,
        )
    except WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "任务当前无法执行") from exc
    return await _v2_task_response(session, task)


def _v2_output_pointer(output: Any, pointer: str) -> Any:
    """Resolve the restricted JSON Pointer used by a typed step-output reference."""
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return None
    current = output
    for segment in pointer[1:].split("/"):
        if isinstance(current, dict):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            index = int(segment)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


@router.post("/v2/tasks/{task_id}/steps/{step_key}/grant", response_model=V2TaskRead)
async def grant_v2_step_capability(
    task_id: int,
    step_key: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Grant the conversation-scoped create capability for an explicitly selected step."""
    from app.deps import can_write_project
    from app.models.api import Api
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.v2.tools import build_registry

    task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    if task.conversation_id is None:
        raise AppError(ErrorCode.BAD_REQUEST, "任务会话不存在")
    steps = await v2_task_steps(session, task_id=task.id)
    step = next((s for s in steps if s.step_key == step_key), None)
    if step is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务步骤不存在")
    registry = build_registry(session, current_user)
    definition = registry.get(step.tool_name)
    if definition is None or not definition.capability:
        raise AppError(ErrorCode.BAD_REQUEST, "该步骤不需要能力授权")
    project_id = None
    raw = step.input_json or {}
    raw_project = raw.get("project_id")
    if isinstance(raw_project, int):
        project_id = raw_project
    elif isinstance(raw_project, dict) and raw_project.get("$ref") == "step_output":
        prior = next((s for s in steps if s.step_key == raw_project.get("step_id")), None)
        if prior and isinstance(prior.output_json, (dict, list)):
            resolved_project = _v2_output_pointer(
                prior.output_json, raw_project.get("path", "")
            )
            project_id = resolved_project if type(resolved_project) is int else None
    raw_api = raw.get("api_id")
    api_id = raw_api if isinstance(raw_api, int) else None
    if isinstance(raw_api, dict) and raw_api.get("$ref") == "step_output":
        prior = next((s for s in steps if s.step_key == raw_api.get("step_id")), None)
        if prior and isinstance(prior.output_json, (dict, list)):
            resolved_api = _v2_output_pointer(
                prior.output_json, raw_api.get("path", "")
            )
            api_id = resolved_api if type(resolved_api) is int else None
    if project_id is None and isinstance(api_id, int):
        api = await session.get(Api, api_id)
        project_id = api.project_id if api else None
    if project_id is not None:
        project = await session.get(Project, project_id)
        if project is None or not await can_write_project(session, project, current_user):
            raise AppError(ErrorCode.FORBIDDEN, "无权授权该项目的 AI 操作")
    await authorize_grant(
        session, user_id=current_user.id,
        conversation_id=task.conversation_id, project_id=project_id,
        capability=definition.capability, action="create",
    )
    await session.commit()
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/pause", response_model=V2TaskRead)
async def pause_v2_task(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.ai_assistant.v2.workflow import pause_task
    try:
        task = await pause_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "当前任务无法暂停") from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/resume", response_model=V2TaskRead)
async def resume_v2_task(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.ai_assistant.v2.workflow import resume_task
    try:
        task = await resume_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "当前任务无法恢复") from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/steps/{step_key}/retry", response_model=V2TaskRead)
async def retry_v2_task_step(
    task_id: int,
    step_key: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.ai_assistant.v2.workflow import retry_failed_step
    try:
        task = await retry_failed_step(
            session, task_id=task_id, step_key=step_key, user_id=current_user.id
        )
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "当前步骤无法重试") from exc
    return await _v2_task_response(session, task)


class V2PlanEditRequest(BaseModel):
    plan: dict[str, Any]


@router.put("/v2/tasks/{task_id}/plan", response_model=V2TaskRead)
async def edit_v2_task_plan(
    task_id: int,
    payload: V2PlanEditRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import replace_plan

    try:
        plan = TaskPlan.model_validate(payload.plan)
        registry = build_registry(session, current_user)
        review = registry.review(plan)
        if review.blocking_errors:
            raise V2WorkflowError("invalid_plan")
        task = await replace_plan(
            session, task_id=task_id, user_id=current_user.id, plan=plan
        )
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "任务计划无法保存，请检查步骤和输入") from exc
    except Exception as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "任务计划格式无效") from exc
    return await _v2_task_response(session, task)

class V2ClarificationAnswers(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


@router.post(
    "/v2/tasks/{task_id}/clarifications",
    response_model=V2TaskRead,
)
async def answer_v2_task_clarifications(
    task_id: int,
    payload: V2ClarificationAnswers,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Apply user answers only to declared, validated plan input paths."""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import replace_plan

    try:
        # Lock the task while reading its current plan so a concurrent edit or
        # answer cannot be overwritten by this clarification submission.
        task = await v2_owned_task(
            session, task_id=task_id, user_id=current_user.id, lock=True,
        )
        plan = TaskPlan.model_validate(task.plan_json)
        if task.status != "needs_clarification" or not plan.needs_input:
            raise ValueError("task does not need clarification")
        questions = {item.key: item for item in plan.clarifications}
        unknown = set(payload.answers) - set(questions)
        if unknown:
            raise ValueError("unknown clarification key")
        missing = {
            key for key, question in questions.items()
            if question.required and key not in payload.answers
        }
        if missing:
            raise ValueError("required clarification is missing")

        step_inputs = {
            step.step_id: step.input
            for step in plan.steps
        }
        for key, answer in payload.answers.items():
            question = questions[key]
            if not question.step_id or not question.field_path:
                raise ValueError("clarification has no declared input target")
            segments = question.field_path.split(".")[1:]
            if not segments:
                raise ValueError("invalid clarification input target")
            target = step_inputs[question.step_id]
            for segment in segments[:-1]:
                child = target.get(segment)
                if child is None:
                    child = {}
                    target[segment] = child
                if not isinstance(child, dict):
                    raise ValueError("clarification path conflicts with existing input")
                target = child
            target[segments[-1]] = answer

        updated_steps = [
            step.model_copy(update={"input": step_inputs[step.step_id]})
            for step in plan.steps
        ]
        remaining = [
            question for question in plan.clarifications
            if question.key not in payload.answers
        ]
        updated = TaskPlan.model_validate({
            **plan.model_dump(mode="python", by_alias=True),
            "steps": [step.model_dump(mode="python", by_alias=True) for step in updated_steps],
            "clarifications": [
                question.model_dump(mode="python", by_alias=True)
                for question in remaining
            ],
        })
        registry = build_registry(session, current_user)
        review = registry.review(updated)
        if review.blocking_errors:
            raise ValueError("clarification answers do not produce a valid plan")
        task = await replace_plan(
            session, task_id=task_id, user_id=current_user.id, plan=updated,
        )
    except V2WorkflowError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "任务当前无法补充信息") from exc
    except Exception as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "补充信息无效，请检查必填项和输入格式",
        ) from exc
    return await _v2_task_response(session, task)

