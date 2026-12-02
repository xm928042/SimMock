"""示例（响应模板）更新的公共业务核心。

人工 ``PUT /examples/{id}`` 与 AI ``api_example.update`` 共用：版本化前置、
前快照、显式字段赋值、正文/响应头真变化时的模板引用扫描、存量超大正文的
兼容判据、flush/refresh 与后快照。

刻意留在入口的边界：
写入、``record_version`` 与 ai_step 归因（contextvar）——各入口自己写。
授权/归属、输入模型、ETag/If-Match、expected_version、默认模板处理、
  错误映射与事务提交。
正文/头的变化判据按入口现状：人工 body+headers，AI 仅 body
  （``track_headers=False`` 不扩大 AI 的覆盖面）。
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.example import ApiExample
from app.models.user import User
from app.schemas.example import (
    MAX_RESPONSE_BODY_CHARS,
    ExampleRead,
    ExampleUpdate,
)
from app.services.example_versions import ensure_current_state_versioned
from app.services.upstream_snapshots import refs_for_save_template, refs_to_column


class InvalidExampleBody(ValueError):
    """正文引用扫描失败；``__cause__`` 保留原始 i18n ValueError。"""


class ExampleBodyTooLarge(ValueError):
    """修改后的正文超过体积上限（与旧行相同则不算修改）。"""

    def __init__(self, size: int, limit: int):
        super().__init__(f"response body {size} > {limit}")
        self.size = size
        self.limit = limit


async def apply_example_update(
    session: AsyncSession,
    *,
    example: ApiExample,
    update: ExampleUpdate,
    user: User,
    track_headers: bool,
    before_flush: Callable[[], Awaitable[None]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool, bool]:
    """应用一次已授权的示例更新。

        返回 ``(snapshot_before, snapshot_after, body_changed, headers_changed)``。
        、版本记录与提交由调用方在拿到快照后自行完成。``before_flush`` 给
        人工入口保留 ``clear_other_defaults`` 的既有顺序（refs 扫描之后、flush
        之前），核心本身不含任何默认模板逻辑。
    """
    provided = update.model_dump(exclude_unset=True)
    # 存量 >1MB 行整表单 PUT 兼容：原样回传放行，改了且仍超限才拒绝。
    if (
        "response_body" in provided
        and update.response_body is not None
        and len(update.response_body) > MAX_RESPONSE_BODY_CHARS
        and update.response_body != example.response_body
    ):
        raise ExampleBodyTooLarge(len(update.response_body), MAX_RESPONSE_BODY_CHARS)

    # 改动前保基线：没有版本补 v1；DB 已漂移（最新快照 ≠ 当前内容）补记一版，
    # 否则本次保存若恰好写回最新快照内容，record_version 会跳过、ETag 不前进。
    await ensure_current_state_versioned(session, example, user_id=user.id)
    snapshot_before = ExampleRead.model_validate(example).model_dump(mode="json")
    for field, value in provided.items():
        setattr(example, field, value)

    body_changed = (
        "response_body" in provided
        and update.response_body != snapshot_before.get("response_body")
    )
    headers_changed = (
        track_headers
        and "response_headers" in provided
        and update.response_headers != snapshot_before.get("response_headers")
    )
    if body_changed or headers_changed:
        try:
            refs = await asyncio.to_thread(
                refs_for_save_template,
                example.response_body,
                example.response_headers,
                strict=True,
            )
        except ValueError as exc:
            raise InvalidExampleBody(str(exc)) from exc
        example.upstream_refs = refs_to_column(refs)
        example._upstream_refs_precomputed = True
        if getattr(example, "is_recorded", False):
            example.is_recorded = False

    if before_flush is not None:
        await before_flush()
    await session.flush()
    await session.refresh(example)
    snapshot_after = ExampleRead.model_validate(example).model_dump(mode="json")
    return snapshot_before, snapshot_after, body_changed, headers_changed
