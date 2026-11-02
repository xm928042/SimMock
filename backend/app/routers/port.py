"""项目导入导出路由（M13）。

提供「Mock API Platform 原生 JSON」格式的导出/导入。

- 整项目备份：导出当前项目的目录树 + 所有 API + 所有 example
- 批量复制接口集：导入到另一个（或同一个）项目；method+path
  冲突时自动追加 -copy/-copy-2/... 后缀；目录按相对路径在目标
  项目里建好或复用。

OpenAPI 3 / Postman Collection 的导入将在 M14 / M15 单独迭代。
"""

from __future__ import annotations

import asyncio

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, ValidationError as PydanticValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_token_or_member, require_token_or_reader
from app.errors import AppError, I18nValueError, ErrorCode, app_error_from_value_error
from app.i18n import default_example_name


from app.models.api import Api
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.schemas.api import validate_regex_path, validate_template_path
from app.schemas.example import ExampleImportBase
from app.services.audit_writer import write_audit
from app.services.example_defaults import lock_apis_for_delete
from app.services.cascade import (
    purge_comments_for_apis,
    purge_interface_variables_for_apis,
)
from app.services.mock_router import validate_match_regexes
from app.services.openapi_export import build_openapi


def import_error_reason_en(e: ValueError) -> str:
    """badApi / badStub 英文模板的原因段（2026-10-31）。

    `validate_regex_path` / `validate_template_path` 已双语化，优先取 `.en`。
    `I18nValueError` 没有 `.en`（它的英文在前端目录键里，而 AppError 的 key 槽
    已被 badStub 占用）→ 给中性英文兜底，别把中文原文搬进英文模板。
    其它 ValueError 的 `str(e)` 是 CPython 原文，本来就是英文。

    ⚠️ 不要在这个函数里写中文字面量：params 棘轮的"函数返回中文"索引按函数
    整体判断，一旦它命中，所有调用点的 params 都会被判成中文。
    """
    en = getattr(e, "en", "")
    if en:
        return en
    if isinstance(e, I18nValueError):
        return "the stub's template has too many unclosed ${ placeholders"
    return str(e)


# 文件 schema 版本号；不兼容变更时递增，导入侧据此拒绝/转换
EXPORT_SCHEMA_VERSION = 2
# 兼容导入的历史版本集合：v1 = M18 response_format / M19 sort_order 之前
SUPPORTED_IMPORT_SCHEMA_VERSIONS = {1, 2}

#: 单次导入最多试跑多少条 matches 正则（第 27 轮 P1-2）。超过 → 400 让用户
#: 拆分导入，而不是静默跳过试跑（跳过等于把未验证的正则放进来）。
_MATCH_TRIAL_BUDGET = 60
#: 单次导入最多试跑多少条 regex path（第 28 轮 C4）。每条 ~0.25-0.4s，
#: 导入上限 2000 接口时是 8-13 分钟（前端全局超时 60s）。超预算 → 400。
_REGEX_PATH_TRIAL_BUDGET = 60

router = APIRouter()


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def _serialize_example(ex: ApiExample) -> dict[str, Any]:
    """把 ApiExample 转成可序列化字典。

    显式列字段，避免把 id / api_id 这类内部主键泄露到导出文件——
    导入侧靠目录 + method+path 定位，不依赖任何源 id。
    """
    return {
        "name": ex.name,
        "match_headers": ex.match_headers,
        "match_query": ex.match_query,
        "match_body": ex.match_body,
        "match_mode": ex.match_mode or "all",
        "match_path_params": ex.match_path_params,
        "pre_steps": ex.pre_steps,
        "status_code": ex.status_code,
        "response_headers": ex.response_headers,
        "response_body": ex.response_body,
        "response_format": ex.response_format,
        "response_delay": ex.response_delay,
        "delay_strategy": ex.delay_strategy,
        "delay_min": ex.delay_min,
        "delay_max": ex.delay_max,
        "asset_delivery": ex.asset_delivery,
        "is_recorded": bool(ex.is_recorded),
        "sort_order": ex.sort_order,
        "is_default": bool(ex.is_default),
    }


def _serialize_api(
    api: Api, examples: list[ApiExample], dir_path: str
) -> dict[str, Any]:
    """把 API 及其 example 列表打包；目录用「相对路径字符串」表示。"""
    return {
        "directory_path": dir_path,
        "method": api.method,
        "path": api.path,
        "match_type": api.match_type,
        "priority": api.priority,
        "name": api.name,
        "description": api.description,
        "sort_order": api.sort_order,
        "pre_steps": api.pre_steps,
        "post_steps": api.post_steps,
        "examples": [_serialize_example(e) for e in examples],
    }


