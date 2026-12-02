"""全局 AI 助手路由（不挂项目）。

前缀 ``/ai/assistant``，由 main.py 以 ``/api/v1`` 挂载。
P1 只有会话管理；能力路由与 SSE 在后续任务加入本文件。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, get_session
from app.deps import get_current_user
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowTask
from app.models.project import Project
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings, user_may_use_config
from app.services.ai_assistant import observability as _obs
from app.services.system_settings import DEFAULT_IMAGE_PER_MESSAGE_MAX
from app.services.ai_assistant.v2.workflow import (
    WorkflowError as V2WorkflowError,
    approve_step as v2_approve_step,
    list_tasks as v2_list_tasks,
    owned_task as v2_owned_task,
    request_cancel as v2_request_cancel,
    step_digest as v2_step_digest,
    task_steps as v2_task_steps,
    update_step_input as v2_update_step_input,
)
from app.services.ai_assistant.v2.body_text import summarize_body
from app.services.ai_assistant.v2.delete_tools import IMPACT_TOOL_NAMES
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS
from app.services.ai_assistant.v2.tool_forms import (
    PROJECT_DATASOURCES_OPTION_SOURCE,
    TOOL_FORMS,
    FormOption,
    build_step_form,
)
from app.deps import (
    assert_member_strict,
    can_write_project,
    load_project_or_404,
)
from app.services.ai_assistant import conversations as conv_service
from app.services.ai_assistant.permissions import (
    PERMISSION_ACTIONS,
    PERMISSION_DENIED_ERROR_CODE,
    PermissionAction,
    action_for_grant,
    ensure_action_allowed,
    permission_denied_error,
    ensure_permission_or_403,
    load_permissions,
    permission_denied_message,
    set_permissions,
)
from sqlalchemy import select as _sa_select, update as _sa_update

from app.services.ai_assistant.authorize import (
    CAPABILITIES, authorize_grant, check_grant,
)
from app.services.ai_assistant.v1_shutdown import (
    generation_allowed, require_delete_write, require_v1_write,
)
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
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
    delete_target_versions,
    sql_payload_digest,
    TargetVersionConflict,
    target_version_token,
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
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.services.confirm_token import bind_versions as bind_token_versions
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



class AIPermissionsRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_create: bool = Field(strict=True)
    allow_update: bool = Field(strict=True)
    allow_delete: bool = Field(strict=True)
    allow_datasource_query: bool = Field(strict=True)


class AIPermissionsUpdate(AIPermissionsRead):
    pass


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
    # 不设上限：超长粘贴 422 会丢草稿。资源上界改在
    # 路由入口截断：收下请求立刻截到 MESSAGE_LIMIT 再进 runner，
    # 窗口函数/分词永远只见到 4000 字。1MB 粘贴实测从卡 5s 降到毫秒级。
    message: str = Field(min_length=1)
    locale: str = "zh-CN"
    context: dict[str, Any] = Field(default_factory=dict)
    selected_config_id: int | None = None
    # 显式目标门：写动作（C4/C5）的目标条目由前端显式指认（plan 响应
    # targets 恰一个 client_id 时带回）。后端不假设前端会带——带了才允许写。
    target_client_id: str | None = Field(default=None, min_length=1, max_length=64)
    target_example_id: int | None = Field(default=None, gt=0)
    # 本次消息附带的 AI 图片 id（上传接口返回，尚未绑定）
    image_ids: list[int] = Field(default_factory=list)
    # 统一入口 当前页面状态与生成补充说明。page_state 只作意图先验，
    # 解析失败按 None 处理（仍回答）；两者都只进 runner 的派生态，不落库。
    page_state: dict[str, Any] | None = None
    generation_hint: str | None = None


class AssistantConfigRead(BaseModel):
    configured: bool
    name: str | None = None
    model: str | None = None
    source: str | None = None
    # 会话 pin 存在但已不可用（停用/删除/授权撤销）→ 前端提示重选，不自动换
    selected_config_invalid: bool = False
    # 图片保留天数（前端提示「保留 N 天后自动清理」）
    image_retention_days: int = 7
    # 总开关：关闭后前端隐藏三入口，后端上传仍独立返回 403。
    image_enabled: bool = True
    # 单条消息附图上限（与上传闸门/绑定闸门同一个系统设置，前端据此限选）。
    image_per_message_max: int = DEFAULT_IMAGE_PER_MESSAGE_MAX


class MessageImageRead(BaseModel):
    id: int
    width: int | None = None
    height: int | None = None
    expired: bool = False


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    meta: dict | None = None
    # 消息生命周期：text / action_card / tombstone。
    # 由会话服务按 meta 派生；旧行缺省 text，前端无需做版本判断。
    kind: str = "text"
    created_at: datetime
    # 用户消息附带的图片（批量查询，无 N+1）
    images: list[MessageImageRead] = Field(default_factory=list)


class MessageResumeRead(BaseModel):
    """resume 的返回值：只回报状态与消息身份，不夹带任何消息正文。"""

    status: str
    message_id: int


@router.post(
    "/conversations", status_code=status.HTTP_201_CREATED,
    response_model=ConversationRead,
)
async def create_conversation(
    payload: ConversationCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    # 创建与重命名同一口径：全空白标题 strip 后为空，历史列表里会出现
    # 一行无法辨认的无名会话（POST 目前没有前端调用方，但 API 契约要对齐）。
    clean_title = (payload.title or "").strip()[:conv_service.MAX_TITLE_LEN]
    if not clean_title:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "会话标题不能为空",
            key="errors.ai.conversationTitleRequired",
        )
    if payload.selected_config_id is not None:
        if await user_may_use_config(
                session, payload.selected_config_id, current_user) is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "所选 AI 配置不可用，请重新选择",
                key="errors.ai.selectedConfigUnavailable",
            )
    return await conv_service.create_global_conversation(
        session, user_id=current_user.id, title=clean_title,
        selected_config_id=payload.selected_config_id,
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
        if await user_may_use_config(
                session, payload.selected_config_id, current_user) is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "所选 AI 配置不可用，请重新选择",
                key="errors.ai.selectedConfigUnavailable",
            )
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


@router.delete(
    "/conversations/{conversation_id}/messages/{message_id}",
    response_model=MessageRead,
)
async def tombstone_message(
    conversation_id: int,
    message_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    status: Literal["completed", "cancelled"] = "cancelled",
):
    """删除动作卡 = 转墓碑，不物理删行。

        Query 参数只用两个终态枚举；非法值由 FastAPI 直接 422，不新增错误键。
    """
    return await conv_service.tombstone_message(
        session, conversation_id=conversation_id, message_id=message_id,
        user_id=current_user.id, status=status,
    )


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/resume",
    response_model=MessageResumeRead,
)
async def resume_message(
    conversation_id: int,
    message_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """从墓碑恢复消息；幂等，且绝不触发跨引擎重发。"""
    return await conv_service.resume_message(
        session, conversation_id=conversation_id, message_id=message_id,
        user_id=current_user.id,
    )


@router.get("/permissions", response_model=AIPermissionsRead)
async def get_ai_permissions(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """读取当前登录用户的四项开关；缺行与异常都按全关。"""
    return (await load_permissions(session, current_user.id)).as_dict()


@router.put("/permissions", response_model=AIPermissionsRead)
async def update_ai_permissions(
    payload: AIPermissionsUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """整体覆盖当前登录用户的四项开关；不按角色豁免、不接受请求体 user_id。"""
    flags = payload.model_dump()
    return (await set_permissions(
        session, current_user.id, **flags,
    )).as_dict()


@router.get("/config", response_model=AssistantConfigRead)
async def get_assistant_config(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    project_id: int | None = None,
    conversation_id: int | None = None,
):
    """当前用户做某类动作时会用到的配置（面板顶部展示）。

        project_id 可选：只用于收敛「用户真的看得见的项目」，
        不可见一律按无项目处理，免得拿别人的 project_id 探测项目是否存在。
        两级化后 project_id 不参与配置解析（项目级配置已删除）。

        conversation_id 可选：对话/规划实际用会话里 pinned
        的个人配置。面板若不带它，就会按「默认个人配置」判可发，而真实请求
        因陈旧选择返回未配置——按钮能点、发了就错。只认当前用户自己的会话，
        别人的 id 当作没传。
    """
    target = await resolve_visible_project(session, current_user, project_id)
    from app.services.ai_image_gate import image_enabled
    from app.services.system_settings import (
        DEFAULT_IMAGE_PER_MESSAGE_MAX, get_int_setting,
    )

    image_enabled_value = await image_enabled(session)
    image_retention_days = await get_int_setting(
        session, "ai_image_retention_days", 7,
    )
    image_per_message_max = await get_int_setting(
        session, "ai_image_per_message_max", DEFAULT_IMAGE_PER_MESSAGE_MAX,
    )
    preferred_config_id = None
    if conversation_id is not None:
        preferred_config_id = (await session.execute(
            _sa_select(AIConversation.selected_config_id).where(
                AIConversation.id == conversation_id,
                AIConversation.user_id == current_user.id,
            )
        )).scalar_one_or_none()
    settings = await resolve_ai_settings(
        session, target, user=current_user,
        preferred_config_id=preferred_config_id,
    )
    if settings is None:
        return AssistantConfigRead(
            configured=False,
            selected_config_invalid=preferred_config_id is not None,
            image_enabled=image_enabled_value,
            image_retention_days=image_retention_days,
            image_per_message_max=image_per_message_max,
        )
    name = None
    if settings.ai_config_id is not None:
        row = await session.get(AIConfig, settings.ai_config_id)
        name = row.name if row is not None else None
    return AssistantConfigRead(
        configured=True, name=name, model=settings.model, source=settings.source,
        image_enabled=image_enabled_value,
        image_retention_days=image_retention_days,
        image_per_message_max=image_per_message_max,
    )


@router.post("/stream")
async def assistant_stream(
    payload: AssistantStreamRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
    """SSE：上游整段返回，本端点按 80 字符分块下发（与模板助手同一口径）。"""
    # 入口截断：MESSAGE_LIMIT 口径，保留尾部（长粘贴的有效提问
    # 在后半段）。截断在进 runner 前完成——检索窗口函数、分词、持久化
    # 全部只见到 4000 字；同时保住 实测决策「超长粘贴不 422」。
    from app.services.ai_assistant.prompt import MESSAGE_LIMIT

    text = payload.message
    if len(text) > MESSAGE_LIMIT:
        text = text[-MESSAGE_LIMIT:]
    # 统一入口 page_state 走 的严格解析，非法载荷收敛成 None
    # （仍回答，不能把编辑器的坏状态变成 422/500）；hint 超过 4000 截断。
    # 两者都是派生态：只供 runner 路由/生成消费，绝不随消息落库。
    from app.services.ai_assistant.page_state import (
        parse_page_state, truncate_generation_hint,
    )

    parsed_page_state = parse_page_state(payload.page_state)
    page_state_payload = (
        parsed_page_state.state.model_dump()
        if parsed_page_state.state is not None
        else None
    )
    hint, _ = truncate_generation_hint(payload.generation_hint)
    # The V1 navigation/query path uses the same strict page-context allowlist
    # as the V2 planner. Never forward arbitrary client context into the runner.
    from app.services.ai_assistant.v2.planner import _safe_assistant_context
    safe_context = _safe_assistant_context(payload.context)
    # 托盘条目充实成 bundle（接口卡），供 C4/C5 的显式目标门与
    # 参考注入使用。/stream 的 bundle 只做展示层充实，不做 V2 的全树守卫
    # （守卫属 /v2/plan 的职责）。项目基准：托盘自带 project_id 优先。
    # bundle/target_api_id 是派生数据：经独立参数传 runner，**不进**
    # AIMessage.context 持久化（同一托盘每条消息重复存 8k 示例体是无谓膨胀）。
    from app.services.ai_assistant.context_budget import effective_context_window
    from app.services.ai_assistant.v2.context_bundle import build_context_bundle
    _stream_project = safe_context.get("project_id")
    _stream_settings = await resolve_ai_settings(
        session, _stream_project, user=current_user,
        preferred_config_id=payload.selected_config_id,
    )
    bundle = await build_context_bundle(
        session, current_user, _stream_project, safe_context,
        context_window=(
            effective_context_window(_stream_settings)
            if _stream_settings is not None else None
        ),
    )
    # F 项（project_activity）：问答路径也要知道用户刚手动做了什么。
    # 活动放在 bundle 里交给 runner（bundle 是派生数据，不进 AIMessage.context
    # 持久化，见下方注释）；project_id 先过 visible 收敛，避免托盘自带 id
    # 读到别的项目。没有项目或没有活动时不加键。
    from app.services.ai_assistant.v2.project_activity import (
        build_project_activity,
    )
    _stream_visible_project = await resolve_visible_project(
        session, current_user, _stream_project)
    _stream_activity = await build_project_activity(
        session, _stream_visible_project)
    if _stream_activity.text:
        bundle = {**bundle, "recent_activity": _stream_activity.text}
    # 显式目标解析：target_client_id 必须指向 bundle 里**可见**的 api 条目，
    # 解析出 target_api_id；指向 page/overlay/missing/不存在条目一律 None
    # （两条件缺一 → C4/C5 不写、走手册）。
    target_api_id: int | None = None
    if payload.target_client_id is not None:
        for raw_item, enriched in zip(
            safe_context.get("items") or [], bundle["items"], strict=False,
        ):
            if (raw_item.get("client_id") == payload.target_client_id
                    and raw_item.get("kind") == "api"
                    and not enriched.get("missing")
                    and enriched.get("bundle")):
                target_api_id = raw_item["id"]
                break
    if payload.selected_config_id is not None:
        if await user_may_use_config(
                session, payload.selected_config_id, current_user) is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "所选 AI 配置已不可用，请重新选择",
                key="errors.ai.selectedConfigUnavailable",
            )
    # 权限快照由服务端唯一 loader 读取；路由显式传入，runner 的
    # ``permissions=None`` 只按全关处理（不能当「跳过检查」）。
    permissions = await load_permissions(session, current_user.id)
    try:
        turn = await run_assistant_turn(
            session, current_user,
            conversation_id=payload.conversation_id,
            message=text,
            locale=payload.locale,
            context=safe_context,
            selected_config_id=payload.selected_config_id,
            selected_config_provided="selected_config_id" in payload.model_fields_set,
            target_api_id=target_api_id,
            target_example_id=payload.target_example_id,
            context_bundle=bundle,
            raw_items=safe_context.get("items") or [],
            image_ids=payload.image_ids,
            page_state=page_state_payload,
            generation_hint=hint,
            permissions=permissions,
        )
    except ValueError as exc:
        # bind_images 的四项校验失败 → 统一 400（保留 i18n 键）
        raise app_error_from_value_error(exc, ErrorCode.BAD_REQUEST) from exc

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
            # 生成降级说明：前端作为「提示行」渲染，不是错误态
            "notice": turn.notice,
            # 计划目标申报（徽标渲染数据；空列表=无申报）
            "plan_targets": turn.plan_targets,
            "plan_context_usage": turn.plan_context_usage,
            # 服务端权限拒绝（固定顺序）；与 AIMessage.meta 同源。
            "permission_denied": turn.permission_denied,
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
# 写操作动作端点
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
        改 SQL，不能让确认卡显示「换名/换源」而实际不动。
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
    """build_pre_steps_payload 的 400 口径包装 + **归属闸**。

        服务层抛 ValueError 是既定契约（纯函数好单测），端点必须转 400
        此前三处直接调用，>10 步时未捕获 → 500 internal_error。

        归属闸：生成侧的白名单只保护「模型产出」那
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
    """服务端重查删除目标的实时名称。

        preview / 签票 / apply 三处的名称快照同源：都是「此刻查库」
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


async def _require_delete_write(
    session: AsyncSession, target_type: str | None,
) -> None:
    """C7 写门：对象域 ∪ delete 域的组合判。

        判据（含未知类型放行给上游 400 的口径）只有 ``v1_shutdown`` 一份实现，
        这里只做委托——路由里再写一份映射必然与生成门漂移。
    """
    await require_delete_write(session, target_type)


# C4/C5 共用同一组端点，域归属按载荷类型分：response_body 写 ApiExample
# （workbench），pre_steps 写示例步骤（steps）。
_TEMPLATE_KIND_DOMAINS: dict[str, str] = {
    "response_template": "workbench",
    "pre_steps": "steps",
}


async def _require_template_write(session: AsyncSession, kind: str) -> None:
    """C4/C5 写门：按载荷类型映射域；未知 kind 交给上游报 400。"""
    domain = _TEMPLATE_KIND_DOMAINS.get(kind)
    if domain is not None:
        await require_v1_write(session, domain)


async def _require_sql_write(session: AsyncSession) -> None:
    """C8 写门：preview/签票/apply/undo 同一判据。

        数据银行只有一个 V1 写域（bank_operation），不做 target_type 映射；
        门放在构造载荷/签票/消费票据之前，拒绝时零落库、票据未用。
    """
    await require_v1_write(session, "bank_operation")


async def _require_project_write(session: AsyncSession) -> None:
    """C6 写门：建项目 / 签票 / 撤销建项目同一判据。

        preview 只读回显、不写库，不设门；C7 删项目由域 6 的组合判
        （project ∪ delete）覆盖，不在本 helper 里重复判。
        门放在构造载荷/签票/消费票据之前，拒绝时零落库、票据未用。
    """
    await require_v1_write(session, "project")


async def _conversation_of(
    session: AsyncSession, conversation_id: int, user: User,
):
    """装载会话并确认归属；不存在/不是你的都按 404（不泄露存在性）。

        404 由 `get_owned_conversation` 自己抛（键 errors.ai.conversationNotFound），
        它返回类型是非 Optional 的 AIConversation；这里再判 `None` 是死分支
    """
    return await conv_service.get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user.id,
    )


# ---------------------------------------------------------------------------
# 授权签发 + C6/C7 动作端点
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
    # 经典 grant 只接受 payload.action 白名单；delete 继续由
    # authorize_grant 的 D8 规则拒收。V2 grant 不经过这里，仍用
    # ToolDefinition.grant_action 保证授权与执行五元组相同。
    grant_action = action_for_grant(payload.action)
    if grant_action is None:
        raise AppError(
            ErrorCode.BAD_REQUEST, "授权动作不在白名单内",
            key="errors.aiAssistant.grantRejected",
        )
    # 授权签发本身也是一次服务端动作，权限关闭时先拒。
    # 只有「可能真正落库」的请求才进权限门：未知 capability / delete
    # 由 authorize_grant 的既有 400 契约拒收（D8），不能被改写成 403。
    if (
        grant_action in ("create", "update")
        and payload.capability in CAPABILITIES
        and payload.capability != "delete"
    ):
        await ensure_permission_or_403(
            session, current_user.id, grant_action,
        )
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
    """C6 执行：服务端构造载荷 → 两道门（create 授权 + 票据）→ 建行 → 。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    # 服务端操作权限先于载荷构造 / 授权 / 签票。
    await ensure_permission_or_403(session, current_user.id, "create")
    # 域 7 写门：构造载荷/消费票据之前拦，拒绝时零落库。
    await _require_project_write(session)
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
    # 与 POST /projects 同一张表；username 前缀区分来源（M2）
    from app.services.audit_writer import write_audit

    from app.models.ai_action import AIAction as _AA

    action = await session.get(_AA, action_id)
    project_id = action.target_id if action is not None else None
    await write_audit(
        session,
        # None 透传：列本身 nullable + FK SET NULL——创建动作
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
    """签发确认票据。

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
        # 写门：签票前拦（拒绝时不签票、不落版本绑定）。门先于授权
        # 检查：域关闭时让用户去授权一个用不了的 V1 能力只会制造废动作。
        await _require_template_write(session, kind)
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
        # 摘要含 pre-image：预览之后有人改过这条模板，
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
        # 域 7 写门：签票前拦（拒绝时不签票、不落授权）。
        await _require_project_write(session)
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
        # project 类型目标：目标本身就是项目，仅校验
        # payload.project_id 的成员资格不够——目标项目的归属必须单独校验，
        # 口径对齐人类删除（require_owner）：不是你的项目不给票。
        if payload.target_type == "project":
            target_stmt = _sa_select(Project).where(
                Project.id.in_(payload.target_ids),
            )
            # 裁决：删项目 = owner 或全局管理员，项目管理员不放开。
            if not getattr(current_user, "is_admin", False):
                target_stmt = target_stmt.where(
                    Project.owner_id == current_user.id,
                )
            owned = (await session.execute(target_stmt)).scalars().all()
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
            # 实时名称服务端重查：与 preview/apply 同源
            # 名称快照进 digest，比对才真的转起来。
            live_names = await _delete_target_names(
                session, payload.target_type, payload.project_id,
                payload.target_ids,
            )
        else:
            live_names = []
        # 写门：签票前拦（拒绝时不签票、不落版本绑定）。
        await _require_delete_write(session, payload.target_type)
        # 载荷校验：类型不在白名单时 build_delete_payload
        # 抛 ValueError；此前在 try 外 → 500 而不是 400。
        try:
            built = build_delete_payload(
                target_type=payload.target_type,
                target_ids=payload.target_ids,
                project_id=payload.project_id,
                names=live_names,
                target_versions=await delete_target_versions(
                    session, target_type=payload.target_type,
                    target_ids=payload.target_ids,
                ),
            )
        except ValueError as exc:
            raise AppError(
                ErrorCode.BAD_REQUEST, str(exc),
                key="errors.aiAssistant.deleteTypeRejected",
            ) from exc
        # 摘要绑级联子项身份：只绑目标 id 时，预览后新增的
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
             "impact": built["impact_digest"],
             # 版本由服务端重读后进票据上下文：预览→签票→执行任一环节
             # 目标被改，上下文就对不上（验收 62）。
             "versions": built.get("target_versions", [])},
            True,
        )
        # 0095：跨请求执行期按「签发版本」重建上下文做 typed 分类。
        # 只落摘要 + 版本列表，不进任何响应体。
        await bind_token_versions(
            session, token, built.get("target_versions") or [],
        )
        # 跨请求分类要求绑定先落地：get_session 不会在退出时自动 commit，
        # 不提交的话下一请求的 apply 看不到这一行。本分支此前没有业务写，
        # 这次 commit 不会提前提交半成品。
        await session.commit()
        return {"token": token, "expires_in": _TTL_SECONDS}

    if payload.kind == "sql":
        # C8 签票（M-3 接线）：载荷由服务端按入参重建，摘要与 preview 比对。
        # 授权键跟 create/update 分开（spec D7 能力×动作分开授权）。
        built = _build_sql_payload_from_request(payload)
        project = await load_project_or_404(session, built["project_id"])
        await assert_member_strict(session, project, current_user)
        # 域 4 写门：签票前拦（拒绝时不签票）。
        await _require_sql_write(session)
        action_kind = "create" if built["creating"] else "update"
        if not await check_grant(
            session, user_id=current_user.id, conversation_id=conv.id,
            project_id=project.id, capability="sql", action=action_kind,
        ):
            raise AppError(
                ErrorCode.FORBIDDEN, "本会话未获得 SQL 操作授权",
                key="errors.aiAssistant.grantRejected")
        # 摘要含 pre-image：签票时就要绑定「被覆盖的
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
    # 写门：在构造载荷之前拦（拒绝时零写、零票据）。
    await _require_delete_write(session, payload.target_type)
    # 载荷摘要一并下发：签票时客户端回传它，服务端重构比对（同 C4/C6）。
    # names 进摘要：preview 已查出实时名称——名称快照必须
    # 进 digest，确认时点与执行时点才绑定同一份名称（改名后旧票作废，
    # 名称比对这道 D15 第 3 道才真的转起来）。签票与 apply 的 names 都
    # 由服务端重查，客户端传不传都不参与（不可信输入）。
    # 载荷校验：target_ids 为空 / 类型不在白名单时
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
            target_versions=await delete_target_versions(
                session, target_type=payload.target_type,
                target_ids=payload.target_ids,
            ),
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
    # 删除权限先于 RBAC 之外的所有构造/票据环节；undo 不在本门内。
    await ensure_permission_or_403(session, current_user.id, "delete")
    # RBAC 门：票据只绑定签发时刻的状态，验证不携带成员资格
    # ——被移出成员在 TTL 内的重放必须在这里被挡（每次执行都重新过 RBAC，
    # 与 C4 apply、undo 同一口径）。project 目标的归属校验在服务层（C-2）。
    if payload.project_id is not None:
        project = await load_project_or_404(session, payload.project_id)
        # 删项目随后要在 confirm_and_delete_targets 里直接取 Project X；
        # 这里不能再先取 S（两个删除方并发 S→X 会成环）。其余删除目标
        # 不删父项目行，保留共享锁栅栏。
        await assert_member_strict(
            session, project, current_user,
            fence=payload.target_type != "project",
        )
    # 写门：必须在消费票据之前拦（拒绝时票据仍可用、零删除）。
    await _require_delete_write(session, payload.target_type)
    # 名称快照服务端重查：preview/签票/apply 三处同源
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
            target_versions=await delete_target_versions(
                session, target_type=payload.target_type,
                target_ids=payload.target_ids,
            ),
        )
    except ValueError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc),
            key="errors.aiAssistant.deleteTypeRejected",
        ) from exc
    try:
        ok, err, action_id = await _confirm_and_delete_targets(
            session, user=current_user, conversation_id=conv.id,
            project_id=payload.project_id, payload=built,
            token=payload.confirm_token,
        )
    except TargetVersionConflict as exc:
        # 双入口同码：与 V2 的 target_version_conflict 对齐。
        # 拒绝发生在任何删除之前 → 零删除。
        raise AppError(
            ErrorCode.CONFLICT,
            "目标版本已变化，请重新预览后再删除",
            key="errors.aiAssistant.applyRejected",
        ) from exc
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST, err or "执行被拒绝",
            key="errors.aiAssistant.applyRejected",
        )
    # 删除留痕在 confirm_and_delete_targets 内部完成：
    # 行与删除同一事务，全量快照只存一份并由 write_audit 统一瘦身。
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
    # 域 4 写门：域关闭时连预览都不做（不展示一张签不了票的卡），
    # 门先于授权检查，避免引导用户去授权一个用不了的 V1 能力。
    await _require_sql_write(session)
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
        # update 只改 SQL：载荷里声明了 name/datasource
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
        # 真值下发：执行清单里的 name/datasource 只能来自
        # 服务端，不能信客户端请求体。
        target["name"] = op.name
        target["datasource_id"] = op.datasource_id
        effective_ds_id = built.get("datasource_id") or op.datasource_id
    else:
        # 挂接目标预检：preview 只回显 id 时，跨项目/已删除的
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
    # 数据源编辑闸：人类建/改操作走的正是这一段
    if effective_ds_id is not None:
        await assert_c8_datasource(session, project, effective_ds_id, current_user)
    return {
        "requires_grant": False,
        # 摘要含 pre-image：与签票/apply 同一入口。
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
    """C8 执行（M-3 接线）：RBAC → 服务层（授权 → 票据 → 建/改）→ 。"""
    conv = await _conversation_of(session, payload.conversation_id, current_user)
    built = _build_sql_payload_from_request(payload)
    # create / update 的唯一判据是服务端构造出的 creating
    # （由 operation_id is None 派生），不读请求模型上不存在的字段。
    # 权限门先于签票与服务层授权，关闭时不产生任何写副作用。
    await ensure_permission_or_403(
        session, current_user.id,
        "create" if built["creating"] else "update",
    )
    project = await load_project_or_404(session, built["project_id"])
    await assert_member_strict(session, project, current_user)
    # 域 4 写门：必须在消费票据之前拦（拒绝时票据仍可用、零写入）。
    await _require_sql_write(session)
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
    # 业务（同人类路径一张表）：before/after 从 AIAction 行取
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
        # create 必须记 create：此前一律记 update，
        # 里「新建」与「修改」分不开，对账失去意义。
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
    # 写门：预演属于 V1 写流程（与签票/apply 同判据）。
    await _require_template_write(session, kind)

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
    # C4/C5 都属于「修改数据」；先过服务端权限再加载目标 / 签票。
    await ensure_permission_or_403(session, current_user.id, "update")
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
    # 写门：必须在消费票据之前拦（拒绝时票据仍可用、零写入）。
    await _require_template_write(session, kind)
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
    # AI 代办的业务与人类保存同一张表，username 前缀区分来源（M2）。
    # before/after 都从 AIAction 行取：confirm_and_apply_template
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
    # 成员资格：被移出项目后不得再撤销该项目内的写动作。
    # project 级动作（建项目）project_id 为空、项目本身即目标，跳过；
    # 其余按 action.project_id 校验——action 不可伪造（归属已验），这是
    # 足够的定位键。
    if action.project_id is not None:
        project = await load_project_or_404(session, action.project_id)
        await assert_member_strict(session, project, current_user)
    # 按 capability 分派撤销实现：project 创建 → 删项目；
    # response_template / pre_steps → 恢复 before；sql → 删操作/恢复 SQL。
    # 分支必须穷举 capability："sql" 落模板撤销会按 target_id
    # 去查 ApiExample（BankOperation.id 撞号时甚至误改无辜模板）——
    # 未知 capability 显式拒绝，绝不摸黑回落。
    if action.capability == "project":
        # 域 7 写门：撤销建项目 = 删项目，与 apply 同域同判据。
        await _require_project_write(session)
        ok, err = await _undo_project_create(
            session, user=current_user, conversation_id=conv.id,
            action_id=action_id,
        )
    elif action.capability == "sql":
        # 域 4 写门：撤销也是一次写（删操作/恢复 SQL），与 apply 同域。
        await _require_sql_write(session)
        ok, err = await _undo_sql_operation(
            session, user=current_user, conversation_id=conv.id,
            project_id=action.project_id, action_id=action_id,
        )
    elif action.capability in ("response_template", "pre_steps"):
        # 写门：撤销也是一次写（恢复 before），与 apply 同域同判据。
        await _require_template_write(session, action.capability)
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
        # 删除项目这条的生命周期独立于被删项目（audit_log 模型注释口径）。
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
        # SQL 撤销的此前落进下面 example 分支，
        # 记成 `update example <op_id>`——对象类型与 id 都指错，还能被
        # /audit/{id}/restore 当成示例去还原，制造二次误导。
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
        # 恢复目标 = action.snapshot_before 全量：C4 恢复
        # response_body、C5 恢复 pre_steps——快照本身就是这次撤销恢复的
        # 内容，引用它而不是硬编码某个键（C5 动作没有 response_body 键，
        # 硬编码会让after 记 null，回答不了「恢复了什么」）。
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


class V2EffectRead(BaseModel):
    """对账卡需要的最小事实集。

        只下发平台已知的东西：工具、ordinal/代次、状态、派发与截止时间、输入摘要。
        已解析输入与响应正文不下发（前者在步骤卡里已有摘要，后者本来就没有）。
    """

    id: int
    step_key: str
    effect_ordinal: int
    generation: int
    tool_name: str | None = None
    state: str
    reconcile_kind: str | None = None
    attempt_no: int
    input_digest: str
    dispatched_at: datetime | None = None
    external_deadline_at: datetime | None = None
    finished_at: datetime | None = None


class V2StepRead(BaseModel):
    step_key: str
    tool_name: str
    status: str
    input: dict[str, Any]
    depends_on: list[str] = Field(default_factory=list)
    output: dict[str, Any] | None = None
    error_code: str | None = None
    # 计划校验失败的可读原因；history/旧行可能没有（None）。
    error_message: str | None = None
    # 英文文案：目前只有带 Pydantic detail 的 issue 有；稳定错误码的英文
    # 映射尚未落地，没有时前端回落 message。
    error_message_en: str | None = None
    approval_digest: str | None = None
    # 删除步骤的影响范围（名称/级联计数/摘要）；非删除步骤为 None。
    # 审批摘要绑定这里的 impact_digest，展示什么就批什么。
    impact: dict[str, Any] | None = None
    # 授权模式：per_action 的步骤（删除/资产删除等）每次单独确认，不存在
    # 会话级预授权——前端必须先跳过 grant 再 approve，否则 grant 路由会 400。
    grant_mode: str | None = None
    # 按工具 input model 生成的表单 schema；没有表单的工具为 None。
    form: dict[str, Any] | None = None
    attempts: int
    # 只在该任务/步骤处于待对账（或带 effect 取消）时下发，避免给 50 条列表
    # 轮询付多余查询；其余情况为空数组。
    effects: list[V2EffectRead] = Field(default_factory=list)


def _step_detail_text(detail: Any, key: str) -> str | None:
    """读 error_detail 里的字符串字段；脏数据（非 dict/非 str）一律当没有。"""
    value = detail.get(key) if isinstance(detail, dict) else None
    return value if isinstance(value, str) else None


def _plan_issue_detail(issue: Any) -> dict[str, Any]:
    """Serialize a ToolValidationIssue for persistence and the task card."""
    detail = {
        "code": issue.code,
        "message": issue.full_message,
        "path": list(issue.path),
        "severity": issue.severity,
    }
    # Pydantic 的 msg 是英文：英文界面只显示这部分，不再把中文稳定文案
    # 混进去。没有 detail 的 issue（如 api_reference_outside_context）
    # 走动态文案回退中文 message 的既有策略。
    if issue.detail:
        detail["message_en"] = issue.detail
    return detail


async def _discard_planning_turn(
    session: AsyncSession, *, user_message: AIMessage,
    image_ids: list[int], user_id: int,
) -> None:
    """Drop the pre-planning user turn and unbind its images.

    The turn is committed before planning so images can be read back from a
    stable message id. If planning then fails, leaving it behind strands both
    the message and the image ids: a retry with the same images is rejected as
    already-bound, and history shows a user turn with no answer.
    """
    if image_ids:
        from app.models.ai_image import AIImage

        await session.execute(
            _sa_update(AIImage)
            .where(
                AIImage.message_id == user_message.id,
                AIImage.user_id == user_id,
            )
            .values(conversation_id=None, message_id=None)
        )
    await session.delete(user_message)


async def _unbind_planning_images(
    session: AsyncSession, *, user_message: AIMessage,
    image_ids: list[int], user_id: int,
) -> None:
    """Detach images from a retained planning turn without deleting the turn."""
    if image_ids:
        from app.models.ai_image import AIImage

        await session.execute(
            _sa_update(AIImage)
            .where(
                AIImage.message_id == user_message.id,
                AIImage.user_id == user_id,
            )
            .values(conversation_id=None, message_id=None)
        )


def _permission_denied_app_error(missing: list[PermissionAction]) -> AppError:
    # 文案与双语参数的单真源在 permissions.permission_denied_error。
    return permission_denied_error(missing[0])


async def _reject_denied_plan(
    session: AsyncSession, *, plan: Any, user_id: int,
) -> list[PermissionAction]:
    """Router 写计划路径的唯一权限门；返回缺失动作，命中即 403。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan as _TaskPlan
    from app.services.ai_assistant.v2.planner import plan_permission_violations
    from app.services.ai_assistant.v2.tools import build_registry

    perms = await load_permissions(session, user_id)
    registry = build_registry(session, None)
    missing, _pruned = plan_permission_violations(
        _TaskPlan.model_validate(plan) if isinstance(plan, dict)
        else _TaskPlan.model_validate(
            plan.model_dump(mode="python", by_alias=True)
        ), registry, perms,
    )
    if missing:
        raise _permission_denied_app_error(missing)
    return []


class V2ReplanErrorRead(BaseModel):
    """Stable replan failure signal; provider text and issue details never leave the server."""

    code: str
    message_key: str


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
    # 乐观并发令牌；前端 PATCH/approve/replan 必须回传。
    plan_version: int = 1
    revision: int = 1
    proposed_plan: dict[str, Any] | None = None
    replan_feedback: str | None = None
    # 重排失败信号：仅在 replanning 且服务端有失败记录时下发。
    # 只给稳定 code 与 message_key，绝不回显上游异常原文/issues。
    replan_error: V2ReplanErrorRead | None = None
    # 当前状态允许的动作（state.py 矩阵的唯一真源）：前端据此显示按钮，
    # 不再手写第二份状态清单（两份清单必然漂移，按钮就会点出 400）。
    allowed_actions: list[str] = Field(default_factory=list)
    # 两段式编排待确认大纲（仅 awaiting_outline 下发；其它状态为 None）。
    outline: dict[str, Any] | None = None


class V2OutlineConfirmRequest(BaseModel):
    """确认方案大纲并编译具体步骤（If-Match 乐观锁）。"""

    revision: int = Field(ge=1)
    feedback: str | None = Field(default=None, max_length=2000)
    selected_config_id: int | None = None
    locale: str = "zh-CN"


class V2OutlineReviseRequest(BaseModel):
    """基于用户修改意见调整待确认大纲。"""

    revision: int = Field(ge=1)
    feedback: str = Field(min_length=1, max_length=2000)
    selected_config_id: int | None = None
    locale: str = "zh-CN"


class V2CheckpointContinueRequest(BaseModel):
    """人工接力检查点完成后继续（可选补充备注，触发动态续编）。"""

    revision: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=500)
    selected_config_id: int | None = None
    locale: str = "zh-CN"


