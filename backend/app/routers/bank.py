"""数据银行路由：数据源 / 操作资产 / 变量（2026-08-29 数据银行 MVP）。

权限：数据源/操作/执行结果等含连接信息与 SQL/HTTP 正文的读接口走
require_member_strict（公开项目访客不可读）；纯统计读接口走 require_member；所有资源都限定在 URL 的项目内，
跨项目访问按 NOT_FOUND 处理（不泄露存在性）。
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathLexerError, JsonPathParserError
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    _can_write,
    get_current_user,
    require_member,
    require_member_only,
    require_member_strict,
)
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.models.bank_operation import BankOperation
from app.services.ai_chain_cleanup import purge_ai_conversations
from app.services.log_writer import redact_body
from app.utils.redact import redact_text, redact_url
from app.models.bank_variable import (
    SOURCE_MANUAL,
    VALUE_MAX_BYTES,
    VARIABLE_SOURCES,
    BankVariable,
    normalize_source,
    utf8_size,
    value_fits_column,
    value_size_facts,
    value_size_message,
)
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.schemas.bank import (
    DataSourceCreate,
    DataSourceRead,
    DataSourceUpdate,
    OperationCreate,
    OperationEditRead,
    OperationPage,
    OperationPreviewRequest,
    OperationRead,
    OperationRunResult,
    OperationUpdate,
    VariableCreate,
    VariableNameItem,
    VariableNamePage,
    VariablePage,
    VariableRead,
    VariableUpdate,
)
from app.services.mock_router import validate_capture_regexes, validate_capture_rules
from app.services.upstream_snapshots import (
    refs_for_save_sql,
    refs_to_column,
)
from app.services.project_var_writeback import (
    serialize_write_value,
    upsert_project_writes,
)
from app.services import off_loop
from app.services.regex_isolated import capture_skipped_count, request_budget
from app.services.secret_box import encrypt_secret
from app.services.step_runner import (
    apply_capture_regex,
    capture_values,
    check_datasource_configure_access,
    check_datasource_project_access,
    derive_count_sql,
    mask_step_value,
    missing_literal_hint,
    normalize_db_type,
    resolve_datasource,
    run_db_query,
    split_captures,
    sql_bind_placeholders,
    test_connection,
    validate_readonly_sql,
    validate_write_sql,
)
from app.utils.like import LIKE_ESCAPE, like_pattern
from app.utils.pagination import MAX_PAGE, page_offset

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
ProjectDep = Annotated[Project, Depends(require_member)]
ProjectViewDep = Annotated[Project, Depends(require_member_only)]
UserDep = Annotated[User, Depends(get_current_user)]
# 写操作守卫：公开项目访客不可过（读接口继续用 ProjectDep）
ProjectWriteDep = Annotated[Project, Depends(require_member_strict)]

# 变量列表的默认页长。前端 `api/bank.ts::PAGE_SIZE` 必须与它一致，
# 否则每页条数会错位（前端分页器按 20 一页切、后端按别的切）。
# page_size 的上界 200 由本端点自己的 `Query(le=200)` 负责 ——
# 那是接口契约的一部分（前端 page-sizes 的最大档），不由 pagination 模块替它决定。
_VAR_PAGE_SIZE = 20

# 操作列表的默认页长（2026-10-12 服务端分页）。与 `_VAR_PAGE_SIZE` 同值但
# **刻意不合并成一个常量**：两个端点各自是独立的接口契约，合并之后改一个
# 会静默改掉另一个（它们的前端分页器档位可以不同）。
_OP_PAGE_SIZE = 20


# ---------------------------------------------------------------------------
# 数据源
# ---------------------------------------------------------------------------


def _ds_read(ds: DataSource) -> DataSourceRead:
    return DataSourceRead(
        id=ds.id,
        name=ds.name,
        db_type=ds.db_type,
        host=ds.host,
        port=ds.port,
        database_name=ds.database_name,
        username=ds.username,
        description=ds.description,
        has_password=bool(ds.password_enc),
        preset_id=getattr(ds, "preset_id", None),
        follow_preset=getattr(ds, "follow_preset", False),
        is_enabled=getattr(ds, "is_enabled", True),
    )


async def _get_project_datasource(
    session: SessionDep, project: ProjectDep, ds_id: int
) -> DataSource:
    ds = (
        await session.execute(
            select(DataSource).where(
                DataSource.id == ds_id, DataSource.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"数据源 {ds_id} 不存在",
            key="errors.datasource.notFound",
            params={"p1": str(ds_id)},
        )
    return ds


# 系统跟随行只读（项目侧）：preset 非空且跟随为真；内容锁定，用量保留
FOLLOW_READONLY_MSG = "系统跟随行只读，请联系管理员"


def _is_follow_ds(ds: DataSource) -> bool:
    return getattr(ds, "preset_id", None) is not None and bool(
        getattr(ds, "follow_preset", False)
    )


@router.get("/projects/{project_id}/datasources", response_model=list[DataSourceRead])
async def list_datasources(project: ProjectViewDep, session: SessionDep):
    rows = (
        await session.execute(
            select(DataSource)
            .where(DataSource.project_id == project.id)
            .order_by(DataSource.id)
        )
    ).scalars().all()
    return [_ds_read(ds) for ds in rows]


@router.post("/projects/{project_id}/datasources", response_model=DataSourceRead, status_code=201)
async def create_datasource(
    project: ProjectWriteDep, session: SessionDep, payload: DataSourceCreate
):
    # db_type 白名单：未知类型 400 带可用列表（schema 层保持 str，Literal 会先 422）
    db_type = normalize_db_type(payload.db_type)
    # 授权模型（Q1）：preset_id 非空时必须有有效授权，否则 403
    preset_id = payload.preset_id
    if preset_id is not None:
        from app.models.datasource_preset import DataSourcePreset
        from app.models.preset_grant import DataSourcePresetGrant

        preset = (await session.execute(
            select(DataSourcePreset).where(DataSourcePreset.id == preset_id)
        )).scalar_one_or_none()
        if preset is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"数据源预设 {preset_id} 不存在",
                key="errors.datasourcePreset.notFound",
                params={"p1": str(preset_id)},
            )
        grant = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == preset_id,
                DataSourcePresetGrant.project_id == project.id,
                DataSourcePresetGrant.is_enabled.is_(True),
            )
        )).scalar_one_or_none()
        if grant is None or not preset.is_enabled:
            raise AppError(
                ErrorCode.FORBIDDEN,
                f"预设「{preset.name}」未授权或已禁用，请联系管理员",
                key="errors.datasource.presetUnauthorized",
                params={"p1": str(preset.name)},
            )
    ds = DataSource(
        project_id=project.id,
        name=payload.name,
        db_type=db_type,
        host=payload.host.strip(),
        port=payload.port,
        database_name=payload.database_name,
        username=payload.username,
        password_enc=encrypt_secret(payload.password or ""),  # 密文模式由 validator 解密回明文；双空在 schema 校验拦截
        description=payload.description,
        preset_id=preset_id,
        # Q2 默认跟随：有预设引用即活引用
        follow_preset=(payload.follow_preset
                       if payload.follow_preset is not None
                       else preset_id is not None),
        is_enabled=True,
    )
    session.add(ds)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "数据源保存失败：名称重复或字段不满足数据库约束",
            key="errors.datasource.saveFailed",
        ) from exc
    await session.refresh(ds)
    return _ds_read(ds)


@router.put("/projects/{project_id}/datasources/{ds_id}", response_model=DataSourceRead)
async def update_datasource(
    project: ProjectWriteDep, session: SessionDep, ds_id: int, payload: DataSourceUpdate
):
    """更新数据源：密码写一次——本接口拒绝密码字段（schema forbid，带则 422）；
    变更密码走"复制为模板"新建。

    系统跟随行（preset 非空且跟随为真）项目侧只读：仅允许 is_enabled，
    其它字段出现一律 400（用量保留：启用与默认可在项目侧调整）。
    快照行（preset 非空但跟随为假，revoke/删预设时生成）禁换 preset_id：
    换引用请新建数据源（防自锁：跟随转快照后改回跟随绕过只读守卫）。"""
    ds = await _get_project_datasource(session, project, ds_id)
    data = payload.model_dump(exclude_unset=True)
    if _is_follow_ds(ds):
        if any(k != "is_enabled" for k in data):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                FOLLOW_READONLY_MSG,
                key="errors.bankVar.systemFollowReadOnly",
            )
    elif (
        getattr(ds, "preset_id", None) is not None
        and "preset_id" in data
        and data["preset_id"] != ds.preset_id
    ):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "快照行不允许更换预设引用（preset_id 只读），如需跟随新预设请新建数据源",
            key="errors.bankVar.presetIdReadOnly",
        )
    if "db_type" in data:
        # 更新同走白名单（400 口径与建源一致）
        data["db_type"] = normalize_db_type(data["db_type"])
    for key, value in data.items():
        setattr(ds, key, value)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "数据源保存失败：名称重复或字段不满足数据库约束",
            key="errors.datasource.saveFailed",
        ) from exc
    await session.refresh(ds)
    return _ds_read(ds)


@router.delete("/projects/{project_id}/datasources/{ds_id}", status_code=204)
async def delete_datasource(
    project: ProjectWriteDep, session: SessionDep, ds_id: int
):
    ds = await _get_project_datasource(session, project, ds_id)
    if _is_follow_ds(ds):
        # 任务 4 自锁修复：放行跟随行删除——先转快照（follow_preset=False，
        # 复用 revoke_ds_grant 的 detach 语义）再删；删除本身即完成 detach。
        ds.follow_preset = False
    # 操作资产（bank_operations）的 datasource_id 是 ON DELETE SET NULL：
    # 生产库零外键（mockapi_schema.sql 不建 FK），DB 不兜底，必须显式置空 ——
    # 否则删数据源后操作行仍指向不存在的 ds_id，试运行会报"数据源不存在"
    # 这种看似数据坏了、实则是孤儿引用的错误。
    await session.execute(
        update(BankOperation)
        .where(BankOperation.datasource_id == ds.id)
        .values(datasource_id=None)
    )
    await session.delete(ds)
    await session.commit()


@router.post("/projects/{project_id}/datasources/{ds_id}/test")
async def test_datasource(
    project: ProjectWriteDep, session: SessionDep, ds_id: int,
    user: UserDep,   # 只用于登录校验（get_current_user），不参与授权判定
) -> dict[str, Any]:
    """测试已保存数据源的连通性（SELECT 1）。

    项目级授权：预设源要求预设启用 + 项目授权有效。**不查个人授权**——
    测试连接属于「项目成员都可以调」（用户规则 2026-09-30）；公开项目
    访客（非成员）不可探测已保存数据源的连通性，故用 ProjectWriteDep。
    跟随行按预设现行参数活读（密码仍本行）。"""
    ds = await _get_project_datasource(session, project, ds_id)
    await check_datasource_project_access(session, project, ds)
    eff = await resolve_datasource(session, ds)
    return await test_connection(eff)


# ---------------------------------------------------------------------------
# 操作资产
# ---------------------------------------------------------------------------


def _validate_operation_payload(
    op_type: str,
    datasource_id: int | None,
    sql_text: str | None,
    http_url: str | None,
    is_write: bool = False,
) -> None:
    if op_type == "db_query":
        if datasource_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "db_query 操作必须选择数据银行中的数据源",
                key="errors.bankOp.dbQueryNeedsBankDatasource",
            )
        if not sql_text:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "db_query 操作必须提供 SQL",
                key="errors.bankOp.dbQueryNeedsSql",
            )
        if is_write:
            validate_write_sql(sql_text)
        else:
            validate_readonly_sql(sql_text)
    elif op_type == "http_request":
        if not http_url:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "http_request 操作必须提供 http_url",
                key="errors.bankOp.httpNeedsUrl",
            )
    else:  # pragma: no cover —— Literal 已挡
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"未知操作类型 {op_type!r}",
            key="errors.bankOp.unknownType",
            params={"p1": repr(op_type)},
        )


async def _reject_write_on_preset_source(
    session: SessionDep, project: ProjectDep, datasource_id: int | None,
    is_write: bool,
) -> None:
    """写守卫（任务 5）：is_write 操作仅允许自建源，preset 非空即 400。"""
    if not is_write or datasource_id is None:
        return
    ds = await _get_project_datasource(session, project, datasource_id)
    if ds.preset_id is not None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "写入操作仅允许自建源",
            key="errors.bankVar.writeOnlySelfBuilt",
        )


async def _get_project_operation(
    session: SessionDep, project: ProjectDep, op_id: int
) -> BankOperation:
    op = (
        await session.execute(
            select(BankOperation).where(
                BankOperation.id == op_id, BankOperation.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if op is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"操作 {op_id} 不存在",
            key="errors.bankOp.notFound",
            params={"p1": str(op_id)},
        )
    return op


@router.get(
    "/projects/{project_id}/bank-operations/{op_id}",
    response_model=OperationEditRead,
)
async def get_operation_for_edit(
    project: ProjectWriteDep, session: SessionDep, op_id: int,
):
    """单个操作的**未脱敏**读取，仅供编辑器回填。

    为什么挂 ``ProjectWriteDep``（而不是列表那个 ``ProjectViewDep``）：
    ``OperationRead`` 把所有 Header 值掩码成 ``***``，因为列表对项目成员
    （含 viewer）开放；公开项目访客已被 ``ProjectViewDep`` 挡在 403。
    而编辑器需要原文 —— 拿掩码值回填再保存，等于把用户所有密钥头静默写成
    ``***``（这个 bug 从 2026-08-29 躺到现在，无任何测试覆盖）。

    所以读列表仍掩码，编辑另开一个口并提到写权限：没有写权限的人本来也改不了，
    给他原文没有意义，只扩大泄露面。跨项目与不存在同返 404（复用
    ``_get_project_operation``，不区分 —— 区分开就是存在性探测口）。
    """
    return await _get_project_operation(session, project, op_id)


def _bank_body_content_type(op: BankOperation) -> str | None:
    """列表脱敏要按真实正文格式走结构化解析，不能一律当 text/plain。

    form_data 拿不到 boundary 时返回 None，由调用方整段掩码：MIME 允许
    boundary 前有 preamble，锚死行首会退回文本兜底，part 里的口令就漏了。
    """
    fmt = (op.http_body_format or "raw").lower()
    if fmt == "urlencoded":
        return "application/x-www-form-urlencoded"
    if fmt == "form_data":
        # MIME 允许 boundary 前有 preamble；取正文里出现 >=2 次的候选，
        # 避免把 preamble 的 "-- note" 当 boundary 导致 part 整段漏掩。
        body = op.http_body or ""
        for m in re.finditer(r"^--([^\r\n]+)", body, re.MULTILINE):
            cand = m.group(1).strip()
            if not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", cand):
                continue
            if body.count("--" + cand) >= 2:
                return f"multipart/form-data; boundary={cand}"
        return None
    if fmt == "raw" and (op.http_raw_type or "json").lower() == "xml":
        return "application/xml"
    return "application/json"


def _operation_for_list(op: BankOperation) -> OperationRead:
    """列表对成员（含 viewer）开放，正文里的口令/签名 query 要同口径掩码。

    写接口与编辑详情仍返回原文：那里有写权限，拿掩码回填会把密钥写成 `***`。
    """
    item = OperationRead.model_validate(op)
    updates: dict[str, Any] = {}
    if item.http_body:
        ctype = _bank_body_content_type(op)
        updates["http_body"] = (
            "***" if ctype is None
            else redact_body(item.http_body, {"content-type": ctype})
        )
    if item.sql_text:
        updates["sql_text"] = redact_text(item.sql_text)
    if item.http_url:
        updates["http_url"] = redact_url(item.http_url)
    return item.model_copy(update=updates) if updates else item


@router.get("/projects/{project_id}/bank-operations", response_model=OperationPage)
async def list_operations(
    project: ProjectViewDep,
    session: SessionDep,
    page: int = Query(1, ge=1, le=MAX_PAGE, description="页码，从 1 开始"),
    page_size: int = Query(_OP_PAGE_SIZE, ge=1, le=200, description="每页条数"),
    keyword: str | None = Query(None, description="按名称/SQL/URL/备注模糊搜索"),
    # ⚠️ 用 Literal 而不是 str：非法值自动 422，且 OpenAPI 自文档化
    # （全仓既有约定，见 `routers/assets.py::list_assets` 的 kind）。
    op_type: Literal["db_query", "http_request"] | None = Query(
        None, description="按类型筛选；不传=全部"
    ),
):
    """操作列表：默认 20 条/页，支持关键字与类型筛选。

    实现与 `routers/assets.py::list_assets`、`list_variables` 同构 —— 那个
    docstring 是本仓分页端点的唯一真源，改一处就要看另一处。这里只记
    **本端点特有的**两条。

    ## 筛选为什么必须落在这一层（而不是前端过滤 rows）

    本端点 2026-10-12 之前返回**全量数组**、筛选由前端 computed 做。改成服务端
    分页后那条路就走不通了：先 count 再 offset/limit，前端过滤只能筛当前这
    20 条，`total` 仍是未筛前的数，翻页还会漏项 —— 用户搜一个确实存在的操作
    却看到空列表，还以为操作没了。所以 keyword / op_type 都进 where。

    ## `keyword` 命中四个字段，是 OR 不是 AND

    「搜一个词」在用户心里是「哪儿出现都算」，所以 name / sql_text / http_url /
    description 各自转义后 LIKE 再 `or_` 合并。**不能**先把四个字段拼成一串再
    匹配：那样 name=`user` + sql=`SELECT` 会被 haystack 里的空格变成跨字段
    通配符（"user select" 命中 name=user、sql=SELECT **另一列** 的行）。

    转义走全仓唯一一份的 `app/utils/like.py`（与 `list_assets`、
    `list_variables` 同一份，四处各写必然分叉）：用户搜 `%` 若不被转义就是
    `LIKE '%%%'` = 匹配全部行，而他以为搜的是一个百分号。

    排序保持 `id` 升序（改造前就是这个次序）。`id` 是唯一键，所以分页之间
    不会重复也不会漏行 —— 非唯一排序字段的分页是会抖的。
    """
    where = [BankOperation.project_id == project.id]
    if keyword and keyword.strip():
        # 四个字段各匹配一次（理由见 docstring：不能拼成一串再匹配）
        pat = like_pattern(keyword)
        where.append(or_(
            BankOperation.name.like(pat, escape=LIKE_ESCAPE),
            BankOperation.sql_text.like(pat, escape=LIKE_ESCAPE),
            BankOperation.http_url.like(pat, escape=LIKE_ESCAPE),
            BankOperation.description.like(pat, escape=LIKE_ESCAPE),
        ))
    if op_type is not None:
        where.append(BankOperation.op_type == op_type)
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(BankOperation).where(*where)
            )
        ).scalar()
        or 0
    )
    rows = (
        await session.execute(
            select(BankOperation)
            .where(*where)
            .order_by(BankOperation.id)
            .offset(page_offset(page, page_size))
            .limit(page_size)
        )
    ).scalars().all()
    return OperationPage(
        items=[_operation_for_list(op) for op in rows], total=total
    )


class BankUsageEntry(BaseModel):
    op_id: int
    used_by: list[dict[str, Any]] = Field(default_factory=list)


class BankUsage(BaseModel):
    operations: list[BankUsageEntry] = Field(default_factory=list)
    variables: list[dict[str, Any]] = Field(default_factory=list)


class JsonPathTestRequest(BaseModel):
    #: 样例上限 1MB（第 18 轮审计 P3-5）：`json.loads` + `jsonpath.find` 在
    #: **请求线程**里同步跑；`$..*` 递归对超大 JSON 会明显变慢。真实样例是几百字节。
    sample: str = Field(max_length=1_000_000, description="样例 JSON 文本")
    path: str = Field(min_length=1, max_length=2000,
                      description="JSONPath，如 $.rows[0].id")
    regex: str | None = Field(
        default=None, description="可选正则：对取到的字符串再抠一段，与捕获规则共用同一份实现"
    )


class JsonPathTestResult(BaseModel):
    values: list[Any] = Field(default_factory=list)
    # 零命中诊断（D5）：模式里有字面量在数据里根本不存在时点名它。
    # **默认 None 且响应里直接不出现这个键**（`response_model_exclude_none`）——
    # 存量测试断言的是 `r.json() == {"values": [...]}` 逐字相等，多一个
    # `"hint": null` 就是形状变更。诊断是「有话才说」，不是每次都占个位。
    hint: str | None = None


@router.post(
    "/projects/{project_id}/bank-jsonpath-test",
    response_model=JsonPathTestResult,
    response_model_exclude_none=True,
)
async def test_jsonpath(
    body: JsonPathTestRequest, project: ProjectDep, session: SessionDep
) -> JsonPathTestResult:
    """REQ-050：JSONPath 即时求值（捕获规则保存前验证）。"""
    import json as _json

    try:
        data = _json.loads(body.sample)
    except (ValueError, TypeError):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "样例不是合法 JSON",
            key="errors.bankOp.sampleNotJson",
        )
    try:
        expr = jsonpath_parse(body.path)
    except (JsonPathLexerError, JsonPathParserError, Exception):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"非法 JSONPath：{body.path}",
            key="errors.bankOp.badJsonPath",
            params={"p1": str(body.path)},
        )
    try:
        # ⚠️ 丢线程（第 25 轮"派生可执行物"排查）：JSONPath 也是用户输入派生的
        # 执行物 —— `$..*` 在 1MB 样例上会明显占 CPU。它不是正则（无回溯爆炸），
        # 但仍不该在事件循环里跑。
        values = await asyncio.to_thread(
            lambda: [m.value for m in expr.find(data)]
        )
    except Exception as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"求值失败：{e}",
            key="errors.bankOp.evalFailed",
            params={"p1": str(e)},
        )
    hint = None
    if body.regex:
        # 诊断要在**过滤之前**的原始值上判：字面量不在原值里，
        # 才可能是正则写错了；若拿过滤后的空列表判，判据就永远不成立。
        raw_values = values
        # 与 capture_values 共用 apply_capture_regex（体检→编译→匹配），
        # 两处各写一遍必然漂移；AppError 由全局异常处理转成对应响应码。
        # label="测试"：默认前缀 capture_rules[] 在此语境错位（用户只是在测
        # 变量，并没有在配捕获规则），规格 §8 要求文案面向用户。
        # 第 39 轮 P3-3：这条路径原来只靠中间件兜底，没有显式预算窗；
        # 且不在 AST 守卫的旧覆盖清单里（现在已纳入）。
        with request_budget():
            values = await off_loop.run(
                apply_capture_regex, values, body.regex, "", "测试"
            )
        if not values:
            hint = missing_literal_hint(body.regex, raw_values) or None
    return JsonPathTestResult(values=values, hint=hint)


@router.get("/projects/{project_id}/bank-usage", response_model=BankUsage)
async def bank_usage(project: ProjectDep, session: SessionDep) -> BankUsage:
    """REQ-049：操作被哪些模板前置引用 + 变量被哪些模板引用（爆炸半径可见）。

    操作：掃全项目模板的 pre_steps[*].op_id + Api 级 pre/post_steps[*].op_id；
    变量：模板正文包含 ${vars.<name>}。
    """
    from app.models.api import Api

    apis = (
        (await session.execute(select(Api).where(Api.project_id == project.id)))
        .scalars()
        .all()
    )
    api_ids = [a.id for a in apis]
    api_name = {a.id: (a.name or a.path) for a in apis}
    examples: list = []
    if api_ids:
        examples = (
            (await session.execute(select(ApiExample).where(ApiExample.api_id.in_(api_ids))))
            .scalars()
            .all()
        )
    op_use: dict[int, list] = {}
    var_use: dict[str, int] = {}
    # Api 级前后置引用（0037）：example_id 为空，name 标 api级以区分模板级
    for a in apis:
        for st in (a.pre_steps or []) + (a.post_steps or []):
            oid = (st or {}).get("op_id") if isinstance(st, dict) else None
            if oid:
                op_use.setdefault(oid, []).append({
                    "api_id": a.id,
                    "example_id": None,
                    "name": f"{api_name.get(a.id, '')}（api级）",
                })
    for ex in examples:
        for st in ex.pre_steps or []:
            oid = (st or {}).get("op_id") if isinstance(st, dict) else None
            if oid:
                op_use.setdefault(oid, []).append({
                    "api_id": ex.api_id,
                    "example_id": ex.id,
                    "name": f"{api_name.get(ex.api_id, '')} / {ex.name}",
                })
        body = ex.response_body or ""
        # 变量引用形态：${vars.global.X}（项目级）与 ${vars.interface.X}（接口级）。
        # 两者都是受支持的命名空间，漏掉任何一个都会让该形态的引用被记 0 次——
        # 那是会撒谎的统计。2026-10-13：project 已删除；2026-10-14：bank 改名
        # interface（硬切，不再计数也不再排除）——旧写法 `${vars.bank.X}` 现在
        # 既不增加变量计数、也不被当成命名空间排除（它只是一个不存在的名字）。
        for m in set(re.findall(
            r"\$\{vars\.(?:global|interface)\.([A-Za-z_][A-Za-z0-9_]*)", body
        )):
            var_use[m] = var_use.get(m, 0) + 1
        # 排除元组必须含 global/interface：它们是被上一行处理过的**命名空间**，
        # 漏了就会被这里当成「名为 global 的变量的引用」计数。
        for m in set(re.findall(r"\$\{vars\.([A-Za-z_][A-Za-z0-9_]*)(?:[.\[]|$)", body)):
            if m not in ("global", "interface"):
                var_use[m] = var_use.get(m, 0) + 1
    ops = (
        (await session.execute(
            select(BankOperation).where(BankOperation.project_id == project.id)))
        .scalars()
        .all()
    )
    variables = (
        (await session.execute(
            select(BankVariable).where(
                BankVariable.project_id == project.id,
                # 只出项目级（第四个读端，2026-10-14 一期返工）。上面 `var_use` 数的是
                # `${vars.global.X}` 的引用，接口级行进这张清单只会得到**恒为 0** 的
                # 「使用次数」——清单本身在说"这个变量没人用"，而它根本不在这个命名
                # 空间里，是句会误导人的统计。
                _project_scope_clause(),
            )))
        .scalars()
        .all()
    )
    return BankUsage(
        operations=[BankUsageEntry(op_id=o.id, used_by=op_use.get(o.id, [])) for o in ops],
        variables=[{"name": v.name, "used_by_count": var_use.get(v.name, 0)} for v in variables],
    )


@router.post("/projects/{project_id}/bank-operations", response_model=OperationRead, status_code=201)
async def create_operation(
    project: ProjectWriteDep, session: SessionDep, user: UserDep,
    payload: OperationCreate,
):
    """新建操作。

    **编辑闸（唯一查个人授权的地方，用户规则 2026-09-30）**：指向预设跟随源
    的操作，只有持有个人授权者才能建（admin/owner 短路）。调用与试运行侧
    已按规则不查个人级，所以「谁有权把这个项目配置指向某个预设」只剩这一问
    ——没它，一个无个人授权的普通成员就能建一条指向预设的操作，再经对所有人
    开放的 mock 调用把预设数据暴露出去。"""
    if getattr(payload, "capture_rules", None):
        try:
            # 第 48 轮 P2-1：JSONPath 此前没有保存期闸（只有正则有两道），
            # 补一道语法体检；与运行期同一个解析器，能过这里的一定跑得动。
            await asyncio.to_thread(
                validate_capture_rules, payload.capture_rules, "操作"
            )
            await asyncio.to_thread(
                validate_capture_regexes, payload.capture_rules, "操作"
            )
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    if payload.is_write is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "写入开关只接受 true 或 false",
            key="errors.bankVar.writeToDbNotBool",
        )
    _validate_operation_payload(
        payload.op_type, payload.datasource_id, payload.sql_text, payload.http_url,
        bool(payload.is_write),
    )
    if payload.op_type == "db_query" and payload.datasource_id is not None:
        ds = await _get_project_datasource(session, project, payload.datasource_id)
        await check_datasource_configure_access(session, project, ds, user)
        await _reject_write_on_preset_source(
            session, project, payload.datasource_id, bool(payload.is_write))
    op = BankOperation(
        project_id=project.id,
        **payload.model_dump(),
    )
    _refs = await asyncio.to_thread(refs_for_save_sql, op.sql_text)
    op.upstream_refs = refs_to_column(_refs)
    op._upstream_refs_precomputed = True
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return OperationRead.model_validate(op)


@router.put("/projects/{project_id}/bank-operations/{op_id}", response_model=OperationRead)
async def update_operation(
    project: ProjectWriteDep, session: SessionDep, user: UserDep,
    op_id: int, payload: OperationUpdate,
):
    """改操作。编辑闸语义与 create_operation 逐字一致（项目级 + 个人级）。"""
    op = await _get_project_operation(session, project, op_id)
    if getattr(payload, "capture_rules", None):
        try:
            # 与 create_operation 逐字一致（第 48 轮 P2-1）：JSONPath 也要过保存期闸。
            await asyncio.to_thread(
                validate_capture_rules, payload.capture_rules, "操作"
            )
            await asyncio.to_thread(
                validate_capture_regexes, payload.capture_rules, "操作"
            )
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    data = payload.model_dump(exclude_unset=True)
    if "is_write" in data and data["is_write"] is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "写入开关只接受 true 或 false",
            key="errors.bankVar.writeToDbNotBool",
        )
    # P2-6b：显式传 null 的 NOT NULL 列（timeout_ms/max_rows）直接 setattr 会 500；
    # 丢弃此类 null（= 不修改），与"缺省=不修改"语义一致
    for k in ("timeout_ms", "max_rows"):
        if data.get(k) is None and k in data:
            del data[k]
    merged_type = op.op_type
    merged_write = data.get("is_write", bool(op.is_write))
    _validate_operation_payload(
        merged_type,
        data.get("datasource_id", op.datasource_id),
        data.get("sql_text", op.sql_text),
        data.get("http_url", op.http_url),
        bool(merged_write),
    )
    # 编辑闸（用户规则 2026-09-30：只编辑和保存需要授权）。按**生效后**的数据源
    # 判 —— patch 没带 datasource_id 就沿用原绑定。只在「本次 patch 改了
    # datasource_id」才闸会留洞：改 SQL 同样是把预设数据经 mock 暴露出去的路子，
    # 那也是「改这个项目的配置」。
    # 这条判据是原归属 404 的**超集**：patch 显式带了非空 datasource_id 时
    # effective 必非空，故 cross-project id 依旧照旧 404，不泄露存在性。
    effective_ds_id = data.get("datasource_id", op.datasource_id)
    if effective_ds_id is not None:
        ds = await _get_project_datasource(session, project, effective_ds_id)
        await check_datasource_configure_access(session, project, ds, user)
    # 开关打开后（新建或本次 patch）且落到预设源 → 400（存量 UPDATE 切写同样拦截）
    await _reject_write_on_preset_source(
        session, project, data.get("datasource_id", op.datasource_id),
        bool(merged_write) and merged_type == "db_query")
    for key, value in data.items():
        setattr(op, key, value)
    # 只有 SQL 真变化才重算；改名等无关更新不扫描、不回填存量 NULL
    if "sql_text" in data:
        _refs = await asyncio.to_thread(refs_for_save_sql, op.sql_text)
        op.upstream_refs = refs_to_column(_refs)
        op._upstream_refs_precomputed = True
    await session.commit()
    await session.refresh(op)
    return OperationRead.model_validate(op)


@router.delete("/projects/{project_id}/bank-operations/{op_id}", status_code=204)
async def delete_operation(project: ProjectWriteDep, session: SessionDep, op_id: int):
    op = await _get_project_operation(session, project, op_id)
    # 应用层级联：删操作同时删掉绑定到它的 AI **会话与消息**。
    #
    # 为什么要连消息一起显式删（2026-09-29 补）：模型上的 ondelete="CASCADE"
    # 只在**有 FK 的库**（alembic 迁移建的）里生效；`mockapi_schema.sql` 明写
    # 「本脚本不创建外键约束」（第 4 行），而 backend/.env 的默认库正是由该脚本
    # 建出来的 `mockapi` —— 那类库里 AIMessage 的行会**永久残留**且无界增长
    # （实测已攒下孤儿消息：conversation_id 指向已删会话）。
    # 两层并存不冲突：有 FK 的库删完消息后再删这批行是 0 行受影响，不报错。
    #
    # 只删挂在**这些会话**下的消息：先取会话 id，再按 conversation_id 删 ——
    # 不能反过来（按 op_id 关联查消息），那需要 JOIN。
    from app.models.ai_conversation import AIConversation

    conv_ids = list((await session.execute(
        select(AIConversation.id).where(
            AIConversation.op_id == op.id,
            AIConversation.project_id == project.id,
        )
    )).scalars().all())
    # 消息/能力授权/动作归属一并清（生产库零外键，见 ai_chain_cleanup）。
    # 这里按先查出的 id 删：删会话后谓词就查不到它们了。
    await purge_ai_conversations(session, conv_ids)
    await session.delete(op)
    await session.commit()


class OpRunRequest(BaseModel):
    """试运行的运行时上下文。**整个 body 可选**（缺省 = 与历史行为逐字一致）。"""

    # 与 bind_sql_params 的 ctx 同形（query/headers/body/path/method，可选
    # response），与 OpCountRequest.request_ctx 同一份约定。试运行没有天然
    # 请求，所以由调用方显式给出；缺省时含占位的操作直接 400（见 _require_binds）。
    request_ctx: dict[str, Any] | None = Field(
        default=None,
        description=("可选请求上下文，用于绑定 SQL 里的 :request.* / :response.* 占位；"
                     ":upstream.* 占位只能在 Mock 真实调用时绑定，试运行一律 400"),
    )
    # 调用方带来的 **api 上下文**（2026-10-14 二期）：带了它才写接口级变量。
    # 顶层、与 request_ctx 并列 —— 它描述的是"这次试运行代表哪个接口"，不是请求
    # 上下文的一部分（RequestCtx 里没有、也不该有 api/project 维度）。
    # 缺省 None = 降级预览（WorkbenchView 那条全局入口路径）：只写 global，
    # 绝不写 interface（滤除在 _write_project_vars，那里是硬约束的落点）。
    api_id: int | None = Field(
        default=None,
        description="当前接口 id；带了才写接口级变量，且必须属于本项目（否则 404）",
    )
    # 是否把 scope=global 的捕获写回 bank_variables（2026-10-12）。
    # **默认 false 且必须保持默认 false**：/run 另有 DataBankDrawer 的「运行」
    # 与 ExampleEditor 的「测试这一步」两个消费方，它们都只想看结果，不该
    # 顺手改掉项目级共享变量。只有 BankOpDialog 的「写入变量」（无接口上下文时渲染成「写入全局」）
    # 显式传 true —— 那一发是用户在已保存操作上主动点的，意图明确。
    write_project_vars: bool = Field(
        default=False,
        description="是否把 scope=global 的捕获写回全局变量（bank_variables）",
    )


# 上游响应占位的前缀（spec 2026-10-21 §2）。单独拎出来是因为它**永远**绑不上：
# 数据银行的试运行没有上游上下文，给 request_ctx 也没用 —— 所以文案必须与
# ":request.* 缺 request_ctx" 分开，否则用户会以为"补个参数就能跑"。
_UPSTREAM_BIND_PREFIX = ":upstream."


def _require_binds(sql: str, binds: dict[str, Any] | None) -> None:
    """SQL 里有没人绑定的 :request.* / :response.* 占位 → 400 点名缺哪个。

    上游响应占位（2026-10-21）单列一条文案：数据银行试运行没有上游上下文，
    `:upstream.api.12.body.x` 在 Mock 真实调用时才由 mock 引擎注入 binds。
    这里**即使给了 request_ctx 也拒**——request_ctx 里没有、也不该有上游快照
    （spec §2「数据银行试运行没有上游上下文」）。把它丢给驱动只会换一个
    语焉不详的语法错误（占位原样进 SQL）。

    预览（bank_op_count）与执行（run_operation）共用同一份检查、同一句文案：
    同一句 SQL 先过红框预览再执行，两处说辞一旦漂移，用户会以为红框里那个
    行数结论并不适用于真正执行。占位没人绑时原样发给驱动只会换一个语焉不详
    的语法错误，所以这里明确拒绝（比 500「执行失败」可操作得多）。

    位置承重：必须排在授权 403 / 写守卫 400 **之后**——未授权调用方不该从
    错误文案里读出"这条 SQL 缺哪个占位"（信息泄露）。
    test_count_preview_guards_precede_placeholder_400 与
    test_run_guards_precede_placeholder_400 分别钉住两端的次序。
    """
    pending = sql_bind_placeholders(sql)
    if not pending:
        return
    upstream = [p for p in pending if p.startswith(_UPSTREAM_BIND_PREFIX)]
    others = [p for p in pending if not p.startswith(_UPSTREAM_BIND_PREFIX)]
    if upstream:
        # 2026-10-29 审计 P0：原先这里 msg 拼完整句后无键抛出，英文界面稳定显示中文。
        # 相邻的 `if not binds` 分支一直有键（sqlBindingNeedsCtx），这里是漏挂。
        # 混合形态单独一个键：它要说清**两条**出路（上游占位只能真跑、其它占位要
        # request_ctx），并成一句会让用户以为补了 request_ctx 就能跑。
        if others:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"SQL 含上游响应占位（{'、'.join(upstream)}），"
                "上游响应只能在 Mock 真实调用时绑定；数据银行试运行没有上游上下文"
                f"；另有绑定占位（{'、'.join(others)}）"
                "需在 request_ctx 中提供请求上下文",
                key="errors.bankOp.sqlUpstreamAndBinding",
                params={
                    "p1": str('、'.join(upstream)),
                    "p2": str('、'.join(others)),
                },
            )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"SQL 含上游响应占位（{'、'.join(upstream)}），"
            "上游响应只能在 Mock 真实调用时绑定；数据银行试运行没有上游上下文",
            key="errors.bankOp.sqlUpstreamOnly",
            params={"p1": str('、'.join(upstream))},
        )
    if not binds:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"SQL 含绑定占位（{'、'.join(others)}），需在 request_ctx 中提供请求上下文",
            key="errors.bankOp.sqlBindingNeedsCtx",
            params={"p1": str('、'.join(others))},
        )


@router.post(
    "/projects/{project_id}/bank-operations/{op_id}/run",
    response_model=OperationRunResult,
)
async def run_operation(
    project: ProjectWriteDep, session: SessionDep, op_id: int,
    user: UserDep,   # 只用于登录校验，不参与授权判定
    body: OpRunRequest | None = None,
) -> OperationRunResult:
    """试运行操作：真实执行 + JSONPath 捕获。前端调试与 AI 校验共用。

    项目级授权：db_query 引用预设源时要求预设启用 + 项目授权有效
    （**不查个人授权** —— 试运行对项目成员开放，用户规则 2026-09-30）；
    公开项目访客（非成员）不可运行（run 会写项目变量/真实执行写操作）。
    跟随行按预设现行参数活读（密码仍本行）。
    写守卫：is_write 操作仅允许自建源，走写闸门真实执行（影响行数进 row_count）。

    绑定参数（2026-09-27）：body.request_ctx 可选，与 bank_op_count 同形
    （bind_sql_params 的 ctx）。此前 execute_operation 不收 binds，于是"按
    用户传来的参数筛选"这种形态——恰恰是最该被红框拦住的形态——在界面上
    完全无法试运行（预览 400、执行也 400，而界面里没有一处能填参数）。
    守卫次序：授权 403 → 写守卫 400 → 占位 400，与预览端逐项一致。
    http_request 分支不吃 ctx（HTTP 操作没有 :request.* 概念），故不检查。
    :upstream.* 占位（2026-10-21）在这里**永远** 400：试运行没有上游上下文，
    文案见 _require_binds（"只能在 Mock 真实调用时绑定"）。
    """
    from app.services.step_runner import execute_operation

    op = await _get_project_operation(session, project, op_id)
    # 调用方带来的 api 上下文（可选）：带了就写接口级变量，且必须属于本项目。
    # 归属校验放在这里 —— **数据源检查、写守卫、占位检查、真正执行之前**：api_id
    # 非法时这一发根本不该跑 SQL（跑完再 404 等于替一个非法引用白做了一次查询，
    # 写操作更糟）。判据复用 `_require_project_api`（与建/改变量同一句 404 文案，
    # 不存在与不属于本项目回同一句，不泄露"这个 id 在别处存在"）。
    api_id = getattr(body, "api_id", None)
    if api_id is not None:
        await _require_project_api(session, project, api_id)
    # 空 dict 与缺省同义：都不绑（与 bank_op_count 同一口径）
    binds = (body.request_ctx or None) if body is not None else None
    datasource = None
    if op.op_type == "db_query":
        if op.datasource_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "db_query 操作必须选择数据源",
                key="errors.bankOp.dbQueryNeedsDatasource",
            )
        datasource = await _get_project_datasource(session, project, op.datasource_id)
        await check_datasource_project_access(session, project, datasource)
        datasource = await resolve_datasource(session, datasource)
        # 写守卫上提到占位检查之前（与 bank_op_count 同序、同一句文案）：预设源上
        # 的写操作不该先让调用方看到"缺哪个占位"。execute_operation 内部还会
        # 再查一次（纵深防御，两处同一句文案，不改行为）。
        if bool(getattr(op, "is_write", False)) and getattr(
            datasource, "preset_id", None
        ) is not None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "写入操作仅允许自建源",
                key="errors.bankVar.writeOnlySelfBuilt",
            )
        _require_binds(op.sql_text or "", binds)
        result: Any = await execute_operation(op, datasource, binds)
    else:
        # 必须走 execute_operation，不能直接 run_http_request：后者收不到 session，
        # binary / form-data 的文件字段就取不到资产字节（0047）。直接调的那一版
        # 会把「配了文件」静默发成空 body —— 那是本次改造最容易漏的一处。
        result = await execute_operation(op, None, None, session=session)
    # 第 26 轮 P1-1：`regex_isolated` 把正则求值放进了子进程，但父进程的
    # `conn.poll` 仍是同步等待 —— 不丢线程就还是在事件循环里等。
    # 第 35 轮 P2：包上请求预算（JSONPath 命中值数无上限，原先线性叠加无界）。
    # 第 37 轮 F3：capture 与写回必须共用**同一个**请求窗口 —— 原来两段各自
    # 开 4s，/run 实测 8.6s（"请求级 4s"没兑现）。
    # 写回变量：两件事各由调用方决定（spec §5.2 的 4 路径矩阵）——
    #   ① api_id 非 None 才写接口级变量（带了 api 上下文 = 这个捕获有所属接口）；
    #   ② write_project_vars 才写全局变量（缺省 false，见 OpRunRequest 的说明）。
    # 两个开关**解耦**：DataBankDrawer「运行」与 ExampleEditor「测试这一步」只带
    # api_id，接口级变量照写而项目级共享变量一个都不动。
    write_global = bool(getattr(body, "write_project_vars", False))
    iface_written: dict[str, Any] = {}
    iface_skipped: list[dict[str, str]] = []
    written: dict[str, Any] = {}
    skipped_vars: list[dict[str, str]] = []
    with request_budget():
        # 第 46 轮 P2：一次 `split_captures` 同时供**响应**与**写回** ——
        # 原来先 `capture_values` 再让 `_write_project_vars` 内部再跑两次
        # `split_captures`；预算被第一次吃掉后，后两次全部短路 → 写回 0 条
        # （实测 path-only 200 条：第一捕获 52/200，写回 0/200）。
        _iface_bucket, _bank_bucket, _global_bucket = await off_loop.run(
            split_captures, op.capture_rules, result
        )
        # 第 47 轮 P2：响应 `capture` 必须包含**全部**规则的捕获（旧实现是
        # `capture_values(op.capture_rules)`）。只取 interface 桶会让 global
        # 规则的值从"运行"面板消失（写回仍正常，用户看到的是"无新增变量"）。
        # 第 48 轮 P3：合并必须保持**规则原始顺序**（后写覆盖），不能写成
        # `{**iface, **global}` —— 后者恒让 global 胜。实测反例（脚本
        # /tmp/audit48lead/repro_order.py）：global 在前 + interface 在后时，
        # 旧语义给 interface 值、合并式给 global 值；后写规则未命中（None）时
        # 旧语义给 None、合并式把已捕获值覆盖成 global 的值。
        _bucket_of_scope = {"interface": _iface_bucket, "global": _global_bucket}
        capture: dict[str, Any] = {}
        for _rule in op.capture_rules or []:
            if not isinstance(_rule, dict):
                continue
            # 口径与 `split_captures` **逐字一致**（`.get("scope","interface")`
            # 的键存在性判定）：显式 `scope: null` / `""` / 未知值在两个桶里都
            # 不存在。第 49 轮原先写成 `or "interface"`，会把脏 scope 规则映射到
            # interface 桶 —— **确实会借用同名变量的桶值**：3 条规则的最小反例
            # （interface 规则 + global 规则 + 同 var 的脏规则）里，脏规则把 global
            # 刚写入的值顶成 interface 值（第 50 轮审计 F 用 n=3 枚举证伪了第 49 轮
            # 「182 组差异 0」的结论；n≤2 才等价）。改为同口径判定（第 50 轮 P3-1）。
            _scope = _rule.get("scope", "interface")
            if _scope not in _bucket_of_scope:
                continue
            _var = _rule.get("var")
            if _var is None:
                continue
            _bucket = _bucket_of_scope[_scope]
            if str(_var) in _bucket:
                capture[str(_var)] = _bucket[str(_var)]
        if api_id is not None or write_global:
            iface_written, iface_skipped, written, skipped_vars = await _write_project_vars(
                session, project.id, op, result,
                api_id=api_id, write_global=write_global,
                buckets=(_iface_bucket, _global_bucket),
            )
        # 第 53 轮：在块**内**取。`RequestBudgetMiddleware` 给整个请求开了外层预算，
        # 所以块外读也能读到累计值（实测变异挪到块外，API 用例仍绿）；
        # 但直接调用（无中间件）时退出块会清空状态 —— 块内取在两种情况下都对。
        _capture_skipped = capture_skipped_count()
    return OperationRunResult(
        op_type=op.op_type, result=result, capture=capture,
        capture_skipped=_capture_skipped,
        written_vars=written, skipped_vars=skipped_vars,
        interface_written_vars=iface_written,
        interface_skipped_vars=iface_skipped,
    )


async def _write_project_vars(
    session, project_id: int, op, result: Any,
    *, api_id: int | None = None, write_global: bool = False,
    buckets: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]], dict[str, Any], list[dict[str, str]]]:
    """把捕获**按 scope** 写回 bank_variables，并回报成败（试运行专用）。

    返回 **4 元组** `(interface_written, interface_skipped, global_written,
    global_skipped)`。为什么是元组而不是 dict：键名会与响应字段名耦合（改一个要
    改两处），而且拆桶靠调用方手里的两桶成员判定就够 —— `upsert_project_writes`
    的 skipped 只回 `(name, value)`，**不带 scope**。

    ## 两个开关（spec §5.2 的 4 路径矩阵）

    - `api_id is not None` → 写接口级变量。**带了 api 上下文等价于"这个捕获有所属
      接口"**，所以不需要第二个开关。接口级写入与 `write_project_vars` **解耦**：
      「测试这一步」/ DataBankDrawer「运行」这两条路径只想看结果、不该动项目级
      共享变量，但接口级变量照写。
    - `write_global=True` → 写全局变量。缺省 False 且**必须保持缺省 False**：
      /run 的三个消费方里只有 BankOpDialog 的写入按钮显式要它。

    ## 🚨 `api_id is None` 时必须滤掉 interface 项（硬约束）

    2026-10-14 Task 4 复审提出、不遵守则接线即炸。interface 现在是**缺省 scope**
    （规则不写 scope 就是它），所以"操作里有 interface 规则 + 调用方没带 api
    上下文"是常见组合；不滤的话这些项会带着 `api_id=None` 走进
    `upsert_project_writes`，撞上它 Task 4 加的 loud 守卫（`scope='interface'`
    且 `api_id is None` → `ValueError`）→ `/run` 500。

    守卫本身**不许**放松：放松了接口级写入会静默命中并改写同名 global 行（值被
    换、source 被翻成"自动写入"）。要滤的是**调用侧** —— 只有这一侧知道"这次
    试运行有没有 api 上下文"。

    ## 与 mock 链路的差别**只在可见性**

    那条路把降级记进调用日志 steps_detail，这条路（试运行）不产生调用日志，所以
    把清单放进 /run 响应体的 `written_vars` / `interface_written_vars` 等字段。
    写回本身是同一套判据与 upsert（`app/services/project_var_writeback`），不另写
    一份。

    未写入目前只有一种原因：值超 `MAX_WRITE_VALUE_BYTES` 字节。理由文案与 mock
    链路的 steps_detail 逐字相同（同一个 `value_size_message`），两处不会说两种话。

    **零命中的规则（值 = None）既不在 written 也不在 skipped**：前者是谎报
    （它没写进去），后者会把原因说成"因值过大未写回"（spec §5.1 裁决 2：
    skipped 只有"值超限"一种原因）。看不见"没写"的那一项正是 spec 要的语义。
    """
    # split_captures 的第二个返回值与第一个同内容（内存桶 vs 落库桶），这里用
    # 不上 —— 故意不优化掉：口径必须与 mock 链路同源，自己过滤规则就是第二份真相。
    # 迁移 0051 已把存量 scope=project 逐行改名成 global。
    # 第 36 轮 P1：`split_captures` 内部跑两次 capture_values（interface + global），
    # 每条规则一次 regex_eval —— 实测 100 条规则 16.7s，且不在 run_operation 的
    # 预算窗口内（那处只包了 capture 本身）。
    if buckets is not None:
        # 第 46 轮 P2：调用方已经算过（同一个预算窗内），别再重算 ——
        # 重算会在预算耗尽后全部短路，导致"捕获到了但一个都不写回"。
        iface_values, global_values = buckets
    else:
        with request_budget():
            _, iface_values, global_values = await off_loop.run(
                split_captures, op.capture_rules, result
            )
    # 🚨 None **必须在这里滤掉**（spec §5.1 裁决 3 的第三处滤除点，2026-10-14 一期
    # 返工）：`split_captures`/`capture_values` 对**零命中**的规则给的是
    # `{name: None}`（不是"没有这一项"），下面组 writes 时不过滤就等于：一条语法
    # 写错、命中不了的规则，在用户点写入时把**同名既有值覆写成 NULL**，而且返回体
    # 把它报成 `written={'gtok': None}` ——「已写入」+ 值没了。
    # `writes` 的键就是变量名，所以同一次调用里同一个名字只能有一个 scope
    # （spec §5.1 裁决 1：后写覆盖先写）—— global 在后，同名跨 scope 时落 global。
    writes: dict[str, dict[str, Any]] = {}
    # 滤除点就在这两个 if 上：`api_id is None` 时 interface 桶整个不进 writes。
    if api_id is not None:
        writes.update({
            name: {"value": value, "scope": "interface"}
            for name, value in iface_values.items() if value is not None
        })
    if write_global:
        writes.update({
            name: {"value": value, "scope": "global"}
            for name, value in global_values.items() if value is not None
        })
    # 一个真捕获都没有（整条规则全零命中，或两个开关都没开）→ 无事可做，也不该
    # 报"写入了 0 个"。放在滤除**之后**判：`if not global_values` 那种写法会让
    # {name: None} 混进来白走一遍 upsert。
    if not writes:
        return {}, [], {}, []
    # 每条写入项的**实际** scope，拆 written/skipped 两桶都靠它：
    #  - skipped 不带 scope（upsert 只回 (name, value)）；
    #  - 同名跨 scope 时以**最后写入**的那个 scope 为准（上面后写覆盖先写），
    #    照原桶成员直接判会把一个名字同时报进两个桶，其中一个是谎报。
    scope_of = {name: item["scope"] for name, item in writes.items()}
    # 不传 source：2026-10-12 起 bank_variables.source 是受控枚举（手动/自动写入），
    # upsert_project_writes 一律写 SOURCE_AUTO，入参的 source 键没有读者。
    # "哪个操作改了这个变量"查调用日志 steps_detail，不塞在这张表里。
    skipped = await upsert_project_writes(session, project_id, writes, api_id=api_id)
    skipped_names = {name for name, _ in skipped}

    def _written(values: dict[str, Any], scope: str) -> dict[str, Any]:
        # `written` 也必须过同一道 None 滤除：它原先直接遍历原桶，被滤掉的零命中
        # 项会以 `None` 的值原样出现在"写入成功"清单里（上面那条覆写的同案犯）。
        return {
            name: serialize_write_value(value)
            for name, value in values.items()
            if value is not None and scope_of.get(name) == scope
            and name not in skipped_names
        }

    def _skipped_of(scope: str) -> list[dict[str, str]]:
        return [
            {"name": name, "reason": value_size_message(name, value, action="因值过大未写回")}
            for name, value in skipped
            if scope_of.get(name) == scope
        ]

    return (
        _written(iface_values, "interface"),
        _skipped_of("interface"),
        _written(global_values, "global"),
        _skipped_of("global"),
    )


class PreviewResult(OperationRunResult):
    """草稿试运行结果。写操作在确认前只带计数，不带 result。"""

    need_confirm: bool = False
    affected_rows: int | None = None
    count_unavailable: bool = False
    confirm_token: str | None = None


@router.post(
    "/projects/{project_id}/bank-operations/preview",
    response_model=PreviewResult,
)
async def preview_operation(
    project: ProjectWriteDep,   # ← require_member_strict，理由见 docstring
    session: SessionDep,
    user: UserDep,   # 只用于登录校验，不参与授权判定
    body: OperationPreviewRequest,
) -> PreviewResult:
    """草稿试运行：跑未保存的操作，不落库、不产生脏记录。

    权限用 ProjectWriteDep（require_member_strict）而非 ProjectDep：
    run_operation 的权限模型建立在「只能跑别人已审核过的操作」这个前提上，
    而 preview 跑的是**调用方自拟的 SQL** —— 前提不成立。再加上
    check_datasource_project_access 对自建源（preset_id is None）直接放行
    （step_runner.py 的 _load_gate_preset），用 ProjectDep 就等于给公开项目访客
    「对整个库结构做 ad-hoc 读」的能力（`SELECT password FROM users` 能过
    只读闸门）。run_operation 也已改为 ProjectWriteDep：它会写项目变量
    并可能真实执行写操作，公开访客不能借「试运行」绕过写守卫。

    守卫次序与 run_operation 逐项一致，且**授权必须在占位检查之前** ——
    见下面两处注释。
    """
    from app.services import confirm_token as _ct
    from app.services.step_runner import execute_operation, run_operation_fields

    op_fields = run_operation_fields(
        op_type=body.op_type,
        datasource_id=body.datasource_id,
        sql_text=body.sql_text,
        http_method=body.http_method,
        http_url=body.http_url,
        http_headers=body.http_headers,
        http_body=body.http_body,
        # 正文格式五列（0047）：草稿试运行必须带上，否则编辑器里配好的
        # form-data / binary 会按 raw 发出去（**静默发错 body**）。
        # （2026-10-14 三期 Task 11 订正：原还写「快照指纹也会与已存操作对不上」——
        #   配置指纹已随快照层（迁移 0052）整体删除。）
        http_body_format=body.http_body_format,
        http_raw_type=body.http_raw_type,
        http_urlencoded=body.http_urlencoded,
        http_form_data=body.http_form_data,
        timeout_ms=body.timeout_ms,
        max_rows=body.max_rows,
        is_write=body.is_write,
        op_name=body.op_name,
    )
    rules = [r.model_dump() for r in (body.capture_rules or [])]

    # 第 49 轮 P2：preview 也要有 JSONPath 保存期闸。schema 层只拦正则
    # （`CaptureRule._check_regex`），JSONPath 没有对等物 —— 于是非法路径的
    # 400 会落在下面 `execute_operation` **提交之后**（:1107 先执行、:1115 才
    # 捕获），也就是注释里自称已堵死的「数据已改、界面报错」形态：用户重试
    # `UPDATE ... SET n = n + 1` 就是第二次写入。放在任何计数/执行之前，
    # 与 create/update 同一道闸、同一句文案、同一套解析器。
    if getattr(body, "capture_rules", None):
        try:
            await asyncio.to_thread(
                validate_capture_rules, body.capture_rules, "操作"
            )
            # 第 53 轮：正则试跑闸**只对写预览生效**。
            # - 写的风险是"execute_operation 已提交、capture 才报错"（重试即二次
            #   写入），所以必须在执行前拦；代价实测 251–295ms/条、炸弹 2.0s
            #   （审计 L；此前的"毫秒级/≤0.5s"注释是错的）。
            # - 只读预览没有落库风险，运行期本就有 250ms 子进程硬超时兜底
            #   （炸弹规则 200 + capture:null，首次 ~460ms、之后黑名单 ~10ms）。
            #   对只读也拦会让**存量炸弹规则永久无法试运行**（审计 L 的 P2-2）。
            if body.is_write:
                await asyncio.to_thread(
                    validate_capture_regexes, body.capture_rules, "操作"
                )
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)

    # ================= 写操作：先计数，凭票才执行 =================
    # **守卫次序（位置承重）**：数据源缺失 → 归属 404 → 授权 403 → 预设源写守卫 400
    # ⚠️ 例外：capture 规则体检（上面那道闸）**排在这些之前** —— 它是 payload
    # 级校验，与正则的 schema 422（pydantic 解析 body 时就发生）同一层级；
    # 代价是「坏 JSONPath + 跨项目数据源」会先回 400 而不是 404（第 50 轮 P3-1，
    # 审计确认无信息泄露：rules 全来自请求体，不构成存在性 oracle）。
    # → 占位检查 400 → 票据。预设源写守卫**必须排在占位检查之前**：否则一个
    # 根本不允许写的源，会先回一句点名占位的 400（test_preview_write_guard_before_binds）。
    if body.op_type == "db_query" and body.is_write:
        if body.datasource_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "请先选择数据源",
                key="errors.bankOp.datasourceEmpty",
            )
        # 授权在占位检查之前（位置承重，见 _require_binds 的 docstring）
        ds = await _get_project_datasource(session, project, body.datasource_id)
        await check_datasource_project_access(session, project, ds)
        ds = await resolve_datasource(session, ds)
        if getattr(ds, "preset_id", None) is not None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "写入操作仅允许自建源",
                key="errors.bankVar.writeOnlySelfBuilt",
            )
        _require_binds(body.sql_text or "", body.request_ctx or None)

        # 票据必须同时绑 SQL 与**执行上下文**（数据源 + 绑定参数 + 写标志）。
        # 只绑 SQL 的话，红框在库A 数出 3 行、确认时切到库B —— 计数对象与
        # 写入对象不是同一个库，这正是最常见的误操作形态。调用方不可信
        # （前端能改、脚本能改、任何人能直接打 API），所以由服务端绑。
        if body.confirm_write and body.confirm_token:
            # 票据还要绑「红框上的影响行数」：预览后新增一行匹配数据，旧票
            # 只绑 SQL/数据源，确认时会把新行一起改掉——用户确认 1 行、实际
            # 改 2 行（审计 P0-2）。按与预览完全相同的口径重数一次，变了就
            # 让票据校验失败，要求重新预览。
            now_n: int | None = None
            try:
                count_sql, clamp = derive_count_sql(body.sql_text or "")
            except AppError:
                rows_digest = "rows:unknown"
            else:
                cnt = await run_db_query(
                    ds, count_sql, body.timeout_ms, 1,
                    body.request_ctx or None)
                cnt_rows = cnt.get("rows") or []
                now_n = int(list(cnt_rows[0].values())[0]) if cnt_rows else 0
                if clamp is not None:
                    now_n = min(now_n, clamp)
                rows_digest = f"rows:{now_n}"
            ok, why = await _ct.verify(
                session, body.confirm_token, body.sql_text or "",
                datasource_id=body.datasource_id,
                request_ctx=body.request_ctx or None,
                is_write=True,
                extra=rows_digest,
                # 行数变了要说行数（审计 P2-A）：票据里的 extra 不可反解，
                # 无法区分「行数变了」与「数据源变了」，文案两者都点到。
                # 计不了行数的分支（INSERT / 多表 UPDATE）没有 now_n，
                # 不能用 f-string 硬拼（否则正常确认在这里 500）。
                context_mismatch_message=(
                    f"影响行数、数据源或绑定参数已变更（当前 {now_n} 行），"
                    "请重新预览后确认"
                    if now_n is not None
                    else "数据源或绑定参数已变更，请重新预览后确认"
                ),
            )
            if not ok:
                raise AppError(
                    ErrorCode.CONFLICT,
                    f"确认失败：{why}",
                    key="errors.bankOp.confirmFailed",
                    params={"p1": str(why)},
                )
            result: Any = await execute_operation(
                op_fields, ds, body.request_ctx or None)
            # capture_values 在 execute_operation **之后** —— 顺序是承重的，
            # 不可"优化"成先捕获。写入已提交，捕获再报错就是「数据已改、
            # 界面报错」。所以坏正则在 schema 层（CaptureRule._check_regex
            # 同时查 ReDoS 与可编译性）就 422，压根走不到这里。
            # 运行期的「正则非法」400 仍保留：存量脏数据还会走到。
            with request_budget():
                capture = await off_loop.run(capture_values, result, rules)
                # 第 53 轮：块内取（无外层预算时退出块会清空；有中间件时两种取法等价）
                _capture_skipped = capture_skipped_count()
            return PreviewResult(
                op_type=body.op_type, result=result,
                capture=capture, capture_skipped=_capture_skipped,
                need_confirm=False)

        # 首次：只计数，绝不执行
        # try 只包 derive_count_sql 这一行 —— 它是「这条语句计不了行数」
        # （INSERT / 多表 UPDATE）的**唯一**合法来源。run_db_query 放在
        # try 之外：连接失败 / 超时 / SQL 错误必须原样 400 出去，
        # 否则用户看到「行数未知（该语句不支持行数预览，如 INSERT）」，
        # 真相却是「数据库连不上」—— 把排查方向引到完全错误的地方。
        try:
            count_sql, clamp = derive_count_sql(body.sql_text or "")
        except AppError:
            # INSERT / 多表 UPDATE 等语句计数不了。不能因此让整个 preview
            # 失败 —— 那等于草稿 INSERT 永远试运行不了。沿用 bankWriteGuard
            # 的「未知」红框文案。
            return PreviewResult(
                op_type=body.op_type, result=None, capture={},
                need_confirm=True, affected_rows=None, count_unavailable=True,
                confirm_token=_ct.issue(
                    body.sql_text or "", body.datasource_id,
                    body.request_ctx, True, extra="rows:unknown"),
            )
        cnt = await run_db_query(
            ds, count_sql, body.timeout_ms, 1, body.request_ctx or None)
        rows = cnt.get("rows") or []
        n = int(list(rows[0].values())[0]) if rows else 0
        if clamp is not None:
            n = min(n, clamp)
        return PreviewResult(
            op_type=body.op_type, result=None, capture={},
            need_confirm=True, affected_rows=n, count_unavailable=False,
            confirm_token=_ct.issue(
                body.sql_text or "", body.datasource_id,
                body.request_ctx, True, extra=f"rows:{n}"),
        )

    # ================= 只读 db / http：直接执行 =================
    datasource = None
    if body.op_type == "db_query":
        if body.datasource_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "请先选择数据源",
                key="errors.bankOp.datasourceEmpty",
            )
        if not body.sql_text or not body.sql_text.strip():
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "请先填写 SQL",
                key="errors.bankOp.sqlEmpty",
            )
        ds = await _get_project_datasource(session, project, body.datasource_id)
        # ↓ 授权在占位检查之前。bank.py:_require_binds 的 docstring 写着
        #   「位置承重：必须排在授权 403 / 写守卫 400 之后——未授权调用方不该
        #   从错误文案里读出'这条 SQL 缺哪个占位'（信息泄露）」。
        await check_datasource_project_access(session, project, ds)
        datasource = await resolve_datasource(session, ds)
        _require_binds(body.sql_text, body.request_ctx or None)
    else:
        if not body.http_url or not body.http_url.strip():
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "请先填写 URL",
                key="errors.bankOp.urlEmpty",
            )

    # session 必须传：binary / form-data 的文件字段要读资产字节（0047）。
    # 漏传的后果不是「按 raw 发」，而是 build_http_body_plan 里 AttributeError
    # 逃成 500 —— 编辑器里点「试运行」永远跑不了这两种格式，且报的是句废话。
    result = await execute_operation(
        op_fields, datasource, body.request_ctx or None, session=session)
    # 第 35 轮 P2：capture 也调 regex_eval（JSONPath 命中值数无上限），
    # 但没有请求预算 —— 实测 50 条不同炸弹 1.37s 且线性叠加。
    with request_budget():
        capture = await off_loop.run(capture_values, result, rules)
        # 第 53 轮：块内取（同上）
        _capture_skipped = capture_skipped_count()
    return PreviewResult(
        op_type=body.op_type, result=result, capture=capture,
        capture_skipped=_capture_skipped)


class OpCountRequest(BaseModel):
    op_id: int = Field(description="要预览行数的数据库查询操作 ID")
    # 与 bind_sql_params 的 ctx 同形（query/headers/body/path/method，可选 response）。
    # 预览不是真实调用、没有天然请求，所以由调用方显式给出；缺省时含占位的
    # 操作直接 400（见 bank_op_count），而不是把占位原样丢给驱动换语法错误。
    request_ctx: dict[str, Any] | None = Field(
        default=None,
        description=("可选请求上下文，用于绑定 SQL 里的 :request.* / :response.* 占位；"
                     ":upstream.* 占位只能在 Mock 真实调用时绑定，试运行一律 400"),
    )


class OpCountResult(BaseModel):
    count: int


@router.post("/projects/{project_id}/bank-op-count", response_model=OpCountResult)
async def bank_op_count(
    project: ProjectWriteDep, session: SessionDep, body: OpCountRequest,
    user: UserDep,   # 只用于登录校验，不参与授权判定
) -> OpCountResult:
    """行数预览：返回操作将读/写多少行，不真实改库。

    - 只读操作：SELECT 包一层 COUNT(*) 执行。
    - 写操作（UPDATE/DELETE）：按表名 + WHERE 派生 COUNT；无 WHERE 返回全表行数；
      INSERT 无条件可数，直接 400。
    守卫与写执行一致：项目级授权 403、预设源写预览 400、多语句 400。

    绑定参数（2026-09-27）：SQL 里的 :request.* / :response.* 占位由
    body.request_ctx 绑定后执行（驱动层转义）。此前不传 binds，占位原样
    进驱动 → 参数化写入的红框预览必失败——而那恰恰是最该被拦的形态。
    缺 request_ctx 而 SQL 含占位 → 400 点名缺哪个占位，不放占位进驱动。
    上游响应占位 :upstream.*（2026-10-21）在此**永远** 400（试运行无上游
    上下文），文案见 _require_binds —— 与"缺 request_ctx"分开说。
    """
    op = await _get_project_operation(session, project, body.op_id)
    if op.op_type != "db_query" or op.datasource_id is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "仅数据库查询操作支持行数预览",
            key="errors.bankOp.previewOnlyDbQuery",
        )
    ds = await _get_project_datasource(session, project, op.datasource_id)
    await check_datasource_project_access(session, project, ds)
    eff = await resolve_datasource(session, ds)
    if bool(getattr(op, "is_write", False)):
        if getattr(eff, "preset_id", None) is not None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "写入操作仅允许自建源",
                key="errors.bankVar.writeOnlySelfBuilt",
            )
        count_sql, clamp = derive_count_sql(op.sql_text or "")
    else:
        clean = validate_readonly_sql(op.sql_text or "")
        count_sql, clamp = (
            f"SELECT COUNT(*) AS _cnt FROM ({clean}) AS _preview_count", None)
    binds = body.request_ctx or None  # 空 dict 与缺省同义：都不绑
    # 闸门仍按剥离占位后的 SQL 判定（validate_readonly_sql 内先剥离），
    # _require_binds 只是提前拦住"没人绑的占位"，不参与也不放宽闸门。
    # 与 run_operation 共用同一份检查与同一句文案（位置承重见其 docstring）。
    #
    # ⚠️ count_sql 是**派生**的：UPDATE/DELETE 会丢掉 SET 子句，原 SQL 里的
    # :upstream.* 可能因此从预览视野里消失（预览照给行数、确认时才 400）。
    # 上游占位在试运行**永远**绑不上，所以对**原 SQL** 补一道同文案检查。
    # 只针对 upstream：对 request/response 补会改变既有"SET 里的占位不影响
    # 计数预览"的行为（既有测试钉着）。
    if any(
        p.startswith(_UPSTREAM_BIND_PREFIX)
        for p in sql_bind_placeholders(op.sql_text or "")
    ):
        _require_binds(op.sql_text or "", binds)
    _require_binds(count_sql, binds)
    result = await run_db_query(eff, count_sql, op.timeout_ms, 1, binds)
    rows = result.get("rows") or []
    count = int(list(rows[0].values())[0]) if rows else 0
    if clamp is not None:
        count = min(count, clamp)
    return OpCountResult(count=count)


# ---------------------------------------------------------------------------
# 变量
# ---------------------------------------------------------------------------


def _reject_oversize_value(name: str | None, value: str | None) -> None:
    """值按**字节**超 TEXT 列容量时抛 400，不让它走到 INSERT 变成 500。

    为什么不用 pydantic 的 ``max_length``：它按**字符**数判，而 TEXT 限的是
    **字节**（表是 utf8mb4：汉字 3 字节、emoji 4 字节）。按字符设上限对中文
    是一道假闸门 —— 实测 21846 个汉字（21846 字符 / 65538 字节）能过 60000
    字符的线，却在 insert 时抛 ``DataError(1406)``；而 DataError **不是**
    IntegrityError 的子类，原来只 ``except IntegrityError`` 拦不住，直接 500
    逃逸。所以这里按字节判，并且下面的 except 仍留一道 DataError 兜底
    （防将来列型/字符集变化或别的写入路径绕过这道检查）。

    判据走 :func:`value_fits_column`（内部 try 住 UnicodeEncodeError）：值里
    带孤立代理时 ``.encode("utf-8")`` 会抛，直接在判据里调就是**新增一个 500
    逃逸口**（实测这种 str 真能进到应用里，见该函数 docstring）。

    报错文案走共享的 :func:`value_size_message`（点名变量、字符数、字节数、
    上限，vendor-neutral，不透数据库原文）；前端 api/client.ts 的响应拦截器
    直出 ``message``，用户在表单里看到的就是这一句中文。
    """
    if value is not None and not value_fits_column(value):
        # 2026-10-29 审计 P0：这条原先无键，英文界面稳定显示中文。
        # 两个分支的**句子结构不同**（不只是数字不同）：孤立代理时 tail 是
        # 「请改成正常文本」而没有"超过上限 N 字节"，所以不能用一个键套两种形态
        # （实测把分支2 塞进同一个模板会渲染出「…孤立代理），超过单值上限 65535 字节」
        # 这种前半说"存不进"后半说"超上限"的自相矛盾句）。
        # ⚠️ params 传**数值**（字符数/字节数），不传 `value_size_facts()` 的中文整段：
        #    相邻的 `_store_refused_error` 就是整段传的，结果英文界面渲染出
        #    「the value is 有 70000 个字符、70000 字节」——中文嵌在英文句子里。
        #    整段传看着省事（一个参数覆盖两个分支），代价是英文不可读。
        chars = len(value)
        size = utf8_size(value)
        # params 里的变量名兜底用**中性值**，中文 message 里仍写「未命名」：
        # 两者是不同语言的同一含义，不能共用一个字面量。原先 params 也传「未命名」，
        # 英文模板 `The value of variable “{p1}” is too long` 渲染出 `"未命名"`。
        # 用法处仍写 str(name_key)：`test_error_contract.py` 要求每个 params 值的
        # **源码文本**以 str(/repr( 开头（它防的是把对象塞 params 导致 json.dumps
        # 500 逃逸）。这里包一层是冗余的，但比放宽那条守卫安全。
        name_key = str(name or 'unnamed variable')
        if size is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"变量「{name or '未命名'}」的值超长："
                f"值有 {chars} 个字符，其中含存不进数据库的字符"
                "（U+D800 一类的孤立代理），请改成正常文本",
                key="errors.bankVar.valueTooLongUnencodable",
                params={"p1": str(name_key), "p2": str(chars)},
            )
        raise AppError(
            ErrorCode.BAD_REQUEST,
            value_size_message(name or "未命名", value, action="的值超长"),
            key="errors.bankVar.valueTooLong",
            params={
                "p1": str(name_key),
                "p2": str(chars),
                "p3": str(size),
                "p4": str(VALUE_MAX_BYTES),
            },
        )


def _store_refused_error(name: str, value: str) -> AppError:
    """数据库拒收写入时的 400（DataError 兜底路径的文案）。

    与 :func:`_reject_oversize_value` **刻意用不同措辞**：走到这里说明我们自己的
    字节检查放行了、但数据库仍然拒收（列型/字符集变了、或别的列触发的），
    此时说「超过上限 65535 字节」是**撒谎**（值可能只有几十字节）。所以只陈述
    「没存进去」这个事实 + 当前值多大 + 上限是多少，不编造原因。
    """
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"变量「{name}」的值没能存进数据库：值{value_size_facts(value)}，"
        f"单值上限 {VALUE_MAX_BYTES} 字节",
        key="errors.bankVar.valueTooLarge",
        # p2/p3 传**数值**，不传 value_size_facts() 的中文整段。整段传时英文模板
        # `the value is {p2}` 渲染出「the value is 有 70000 个字符、70000 字节」
        # —— 中文嵌在英文句子里。与 _reject_oversize_value 同口径（那边早就改了）。
        params={"p1": str(name), "p2": str(len(value)), "p3": str(VALUE_MAX_BYTES)},
    )


@router.get("/projects/{project_id}/bank-variables/sources")
async def list_variable_sources(project: ProjectDep):
    """返回变量来源的**固定枚举**（手动 / 自动写入），与项目里有没有数据无关。

    2026-10-12 翻转：这个端点原先返回 `SELECT distinct source`（本项目实际出现
    过的写入来源），2026-10-11 的 UI 审计还把「必须动态取」记成已知取舍 #4。
    那条取舍的前提是「source 不是固定枚举」—— 而用户随后拍定把来源收窄成
    **分类**（`app/models/bank_variable.py` 顶部有完整理由），前提就没了：

    - 动态取法在项目没有接口写回的变量时，下拉只剩「手动」一项，筛选失效
      （用户 2026-10-12 实测报的就是这个）；
    - 有写回时下拉里出现的是**操作名**（「测试」「登录接口」），那不是分类。

    所以选项改成恒定两项，空库也返回两项。仍然由后端给而不是前端硬编码：
    枚举的唯一真相在模型层（`VARIABLE_SOURCES`），前端多一个消费者就多一处
    会漂的副本；`list_variables` 也只接受这两个值（别的 400），前端万一拿了
    过期标签会**当场报错**，而不是安静地筛出 0 条。
    """
    return {"items": list(VARIABLE_SOURCES)}


def _variable_read(var: BankVariable, api_name: str | None = None) -> VariableRead:
    """ORM 行 → 响应体，`source` 归一成枚举值、`api_name` 由调用方注入。

    `api_name` 为什么是**参数**而不是在这里查库：ORM 侧没有同名列（见
    `schemas/bank.py::VariableRead.api_name` 的注释），而本函数在**列表**路径上
    被逐行调用 —— 在里面各查一次 Api 就是 N+1。列表由 `list_variables` 的
    outerjoin 一次带出，单行出口（建/改）由 `_api_label_of` 补一次。

    为什么不在 schema 里做：`VariableRead` 是 `from_attributes=True` 的直翻，
    加归一就得给它挂 validator，而「库里存的可能是 2026-10-12 之前的操作名」
    这件事只有**变量这一条链路**知道（其它表也有 source 列，语义各不相同）。
    归一放在这里，读的人一眼能看到哪条出口做了归一。

    三处出口（列表 / 新建 / 编辑）都走它，否则列表页显示「自动写入」、
    编辑弹窗显示「测试」，同一行数据两个说法。
    """
    out = VariableRead.model_validate(var)
    out.source = normalize_source(var.source)
    if api_name is not None:
        out.api_name = api_name
    return out


async def _api_label_of(session, var: BankVariable) -> str | None:
    """接口级行 → 它所属接口的展示名（`name or path`，与 bank_usage 同口径）。

    单行出口（create/update）用：列表那条路走 outerjoin，不逐行查。
    global 行（api_id 为 NULL）直接 None，不发多余的查询。
    """
    if var.api_id is None:
        return None
    from app.models.api import Api

    api = await session.get(Api, var.api_id)
    if api is None:
        return None
    return api.name or api.path


def _project_scope_clause():
    """「这一行是**项目级**变量」的 WHERE 片段（读端共用，别再各写一份）。

    🚨 2026-10-14 一期返工：接口级行（`scope='interface'` + `api_id`）进表后，
    三个读端（`bank_usage` / `list_variables` / `list_variable_names`）原先只按
    `project_id` 查，于是**接口级行被当成项目级**端出去 ——
    一次 mock 请求写入 `('itok','interface',api=1)` 之后：

    - `${vars.global.` 的补全名册里出现 `itok`，用户照补全写下的
      `${vars.global.itok}` 在真实渲染里必 500/报未定义；
    - 项目变量页把它列出来并允许编辑（改的是**别的接口**的接口级值）；
    - 新建同名项目级变量被假 409 挡住（冲突来自那个接口级行）。

    判据取「声明的 scope 是 global」**或**「物理槽位是 api_key=0（api_id IS NULL）」
    的**并集**：两者分别由 `upsert_project_writes`（写 scope）与模型层唯一约束
    （槽位 = `COALESCE(api_id, 0)`）保证，正常数据下等价。用并集而不是交集，
    是因为漏掉一行**真**项目级变量的代价（变量页看不见、模板引用了却渲染未定义）
    远大于多列一行脏数据；脏数据那条则由 `create_variable` 的 scope↔api_id
    一致性校验挡在写入侧。

    ## 与**渲染期**读端口径不同 —— 故意的，别去"统一"（2026-10-14 二期门 P2-3）

    渲染期（`mock.py::_load_bank_vars`）与预览（`template_tools.py` 的两处读表）
    **只认 `api_id` 槽位**，不用这个并集。差异只在**脏行**（`scope='global'` 却带
    api_id，或反之）上显现：同一行会被这里判成项目级、被渲染期判成某接口的接口级。
    两族**都不是**脏数据的解法（解法在写入端，已落地），理由与失败代价的不对称
    写在 `mock.py::_load_bank_vars` 的同名小节里 —— 改任何一侧前先读那一节。
    """
    return or_(BankVariable.scope == "global", BankVariable.api_id.is_(None))


def _interface_scope_clause(api_id: int):
    """「这一行是**该接口**的接口级变量」的 WHERE 片段（与上面成对）。"""
    return and_(BankVariable.scope == "interface", BankVariable.api_id == api_id)


@router.get("/projects/{project_id}/bank-variables", response_model=VariablePage)
async def list_variables(
    project: ProjectViewDep,
    session: SessionDep,
    current_user: Annotated[User, Depends(get_current_user)],
    page: int = Query(1, ge=1, le=MAX_PAGE, description="页码，从 1 开始"),
    page_size: int = Query(_VAR_PAGE_SIZE, ge=1, le=200, description="每页条数"),
    keyword: str | None = Query(None, description="按变量名模糊搜索"),
    # ⚠️ 不用 Literal：那会先出 422，破坏既定的 400 口径（见 docstring 的「未知值
    # 400」一节与 tests/test_bank_variable_source.py 的钉断）。合法值靠 description
    # 告知 OpenAPI 消费方，不靠类型系统——这里的枚举真相在模型层 VARIABLE_SOURCES。
    source: str | None = Query(
        None,
        description="按来源精确筛选；不传=全部。仅接受：手动 / 自动写入，其它值 400",
    ),
    # ⚠️ 与 source 同款：不用 Literal（那会先出 422，破坏本文件统一的 400 口径）。
    # 缺省解析成 global 是 spec §6.2 写死的**硬契约**：ProjectVarsView、
    # AiAssistDrawer 预填、DataBankDrawer 全局 Tab 与 e2e global-vars-source
    # 都不传 scope，而它们要的全是项目级。
    scope: str | None = Query(
        None,
        description="按作用域筛选；不传=global（项目级）。仅接受 global / interface，"
                    "其它值 400；scope=interface 必须同时传 api_id",
    ),
    api_id: int | None = Query(
        None,
        description="接口 id；只在 scope=interface 时可用（缺了它接口级查询是 400，"
                    "而不是「返回全部接口的行」）",
    ),
    masked: bool = False,
):
    """变量列表：默认 20 条/页，支持按变量名模糊搜索、按来源精确筛选。

    项目成员权限（require_member，非成员 403）；掩码口径复用
    step_runner.mask_step_value（与 steps_detail 明细一致）。

    实现与 `routers/assets.py::list_assets` 同构，理由逐条抄在下面 ——
    那个 docstring 是这两处分页端点的唯一真源，改一处就要看另一处。

    ## 作用域：缺省 global，interface 必须点名 api_id（2026-10-14 一期返工）

    缺省**只出项目级**（判据见 `_project_scope_clause`）：这个端点的三个既有
    调用方（ProjectVarsView 两张表、AiAssistDrawer 预填、DataBankDrawer 全局
    Tab）要的都是项目级，接口级行混进来会让它们把**别的接口**的值当成项目变量
    展示、甚至当样例值发给 AI。

    `scope=interface` 时必须显式给 `api_id`，否则 **400**：接口级变量的身份是
    (api, name) 两元组，没给 api 就谈不上"这批是不是该接口的" —— 「返回空列表」
    与「返回全部接口的行」都是**答非所问**（前者在说"该接口没有"，后者把别人的
    值端出去），让实现者各自发明一种的坏处远大于一句明确的 400。
    同理，`api_id` 配到非 interface 的 scope 上也是 400：静默忽略一个筛选条件，
    用户会以为筛过了。

    ## 筛选为什么必须落在这一层（而不是前端过滤 rows）

    本端点是**服务端分页**：先 count 再 offset/limit。前端过滤只能筛当前这
    20 条，`total` 仍是未筛前的数，翻页还会漏项 —— 用户搜一个确实存在的
    变量名却看到空列表，还以为变量没了。所以 keyword 进 where。

    ## `page` 用 ge=1 而不是 max(page-1, 0)

    后者让 `page=0` / `page=-999` 静默返回第一页，是「答非所问」而不是报错。
    同理 `page_size=0` 也报错：它与「不分页」是两件事，后者本端点没提供。

    上界 `le=MAX_PAGE` 与下面 `page_offset()` 的夹逼是**两道互不依赖的防线**：
    越界 offset 不是「返回空集」而是 MySQL 1064 语法错（`LIMIT` 的 offset 是
    **无符号** BIGINT，`2**64` 就炸），而该异常是 `ProgrammingError`、不在
    `IntegrityError` 里 → 全仓只给 `AppError` 挂了 handler → **500 逃逸**。
    完整实测表见 `app/utils/pagination.py` 的模块 docstring。

    ## `keyword` 的 LIKE 必须转义

    `%` / `_` 是 LIKE 通配符。用户搜 `%` 若不转义就是 `LIKE '%%%'` = 匹配
    **全部行**，而他以为搜的是一个百分号。转义走全仓唯一一份的
    `app/utils/like.py`（与 `list_assets` 同一份，两处各写必然分叉）。

    ## `total` 是筛选后的总数

    与 `list_assets` 同一口径：`total` 驱动分页器，所以它必须是「当前条件下
    还剩多少条」而不是「全项目一共多少条」。不带 keyword 时两者相等，
    所以「默认第一页 total = 变量全量数」是特例而非另一套规则。

    ## `source` 只认两个枚举值，别的 400

    2026-10-12 起 source 是**受控枚举**（手动 / 自动写入）。传第三个值一律
    400，不静默返回空列表 —— 与上面 `page` 用 `ge=1` 是同一条立场：答非所问
    比报错更坏。用户点了一个筛选项却看到空列表，他分不清是「真没数据」还是
    「选项坏了」，而这两者的处置完全相反。

    等值口径（不是 LIKE）：分类是精确的一档，没有「模糊匹配来源」的需求。
    ⚠️ 空串必须 strip() 后判空 —— `source = ''` 一条都不返回，而用户看到的
    是「筛选条件没生效」。前端已经把空串转成 undefined，这里是第二道。
    """
    where = [BankVariable.project_id == project.id]
    if keyword and keyword.strip():
        where.append(BankVariable.name.like(like_pattern(keyword), escape=LIKE_ESCAPE))
    # 来源筛选：分类口径，见 docstring。⚠️ 「自动写入」判 `!= '手动'` 而**不是**
    # 等值 —— 库里还有 2026-10-12 之前写入的存量行，source 是操作名（如「测试」），
    # 按定义它们就是自动写入的。等值判会把它们漏掉，而读取层（_variable_read）
    # 又把它们显示成「自动写入」—— 显示说它算、筛选说它不算，是自相矛盾。
    if source and source.strip():
        want = source.strip()
        if want not in VARIABLE_SOURCES:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"来源筛选只支持 {' / '.join(VARIABLE_SOURCES)}，收到 {want!r}",
                key="errors.bankVar.badOriginFilter",
                params={"p1": str(' / '.join(VARIABLE_SOURCES)), "p2": repr(want)},
            )
        if want == SOURCE_MANUAL:
            where.append(BankVariable.source == SOURCE_MANUAL)
        else:
            where.append(BankVariable.source != SOURCE_MANUAL)
    # 作用域筛选（见 docstring 的「作用域」一节）。不传 scope = global，这是硬契约。
    want_scope = (scope or "global").strip() or "global"
    if want_scope not in ("global", "interface"):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"作用域筛选只支持 global / interface，收到 {want_scope!r}",
            key="errors.bankVar.badScopeFilter",
            params={"p1": repr(want_scope)},
        )
    if want_scope == "interface":
        if api_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "查询接口级变量必须显式传 api_id（scope=interface 不带 api_id 无处可查）",
                key="errors.bankVar.interfaceQueryNeedsApiId",
            )
        where.append(_interface_scope_clause(api_id))
    else:
        if api_id is not None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"api_id={api_id} 只在 scope=interface 时可用；查项目级变量不要传 api_id",
                key="errors.bankVar.apiIdOnlyForInterface",
                params={"p1": str(api_id)},
            )
        where.append(_project_scope_clause())
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(BankVariable).where(*where)
            )
        ).scalar()
        or 0
    )
    # interface 查询**一次 outerjoin 带出接口名**（`name or path`，与 bank_usage
    # 同口径）：列表逐行调 _variable_read，在它里面各查一次 Api 就是 N+1。
    # 为什么 outer 而不是 inner：api 被删时 interface 行由应用层级联清（见
    # models/bank_variable.py 顶部「故意不声明 ForeignKey」那段），真出现残留行
    # 也要照常列出来（名显示为空），而不是整行消失、用户以为变量丢了。
    api_label = None
    if want_scope == "interface":
        from app.models.api import Api

        pairs = (
            await session.execute(
                select(BankVariable, Api.name, Api.path)
                .outerjoin(Api, Api.id == BankVariable.api_id)
                .where(*where)
                .order_by(BankVariable.id)
                .offset(page_offset(page, page_size))
                .limit(page_size)
            )
        ).all()
        api_label = {v.id: (nm or pth) for v, nm, pth in pairs}
        rows = [v for v, _, _ in pairs]
    else:
        rows = (
            await session.execute(
                select(BankVariable)
                .where(*where)
                .order_by(BankVariable.id)
                .offset(page_offset(page, page_size))
                .limit(page_size)
            )
        ).scalars().all()
    # viewer / 公开项目访客只能看掩码值：masked 是客户端参数，服务端必须
    # 按角色兜底，否则省略 masked 就能读到捕获的上游 token。
    can_unmask = getattr(current_user, "is_admin", False) or await _can_write(
        session, project, current_user.id
    )
    out: list[VariableRead] = []
    for v in rows:
        vr = _variable_read(v, api_name=(api_label or {}).get(v.id))
        if masked or not can_unmask:
            vr.value = mask_step_value(v.value)
        out.append(vr)
    return VariablePage(items=out, total=total)


@router.get(
    "/projects/{project_id}/bank-variables/names", response_model=VariableNamePage
)
async def list_variable_names(project: ProjectDep, session: SessionDep):
    """本项目全局变量名册（**只含名字与说明，不含 value**）。

    服务对象是模板编辑器的自动补全：用户输入 ``${vars.global.`` 时联想变量名。
    与 ``list_variables`` 的差别只有两点，都是为这个用途服务的：

    - **不返回 value**（见 ``VariableNameItem`` 的 docstring）
    - **不分页**：``list_variables`` 的 ``page_size`` 上限 200，变量多的项目
      会被墙；补全要的是全集，墙掉的那批恰好是用户想引用的。

    权限与 ``list_variables`` 一致：项目成员（require_member，非成员 403）。

    ## 只出**项目级**（2026-10-14 一期返工，spec §6.2）

    这个名册的唯一消费者是 ``${vars.global.`` 的联想。接口级行混进来是**会撒谎**
    的补全：用户照它写下的 ``${vars.global.itok}`` 在真实渲染里取不到值（那个
    ``itok`` 挂在某个接口下），于是"补全教了、引擎不认"。接口级的联想走另一份
    名单（TemplateEditor 的 ``captureVars``），两条通道各管各的命名空间。

    ⚠️ 路由顺序：本端点必须注册在 ``/bank-variables/{var_id}``（PUT/DELETE）
    **之前**。FastAPI 按注册顺序匹配，`names` 会被 `{var_id}` 吃掉，
    而那条上只挂了 PUT/DELETE → 返回 405 Method Not Allowed 而不是本端点。
    """
    rows = (
        await session.execute(
            select(BankVariable)
            .where(
                BankVariable.project_id == project.id,
                _project_scope_clause(),
            )
            .order_by(BankVariable.name)
        )
    ).scalars().all()
    return VariableNamePage(
        items=[
            VariableNameItem(
                name=r.name,
                description=r.description,
                source=r.source,
                updated_at=r.updated_at,
            )
            for r in rows
        ]
    )


async def _require_project_api(session, project, api_id: int) -> None:
    """接口级变量的 api_id 必须指向**本项目**的接口，否则 404。

    「不存在」与「不属于本项目」**回同一句 404**，是刻意的：区分开等于把
    "这个 api_id 在别的项目里存在" 这条信息透给调用方，而它对调用方毫无用处
    （无论哪种，他都不能建这个变量）。与 ProjectDep 对非成员项目的 404 同款。

    为什么是 404 而不是 400：请求语法没毛病，是**被引用的资源**不在这个作用域里，
    与 ``update_variable`` 里「变量不存在」同码，前端一句「接口不存在或不属于
    本项目」就能同时覆盖两种情形。
    """
    from app.models.api import Api

    api = await session.get(Api, api_id)
    if api is None or api.project_id != project.id:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"接口 {api_id} 不存在或不属于本项目，无法挂接口级变量",
            key="errors.bankVar.apiForeign",
            params={"p1": str(api_id)},
        )


@router.post("/projects/{project_id}/bank-variables", response_model=VariableRead, status_code=201)
async def create_variable(
    project: ProjectWriteDep, session: SessionDep, payload: VariableCreate
):
    """新建变量。**查重按 (project_id, 槽位, name) 三元**，跨作用域同名合法。

    ## 为什么不能只按 (project_id, name) 查（2026-10-14 一期返工）

    那个写法在接口级行进表之后就**撒谎**了：某接口的接口级 ``itok`` 会让用户在
    项目变量页新建**同名项目级**变量时收到一句「已存在，请直接编辑」——而变量页
    上半条 ``itok`` 都看不见（列表只出项目级），用户拿着这句话无从下手。
    判据用 ``api_key``（= 模型层生成列 ``COALESCE(api_id, 0)``），与唯一约束
    ``uq_bank_variables_project_api_name`` 逐字同源：global 落 0 号槽、每个
    interface 落各自 api 的槽，同名才有得共存。

    ## scope ↔ api_id 一致性

    ``scope='interface'`` 必须带 ``api_id``、``scope='global'`` 必须不带，矛盾
    一律 400（spec §6.2）。这不是洁癖：``interface`` + ``api_id=NULL`` 会掉进
    ``api_key=0`` 的槽位 —— 既和同名项目级变量撞唯一约束（报出来的 409 还是
    刚才那种看不懂的假 409），又会被项目级读端（``_project_scope_clause`` 的
    并集判据）当成项目变量端出去。拦截点只在写入侧，读端不替脏数据擦屁股。

    ## 归属校验（2026-10-14 二期 Task 8）

    ``scope='interface'`` 时 api_id 指向的接口**必须属于本项目**（不存在或跨项目
    → 404）。一期审计实测过「跨项目 api_id 不构成越权**读**」（list_variables 的
    project_id 谓词先把它筛掉了），所以这条守的不是读、是**数据卫生**：跨项目的
    接口级行是一颗哑弹 —— 它的 api_key 落在**别的项目的** api 槽位上，本项目的
    唯一约束与查重都看不见它，而 ``cascade.purge_interface_variables_for_apis``
    删接口时又只按 api_id 清，行会留在库里，任何一次按 api_id 的查询都可能把它
    当成"本项目的某个接口"端出去。写入侧拦掉，脏数据就没有来源。

    读端 ``_project_scope_clause`` 用并集判据这件事与本条是**配套**的：并集让
    脏数据不会被误当项目级，本条让脏数据压根生不出来（见该函数 docstring 尾段）。
    """
    if payload.scope == "interface":
        if payload.api_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "接口级变量必须指定 api_id（缺了它会落进项目级的唯一槽位，"
                "既撞已有的同名项目级变量、又会被项目变量页当成项目级变量列出来）",
                key="errors.bankVar.interfaceNeedsApiId",
            )
        await _require_project_api(session, project, payload.api_id)
    elif payload.api_id is not None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"项目级变量不接受 api_id（收到 {payload.api_id}）；"
            "要建接口级变量请传 scope='interface'",
            key="errors.bankVar.projectScopeRejectsApiId",
            params={"p1": str(payload.api_id)},
        )
    exists = (
        await session.execute(
            select(BankVariable).where(
                BankVariable.project_id == project.id,
                # 槽位：global → 0，interface → 所属 api 的 id。见函数 docstring。
                BankVariable.api_key == (payload.api_id or 0),
                BankVariable.name == payload.name,
            )
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            f"变量 {payload.name!r} 已存在"
            f"（{'接口级' if payload.scope == 'interface' else '项目级'}），请直接编辑",
            key="errors.bankVar.exists",
            params={"p1": repr(payload.name), "p2": str(payload.scope)},
        )
    _reject_oversize_value(payload.name, payload.value)
    var = BankVariable(project_id=project.id, **payload.model_dump())
    session.add(var)
    try:
        await session.commit()
    except IntegrityError:
        # 并发同名创建的兜底（0014 唯一约束）
        await session.rollback()
        raise AppError(
            ErrorCode.CONFLICT,
            f"变量 {payload.name!r} 已存在"
            f"（{'接口级' if payload.scope == 'interface' else '项目级'}），请直接编辑",
            key="errors.bankVar.exists",
            params={"p1": repr(payload.name), "p2": str(payload.scope)},
        )
    except DataError:
        # 列装不下（实测驱动抛的是 DataError(1406)，不是 IntegrityError ——
        # 不接就是 500 逃逸）。上面的 _reject_oversize_value 已拦掉常规路径，
        # 这里是第二道：任何绕过它的写入也不逃逸。
        await session.rollback()
        raise _store_refused_error(payload.name, payload.value or "")
    await session.refresh(var)
    return _variable_read(var, api_name=await _api_label_of(session, var))


@router.put("/projects/{project_id}/bank-variables/{var_id}", response_model=VariableRead)
async def update_variable(
    project: ProjectWriteDep, session: SessionDep, var_id: int, payload: VariableUpdate
):
    """编辑变量。**scope ↔ api_id 的允许集合与 create 逐条同源**（spec §6.2）。

    ## 为什么不能再盲 setattr（2026-10-14 二期 Task 8）

    改之前这里是 `for k, v in payload.model_dump(exclude_unset=True): setattr(...)`：
    它信任 payload 里的 scope/api_id 组合一定自洽，于是三条路都能造出脏行 ——
    给项目级变量挂 api_id、把接口级变量降级成 global 却留着 api_id（= global 行
    占着某个 api 的槽位）、改绑到**别的项目**的 api。这三条与 create 侧刚堵上的
    是同一批洞，从后门进来同样要拦。

    ## 允许集合（与 create 对称）

    - interface → interface：改绑同项目另一接口（``api_id``）合法；改绑别的项目 → 404
    - interface → global：``scope='global'``，api_id **自动置空**（不置空就落回上面第二条脏行）
    - global → interface：``scope='interface'`` + ``api_id``，归属校验同 create
    - global → global：带 api_id → 400（与 create、与 list 的 400 同一口径）

    ## 显式同槽查重

    改之前靠 ``IntegrityError`` 兜底，那条路的文案是「变量名已存在，请换一个名称」
    —— 用户在接口变量页看到它，无从判断撞的是哪个接口下的同名。这里先查一次
    (project_id, 槽位, 名字)，报错带上 scope 与名字；IntegrityError 那段留着当
    并发兜底（两个请求同时改名到同一个新名字，查重都看不见对方）。
    """
    var = (
        await session.execute(
            select(BankVariable).where(
                BankVariable.id == var_id, BankVariable.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if var is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"变量 {var_id} 不存在",
            key="errors.bankVar.notFound",
            params={"p1": str(var_id)},
        )
    changes = payload.model_dump(exclude_unset=True)
    # 名字可能要改，报错用**生效后**的名字，用户才知道是哪个变量超了。
    # 先取出来（不要留到 except 里再读 var.name：rollback 会让对象过期，
    # 那时读属性会触发一次额外的刷新查询，而这次请求马上就要失败了）。
    effective_name = payload.name or var.name
    if "name" in changes and changes["name"] is None:
        # 显式 name=null 会被 NOT NULL 列拒绝并误报 409——转为 422
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "变量名不能为空",
            key="errors.bankVar.nameRequired",
        )
    _reject_oversize_value(effective_name, payload.value)

    # ---- scope ↔ api_id 一致性（与 create 同一套判据，见函数 docstring）----
    # 显式传 null 的 scope 当「没改」：schema 里它是 Optional，前端传全量表单时
    # 可能带一个 null 进来，把它当成「降级」是替用户做他没表达的决定。
    new_scope = changes.get("scope") or var.scope
    # 槽位解析：显式传了 api_id 就听它的；没传时**降级成 global 要自动清空**——
    # 否则「scope='global'」这一个字段的编辑会被 var 上残留的 api_id 判成 400
    # （用户表达的是"摘回项目级"，不是"项目级还挂着接口"），而放行则会留下
    # 一行占着接口槽位的 global 脏数据。两难的正解是这里把槽位一起搬回去。
    if "api_id" in changes:
        new_api_id = changes["api_id"]
    elif new_scope == "global":
        new_api_id = None
    else:
        new_api_id = var.api_id
    if new_scope == "interface":
        if new_api_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "接口级变量必须指定 api_id（缺了它会落进项目级的唯一槽位，"
                "既撞已有的同名项目级变量、又会被项目变量页当成项目级变量列出来）",
                key="errors.bankVar.interfaceNeedsApiId",
            )
        await _require_project_api(session, project, new_api_id)
    else:
        if new_api_id is not None:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"项目级变量不接受 api_id（收到 {new_api_id}）；"
                "要挂到接口下请传 scope='interface'",
                key="errors.bankVar.projectScopeRejectsApiIdAttach",
                params={"p1": str(new_api_id)},
            )
        # 降级成项目级必须**把槽位也搬回 0 号**：只改 scope 不改 api_id 会留下
        # 一行「global 却占着某接口槽位」的脏数据（api_key 仍按 api_id 算）。
        new_api_id = None
    dup = (
        await session.execute(
            select(BankVariable.id).where(
                BankVariable.project_id == project.id,
                BankVariable.api_key == (new_api_id or 0),
                BankVariable.name == effective_name,
                BankVariable.id != var.id,
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            f"变量 {effective_name!r} 已存在"
            f"（{'接口级' if new_scope == 'interface' else '项目级'}），请直接编辑",
            key="errors.bankVar.exists",
            params={"p1": repr(effective_name), "p2": str(new_scope)},
        )

    for key, value in changes.items():
        if key in ("scope", "api_id"):
            continue
        setattr(var, key, value)
    var.scope = new_scope
    var.api_id = new_api_id
    try:
        await session.commit()
    except IntegrityError:
        # 改名撞上已有名（0014 唯一约束）——与 create 的 409 对称
        await session.rollback()
        raise AppError(
            ErrorCode.CONFLICT,
            "变量名已存在，请换一个名称",
            key="errors.bankVar.nameTaken",
        )
    except DataError:
        # 同 create：数据库拒收写入 → 中文 400，不 500 逃逸
        await session.rollback()
        raise _store_refused_error(effective_name, payload.value or "")
    await session.refresh(var)
    return _variable_read(var, api_name=await _api_label_of(session, var))


class BankVariableBatchDeleteIn(BaseModel):
    """批量删除变量。"""

    ids: list[int] = Field(..., min_length=1, max_length=200)


class BankVariableBatchDeleteOut(BaseModel):
    deleted: list[int]
    failed: list[dict[str, int | str]]


@router.post(
    "/projects/{project_id}/bank-variables/batch-delete",
    response_model=BankVariableBatchDeleteOut,
)
async def batch_delete_variables(
    project: ProjectWriteDep, session: SessionDep, payload: BankVariableBatchDeleteIn
):
    """批量删除变量：逐条删、逐条记账，不做整批原子。

    变量没有单删那样的引用判定（删除变量不影响任何模板 —— 模板引用的是
    `${vars.global.名}` 这个**名字**，渲染时找不到就留空，不会坏掉），
    所以这里唯一的失败原因是「不存在 / 已被别人删掉」。仍然逐条记账而不是
    整批原子：并发下有人删掉了其中一条，整批回滚会让用户以为一条都没删。
    """
    deleted: list[int] = []
    failed: list[dict[str, int | str]] = []

    for var_id in payload.ids:
        var = (
            await session.execute(
                select(BankVariable).where(
                    BankVariable.id == var_id, BankVariable.project_id == project.id
                )
            )
        ).scalar_one_or_none()
        if var is None:
            # ⚠️ 2026-10-30 i18n：reason 中文原文保留（ProjectVarsView 把它拼进
            #   ElMessage.error，中文界面要看原文），同时给 reason_key 让英文界面
            #   能译。这里不是 AppError 通道，是 dict 直出，所以键随行内联。
            failed.append({"id": var_id, "reason": "变量不存在",
                           "reason_key": "errors.bankVar.notFoundShort"})
            continue
        await session.delete(var)
        await session.commit()
        deleted.append(var_id)

    return BankVariableBatchDeleteOut(deleted=deleted, failed=failed)


@router.delete("/projects/{project_id}/bank-variables/{var_id}", status_code=204)
async def delete_variable(project: ProjectWriteDep, session: SessionDep, var_id: int):
    var = (
        await session.execute(
            select(BankVariable).where(
                BankVariable.id == var_id, BankVariable.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if var is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"变量 {var_id} 不存在",
            key="errors.bankVar.notFound",
            params={"p1": str(var_id)},
        )
    await session.delete(var)
    await session.commit()
