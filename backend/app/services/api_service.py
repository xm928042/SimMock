"""API 更新公共业务用例。

人工 ``PUT /apis/{api_id}`` 与 AI ``api.update`` 共用同一段真实业务：
最终 ``match_type`` / ``path`` 组合校验、显式字段写入、flush 与后快照。

调用方保留的边界（本模块刻意不做）：
授权与目标定位：人工走 ``assert_member_strict``，AI 走执行期第二道
  ``can_write_project``；执行期第一道授权仍在 ``authorize_step``。
目录归属校验与目录锁（人工入口的既有顺序）。
写入与错误映射：两端各自把 ``InvalidMatchPath`` 翻成 AppError /
  WorkflowError；快照由调用方消费本函数返回值后自行写。
事务提交：本模块只 flush，不 commit/rollback。
"""
from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.schemas.api import (
    ApiRead,
    ApiUpdate,
    validate_regex_path,
    validate_template_path,
)


class InvalidMatchPath(ValueError):
    """组合后的 match_type/path 未通过既有路径校验。

    原始 ``ValueError``（含 ``BilingualValueError`` 的 i18n 属性）保存在
    ``__cause__``；调用方据此保留各自的错误映射与文案。
    """


async def _validate_final_path(match_type: str, path: str) -> None:
    try:
        if match_type == "template":
            validate_template_path(path)
        elif match_type == "regex":
            # 正则试跑是同步 spawn，与人工入口既有实现同口径，不占事件循环。
            await asyncio.to_thread(validate_regex_path, path)
    except ValueError as exc:
        raise InvalidMatchPath(str(exc)) from exc


async def apply_api_update(
    session: AsyncSession, *, api: Api, update: ApiUpdate,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """应用一次已授权的 API 更新，返回 (before, after) 快照。

    ``update`` 必须是两端各自归一化后的 ``ApiUpdate``：只应用客户端显式
    传入的字段（``exclude_unset``），缺省字段保持原值；可空字段的显式 null
    仍是「清空」，非空字段由各入口契约负责拒绝（人工 PUT 对非空列显式 null
    会在 flush 时成为 500，属既有边界）。路径校验中 regex 在线程内执行，
    template 为同步纯 CPU 校验；快照时机与人工/AI 旧实现一致。
    """
    provided = update.model_dump(exclude_unset=True)
    # 合成最终的 match_type / path（任一变更都触发组合校验）。
    new_match_type = update.match_type or api.match_type
    new_path = update.path or api.path
    if update.match_type or update.path:
        await _validate_final_path(new_match_type, new_path)

    snapshot_before = ApiRead.model_validate(api).model_dump(mode="json")
    for field, value in provided.items():
        setattr(api, field, value)
    await session.flush()
    await session.refresh(api)
    snapshot_after = ApiRead.model_validate(api).model_dump(mode="json")
    return snapshot_before, snapshot_after