async def _load_dir_path_map(
    session: AsyncSession, project_id: int
) -> tuple[dict[int, str], list[str]]:
    """构建 {directory_id: '/a/b/c'} 映射，并附带一份纯目录路径列表。

    根目录 id=0 对应空串 ""；挂在根上的 API 也用 "" 表示。
    """
    dirs = (
        await session.execute(
            select(Directory).where(Directory.project_id == project_id)
        )
    ).scalars().all()
    by_id: dict[int, Directory] = {d.id: d for d in dirs}
    cache: dict[int, str] = {0: ""}

    def path_of(dir_id: int) -> str:
        if dir_id in cache:
            return cache[dir_id]
        d = by_id.get(dir_id)
        if d is None:
            cache[dir_id] = ""
            return ""
        parent = path_of(d.parent_id)
        cache[dir_id] = f"{parent}/{d.name}" if parent else f"/{d.name}"
        return cache[dir_id]

    for d in dirs:
        path_of(d.id)

    dir_paths = sorted({cache[d.id] for d in dirs})
    return cache, dir_paths


@router.get("/projects/{project_id}/openapi.json")
async def export_openapi(
    auth: Annotated[tuple, Depends(require_token_or_reader)],
    session: Annotated[AsyncSession, Depends(get_session)],
    download: bool = False,
) -> Any:
    """导出标准 OpenAPI 3.1（WP4），供客户端生成/契约测试/CI diff。

    平台私有信息（匹配条件、延迟、模板原文、示例 id）放在 x-mock-* 扩展里；
    读权限即可导出（viewer / read token），并写审计。
    """
    project, actor, _scopes = auth
    await write_audit(
        session,
        project_id=project.id,
        user=actor,
        action="export_openapi",
        resource_type="project",
        resource_id=project.id,
        resource_name=f"{project.code}（OpenAPI 导出）",
        snapshot_before=None,
        snapshot_after=None,
    )
    await session.commit()

    apis = (
        await session.execute(
            select(Api)
            .where(Api.project_id == project.id)
            .order_by(Api.directory_id, Api.method, Api.path, Api.id)
        )
    ).scalars().all()
    api_ids = [a.id for a in apis]
    examples_by_api: dict[int, list[ApiExample]] = {}
    if api_ids:
        rows = (
            await session.execute(
                select(ApiExample)
                .where(ApiExample.api_id.in_(api_ids))
                .order_by(ApiExample.api_id, ApiExample.is_default.desc(), ApiExample.id)
            )
        ).scalars().all()
        for ex in rows:
            examples_by_api.setdefault(ex.api_id, []).append(ex)
    doc = build_openapi(project, list(apis), examples_by_api)
    if download:
        return Response(
            content=json.dumps(doc, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{project.code}-openapi.json"'
            },
        )
    return doc


@router.post("/projects/{project_id}/export")
async def export_project(
    auth: Annotated[tuple, Depends(require_token_or_reader)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    project, actor, _scopes = auth
    """导出整个项目的目录树 + API + example 为 JSON。

    P1-1：导出是读操作——viewer / read-scope token 允许通过（require_token_or_reader
    已保证调用方至少是项目成员或有效 token），并补写导出审计。
    """
    await write_audit(
        session,
        project_id=project.id,
        user=actor,
        action="export",
        resource_type="project",
        resource_id=project.id,
        resource_name=f"{project.code}（导出）",
        snapshot_before=None,
        snapshot_after=None,
    )
    await session.commit()
    dir_path_map, dir_paths = await _load_dir_path_map(session, project.id)

    apis = (
        await session.execute(
            select(Api)
            .where(Api.project_id == project.id)
            .order_by(Api.directory_id, Api.method, Api.path)
        )
    ).scalars().all()

    api_ids = [a.id for a in apis]
    if api_ids:
        examples_all = (
            await session.execute(
                select(ApiExample)
                .where(ApiExample.api_id.in_(api_ids))
                .order_by(ApiExample.api_id, ApiExample.id)
            )
        ).scalars().all()
    else:
        examples_all = []
    ex_by_api: dict[int, list[ApiExample]] = {}
    for e in examples_all:
        ex_by_api.setdefault(e.api_id, []).append(e)

    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "project": {
            "code": project.code,
            "name": project.name,
            "description": project.description,
            "base_path": project.base_path,
            "global_headers": project.global_headers,
        },
        "directories": dir_paths,
        "apis": [
            _serialize_api(
                a,
                ex_by_api.get(a.id, []),
                dir_path_map.get(a.directory_id, ""),
            )
            for a in apis
        ],
    }


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------


class ImportRequest(BaseModel):
    """导入接口请求体。

    data：export_project 返回的同形态对象。
    conflict_strategy：method+path 冲突策略：
      rename（追加 -copy 后缀）/ skip（跳过冲突条目）/ overwrite（删除旧接口后重建）。
    """

    data: dict[str, Any]
    conflict_strategy: str = Field(default="rename", pattern="^(rename|skip|overwrite)$")
    # 新建示例的默认名跟**界面语言**走（2026-10-31 D21）。默认 zh 保持旧客户端行为；
    # 不能取 Accept-Language —— 浏览器语言 ≠ 界面语言（同类 bug 见 ai_assist 的 ui_lang）。
    locale: str = Field(default="zh", pattern="^(zh|en)$")


class ImportPreviewConflict(BaseModel):
    method: str
    path: str
    existing_api_id: int
    existing_name: str | None = None
    incoming_name: str | None = None
    incoming_examples: int = 0
    existing_examples: int = 0


class ImportPreviewNew(BaseModel):
    method: str
    path: str
    name: str | None = None
    incoming_examples: int = 0


class ImportPreview(BaseModel):
    new_apis: list[ImportPreviewNew] = Field(default_factory=list)
    conflicts: list[ImportPreviewConflict] = Field(default_factory=list)


class ImportSummary(BaseModel):
    directories_created: int
    apis_created: int
    apis_renamed: int
    apis_skipped: int = 0
    apis_overwritten: int = 0
    examples_created: int
    warnings: list[str] = Field(default_factory=list)


def _safe_int(value: Any, field: str) -> int:
    """导入侧的整数字段容错解析：非法值返回 400 并指明字段，不抛裸 ValueError。"""
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"字段 {field} 必须是整数，收到 {value!r}",
            key="errors.import.fieldNotInt",
            params={"p1": str(field), "p2": repr(value)},
        )