class V2CheckpointSkipRequest(BaseModel):
    """跳过可跳过的人工接力检查点并继续后续非依赖步骤。"""

    revision: int = Field(ge=1)
    selected_config_id: int | None = None
    locale: str = "zh-CN"


class V2StepApproval(BaseModel):
    # 没有表单改动时必须带 digest；带 input 时 digest 校验的是改动前快照
    # （所见即所批），服务端应用改动后再按新值重算。
    digest: str | None = Field(default=None, min_length=64, max_length=64)
    input: dict[str, Any] | None = None
    revision: int | None = None


class V2StepInputPatch(BaseModel):
    # 只带用户改过的字段；后端与现有 input 合并后整体校验。
    input: dict[str, Any] = Field(default_factory=dict)
    # 乐观并发：前端回传打开编辑器时的 revision；None 表示不检查。
    revision: int | None = None


class V2StepReject(BaseModel):
    """驳回到二次对话的说明：必填，且要有上限（模型只看文本）。"""

    feedback: str = Field(min_length=1, max_length=2000)


class V2ReplanConfirm(BaseModel):
    """"""

    revision: int = Field(ge=1)


def _v2_task_status(task: AIWorkflowTask) -> str:
    return task.status


def _raise_if_task_missing(exc: Exception) -> None:
    """任务不存在/不属于当前用户统一 404，别混进动作的 400 文案。

    v2_owned_task 与各 workflow 动作都以 ``task_not_found`` 表示"查不到
    (id, user_id)"，语义上就是 404；调用点自己的 400 文案（"当前任务无法
    暂停"等）只适用于任务存在但状态不允许该动作。两者混用会让客户端把
    "找不到任务"当成"操作冲突"重试。
    """
    if getattr(exc, "code", None) == "task_not_found":
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc


async def _mark_task_blocked_by_review(
    session: AsyncSession, task: AIWorkflowTask, review: Any,
) -> None:
    """Persist review failures as blocked steps so the card can explain them.

    Shared by plan creation and step-input PATCH: every plan edit must re-run
    the full review, and a blocking issue keeps the task from being approved
    or executed while the user can still see and fix it.
    """
    task.status = "blocked"
    task_issue = next(
        (item for item in review.blocking_errors if item.step_id == "__task__"),
        None,
    )
    for step in await v2_task_steps(session, task_id=task.id):
        # 终态步骤不降级：completed 被置 blocked 后，恢复函数会把它抬回
        # awaiting_approval，同样的副作用就被执行第二遍；cancelled 会
        # 重新出现在计划里；running 的执行结果则无法再安全落库。
        if step.status in {"completed", "skipped", "running", "cancelled"}:
            continue
        step.status = "blocked"
        issue = next(
            (item for item in review.blocking_errors
             if item.step_id == step.step_key),
            None,
        ) or task_issue
        if issue is not None:
            step.error_code = issue.code
            step.error_detail = _plan_issue_detail(issue)
        else:
            # Another step's issue blocked the whole task. Do not reuse a
            # generic code here: it looked like this step failed, while
            # the actionable message belongs to the step that owns it.
            step.error_code = None
            step.error_detail = {
                "code": "blocked_by_plan_validation",
                "message": "计划中其他步骤未通过校验，本步骤未执行。",
                # 不建 message_key：这不是 errors.* 目录里的 AppError 键，
                # 后端键守卫只认 errors.<domain>.<leaf>；文案是内容而非
                # 错误码，按 system_settings 的做法把中英写在一处。
                "message_en": (
                    "Another step in this plan failed validation, so this "
                    "step was not executed."
                ),
                "path": [],
                "severity": "error",
            }
    await session.commit()
    await session.refresh(task)


async def _recover_review_blocked_steps(
    session: AsyncSession, task: AIWorkflowTask, review: Any,
) -> int:
    """Review 通过后解除连带封锁。

        ``_mark_task_blocked_by_review`` 会把所有步骤置 blocked：目标步骤带
        自身 issue，其余步骤挂 blocked_by_plan_validation。用户修好问题后
        review 重新跑，这里把「无自身 issue 的连带封锁步骤」恢复成
        awaiting_approval——没有这一步，用户改好之后卡片永远停在
        「计划中其他步骤未通过校验」，且无入口自救。

        返回恢复的步骤数。仍带自身 issue 的步骤保持 blocked（调用方负责
        决定下一步：blocked 任务走 save/reject，不自动执行）。
    """
    issue_step_ids = {
        item.step_id for item in review.blocking_errors if item.step_id != "__task__"
    }
    task_issue = next(
        (item for item in review.blocking_errors if item.step_id == "__task__"),
        None,
    )
    recovered = 0
    for step in await v2_task_steps(session, task_id=task.id):
        if step.status != "blocked":
            continue
        if step.error_code == PERMISSION_DENIED_ERROR_CODE:
            # 权限拒绝不是「计划校验的连带封锁」：开关仍关着时把它抬回
            # 却仍被门挡住。本循环仍保留 tool_unavailable 等
            # 既有非权限 blocked 的恢复语义，只排除权限拒绝。
            continue
        if task_issue is not None or step.step_key in issue_step_ids:
            # 任务级问题或该步骤自身仍被 review 点名：保持封锁。
            continue
        step.status = "awaiting_approval"
        # attempts 一并清零：步骤可能在被连带封锁前已经重试耗尽，
        # 恢复成待批但 attempts>=MAX 时执行层会永久跳过它。
        step.attempts = 0
        step.error_code = None
        step.error_detail = None
        recovered += 1
    if recovered:
        still_blocked = any(
            item.status == "blocked"
            for item in await v2_task_steps(session, task_id=task.id)
        )
        if not still_blocked and task.status == "blocked":
            task.status = "awaiting_approval"
        # 必须落库：路由在恢复后直接返回响应，会话关闭时未提交的改动
        await session.commit()
        await session.refresh(task)
    return recovered


def _public_proposed_plan(task: AIWorkflowTask) -> dict[str, Any] | None:
    """Proposal 里只回有界摘要；完整正文存 ``_bodies``，确认时由服务端回填。"""
    from app.services.ai_assistant.v2.replan import PROPOSED_BODIES_KEY

    plan = getattr(task, "proposed_plan_json", None)
    if not isinstance(plan, dict):
        return plan
    return {key: value for key, value in plan.items() if key != PROPOSED_BODIES_KEY}


def _clarification_source_plan(task: AIWorkflowTask) -> tuple[dict, bool]:
    """Which plan owns the questions shown to the user.

    A replan proposal is answerable only while its revision still matches the
    task (a live-plan edit invalidates it).  Initial plans have no proposal.
    """
    proposal = getattr(task, "proposed_plan_json", None)
    if (
        task.status == "needs_clarification"
        and isinstance(proposal, dict)
        and getattr(task, "proposed_revision", None) == (task.revision or 1)
        and proposal.get("clarifications")
    ):
        return proposal, True
    return task.plan_json or {}, False


_REPLAN_ERROR_MESSAGE_KEYS = {
    "replan_failed": "errors.ai.workflowReplanFailed",
    "replan_invalid": "errors.ai.workflowPlanInvalid",
}


def _public_replan_error(task: AIWorkflowTask) -> V2ReplanErrorRead | None:
    """只暴露稳定失败码；``replan_error_json.message/issues`` 永不出服务端。"""
    if task.status != "replanning":
        return None
    raw = getattr(task, "replan_error_json", None)
    if not isinstance(raw, dict):
        return None
    code = raw.get("code")
    if not isinstance(code, str) or not code:
        return None
    return V2ReplanErrorRead(
        code=code,
        message_key=_REPLAN_ERROR_MESSAGE_KEYS.get(
            code, "errors.ai.workflowReplanFailed",
        ),
    )


async def _v2_task_response(
    session: AsyncSession, task: AIWorkflowTask, *, include_plan: bool = True,
    include_output: bool = True,
) -> V2TaskRead:
    from app.services.ai_assistant.v2.tools import build_registry

    steps = await v2_task_steps(session, task_id=task.id)
    # 每步要下发 grant_mode：per_action 步骤没有会话级预授权，前端不该先调
    # grant（否则必 400）。注册表是唯一真源，不另写工具名单。
    task_user = await session.get(User, task.user_id)
    registry = build_registry(session, task_user) if task_user is not None else None
    effects_by_step = await _v2_task_effects(
        session, task=task, steps=steps,
    )
    clarification_plan, from_proposal = _clarification_source_plan(task)
    # 只有 needs_clarification 才下发可回答的问题；awaiting_plan_confirmation
    # 等状态即使 live plan 还留着旧问题，answer 端点也会拒绝，DTO 不能给出
    # 「有表单但提交必 400」的假入口。
    clarifications = (
        clarification_plan.get('clarifications', [])
        if task.status == "needs_clarification" else []
    )
    # 只有确实在等补充信息时才查候选：本函数被 18 个端点调用，审批/执行
    # 路径上的任务 clarifications 为空，不能为它们付查询成本。
    if (
        clarifications and task.status == "needs_clarification"
        and registry is not None and task_user is not None
    ):
        from app.services.ai_assistant.v2.clarification_options import (
            build_clarification_views,
        )
        if from_proposal:
            proposal_steps = [
                item for item in clarification_plan.get("steps") or []
                if isinstance(item, dict)
            ]
            step_inputs = {
                item["step_id"]: (item.get("input") or {})
                for item in proposal_steps
                if isinstance(item.get("step_id"), str)
            }
            tool_by_key = {
                item["step_id"]: item["tool"]
                for item in proposal_steps
                if isinstance(item.get("step_id"), str)
                and isinstance(item.get("tool"), str)
            }
        else:
            step_inputs = {s.step_key: (s.input_json or {}) for s in steps}
            tool_by_key = {s.step_key: s.tool_name for s in steps}
        clarifications = await build_clarification_views(
            session, task=task, user=task_user, registry=registry,
            plan_json=clarification_plan,
            step_inputs=step_inputs,
            tool_by_key=tool_by_key,
            step_outputs={
                s.step_key: (s.output_json or {})
                for s in steps if s.status == "completed"
            },
        )
    return V2TaskRead(
        id=task.id, request_text=task.request_text,
        plan=task.plan_json if include_plan else {},
        goal=task.goal, summary=task.summary, status=task.status,
        project_id=task.project_id, created_at=task.created_at,
        updated_at=task.updated_at,
        plan_version=task.plan_version,
        revision=getattr(task, "revision", 1),
        proposed_plan=_public_proposed_plan(task),
        replan_feedback=getattr(task, "replan_feedback", None),
        replan_error=_public_replan_error(task),
        allowed_actions=sorted(ALLOWED_ACTIONS.get(task.status, frozenset())),
        outline=(
            task.plan_json.get("outline")
            if task.status == "awaiting_outline"
            and isinstance(task.plan_json, dict)
            and isinstance(task.plan_json.get("outline"), dict)
            else None
        ),
        clarifications=clarifications,
        steps=[
            await _v2_step_read(
                session, task, s, registry=registry, task_user=task_user,
                include_output=include_output,
                effects=effects_by_step.get(s.step_key, []),
            )
            for s in steps
        ],
    )


