"""用户路由 - 当前用户信息、改密、创建用户、列表 / 管理员重置 / 删除。"""

import asyncio
import binascii
from datetime import timedelta
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.deps import get_current_user, require_admin
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.i18n import parse_stored_locale
from app.models.ai_config import AIConfig
from app.models.ai_config_user_pref import AIConfigUserPref
from app.models.ai_conversation import AIMessage
from app.models.ai_usage import AIUsage
from app.models.audit_log import AuditLog
from app.models.comment import Comment
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.example_version import ExampleVersion
from app.models.project import Project, ProjectMember
from app.models.storage_object import StorageObject
from app.models.user import User
from app.schemas.user import (
    UserRead,
    ProfileUpdate,
    DISPLAY_NAME_MAX_LEN,
    is_valid_email,
    UserCreate,
    UserUpdate,
    PasswordChange,
    PasswordChangeResponse,
    PasswordReset,
    UserBatchRequest,
    BatchFailure,
    UserBatchResult,
)
from app.schemas.common import PaginatedResponse
from app.security import create_access_token, hash_password, verify_password
from app.services.ai_assistant.context_budget import (
    MAX_CONTEXT_WINDOW,
    MIN_CONTEXT_WINDOW,
)
from app.services.ai_chain_cleanup import purge_user_ai_chain
from app.services.avatar_image import prepare_avatar
from app.services.storage import StorageConfigError, open_object, save_object
from app.utils.pagination import MAX_PAGE, page_offset
from app.utils.update_guard import reject_explicit_nulls

router = APIRouter()


def _validated_display_name(raw: str | None) -> str:
    """昵称必填校验：strip 后 1-DISPLAY_NAME_MAX_LEN 字符，失败抛 400。

        产品决策：昵称会显示在评论、操作日志、侧边栏等位置，
        因此新建/编辑用户时必填（个人中心 PATCH /users/me 原本就是必填口径）。
    """
    name = (raw or "").strip()
    if not (1 <= len(name) <= DISPLAY_NAME_MAX_LEN):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"昵称需为 1-{DISPLAY_NAME_MAX_LEN} 个字符",
            key="errors.user.displayNameInvalid",
            params={"p1": str(DISPLAY_NAME_MAX_LEN)},
        )
    return name


@router.get("/users/me", response_model=UserRead)
async def get_me(current_user: Annotated[User, Depends(get_current_user)]):
    """获取当前登录用户信息。"""
    return current_user


@router.patch("/users/me", response_model=UserRead)
async def update_me(
    body: ProfileUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """更新本人资料（昵称 / 邮箱）。项目 C。

    ⚠️ 本路由必须声明在 `PATCH /users/{user_id}` **之前**：Starlette 先匹配
    路径再校验类型，声明晚了 "me" 会被当成 int，直接 422。
    """
    payload = body.model_dump(exclude_unset=True)

    if "display_name" in payload:
        current_user.display_name = _validated_display_name(payload["display_name"])

    if "email" in payload:
        email = (payload["email"] or "").strip()
        if not email:
            # 显式清空：None 与空串同义（邮箱不是必填项）
            current_user.email = None
        elif not is_valid_email(email):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "邮箱格式不正确",
                key="errors.user.emailInvalid",
            )
        else:
            current_user.email = email

    if "locale" in payload:
        raw_locale = payload["locale"]
        loc = (raw_locale or "").strip() if isinstance(raw_locale, str) else ""
        if raw_locale is None or not loc:
            current_user.locale = None
        else:
            parsed_locale = parse_stored_locale(loc)
            if parsed_locale is None:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "不支持的界面语言",
                    key="errors.user.localeInvalid",
                )
            current_user.locale = parsed_locale

    await session.commit()
    await session.refresh(current_user)
    return current_user


# ---------------------------------------------------------------------------
# 头像（项目 C）
#
# 字节走统一存储层（kind=avatar）。URL 里的 id 是 StorageObject 主键，读取前
# 必须反查「是否有用户行引用它」：对象表没有 kind 列，不校验就能按 id 读到
# 任意 AI 图片 / 项目资源（IDOR）。零外键，反查即授权。
# ---------------------------------------------------------------------------
MAX_AVATAR_BYTES = 2 * 1024 * 1024


def _avatar_missing() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "头像不存在", key="errors.asset.notFound")


@router.post("/users/me/avatar")
async def upload_avatar(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    file: UploadFile = File(...),
):
    """上传本人头像。服务端解码判格式、按最长边 200 压缩，再落存储层。"""
    # 读前按解析器记账拒（省内存），读后按实际字节复判（取严的一边）
    if file.size is not None and file.size > MAX_AVATAR_BYTES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "头像不能超过 2MB",
            key="errors.user.avatarTooLarge",
        )
    raw = await file.read()
    await file.close()
    if len(raw) > MAX_AVATAR_BYTES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "头像不能超过 2MB",
            key="errors.user.avatarTooLarge",
        )

    try:
        # Pillow 解码/编码是同步阻塞，放线程池
        data, mime, width, height = await asyncio.to_thread(prepare_avatar, raw)
    except ValueError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "头像仅支持 JPG / PNG 图片",
            key="errors.user.avatarUnsupported",
        ) from None

    obj = await save_object(
        session,
        data=data,
        mime=mime,
        kind="avatar",
        width=width,
        height=height,
        created_by=current_user.id,
    )
    current_user.avatar_object_id = obj.id
    await session.commit()
    await session.refresh(current_user)
    return {"avatar_url": current_user.avatar_url}


async def _read_avatar_bytes(
    session: AsyncSession, obj: StorageObject
) -> bytes:
    """整段读入（头像 ≤2MB，不值得流式）。首块预读把延迟错误提前到响应头之前。

    错误映射与 ai_images 同一口径：缺失→404、坏数据→400、上游故障→502。
    """
    agen = open_object(session, obj)
    try:
        first = await agen.__anext__()
    except StopAsyncIteration:
        return b""
    except FileNotFoundError as exc:
        raise _avatar_missing() from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status in (404, 410):
            raise _avatar_missing() from exc
        raise AppError(
            ErrorCode.UPSTREAM,
            "头像暂时无法读取，请稍后重试",
            key="errors.user.avatarUnavailable",
        ) from exc
    except httpx.HTTPError as exc:
        raise AppError(
            ErrorCode.UPSTREAM,
            "头像暂时无法读取，请稍后重试",
            key="errors.user.avatarUnavailable",
        ) from exc
    except (binascii.Error, StorageConfigError, ValueError) as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "头像内容已损坏，请重新上传",
            key="errors.asset.contentCorrupt",
        ) from exc
    except OSError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "头像内容已损坏，请重新上传",
            key="errors.asset.contentCorrupt",
        ) from exc

    chunks = [first]
    try:
        async for chunk in agen:
            chunks.append(chunk)
    finally:
        await agen.aclose()
    return b"".join(chunks)


