"""AI 图片总开关的单一后端判据。

上传路由、V1/V2 带图消息、配置查询都使用 ``get_bool_setting`` 的同一口径；
总开关关闭时，已上传但未发送的图片也不能借由历史请求绑定或送入模型。
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.services.system_settings import get_bool_setting

SETTING_KEY = "ai_image_enabled"


async def image_enabled(session: AsyncSession) -> bool:
    return await get_bool_setting(session, SETTING_KEY, True)


async def reject_current_images_if_disabled(
    session: AsyncSession, image_ids: list[int] | None,
) -> None:
    """只拦「本次消息携带图片」；关闭后已上传历史仍按原设置可读。"""
    if image_ids and not await image_enabled(session):
        raise AppError(
            ErrorCode.FORBIDDEN,
            "AI 图片功能已关闭，请联系管理员开启",
            key="errors.ai.imageDisabled",
        )