def _int_id(value: Any) -> int | None:
    """Only real integers count; bool is an int subclass and must not pass."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


async def _target_name_labels(
    session: AsyncSession, form: Any, step_input: dict[str, Any],
    project: Project, ref_labels: dict[str, str],
) -> dict[str, str]:
    """    调用方必须已确认当前用户可写 ``project``：名称是项目内容，与数据源
        下拉同一把门；不满足时调用方根本不进这里，卡片回退「已删除或不可见」，
        绝不把内部 id 渲染给用户。

        归属过滤同时防止客户端整份 PUT 计划时借 id 探到其它项目的名称：
        api/example/operation 必须属于目标项目，查不到就不下发名称。
    """
    api_ids: list[int] = []
    example_ids: list[int] = []
    operation_ids: list[int] = []
    targets_by_name = {}
    for target in form.targets:
        value = _int_id(step_input.get(target.name))
        if value is None or target.name in ref_labels:
            continue
        targets_by_name[target.name] = target
        if target.entity == "api":
            api_ids.append(value)
        elif target.entity == "example":
            example_ids.append(value)
        elif target.entity == "bank_operation":
            operation_ids.append(value)

    names: dict[str, dict[int, str]] = {}
    if api_ids:
        rows = (await session.execute(
            _sa_select(_ApiModel.id, _ApiModel.name).where(
                _ApiModel.id.in_(api_ids),
                _ApiModel.project_id == project.id,
            )
        )).all()
        names["api"] = {row[0]: row[1] for row in rows if row[1]}
    if example_ids:
        rows = (await session.execute(
            _sa_select(_ApiExampleModel.id, _ApiExampleModel.name)
            .join(_ApiModel, _ApiExampleModel.api_id == _ApiModel.id)
            .where(
                _ApiExampleModel.id.in_(example_ids),
                _ApiModel.project_id == project.id,
            )
        )).all()
        names["example"] = {row[0]: row[1] for row in rows if row[1]}
    if operation_ids:
        rows = (await session.execute(
            _sa_select(BankOperation.id, BankOperation.name).where(
                BankOperation.id.in_(operation_ids),
                BankOperation.project_id == project.id,
            )
        )).all()
        names["bank_operation"] = {row[0]: row[1] for row in rows if row[1]}

    labels: dict[str, str] = {}
    # 每个表单都有项目目标；项目名已由调用方鉴权，不需要再按 id 查。
    project_name = getattr(project, "name", None)
    if project_name and "project_id" not in ref_labels:
        labels["project_id"] = project_name
    for name, target in targets_by_name.items():
        if target.entity == "project":
            if project_name:
                labels[name] = project_name
            continue
        value = _int_id(step_input.get(name))
        label = names.get(target.entity, {}).get(value)
        if label:
            labels[name] = label
    return labels


async def _step_form(
    session: AsyncSession, task: AIWorkflowTask, s,
    step_input: dict[str, Any], task_user: User | None,
):
    """update 类表单带出目标资源当前值。

        用户 实测：只说「改项目描述」时卡片上名称/可见性全是空白，
        看起来像保存后会被清空，也看不出改的是哪个项目。当前值只用于展示与
        草稿基线（不会写回 step_input）；拿不到目标或调用者无权修改时保持
        空白，不能借表单泄露别人项目的内容。

        银行操作表单的数据源下拉同理由路由注入：优先用 step_input.project_id；
        缺失或仍是未解析的 $ref 时回退 task.project_id。按项目查数据源（与项目
        设置列表同口径，不过滤启用状态），按 id 升序；两个来源都拿不到 id、
        调用者无权写该项目（can_write_project 与写入口同源）或项目不存在时
        下发空列表。

        表单还会下发只读的 targets（接口/模板/操作/项目）：用户
        实拍 update 表单时只看得到业务字段，模板名未填就分不清改的是哪个对象。
        身份 id 不进可编辑白名单；卡片展示的是按 id 查出的实体名称，查不到时
        用占位文案，不把内部 id 渲染给用户（见 ``_target_name_labels``）。
    """
    current_values: dict[str, Any] | None = None
    # $ref 指向的步骤用「将创建对象的名称」回显：项目名/接口名/模板名比步骤
    # 标题更具体（用户实拍：「步骤输出：新建项目」看不出是哪个项目）。
    # 名称缺失时回退步骤标题，再回退 step_id；内部键绝不优先渲染。
    plan_json = getattr(task, "plan_json", None)
    plan_steps = plan_json.get("steps") if isinstance(plan_json, dict) else None
    if not isinstance(plan_steps, list):
        plan_steps = []
    step_labels: dict[str, str] = {}
    for item in plan_steps:
        if not isinstance(item, dict) or not isinstance(item.get("step_id"), str):
            continue
        upstream_input = item.get("input")
        candidates = (
            (upstream_input.get("name"), item.get("title"))
            if isinstance(upstream_input, dict)
            else (item.get("title"),)
        )
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                step_labels[item["step_id"]] = candidate.strip()
                break
    ref_labels: dict[str, str] = {}
    for name, value in step_input.items():
        if (
            isinstance(value, dict)
            and value.get("$ref") == "step_output"
            and isinstance(value.get("step_id"), str)
        ):
            # typed $ref 是步骤间绑定，不是给用户编辑的整数 id。复用
            # build_step_form 的 readonly + display_value，避免表单露出裸 id。
            # 旧任务/无计划上下文时退回 step_id：宁可回显内部键，也不能
            ref_labels[name] = "步骤输出：" + step_labels.get(
                value["step_id"], value["step_id"],
            )
    if s.tool_name == "project.update" and task_user is not None:
        target_id = step_input.get("project_id")
        if isinstance(target_id, int) and not isinstance(target_id, bool):
            project = await session.get(Project, target_id)
            # 与 update_project executor 同一权限口径：owner 或全局管理员。
            if project is not None and (
                task_user.is_admin or project.owner_id == task_user.id
            ):
                current_values = {
                    "name": project.name,
                    "description": project.description,
                    "is_public": project.is_public,
                }

    form = TOOL_FORMS.get(s.tool_name)
    target_project_id = _int_id(step_input.get("project_id"))
    if target_project_id is None:
        target_project_id = _int_id(getattr(task, "project_id", None))
    prefetched_try_api = None
    inferred_try_project = False
    if s.tool_name == "api.try_send":
        api_target_id = _int_id(step_input.get("api_id"))
        if api_target_id is not None:
            from app.models.api import Api as _Api

            prefetched_try_api = await session.get(_Api, api_target_id)
            if target_project_id is None and prefetched_try_api is not None:
                target_project_id = _int_id(prefetched_try_api.project_id)
                inferred_try_project = target_project_id is not None
    # 目标项目与写权限只判定一次：数据源下拉与目标名称同一把门。
    # 计划可由客户端整份 PUT，project_id 不受计划校验约束；项目内容
    # （数据源名称、实体名称）不能下发给无权写该项目的调用者。
    target_project = None
    can_target_project = False
    if target_project_id is not None and task_user is not None:
        target_project = await session.get(Project, target_project_id)
        if target_project is not None:
            can_target_project = await can_write_project(
                session, target_project, task_user,
            )

    form_input = step_input
    if (
        s.tool_name == "api.try_send"
        and target_project is not None
        and can_target_project
        and prefetched_try_api is not None
        and prefetched_try_api.project_id == target_project.id
    ):
        raw_path = re.sub(r"\{[^{}/]+\}", "1", prefetched_try_api.path or "/")
        concrete_path = raw_path if raw_path.startswith("/") else "/" + raw_path
        current_values = {
            "method": (prefetched_try_api.method or "GET").upper(),
            "path": concrete_path,
        }
        # LLM 显式输出 method=null/path=null 时去掉空键以命中 current_values 回退（F3）。
        form_input = {
            k: v for k, v in step_input.items()
            if not (k in ("method", "path") and v is None)
        }

    option_sets: dict[str, list[FormOption]] | None = None
    option_sources = {
        field.option_source for field in form.fields if field.option_source
    } if form is not None else set()
    if (
        PROJECT_DATASOURCES_OPTION_SOURCE in option_sources
        and target_project is not None
        and can_target_project
    ):
        rows = (await session.execute(
            _sa_select(DataSource.id, DataSource.name)
            .where(DataSource.project_id == target_project_id)
            .order_by(DataSource.id)
        )).all()
        option_sets = {
            PROJECT_DATASOURCES_OPTION_SOURCE: [
                FormOption(value=row[0], label=row[1]) for row in rows
            ],
        }

    target_labels: dict[str, str] = {}
    if form is not None and target_project is not None and can_target_project:
        target_labels = await _target_name_labels(
            session, form, step_input, target_project, ref_labels,
        )
    # 仅在有权访问时暴露由 api_id 推断出的 project_id，防止跨项目 IDOR 探测（R2-F1）。
    form_project_id = (
        target_project_id
        if (not inferred_try_project or can_target_project)
        else None
    )
    return build_step_form(
        s.tool_name, form_input, ref_labels=ref_labels,
        current_values=current_values, option_sets=option_sets,
        project_id=form_project_id, target_labels=target_labels,
    )


async def _v2_step_read(
    session: AsyncSession, task: AIWorkflowTask, s, registry: Any = None,
    task_user: User | None = None, *, include_output: bool = True,
    effects: list[V2EffectRead] | None = None,
) -> V2StepRead:
    # 轮询每 3s 拉一次；模板正文只带摘要，完整值走 /body 端点。
    step_input = summarize_body(s.tool_name, s.input_json)
    impact: dict[str, Any] | None = None
    impact_digest: str | None = None
    if (
        s.tool_name in IMPACT_TOOL_NAMES
        and s.status in {"awaiting_approval", "pending", "failed"}
    ):
        from app.services.ai_assistant.v2.delete_tools import step_delete_impact

        try:
            impact = await step_delete_impact(session, task=task, step=s)
        except V2WorkflowError as exc:
            # 目标不存在/已变化不该让整个任务读取 500；把稳定码交给卡片。
            impact = {"error_code": exc.code}
        else:
            impact_digest = impact["impact_digest"]
    definition = registry.get(s.tool_name) if registry is not None else None
    error_message = _step_detail_text(s.error_detail, "message")
    if s.error_code == "api_reference_outside_context":
        # 旧任务已把带 step_id / 字段名 / id 的文案落库；读时归一化，
        # 让存量卡片也立刻不再暴露内部标识（新文案原样返回）。
        from app.services.ai_assistant.v2.registry import user_facing_api_ref_message

        detail = s.error_detail if isinstance(s.error_detail, dict) else {}
        path = detail.get("path")
        ref_key = path[0] if isinstance(path, list) and path else None
        error_message = user_facing_api_ref_message(
            error_message, ref_key if isinstance(ref_key, str) else None,
        )
    return V2StepRead(
        step_key=s.step_key, tool_name=s.tool_name, status=s.status,
        input=step_input, depends_on=s.dependency_keys or [],
        output=s.output_json if include_output else None,
        error_code=s.error_code,
        error_message=error_message,
        error_message_en=_step_detail_text(s.error_detail, "message_en"),
        approval_digest=(
            v2_step_digest(task, s, impact_digest=impact_digest)
            if task.status != "needs_clarification"
            and s.tool_name != "workflow.manual_checkpoint"
            and s.status in {"pending", "awaiting_approval"}
            else None
        ),
        impact=impact,
        grant_mode=definition.grant_mode if definition is not None else None,
        form=await _step_form(session, task, s, step_input, task_user),
        attempts=s.attempts,
        effects=effects or [],
    )


#: 只有这两种任务状态会展示 effect 事实；其余任务查了也没人要（50 条列表
#: 每 3s 轮询，不能为所有任务都加一次 effect 查询）。
_EFFECT_VISIBLE_TASK_STATES = frozenset({
    "awaiting_reconciliation", "cancelled_with_effect",
})


def _v2_effect_read(row: AIWorkflowEffect) -> V2EffectRead:
    return V2EffectRead(
        id=row.id,
        step_key=row.step_key,
        effect_ordinal=row.effect_ordinal,
        generation=row.generation,
        tool_name=row.tool_name,
        state=row.state,
        reconcile_kind=row.reconcile_kind,
        attempt_no=row.attempt_no,
        input_digest=row.input_digest,
        dispatched_at=row.dispatched_at,
        external_deadline_at=row.external_deadline_at,
        finished_at=row.finished_at,
    )


async def _v2_task_effects(
    session: AsyncSession, *, task: AIWorkflowTask, steps: list[Any],
) -> dict[str, list[V2EffectRead]]:
    """按 step_key 分组下发 effect 事实；非对账状态直接返回空表。"""
    if task.status not in _EFFECT_VISIBLE_TASK_STATES and not any(
        step.status == "awaiting_reconciliation" for step in steps
    ):
        return {}
    rows = (await session.execute(
        _sa_select(AIWorkflowEffect)
        .where(AIWorkflowEffect.task_id == task.id)
        .order_by(AIWorkflowEffect.id)
    )).scalars().all()
    grouped: dict[str, list[V2EffectRead]] = {}
    for row in rows:
        grouped.setdefault(row.step_key, []).append(_v2_effect_read(row))
    return grouped


@router.get("/v2/tasks", response_model=list[V2TaskRead])
async def list_v2_tasks(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    conversation_id: int | None = None,
):
    tasks = await v2_list_tasks(
        session, user_id=current_user.id, conversation_id=conversation_id,
    )
    # 任务列表每 3s 轮询：不带 output（prefill 载荷可能含 20k SQL）；完整
    # output 只在任务详情/步骤详情接口下发。
    return [
        await _v2_task_response(
            session, task, include_plan=False, include_output=False,
        )
        for task in tasks
    ]


@router.get("/v2/tasks/{task_id}", response_model=V2TaskRead)
async def get_v2_task(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc
    return await _v2_task_response(session, task)


@router.get("/v2/tasks/{task_id}/steps/{step_key}/body")
async def get_v2_step_body(
    task_id: int,
    step_key: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Return the full response-template source on demand.

    The task payload only carries a 2k prefix so polling stays bounded; the
    editor fetches the complete text from here.
    """
    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc
    steps = await v2_task_steps(session, task_id=task.id)
    step = next((item for item in steps if item.step_key == step_key), None)
    if step is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "步骤不存在",
            key="errors.ai.workflowStepNotFound",
        )
    body = step.body_text
    if body is None and isinstance(step.input_json, dict):
        raw = step.input_json.get("response_body")
        body = raw if isinstance(raw, str) else ""
    return {"body": body or "", "truncated": step.body_text is not None}


@router.patch(
    "/v2/tasks/{task_id}/steps/{step_key}/input", response_model=V2TaskRead,
)
async def patch_v2_step_input(
    task_id: int,
    step_key: str,
    payload: V2StepInputPatch,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Apply the user's form edit to one step and invalidate its approval.

    After saving, the whole plan is reviewed again: an edit can break a
    ``$ref`` dependency or target another project's resource. Blocking issues
    keep the task from being approved/executed but never undo the save.
    """
    from app.services.ai_assistant.v2.body_text import restore_plan_bodies
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.tools import build_registry

    try:
        registry = build_registry(session, current_user)
        task = await v2_update_step_input(
            session, task_id=task_id, user_id=current_user.id,
            step_key=step_key, patch=payload.input,
            revision=payload.revision, registry=registry,
        )
        steps_rows = await v2_task_steps(session, task_id=task.id)
        review_plan = TaskPlan.model_validate(
            restore_plan_bodies(task.plan_json, steps_rows)
        )
        review = registry.review(review_plan)
        if review.blocking_errors:
            await _mark_task_blocked_by_review(session, task, review)
        else:
            await _recover_review_blocked_steps(session, task, review)
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "步骤输入无法保存，请检查填写内容",
            key="errors.ai.workflowStepInputUnsavable",
        ) from exc
    return await _v2_task_response(session, task)


@router.post(
    "/v2/tasks/{task_id}/steps/{step_key}/reject", response_model=V2TaskRead,
)
async def reject_v2_task_step(
    task_id: int,
    step_key: str,
    payload: V2StepReject,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """驳回一步：立即返回 replanning，AI 评估由 /replan/run 推进。

    不在本请求里调模型：LLM 调用可能几十秒，而任务行锁必须短。
    """
    from app.services.ai_assistant.v2.replan import reject_step

    try:
        task = await reject_step(
            session, task_id=task_id, user_id=current_user.id,
            step_key=step_key, feedback=payload.feedback,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "驳回失败，请检查说明后重试",
            key="errors.ai.workflowRejectFailed",
        ) from exc
    return await _v2_task_response(session, task)


def _replan_intent_text(task) -> str:
    """重排意图文本 = 原始请求 + 本轮驳回说明。

    用户可能在驳回时说「改成删除刚才创建的接口」，此时原始请求只有「创建」。
    只看 request_text 会把当前指令漏掉；反馈是服务端落库的本轮输入，与请求
    同等可信。
    """
    parts = [task.request_text or "", getattr(task, "replan_feedback", "") or ""]
    return "\n".join(part for part in parts if part)


@router.post("/v2/tasks/{task_id}/replan/run", response_model=V2TaskRead)
async def run_v2_task_replan(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Drive one replanning attempt; the client polls until it leaves replanning.

    LLM 调用在 replan 服务里、短事务与行锁之外；本路由只负责解析模型配置、
    重建目标守卫元数据（与 /v2/plan 同一实现）。
    """
    from app.services.ai_assistant.v2.followup_targets import (
        build_session_created_apis,
    )
    from app.services.ai_assistant.v2.planner import (
        _safe_assistant_context, has_delete_intent, has_try_send_intent,
    )
    from app.services.ai_assistant.v2.replan import run_replan
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.withdrawal_candidates import (
        build_withdrawal_candidates,
    )
    from app.services.ai_assistant.v2.workflow import task_page_state_hints

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc

    preferred_config_id = None
    if task.conversation_id is not None:
        try:
            conversation = await conv_service.get_owned_conversation(
                session, conversation_id=task.conversation_id,
                user_id=current_user.id,
            )
            preferred_config_id = conversation.selected_config_id
        except Exception:  # noqa: BLE001 - a deleted conversation just means no pin
            preferred_config_id = None
    settings = await resolve_ai_settings(
        session, task.project_id, user=current_user,
        preferred_config_id=preferred_config_id,
    )
    perms = await load_permissions(session, current_user.id)
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "请先配置可用的 AI 模型",
            key="errors.ai.noModelConfigured",
        )

    from app.services.ai_assistant.context_budget import effective_context_window

    registry = build_registry(session, current_user)
    safe_context = _safe_assistant_context(task.context_json or {})
    # task 里保存了建任务时的页面 hints（请求级数据不落会话消息，但重排
    # 仍要沿用同一份“当前页面”口径，否则驳回后原地重排会被守卫判成上下文外）。
    _, allowed_api_ids, example_to_api, page_scope = await _v2_plan_guards(
        session, current_user, safe_context,
        task_page_state_hints(task),
        context_window=effective_context_window(settings),
    )
    # 重排前实时复核项目可见性，防止用户在等待重排期间被移出私有项目后仍泄露资源清单（F2）。
    visible_project_id = await resolve_visible_project(
        session, current_user, task.project_id,
    )
    resources = await _v2_project_resources(session, visible_project_id)
    if page_scope:
        resources = {**(resources or {}), "page_scope": page_scope}
    delete_intent = has_delete_intent(_replan_intent_text(task))
    try_send_intent = has_try_send_intent(_replan_intent_text(task)) or any(
        isinstance(st, dict) and st.get("tool") == "api.try_send"
        for st in (task.plan_json or {}).get("steps") or []
    )
    withdrawal = None
    allowed_example_ids: set[int] = set()
    try_send_allowed_api_ids: set[int] | None = None
    if try_send_intent:
        try_send_allowed_api_ids = set(allowed_api_ids) | _delete_target_api_ids(resources)
        if task.conversation_id is not None:
            cand = (
                await build_session_created_apis(
                    session,
                    conversation_id=task.conversation_id,
                    user_id=current_user.id,
                    project_id=visible_project_id,
                )
                if visible_project_id is not None
                else None
            )
            if (
                (cand is None or (not cand.api_ids and not cand.truncated))
                and (task.project_id is None or visible_project_id is not None)
            ):
                cand = await build_session_created_apis(
                    session,
                    conversation_id=task.conversation_id,
                    user_id=current_user.id,
                    project_id=None,
                    allow_any_project=True,
                )
            if cand is not None:
                try_send_allowed_api_ids |= cand.api_ids
    if delete_intent:
        # 重排确认会按同一守卫复验，这里放宽的口径必须与 /v2/plan 一致。
        allowed_api_ids |= _delete_target_api_ids(resources)
        # 原项目被撤权（task.project_id 非空而 visible_project_id 为 None）时跳过，
        # 避免 project_id=None 触发无项目过滤分支（R2-F2）。
        if task.project_id is None or visible_project_id is not None:
            withdrawal = await build_withdrawal_candidates(
                session, task.conversation_id, current_user.id,
                project_id=visible_project_id, include_task_id=task.id,
            )
        if withdrawal is not None:
            allowed_api_ids |= withdrawal.api_ids
            allowed_example_ids |= withdrawal.example_ids
            example_to_api.update(withdrawal.example_to_api)
    try:
        task = await run_replan(
            session, task_id=task.id, user_id=current_user.id,
            worker_id=f"request-user-{current_user.id}-{uuid.uuid4().hex[:12]}",
            settings=settings, registry=registry,
            allowed_api_ids=allowed_api_ids,
            example_to_api=example_to_api,
            allowed_example_ids=allowed_example_ids,
            try_send_allowed_api_ids=try_send_allowed_api_ids,
            resources=resources,
            withdrawal_candidates=(
                withdrawal.payload() if withdrawal is not None else None
            ),
            delete_intent=delete_intent,
            permissions=perms,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "重新规划失败，请稍后重试",
            key="errors.ai.workflowReplanFailed",
        ) from exc
    return await _v2_task_response(session, task)