@router.get("/users/avatars/{object_id}")
async def get_avatar(
    object_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """读取头像字节。仅限「被某条用户行引用」的对象，防止按 id 遍历存储对象。"""
    referenced = await session.scalar(
        select(User.id).where(User.avatar_object_id == object_id).limit(1)
    )
    if referenced is None:
        raise _avatar_missing()
    obj = await session.get(StorageObject, object_id)
    if obj is None:
        raise _avatar_missing()
    raw = await _read_avatar_bytes(session, obj)
    return Response(
        content=raw,
        media_type=obj.mime,
        headers={
            "Cache-Control": "private",
            "X-Content-Type-Options": "nosniff",
        },
    )


class PersonalAIConfigRead(BaseModel):
    id: int
    name: str
    base_url: str
    model: str
    timeout_s: int
    max_tokens: int | None = None
    context_window: int | None = None
    api_format: str = "openai_chat"
    probe_mode: str = "auto"
    proxy_url: str | None = None
    is_enabled: bool
    is_default: bool
    has_key: bool
    supports_vision: bool = False
    remark: str | None = None
    input_price_per_1m: float | None = None
    output_price_per_1m: float | None = None


class GrantedAIConfigRead(BaseModel):
    """只读系统授权配置：字段白名单，绝不返回 base_url/Key/代理/价格。"""
    id: int
    name: str
    model: str
    scope: Literal["system"] = "system"
    # 管理员层面的系统行开关（停用的行不会出现在本列表中，恒为 True）
    is_enabled: bool
    # 本人的启停偏好：False = 我在个人中心把它关了（列表仍返回以便重新打开）
    user_enabled: bool = True
    has_key: bool
    is_default: bool


class GrantedAIConfigPrefUpdate(BaseModel):
    """个人中心对系统授权配置的本人启停开关。"""
    user_enabled: bool


class PersonalAIConfigPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    base_url: str = Field(..., min_length=1, max_length=500)
    model: str = Field(..., min_length=1, max_length=100)
    api_key: str = Field(..., min_length=1, max_length=500,
                         description="个人配置 Key 必填，加密落库，永不回显")
    timeout_s: int = Field(180, ge=5, le=600)
    max_tokens: int | None = Field(None, ge=256, le=200_000)
    context_window: int | None = Field(
        None, ge=MIN_CONTEXT_WINDOW, le=MAX_CONTEXT_WINDOW,
    )
    proxy_url: str | None = Field(None, max_length=500)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] = "openai_chat"
    probe_mode: Literal["auto", "models", "chat"] = "auto"
    thinking_meta: dict[str, Any] | None = None
    supports_vision: bool = False
    remark: str | None = Field(None, max_length=500)
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)


class PersonalAIConfigUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=100)
    # write-only：不传=不动；空串=清除（清除后不可解析，但保留行）
    api_key: str | None = Field(None, max_length=500)
    timeout_s: int | None = Field(None, ge=5, le=600)
    max_tokens: int | None = Field(None, ge=256, le=200_000)
    context_window: int | None = Field(
        None, ge=MIN_CONTEXT_WINDOW, le=MAX_CONTEXT_WINDOW,
    )
    proxy_url: str | None = Field(None, max_length=500)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] | None = None
    probe_mode: Literal["auto", "models", "chat"] | None = None
    thinking_meta: dict[str, Any] | None = None
    supports_vision: bool | None = None
    is_enabled: bool | None = None
    remark: str | None = Field(None, max_length=500)
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)


class PersonalAIConfigSet(BaseModel):
    config_id: int


class PersonalAIConfigTest(BaseModel):
    api_key: str | None = Field(None, description="缺省用已存 Key")


async def _personal_rows(
    session: AsyncSession, user_id: int, *, enabled_only: bool = False,
) -> list[AIConfig]:
    stmt = select(AIConfig).where(
        AIConfig.scope == "personal",
        AIConfig.owner_user_id == user_id,
    )
    if enabled_only:
        stmt = stmt.where(AIConfig.is_enabled.is_(True))
    return list((await session.execute(
        stmt.order_by(AIConfig.created_at.desc(), AIConfig.id.desc())
    )).scalars().all())


def _effective_personal_default_id(
    rows: list[AIConfig], pointer: int | None,
) -> int | None:
    """个人默认：指针有效则用指针，悬空/停用则顺延到最新启用行。"""
    if pointer is not None and any(r.id == pointer and r.is_enabled for r in rows):
        return pointer
    return rows[0].id if rows else None


async def _has_effective_default(
    session: AsyncSession, user: User,
) -> bool:
    """当前是否已有有效默认：可用的系统指针，或任一启用的个人配置。"""
    from app.services.ai_assist import user_may_use_config

    pointer = user.default_ai_config_id
    if pointer is not None:
        if await user_may_use_config(session, pointer, user) is not None:
            return True
    enabled = await _personal_rows(session, user.id, enabled_only=True)
    return _effective_personal_default_id(enabled, pointer) is not None


def _personal_read(
    cfg: AIConfig, effective_default_id: int | None,
) -> PersonalAIConfigRead:
    from app.services.ai_assist import _row_hosted

    return PersonalAIConfigRead(
        id=cfg.id, name=cfg.name, base_url=cfg.base_url, model=cfg.model,
        timeout_s=cfg.timeout_s, max_tokens=getattr(cfg, "max_tokens", None),
        context_window=getattr(cfg, "context_window", None),
        api_format=getattr(cfg, "api_format", None) or "openai_chat",
        probe_mode=getattr(cfg, "probe_mode", None) or "auto",
        proxy_url=getattr(cfg, "proxy_url", None),
        is_enabled=bool(cfg.is_enabled),
        is_default=cfg.id == effective_default_id,
        has_key=_row_hosted(cfg),
        supports_vision=bool(getattr(cfg, "supports_vision", False)),
        remark=cfg.remark,
        input_price_per_1m=(
            float(cfg.input_price_per_1m) if cfg.input_price_per_1m is not None else None),
        output_price_per_1m=(
            float(cfg.output_price_per_1m) if cfg.output_price_per_1m is not None else None),
    )


async def _get_own_personal(
    session: AsyncSession, user: User, config_id: int,
) -> AIConfig:
    cfg = (await session.execute(
        select(AIConfig).where(
            AIConfig.id == config_id,
            AIConfig.scope == "personal",
            AIConfig.owner_user_id == user.id,
        )
    )).scalar_one_or_none()
    if cfg is None:
        # 不区分「不存在」与「不是你的」：避免枚举他人配置 id。
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"个人 AI 配置 {config_id} 不存在",
            key="errors.ai.personalConfigMissing",
            params={"p1": str(config_id)},
        )
    return cfg


