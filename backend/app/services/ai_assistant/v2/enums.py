"""Shared enums for AI Assistant V2 capabilities and runtime effects.

Both ``ToolDefinition`` and the capability catalog import these aliases.  Keep
the runtime constants in sync with the Literal types: startup validation and
catalog validation use the tuples/frozensets below, so adding a value in only
one place is caught by tests instead of silently widening the contract.
"""

from __future__ import annotations

from typing import Literal

EffectClass = Literal[
    "none",
    "platform_db_write",
    "external_http",
    "external_sql_read",
    "external_sql_write",
    "file_write",
    "capture_writeback",
]

PermissionTier = Literal["auto", "per_action", "manual", "rejected"]

ImplementationStatus = Literal["implemented", "manual_only", "rejected"]

EFFECT_CLASSES: tuple[EffectClass, ...] = (
    "none",
    "platform_db_write",
    "external_http",
    "external_sql_read",
    "external_sql_write",
    "file_write",
    "capture_writeback",
)

PERMISSION_TIERS: tuple[PermissionTier, ...] = (
    "auto",
    "per_action",
    "manual",
    "rejected",
)

IMPLEMENTATION_STATUSES: tuple[ImplementationStatus, ...] = (
    "implemented",
    "manual_only",
    "rejected",
)

# Effects that cross the process boundary (or write files) must never be
# dispatched without an explicit per-action approval.  §6.5 hard constraint.
AUTO_FORBIDDEN_EFFECT_CLASSES: frozenset[EffectClass] = frozenset({
    "external_http",
    "external_sql_read",
    "external_sql_write",
    "file_write",
})

#: 需要 Effect Ledger（T1/T2 + 对账）的 effect_class。``platform_db_write``
#: 与 ``none`` 不入账本：前者与审核/步骤同一 DB 事务，commit 即成功、
#: rollback 即失败。
LEDGER_EFFECT_CLASSES: frozenset[EffectClass] = frozenset({
    "external_http",
    "external_sql_read",
    "external_sql_write",
    "file_write",
})

EffectState = Literal[
    "prepared",
    "dispatched",
    "succeeded",
    "failed_known",
    "ambiguous",
    "reconciled_succeeded",
    "reconciled_not_executed",
    "abandoned",
]

#: Effect 状态机的单一常量源。任何新增状态必须同时登记到这里，
#: 否则 ``_unconsumed_effect_ordinals`` 与恢复扫描会把它当未知值漏掉。
EFFECT_STATES: tuple[EffectState, ...] = (
    "prepared",
    "dispatched",
    "succeeded",
    "failed_known",
    "ambiguous",
    "reconciled_succeeded",
    "reconciled_not_executed",
    "abandoned",
)

#: 「已消费」= 已派发/结果未知/终态；只有 ``prepared`` 与「无行」算未消费。
CONSUMED_EFFECT_STATES: frozenset[EffectState] = frozenset(
    state for state in EFFECT_STATES if state != "prepared"
)

#: 终态：不再需要恢复扫描或对账。
TERMINAL_EFFECT_STATES: frozenset[EffectState] = frozenset({
    "succeeded",
    "failed_known",
    "reconciled_succeeded",
    "reconciled_not_executed",
    "abandoned",
})

#: ``confirm_retry.reason`` 与 effect 的 ``reconcile_kind`` 共用这一份常量源
#: 。两节的字面集合并不完全相同：§7.5 的 reason 含
#: ``reconcile_not_executed``（它本身也是 effect 终态），§7.3 的
#: reconcile_kind 用 ``unknown_result`` 表示超时未知。这里取并集作为唯一
#: 枚举源，再用下面的子集约束 effect 行能写哪些值——禁止两处各写一份。
ReconcileKind = Literal[
    "unknown_result", "abandoned_retry", "scope_changed",
    "reconcile_not_executed",
]
RECONCILE_KINDS: tuple[ReconcileKind, ...] = (
    "unknown_result",
    "abandoned_retry",
    "scope_changed",
    "reconcile_not_executed",
)

#: effect 行 ``reconcile_kind`` 允许的值（§7.3 子集，从并集派生）。
EFFECT_RECONCILE_KINDS: tuple[ReconcileKind, ...] = tuple(
    kind for kind in RECONCILE_KINDS if kind != "reconcile_not_executed"
)