@router.post(
    "/v2/tasks/{task_id}/replan/confirm", response_model=V2TaskRead,
)
async def confirm_v2_task_replan(
    task_id: int,
    payload: V2ReplanConfirm,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """应用整份重排提案；live plan 在此之前保持不变。

    revision 是 If-Match：提案生成后计划若被别人改过，确认必须失败而不是
    覆盖。确认前重建目标守卫元数据，防止上下文权限在等待期间发生变化。
    """
    from app.services.ai_assistant.v2.followup_targets import (
        build_session_created_apis,
    )
    from app.services.ai_assistant.v2.planner import (
        _safe_assistant_context, has_delete_intent, has_try_send_intent,
    )
    from app.services.ai_assistant.v2.replan import confirm_replan
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.withdrawal_candidates import (
        build_withdrawal_candidates,
    )
    from app.services.ai_assistant.v2.workflow import task_page_state_hints

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc

    registry = build_registry(session, current_user)
    perms = await load_permissions(session, current_user.id)
    safe_context = _safe_assistant_context(task.context_json or {})
    _, allowed_api_ids, example_to_api, _ = await _v2_plan_guards(
        session, current_user, safe_context,
        task_page_state_hints(task),
    )
    allowed_example_ids: set[int] = set()
    try_send_allowed_api_ids: set[int] | None = None
    replan_text = _replan_intent_text(task)
    # 确认重排前实时复核项目可见性（F2：防止撤权后仍通过确认放行）。
    visible_project_id = await resolve_visible_project(
        session, current_user, task.project_id,
    )
    confirm_resources = None
    if has_try_send_intent(replan_text) or any(
        isinstance(st, dict) and st.get("tool") == "api.try_send"
        for st in (
            (task.proposed_plan_json or {}).get("steps")
            or (task.plan_json or {}).get("steps")
            or []
        )
    ):
        confirm_resources = await _v2_project_resources(session, visible_project_id)
        try_send_allowed_api_ids = (
            set(allowed_api_ids) | _delete_target_api_ids(confirm_resources)
        )
        if task.conversation_id is not None:
            cand = (
                await build_session_created_apis(
                    session,
                    conversation_id=task.conversation_id,
                    user_id=current_user.id,
                    project_id=visible_project_id,
                )
                if visible_project_id is not None
                else None
            )
            if (
                (cand is None or (not cand.api_ids and not cand.truncated))
                and (task.project_id is None or visible_project_id is not None)
            ):
                cand = await build_session_created_apis(
                    session,
                    conversation_id=task.conversation_id,
                    user_id=current_user.id,
                    project_id=None,
                    allow_any_project=True,
                )
            if cand is not None:
                try_send_allowed_api_ids |= cand.api_ids
    if has_delete_intent(replan_text):
        resources = (
            confirm_resources
            if confirm_resources is not None
            else await _v2_project_resources(session, visible_project_id)
        )
        allowed_api_ids |= _delete_target_api_ids(resources)
        if task.project_id is None or visible_project_id is not None:
            withdrawal = await build_withdrawal_candidates(
                session, task.conversation_id, current_user.id,
                project_id=visible_project_id, include_task_id=task.id,
            )
        else:
            withdrawal = None
        if withdrawal is not None:
            allowed_api_ids |= withdrawal.api_ids
            allowed_example_ids |= withdrawal.example_ids
            example_to_api.update(withdrawal.example_to_api)
    try:
        task = await confirm_replan(
            session, task_id=task.id, user_id=current_user.id,
            revision=payload.revision, registry=registry,
            allowed_api_ids=allowed_api_ids,
            example_to_api=example_to_api,
            allowed_example_ids=allowed_example_ids,
            try_send_allowed_api_ids=try_send_allowed_api_ids,
            permissions=perms,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "确认新计划失败，请刷新后重试",
            key="errors.ai.workflowReplanConfirmFailed",
        ) from exc
    return await _v2_task_response(session, task)


@router.post(
    "/v2/tasks/{task_id}/replan/reject", response_model=V2TaskRead,
)
async def reject_v2_task_replan(
    task_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """"""
    from app.services.ai_assistant.v2.replan import reject_replan

    try:
        task = await reject_replan(
            session, task_id=task_id, user_id=current_user.id,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "放弃新计划失败，请刷新后重试",
            key="errors.ai.workflowReplanRejectFailed",
        ) from exc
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
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前任务无法取消",
            key="errors.ai.workflowCannotCancel",
        ) from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/steps/{step_key}/approve", response_model=V2TaskRead)
async def approve_v2_task_step(
    task_id: int,
    step_key: str,
    payload: V2StepApproval,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.tools import build_registry

    try:
        registry = build_registry(session, current_user)
        # 先确认任务归属，再做步骤级权限判定：跨用户请求必须仍是 404，
        # 不能因「该步骤动作被关」泄露别人任务的存在性。判定放在
        # approve_step 的事务之前——拒绝时不得留下任何审批痕迹。
        owned = await v2_owned_task(
            session, task_id=task_id, user_id=current_user.id,
        )
        target = next(
            (item for item in await v2_task_steps(session, task_id=owned.id)
             if item.step_key == step_key),
            None,
        )
        if target is not None:
            definition = registry.get(target.tool_name)
            if definition is not None and definition.action != "read":
                ensure_action_allowed(
                    await load_permissions(session, current_user.id),
                    definition.action,
                )
        await v2_approve_step(
            session, task_id=task_id, step_key=step_key,
            user_id=current_user.id, digest=payload.digest,
            input_patch=payload.input, revision=payload.revision,
            registry=registry,
        )
        task = await v2_owned_task(
            session, task_id=task_id, user_id=current_user.id
        )
        if payload.input:
            from app.services.ai_assistant.v2.body_text import restore_plan_bodies

            # 批准时落库的改动同样要过整份计划审查（可能破坏 $ref / 跨项目目标）；先还原超 2KB 正文。
            steps_rows = await v2_task_steps(session, task_id=task.id)
            review_plan = TaskPlan.model_validate(
                restore_plan_bodies(task.plan_json, steps_rows)
            )
            review = registry.review(review_plan)
            if review.blocking_errors:
                await _mark_task_blocked_by_review(session, task, review)
            else:
                await _recover_review_blocked_steps(session, task, review)
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "任务步骤审批失败",
            key="errors.ai.workflowStepApprovalFailed",
        ) from exc
    return await _v2_task_response(session, task)


class V2PlanRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    project_id: int | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    locale: str = "zh-CN"
    selected_config_id: int | None = None
    # 本次消息附带的 AI 图片 id
    image_ids: list[int] = Field(default_factory=list)
    # 统一入口 当前页面状态（示例编辑器 / 数据银行操作）。
    # 只参与意图预路由，不随消息落库（规范 §6.1）。
    page_state: dict[str, Any] | None = None
    # 多阶段编排（只读探测 + 大纲二次确认 + AI Critic 复核 + 3 轮自愈）：
    # /v2/plan/stream 默认开启；/v2/plan 默认保持单阶段兼容，也可显式开启。
    orchestrate: bool = False
    skip_outline: bool = False


class V2PlanResponse(BaseModel):
    task: V2TaskRead | None
    conversation_id: int
    plan: dict[str, Any]
    issues: list[dict[str, Any]] = Field(default_factory=list)
    # 顶层透传：targets/context_usage 在 plan dict 里随 plan 走；
    # context_missing 单独提升到响应顶层（0 步计划的「缺实体」申报是
    # 前端展示的主要消费者，不该让前端从 plan JSON 里挖）。
    context_missing: list[dict[str, Any]] = Field(default_factory=list)
    # 生成预路由命中：{capability, page_kind}，前端据此决定是否弹补充示例
    # 浮层（只有 generate_template / generate_sql 返回；其余为 None）。
    generation: dict[str, Any] | None = None
    # 服务端权限裁剪出的缺失动作；默认空，保持 generation/0-step 旧分支。
    permission_denied: list[PermissionAction] = Field(default_factory=list)
    # 权限拒绝正文（人工步骤 + 授权提示）：全裁剪时等于落库 assistant.content，
    # 混合计划时是 summary 之后追加的那段；前端本地气泡据此展示，不再置空。
    permission_message: str | None = None
    # 明确拒绝类请求的固定边界文案：前端直接收敛本地气泡，不再转 /stream。
    boundary: str | None = None
    # Router 硬门：本次请求的确定性四分类。旧客户端忽略即可；
    # answer 分支 task 恒为 null，前端按既有 0 步兜底转 /stream。
    kind: str | None = None
    # 分类依据（如 write_verb:新建 / write_intent_ambiguous），供观测与回归统计。
    intent_reason: str | None = None


#: P0-2：项目资源清单里的接口清单上限。取 N+1 条判截断，返回 N 条。
_PROJECT_RESOURCES_API_LIMIT = 200


async def _v2_project_resources(
    session: AsyncSession, project_id: int | None,
) -> dict[str, Any] | None:
    """Bounded project resource manifest for planner/replan prompts.

    数据源只给 id/名称/类型（连接串/密码绝不进提示词）；变量只给
    id/名字/作用域/所属接口（值可能存 token/口令）；资源只给
    id/名字/类型/mime（字节不进提示词）；接口只给
    id/method/path/name/version/example_count —— 模型据此复用既有
    method+path，不再重复创建。「超限 truncated」是清单级事实，与
    ``_shrink_resource_lists`` 的预算裁剪共用同一个顶层键。
    """
    if project_id is None:
        return None
    from app.models.api import Api
    from app.models.asset import Asset
    from app.models.bank_variable import BankVariable
    from app.models.data_source import DataSource
    from app.models.example import ApiExample
    from app.services.ai_assistant.v2.resource_display import display_cell
    from sqlalchemy import func as _sa_func

    ds_rows = (await session.execute(
        _sa_select(DataSource.id, DataSource.name, DataSource.db_type)
        .where(
            DataSource.project_id == project_id,
            DataSource.is_enabled.is_(True),
        )
        .order_by(DataSource.id)
        .limit(51)
    )).all()
    ds_truncated = len(ds_rows) > 50
    ds_rows = ds_rows[:50]
    project = await session.get(Project, project_id)
    var_rows = (await session.execute(
        _sa_select(
            BankVariable.id, BankVariable.name,
            BankVariable.scope, BankVariable.api_id,
            BankVariable.updated_at,
        )
        .where(BankVariable.project_id == project_id)
        .order_by(BankVariable.id)
        .limit(51)
    )).all()
    vars_truncated = len(var_rows) > 50
    var_rows = var_rows[:50]
    asset_rows = (await session.execute(
        _sa_select(
            Asset.id, Asset.name, Asset.kind, Asset.mime, Asset.updated_at,
        )
        .where(Asset.project_id == project_id)
        .order_by(Asset.id)
        .limit(51)
    )).all()
    assets_truncated = len(asset_rows) > 50
    asset_rows = asset_rows[:50]
    api_rows = (await session.execute(
        _sa_select(Api.id, Api.method, Api.path, Api.name, Api.updated_at)
        .where(Api.project_id == project_id)
        .order_by(Api.id)
        .limit(_PROJECT_RESOURCES_API_LIMIT + 1)
    )).all()
    apis_truncated = len(api_rows) > _PROJECT_RESOURCES_API_LIMIT
    api_rows = api_rows[:_PROJECT_RESOURCES_API_LIMIT]
    example_counts: dict[int, int] = {}
    if api_rows:
        counts = (await session.execute(
            _sa_select(ApiExample.api_id, _sa_func.count())
            .where(ApiExample.api_id.in_([row[0] for row in api_rows]))
            .group_by(ApiExample.api_id)
        )).all()
        example_counts = {int(row[0]): int(row[1]) for row in counts}
    resources = {
        # project.update 的版本来源；项目本身没有独立清单条目，放在顶层。
        "project": (
            {"id": project.id, "version": target_version_token(project)}
            if project is not None else None
        ),
        "datasources": [
            {
                "id": row[0],
                "name": display_cell(row[1], 100),
                "db_type": display_cell(row[2], 20),
            }
            for row in ds_rows
        ],
        "variables": [
            {
                "id": row[0],
                "name": display_cell(row[1], 100),
                "scope": display_cell(row[2], 20),
                "api_id": row[3],
                "version": target_version_token(row),
            }
            for row in var_rows
        ],
        "assets": [
            {
                "id": row[0],
                "name": display_cell(row[1], 100),
                "kind": display_cell(row[2], 8),
                "mime": display_cell(row[3], 100),
                "version": target_version_token(row),
            }
            for row in asset_rows
        ],
        "apis": [
            {
                "id": row[0],
                # P2-05/H6：所有资源字符串字段统一清洗（单行化、去
                # Cc/Cf/Cs/Co/Cn/Zl/Zp、长度上限）；JSON 引号由外层序列化。
                "method": display_cell(row[1], 10),
                "path": display_cell(row[2], 255),
                "name": display_cell(row[3], 100),
                "version": target_version_token(row),
                "example_count": example_counts.get(int(row[0]), 0),
            }
            for row in api_rows
        ],
    }
    truncated_kinds = [
        kind
        for kind, truncated in (
            ("apis", apis_truncated),
            ("datasources", ds_truncated),
            ("variables", vars_truncated),
            ("assets", assets_truncated),
        )
        if truncated
    ]
    if truncated_kinds:
        # 清单级事实：某一类超过 50 条（接口 200 条）时只返回 id 升序前 N 条。
        # H2：保留布尔 truncated 兼容旧消费方，同时给出被截的清单类型
        # （去重 + 稳定排序），模型才知道到底是哪一类不完整。
        resources["truncated"] = True
        resources["truncated_kinds"] = sorted(truncated_kinds)
    return resources


def _delete_target_api_ids(resources: dict[str, Any] | None) -> set[int]:
    """删除/撤回请求的目标白名单：当前项目可见接口 id（server 生成，≤200）。

    只放宽删除请求，且这些 id 本来就在提示词里可见；跨项目 id 不会出现。
    权限与逐步 impact 审批仍是执行门槛，这不是授权。
    """
    if not isinstance(resources, dict):
        return set()
    ids: set[int] = set()
    for item in resources.get("apis") or []:
        if not isinstance(item, dict):
            continue
        value = item.get("id")
        if isinstance(value, int) and not isinstance(value, bool):
            ids.add(value)
    return ids


def _declares_api_target(
    context: dict[str, Any], page_state: dict[str, Any] | None,
) -> bool:
    """显式声明只阻止历史回退；从不把未经校验的目标当作可用锚点。"""
    if any(
        source.get(key) is not None
        for source in (context, page_state or {})
        for key in ("api_id", "example_id")
    ):
        return True
    items = context.get("items")
    return isinstance(items, list) and any(
        isinstance(item, dict) and item.get("kind") in ("api", "example")
        for item in items
    )


def _declares_project_target(
    project_id: Any, context: dict[str, Any], page_state: dict[str, Any] | None,
) -> bool:
    """显式声明项目时阻止历史项目回退；不把未经校验的目标当作可用锚点。"""
    if project_id is not None:
        return True
    if any(
        isinstance(source, dict) and source.get("project_id") is not None
        for source in (context, page_state)
    ):
        return True
    items = context.get("items") if isinstance(context, dict) else None
    return isinstance(items, list) and any(
        isinstance(item, dict) and item.get("kind") == "project"
        for item in items
    )


_PRIOR_GOAL_LOOKBACK = 3
_ELLIPTICAL_FOLLOWUP_ZH = re.compile(r"[^？?\n]{1,40}呢[？?]*")
_EXPLANATORY_QUESTION_WORDS = (
    "怎么", "如何", "为什么", "什么", "哪", "几", "多少", "是否",
    "能不能", "能否", "可否", "可不可以", "要不要", "用不用",
    "需不需要", "该不该", "何时", "什么时候", "吗",
)
_EN_EXPLANATORY_QUESTION = re.compile(
    r"\b(?:what|how|why|explain|does|is|should|which|where|when)\b",
    re.IGNORECASE,
)


_NON_PROJECT_DOMAIN_RE = re.compile(
    r"接口|响应模板|模板|示例|前置步骤|后置步骤|数据源|数据银行|变量|资源库|素材|目录"
    r"|\b(?:mock|sql|api|endpoint|template|example|datasource|variable|asset|pre[_-]?step|post[_-]?step)\b",
    re.IGNORECASE,
)
_BANK_DOMAIN_MENTION_RE = re.compile(
    r"数据源|数据银行|前置步骤|后置步骤|查库|全局变量|接口级?变量|局部变量|捕获|\b(?:datasource|variable|sql)\b",
    re.IGNORECASE,
)
_API_DOMAIN_MENTION_RE = re.compile(
    r"接口|响应模板|模板|示例|目录|\b(?:mock|api|endpoint|template|example|directory)\b",
    re.IGNORECASE,
)


def _message_crosses_planner_domain(domain: str | None, message: str) -> bool:
    """复合指令跨越单域裁剪边界时返回 True，由调用方放开全量工具 schema。"""
    text = (message or "").strip()
    if not text or not domain:
        return False
    if domain == "project":
        return bool(_NON_PROJECT_DOMAIN_RE.search(text))
    if domain == "api":
        return bool(_BANK_DOMAIN_MENTION_RE.search(text))
    if domain == "bank":
        return bool(_API_DOMAIN_MENTION_RE.search(text))
    return False


def _history_has_non_project_write_goal(history: list[dict[str, Any]]) -> bool:
    """最近几条用户消息里是否存在非纯建项目/非删除的写或生成目标。"""
    from app.services.ai_assistant.v2.planner import (
        _is_explicit_project_creation_command, has_delete_intent,
    )
    from app.services.ai_assistant.v2.router import classify_intent

    user_texts = [
        str(item.get("content") or "").strip()
        for item in history
        if isinstance(item, dict) and item.get("role") == "user"
    ]
    for text in reversed(user_texts[-_PRIOR_GOAL_LOOKBACK:]):
        if not text:
            continue
        if _is_explicit_project_creation_command(text) or has_delete_intent(text):
            continue
        if classify_intent(message=text).kind in {"write", "generate"}:
            return True
    return False


def _is_unresolved_write_followup_question(
    message: str, history: list[dict[str, Any]],
) -> bool:
    """识别如「10 个接口呢？」这类不带疑问词的省略式追问。

    仅在会话历史里已有非建项目写/生成目标时放行给规划器；单轮提问或
    带「怎么/什么/为什么/哪/吗」等解释型疑问词的句子仍走 read_question 短路。
    """
    text = unicodedata.normalize("NFKC", message or "").strip()
    if not _ELLIPTICAL_FOLLOWUP_ZH.fullmatch(text):
        return False
    if any(word in text for word in _EXPLANATORY_QUESTION_WORDS):
        return False
    if _EN_EXPLANATORY_QUESTION.search(text):
        return False
    return _history_has_non_project_write_goal(history)


def _effective_task_project_id(
    target: int | None,
    followup_project: Any,
    plan: Any,
    session_created_apis: Any = None,
) -> int | None:
    """任务级 project_id：若全部步骤明确指向同会话新建接口所在唯一项目则对齐该项目，
    否则优先显式上下文或跟进项目（防用户在项目 A 页面续聊会话 B 创建的项目 B 接口时错挂项目 A）。"""
    steps = getattr(plan, "steps", ()) or ()
    step_project_ids = [
        step.input.get("project_id")
        for step in steps
        if isinstance(getattr(step, "input", None), dict)
        and type(step.input.get("project_id")) is int
    ]
    if not step_project_ids and steps and session_created_apis is not None:
        session_api_ids = getattr(session_created_apis, "api_ids", None) or set()
        step_api_ids = [
            step.input.get("api_id")
            for step in steps
            if isinstance(getattr(step, "input", None), dict)
            and type(step.input.get("api_id")) is int
        ]
        if (
            step_api_ids
            and len(step_api_ids) == len(steps)
            and all(aid in session_api_ids for aid in step_api_ids)
        ):
            resolved_pid = session_created_apis.project_id_for_api_ids(set(step_api_ids))
            if type(resolved_pid) is int and resolved_pid > 0:
                return resolved_pid
    if target is not None:
        return target
    candidate = getattr(followup_project, "project_id", None)
    if type(candidate) is not int or candidate <= 0:
        return None
    if step_project_ids and all(pid == candidate for pid in step_project_ids):
        return candidate
    return None


async def _v2_plan_guards(
    session: AsyncSession, user: User, safe_context: dict[str, Any],
    page_state: dict[str, Any] | None = None,
    *,
    context_window: int | None = None,
) -> tuple[dict[str, Any], set[int], dict[int, int], dict[str, Any]]:
    """Build the bundle + target-guard sets shared by /v2/plan and replan.

    ``allowed_api_ids``：可见条目解析出的 api id 集合——目标守卫用它拦截
    「凭空编 id 绕过上下文边界」；
    ``example_to_api``：示例 id → api id 映射——example_id 字面量先解析回
    api 再比对（示例属于接口，放行一个别项目示例 = 放行该接口）。
    ``page_scope``：当前页面的接口/模板与直接上游的展示清单（只含 id、
    方法、路径、名称），由调用方并入规划器资源，保证「守卫允许的 id」在
    提示词里真的可见。

    ``page_state``：当前页面的路由 hints（示例编辑器/数据银行）。页面上的
    当前接口与其直接上游必须算可信上下文，否则「就在这个模板页上改它」
    会被守卫判成上下文外——规划器 prompt 早已允许 page_state 作为 id 来源，
    守卫与它同口径。所有 id 仍由 ``resolve_page_context_scope`` 查库复核。
    """
    from app.services.ai_assistant.v2.context_bundle import (
        build_context_bundle, resolve_page_context_scope,
    )

    # bundle 查库基准用托盘自带的项目（白名单后的 project_id）：全局会话里
    # target 可为 None 而托盘仍指向某项目，用 target 会让可见条目全体 missing。
    bundle = await build_context_bundle(
        session, user, safe_context.get("project_id"), safe_context,
        context_window=context_window,
    )
    allowed_api_ids: set[int] = {
        item["id"] for item in safe_context.get("items") or []
        if item.get("kind") == "api" and not item.get("missing")
        and any(b["client_id"] == item["client_id"] and not b.get("missing")
                for b in bundle["items"])
    }
    example_to_api: dict[int, int] = {}
    for item, enriched in zip(
        safe_context.get("items") or [], bundle["items"], strict=False,
    ):
        if item.get("kind") != "api" or enriched.get("missing"):
            continue
        for ex in enriched.get("bundle", {}).get("examples") or []:
            example_to_api[ex["id"]] = item["id"]
    page_api_ids, page_examples, page_scope = await resolve_page_context_scope(
        session, user, safe_context.get("project_id"), page_state,
    )
    allowed_api_ids |= page_api_ids
    example_to_api.update(page_examples)
    allowed_api_ids |= set(example_to_api.values())
    return bundle, allowed_api_ids, example_to_api, page_scope


async def _existing_default_project_codes(
    session: AsyncSession, now: datetime,
) -> set[str]:
    """Existing codes that can collide with this second's default identity.

    Only the deterministic base and its ``-N`` suffixes matter; querying the
    narrow prefix avoids pulling every historical AI project code.

    Pending plans also count: a second click in the same second sees a task
    whose project.create step already materialized ``ai-project-<epoch>``
    but whose row is not in ``Project`` yet. Querying only the live table
    would hand both tasks the same code and fail the second at execution
    with the generic ``tool_execution_failed``.
    """
    from app.services.ai_assistant.v2.planner import _default_project_identity

    base = _default_project_identity(now, set())["code"]
    rows = await session.execute(
        _sa_select(Project.code).where(Project.code.like(f"{base}%"))
    )
    codes = {code for (code,) in rows if isinstance(code, str)}
    # A task from an earlier second cannot own this second's base, so a
    # short window keeps the scan bounded; generation happens only on
    # explicit create-project intent.
    pending = await session.execute(
        _sa_select(AIWorkflowTask.plan_json).where(
            AIWorkflowTask.status.not_in(
                ("completed", "failed", "cancelled", "cancelling")
            ),
            AIWorkflowTask.created_at >= now - timedelta(minutes=5),
        )
    )
    for (plan,) in pending:
        steps = plan.get("steps") if isinstance(plan, dict) else None
        for step in steps or []:
            if not isinstance(step, dict) or step.get("tool") != "project.create":
                continue
            step_input = step.get("input")
            code = step_input.get("code") if isinstance(step_input, dict) else None
            if isinstance(code, str) and code.startswith(base):
                codes.add(code)
    return codes


@router.post("/v2/plan", response_model=V2PlanResponse)
async def plan_v2_task(
    payload: V2PlanRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Turn natural language into a reviewed, durable V2 task plan."""
    return await _execute_v2_plan(
        payload, session, current_user, orchestrate=payload.orchestrate,
    )


SSE_KEEPALIVE_S: float = 15.0


def _sse_workflow_stream(
    *,
    user_id: int,
    work_coro_factory: Callable[
        [AsyncSession, User, Callable[[str, str, int | None], Awaitable[None]]],
        Awaitable[BaseModel],
    ],
    fallback_message: str,
    fallback_key: str,
    log_label: str,
    keepalive_s: float | None = None,
) -> StreamingResponse:
    """Shared SSE streaming wrapper with independent DB session and keepalive heartbeats."""
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
    effective_keepalive = SSE_KEEPALIVE_S if keepalive_s is None else keepalive_s

    async def on_progress(stage: str, message: str, attempt: int | None) -> None:
        await queue.put((
            "progress",
            {"stage": stage, "message": message, "attempt": attempt},
        ))

    async def _worker() -> None:
        try:
            async with SessionLocal() as stream_session:
                stream_user = await stream_session.get(User, user_id)
                if stream_user is None or getattr(stream_user, "is_disabled", False):
                    raise AppError(
                        ErrorCode.UNAUTHORIZED,
                        "登录状态已失效，请重新登录",
                        key="errors.auth.sessionExpired",
                    )
                resp = await work_coro_factory(stream_session, stream_user, on_progress)
                await queue.put(("done", resp.model_dump(mode="json")))
        except AppError as exc:
            err_payload: dict[str, Any] = {
                "code": (
                    int(exc.code) if hasattr(exc.code, "__int__")
                    else getattr(exc.code, "value", str(exc.code))
                ),
                "message": exc.message,
                "message_key": exc.key,
                "key": exc.key,
            }
            if getattr(exc, "params", None):
                err_payload["params"] = exc.params
            if getattr(exc, "message_en", None):
                err_payload["message_en"] = exc.message_en
            status_code = getattr(exc, "status_code", None) or getattr(exc, "status", None)
            if status_code:
                err_payload["status_code"] = status_code
            await queue.put(("error", err_payload))
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).warning(
                "%s failed unexpectedly", log_label, exc_info=True,
            )
            await queue.put(("error", {
                "code": ErrorCode.BAD_REQUEST.value,
                "status_code": 400,
                "message": fallback_message,
                "message_key": fallback_key,
                "key": fallback_key,
            }))
        finally:
            await queue.put(None)

    async def gen():
        yield "event: open\ndata: {}\n\n"
        worker = asyncio.create_task(_worker())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=effective_keepalive)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                event_name, event_data = item
                yield (
                    f"event: {event_name}\ndata: "
                    + json.dumps(event_data, ensure_ascii=False)
                    + "\n\n"
                )
        finally:
            if not worker.done():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/v2/plan/stream")
async def stream_v2_plan(
    payload: V2PlanRequest,
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
    """Multi-stage V2 planning with SSE progress events (discover/outline/compile/verify/critic).

        StreamingResponse 返回后 FastAPI 立即关闭路由级 Depends(get_session)，因此
        后台 worker 必须自持独立的 SessionLocal() 会话生命周期，避免连接池泄漏。
    """
    return _sse_workflow_stream(
        user_id=current_user.id,
        work_coro_factory=lambda stream_session, stream_user, on_progress: _execute_v2_plan(
            payload, stream_session, stream_user,
            orchestrate=True, on_progress=on_progress,
        ),
        fallback_message="AI 任务规划失败，请调整描述后重试",
        fallback_key="errors.ai.workflowPlanningFailed",
        log_label="v2/plan/stream",
    )


async def _execute_v2_plan(
    payload: V2PlanRequest,
    session: AsyncSession,
    current_user: User,
    *,
    orchestrate: bool = False,
    on_progress: Any = None,
) -> V2PlanResponse:
    """Core V2 planner pipeline shared by /v2/plan and /v2/plan/stream."""
    from types import SimpleNamespace
    from app.services.ai_assistant.v2.followup_targets import (
        build_followup_project, build_followup_targets,
        build_session_created_apis, mentions_prior_apis_batch,
        mentions_prior_target,
    )
    from app.services.ai_assistant.v2.orchestrator import (
        MAX_COMPILE_REPAIRS,
        compile_verify_and_repair,
        run_discovery_and_outline,
        should_confirm_outline,
    )
    from app.services.ai_assistant.v2.registry import (
        FOLLOWUP_API_TOOLS, ToolValidationIssue,
    )
    from app.services.ai_assistant.v2.planner import (
        _has_new_project_intent, _is_explicit_project_creation_command,
        _safe_assistant_context,
        build_planner_messages,
        has_delete_intent, has_nonempty_selection, has_try_send_intent,
        normalize_apply_modes, parse_and_review_plan,
        plan_permission_violations,
        raise_if_prompt_exceeds_context_window,
        request_needs_active_body,
    )
    from app.services.ai_assistant.context_budget import (
        context_window_exceeded_error,
        effective_context_window,
    )
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.withdrawal_candidates import (
        build_withdrawal_candidates, mentions_session_withdrawal,
    )
    from app.services.ai_assistant.v2.workflow import (
        PAGE_STATE_CONTEXT_KEY,
        create_outline_task as create_v2_outline_task,
        create_task as create_v2_task,
    )
    from logging import ERROR
    from time import perf_counter

    from app.services.ai_assist import _call_llm, get_last_model, get_last_usage
    from app.services.ai_usage import effective_max_tokens, record_usage

    from app.services.ai_image_gate import reject_current_images_if_disabled
    await reject_current_images_if_disabled(session, payload.image_ids)

    conversation = None
    if payload.selected_config_id is not None:
        if await user_may_use_config(
                session, payload.selected_config_id, current_user) is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "所选 AI 配置已不可用，请重新选择",
                key="errors.ai.selectedConfigUnavailable",
            )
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
    # 调用日志诊断是确定性只读能力：必须在解析模型配置与进入规划器之前
    # 短路。判据直接复用 /stream 的 plan_capability，避免同一句话两个入口
    # 得到不同能力（例如「最近新建项目失败了怎么办」被判成写意图）。
    # 位置放在项目访问校验**之前**：全局日志问题不依赖页面上下文，页面
    # 项目被删/撤权时不应先 403。
    from app.services.ai_assistant.capabilities import plan_capability
    if plan_capability(payload.message).capability == "query_call_logs":
        conversation.updated_at = datetime.now().astimezone()
        await session.commit()
        return V2PlanResponse(
            task=None,
            conversation_id=conversation.id,
            plan={},
            issues=[],
            context_missing=[],
        )
    target = await resolve_visible_project(session, current_user, payload.project_id)
    if payload.project_id is not None and target is None:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "无权访问指定项目",
            key="errors.ai.noProjectAccess",
        )
    # project_id 合并语义：target（payload 顶层 project_id 经
    # resolve_visible_project 收敛）**优先于托盘自带的**——但 target=None
    # （全局会话没点名项目）时不能洗掉托盘的：托盘条目要靠它查库充实。
    _context_project = target if target is not None else payload.context.get("project_id")
    safe_context = _safe_assistant_context(
        {**payload.context, "project_id": _context_project},
    )
    request_image_ids = [int(i) for i in payload.image_ids]
    # 明确拒绝类请求优先于模型配置解析与规划器：没有可用模型时也必须给
    # 固定边界回答，不能先撞「请先配置模型」——否则默认 V2 入口与 V1
    # /stream 的口径分裂。位置在项目访问校验之后，拒绝不绕过归属/权限。
    from app.services.ai_assistant.capabilities import _looks_like_disallowed_request
    from app.services.ai_assistant.runner import _scope_boundary_answer

    if _looks_like_disallowed_request(payload.message):
        boundary = _scope_boundary_answer(payload.locale)
        session.add(AIMessage(
            conversation_id=conversation.id,
            role="user",
            content=payload.message,
            context=safe_context,
        ))
        session.add(AIMessage(
            conversation_id=conversation.id,
            role="assistant",
            content=boundary,
            context=safe_context,
            # 固定边界回答不是模型产出，没有实际使用的 AI 配置。
            ai_config_id=None,
            meta={"boundary": True},
        ))
        conversation.updated_at = datetime.now().astimezone()
        await session.commit()
        return V2PlanResponse(
            task=None,
            conversation_id=conversation.id,
            plan={},
            issues=[],
            context_missing=[],
            boundary=boundary,
        )
    # 能力总览同样不依赖模型配置：它是 runner 的确定性回答。默认前端先走
    # /v2/plan，若这里落到规划器，能力问题会变成任务卡；若先解析模型配置，
    # 未配置模型的用户会被「请先配置模型」挡住。返回 0 步让前端转 /stream，
    # 由 /stream 落用户消息并生成两段式回答（不消耗规划模型调用）。
    from app.services.ai_assistant.capabilities import (
        _explicit_write_or_nav,
        _looks_like_capability_overview,
    )
    if (_looks_like_capability_overview(payload.message)
            and not _explicit_write_or_nav(payload.message)):
        conversation.updated_at = datetime.now().astimezone()
        await session.commit()
        return V2PlanResponse(
            task=None,
            conversation_id=conversation.id,
            plan={},
            issues=[],
            context_missing=[],
        )
    settings = await resolve_ai_settings(
        session, target,
        user=current_user,
        # 项目链有可用行时 preferred 不参与（它只在回落层生效）；
        # 项目链为空时，用户在全局会话里选的个人模型要继续沿用。
        preferred_config_id=conversation.selected_config_id,
    )
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "请先配置可用的 AI 模型",
            key="errors.ai.noModelConfigured",
        )
    # 当前消息带图但模型不支持视觉 → 400；历史图片走跳过+注明。
    if request_image_ids and not getattr(settings, "supports_vision", False):
        raise AppError(
            ErrorCode.VISION_UNSUPPORTED,
            "当前模型不支持图片输入，请换用支持视觉的模型或移除图片",
            key="errors.ai.visionUnsupported",
        )
    # 确定性预路由：模板 / 前置步骤 / SQL 三类生成意图不能进
    # V2 规划器——模型会把「生成响应模板」规划成 api_example.update 之类的
    # 写步骤，用臆造内容代替生成链路。命中时直接返回空计划，由前端按既有
    # task==null 分支转 /stream 生成。
    #
    # 位置刻意在用户消息落库与图片绑定之前：预路由不留下任何会话痕迹，
    # 也不消耗一次规划模型调用。显式创建/删除/导航先短路，交给 V2 规划器
    # （「创建一个接口并生成模板」不能被 generate_template 抢走）。
    from app.services.ai_assistant.capabilities import (
        GENERATION_CAPABILITIES,
        _explicit_write_or_nav,
        plan_capability_with_page,
    )
    from app.services.ai_assistant.page_state import (
        page_state_hints,
        parse_page_state,
    )

    parsed_page_state = parse_page_state(payload.page_state)
    page_hints = page_state_hints(parsed_page_state.state)
    from app.services.ai_assistant.runner import _recent_history

    routing_context = {**safe_context, **page_hints}
    routing_history = await _recent_history(
        session, conversation.id, before_id=None,
    )
    routed = plan_capability_with_page(
        payload.message, routing_context,
        history=routing_history, page_state=page_hints,
    )
    # 显式写/导航是既有链路的最高优先级：生成预路由与 Router 硬门都不得
    # 抢走（「创建一个接口并生成模板」要进规划器）。只求值一次，结果同时
    # 供下面两处门与响应里的 kind 契约使用。
    # 收口后 V1 生成门在生产态固定关闭（v2_only）：仅当对应域仍开启
    # V1 生成（@pytest.mark.pre_migration_v1）时才短路转 /stream，否则留在
    # V2 走规划器产出任务卡（否则 /v2/plan 把修改请求甩给 /stream，/stream
    # 因 generation_allowed=False 降级纯文本问答，形成死锁）。
    _generation_v1_domains = {
        "generate_template": "workbench",
        "generate_pre_steps": "steps",
        "generate_sql": "bank_operation",
    }
    explicit_write_or_nav = _explicit_write_or_nav(payload.message)
    if not explicit_write_or_nav:
        gen_domain = _generation_v1_domains.get(routed.capability)
        if (
            routed.capability in GENERATION_CAPABILITIES
            and gen_domain is not None
            and await generation_allowed(session, gen_domain)
        ):
            conversation.updated_at = datetime.now().astimezone()
            await session.commit()
            generation = None
            if routed.capability in ("generate_template", "generate_sql"):
                generation = {
                    "capability": routed.capability,
                    "page_kind": page_hints.get("page_kind"),
                }
            return V2PlanResponse(
                task=None,
                conversation_id=conversation.id,
                plan={},
                issues=[],
                context_missing=[],
                generation=generation,
            )
    # Router 硬门：只读问答不进规划器。分类是纯函数，
    # 写证据（写动词/页面目标 + 写动作）优先于问句，**不会**把「新建接口」
    # 判成 answer-only。显式创建/删除/导航仍交给既有规划链路，避免抢走导航卡。
    from app.services.ai_assistant.v2.router import classify_intent

    intent = classify_intent(
        message=payload.message,
        page_context=(
            parsed_page_state.state.model_dump()
            if parsed_page_state.state is not None else None
        ),
    )
    unresolved_followup = (
        intent.matched_rule == "read_question"
        and routed.capability not in ("query_projects", "query_apis", "query_call_logs")
        and _is_unresolved_write_followup_question(payload.message, routing_history)
    )
    if (intent.kind == "answer"
            and intent.matched_rule != "default_answer"
            and not explicit_write_or_nav
            and not unresolved_followup):
        conversation.updated_at = datetime.now().astimezone()
        await session.commit()
        return V2PlanResponse(
            task=None,
            conversation_id=conversation.id,
            plan={},
            issues=[],
            context_missing=[],
            kind=intent.kind,
            intent_reason=intent.reason,
        )
    # 响应契约：kind 只在「Router 决定的就是实际走的链路」时回报。
    # - 显式写/导航覆盖了 answer 分类：规划器仍会建任务，回报 answer 会让
    #   前端误判成纯问答；
    # - default_answer（无任何意图证据）或省略式写追问按契约保守交给规划器，
    #   不算 Router 决定。
    # 这些情况都回报 None。
    router_decided = not (
        intent.matched_rule == "default_answer"
        or unresolved_followup
        or (intent.kind == "answer" and explicit_write_or_nav)
    )
    gate_kind = intent.kind if router_decided else None
    gate_reason = intent.reason if gate_kind is not None else None
    # 修复轮 C：用户消息 + 图片绑定在 LLM / usage / task 之前落库，且同一事务。
    # 绑定失败抛 400 时整条请求不留消息、任务、用量；之后 prepare_current_images
    # 按已绑定的 conversation/message 读取，不再靠 user 归属的临时口径。
    user_message = AIMessage(
        conversation_id=conversation.id,
        role="user",
        content=payload.message,
        context=safe_context,
    )
    session.add(user_message)
    if request_image_ids:
        from app.services.ai_image_binding import bind_images
        from app.services.system_settings import (
            DEFAULT_IMAGE_PER_MESSAGE_MAX, get_int_setting,
        )

        try:
            await bind_images(
                session,
                user_id=current_user.id,
                image_ids=request_image_ids,
                conversation_id=conversation.id,
                message_row=user_message,
                per_message_max=await get_int_setting(
                    session, "ai_image_per_message_max",
                    DEFAULT_IMAGE_PER_MESSAGE_MAX,
                ),
            )
        except ValueError as image_exc:
            await session.rollback()
            raise app_error_from_value_error(image_exc, ErrorCode.BAD_REQUEST) from image_exc
    await session.commit()
    perms = await load_permissions(session, current_user.id)
    registry = build_registry(session, current_user, locale=payload.locale)
    cw = effective_context_window(settings)
    # /8：bundle + 目标守卫元数据（与 /replan/run 共用同一实现）。
    # page_hints：当前页面是请求级可信上下文，守卫必须与规划器 prompt 同口径。
    bundle, allowed_api_ids, example_to_api, page_scope = await _v2_plan_guards(
        session, current_user, safe_context, page_hints,
        context_window=cw,
    )
    delete_intent = has_delete_intent(payload.message)
    create_project_intent = _has_new_project_intent(payload.message)
    # 闸门绕过只认「整句就是新建项目命令」；否定句/复合句仍被拒绝
    # 。与上面的宽松提示是两个语义，不要合并。
    explicit_project_creation = _is_explicit_project_creation_command(
        payload.message)
    followup_project = None
    if (
        target is None and payload.conversation_id is not None
        and not explicit_project_creation
        and routed.capability != "create_project"
        and not _declares_project_target(
            payload.project_id, payload.context, payload.page_state,
        )
    ):
        raw_followup_project = await build_followup_project(
            session, conversation_id=conversation.id, user_id=current_user.id,
        )
        if (
            raw_followup_project.project_id is not None
            or raw_followup_project.ambiguous
            or raw_followup_project.truncated
        ):
            followup_project = raw_followup_project
    # 数据源/变量/资源清单：只给可引用 id 与展示名，敏感值绝不进提示词。
    # 无页面项目但同会话刚新建唯一可写项目且非删除意图时，附带其资源清单以便去重。
    resource_project_id = target
    if (
        resource_project_id is None and not delete_intent
        and followup_project is not None
        and followup_project.project_id is not None
    ):
        resource_project_id = followup_project.project_id
    resources = await _v2_project_resources(session, resource_project_id)
    if page_scope:
        # 守卫放行的页面/上游 id 必须在提示词里可见，否则模型只能靠猜。
        resources = {**(resources or {}), "page_scope": page_scope}
    # P1-1：撤回/删除请求的目标就是当前项目里用户能看到的接口；不并进来，
    # 模型即使看到清单也会被目标守卫判成「上下文外 id」。
    # 结构化候选补齐两个盲区：项目接口 >200 条时新接口落在清单截断尾部，
    # 以及前序任务创建、但事实文本 1500 字符装不下的资源。
    withdrawal = None
    allowed_example_ids: set[int] = set()
    followup = None
    session_created_apis = None
    # 即使显式目标在清洗或查库时被丢弃，也不能换成历史接口；仍走旧守卫。
    if (
        not delete_intent and payload.conversation_id is not None
        and not allowed_api_ids and intent.kind == "write"
        and mentions_prior_target(payload.message)
        and not _declares_api_target(payload.context, payload.page_state)
    ):
        followup = await build_followup_targets(
            session, conversation_id=conversation.id, user_id=current_user.id,
            project_id=target,
        )
    # 批量续改/补模板/试一试同会话已建出的一组接口：
    # - 显式批量指代旧接口（batch_prior_apis）：允许原地写工具（并入 allowed_api_ids）
    # - 纯试一试意图（try_send_intent）：仅并入 try_send_allowed_api_ids，绝不放宽写工具边界（F1）
    batch_prior_apis = mentions_prior_apis_batch(payload.message)
    try_send_intent = has_try_send_intent(payload.message)
    session_apis_project_id = (
        target if target is not None
        else (followup_project.project_id if followup_project is not None else None)
    )
    if (
        not delete_intent and payload.conversation_id is not None
        and (batch_prior_apis or try_send_intent)
    ):
        candidate_apis = (
            await build_session_created_apis(
                session,
                conversation_id=conversation.id,
                user_id=current_user.id,
                project_id=session_apis_project_id,
            )
            if session_apis_project_id is not None
            else None
        )
        # 当前浏览页面所在项目下没有本会话新建接口时，回退查本会话跨项目新建的存活接口
        # （用户在项目 A 页面续聊会话 B 创建的项目 B 接口并说「再次试一试」时不会漏召回）；
        # 若为写工具批量指代（batch_prior_apis）且当前已显式附带托盘/页面目标，不跨项目并入写范围（F4）。
        used_cross_project_fallback = False
        if candidate_apis is None or (
            not candidate_apis.api_ids and not candidate_apis.truncated
        ):
            if try_send_intent or (
                not allowed_api_ids
                and not _declares_api_target(payload.context, payload.page_state)
            ):
                candidate_apis = await build_session_created_apis(
                    session,
                    conversation_id=conversation.id,
                    user_id=current_user.id,
                    project_id=None,
                    allow_any_project=True,
                )
                used_cross_project_fallback = True
        if candidate_apis is not None and candidate_apis.api_ids:
            session_created_apis = candidate_apis
            if batch_prior_apis and (
                not used_cross_project_fallback
                or (
                    not allowed_api_ids
                    and not _declares_api_target(payload.context, payload.page_state)
                )
            ):
                allowed_api_ids |= candidate_apis.api_ids
    try_send_allowed_api_ids: set[int] | None = (
        (
            set(allowed_api_ids)
            | _delete_target_api_ids(resources)
            | (session_created_apis.api_ids if session_created_apis is not None else set())
        )
        if try_send_intent
        else None
    )
    if delete_intent:
        # 明确「撤回本会话/刚才/上次创建」时，目标只来自既有同会话撤回候选
        # 与 tray/page_state 显式锚；候选为空时不得把普通项目接口清单补成来源。
        # 显式点名路径/ID/名称的普通删除仍保留项目资源准入。
        if not mentions_session_withdrawal(payload.message):
            allowed_api_ids |= _delete_target_api_ids(resources)
        withdrawal = await build_withdrawal_candidates(
            session, conversation.id, current_user.id, project_id=target,
        )
        if withdrawal is not None:
            allowed_api_ids |= withdrawal.api_ids
            allowed_example_ids |= withdrawal.example_ids
            example_to_api.update(withdrawal.example_to_api)
    # F 项（project_activity）：项目最近的人工操作事实。target 已由
    # resolve_visible_project 收敛成可见项目；无项目时返回空、不注入。
    from app.services.ai_assistant.v2.project_activity import (
        build_project_activity,
    )
    project_activity = await build_project_activity(session, target)
    # 多轮历史 + 图片附件。V2 的用户消息在规划成功后才落库，
    # 因此这里取「当前消息之前」的全部历史（before_id=None）。
    from app.services.ai_assistant.runner import _recent_history
    from app.services.ai_multimodal import (
        annotate_history_without_vision,
        prepare_current_images,
        prepare_history_images,
    )
    from app.services.system_settings import get_int_setting

    history = await _recent_history(
        session, conversation.id, before_id=user_message.id,
    )
    image_limit = await get_int_setting(
        session, "ai_image_per_request_max", 8,
    )
    if getattr(settings, "supports_vision", False):
        current_parts = await prepare_current_images(
            session, image_ids=request_image_ids,
            conversation_id=conversation.id,
            message_id=user_message.id,
            limit=image_limit,
        )
        history = await prepare_history_images(
            session, history=history, current_ids=request_image_ids,
            conversation_id=conversation.id, limit=image_limit,
        )
    else:
        current_parts = []
        history = annotate_history_without_vision(history)
    # 多阶段编排升级：放开单域裁剪（planner 域预算已提升至 32k），
    # 始终提供全量工具 schema 与规则，彻底避免跨模块指令因隐藏工具定义而规划失败。
    planner_domain = None
    planning_started = perf_counter()
    planning_stage: Literal["llm", "usage", "review", "permissions"] = "llm"
    cfg = (
        await session.get(AIConfig, settings.ai_config_id)
        if settings.ai_config_id else None
    )
    out_limit = effective_max_tokens(settings, cfg)

    async def _record_planner_usage() -> None:
        await record_usage(
            session, project_id=target, user_id=current_user.id,
            model=get_last_model() or settings.model,
            usage=get_last_usage(), cfg=cfg, purpose="planner",
            max_tokens=effective_max_tokens(settings, cfg),
        )

    discovery_outcome = None
    discovered_facts: dict[str, Any] | None = None
    confirmed_outline_payload: dict[str, Any] | None = None
    verifier_issues: list[ToolValidationIssue] = []
    turn_persisted = False
    try:
        if orchestrate:
            discovery_outcome = await run_discovery_and_outline(
                session, current_user,
                settings=settings,
                call_llm=_call_llm,
                record_usage_fn=_record_planner_usage,
                request_text=payload.message,
                locale=payload.locale,
                target_project_id=resource_project_id,
                context=safe_context,
                history=history,
                page_state=page_hints,
                on_progress=on_progress,
            )
            discovered_facts = discovery_outcome.snapshot.to_prompt_payload() or None
            # 路由与 Stage 1 一致判定为纯问答时，回落到 /stream 问答流。
            if (
                discovery_outcome.intent == "qa"
                and intent.kind == "answer"
                and not explicit_write_or_nav
                and not create_project_intent
                and not delete_intent
                and not try_send_intent
                and discovery_outcome.direct_plan_raw is None
            ):
                await _discard_planning_turn(
                    session, user_message=user_message,
                    image_ids=request_image_ids, user_id=current_user.id,
                )
                conversation.updated_at = datetime.now(timezone.utc)
                await session.commit()
                turn_persisted = True
                return V2PlanResponse(
                    task=None,
                    conversation_id=conversation.id,
                    plan={},
                    issues=[],
                    context_missing=[],
                    kind="answer",
                    intent_reason="orchestrator_qa",
                )
            # Stage 2：复杂 / 跨模块 / 批量 / 存在人工接力缺口 / 有歧义 → 先出大纲卡二次确认。
            if (
                discovery_outcome.outline is not None
                and discovery_outcome.direct_plan_raw is None
                and not payload.skip_outline
                and should_confirm_outline(discovery_outcome.outline)
            ):
                outline_dict = discovery_outcome.outline.model_dump(mode="json")
                outline_project_id = target or (
                    discovery_outcome.outline.target_project_id
                    if discovery_outcome.outline.target_project_id
                    in discovery_outcome.snapshot.writable_project_ids
                    else resource_project_id
                )
                task_context = dict(safe_context)
                if page_hints:
                    task_context[PAGE_STATE_CONTEXT_KEY] = page_hints
                outline_task = await create_v2_outline_task(
                    session,
                    user_id=current_user.id,
                    conversation_id=conversation.id,
                    project_id=outline_project_id,
                    outline=outline_dict,
                    request_text=payload.message,
                    context=task_context,
                    discovered_facts=discovered_facts,
                )
                session.add(AIMessage(
                    conversation_id=conversation.id,
                    role="assistant",
                    content=outline_task.summary,
                    context=safe_context,
                    ai_config_id=settings.ai_config_id,
                    meta={
                        "workflow_task_id": outline_task.id,
                        "workflow_status": outline_task.status,
                        "goal": outline_task.goal,
                        "outline_confirmation": True,
                    },
                ))
                conversation.updated_at = datetime.now(timezone.utc)
                await session.commit()
                turn_persisted = True
                return V2PlanResponse(
                    task=await _v2_task_response(session, outline_task),
                    conversation_id=conversation.id,
                    plan=outline_task.plan_json,
                    issues=[],
                    context_missing=[],
                    kind=gate_kind or discovery_outcome.intent,
                    intent_reason=gate_reason or "orchestrator_outline",
                )
            if discovery_outcome.outline is not None:
                confirmed_outline_payload = discovery_outcome.outline.model_dump(mode="json")
                if (
                    discovery_outcome.outline.explicit_project_creation
                    and create_project_intent
                ):
                    explicit_project_creation = True
            # Stage 1 探测是只读事实发现，绝不放宽写工具 allowed_api_ids，
            # 也不把跨项目探测到的 API 混入当前项目边界；仅在试一试意图下补充当前目标项目的可写 API。
            if (
                try_send_intent
                and try_send_allowed_api_ids is not None
                and resource_project_id is not None
            ):
                try_send_allowed_api_ids |= discovery_outcome.snapshot.writable_apis_for(
                    resource_project_id,
                )

        if (
            bundle.get("context_window_overflow") is not None
            and not has_nonempty_selection(safe_context)
            and request_needs_active_body(payload.message)
        ):
            ov = bundle["context_window_overflow"]
            raise context_window_exceeded_error(
                int(ov["estimated_tokens"]), int(ov["context_window"]),
            )

        messages = build_planner_messages(
            request=payload.message,
            context=safe_context,
            registry=registry,
            locale=payload.locale,
            resources=resources,
            withdrawal_candidates=(
                withdrawal.payload() if withdrawal is not None else None
            ),
            followup_targets=followup,
            followup_project=followup_project,
            session_created_apis=session_created_apis,
            session_apis_for_writes=batch_prior_apis,
            activity=project_activity.text or None,
            history=history,
            images=current_parts,
            permissions=perms,
            page_state=page_hints,
            domain=planner_domain,
            discovered_facts=discovered_facts,
            confirmed_outline=confirmed_outline_payload,
            context_window=cw,
            max_output_tokens=out_limit,
        )
        raise_if_prompt_exceeds_context_window(
            messages, context_window=cw, max_output_tokens=out_limit,
        )
        identity_now = datetime.now(timezone.utc)
        existing_project_codes = (
            await _existing_default_project_codes(session, identity_now)
            if create_project_intent else set()
        )

        def _parse_plan(candidate_raw: str):
            """Parse one planner completion with the same guard arguments."""
            return parse_and_review_plan(
                candidate_raw, registry=registry, locale=payload.locale,
                allowed_api_ids=allowed_api_ids,
                example_to_api=example_to_api,
                allowed_example_ids=allowed_example_ids,
                followup_targets=followup,
                try_send_allowed_api_ids=try_send_allowed_api_ids,
                context_client_ids={
                    item["client_id"]
                    for item in safe_context.get("items") or []
                } or None,
                create_project_intent=create_project_intent,
                explicit_project_creation=explicit_project_creation,
                has_project_context=(
                    target is not None
                    or (followup_project is not None
                        and followup_project.project_id is not None)
                ),
                now=identity_now,
                existing_project_codes=existing_project_codes,
            )

        def _set_planning_stage(
            stage: Literal["llm", "usage", "review", "permissions"],
        ) -> None:
            nonlocal planning_stage
            planning_stage = stage

        outcome = await compile_verify_and_repair(
            settings=settings,
            call_llm=_call_llm,
            record_usage_fn=_record_planner_usage,
            messages=messages,
            parse_fn=_parse_plan,
            permission_fn=lambda p: plan_permission_violations(p, registry, perms),
            user_request=payload.message,
            locale=payload.locale,
            confirmed_outline=confirmed_outline_payload,
            discovered_facts=discovered_facts,
            history=history,
            max_repairs=MAX_COMPILE_REPAIRS if orchestrate else 1,
            enable_critic=bool(
                orchestrate
                and discovery_outcome is not None
                and discovery_outcome.used_discovery
            ),
            strict_parse_repair=not orchestrate,
            initial_raw=(
                discovery_outcome.direct_plan_raw
                if discovery_outcome is not None else None
            ),
            on_progress=on_progress,
            on_stage=_set_planning_stage,
        )
        plan = outcome.plan
        review = outcome.review
        missing = sorted(
            outcome.missing_permissions,
            key=lambda action: list(PERMISSION_ACTIONS).index(action),
        )
        verifier_issues = outcome.verifier_issues
    except asyncio.CancelledError:
        # 客户端断连取消 SSE 流时（BaseException），用独立短会话清理已预落库的
        # user_message 与已绑定图片，防止遗留孤儿记录。
        if not turn_persisted:
            user_msg_id = user_message.id

            async def _cleanup_cancelled_turn() -> None:
                try:
                    async with SessionLocal() as cleanup_session:
                        msg_row = await cleanup_session.get(AIMessage, user_msg_id)
                        if msg_row is not None:
                            await _discard_planning_turn(
                                cleanup_session,
                                user_message=msg_row,
                                image_ids=request_image_ids,
                                user_id=current_user.id,
                            )
                            await cleanup_session.commit()
                except Exception:
                    logging.getLogger(__name__).debug(
                        "cancelled planning turn cleanup failed", exc_info=True,
                    )

            try:
                await asyncio.shield(_cleanup_cancelled_turn())
            except BaseException:
                pass
        raise
    except AppError:
        try:
            await _discard_planning_turn(
                session, user_message=user_message,
                image_ids=request_image_ids, user_id=current_user.id,
            )
            await session.commit()
        except Exception:
            await session.rollback()
        raise
    except Exception as exc:
        _obs.log_event(
            "plan_failed", level=ERROR,
            ai_config_id=settings.ai_config_id,
            stage=planning_stage,
            elapsed_ms=round((perf_counter() - planning_started) * 1000, 3),
            error_type=type(exc).__name__,
            error_code="workflow_planning_failed",
        )
        # The user turn was committed before planning; undo it on failure so
        # the dock can retry the same image ids and history has no orphan turn.
        # Best-effort: if the session itself is broken, roll back instead.
        try:
            await _discard_planning_turn(
                session, user_message=user_message,
                image_ids=request_image_ids, user_id=current_user.id,
            )
            await session.commit()
        except Exception:
            await session.rollback()
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "AI 任务规划失败，请调整描述后重试",
            key="errors.ai.workflowPlanningFailed",
        ) from exc
    # 权限裁剪到 0 步时，即使保留了无关的必填澄清，也按全违规处理：
    if not plan.steps and missing:
        # 权限裁剪到 0 步与全违规是同一分支：user message 必须留作历史，
        # 只解绑图片以防 Dock 重发撞「已绑定」。绝不删这条消息。
        await _unbind_planning_images(
            session, user_message=user_message,
            image_ids=request_image_ids, user_id=current_user.id,
        )
        notice = permission_denied_message(missing, locale=payload.locale)
        session.add(AIMessage(
            conversation_id=conversation.id,
            role="assistant",
            content=notice,
            context=safe_context,
            ai_config_id=settings.ai_config_id,
            meta={"permission_denied": missing,
                  "permission_notice": True},
        ))
        conversation.updated_at = datetime.now().astimezone()
        await session.commit()
        return V2PlanResponse(
            task=None, conversation_id=conversation.id,
            plan={}, issues=[], context_missing=[],
            generation=None, permission_denied=missing,
            permission_message=notice,
        )
    # 0 步旁路：简单问答不该在会话里留下任务和摘要消息。
    # 仅跳过持久化（task + 两条 AIMessage），会话选择/配置校验/usage 记录全保留。
    # 必须先于 blocking_errors 判定：review 对 is_empty 会给 empty_plan（error 级），
    # 但 0 步是规划器的合法路由结果（prompt 规则 9），不是失败；issue 照常返回。
    #
    # H3 第二种形态（外部审查 P1）：有步骤、但某个必答问题的依赖没有任何
    # 来源（全局会话只问 api_id、不问 project_id）。它同样无法回答，不能
    # 落库成 needs_clarification 死任务；把问题作为 boundary 交给用户，
    # 下一条消息重新规划。仅限没有 blocking error 的计划：越界引用等安全
    # 拦截必须保持 blocked 落库（用户/修复轮要看到具体错误），不能被追问
    # 顶掉；blocked 任务也不会停在等回答。
    from app.services.ai_assistant.v2.clarification_forms import (
        unanswerable_required_fields,
    )
    unanswerable = unanswerable_required_fields(
        [
            item.model_dump(mode="python", by_alias=True)
            for item in plan.clarifications
        ],
        step_inputs={step.step_id: step.input for step in plan.steps},
        task_project_id=target,
    )
    # 已判定为跟进、且没有托盘/页面锚或唯一历史候选时，模型硬填的顶层
    # api_id 不应落成任务卡。保留原守卫诊断，给出可操作的重试指引。
    followup_boundary = None
    if followup is not None and followup.api_id is None:
        rejected_api_steps = {
            issue.step_id for issue in review.blocking_errors
            if issue.code == "api_reference_outside_context" and issue.path == ("api_id",)
        }
        if any(
            step.step_id in rejected_api_steps and step.tool in FOLLOWUP_API_TOOLS
            and type(step.input.get("api_id")) is int
            for step in plan.steps
        ):
            followup_boundary = (
                "Select the project, attach the API to the context tray, then send your request again."
                if payload.locale.lower().startswith("en") else
                "请先选择目标项目，把要继续操作的接口加入上下文，再重新发送原请求。"
            )
    if followup_boundary or plan.is_empty or (unanswerable and not review.blocking_errors):
        # R2-2：用户消息已在规划前落库并绑定了图片。零外键下删消息不会
        # 自动解绑 AIImage；不解绑会让 dock 随后的 /stream 重发撞「已绑定」
        # 400，且图片继续占会话配额。按本消息 id + 用户归属显式置 NULL。
        await _discard_planning_turn(
            session, user_message=user_message,
            image_ids=request_image_ids, user_id=current_user.id,
        )
        conversation.updated_at = datetime.now(timezone.utc)
        await session.commit()
        # UX 断点：0 步路径上的追问必须真的到用户。前端对 boundary
        # 分支不调 /stream、直接渲染文案；只留在 plan JSON 里的澄清没有
        # 任何消费者。优先 project.selection（闸门专用），否则取第一条
        # 任务级问题：这类问题无法由 /clarifications 填步骤输入，不能
        # 再持久化成永远答不完的任务。
        project_question = next(
            (item.prompt for item in plan.clarifications
             if item.key == "project.selection"),
            None,
        )
        if followup_boundary:
            boundary = followup_boundary
        elif isinstance(project_question, str) and project_question.strip():
            boundary = project_question
        else:
            deadlocked = set(unanswerable)
            boundary = next(
                (
                    item.prompt for item in plan.clarifications
                    if item.field_path in deadlocked
                    and isinstance(item.prompt, str) and item.prompt.strip()
                ),
                None,
            ) or next(
                (
                    item.prompt for item in plan.clarifications
                    if isinstance(item.prompt, str) and item.prompt.strip()
                ),
                None,
            )
        if (
            boundary is None
            and orchestrate
            and not plan.context_missing
            and (
                intent.kind in ("write", "execute")
                or (
                    discovery_outcome is not None
                    and discovery_outcome.intent in ("write", "execute")
                )
            )
        ):
            # 多阶段编排下，写/执行意图若确实无法生成可执行步骤（如纯不支持能力），
            # 不得静默回落到 V1 纯文本闲聊；返回明确结构化边界文案并保留本轮历史。
            english = payload.locale.lower().startswith("en")
            boundary = (
                plan.summary.strip()
                or (
                    "No executable workflow steps could be compiled for this request. "
                    "Please check prerequisites or adjust your description and try again."
                    if english
                    else "当前请求暂无法直接生成可执行步骤，请先补充必要前置条件或调整描述后重试。"
                )
            )
            session.add(AIMessage(
                conversation_id=conversation.id,
                role="user",
                content=payload.message,
                context=safe_context,
            ))
            session.add(AIMessage(
                conversation_id=conversation.id,
                role="assistant",
                content=boundary,
                context=safe_context,
                ai_config_id=settings.ai_config_id,
                meta={"boundary": True},
            ))
            conversation.updated_at = datetime.now(timezone.utc)
            await session.commit()
        return V2PlanResponse(
            task=None, conversation_id=conversation.id,
            plan={} if followup_boundary else plan.model_dump(mode="json", by_alias=True),
            issues=[{
                "step_id": issue.step_id, "code": issue.code,
                "path": list(issue.path), "message": issue.full_message,
                "severity": issue.severity,
            } for issue in review.issues],
            context_missing=[
                item.model_dump() for item in plan.context_missing
            ],
            permission_denied=[],
            kind=gate_kind,
            intent_reason=gate_reason,
            boundary=boundary,
        )
    # 计划期由服务端统一决定 direct/prefill。改写必须发生在
    # create_v2_task 之前（用户随后批准的就是改写后的计划）；执行期不再
    # 二次改写，避免「批的是 prefill、跑的是 direct」。
    plan = normalize_apply_modes(plan, page_hints)
    # 服务端自动补全 api.try_send 缺省请求参数（method/path/headers/query/body）：
    # 即使规划器只输出 {"api_id": N}，审批卡也会立即可执行、下拉框正确回显请求方式，
    # 无需用户手填即可直接批准或一键「全部批准」。
    from app.services.ai_assistant.v2.try_send_prefill import (
        materialize_try_send_defaults,
    )
    materialized = await materialize_try_send_defaults(session, plan, current_user)
    if materialized is not plan:
        re_review = registry.review(
            materialized,
            allowed_api_ids=allowed_api_ids,
            example_to_api=example_to_api,
            allowed_example_ids=allowed_example_ids,
            followup_api_id=(
                followup.api_id if followup is not None else None
            ),
            try_send_allowed_api_ids=try_send_allowed_api_ids,
        )
        if not re_review.blocking_errors:
            plan = materialized
            review = re_review
    # replan / 计划编辑没有页面载荷可用：把路由 hints 存进任务上下文的内部
    # 键，后续入口才能用同一份判据重新规范化（_safe_assistant_context 会
    # 丢弃这个键，不会回流进提示词）。
    task_context = dict(safe_context)
    if page_hints:
        task_context[PAGE_STATE_CONTEXT_KEY] = page_hints
    effective_task_project_id = _effective_task_project_id(
        target, followup_project, plan, session_created_apis=session_created_apis,
    )
    task = await create_v2_task(
        session, user_id=current_user.id, conversation_id=conversation.id,
        project_id=effective_task_project_id, plan=plan, request_text=payload.message,
        context=task_context,
    )
    # V2 planning is part of the global assistant conversation: the user turn
    # was persisted before planning (see above); persist the summary here.
    permission_message = (
        permission_denied_message(missing, locale=payload.locale)
        if missing else None
    )
    session.add(AIMessage(
        conversation_id=conversation.id,
        role="assistant",
        content=(
            plan.summary + "\n" + permission_message
            if permission_message else plan.summary
        ),
        context=safe_context,
        ai_config_id=settings.ai_config_id,
        meta={"workflow_task_id": task.id, "workflow_status": task.status,
              "goal": task.goal, "permission_denied": missing,
              "permission_message": permission_message},
    ))
    conversation.updated_at = datetime.now(timezone.utc)
    await session.commit()
    combined_blocking = [*review.blocking_errors, *verifier_issues]
    combined_issues = [*review.issues, *verifier_issues]
    if combined_blocking:
        # Persist invalid proposals as blocked tasks so the original prompt, plan
        # and diagnostics remain editable instead of disappearing in an HTTP error.
        await _mark_task_blocked_by_review(
            session, task,
            SimpleNamespace(blocking_errors=combined_blocking, issues=combined_issues),
        )
    return V2PlanResponse(
        task=await _v2_task_response(session, task),
        conversation_id=conversation.id,
        plan=plan.model_dump(mode="json", by_alias=True),
        issues=[{
            "step_id": issue.step_id, "code": issue.code,
            "path": list(issue.path), "message": issue.full_message,
            "severity": issue.severity,
        } for issue in combined_issues],
        context_missing=[item.model_dump() for item in plan.context_missing],
        permission_denied=missing,
        permission_message=permission_message,
        kind=gate_kind,
        intent_reason=gate_reason,
    )


async def _resolve_task_llm_settings(
    session: AsyncSession,
    *,
    task: AIWorkflowTask,
    current_user: User,
    selected_config_id: int | None,
):
    """Resolve authorized AI settings for outline confirm/revise and checkpoint continuation."""
    preferred_id = selected_config_id
    if preferred_id is not None:
        if await user_may_use_config(session, preferred_id, current_user) is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "所选 AI 配置已不可用，请重新选择",
                key="errors.ai.selectedConfigUnavailable",
            )
    elif task.conversation_id is not None:
        conv = await session.get(AIConversation, task.conversation_id)
        if conv is not None and conv.user_id == current_user.id:
            preferred_id = conv.selected_config_id
    settings = await resolve_ai_settings(
        session, task.project_id,
        user=current_user,
        preferred_config_id=preferred_id,
    )
    if settings is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "请先配置可用的 AI 模型",
            key="errors.ai.noModelConfigured",
        )
    return settings


async def _filter_visible_discovered_facts(
    session: AsyncSession,
    current_user: User,
    raw_facts: Any,
) -> dict[str, Any] | None:
    """Re-verify RBAC visibility for cached discovered_facts before re-injecting into LLM (audit F1)."""
    if not isinstance(raw_facts, dict) or not raw_facts:
        return None
    cache: dict[int, bool] = {}

    async def _is_visible(pid: Any) -> bool:
        if isinstance(pid, str) and pid.isdigit():
            pid = int(pid)
        if type(pid) is not int or pid <= 0:
            return False
        if pid not in cache:
            cache[pid] = (await resolve_visible_project(session, current_user, pid)) is not None
        return cache[pid]

    out: dict[str, Any] = {}
    if isinstance(raw_facts.get("projects"), list):
        visible_projects = [
            item for item in raw_facts["projects"]
            if isinstance(item, dict) and await _is_visible(item.get("id"))
        ]
        if visible_projects:
            out["projects"] = visible_projects
    for key in (
        "apis_by_project",
        "datasources_by_project",
        "operations_by_project",
        "variables_by_project",
    ):
        mapping = raw_facts.get(key)
        if isinstance(mapping, dict):
            kept = {
                str(k): v for k, v in mapping.items()
                if await _is_visible(k)
            }
            if kept:
                out[key] = kept
    if isinstance(raw_facts.get("api_details"), dict):
        kept_details = {
            str(k): v for k, v in raw_facts["api_details"].items()
            if isinstance(v, dict) and await _is_visible(v.get("project_id"))
        }
        if kept_details:
            out["api_details"] = kept_details
    return out or None


async def _execute_outline_revise(
    task_id: int,
    payload: V2OutlineReviseRequest,
    session: AsyncSession,
    current_user: User,
    *,
    on_progress: Callable[[str, str, int | None], Awaitable[None]] | None = None,
) -> V2TaskRead:
    """Core Stage 2 outline revision pipeline shared by /outline/revise and /outline/revise/stream."""
    from app.services.ai_assist import _call_llm, get_last_model, get_last_usage
    from app.services.ai_assistant.v2.orchestrator import revise_plan_outline
    from app.services.ai_assistant.v2.state import require_action
    from app.services.ai_assistant.v2.workflow import update_outline_task
    from app.services.ai_usage import effective_max_tokens, record_usage

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND, "任务不存在", key="errors.ai.workflowTaskNotFound",
        ) from exc
    try:
        require_action(task, "outline_revise")
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, "当前任务不在方案确认状态", key="errors.ai.workflowOutlineFailed",
        ) from exc
    if payload.revision != (task.revision or 1):
        raise AppError(
            ErrorCode.CONFLICT,
            "任务计划已被其他操作修改，请刷新后重试",
            key="errors.ai.workflowRevisionConflict",
        )
    effective_pid = await resolve_visible_project(session, current_user, task.project_id)
    settings = await _resolve_task_llm_settings(
        session, task=task, current_user=current_user,
        selected_config_id=payload.selected_config_id,
    )
    cfg = await session.get(AIConfig, settings.ai_config_id) if settings.ai_config_id else None

    async def _rec() -> None:
        await record_usage(
            session, project_id=effective_pid, user_id=current_user.id,
            model=get_last_model() or settings.model,
            usage=get_last_usage(), cfg=cfg, purpose="planner",
            max_tokens=effective_max_tokens(settings, cfg),
        )

    plan_json = dict(task.plan_json or {})
    current_outline = dict(plan_json.get("outline") or {})
    discovered_facts = await _filter_visible_discovered_facts(
        session, current_user, plan_json.get("discovered_facts"),
    )
    try:
        revised = await revise_plan_outline(
            settings=settings,
            call_llm=_call_llm,
            record_usage_fn=_rec,
            request_text=task.request_text,
            current_outline=current_outline,
            feedback=payload.feedback,
            discovered_facts=discovered_facts,
            locale=payload.locale,
            on_progress=on_progress,
        )
        task = await update_outline_task(
            session,
            task_id=task.id,
            user_id=current_user.id,
            outline=revised.model_dump(mode="json"),
            expected_revision=payload.revision,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        if exc.code == "revision_conflict":
            raise AppError(
                ErrorCode.CONFLICT,
                "任务计划已被其他操作修改，请刷新后重试",
                key="errors.ai.workflowRevisionConflict",
            ) from exc
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "方案大纲调整失败，请稍后重试",
            key="errors.ai.workflowOutlineFailed",
        ) from exc
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "方案大纲调整失败，请稍后重试",
            key="errors.ai.workflowOutlineFailed",
        ) from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/outline/revise", response_model=V2TaskRead)
async def revise_v2_task_outline(
    task_id: int,
    payload: V2OutlineReviseRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Refine a pending Stage 2 execution outline using user feedback."""
    return await _execute_outline_revise(task_id, payload, session, current_user)


@router.post("/v2/tasks/{task_id}/outline/revise/stream")
async def stream_revise_v2_task_outline(
    task_id: int,
    payload: V2OutlineReviseRequest,
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
    """Refine a pending Stage 2 execution outline with SSE progress events and keepalive."""
    return _sse_workflow_stream(
        user_id=current_user.id,
        work_coro_factory=lambda stream_session, stream_user, on_progress: _execute_outline_revise(
            task_id, payload, stream_session, stream_user, on_progress=on_progress,
        ),
        fallback_message="方案大纲调整失败，请稍后重试",
        fallback_key="errors.ai.workflowOutlineFailed",
        log_label="v2/outline/revise/stream",
    )


async def _execute_outline_confirm(
    task_id: int,
    payload: V2OutlineConfirmRequest,
    session: AsyncSession,
    current_user: User,
    *,
    on_progress: Callable[[str, str, int | None], Awaitable[None]] | None = None,
) -> V2TaskRead:
    """Core Stage 2 outline confirm/compile pipeline shared by /outline/confirm and /outline/confirm/stream."""
    from types import SimpleNamespace
    from app.services.ai_assist import _call_llm, get_last_model, get_last_usage
    from app.services.ai_assistant.v2.discovery import (
        DiscoverySnapshot, seed_project_snapshot,
    )
    from app.services.ai_assistant.v2.orchestrator import (
        MAX_COMPILE_REPAIRS, _emit, compile_verify_and_repair,
    )
    from app.services.ai_assistant.context_budget import (
        context_window_exceeded_error,
        effective_context_window,
    )
    from app.services.ai_assistant.v2.planner import (
        _has_new_project_intent, _is_explicit_project_creation_command,
        _safe_assistant_context, build_planner_messages,
        has_nonempty_selection, has_try_send_intent, normalize_apply_modes,
        parse_and_review_plan, plan_permission_violations,
        raise_if_prompt_exceeds_context_window,
        request_needs_active_body,
    )
    from app.services.ai_assistant.v2.state import require_action
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.try_send_prefill import (
        materialize_try_send_defaults,
    )
    from app.services.ai_assistant.v2.withdrawal_candidates import (
        mentions_session_withdrawal,
    )
    from app.services.ai_assistant.v2.workflow import (
        materialize_outline_plan, task_page_state_hints,
    )
    from app.services.ai_usage import effective_max_tokens, record_usage

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND, "任务不存在", key="errors.ai.workflowTaskNotFound",
        ) from exc
    try:
        require_action(task, "outline_confirm")
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, "当前任务不在方案确认状态", key="errors.ai.workflowOutlineFailed",
        ) from exc
    if payload.revision != (task.revision or 1):
        raise AppError(
            ErrorCode.CONFLICT,
            "任务计划已被其他操作修改，请刷新后重试",
            key="errors.ai.workflowRevisionConflict",
        )
    # 重新走 resolve_visible_project 校验项目可见性，防止撤权后外泄他人项目资源或误计用量。
    effective_pid = await resolve_visible_project(session, current_user, task.project_id)
    settings = await _resolve_task_llm_settings(
        session, task=task, current_user=current_user,
        selected_config_id=payload.selected_config_id,
    )
    cfg = await session.get(AIConfig, settings.ai_config_id) if settings.ai_config_id else None
    cw = effective_context_window(settings)
    out_limit = effective_max_tokens(settings, cfg)

    async def _rec() -> None:
        await record_usage(
            session, project_id=effective_pid, user_id=current_user.id,
            model=get_last_model() or settings.model,
            usage=get_last_usage(), cfg=cfg, purpose="planner",
            max_tokens=effective_max_tokens(settings, cfg),
        )

    plan_json = dict(task.plan_json or {})
    outline = dict(plan_json.get("outline") or {})
    if payload.feedback and payload.feedback.strip():
        fb_hist = list(outline.get("user_feedback_history") or [])
        fb_hist.append(payload.feedback.strip()[:500])
        outline["user_feedback_history"] = fb_hist[-10:]
        outline["latest_user_adjustment"] = payload.feedback.strip()[:500]
    safe_context = _safe_assistant_context(task.context_json or {})
    page_hints = task_page_state_hints(task)
    perms = await load_permissions(session, current_user.id)
    registry = build_registry(session, current_user, locale=payload.locale)
    _bundle, allowed_api_ids, example_to_api, page_scope = await _v2_plan_guards(
        session, current_user, safe_context, page_hints,
        context_window=cw,
    )
    snapshot = DiscoverySnapshot()
    if effective_pid is not None:
        if on_progress is not None:
            await _emit(on_progress, "discovering", locale=payload.locale)
        raw_pa = page_hints.get("api_id") if isinstance(page_hints, dict) else None
        raw_pe = page_hints.get("example_id") if isinstance(page_hints, dict) else None
        await seed_project_snapshot(
            session, current_user, effective_pid, snapshot,
            page_api_id=raw_pa if type(raw_pa) is int and raw_pa > 0 else None,
            page_example_id=raw_pe if type(raw_pe) is int and raw_pe > 0 else None,
            context_window=cw,
            max_output_tokens=out_limit,
        )
        if not mentions_session_withdrawal(task.request_text):
            allowed_api_ids |= snapshot.writable_apis_for(effective_pid)
            example_to_api.update(snapshot.writable_examples_for(effective_pid))
    if (
        snapshot.context_window_overflow is not None
        and not has_nonempty_selection(safe_context)
        and request_needs_active_body(task.request_text)
    ):
        ov = snapshot.context_window_overflow
        raise context_window_exceeded_error(
            int(ov["estimated_tokens"]), int(ov["context_window"]),
        )
    resources = await _v2_project_resources(session, effective_pid)
    if page_scope:
        resources = {**(resources or {}), "page_scope": page_scope}
    cached_facts = await _filter_visible_discovered_facts(
        session, current_user, plan_json.get("discovered_facts"),
    )
    discovered_facts = {
        **(cached_facts or {}),
        **snapshot.to_prompt_payload(),
    } or None

    create_project_intent = bool(
        outline.get("explicit_project_creation")
        or _has_new_project_intent(task.request_text)
    )
    # 用户已显式确认包含新建项目的大纲 → 放行 project.create 闸门。
    explicit_project_creation = bool(
        outline.get("explicit_project_creation")
        or _is_explicit_project_creation_command(task.request_text)
    )
    try_send_intent = has_try_send_intent(task.request_text)
    try_send_allowed_api_ids = (
        (set(allowed_api_ids) | _delete_target_api_ids(resources))
        if try_send_intent else None
    )
    messages = build_planner_messages(
        request=task.request_text,
        context=safe_context,
        registry=registry,
        locale=payload.locale,
        resources=resources,
        permissions=perms,
        page_state=page_hints,
        domain=None,
        discovered_facts=discovered_facts,
        confirmed_outline=outline,
        context_window=cw,
        max_output_tokens=out_limit,
    )
    raise_if_prompt_exceeds_context_window(
        messages, context_window=cw, max_output_tokens=out_limit,
    )
    identity_now = datetime.now(timezone.utc)
    existing_project_codes = (
        await _existing_default_project_codes(session, identity_now)
        if create_project_intent else set()
    )

    def _parse_plan(candidate_raw: str):
        return parse_and_review_plan(
            candidate_raw, registry=registry, locale=payload.locale,
            allowed_api_ids=allowed_api_ids,
            example_to_api=example_to_api,
            try_send_allowed_api_ids=try_send_allowed_api_ids,
            context_client_ids={
                item["client_id"] for item in safe_context.get("items") or []
            } or None,
            create_project_intent=create_project_intent,
            explicit_project_creation=explicit_project_creation,
            has_project_context=effective_pid is not None,
            now=identity_now,
            existing_project_codes=existing_project_codes,
        )

    try:
        outcome = await compile_verify_and_repair(
            settings=settings,
            call_llm=_call_llm,
            record_usage_fn=_rec,
            messages=messages,
            parse_fn=_parse_plan,
            permission_fn=lambda p: plan_permission_violations(p, registry, perms),
            user_request=task.request_text,
            locale=payload.locale,
            confirmed_outline=outline,
            discovered_facts=discovered_facts,
            max_repairs=MAX_COMPILE_REPAIRS,
            enable_critic=True,
            on_progress=on_progress,
        )
        plan = outcome.plan
        review = outcome.review
        missing = sorted(
            outcome.missing_permissions,
            key=lambda action: list(PERMISSION_ACTIONS).index(action),
        )
        if plan.is_empty:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                (
                    permission_denied_message(missing, locale=payload.locale)
                    if missing
                    else "AI 未能编译出可执行步骤，请补充修改意见后重试"
                ),
                key="errors.ai.workflowOutlineFailed",
            )
        if missing:
            notice = permission_denied_message(missing, locale=payload.locale)
            base_summary = (plan.summary or "").strip()
            combined_summary = (
                f"{base_summary}\n\n{notice}" if base_summary else notice
            )[:2000]
            plan = plan.model_copy(update={"summary": combined_summary})
        plan = normalize_apply_modes(plan, page_hints)
        materialized = await materialize_try_send_defaults(session, plan, current_user)
        if materialized is not plan:
            re_review = registry.review(
                materialized,
                allowed_api_ids=allowed_api_ids,
                example_to_api=example_to_api,
                try_send_allowed_api_ids=try_send_allowed_api_ids,
            )
            if not re_review.blocking_errors:
                plan = materialized
                review = re_review
        task = await materialize_outline_plan(
            session,
            task_id=task.id,
            user_id=current_user.id,
            plan=plan,
            expected_revision=payload.revision,
            project_id=effective_pid,
        )
        combined_blocking = [*review.blocking_errors, *outcome.verifier_issues]
        if combined_blocking:
            await _mark_task_blocked_by_review(
                session, task,
                SimpleNamespace(
                    blocking_errors=combined_blocking,
                    issues=[*review.issues, *outcome.verifier_issues],
                ),
            )
    except AppError:
        raise
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        if exc.code == "revision_conflict":
            raise AppError(
                ErrorCode.CONFLICT,
                "任务计划已被其他操作修改，请刷新后重试",
                key="errors.ai.workflowRevisionConflict",
            ) from exc
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "方案编译失败，请稍后重试",
            key="errors.ai.workflowOutlineFailed",
        ) from exc
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "outline confirm compilation failed for task=%s", task.id, exc_info=True,
        )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "方案编译失败，请调整描述后重试",
            key="errors.ai.workflowOutlineFailed",
        ) from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/outline/confirm", response_model=V2TaskRead)