async def _validate_outbound_save(
    url: str,
    field: str,
    *,
    error_key: str,
) -> None:
    """保存期按统一出站策略校验 URL（可解析 IP 或明确命中域名黑名单时立即拦截）。"""
    import asyncio as _asyncio
    from urllib.parse import urlsplit

    from app.services.outbound_guard import (
        OutboundBlocked,
        _resolve_ips,
        assert_host_allowed,
        get_outbound_policy_async,
        parse_outbound_entry_struct,
    )

    # field 形参保留以兼容测试桩签名；由 error_key 显式分流，未知 key 立即失败。
    _ = field
    if error_key not in ("errors.ai.baseUrlUnavailable", "errors.ai.proxyUnavailable"):
        raise ValueError(f"Unsupported outbound save error_key: {error_key!r}")
    parsed = urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").strip().rstrip(".")
    if not host:
        return
    eff_port = (
        parsed.port
        if parsed.port is not None
        else (443 if (parsed.scheme or "").lower() == "https" else 80)
    )
    policy = await get_outbound_policy_async()
    is_proxy = error_key == "errors.ai.proxyUnavailable"
    # 黑名单中的域名即使在 DNS 暂不可达环境下也提前拦截
    for raw_entry in policy.denylist:
        try:
            entry = parse_outbound_entry_struct(raw_entry)
        except ValueError:
            continue
        if (
            entry.kind == "domain"
            and entry.value == host.lower()
            and (entry.port is None or entry.port == eff_port)
        ):
            reason = f"目标地址 {host} 命中出站禁止名单，已被拦截"
            detail = f"{host} (outbound denylist)"
            if is_proxy:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"出口代理不可用：{reason}",
                    key="errors.ai.proxyUnavailable",
                    params={"p1": str(detail)},
                )
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"个人 AI 服务地址不可用：{reason}",
                key="errors.ai.baseUrlUnavailable",
                params={"p1": str(detail)},
            )
    ips = await _asyncio.to_thread(_resolve_ips, host)
    if not ips:
        # 非纯数字域名的 DNS 暂不可达允许保存，运行期 _pinned_request 仍 fail-closed 拦截
        return
    try:
        await _asyncio.to_thread(
            assert_host_allowed,
            host,
            eff_port,
            allow_private=policy.allow_private,
            allowlist=policy.allowlist,
            denylist=policy.denylist,
        )
    except OutboundBlocked as e:
        code = getattr(e, "code", None) or "blocked"
        detail = f"{host} ({code})"
        if is_proxy:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"出口代理不可用：{e}",
                key="errors.ai.proxyUnavailable",
                params={"p1": str(detail)},
            ) from e
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"个人 AI 服务地址不可用：{e}",
            key="errors.ai.baseUrlUnavailable",
            params={"p1": str(detail)},
        ) from e


async def _validate_personal_endpoint(
    user: User, base_url: str, proxy_url: str | None,
) -> tuple[str, str | None]:
    """个人配置保存/测试共用的地址校验（统一出站策略；普通用户仍禁止自定义出口代理）。"""
    from app.services.ai_assist import validate_ai_base_url
    from app.services.system_settings import parse_proxy_url

    checked_url = validate_ai_base_url(
        base_url, "个人 AI 服务地址", "personal AI endpoint address")
    checked_proxy = None
    if proxy_url and str(proxy_url).strip():
        try:
            checked_proxy = parse_proxy_url(
                str(proxy_url).strip(), "个人出口代理", "Personal outbound proxy") or None
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    if not bool(getattr(user, "is_admin", False)) and checked_proxy:
        # 规格 §607：非管理员一律不能设置个人出口代理，统一走全局代理。
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "普通用户不能设置个人出口代理，请留空使用全局代理",
            key="errors.ai.personalProxyForbidden",
        )
    await _validate_outbound_save(
        checked_url, "个人 AI 服务地址", error_key="errors.ai.baseUrlUnavailable"
    )
    if checked_proxy:
        await _validate_outbound_save(
            checked_proxy, "个人出口代理", error_key="errors.ai.proxyUnavailable"
        )
    return checked_url, checked_proxy


async def _get_default_target(
    session: AsyncSession, user: User, config_id: int,
) -> AIConfig:
    """可设为个人默认的行：本人启用的 personal，或可访问且可用的 system。"""
    from app.services.ai_assist import _granted_system_ids, _row_key

    cfg = (await session.execute(
        select(AIConfig).where(AIConfig.id == config_id)
    )).scalar_one_or_none()
    # 不存在 / 他人 personal / 未授权 system 共用同一 404 文案与 key，避免枚举。
    not_found = AppError(
        ErrorCode.NOT_FOUND, f"AI 配置 {config_id} 不存在",
        key="errors.ai.systemConfigMissing", params={"p1": str(config_id)},
    )
    if cfg is None:
        raise not_found
    if cfg.scope == "personal":
        if cfg.owner_user_id != user.id:
            raise not_found
        if not cfg.is_enabled:
            raise AppError(
                ErrorCode.BAD_REQUEST, "停用的个人配置不能设为默认，请先启用",
                key="errors.ai.defaultMustBeEnabled",
            )
        return cfg
    if cfg.scope != "system":
        raise not_found
    # 先判授权，再判启停：未授权的用户不该通过 400 得知某条系统配置存在。
    granted = set() if user.is_admin else await _granted_system_ids(session, user.id)
    if not (user.is_admin or cfg.default_all or cfg.id in granted):
        raise not_found
    if not cfg.is_enabled:
        raise AppError(
            ErrorCode.BAD_REQUEST, "停用的系统配置不能设为默认，请先启用",
            key="errors.ai.defaultMustBeEnabled",
        )
    from app.services.ai_assist import user_system_config_disabled
    if await user_system_config_disabled(session, user.id, cfg.id):
        raise AppError(
            ErrorCode.BAD_REQUEST, "该配置已被你停用，请先在个人中心启用",
            key="errors.ai.defaultMustBeEnabled",
        )
    if _row_key(cfg) is None:
        raise AppError(
            ErrorCode.BAD_REQUEST, "所选 AI 配置已不可用，请重新选择",
            key="errors.ai.selectedConfigUnavailable",
        )
    return cfg


async def _transfer_personal_default(
    session: AsyncSession, user: User, *, exclude_id: int | None = None,
) -> None:
    """没有个人默认时，把指针转给最新的启用个人配置（排除正在删的行）。"""
    if user.default_ai_config_id is not None:
        current = (await session.execute(
            select(AIConfig).where(
                AIConfig.id == user.default_ai_config_id,
                AIConfig.scope == "personal",
                AIConfig.owner_user_id == user.id,
                AIConfig.is_enabled.is_(True),
            )
        )).scalar_one_or_none()
        if current is not None:
            return
    rows = await _personal_rows(session, user.id, enabled_only=True)
    rows = [r for r in rows if r.id != exclude_id]
    user.default_ai_config_id = rows[0].id if rows else None