def _validate_payload(payload: dict[str, Any]) -> None:
    """对导入 JSON 做最小必要校验，错误时抛 BAD_REQUEST。"""
    import json as _json

    if not isinstance(payload, dict):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "导入内容必须是 JSON 对象",
            key="errors.import.notObject",
        )
    # REQ-046：超限秒拒（10MB / 2000 接口），防大包超时 OOM。
    # 2026-10-22 P3-3：按 UTF-8 字节而不是字符数计 —— 中文包 3 倍字节，
    # 按字符算会让 30MB 的包过闸；前端 `file.size` 本来就是字节，口径对齐。
    if len(_json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 10 * 1024 * 1024:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "导入包超过 10MB 上限，请拆分后导入",
            key="errors.import.tooLarge",
        )
    apis = payload.get("apis")
    if apis is not None and not isinstance(apis, list):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "apis 字段必须是数组",
            key="errors.import.apisNotArray",
        )
    if isinstance(apis, list) and len(apis) > 2000:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "单次导入接口数超过 2000 上限，请拆分后导入",
            key="errors.import.tooManyApis",
        )
    sv = payload.get("schema_version")
    if sv not in SUPPORTED_IMPORT_SCHEMA_VERSIONS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"不支持的 schema_version={sv}，支持 {sorted(SUPPORTED_IMPORT_SCHEMA_VERSIONS)}",
            key="errors.import.badSchemaVersion",
            params={"p1": str(sv), "p2": str(sorted(SUPPORTED_IMPORT_SCHEMA_VERSIONS))},
        )
    dirs = payload.get("directories")
    if dirs is not None and not isinstance(dirs, list):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "directories 字段必须是数组",
            key="errors.import.dirsNotArray",
        )


def _validate_api_steps(
    entry: dict[str, Any], method: str, path: str, field: str,
) -> list[dict[str, Any]] | None:
    """校验导入包里 api 级 pre/post_steps：缺省 None； present 则须为
    元素含 op_id 的列表且上限 10，否则 400（与创建接口 max_length=10 同口径）。

    元素里的 timeout_ms 走与创建接口同一区间（100~30000ms 整数），脏值在
    导入时就拒掉，而不是落库后等执行期静默回落默认值。
    """
    steps = entry.get(field)
    if steps is None:
        return None
    if (
        not isinstance(steps, list)
        or len(steps) > 10
        or any(not isinstance(s, dict) or not s.get("op_id") for s in steps)
    ):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"接口 {method} {path} 的 {field} 非法（须为元素含 op_id 的列表，上限 10）",
            key="errors.import.badStepList",
            params={"p1": str(method), "p2": str(path), "p3": str(field)},
        )
    for idx, s in enumerate(steps, start=1):
        t = s.get("timeout_ms")
        if t is None:
            continue
        if isinstance(t, bool) or not isinstance(t, int) or not (100 <= t <= 30_000):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"接口 {method} {path} 的 {field} 第 {idx} 步 timeout_ms 非法"
                "（需为 100~30000 之间的整数毫秒）",
                key="errors.import.badStepTimeout",
                params={"p1": str(method), "p2": str(path), "p3": str(field), "p4": str(idx)},
            )
    return steps


def _normalize_dir_path(p: str | None) -> str:
    """统一目录路径形态：去尾斜杠/重复斜杠；保证以 / 开头（或空串=根）。"""
    if not p or p == "/":
        return ""
    parts = [seg for seg in p.split("/") if seg]
    return "/" + "/".join(parts)


async def _ensure_directory(
    session: AsyncSession,
    project_id: int,
    full_path: str,
    cache: dict[str, int],
    created_counter: list[int],
) -> int:
    """按 /a/b/c 逐级建好目录，返回最末级目录 id。

    - full_path="" 直接返回 0（根目录）
    - cache 命中跳过查询，加速一次导入里大量 API 共享同目录的常见场景
    - 同 parent 下 name 已存在则复用，不重复创建
    - 新建目录时 created_counter[0] += 1，用于汇总
    """
    full_path = _normalize_dir_path(full_path)
    if full_path == "":
        return 0
    if full_path in cache:
        return cache[full_path]
    segments = full_path.strip("/").split("/")
    parent_id = 0
    cur_path = ""
    for name in segments:
        cur_path = f"{cur_path}/{name}"
        if cur_path in cache:
            parent_id = cache[cur_path]
            continue
        existing = (
            await session.execute(
                select(Directory).where(
                    Directory.project_id == project_id,
                    Directory.parent_id == parent_id,
                    Directory.name == name,
                )
            )
        ).scalar_one_or_none()
        if existing:
            parent_id = existing.id
        else:
            d = Directory(
                project_id=project_id, parent_id=parent_id, name=name
            )
            session.add(d)
            await session.flush()
            parent_id = d.id
            created_counter[0] += 1
        cache[cur_path] = parent_id
    return parent_id


