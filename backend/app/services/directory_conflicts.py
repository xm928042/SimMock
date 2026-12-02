"""目录唯一索引冲突的窄判据与统一错误。

只有 MySQL 1062 且错误信息点名本目录唯一索引时才映射为“同名目录”；
FK 1452、其它唯一键或无法判定索引名的 IntegrityError 一律继续上抛，
不能把它们误报成 nameTaken。
"""
from __future__ import annotations

from sqlalchemy.exc import IntegrityError

from app.errors import AppError, ErrorCode

DIRECTORY_UNIQUE_INDEX = "uq_simmock_directories_project_parent_name"


def is_duplicate_directory_name(exc: IntegrityError) -> bool:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ())
    if not args or args[0] != 1062:
        return False
    detail = " ".join(str(arg) for arg in args[1:])
    return DIRECTORY_UNIQUE_INDEX in detail


def name_taken_error(name: str) -> AppError:
    return AppError(
        ErrorCode.CONFLICT,
        f"同级目录已存在同名 '{name}'",
        key="errors.directory.nameTaken",
        params={"p1": str(name)},
    )