@router.get("/users/me/ai-configs", response_model=list[PersonalAIConfigRead])
async def list_my_ai_configs(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """本人个人 AI 配置列表（只返回本人行；Key 不回显）。"""
    from app.services.ai_assist import resolve_ai_settings

    rows = await _personal_rows(session, current_user.id)
    effective = await resolve_ai_settings(session, None, user=current_user)
    effective_id = effective.ai_config_id if effective is not None else None
    return [_personal_read(r, effective_id) for r in rows]


@router.get("/users/me/granted-ai-configs",
            response_model=list[GrantedAIConfigRead])
async def list_my_granted_ai_configs(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """本人可见的系统授权配置（只读）：启用 + 已授权/default_all/管理员。"""
    from app.services.ai_assist import (
        _accessible_system_rows,
        _row_key,
        resolve_ai_settings,
        user_disabled_system_ids,
    )

    # 被本人停用的行仍要返回（否则关了无法重新打开），带出 user_enabled 状态。
    rows = await _accessible_system_rows(
        session, current_user, respect_user_prefs=False)
    disabled = await user_disabled_system_ids(session, current_user.id)
    effective = await resolve_ai_settings(session, None, user=current_user)
    effective_id = effective.ai_config_id if effective is not None else None
    rows.sort(key=lambda r: r.id != effective_id)
    return [
        GrantedAIConfigRead(
            id=r.id, name=r.name, model=r.model, scope="system",
            is_enabled=bool(r.is_enabled),
            user_enabled=r.id not in disabled,
            has_key=_row_key(r) is not None,
            is_default=r.id == effective_id,
        )
        for r in rows
    ]


@router.put("/users/me/granted-ai-configs/{config_id}")
async def update_my_granted_ai_config(
    config_id: int,
    body: GrantedAIConfigPrefUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """本人启用/停用一条系统授权配置（只影响自己）。

    系统行是否启用仍由管理员控制；本接口只落用户偏好。停用当前默认时
    清掉默认指针，解析链会回退到下一条可用配置。
    """
    from app.services.ai_assist import _accessible_system_rows

    # rollback 会过期 ORM 对象，先缓存主键；下面一律用 user_id 而不是 current_user。
    user_id = current_user.id
    rows = await _accessible_system_rows(
        session, current_user, respect_user_prefs=False)
    cfg = next((r for r in rows if r.id == config_id), None)
    if cfg is None:
        # 不存在 / 未授权 / 管理员已停用，共用同一 404，避免枚举。
        raise AppError(
            ErrorCode.NOT_FOUND, f"AI 配置 {config_id} 不存在",
            key="errors.ai.systemConfigMissing",
            params={"p1": str(config_id)},
        )

    def _clear_default_pointer():
        """停用时清掉默认指针；用 SQL 条件更新而不是比内存属性。

        InnoDB 的 UPDATE 是当前读：另一 Tab 在本事务开始后才把默认指到这条，
        这里也能清掉，不会留下「已停用却仍是默认」的残留。条件不满足时是无操作。
        """
        return session.execute(
            update(User)
            .where(User.id == user_id, User.default_ai_config_id == config_id)
            .values(default_ai_config_id=None)
            .execution_options(synchronize_session=False)
        )

    pref = (await session.execute(
        select(AIConfigUserPref).where(
            AIConfigUserPref.user_id == user_id,
            AIConfigUserPref.system_config_id == config_id,
        )
    )).scalar_one_or_none()
    try:
        if pref is None:
            session.add(AIConfigUserPref(
                user_id=user_id,
                system_config_id=config_id,
                is_enabled=body.user_enabled,
            ))
        else:
            pref.is_enabled = body.user_enabled
        if not body.user_enabled:
            await _clear_default_pointer()
        await session.commit()
    except IntegrityError:
        # 两个 Tab 并发首次启停同一条：另一请求已插入 (user, config) 行。
        # 冲突可能发生在 commit，也可能发生在上一条 UPDATE 的 autoflush，
        # 两者都回滚后退化为更新，不要把这个正常的竞态变成 500。
        await session.rollback()
        pref = (await session.execute(
            select(AIConfigUserPref).where(
                AIConfigUserPref.user_id == user_id,
                AIConfigUserPref.system_config_id == config_id,
            )
        )).scalar_one_or_none()
        if pref is None:
            # 极端重叠：另一请求插入偏好后，管理员又在本请求重查前删掉了配置
            # （删除路径会连带删偏好）。按配置已不存在处理，不要 500。
            raise AppError(
                ErrorCode.NOT_FOUND, f"AI 配置 {config_id} 不存在",
                key="errors.ai.systemConfigMissing",
                params={"p1": str(config_id)},
            )
        pref.is_enabled = body.user_enabled
        if not body.user_enabled:
            await _clear_default_pointer()
        await session.commit()
    return {"user_enabled": body.user_enabled}


@router.post("/users/me/ai-configs", response_model=PersonalAIConfigRead,
             status_code=201)
async def create_my_ai_config(
    body: PersonalAIConfigPayload,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """新增个人配置（Key 必填）；本人第一条启用配置自动成为个人默认。"""
    from app.services.secret_box import encrypt_secret

    api_key = body.api_key.strip()
    if not api_key:
        # min_length=1 只挡住空串；纯空白加密后解出空串，配置永远不可解析。
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "API Key 不能为空（或全空白）",
            key="errors.ai.emptyKey",
        )
    base_url, proxy_url = await _validate_personal_endpoint(
        current_user, body.base_url, body.proxy_url)
    cfg = AIConfig(
        scope="personal", owner_user_id=current_user.id,
        name=body.name, base_url=base_url, model=body.model,
        api_key_enc=encrypt_secret(api_key),
        timeout_s=body.timeout_s, max_tokens=body.max_tokens,
        context_window=body.context_window,
        proxy_url=proxy_url, api_format=body.api_format,
        probe_mode=body.probe_mode, thinking_meta=body.thinking_meta,
        supports_vision=body.supports_vision,
        remark=body.remark,
        input_price_per_1m=body.input_price_per_1m,
        output_price_per_1m=body.output_price_per_1m,
        is_enabled=True, is_default=False, default_all=False,
    )
    had_default = await _has_effective_default(session, current_user)
    session.add(cfg)
    await session.flush()
    if not had_default:
        current_user.default_ai_config_id = cfg.id
    await session.commit()
    await session.refresh(cfg)
    return _personal_read(cfg, current_user.default_ai_config_id)


# 个人配置更新时不允许显式 null 的列（均为 NOT NULL）。值为 (中文, 英文)：
# 英文标签随 p1_en 下发，en 模板用 {p1_en}，避免英文界面显示中文标签。
_PERSONAL_UPDATE_REQUIRED = {
    "name": ("名称", "name"),
    "base_url": ("服务地址", "service address"),
    "model": ("模型", "model"),
    "timeout_s": ("超时时间", "timeout"),
    "api_format": ("接口协议", "API protocol"),
    "probe_mode": ("连通测试模式", "connectivity test mode"),
    "is_enabled": ("启用状态", "enabled status"),
    "supports_vision": ("支持视觉", "vision support"),
}


@router.put("/users/me/ai-configs/{config_id}",
            response_model=PersonalAIConfigRead)
async def update_my_ai_config(
    config_id: int,
    body: PersonalAIConfigUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """编辑本人配置；Key write-only（缺省不动、空串清除）。"""
    from app.services.secret_box import encrypt_secret

    cfg = await _get_own_personal(session, current_user, config_id)
    data = body.model_dump(exclude_unset=True)
    # 显式 null 不是「清空」：这些列 NOT NULL，写 None 会在 commit 时变成 500。
    reject_explicit_nulls(data, _PERSONAL_UPDATE_REQUIRED)
    if "base_url" in data or "proxy_url" in data:
        base_url, proxy_url = await _validate_personal_endpoint(
            current_user,
            data.get("base_url", cfg.base_url),
            data.get("proxy_url", cfg.proxy_url),
        )
        cfg.base_url = base_url
        cfg.proxy_url = proxy_url
        data.pop("base_url", None)
        data.pop("proxy_url", None)
    if "api_key" in data:
        raw = data.pop("api_key")
        cfg.api_key_enc = encrypt_secret(raw.strip()) if raw and raw.strip() else None
    was_enabled = bool(cfg.is_enabled)
    had_default_before = (
        await _has_effective_default(session, current_user)
        if not was_enabled else True
    )
    for k, v in data.items():
        setattr(cfg, k, v)
    if was_enabled and not cfg.is_enabled and current_user.default_ai_config_id == cfg.id:
        current_user.default_ai_config_id = None
        await session.flush()
        await _transfer_personal_default(session, current_user, exclude_id=cfg.id)
    elif not was_enabled and cfg.is_enabled and not had_default_before:
        current_user.default_ai_config_id = cfg.id
    await session.commit()
    await session.refresh(cfg)
    from app.services.ai_assist import resolve_ai_settings

    effective = await resolve_ai_settings(session, None, user=current_user)
    effective_id = effective.ai_config_id if effective is not None else None
    return _personal_read(cfg, effective_id)


@router.delete("/users/me/ai-configs/{config_id}", status_code=204)
async def delete_my_ai_config(
    config_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """删除本人配置；默认转移；用量引用置空；对话 pin 保留为失效态。"""
    cfg = await _get_own_personal(session, current_user, config_id)
    await session.execute(
        update(AIUsage)
        .where(AIUsage.ai_config_id == config_id)
        .values(ai_config_id=None)
    )
    # 消息行记录「当时用的哪条配置」，有外键库是 SET NULL；零外键库手工置空。
    await session.execute(
        update(AIMessage)
        .where(AIMessage.ai_config_id == config_id)
        .values(ai_config_id=None)
    )
    was_default = current_user.default_ai_config_id == config_id
    await session.delete(cfg)
    await session.flush()
    if was_default:
        current_user.default_ai_config_id = None
        await _transfer_personal_default(
            session, current_user, exclude_id=config_id)
    await session.commit()


@router.put("/users/me/ai-config", status_code=204)
async def set_my_ai_config(
    body: PersonalAIConfigSet,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """设置个人默认：本人启用的 personal，或可访问且可用的 system。"""
    cfg = await _get_default_target(session, current_user, body.config_id)
    current_user.default_ai_config_id = cfg.id
    await session.commit()


@router.get("/users/me/available-ai-configs")
async def list_my_available_ai_configs(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """模型下拉选项：本人个人配置 + 当前可用的系统配置。

    只返回启用且 Key 可解的配置；`is_effective_default` 是解析器实际会选中的
    那一行（不是裸指针）。不返回 base_url / Key / 价格。
    """
    from app.services.ai_assist import list_ai_sources

    data = await list_ai_sources(session, None, current_user)
    return [
        {
            "id": s["config_id"],
            "name": s["name"],
            "model": s["model"],
            "scope": s["kind"],
            "is_effective_default": s["is_default"],
        }
        for s in data["sources"]
    ]


@router.post("/users/me/ai-configs/{config_id}/test")
async def test_my_ai_config(
    config_id: int,
    body: PersonalAIConfigTest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """个人配置连通测试：用已存 Key 或本次输入 Key；与保存同一套地址规则。"""
    from app.services.ai_assist import _effective_proxy_url, test_connectivity
    from app.services.secret_box import decrypt_secret

    cfg = await _get_own_personal(session, current_user, config_id)
    await _validate_personal_endpoint(
        current_user, cfg.base_url, cfg.proxy_url)
    api_key = (body.api_key or "").strip()
    if not api_key:
        try:
            api_key = decrypt_secret(cfg.api_key_enc or "")
        except ValueError:
            api_key = ""
        if not api_key:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该个人配置没有可用 Key：请先保存 Key 或本次输入 Key",
                key="errors.ai.managedKeyMissing",
            )
    proxy = await _effective_proxy_url(session, cfg.proxy_url)
    return await test_connectivity(
        cfg.base_url, api_key, cfg.model, cfg.probe_mode or "auto",
        getattr(cfg, "api_format", "openai_chat") or "openai_chat", proxy,
        public_only=False,
    )


@router.get("/users/search", response_model=list[UserRead])
async def search_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(get_current_user)],
    q: str = "",
    limit: int = 10,
):
    """按用户名 / 姓名前缀模糊搜索用户。

    场景：项目设置里「添加成员」、未来的其它选人面板，普通用户也要能用，
    所以不挂 require_admin；只暴露 UserRead（id / username / display_name /
    is_admin / created_at），不返回 password_hash。

    参数：
        q     搜索关键词；空串视为"返回前 N 个用户"，便于刚获得焦点时也有建议
        limit 返回上限，默认 10，最大 50
    """
    limit = max(1, min(limit, 50))
    stmt = select(User)
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        # 用户名 / 姓名任一命中即返回；display_name 可为 NULL，OR 不会抛错
        stmt = stmt.where((User.username.like(like)) | (User.display_name.like(like)))
    rows = (
        await session.execute(stmt.order_by(User.id.asc()).limit(limit))
    ).scalars().all()
    return rows


@router.put("/users/me/password", response_model=PasswordChangeResponse, status_code=200)
async def change_password(
    body: PasswordChange,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """修改当前用户密码，递增 session_version 使旧 JWT 全部失效，并返回新签发 token。"""
    from app.services.system_settings import get_int_setting

    # 快照必须在 populate_existing(True) 前采集，否则原地刷新会抹平并发改密痕迹。
    orig_hash = current_user.password_hash
    orig_sv = current_user.session_version or 0
    if not await asyncio.to_thread(
        verify_password, body.old_password, orig_hash
    ):
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "旧密码错误",
            key="errors.user.oldPasswordWrong",
        )
    new_hash = await asyncio.to_thread(hash_password, body.new_password)
    expires_min = await get_int_setting(
        session, "jwt_expires_min", get_settings().jwt_expires_min
    )
    locked_user = (
        await session.execute(
            select(User)
            .where(User.id == current_user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if (
        locked_user is None
        or locked_user.is_disabled
        or (locked_user.session_version or 0) != orig_sv
    ):
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "登录态已失效，请重新登录",
            key="errors.auth.sessionExpired",
        )
    if locked_user.password_hash != orig_hash:
        if not await asyncio.to_thread(
            verify_password, body.old_password, locked_user.password_hash
        ):
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "旧密码错误",
                key="errors.user.oldPasswordWrong",
            )

    locked_user.password_hash = new_hash
    locked_user.must_change_password = False
    new_sv = (locked_user.session_version or 0) + 1
    locked_user.session_version = new_sv
    username = locked_user.username
    await session.commit()
    return PasswordChangeResponse(
        access_token=create_access_token(
            username,
            expires_delta=timedelta(minutes=expires_min),
            session_version=new_sv,
        ),
        token_type="bearer",
    )


@router.post("/users", response_model=UserRead, status_code=201)
async def create_user(
    body: UserCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(require_admin)],
):
    """创建新用户。仅 admin 可调。

    display_name（昵称）必填：会显示在评论、操作日志、侧边栏等位置。
    is_admin 可选（是否管理员）。密码强度校验在 schemas/user.py 里统一定义。
    """
    display_name = _validated_display_name(body.display_name)
    # 先看用户名是否已存在
    exists = (
        await session.execute(select(User).where(User.username == body.username))
    ).scalar_one_or_none()
    if exists:
        raise AppError(
            ErrorCode.CONFLICT,
            f"用户 {body.username} 已存在",
            key="errors.user.exists",
            params={"p1": str(body.username)},
        )

    new_user = User(
        username=body.username,
        display_name=display_name,
        is_admin=body.is_admin,
        password_hash=await asyncio.to_thread(hash_password, body.password),
        must_change_password=True,
    )
    session.add(new_user)
    await session.commit()
    await session.refresh(new_user)
    return new_user


@router.get("/users", response_model=PaginatedResponse[UserRead])
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(require_admin)],
    q: Annotated[str | None, Query(description="按用户名/姓名模糊搜索")] = None,
    is_admin: Annotated[bool | None, Query(description="按角色筛选：true=管理员，false=普通用户")] = None,
    is_disabled: Annotated[bool | None, Query(description="按状态筛选：true=已禁用，false=正常")] = None,
    page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
    # 上限 200 = 前端 page-sizes 的最大档（UserManagementView.vue）；同 projects.py
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
):
    """列出用户。仅 admin 可调，按 id 升序分页返回。
    支持 q（用户名/姓名模糊）+ is_admin（角色）+ is_disabled（状态）服务端筛选，替代前端内存过滤。"""
    stmt = select(User)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.username.like(like), User.display_name.like(like)))
    if is_admin is not None:
        stmt = stmt.where(User.is_admin.is_(is_admin))
    if is_disabled is not None:
        stmt = stmt.where(User.is_disabled.is_(is_disabled))

    total = (
        await session.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar_one()
    rows = (
        await session.execute(
            stmt.order_by(User.id.asc())
            .offset(page_offset(page, page_size)).limit(page_size)
        )
    ).scalars().all()
    return PaginatedResponse[UserRead](
        items=list(rows), total=total, page=page, page_size=page_size
    )


@router.put("/users/{user_id}/password", status_code=204)
async def admin_reset_password(
    user_id: int,
    body: PasswordReset,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(require_admin)],
):
    """管理员重置任意用户密码（不需要旧密码），同时递增 session_version 使旧会话失效。"""
    new_hash = await asyncio.to_thread(hash_password, body.new_password)
    target = (
        await session.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if target is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {user_id} 不存在",
            key="errors.user.notFound",
            params={"p1": str(user_id)},
        )

    target.password_hash = new_hash
    target.must_change_password = True
    target.session_version = (target.session_version or 0) + 1
    await session.commit()


@router.patch("/users/{user_id}", response_model=UserRead)
async def admin_update_user(
    user_id: int,
    body: UserUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """管理员修改用户的基础信息（姓名 / 角色 / 禁用状态）。

    业务规则：
    - 仅 admin 可调
    - 不能把自己「降级」为普通用户（避免一不小心把所有 admin 都拿掉，造成系统失锁）
    - 不能禁用自己（否则当前 token 立刻失效把自己锁在外面）
    - 不能直接禁用管理员：先将其编辑为普通用户（分两步，避免误伤）
    - display_name 必填（1-100 字符，空串 400）；None 表示「不修改」
    """
    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {user_id} 不存在",
            key="errors.user.notFound",
            params={"p1": str(user_id)},
        )

    # 通过 model_dump(exclude_unset=True) 区分「未传字段」与「显式传 None」
    payload = body.model_dump(exclude_unset=True)

    if "display_name" in payload:
        # 显式传 null 视为不修改；传值则必须 1-100 字符（起昵称必填，
        # 空串不再表示「清空」而是 400）
        new_name = payload["display_name"]
        if new_name is not None:
            target.display_name = _validated_display_name(new_name)

    if "is_admin" in payload and payload["is_admin"] is not None:
        new_role = bool(payload["is_admin"])
        if target.id == current_user.id and not new_role:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能取消自己的管理员权限",
                key="errors.user.cannotRevokeOwnAdmin",
            )
        target.is_admin = new_role

    if "is_disabled" in payload and payload["is_disabled"] is not None:
        new_disabled = bool(payload["is_disabled"])
        if target.id == current_user.id and new_disabled:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能禁用当前登录用户",
                key="errors.user.cannotDisableSelf",
            )
        if target.is_admin and new_disabled:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能直接禁用管理员，请先将其设为普通用户",
                key="errors.user.disableAdminFirst",
            )
        target.is_disabled = new_disabled

    await session.commit()
    await session.refresh(target)
    return target