async def confirm_v2_task_outline(
    task_id: int,
    payload: V2OutlineConfirmRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Confirm a Stage 2 outline, compile executable steps with Critic + repair, and advance task."""
    return await _execute_outline_confirm(task_id, payload, session, current_user)


@router.post("/v2/tasks/{task_id}/outline/confirm/stream")
async def stream_confirm_v2_task_outline(
    task_id: int,
    payload: V2OutlineConfirmRequest,
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
    """Confirm a Stage 2 outline and compile steps with SSE progress events and keepalive."""
    return _sse_workflow_stream(
        user_id=current_user.id,
        work_coro_factory=lambda stream_session, stream_user, on_progress: _execute_outline_confirm(
            task_id, payload, stream_session, stream_user, on_progress=on_progress,
        ),
        fallback_message="方案编译失败，请调整描述后重试",
        fallback_key="errors.ai.workflowOutlineFailed",
        log_label="v2/outline/confirm/stream",
    )


async def _prepare_checkpoint_continuation(
    session: AsyncSession,
    *,
    task: AIWorkflowTask,
    steps: list[Any],
    target_step: Any,
    current_user: User,
    resume_goal: str,
    user_note: str | None,
    skipped: bool,
    selected_config_id: int | None,
    locale: str,
) -> tuple[Any | None, list[Any], list[Any], int | None]:
    """Compile continuation plan BEFORE committing checkpoint resolution (audit F1/F6/F7/F11).

    Returns ``(merged_plan_or_none, blocking_issues, all_issues, verified_project_id)``.
    Raises on LLM / compilation failure so the caller leaves the checkpoint in
    ``waiting_manual`` / ``awaiting_checkpoint`` for safe user retry.
    """
    from app.services.ai_assist import _call_llm, get_last_model, get_last_usage
    from app.services.ai_assistant.v2.discovery import (
        DiscoverySnapshot, seed_project_snapshot,
    )
    from app.services.ai_assistant.v2.orchestrator import (
        MAX_COMPILE_REPAIRS,
        compile_verify_and_repair,
        merge_continuation_plan_with_renames,
        remap_validation_issues,
    )
    from app.services.ai_assistant.context_budget import (
        context_window_exceeded_error,
        effective_context_window,
    )
    from app.services.ai_assistant.v2.planner import (
        _safe_assistant_context, build_planner_messages,
        has_nonempty_selection,
        normalize_apply_modes, parse_and_review_plan,
        plan_permission_violations, raise_if_prompt_exceeds_context_window,
        request_needs_active_body,
    )
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.try_send_prefill import (
        materialize_try_send_defaults,
    )
    from app.services.ai_assistant.v2.workflow import task_page_state_hints
    from app.services.ai_usage import effective_max_tokens, record_usage

    # 若原计划里本身已经有尚未执行的后续非检查点步骤，直接继续原计划，不重复续编。
    has_remaining_auto = any(
        s.step_key != target_step.step_key
        and s.tool_name != "workflow.manual_checkpoint"
        and s.status in {"pending", "awaiting_approval"}
        for s in steps
    )
    if has_remaining_auto or not resume_goal.strip():
        return None, [], [], await resolve_visible_project(
            session, current_user, task.project_id,
        )

    raw_effective_pid = task.project_id
    completed_outputs: list[dict[str, Any]] = []
    completed_keys: set[str] = set()
    completed_body_texts: dict[str, str | None] = {}
    created_api_ids: set[int] = set()
    for s in steps:
        is_target = s.step_key == target_step.step_key
        if is_target or s.status in {"completed", "skipped"}:
            completed_keys.add(s.step_key)
            completed_body_texts[s.step_key] = getattr(s, "body_text", None)
            out = dict(s.output_json) if isinstance(s.output_json, dict) else {}
            if is_target:
                out["resolution"] = "skipped" if skipped else "completed"
                if user_note and user_note.strip():
                    out["user_note"] = user_note.strip()[:500]
            if not is_target:
                if raw_effective_pid is None and type(out.get("project_id")) is int:
                    raw_effective_pid = out["project_id"]
                if s.tool_name == "project.create" and type(out.get("id")) is int:
                    raw_effective_pid = raw_effective_pid or out["id"]
                if s.tool_name == "api.create" and type(out.get("id")) is int:
                    created_api_ids.add(out["id"])
            completed_outputs.append({
                "step_id": s.step_key,
                "tool": s.tool_name,
                "status": ("skipped" if skipped else "completed") if is_target else s.status,
                "output": out,
            })

    # 所有项目资源读取、数据源快照、用量记账一律走 resolve_visible_project 校验。
    effective_pid = await resolve_visible_project(
        session, current_user, raw_effective_pid,
    )
    settings = await _resolve_task_llm_settings(
        session, task=task, current_user=current_user,
        selected_config_id=selected_config_id,
    )
    cfg = await session.get(AIConfig, settings.ai_config_id) if settings.ai_config_id else None
    cw = effective_context_window(settings)
    out_limit = effective_max_tokens(settings, cfg)

    async def _rec() -> None:
        await record_usage(
            session, project_id=effective_pid, user_id=current_user.id,
            model=get_last_model() or settings.model,
            usage=get_last_usage(), cfg=cfg, purpose="planner",
            max_tokens=effective_max_tokens(settings, cfg),
        )

    snapshot = DiscoverySnapshot()
    page_hints = task_page_state_hints(task)
    if effective_pid is not None:
        raw_pa = page_hints.get("api_id") if isinstance(page_hints, dict) else None
        raw_pe = page_hints.get("example_id") if isinstance(page_hints, dict) else None
        await seed_project_snapshot(
            session, current_user, effective_pid, snapshot,
            page_api_id=raw_pa if type(raw_pa) is int and raw_pa > 0 else None,
            page_example_id=raw_pe if type(raw_pe) is int and raw_pe > 0 else None,
            context_window=cw,
            max_output_tokens=out_limit,
        )
    resources = await _v2_project_resources(session, effective_pid)
    safe_context = _safe_assistant_context({
        **(task.context_json or {}),
        "project_id": effective_pid,
    })
    perms = await load_permissions(session, current_user.id)
    registry = build_registry(session, current_user, locale=locale)
    _bundle, allowed_api_ids, example_to_api, _ps = await _v2_plan_guards(
        session, current_user, safe_context, page_hints,
        context_window=cw,
    )
    allowed_api_ids |= created_api_ids
    if effective_pid is not None:
        allowed_api_ids |= snapshot.writable_apis_for(effective_pid)
        example_to_api.update(snapshot.writable_examples_for(effective_pid))
    if (
        snapshot.context_window_overflow is not None
        and not has_nonempty_selection(safe_context)
        and (
            request_needs_active_body(task.request_text)
            or request_needs_active_body(resume_goal)
        )
    ):
        ov = snapshot.context_window_overflow
        raise context_window_exceeded_error(
            int(ov["estimated_tokens"]), int(ov["context_window"]),
        )

    discovered_facts = {
        **snapshot.to_prompt_payload(),
        "completed_steps": completed_outputs,
    }
    if skipped:
        continuation_request = (
            f"用户跳过了上一项人工检查点。请只编排不依赖被跳过前置条件的剩余可执行步骤"
            f"（例如响应模板，保留变量占位符即可；不要创建需要数据源的操作），目标：{resume_goal}"
        )
    else:
        note_part = f"；用户备注：{user_note.strip()}" if user_note and user_note.strip() else ""
        continuation_request = (
            f"用户已完成人工检查点{note_part}。请基于已完成的步骤输出与最新探测到的"
            f"项目数据源/接口资源，只编排尚未执行的后续步骤（不要重复已完成的建项目/建接口步骤），"
            f"完成剩余目标：{resume_goal}"
        )

    messages = build_planner_messages(
        request=continuation_request[:4000],
        context=safe_context,
        registry=registry,
        locale=locale,
        resources=resources,
        permissions=perms,
        page_state=page_hints,
        domain=None,
        discovered_facts=discovered_facts,
        context_window=cw,
        max_output_tokens=out_limit,
    )
    raise_if_prompt_exceeds_context_window(
        messages, context_window=cw, max_output_tokens=out_limit,
    )

    def _parse_plan(candidate_raw: str):
        return parse_and_review_plan(
            candidate_raw, registry=registry, locale=locale,
            allowed_api_ids=allowed_api_ids,
            example_to_api=example_to_api,
            create_project_intent=False,
            explicit_project_creation=False,
            has_project_context=effective_pid is not None,
        )

    outcome = await compile_verify_and_repair(
        settings=settings,
        call_llm=_call_llm,
        record_usage_fn=_rec,
        messages=messages,
        parse_fn=_parse_plan,
        permission_fn=lambda p: plan_permission_violations(p, registry, perms),
        user_request=continuation_request,
        locale=locale,
        discovered_facts=discovered_facts,
        max_repairs=MAX_COMPILE_REPAIRS,
        enable_critic=True,
    )
    if outcome.plan.is_empty:
        return None, [], [], effective_pid

    merged_plan, rename_map = merge_continuation_plan_with_renames(
        existing_plan_json=dict(task.plan_json or {}),
        completed_step_keys=completed_keys,
        followup_plan=outcome.plan,
        completed_body_texts=completed_body_texts,
    )
    merged_plan = normalize_apply_modes(
        merged_plan, page_hints, skip_step_ids=completed_keys,
    )
    materialized = await materialize_try_send_defaults(
        session, merged_plan, current_user, skip_step_ids=completed_keys,
    )
    if materialized is not merged_plan:
        merged_plan = materialized

    remapped_blocking = remap_validation_issues(
        [*outcome.review.blocking_errors, *outcome.verifier_issues], rename_map,
    )
    remapped_issues = remap_validation_issues(
        [*outcome.review.issues, *outcome.verifier_issues], rename_map,
    )
    return merged_plan, remapped_blocking, remapped_issues, effective_pid


@router.post(
    "/v2/tasks/{task_id}/checkpoints/{step_key}/continue",
    response_model=V2TaskRead,
)
async def continue_v2_manual_checkpoint(
    task_id: int,
    step_key: str,
    payload: V2CheckpointContinueRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Resume a task after the user completes a manual checkpoint (with atomic dynamic continuation)."""
    from types import SimpleNamespace
    from app.models.data_source import DataSource
    from app.services.ai_assistant.v2.state import require_action
    from app.services.ai_assistant.v2.workflow import resolve_manual_checkpoint

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND, "任务不存在", key="errors.ai.workflowTaskNotFound",
        ) from exc
    try:
        require_action(task, "checkpoint_continue")
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前任务不在人工检查点等待状态",
            key="errors.ai.workflowCheckpointNotReady",
        ) from exc
    if payload.revision != (task.revision or 1):
        raise AppError(
            ErrorCode.CONFLICT,
            "任务计划已被其他操作修改，请刷新后重试",
            key="errors.ai.workflowRevisionConflict",
        )
    steps = await v2_task_steps(session, task_id=task.id)
    target_step = next((s for s in steps if s.step_key == step_key), None)
    if (
        target_step is None
        or target_step.tool_name != "workflow.manual_checkpoint"
        or target_step.status != "waiting_manual"
    ):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该人工检查点当前无法继续",
            key="errors.ai.workflowCheckpointNotReady",
        )
    snapshot = target_step.output_json if isinstance(target_step.output_json, dict) else {}
    raw_pid = snapshot.get("project_id") or task.project_id
    # 必须先过 resolve_visible_project，禁止对不可见项目查 DataSource 构成跨租户存在性预言机。
    visible_pid = await resolve_visible_project(session, current_user, raw_pid)
    needs_ds_check = snapshot.get("action_kind") == "configure_datasource"
    if needs_ds_check:
        ds_exists = None
        if visible_pid is not None:
            ds_exists = (await session.execute(
                _sa_select(DataSource.id)
                .where(DataSource.project_id == visible_pid, DataSource.is_enabled.is_(True))
                .limit(1)
            )).scalar_one_or_none()
        if ds_exists is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "当前项目下尚未检测到可用的数据源，请先到数据银行配置并启用数据源后再继续，或点击「跳过此步继续」",
                key="errors.ai.workflowCheckpointDatasourceMissing",
            )

    resume_goal = str(snapshot.get("resume_goal") or "").strip()
    merged_plan = None
    remapped_blocking: list[Any] = []
    remapped_issues: list[Any] = []
    effective_pid = visible_pid
    if resume_goal:
        # 在提交检查点为 completed 之前先编译续编计划；失败直接报错，
        # 检查点保持 waiting_manual，用户可原样重试，绝不吞错卡死。
        try:
            merged_plan, remapped_blocking, remapped_issues, effective_pid = (
                await _prepare_checkpoint_continuation(
                    session,
                    task=task,
                    steps=steps,
                    target_step=target_step,
                    current_user=current_user,
                    resume_goal=resume_goal,
                    user_note=payload.note,
                    skipped=False,
                    selected_config_id=payload.selected_config_id,
                    locale=payload.locale,
                )
            )
        except AppError:
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "checkpoint continuation compile failed for task=%s", task.id, exc_info=True,
            )
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "检查点后续步骤编排失败，请重试",
                key="errors.ai.workflowCheckpointContinueFailed",
            ) from exc

    try:
        task, _resolved_step = await resolve_manual_checkpoint(
            session,
            task_id=task.id,
            user_id=current_user.id,
            step_key=step_key,
            resolution="completed",
            note=payload.note,
            expected_revision=payload.revision,
            continuation_plan=merged_plan,
            continuation_reason="checkpoint_continued",
            effective_project_id=effective_pid,
            verify_datasource_project_id=visible_pid if needs_ds_check else None,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        if exc.code == "revision_conflict":
            raise AppError(
                ErrorCode.CONFLICT,
                "任务计划已被其他操作修改，请刷新后重试",
                key="errors.ai.workflowRevisionConflict",
            ) from exc
        if exc.code == "checkpoint_datasource_missing":
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "当前项目下尚未检测到可用的数据源，请先到数据银行配置并启用数据源后再继续，或点击「跳过此步继续」",
                key="errors.ai.workflowCheckpointDatasourceMissing",
            ) from exc
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该人工检查点当前无法继续",
            key="errors.ai.workflowCheckpointNotReady",
        ) from exc

    if merged_plan is not None and remapped_blocking:
        await _mark_task_blocked_by_review(
            session, task,
            SimpleNamespace(
                blocking_errors=remapped_blocking,
                issues=remapped_issues,
            ),
        )
    return await _v2_task_response(session, task)


