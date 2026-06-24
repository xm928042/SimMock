"""Example 管理路由。

接口设计：
- 列表：GET    /api/v1/apis/{api_id}/examples
- 创建：POST   /api/v1/apis/{api_id}/examples
- 修改：PUT    /api/v1/examples/{example_id}
- 删除：DELETE /api/v1/examples/{example_id}

约束：
- 一个 API 最多 1 个 is_default=True 的 example；新设 default 会把同 API 下旧的取消
- status_code 限制在 [100, 599]
- response_delay <= 60 秒（避免误填造成长期占用）
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import assert_member, get_current_user, load_project_or_404
from app.errors import AppError, ErrorCode
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.schemas.example import ExampleCreate, ExampleRead, ExampleUpdate

router = APIRouter()


async def _get_api_or_404(session: AsyncSession, api_id: int) -> Api:
    api = (
        await session.execute(select(Api).where(Api.id == api_id))
    ).scalar_one_or_none()
    if api is None:
        raise AppError(ErrorCode.NOT_FOUND, f"API {api_id} 不存在")
    return api


async def _get_example_or_404(
    session: AsyncSession, example_id: int
) -> ApiExample:
    ex = (
        await session.execute(
            select(ApiExample).where(ApiExample.id == example_id)
        )
    ).scalar_one_or_none()
    if ex is None:
        raise AppError(ErrorCode.NOT_FOUND, f"Example {example_id} 不存在")
    return ex


async def _clear_other_defaults(
    session: AsyncSession, api_id: int, keep_id: int | None
) -> None:
    """把同 API 下除 keep_id 之外的 example 全部 is_default=False。

    用于"同一 API 最多一个 default"的约束。
    """
    stmt = (
        update(ApiExample)
        .where(
            ApiExample.api_id == api_id,
            ApiExample.is_default.is_(True),
        )
        .values(is_default=False)
    )
    if keep_id is not None:
        stmt = stmt.where(ApiExample.id != keep_id)
    await session.execute(stmt)


@router.get("/apis/{api_id}/examples", response_model=list[ExampleRead])
async def list_examples(
    api_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[ApiExample]:
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)

    rows = (
        await session.execute(
            select(ApiExample)
            .where(ApiExample.api_id == api.id)
            .order_by(ApiExample.is_default.desc(), ApiExample.created_at)
        )
    ).scalars().all()
    return list(rows)


@router.post(
    "/apis/{api_id}/examples",
    response_model=ExampleRead,
    status_code=201,
)
async def create_example(
    api_id: int,
    body: ExampleCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)

    example = ApiExample(
        api_id=api.id,
        name=body.name,
        match_headers=body.match_headers,
        match_query=body.match_query,
        status_code=body.status_code,
        response_headers=body.response_headers,
        response_body=body.response_body,
        response_delay=body.response_delay,
        is_default=body.is_default,
    )
    session.add(example)
    # 先 flush 拿到 id，再清理旧 default
    await session.flush()
    if body.is_default:
        await _clear_other_defaults(session, api.id, keep_id=example.id)
    await session.commit()
    await session.refresh(example)
    return example


@router.put("/examples/{example_id}", response_model=ExampleRead)
async def update_example(
    example_id: int,
    body: ExampleUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    example = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, example.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)

    # 写回字段（仅传入字段才覆盖）
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(example, field, value)

    if body.is_default is True:
        await _clear_other_defaults(session, api.id, keep_id=example.id)

    await session.commit()
    await session.refresh(example)
    return example


@router.delete("/examples/{example_id}", status_code=204)
async def delete_example(
    example_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    example = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, example.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)

    await session.execute(delete(ApiExample).where(ApiExample.id == example.id))
    await session.commit()


@router.post(
    "/examples/{example_id}/clone",
    response_model=ExampleRead,
    status_code=201,
)
async def clone_example(
    example_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    """在同 API 下复制一个 example。

    用法：调好的"成功响应"想衍生一个"超时 / 错误"变体，又不想从头
    重写 headers 匹配。复制后只改差异部分即可。

    实现细节：
    - name 末尾追加"（副本）"；如同 API 下已有同名复本，再加 -2、-3...
    - is_default 强制 False：避免与现有 default 冲突
    - match_headers / match_query 原样保留；用户通常会立刻去改它们来
      让新 example 命中不同请求
    """
    source = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, source.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)

    # 取同 API 下所有 example name，组装出不冲突的新 name
    existing_names = {
        row[0]
        for row in (
            await session.execute(
                select(ApiExample.name).where(ApiExample.api_id == api.id)
            )
        ).all()
    }
    base_name = f"{source.name}（副本）"
    new_name = base_name
    suffix = 2
    while new_name in existing_names:
        new_name = f"{base_name}-{suffix}"
        suffix += 1

    cloned = ApiExample(
        api_id=source.api_id,
        name=new_name,
        match_headers=source.match_headers,
        match_query=source.match_query,
        status_code=source.status_code,
        response_headers=source.response_headers,
        response_body=source.response_body,
        response_delay=source.response_delay,
        is_default=False,
    )
    session.add(cloned)
    await session.commit()
    await session.refresh(cloned)
    return cloned