#: 删用户时预锁/重算的项目并集上限。超过即 409，要求管理员分批处理。
_USER_DELETE_PROJECT_LIMIT = 200
#: 锁后当前读重算的总尝试次数（含第一次）；持续变化则 409。
_USER_DELETE_SCOPE_ATTEMPTS = 3


class _UserDeleteScopeChanged(Exception):
    """锁 User X 后当前读发现项目并集变化：rollback 后重试。"""


class _UserDeleteScopeTooLarge(Exception):
    """项目并集超过上限：不取锁，直接 409。"""


async def _user_delete_project_scope(
    session: AsyncSession, user_id: int, *, current: bool = False,
) -> list[int]:
    """本用户删除会触及的项目 id 并集（升序）。

        锁序约定：删除用户必须先按 id 升序锁这些 Project 行，再锁目标 User 行。
        ``delete_comment`` 的锁序是 Project S → User S → Comment X →
        ProjectMember S；若先锁 User、再在 purge 里隐式扫 Project/ProjectMember，
        两条路径会成环。

        ``current=True`` 用 ``FOR SHARE`` 当前读：锁 User X 之后必须复核并集
        没有变化。快照读只用于**选锁范围**。
    """
    owned_stmt = select(Project.id).where(Project.owner_id == user_id)
    member_stmt = select(ProjectMember.project_id).where(
        ProjectMember.user_id == user_id)
    comment_stmt = select(Comment.project_id).where(Comment.user_id == user_id)
    if current:
        owned_stmt = owned_stmt.with_for_update(read=True)
        member_stmt = member_stmt.with_for_update(read=True)
        comment_stmt = comment_stmt.with_for_update(read=True)
    owned = (await session.execute(owned_stmt)).all()
    member = (await session.execute(member_stmt)).all()
    commented = (await session.execute(comment_stmt)).all()
    ids = {int(pid) for (pid,) in owned}
    ids.update(int(pid) for (pid,) in member)
    ids.update(int(pid) for (pid,) in commented)
    return sorted(ids)