@router.post(
    "/v2/tasks/{task_id}/checkpoints/{step_key}/skip",
    response_model=V2TaskRead,
)
async def skip_v2_manual_checkpoint(
    task_id: int,
    step_key: str,
    payload: V2CheckpointSkipRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Skip a skippable manual checkpoint and atomically proceed with non-dependent follow-up steps."""
    from types import SimpleNamespace
    from app.services.ai_assistant.v2.state import require_action
    from app.services.ai_assistant.v2.workflow import resolve_manual_checkpoint

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND, "任务不存在", key="errors.ai.workflowTaskNotFound",
        ) from exc
    try:
        require_action(task, "checkpoint_skip")
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前任务不在人工检查点等待状态",
            key="errors.ai.workflowCheckpointNotReady",
        ) from exc
    if payload.revision != (task.revision or 1):
        raise AppError(
            ErrorCode.CONFLICT,
            "任务计划已被其他操作修改，请刷新后重试",
            key="errors.ai.workflowRevisionConflict",
        )
    steps = await v2_task_steps(session, task_id=task.id)
    target_step = next((s for s in steps if s.step_key == step_key), None)
    if (
        target_step is None
        or target_step.tool_name != "workflow.manual_checkpoint"
        or target_step.status != "waiting_manual"
    ):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该人工检查点当前无法跳过",
            key="errors.ai.workflowCheckpointNotReady",
        )
    snapshot = target_step.output_json if isinstance(target_step.output_json, dict) else {}
    if snapshot.get("skippable") is False:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该人工检查点为必需步骤，无法跳过",
            key="errors.ai.workflowCheckpointNotSkippable",
        )

    resume_goal = str(snapshot.get("resume_goal") or "").strip()
    merged_plan = None
    remapped_blocking: list[Any] = []
    remapped_issues: list[Any] = []
    effective_pid = await resolve_visible_project(session, current_user, task.project_id)
    if resume_goal:
        try:
            merged_plan, remapped_blocking, remapped_issues, effective_pid = (
                await _prepare_checkpoint_continuation(
                    session,
                    task=task,
                    steps=steps,
                    target_step=target_step,
                    current_user=current_user,
                    resume_goal=resume_goal,
                    user_note=None,
                    skipped=True,
                    selected_config_id=payload.selected_config_id,
                    locale=payload.locale,
                )
            )
        except AppError:
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "checkpoint skip continuation compile failed for task=%s", task.id, exc_info=True,
            )
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "检查点后续步骤编排失败，请重试",
                key="errors.ai.workflowCheckpointContinueFailed",
            ) from exc

    try:
        task, _resolved_step = await resolve_manual_checkpoint(
            session,
            task_id=task.id,
            user_id=current_user.id,
            step_key=step_key,
            resolution="skipped",
            expected_revision=payload.revision,
            continuation_plan=merged_plan,
            continuation_reason="checkpoint_skipped_continuation",
            effective_project_id=effective_pid,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        if exc.code == "revision_conflict":
            raise AppError(
                ErrorCode.CONFLICT,
                "任务计划已被其他操作修改，请刷新后重试",
                key="errors.ai.workflowRevisionConflict",
            ) from exc
        if exc.code == "checkpoint_not_skippable":
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该人工检查点为必需步骤，无法跳过",
                key="errors.ai.workflowCheckpointNotSkippable",
            ) from exc
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该人工检查点当前无法跳过",
            key="errors.ai.workflowCheckpointNotReady",
        ) from exc

    if merged_plan is not None and remapped_blocking:
        await _mark_task_blocked_by_review(
            session, task,
            SimpleNamespace(
                blocking_errors=remapped_blocking,
                issues=remapped_issues,
            ),
        )
    return await _v2_task_response(session, task)


#: 授权阶段必须直接取项目 X 锁的工具：
#: - project.update 改的就是 Project 行本身；
#: - api.create 的执行器为并发去重取 Project X；授权阶段先取 S 再升级会与
#: 同项目另一个正常 api.create 的 S→X 成环。
_PROJECT_X_AUTH_TOOLS = frozenset({"project.update", "api.create"})

#: project.delete 由执行器在采集影响前自己取 X 并刷新身份；授权阶段不能
#: 先取 S，否则两个删除方 S→X 成环。返回值仅供 authorize_step 分支使用。
_PROJECT_LOCK_EXECUTOR = "executor"
_PROJECT_LOCK_EXCLUSIVE = "exclusive"
_PROJECT_LOCK_SHARED = "shared"


def _authorization_lock_mode(tool_name: str) -> str:
    if tool_name == "project.delete":
        return _PROJECT_LOCK_EXECUTOR
    if tool_name in _PROJECT_X_AUTH_TOOLS:
        return _PROJECT_LOCK_EXCLUSIVE
    return _PROJECT_LOCK_SHARED


@router.post("/v2/tasks/{task_id}/run", response_model=V2TaskRead)
async def run_v2_task_step(
    task_id: int,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Run at most one ready step; callers poll task state between steps."""
    from app.deps import can_write_project, refresh_actor_current
    from app.models.api import Api
    from app.services.ai_assistant.authorize import check_grant
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import (
        WorkflowError, execute_next_step,
    )

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        # 不属于当前用户与不存在同样返回 404：不泄露任务存在性，也与
        # GET /v2/tasks/{id} 一致。放在 try 外会让全局兜底变成 500。
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc
    registry = build_registry(
        session,
        current_user,
        locale=request.headers.get("accept-language"),
    )
    # 服务端快照只读一次；None 不允许表示「跳过检查」，workflow 侧会按全关
    # 处理并记 warning，防止漏传调用点静默放行。
    permissions = await load_permissions(session, current_user.id)

    async def _target_project_id(validated_input) -> int | None:
        """从已解析的写工具输入里定位目标项目。

        写工具不一定带 project_id：directory.* 只有 directory_id，
        api_example.delete 只有 example_id，bank_operation.delete 只有 op_id。
        定位不到时返回 None（requires_project 的工具随后按无权限拒绝）。
        """
        value = getattr(validated_input, "project_id", None)
        if type(value) is int:
            return value
        api_id = getattr(validated_input, "api_id", None)
        if type(api_id) is int:
            api = await session.get(Api, api_id)
            if api is None:
                raise WorkflowError("api_not_found")
            return api.project_id
        directory_id = getattr(validated_input, "directory_id", None)
        if type(directory_id) is int:
            from app.models.directory import Directory

            row = await session.get(Directory, directory_id)
            return row.project_id if row is not None else None
        example_id = getattr(validated_input, "example_id", None)
        if type(example_id) is int:
            from app.models.example import ApiExample

            row = await session.get(ApiExample, example_id)
            if row is None:
                return None
            api = await session.get(Api, row.api_id)
            return api.project_id if api is not None else None
        op_id = getattr(validated_input, "op_id", None)
        if type(op_id) is int:
            row = await session.get(BankOperation, op_id)
            return row.project_id if row is not None else None
        return None

    async def authorize_step(task_row, step_row, validated_input):
        definition = registry.get(step_row.tool_name)
        if definition is None:
            raise WorkflowError("tool_unavailable")
        project_id = await _target_project_id(validated_input)
        project = None
        if definition.requires_project:
            project = await session.get(Project, project_id) if project_id else None
            if project is None:
                raise WorkflowError("project_write_forbidden")
            locked = False
            if definition.action != "read":
                # 项目域写工具与项目删除方的共同栅栏。
                # 项目行锁必须早于 executor 的任何子行写入，并持有到本步
                # 提交；project.delete 除外——confirm_and_delete_targets
                # 会在采集前直接取 X，先取 S 会让两个删除方 S→X 成环。
                # api.create 的执行器也要取项目 X 做并发去重，因此授权阶段
                # 必须首锁取 X：先 S 再升级会与同项目另一个 api.create 成环
                from app.services.project_locks import (
                    lock_project_exclusive, lock_project_shared,
                )

                mode = _authorization_lock_mode(definition.name)
                if mode == _PROJECT_LOCK_EXECUTOR:
                    pass
                elif mode == _PROJECT_LOCK_EXCLUSIVE:
                    # 直接取 X，避免 S→X 升级（api.create / project.update）。
                    if not await lock_project_exclusive(session, project.id):
                        raise WorkflowError("project_write_forbidden")
                    locked = True
                else:
                    if not await lock_project_shared(session, project.id):
                        raise WorkflowError("project_write_forbidden")
                    locked = True
            # 锁后当前读鉴权：等待锁期间被移除/降级的
            # 成员不能凭旧快照继续执行。全局管理员同样可能被降权，必须用
            # 锁后刷新的 User 判身份。project.delete 的执行器
            # 自己先取 X 并刷新身份后复核（confirm_and_delete_targets）。
            auth_user = current_user
            if locked:
                fresh = await refresh_actor_current(session, current_user)
                if fresh is None:
                    raise WorkflowError("project_write_forbidden")
                auth_user = fresh
            if not await can_write_project(
                session, project, auth_user, current=locked,
            ):
                raise WorkflowError("project_write_forbidden")
        if task_row.conversation_id is None:
            raise WorkflowError("conversation_missing")
        # grant_action 必须取自工具定义：这里曾硬编码 create，只有 create
        # 工具时看不出来；一旦注册 update/delete 工具，签发的是 update
        # 授权而执行层仍查 create —— 用户点完授权还是执行不了。
        # per_action（删除）不走会话级授权：逐步 approval digest 就是它的确认，
        # D8 也规定删除授权永不落库。
        if (
            definition.grant_mode != "per_action"
            and definition.capability
            and not await check_grant(
                session, user_id=current_user.id,
                conversation_id=task_row.conversation_id,
                project_id=project_id,
                capability=definition.capability,
                action=definition.grant_action or "create",
            )
        ):
            raise WorkflowError("capability_grant_required")

    try:
        task = await execute_next_step(
            session, task_id=task_id, user_id=current_user.id,
            worker_id=f"request-user-{current_user.id}-{uuid.uuid4().hex[:12]}",
            registry=registry, authorize=authorize_step,
            permissions=permissions,
        )
    except WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "任务当前无法执行",
            key="errors.ai.workflowTaskNotExecutable",
        ) from exc
    return await _v2_task_response(session, task)


