"""数据银行操作的构造期校验（单一真源）。

UI 路由与 AI 助手 V2 工具都从**这里**过同一道闸：两处各写一份校验迟早
漂移——一处补了只读限制、另一处没补，AI 就能建出 UI 建不出的操作
（一条可写的 db_query 足以改库，这不是文案问题）。

只放「与落库无关」的纯校验；权限（项目/数据源/个人授权）由调用方按各自
的依赖注入解析后另行检查。
"""
from __future__ import annotations

import asyncio
from typing import Any

from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.services.mock_router import validate_capture_regexes, validate_capture_rules
from app.services.sql_vars import assert_refs_placement, mask_refs
from app.services.step_runner import (
    normalize_db_type,
    validate_readonly_sql,
    validate_redis_readonly_command,
    validate_write_sql,
)


def validate_operation_payload(
    op_type: str,
    datasource_id: int | None,
    sql_text: str | None,
    http_url: str | None,
    is_write: bool = False,
    *,
    db_type: str | None = None,
    allowed_db: str | None = None,
) -> None:
    """操作类型 ↔ 必填字段 ↔ SQL 只读性 / 安全边界。"""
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
        norm_db = normalize_db_type(db_type) if db_type is not None else None
        if norm_db == "redis":
            if is_write:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "redis 仅允许只读命令，写入操作已拒绝",
                    key="errors.step.redisReadOnly",
                )
            assert_refs_placement(sql_text)
            masked = mask_refs(sql_text, db_type="redis")
            validate_redis_readonly_command(masked)
            return
        # 变量引用保存期 lint必须排在两道 SQL 闸门**之前**：
        # ① `${vars.global.delete}` 这种关键字样引用，掩码成 token 后才不会被
        #    写关键字闸门误杀；② 引用在字面量/注释里的病灶先报——闸门的
        #    「未闭合/写关键字」文案会掩盖真病因。保存期只 lint 位置与表达式
        #    合法性、掩码 token，不解析值：`vars.interface.*` 不因缺 api 上下文
        #    被误拒（运行期 plan_sql_vars 点名）。
        assert_refs_placement(sql_text)
        masked = mask_refs(sql_text, db_type=norm_db)
        if is_write:
            validate_write_sql(masked, norm_db, allowed_db=allowed_db)
        else:
            validate_readonly_sql(masked, norm_db, allowed_db=allowed_db)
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


async def validate_capture_rules_payload(rules: Any) -> None:
    """捕获规则的 JSONPath / 正则语法体检（与运行期同一套解析器）。"""
    if not rules:
        return
    try:
        await asyncio.to_thread(validate_capture_rules, rules, "操作")
        await asyncio.to_thread(validate_capture_regexes, rules, "操作")
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