async def _lock_projects_for_user_delete(
    session: AsyncSession, project_ids: list[int],
) -> None:
    """按 id 升序逐个取 Project X；全局锁序，批量用户也共用。"""
    for project_id in project_ids:
        await session.execute(
            select(Project).where(Project.id == project_id).with_for_update()
        )


async def _lock_user_for_delete(
    session: AsyncSession, user_id: int,
) -> User | None:
    """Project 锁之后取目标 User X 当前读；None = 已被并发删除。"""
    return (await session.execute(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def _lock_stable_user_delete_scope(
    session: AsyncSession, user_id: int,
) -> User | None:
    """删除用户的唯一取锁入口：Project(升序 X) → User X → 当前读复核并集。

    并集在 ``(Project.owner_id | ProjectMember.user_id | Comment.user_id)``
    三处变化时都会重试（调用方 rollback + 最多 3 次）；超过 200 个项目直接
    409，不把几百把项目锁拖进同一个事务。
    """
    project_ids = await _user_delete_project_scope(session, user_id)
    if len(project_ids) > _USER_DELETE_PROJECT_LIMIT:
        raise _UserDeleteScopeTooLarge
    await _lock_projects_for_user_delete(session, project_ids)
    target = await _lock_user_for_delete(session, user_id)
    if target is None:
        return None
    current_ids = await _user_delete_project_scope(
        session, user_id, current=True)
    if len(current_ids) > _USER_DELETE_PROJECT_LIMIT:
        raise _UserDeleteScopeTooLarge
    if current_ids != project_ids:
        raise _UserDeleteScopeChanged
    return target


async def _lock_stable_users_delete_scope(
    session: AsyncSession, user_ids: list[int],
) -> dict[int, User | None]:
    """批删用户统一取锁：合并全部待删用户的项目并集后按 ID 升序一次锁定，再锁 User。"""
    sorted_uids = sorted(user_ids)
    scope_by_uid: dict[int, list[int]] = {}
    union_ids: set[int] = set()
    for uid in sorted_uids:
        u_scope = await _user_delete_project_scope(session, uid)
        scope_by_uid[uid] = u_scope
        union_ids.update(u_scope)
    project_ids = sorted(union_ids)
    if len(project_ids) > _USER_DELETE_PROJECT_LIMIT:
        raise _UserDeleteScopeTooLarge
    await _lock_projects_for_user_delete(session, project_ids)
    locked_by_id: dict[int, User | None] = {}
    for uid in sorted_uids:
        locked_by_id[uid] = await _lock_user_for_delete(session, uid)
    expected_remaining: set[int] = set()
    current_union: set[int] = set()
    for uid, locked in locked_by_id.items():
        if locked is not None:
            expected_remaining.update(scope_by_uid[uid])
            current_union.update(await _user_delete_project_scope(session, uid, current=True))
    if len(current_union) > _USER_DELETE_PROJECT_LIMIT:
        raise _UserDeleteScopeTooLarge
    if sorted(current_union) != sorted(expected_remaining):
        raise _UserDeleteScopeChanged
    return locked_by_id


async def _purge_user_references(
    session: AsyncSession, user_id: int, *, transfer_owner_to: int
) -> None:
    """把待删用户名下的引用全部处理掉（单删与批删共用，避免两条路径漂移）。

        生产库（``simmock_schema.sql``）零外键，DB 不会替我们做 CASCADE / SET NULL，
        所以这里按模型上的 ``ondelete=`` 逐条显式执行，语义与有外键时一致：

        项目**保留**并转给 ``transfer_owner_to``（删人不删项目）
        ``project_members`` / ``ai_config_user_grants``（user_id 与 granted_by 两条）/
          ``datasource_user_grants`` / ``ai_capability_grants`` / ``ai_actions``：
          CASCADE → 删行
        ``ai_conversations``（user_id）：CASCADE → 连同消息、与会话绑定的授权
          删行，动作行的 ``conversation_id`` 置空
        ``audit_logs`` / ``comments`` / ``ai_usage`` / ``example_versions.created_by``：
          SET NULL → 置空
    """
    owned_ids = [
        pid
        for (pid,) in (
            await session.execute(select(Project.id).where(Project.owner_id == user_id))
        ).all()
    ]
    if owned_ids:
        await session.execute(
            update(Project)
            .where(Project.id.in_(owned_ids))
            .values(owner_id=transfer_owner_to)
        )
        await session.execute(
            delete(ProjectMember).where(
                ProjectMember.project_id.in_(owned_ids),
                ProjectMember.user_id == transfer_owner_to,
            )
        )
    await session.execute(delete(ProjectMember).where(ProjectMember.user_id == user_id))
    await session.execute(
        delete(DataSourceUserGrant).where(DataSourceUserGrant.user_id == user_id)
    )
    # AI 链路：能力授权/动作/个人配置/个人授权按 user_id 清；授出的授权
    # 保留但 granted_by 置 NULL（删管理员不集体失权）；会话连同消息/授权/
    # 动作归属清（生产库零外键，见 ai_chain_cleanup）。
    await purge_user_ai_chain(session, user_id)
    await session.execute(
        update(AuditLog).where(AuditLog.user_id == user_id).values(user_id=None)
    )
    # 评论 / AI 用量：模型声明 user_id 上 ON DELETE SET NULL，生产库零外键
    # 没有兜底，必须显式置空 —— 否则删用户后这些行指向一个不存在的 user_id，
    # 列表里会渲染成"未知用户"。
    await session.execute(
        update(Comment).where(Comment.user_id == user_id).values(user_id=None)
    )
    await session.execute(
        update(AIUsage).where(AIUsage.user_id == user_id).values(user_id=None)
    )
    # 模板版本历史：created_by 是 SET NULL（版本要比创建者活得久）
    await session.execute(
        update(ExampleVersion)
        .where(ExampleVersion.created_by == user_id)
        .values(created_by=None)
    )


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """删除用户。仅 admin 可调；不能删自己。

        不能直接删除管理员：先将其编辑为普通用户（分两步，避免误伤）。
        其名下项目予以保留并转给执行删除的管理员（成员/接口/日志原样不动）；
        其在其它项目里的成员关系删除；存活项目里日志的 user_id 置空。
    """
    if user_id == current_user.id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能删除当前登录用户",
            key="errors.user.cannotDeleteSelf",
        )

    # 锁序：Project(受影响并集，id 升序 X) → User X → 当前读复核并集 →
    # purge → delete(User)。并集在等待锁期间变化时 rollback 重试 ≤3；
    # 当前读仍不稳定/并集超限一律 409。current_user 的值先取成 int：
    # rollback 会让 ORM 对象过期，后续访问会触发同步 IO。
    transfer_owner_to = int(current_user.id)
    target = None
    for attempt in range(_USER_DELETE_SCOPE_ATTEMPTS):
        try:
            target = await _lock_stable_user_delete_scope(session, user_id)
            break
        except _UserDeleteScopeTooLarge as exc:
            await session.rollback()
            raise AppError(
                ErrorCode.CONFLICT,
                "该用户关联的项目超过 200 个，请分批删除",
                key="errors.user.deleteTooManyProjects",
            ) from exc
        except _UserDeleteScopeChanged as exc:
            await session.rollback()
            if attempt + 1 >= _USER_DELETE_SCOPE_ATTEMPTS:
                raise AppError(
                    ErrorCode.CONFLICT,
                    "用户的项目/成员/评论集合在删除过程中持续变化，请稍后重试",
                    key="errors.user.deleteScopeChanged",
                ) from exc
    if target is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {user_id} 不存在",
            key="errors.user.notFound",
            params={"p1": str(user_id)},
        )

    if target.is_admin:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能直接删除管理员，请先将其设为普通用户",
            key="errors.user.deleteAdminFirst",
        )

    # 名下项目保留并转给执行删除的管理员，其余引用按 ondelete= 语义逐条清理
    await _purge_user_references(
        session, user_id, transfer_owner_to=transfer_owner_to
    )
    await session.execute(delete(User).where(User.id == user_id))
    await session.commit()