async def _load_taken_paths(
    session: AsyncSession, project_id: int
) -> dict[str, set[str]]:
    """返回 {method: {path, ...}} 的现有路径表，导入时本地维护避免每行查询。"""
    rows = (
        await session.execute(
            select(Api.method, Api.path).where(Api.project_id == project_id)
        )
    ).all()
    taken: dict[str, set[str]] = {}
    for method, path in rows:
        taken.setdefault(method, set()).add(path)
    return taken


def _pick_unique_path(
    taken: dict[str, set[str]], method: str, desired: str
) -> tuple[str, bool]:
    """在内存里挑一个不冲突的 path，并把它登记进 taken 防止后续重复。

    返回 (path, renamed)；renamed=True 表示发生了改名。
    """
    bucket = taken.setdefault(method, set())
    if desired not in bucket:
        bucket.add(desired)
        return desired, False
    candidate = f"{desired}-copy"
    i = 2
    while candidate in bucket:
        candidate = f"{desired}-copy-{i}"
        i += 1
    bucket.add(candidate)
    return candidate, True


@router.post(
    "/projects/{project_id}/import-preview",
    response_model=ImportPreview,
)
async def preview_import(
    body: ImportRequest,
    auth: Annotated[tuple, Depends(require_token_or_reader)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ImportPreview:
    """导入预演：不写库，返回新增清单与冲突清单（含既有接口名与双方模板数）。

    P1-2：预演是读操作，接读语义鉴权（viewer / read-scope token 可过），
    与 export/import-openapi 的 token 链路保持一致。
    """
    project, _actor, _scopes = auth
    _validate_payload(body.data)
    apis: list[dict[str, Any]] = body.data.get("apis") or []
    taken = await _load_taken_paths(session, project.id)
    existing = (
        (await session.execute(select(Api).where(Api.project_id == project.id)))
        .scalars()
        .all()
    )
    by_key = {(a.method, a.path): a for a in existing}
    ex_counts: dict[int, int] = {}
    if existing:
        rows = (
            await session.execute(
                select(ApiExample.api_id, func.count())
                .where(ApiExample.api_id.in_([a.id for a in existing]))
                .group_by(ApiExample.api_id)
            )
        ).all()
        ex_counts = {api_id: n for api_id, n in rows}

    preview = ImportPreview()
    seen: set[tuple[str, str]] = set()
    for entry in apis:
        if not isinstance(entry, dict):
            continue
        method = (entry.get("method") or "").upper()
        path = entry.get("path")
        if not method or not isinstance(path, str) or not path.startswith("/"):
            continue
        key = (method, path)
        incoming_ex = len(entry.get("examples") or [])
        if path in taken.get(method, set()) or key in seen:
            old = by_key.get(key)
            preview.conflicts.append(
                ImportPreviewConflict(
                    method=method,
                    path=path,
                    existing_api_id=old.id if old else 0,
                    existing_name=old.name if old else None,
                    incoming_name=entry.get("name"),
                    incoming_examples=incoming_ex,
                    existing_examples=ex_counts.get(old.id, 0) if old else 0,
                )
            )
        else:
            preview.new_apis.append(
                ImportPreviewNew(
                    method=method,
                    path=path,
                    name=entry.get("name"),
                    incoming_examples=incoming_ex,
                )
            )
        seen.add(key)
    return preview


@router.post(
    "/projects/{project_id}/import",
    response_model=ImportSummary,
)
async def import_project(
    body: ImportRequest,
    auth: Annotated[tuple, Depends(require_token_or_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ImportSummary:
    """把 Mock API Platform 原生 JSON 导入目标项目。

    - 目录按相对路径建好/复用；directories 列表只用来"先把空目录建出来"，
      具体 API 仍以自身 directory_path 为准（保证导入后两者一致）
    - 冲突策略（conflict_strategy）：rename 按 -copy 重命名；skip 跳过冲突
      条目；overwrite 删除旧接口（含全部模板）后按原文重建，并写 update 审计
    - example 全部复制；is_default 保留（导入到全新 API 上自然不会冲突；
      若 path 被重命名也是同一个新 API，互相之间仍满足"唯一默认"约束）
    - 单次导入是一个事务：任何一行字段非法都会回滚，不会留下半截数据
    """
    project, actor, scopes = auth
    if "write" not in scopes:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "该 Token 为只读，不可导入",
            key="errors.import.readOnlyToken",
        )
    _validate_payload(body.data)
    return await _execute_import(
        session, project, actor, body.data, body.conflict_strategy or "rename",
        # 关键字传参：位置参数一旦与 strategy 互换，守卫的"实参里有 body.locale"
        # 仍会绿，但运行时 strategy='en'、locale='rename'（2026-10-31 审计 P2）。
        locale=body.locale,
    )


async def _execute_import(
    session: AsyncSession,
    project: Project,
    current_user: User | str,
    data: dict[str, Any],
    strategy: str,
    locale: str = "zh",
) -> ImportSummary:
    """导入执行内核（原生载荷）：OpenAPI 导入转换后复用同一条链路。

    调用方必须先跑 `_validate_payload(data)`；这里不再重复序列化校验
    （10MB 包每次 dumps+encode 约 2× 成本，2026-10-22 P3-5）。
    """
    strategy = strategy or "rename"
    # 导入包里没写名字的示例，默认名按**创建时的界面语言**落库（之后是用户数据）。
    # 只在这里算一次：params 棘轮要求值表达式里不出现 default_example_name。
    default_stub_name = default_example_name(locale)

    directories: list[str] = data.get("directories") or []
    apis: list[dict[str, Any]] = data.get("apis") or []

    dir_cache: dict[str, int] = {}
    dirs_created = [0]

    # 1. 先把声明的目录全部建好（即使没有 API 挂在上面也尊重声明，方便迁移空目录）
    for raw in directories:
        if not isinstance(raw, str):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "directories 元素必须是字符串",
                key="errors.import.dirNotString",
            )
        await _ensure_directory(
            session, project.id, raw, dir_cache, dirs_created
        )

    # 2. 加载现有 path 表，准备给冲突的 API 改名
    taken = await _load_taken_paths(session, project.id)
    # overwrite 需要定位旧接口：(method, path) -> Api
    existing_by_key: dict[tuple[str, str], Api] = {}
    if strategy == "overwrite":
        for a in (
            (await session.execute(select(Api).where(Api.project_id == project.id)))
            .scalars()
            .all()
        ):
            existing_by_key[(a.method, a.path)] = a

    apis_created = 0
    apis_renamed = 0
    apis_skipped = 0
    apis_overwritten = 0
    examples_created = 0
    warnings: list[str] = []
    # 第 26 轮 P1-2 / 第 27 轮 P1-2：试跑是同步 spawn（~255ms/条），一次导入
    # 可能带成百上千条 matches 正则。**超过预算直接 400**，不做静默降级 ——
    # 实测降级路径下"未试跑的条数"无上限：60 条平凡 + 5 条炸弹可全部落库，
    # 之后一次 match-test 冻 2.8s；import 包上限 10MB 够放几千条。
    trial_budget = [_MATCH_TRIAL_BUDGET]
    path_trial_budget = [_REGEX_PATH_TRIAL_BUDGET]
    # REQ-045：目标项目现有操作 id，用于标记引用缺失的前置步骤
    from app.models.bank_operation import BankOperation

    existing_ops = {
        r[0]
        for r in (
            await session.execute(
                select(BankOperation.id).where(BankOperation.project_id == project.id)
            )
        ).all()
    }

    for entry in apis:
        if not isinstance(entry, dict):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "apis 元素必须是对象",
                key="errors.import.apiNotObject",
            )
        method = (entry.get("method") or "").upper()
        path = entry.get("path")
        if not method or not isinstance(path, str) or not path.startswith("/"):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"非法 API 条目：{entry!r}",
                key="errors.import.badApiEntry",
                params={"p1": repr(entry)},
            )
        conflicted = path in taken.get(method, set())
        if conflicted and strategy == "skip":
            apis_skipped += 1
            continue
        just_overwritten = False
        if conflicted and strategy == "overwrite":
            old = existing_by_key.get((method, path))
            if old is not None:
                old_ex = (
                    (await session.execute(
                        select(ApiExample).where(ApiExample.api_id == old.id)
                    ))
                    .scalars()
                    .all()
                )
                await write_audit(
                    session,
                    project_id=project.id,
                    user=current_user,
                    action="update",
                    resource_type="api",
                    resource_id=old.id,
                    resource_name=f"{method} {path}（导入覆盖）",
                    snapshot_before={
                        "name": old.name,
                        "examples": len(old_ex),
                    },
                    snapshot_after={
                        "name": entry.get("name"),
                        "examples": len(entry.get("examples") or []),
                    },
                )
                await lock_apis_for_delete(session, [old.id])
                # 评论要在模板删掉之前清（见 apis.py 同名注释：生产库零外键）
                await purge_comments_for_apis(session, [old.id])
                await session.execute(
                    delete(ApiExample).where(ApiExample.api_id == old.id)
                )
                # 导入覆盖会**新建**一个 Api 行（新 id，不复用 old.id，见下方
                # session.add(api)），所以 old 的 interface 变量若不在这里带走
                # 就成了孤儿 —— 与「覆盖即原位重建」的既有语义一致（examples
                # 同样是丢弃重建）。
                await purge_interface_variables_for_apis(session, [old.id])
                await session.execute(delete(Api).where(Api.id == old.id))
                await session.flush()
                del existing_by_key[(method, path)]
                # 旧 path 已释放：从 taken 摘掉，重建的 API 才能原位复用 path，
                # 否则 _pick_unique_path 会误判冲突改出 -copy 后缀
                taken.get(method, set()).discard(path)
                apis_overwritten += 1
                # 覆盖即原位重建：不再计入 apis_created，避免摘要双计数误导
                just_overwritten = True
        directory_id = await _ensure_directory(
            session,
            project.id,
            entry.get("directory_path") or "",
            dir_cache,
            dirs_created,
        )
        unique_path, renamed = _pick_unique_path(taken, method, path)
        if renamed:
            apis_renamed += 1
        # Api 级前后置（0037）：随包携带；形态非法直接 400（不绕过校验入库，
        # 否则运行时 500）；引用缺失的操作进 warnings（mock 会 *_failed）。
        api_pre_steps = _validate_api_steps(entry, method, path, "pre_steps")
        api_post_steps = _validate_api_steps(entry, method, path, "post_steps")
        # ⚠️ match_type 与 path 的**安全校验不能绕过**（第 19 轮审计 P3-4）：
        # 创建/更新接口走 Pydantic Literal + `validate_regex_path`，导入这条却直接
        # `entry.get(...)` 入库 —— 可以存进不可编译 / 会灾难性回溯的 regex path
        # （运行时被运行时闸拦成 404，不会 ReDoS，但"保存入口会拦"就不成立了）。
        if len(unique_path or "") > 255:
            # `Api.path` 是 String(255)：超长会在 flush 时抛 DB 错 → 裸 500
            # （第 20 轮审计 P3-2；创建/更新走 Pydantic max_length 会 422）。
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"接口 {method} 的 path 超过 255 字符（{len(unique_path)}）",
                key="errors.import.pathTooLong",
                params={"p1": str(method), "p2": str(len(unique_path))},
            )
        match_type = entry.get("match_type") or "exact"
        if match_type not in ("exact", "template", "contains", "regex"):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"接口 {method} {path} 的 match_type 非法：{match_type!r}",
                key="errors.import.badMatchType",
                params={"p1": str(method), "p2": str(path), "p3": repr(match_type)},
            )
        try:
            if match_type == "regex":
                # 第 27 轮 P1-3：`validate_regex_path` 内含试跑（~255ms/条），
                # 留在 loop 里时导入 2000 个 regex 接口 ≈ 9 分钟完全冻结。
                # 第 28 轮 C4：还要有**总量预算** —— 否则导入本身跑 8-13 分钟，
                # 前端 60s 超时、用户重试会再导入一份。
                if path_trial_budget[0] <= 0:
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        f"导入包内 regex 接口过多（超过 {_REGEX_PATH_TRIAL_BUDGET} 个），"
                        "请拆分导入",
                        key="errors.import.tooManyRegexApis",
                        params={"p1": str(_REGEX_PATH_TRIAL_BUDGET)},
                    )
                await asyncio.to_thread(validate_regex_path, unique_path)
                path_trial_budget[0] -= 1
            elif match_type == "template":
                validate_template_path(unique_path)
        except ValueError as e:
            # p3 是 `errors.import.badApi` 的英文位 `API {p1} {p2}: {p3}` 的原因段。
            # 取英文半的口径与 badStub 的 p4 共用（见 import_error_reason_en）。
            reason = import_error_reason_en(e)
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"接口 {method} {path}：{e}",
                key="errors.import.badApi",
                params={"p1": str(method), "p2": str(path), "p3": str(reason)},
            ) from e
        api = Api(
            project_id=project.id,
            directory_id=directory_id,
            method=method,
            path=unique_path,
            match_type=match_type,
            priority=int(entry.get("priority") or 0),
            name=entry.get("name"),
            description=entry.get("description"),
            sort_order=_safe_int(entry.get("sort_order"), "sort_order"),
            pre_steps=api_pre_steps,
            post_steps=api_post_steps,
        )
        session.add(api)
        await session.flush()
        if not just_overwritten:
            apis_created += 1

        for ex_raw in entry.get("examples") or []:
            if not isinstance(ex_raw, dict):
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "examples 元素必须是对象",
                    key="errors.import.exampleNotObject",
                )
            # 结构化校验：status_code/delay_strategy/response_format 等字段
            # 统一走 Pydantic（与创建接口同规则），非法值返回 400 并定位字段，
            # 而不是绕过校验直接入库后在运行时 500。
            try:
                ex_validated = ExampleImportBase(**ex_raw)
            except PydanticValidationError as e:
                loc = "; ".join(
                    f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                    for err in e.errors()[:5]
                )
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"example 「{ex_raw.get('name') or '默认响应'}」字段不合法：{loc}",
                    key="errors.import.badExampleField",
                    # 兜底名用中性值：params 会流到英文模板（`Invalid field in
                    # example “{p1}”`），原先兜底「默认响应」渲染出
                    # `Invalid field in example "默认响应"` —— 中文嵌在英文句子里。
                    # 导入文件缺 name 字段是常见形态，不是边角。
                    params={"p1": str(ex_raw.get('name') or 'untitled example'), "p2": str(loc)},
                )
            # matches 正则落库校验（与创建/更新接口同规则，R2 红队 D1）
            try:
                trial_budget[0] -= await asyncio.to_thread(
                    validate_match_regexes,
                    ex_validated.match_headers, ex_validated.match_query,
                    ex_validated.match_body, ex_validated.match_path_params,
                    where=f"导入响应「{ex_validated.name or default_stub_name}」",
                )
            except ValueError as e:
                raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
            if trial_budget[0] < 0:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"导入包内 matches 正则过多（超过 {_MATCH_TRIAL_BUDGET} 条），"
                    "请拆分导入",
                    key="errors.import.tooManyMatches",
                    params={"p1": str(_MATCH_TRIAL_BUDGET)},
                )
            ex = ApiExample(
                api_id=api.id,
                name=ex_validated.name or default_stub_name,
                match_headers=ex_validated.match_headers,
                match_query=ex_validated.match_query,
                match_body=ex_validated.match_body,
                match_mode=ex_validated.match_mode or "all",
                match_path_params=ex_validated.match_path_params,
                pre_steps=ex_validated.pre_steps,
                status_code=ex_validated.status_code,
                response_headers=ex_validated.response_headers,
                response_body=ex_validated.response_body,
                response_format=ex_validated.response_format,
                response_delay=ex_validated.response_delay,
                delay_strategy=ex_validated.delay_strategy,
                delay_min=ex_validated.delay_min,
                delay_max=ex_validated.delay_max,
                asset_delivery=ex_validated.asset_delivery,
                is_recorded=bool(ex_raw.get("is_recorded", False)),
                sort_order=_safe_int(ex_raw.get("sort_order"), "sort_order"),
                is_default=bool(ex_raw.get("is_default")),
            )
            from app.services.upstream_snapshots import (
                refs_for_save_template, refs_to_column,
            )

            # 2026-10-22 P3-1：导入与保存同口径 —— 扫描被预算截断时拒绝，
            # 不能把残缺引用写进列（列非 NULL 后运行时不再回退，引用永久丢）。
            try:
                _refs = await asyncio.to_thread(
                    refs_for_save_template,
                    ex.response_body, ex.response_headers, strict=True,
                )
            except ValueError as e:
                # ex 的"最近一次赋值"是 ApiExample(...)，params 棘轮的变量
                # 回看层只回看一层；这里换局部名，语义也更清楚（值完全一致）。
                stub_name = ex.name
                # 「是不是自动名」按导入语言判断（D21）；英文位统一给中性词，
                # 不把两种语言的默认名搬进英文模板。
                is_default_stub = stub_name == default_stub_name
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"接口 {method} {path} 的模板「{stub_name}」：{e}",
                    key="errors.import.badStub",
                    # 默认名在函数开头算好（default_stub_name）：params 的值表达式
                    # 里不出现 default_example_name —— 它同时 return 两种语言，
                    # 棘轮的"函数返回中文"索引按函数整体判断，写在比较或 IfExp 里
                    # 都会被当成"params 可能是中文"。
                    params={
                        "p1": str(method),
                        "p2": str(path),
                        # 与 badExampleField 的兜底同词（'untitled example'）。
                        # 自动名换中性英文；用户自己起的名字原样展示（旧版把条件
                        # 写反了：默认名反而是中文进了英文模板）。
                        # 外层 str(...) 是 test_error_contract 的硬性要求（params 值
                        # 必须包 str/repr，防对象塞进去在 json.dumps 处 500）。
                        "p3": str("untitled example" if is_default_stub else stub_name),
                        # p4 同 badApi 的 p3：validate 链的 ValueError 已双语化，
                        # 英文位用 `.en`。两个已知缺口：
                        # · I18nValueError 没有 `.en`（它的英文走前端目录键，
                        #   但 AppError 的 key 槽已被 errors.import.badStub 占用）
                        #   → 给中性英文兜底，别把中文原文搬进英文模板；
                        # · 其它 ValueError 没有 `.en` 的，str(e) 是 CPython
                        #   原文，本来就是英文。
                        "p4": str(import_error_reason_en(e)),
                    },
                ) from e
            ex.upstream_refs = refs_to_column(_refs)
            ex._upstream_refs_precomputed = True
            if ex.is_default:
                from app.services.example_defaults import clear_other_defaults

                # 导入包可含多个 is_default=True；与新建/录制同口径，后写入者
                # 成为唯一默认，避免多默认时旧行按 created_at 先赢。
                await clear_other_defaults(session, api.id, keep_id=None)
            session.add(ex)
            examples_created += 1
            # REQ-045：前置引用的操作在目标项目不存在 → 警告（模板会 pre_steps_failed）
            for st in ex_validated.pre_steps or []:
                oid = (st or {}).get("op_id")
                if oid and oid not in existing_ops:
                    warnings.append(
                        f"模板「{ex.name}」引用缺失的数据银行操作 op_id={oid}，请重绑"
                    )
        # Api 级前后置引用缺失同样警告（mock 会 pre/post_steps_failed）；
        # 注意放 example 循环外：无模板的接口也要告警，且只告警一次。
        for st in (api_pre_steps or []) + (api_post_steps or []):
            oid = (st or {}).get("op_id")
            if oid and oid not in existing_ops:
                warnings.append(
                    f"接口「{api.name or path}」引用缺失的数据银行操作 op_id={oid}，请重绑"
                )

    # REQ-045：导出包里的全局头回填（导出侧早已有 global_headers，导入侧一直丢弃）
    gh = data.get("global_headers")
    if isinstance(gh, dict):
        project.global_headers = gh

    await session.commit()

    return ImportSummary(
        directories_created=dirs_created[0],
        apis_created=apis_created,
        apis_renamed=apis_renamed,
        apis_skipped=apis_skipped,
        apis_overwritten=apis_overwritten,
        examples_created=examples_created,
        warnings=warnings,
    )