@router.post("/v2/tasks/{task_id}/steps/{step_key}/grant", response_model=V2TaskRead)
async def grant_v2_step_capability(
    task_id: int,
    step_key: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Grant the conversation-scoped capability for an explicitly selected step.

    动作（create/update）必须取自工具定义：授权与执行两端的 action 是同一
    个五元组的一部分，任何一端写死都会让「用户点完授权仍然执行不了」。
    """
    from app.deps import can_write_project, refresh_actor_current
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import resolve_step_grant_target

    try:
        task = await v2_owned_task(session, task_id=task_id, user_id=current_user.id)
    except V2WorkflowError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        ) from exc
    if task.conversation_id is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "任务会话不存在",
            key="errors.ai.workflowConversationNotFound",
        )
    steps = await v2_task_steps(session, task_id=task.id)
    step = next((s for s in steps if s.step_key == step_key), None)
    if step is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务步骤不存在",
            key="errors.ai.workflowStepNotFound",
        )
    registry = build_registry(session, current_user)
    definition = registry.get(step.tool_name)
    if definition is None or not definition.capability:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该步骤不需要能力授权",
            key="errors.ai.stepNeedsNoGrant",
        )
    if definition.grant_mode == "per_action":
        # 删除类动作每次都要单独确认（D8）：不存在可预授权的会话级授权，
        # 这里必须拒绝而不是落一条 action=create 的错授权。
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该步骤是逐步确认的操作，无需预先授权，请直接确认该步骤",
            key="errors.ai.stepNeedsNoGrant",
        )
    # 授权动作必须与工具定义同源（授权/执行两端是同一个五元组）；操作
    # 权限也按这个动作判定，不能从 payload 取，也不能一律按 create 判。
    grant_action = definition.grant_action or "create"
    ensure_action_allowed(
        await load_permissions(session, current_user.id), grant_action,
    )
    project_id = await resolve_step_grant_target(
        session, step=step, steps=steps,
    )
    if definition.requires_project and project_id is None:
        # 依赖步骤还没完成时，$ref 解析不出目标项目。此时落授权会写成
        # project_id=NULL；等依赖完成、执行时解析出真实项目，五元组对不上，
        # 步骤直接 failed（用户只能取消任务重来）。提前拒绝并说清前置条件。
        raise AppError(
            ErrorCode.CONFLICT,
            "依赖步骤尚未完成，无法确定目标项目；请先执行前置步骤再授权",
            key="errors.ai.grantProjectNotReady",
        )
    if project_id is not None:
        from app.services.project_locks import lock_project_shared

        project = await session.get(Project, project_id)
        if project is None:
            raise AppError(
                ErrorCode.FORBIDDEN,
                "无权授权该项目的 AI 操作",
                key="errors.ai.cannotGrantProjectAi",
            )
        # 授权行是项目域写入：先取 Project S，锁后刷新身份再当前读权限。
        # 等待期间被移除/降级/降权的用户不得签发授权记录。
        if not await lock_project_shared(session, project.id):
            raise AppError(
                ErrorCode.FORBIDDEN,
                "无权授权该项目的 AI 操作",
                key="errors.ai.cannotGrantProjectAi",
            )
        fresh = await refresh_actor_current(session, current_user)
        if fresh is None or not await can_write_project(
            session, project, fresh, current=True,
        ):
            raise AppError(
                ErrorCode.FORBIDDEN,
                "无权授权该项目的 AI 操作",
                key="errors.ai.cannotGrantProjectAi",
            )
    try:
        await authorize_grant(
            session, user_id=current_user.id,
            conversation_id=task.conversation_id, project_id=project_id,
            capability=definition.capability,
            action=grant_action,
        )
        await session.commit()
    except IntegrityError as exc:
        # scope_key 唯一索引的后备：并发 select-then-insert 的输家，或
        # 脏行占了同一个键。统一翻译成 409，避免泄漏表名/500。
        await session.rollback()
        raise AppError(
            ErrorCode.CONFLICT,
            "授权写入冲突，请刷新后重试",
            key="errors.grant.writeConflict",
        ) from exc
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
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前任务无法暂停",
            key="errors.ai.workflowCannotPause",
        ) from exc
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
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前任务无法恢复",
            key="errors.ai.workflowCannotResume",
        ) from exc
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
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "当前步骤无法重试",
            key="errors.ai.workflowCannotRetryStep",
        ) from exc
    return await _v2_task_response(session, task)


class V2EffectReconcileRequest(BaseModel):
    conclusion: Literal["succeeded", "not_executed"]
    evidence: str = Field(min_length=1, max_length=2000)


class V2ConfirmRetryRequest(BaseModel):
    # 客户端生成的一次性令牌：与 effect 代次一起作为确认幂等键（§7.5 第 1 步）。
    confirmation_token: str = Field(min_length=1, max_length=64)
    reason: Literal[
        "reconcile_not_executed", "scope_changed", "abandoned_retry",
    ] = "reconcile_not_executed"


def _raise_v2_effect_error(exc: V2WorkflowError) -> None:
    """effect 端点共用错误映射：404/403 保留语义，其余统一 400。"""
    _raise_if_task_missing(exc)
    if exc.code == PERMISSION_DENIED_ERROR_CODE:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "无权处理该任务的对账",
            key="errors.ai.noProjectAccess",
        ) from exc
    raise AppError(
        ErrorCode.BAD_REQUEST,
        "当前步骤无法对账，请刷新后重试",
        key="errors.ai.workflowCannotRetryStep",
    ) from exc


async def _load_v2_effect_for_url(
    session: AsyncSession, *, task_id: int, effect_id: int,
) -> AIWorkflowEffect:
    effect = await session.get(AIWorkflowEffect, effect_id)
    if effect is None or effect.task_id != task_id:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "effect 不存在",
            key="errors.ai.workflowStepNotFound",
        )
    return effect


@router.post(
    "/v2/tasks/{task_id}/effects/{effect_id}/reconcile",
    response_model=V2TaskRead,
)
async def reconcile_v2_effect(
    task_id: int,
    effect_id: int,
    payload: V2EffectReconcileRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """人工裁决结果未知的 effect。

        平台不代查外部系统事实：结论与证据都由处理人提供，证据必填并落；
        succeeded 与 not_executed 走两个不同的服务入口（后者不分配新代）。
    """
    from app.services.ai_assistant.v2.reconcile import (
        reconcile_not_executed as v2_reconcile_not_executed,
        reconcile_succeeded as v2_reconcile_succeeded,
    )

    effect = await _load_v2_effect_for_url(
        session, task_id=task_id, effect_id=effect_id,
    )
    try:
        if payload.conclusion == "succeeded":
            await v2_reconcile_succeeded(
                session, effect=effect, actor=current_user,
                evidence=payload.evidence,
            )
        else:
            await v2_reconcile_not_executed(
                session, effect=effect, actor=current_user,
                evidence=payload.evidence,
            )
    except V2WorkflowError as exc:
        _raise_v2_effect_error(exc)
    task = await session.get(
        AIWorkflowTask, task_id, populate_existing=True,
    )
    if task is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        )
    return await _v2_task_response(session, task)


@router.post(
    "/v2/tasks/{task_id}/effects/{effect_id}/confirm-retry",
    response_model=V2TaskRead,
)
async def confirm_retry_v2_effect(
    task_id: int,
    effect_id: int,
    payload: V2ConfirmRetryRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """确认未执行后的重发入口：只分配新代，不插 effect 行。

    真正的七步语义在 ``workflow.confirm_retry``（唯一 generation 分配入口）；
    本端点只补授权（项目写角色）与错误映射。
    """
    from app.services.ai_assistant.v2.reconcile import (
        confirm_retry as v2_confirm_retry,
    )

    try:
        await v2_confirm_retry(
            session, task_id=task_id, effect_id=effect_id, actor=current_user,
            confirmation_token=payload.confirmation_token,
            reason=payload.reason,
        )
    except V2WorkflowError as exc:
        _raise_v2_effect_error(exc)
    task = await session.get(
        AIWorkflowTask, task_id, populate_existing=True,
    )
    if task is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "任务不存在",
            key="errors.ai.workflowTaskNotFound",
        )
    return await _v2_task_response(session, task)


class V2PlanEditRequest(BaseModel):
    plan: dict[str, Any]
    # If-Match：必须回传打开编辑器时的 revision。整份 PUT 会删除并重建全部
    # 步骤，陈旧快照静默覆盖会丢掉另一标签页/AI 刚做的修改；缺省由 pydantic
    # 422，冲突在 replace_plan 锁内拒绝且零写入。
    revision: int = Field(ge=1)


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
        await _reject_denied_plan(
            session, plan=payload.plan, user_id=current_user.id,
        )
        registry = build_registry(session, current_user)
        review = registry.review(plan)
        if review.blocking_errors:
            raise V2WorkflowError("invalid_plan")
        task = await replace_plan(
            session, task_id=task_id, user_id=current_user.id, plan=plan,
            expected_revision=payload.revision,
        )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        if getattr(exc, "code", None) == "revision_conflict":
            raise AppError(
                ErrorCode.CONFLICT,
                "任务计划已被其他操作修改，请刷新后重试",
                key="errors.ai.workflowRevisionConflict",
            ) from exc
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "任务计划无法保存，请检查步骤和输入",
            key="errors.ai.workflowPlanUnsavable",
        ) from exc
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "任务计划格式无效",
            key="errors.ai.workflowPlanInvalid",
        ) from exc
    return await _v2_task_response(session, task)


class V2ClarificationAnswers(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)
    # 提案回答的 If-Match：初始澄清可不传（兼容旧客户端）；重排提案必须
    # 回传任务当前的 revision，防止旧答案覆盖新提案。
    revision: int | None = Field(default=None, ge=1)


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
    from app.services.ai_assistant.v2.body_text import restore_plan_bodies
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.replan import (
        answer_replan_clarifications, proposal_plan_payload,
    )
    from app.services.ai_assistant.v2.tools import build_registry
    from app.services.ai_assistant.v2.workflow import replace_plan

    try:
        # Lock the task while reading its current plan so a concurrent edit or
        # answer cannot be overwritten by this clarification submission.
        task = await v2_owned_task(
            session, task_id=task_id, user_id=current_user.id, lock=True,
            populate_existing=True,
        )
        # 与任务 DTO 共用同一判据：提案只在 status/revision/问题都匹配时
        # 才是回答来源；否则回落到 live plan（初始澄清路径）。
        source_plan_json, proposal_source = _clarification_source_plan(task)
        if task.status != "needs_clarification" or not source_plan_json.get(
            "clarifications"
        ):
            raise ValueError("task does not need clarification")
        steps_rows = await v2_task_steps(session, task_id=task_id)
        if proposal_source:
            proposal_payload = proposal_plan_payload(task)
            if proposal_payload is None:
                raise ValueError("replan proposal is missing")
            # 提案回答必须有 If-Match；没有 revision 的旧客户端不能改动新提案。
            if payload.revision is None:
                raise ValueError("proposal answer requires revision")
            if payload.revision != (task.revision or 1):
                raise V2WorkflowError("revision_conflict")
            plan = TaskPlan.model_validate(proposal_payload)
            source_plan_json = proposal_payload
        else:
            if (
                payload.revision is not None
                and payload.revision != (task.revision or 1)
            ):
                raise V2WorkflowError("revision_conflict")
            source_plan_json = restore_plan_bodies(source_plan_json, steps_rows)
            plan = TaskPlan.model_validate(source_plan_json)
        if not plan.needs_input:
            raise ValueError("task does not need clarification")
        await _reject_denied_plan(
            session, plan=source_plan_json, user_id=current_user.id,
        )
        if not payload.answers:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "请至少填写一项补充信息",
                key="errors.ai.clarificationEmptyAnswer",
            )
        questions = {item.key: item for item in plan.clarifications}
        unknown = set(payload.answers) - set(questions)
        if unknown:
            raise ValueError("unknown clarification key")

        step_inputs = {
            step.step_id: step.input
            for step in plan.steps
        }
        # 依赖顺序的唯一判据在 clarification_forms：项目必须先于接口/模板，
        # 未满足时明确拒绝，不能靠前端禁用绕过。
        from app.services.ai_assistant.v2.clarification_forms import (
            answerable_fields, dependency_blockers, dependency_labels,
            unanswerable_required_fields,
        )
        answered_fields = {
            (question.step_id, question.field_path.split(".")[1])
            for key in payload.answers
            if (question := questions.get(key)) is not None
            and question.step_id and question.field_path
            and len(question.field_path.split(".")) > 1
        }
        # 已完成步骤的输出用于解析 project_id 的 $ref；与响应侧同一判据。
        completed_outputs = {
            step.step_key: (step.output_json or {})
            for step in await v2_task_steps(session, task_id=task_id)
            if step.status == "completed"
        }
        question_payloads = [
            question.model_dump(mode="python", by_alias=True)
            for question in plan.clarifications
        ]
        available = answerable_fields(question_payloads)
        # 依赖没有任何来源的必答项（例如全局会话只问 api_id、没问 project_id）
        # 永远无法按「先项目后接口」顺序满足；允许直接填数字 id，归属仍由
        # registry.review 与执行器校验，别把用户锁死在 400。
        unanswerable = set(unanswerable_required_fields(
            question_payloads,
            step_inputs=step_inputs,
            task_project_id=task.project_id,
            completed_outputs=completed_outputs,
        ))
        for key in payload.answers:
            question = questions[key]
            if not question.step_id or not question.field_path:
                continue
            if question.field_path in unanswerable:
                continue
            field = question.field_path.split(".")[1]
            blocked = dependency_blockers(
                field,
                step_id=question.step_id,
                step_inputs=step_inputs,
                task_project_id=task.project_id,
                answered_fields=answered_fields,
                completed_outputs=completed_outputs,
                available_fields=available,
            )
            if blocked:
                labels = dependency_labels(blocked[0], field)
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"请先填写{labels.blocked_cn}，再填写{labels.field_cn}",
                    key="errors.ai.clarificationDependencyMissing",
                    params={
                        "p1": str(labels.blocked_cn), "p2": str(labels.field_cn),
                        "p1_en": str(labels.blocked_en),
                        "p2_en": str(labels.field_en),
                    },
                )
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
        await _reject_denied_plan(
            session, plan=source_plan_json, user_id=current_user.id,
        )
        registry = build_registry(session, current_user)
        review = registry.review(updated)
        if review.blocking_errors:
            issue = review.blocking_errors[0]
            reason = issue.detail or issue.message or "参数结构不合法"
            # Pydantic 的英文契约消息对用户没有意义；这是本接口最常见的
            # 失败原因（旧版文本框提交文本），翻成动作提示。
            if "Input should be a valid integer" in reason:
                reason = "需要整数"
            location = ".".join(str(part) for part in issue.path) or issue.step_id
            detail = f"{location}: {reason}"
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"补充信息无效，请检查必填项和输入格式：{detail}",
                key="errors.ai.invalidSupplementInput",
                params={"p1": str(detail)},
            )
        if proposal_source:
            task = await answer_replan_clarifications(
                session, task_id=task_id, user_id=current_user.id,
                plan=updated, expected_revision=payload.revision,
            )
        else:
            task = await replace_plan(
                session, task_id=task_id, user_id=current_user.id, plan=updated,
                expected_revision=payload.revision,
            )
    except V2WorkflowError as exc:
        _raise_if_task_missing(exc)
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "任务当前无法补充信息",
            key="errors.ai.workflowCannotSupplement",
        ) from exc
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "补充信息无效，请检查必填项和输入格式",
            key="errors.ai.invalidSupplementInputGeneric",
        ) from exc
    return await _v2_task_response(session, task)