@router.post("/users/batch", response_model=UserBatchResult)
async def batch_operate_users(
    body: UserBatchRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """统一批量操作用户。仅 admin 可调，一次请求处理多个用户。

    逐条规则与单用户接口完全一致（自己/管理员的保护都在）：
    - reset_password：设新密码（强度已在 schema 层校验），自己也允许
    - disable：跳过自己和管理员
    - delete：跳过自己和管理员；名下项目保留并转给操作人
    不存在的 id 记为单条失败。返回成功计数 + 逐条失败原因。
    """
    # 去重保序，避免同一 id 被处理两次
    user_ids = list(dict.fromkeys(body.user_ids))
    failed: list[BatchFailure] = []
    success = 0

    targets = (
        (await session.execute(select(User).where(User.id.in_(user_ids))))
        .scalars()
        .all()
    )
    by_id = {u.id: u for u in targets}
    for uid in user_ids:
        if uid not in by_id:
            failed.append(BatchFailure(user_id=uid, message="用户不存在"))
    found = [by_id[uid] for uid in user_ids if uid in by_id]

    if body.action == "reset_password":
        # 锁前逐个生成独立盐 bcrypt，再按 user_id 升序 FOR UPDATE，避免长持锁并保证锁序一致。
        sorted_ids = sorted(u.id for u in found)
        hashes_by_id = {
            uid: await asyncio.to_thread(hash_password, body.new_password)
            for uid in sorted_ids
        }
        locked_targets = (
            (await session.execute(
                select(User)
                .where(User.id.in_(sorted_ids))
                .order_by(User.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )).scalars().all()
        ) if sorted_ids else []
        locked_by_id = {u.id: u for u in locked_targets}
        for uid in [u.id for u in found]:
            locked = locked_by_id.get(uid)
            if locked is None:
                failed.append(BatchFailure(user_id=uid, message="用户不存在"))
                continue
            locked.password_hash = hashes_by_id[uid]
            locked.must_change_password = True
            locked.session_version = (locked.session_version or 0) + 1
            success += 1
    elif body.action == "disable":
        for target in found:
            if target.id == current_user.id:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能禁用当前登录用户",
                    )
                )
            elif target.is_admin:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能直接禁用管理员，请先将其设为普通用户",
                    )
                )
            else:
                target.is_disabled = True
                success += 1
    else:  # delete
        # 快照预判（失败文案/顺序与旧实现一致）后再按 user_id 升序执行：
        # 批删里多个用户按同一全局顺序取 Project/User 锁，避免批量互锁。
        deletable = []
        for target in found:
            if target.id == current_user.id:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能删除当前登录用户",
                    )
                )
            elif target.is_admin:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能直接删除管理员，请先将其设为普通用户",
                    )
                )
            else:
                deletable.append(target)
        transfer_owner_to = int(current_user.id)
        # rollback 会重建快照并让 ORM 对象过期；先取出纯值，重试循环里
        # 只使用 id/展示名（异步会话下访问过期属性会触发同步 IO）。
        username_by_id = {target.id: target.username for target in found}
        deletable_ids = [
            target.id for target in sorted(deletable, key=lambda item: item.id)
        ]
        failure_by_id: dict[int, str] = {}
        # 整批重试：``ROLLBACK TO SAVEPOINT`` 不刷新外层 REPEATABLE READ
        # 快照，逐用户 savepoint 重试会在下一轮仍用旧快照选锁范围，而锁后
        # 当前读永远看到新并集 → 三次必然 deleteScopeChanged。
        # 并集变化时整批回滚、从新快照重跑；锁序（Project 升序 X → User X）
        # 与整批原子性不变。
        for attempt in range(_USER_DELETE_SCOPE_ATTEMPTS):
            try:
                failure_by_id = {}
                locked_by_id = await _lock_stable_users_delete_scope(
                    session, deletable_ids,
                )
                for target_id in deletable_ids:
                    locked = locked_by_id.get(target_id)
                    if locked is None:
                        failure_by_id[target_id] = "用户不存在"
                        continue
                    if locked.is_admin:
                        failure_by_id[target_id] = (
                            "不能直接删除管理员，请先将其设为普通用户")
                        continue
                    # 与单删路径共用同一套引用清理
                    await _purge_user_references(
                        session, target_id,
                        transfer_owner_to=transfer_owner_to,
                    )
                    await session.execute(
                        delete(User).where(User.id == target_id))
                await session.commit()
                break
            except _UserDeleteScopeTooLarge as exc:
                await session.rollback()
                raise AppError(
                    ErrorCode.CONFLICT,
                    "该用户关联的项目超过 200 个，请分批删除",
                    key="errors.user.deleteTooManyProjects",
                ) from exc
            except _UserDeleteScopeChanged as exc:
                await session.rollback()
                if attempt + 1 >= _USER_DELETE_SCOPE_ATTEMPTS:
                    raise AppError(
                        ErrorCode.CONFLICT,
                        "用户的项目/成员/评论集合在删除过程中持续变化，请稍后重试",
                        key="errors.user.deleteScopeChanged",
                    ) from exc
        for target_id in deletable_ids:
            message = failure_by_id.get(target_id)
            if message is not None:
                failed.append(
                    BatchFailure(
                        user_id=target_id,
                        username=username_by_id[target_id],
                        message=message,
                    )
                )
            else:
                success += 1

    await session.commit()
    return UserBatchResult(total=len(user_ids), success=success, failed=failed)