_OPENAPI_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")


def _sample_from_schema(schema: Any, depth: int = 0) -> Any:
    """从 OpenAPI schema 造一份样例 JSON（深度兜底防递归）。"""
    if not isinstance(schema, dict) or depth > 4:
        return None
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    t = schema.get("type")
    if t == "object" or ("properties" in schema and t is None):
        return {
            k: _sample_from_schema(v, depth + 1)
            for k, v in (schema.get("properties") or {}).items()
        }
    if t == "array":
        return [_sample_from_schema(schema.get("items") or {}, depth + 1)]
    if t == "string":
        return schema.get("format") == "date-time" and "2024-01-01T00:00:00Z" or "string"
    if t == "integer":
        return 1
    if t == "number":
        return 1.5
    if t == "boolean":
        return True
    return None


def openapi_to_native(spec: dict[str, Any], locale: str = "zh") -> dict[str, Any]:
    """OpenAPI 3 → 原生导入载荷（REQ-043）。

    - paths × method 展开为接口；含 {param} 即 template
    - 每个接口带一个默认模板：优先取首个 2xx JSON 的 example/schema 样例
    """
    if not isinstance(spec, dict):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "OpenAPI 内容必须是 JSON 对象",
            key="errors.openapi.notObject",
        )
    ver = str(spec.get("openapi") or "")
    if not ver.startswith("3."):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"仅支持 OpenAPI 3.x，收到 openapi={ver or '缺失'}",
            key="errors.openapi.badVersion",
            # 兜底用中性值：params 流到英文模板（`got openapi={p1}`），
            # 原先兜底「缺失」渲染出 `got openapi=缺失`。
            params={"p1": str(ver or 'missing')},
        )
    paths = spec.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "OpenAPI 缺少 paths 或为空",
            key="errors.openapi.noPaths",
        )
    apis: list[dict[str, Any]] = []
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(item, dict):
            continue
        for method in _OPENAPI_METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            body_sample: Any = {"ok": True}
            responses = op.get("responses") or {}
            for code in sorted(responses.keys()):
                if not str(code).startswith("2"):
                    continue
                content = (responses[code] or {}).get("content") or {}
                media = content.get("application/json") or next(iter(content.values()), None)
                if not isinstance(media, dict):
                    continue
                if "example" in media:
                    body_sample = media["example"]
                    break
                schema = (media.get("schema") or {})
                sample = _sample_from_schema(schema)
                body_sample = sample if sample is not None else body_sample
                break
            apis.append(
                {
                    "directory_path": "",
                    "method": method.upper(),
                    "path": path,
                    "match_type": "template" if "{" in path else "exact",
                    "priority": 0,
                    "name": op.get("operationId") or op.get("summary") or f"{method.upper()} {path}",
                    "description": op.get("description"),
                    "examples": [
                        {
                            # 走 default_example_name() 而不是裸字面量：默认名的
                            # 语言归属只有一处真源（i18n.py）。locale 由前端按
                            # **界面语言**传入（2026-10-31 D21；不能用 Accept-Language，
                            # 浏览器语言 ≠ 界面语言）。写入后即用户数据，之后改名不再
                            # 受此影响。
                            "name": default_example_name(locale),
                            "status_code": 200,
                            "is_default": True,
                            "response_body": body_sample
                            if isinstance(body_sample, str)
                            else json.dumps(body_sample, ensure_ascii=False),
                            "response_headers": {"Content-Type": "application/json"},
                        }
                    ],
                }
            )
    if not apis:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "OpenAPI 中没有可导入的接口",
            key="errors.openapi.noOperations",
        )
    return {"schema_version": 1, "directories": [], "apis": apis}


class OpenApiImportRequest(BaseModel):
    spec: dict[str, Any]
    conflict_strategy: str = Field(default="rename", pattern="^(rename|skip|overwrite)$")
    # 同 ImportRequest.locale：默认示例名按界面语言取（2026-10-31 D21）
    locale: str = Field(default="zh", pattern="^(zh|en)$")


@router.post(
    "/projects/{project_id}/import-openapi",
    response_model=ImportSummary,
)
async def import_openapi(
    body: OpenApiImportRequest,
    auth: Annotated[tuple, Depends(require_token_or_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ImportSummary:
    """OpenAPI 3 导入：转原生载荷后走同一执行内核（含冲突策略与审计）。"""
    project, actor, scopes = auth
    if "write" not in scopes:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "该 Token 为只读，不可导入",
            key="errors.import.readOnlyToken",
        )
    data = openapi_to_native(body.spec, locale=body.locale)
    _validate_payload(data)
    return await _execute_import(
        session, project, actor, data, body.conflict_strategy or "rename",
        locale=body.locale,
    )
