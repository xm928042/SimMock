"""数据银行变量的写入判据（单一真源）：scope↔api_id、槽位、值容量。

UI 路由（``routers/bank.py``）与 AI 助手 V2 工具（``bank_variable.*``）都从
**这里**过同一道闸。两处各写一份的后果不是文案漂移，而是 AI 能造出 UI 造
不出的脏行：``scope='global'`` 却占着某个 api 的槽位（``api_key`` 仍按
``api_id`` 计算）后，本项目的唯一约束与查重都看不见它，而接口删除清理只按
``api_id`` 走 —— 行会留在库里，任何按 api_id 的查询都可能把它当成"本项目的
某个接口"端出去。

只放纯判据；权限（项目成员/写权限）由调用方各自解析。
"""
from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import select

from app.models.bank_variable import BankVariable


class VariableSlotError(ValueError):
    """scope↔api_id 组合非法。``code`` 是稳定的机器可读标识。

    两个调用层各自映射成本层的错误类型（路由 → AppError 带 i18n 键，
    AI 工具 → WorkflowError 带步骤错误码）；判据本身只此一份。
    """

    def __init__(self, code: str, **params: object) -> None:
        self.code = code
        self.params = params
        super().__init__(code)


async def require_project_api(
    session: Any, project_id: int, api_id: int,
) -> None:
    """接口级变量引用的 api 必须属于本项目（不存在与跨项目同一结论）。"""
    from app.models.api import Api

    api = await session.get(Api, api_id)
    if api is None or api.project_id != project_id:
        raise VariableSlotError("api_not_in_project", api_id=api_id)


async def validate_create_slot(
    session: Any, project_id: int, scope: str, api_id: int | None,
) -> tuple[str, int | None]:
    """新建时的 scope↔api_id 一致性，返回归一后的 (scope, api_id)。"""
    if scope == "interface":
        if api_id is None:
            raise VariableSlotError("interface_needs_api")
        await require_project_api(session, project_id, api_id)
        return scope, api_id
    if api_id is not None:
        raise VariableSlotError("scope_rejects_api", api_id=api_id)
    return "global", None


def resolve_update_slot(
    current_scope: str, current_api_id: int | None,
    changes: Mapping[str, Any],
) -> tuple[str, int | None]:
    """编辑时的目标槽位（与 ``routers/bank.py::update_variable`` 逐条同源）。

    - 显式传了 api_id 就听它的；
    - 没传 api_id 且降级成 global → 自动清空槽位（否则留下「global 却占着
      接口槽位」的脏行）；
    - global 仍带 api_id → 非法（用户表达的是"项目级还挂着接口"，矛盾）。
    """
    new_scope = changes.get("scope") or current_scope
    if "api_id" in changes:
        new_api_id = changes["api_id"]
    elif new_scope == "global":
        new_api_id = None
    else:
        new_api_id = current_api_id
    if new_scope == "global" and new_api_id is not None:
        raise VariableSlotError("scope_rejects_api", api_id=new_api_id)
    return new_scope, new_api_id


async def validate_update_slot(
    session: Any, project_id: int, scope: str, api_id: int | None,
) -> None:
    """编辑后目标槽位的归属校验（与 create 同一套）。"""
    if scope == "interface":
        if api_id is None:
            raise VariableSlotError("interface_needs_api")
        await require_project_api(session, project_id, api_id)


async def find_slot_conflict(
    session: Any, project_id: int, api_id: int | None, name: str,
    *, exclude_id: int | None = None,
) -> int | None:
    """同槽同名查重。槽位判据用 ``api_key``（global→0，interface→api.id），
    与唯一约束 ``uq_bank_variables_project_api_name`` 逐字同源。"""
    query = select(BankVariable.id).where(
        BankVariable.project_id == project_id,
        BankVariable.api_key == (api_id or 0),
        BankVariable.name == name,
    )
    if exclude_id is not None:
        query = query.where(BankVariable.id != exclude_id)
    return (await session.execute(query)).scalar_one_or_none()
