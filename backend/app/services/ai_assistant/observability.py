"""AI Assistant 可观测性最小集。

三条设计约束：

1. **不加外部依赖**：全仓没有 prometheus_client，指标用进程内 Counter
   （``incr`` / ``get_counter`` / ``snapshot``）。多 worker 部署下指标按进程
   分布，跨进程聚合交给日志/监控系统——这是最小集，不是监控基础设施。
2. **结构化日志一行 JSON**，五个关联键固定存在：``conversation_id`` /
   ``task_id`` / ``step_key`` / ``effect_id`` / ``trace_id``。缺失一律写
   ``null`` 而不是省略——下游按固定键取值，「没有」与「没打」必须可区分。
3. **标签顺序无关**：``incr`` 的标签按字母序归一化成
   ``metric{k=v,k2=v2}``，调用方不必记住传参顺序。

trace_id 无既有来源（全仓 grep 0 命中）：由调用入口用 ``new_trace_id()``
生成并沿调用链透传；确实拿不到的层级允许 ``None``。
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import defaultdict
from typing import Any

logger = logging.getLogger(__name__)

#: 五个关联键：日志行的固定骨架，缺失写 null。
CORRELATION_KEYS: tuple[str, ...] = (
    "conversation_id", "task_id", "step_key", "effect_id", "trace_id",
)

#: 指标名常量，接线处引用常量避免手写漂移。
TASK_SUCCESS = "task_success"
STEP_FAILURE = "step_failure"
AMBIGUOUS_COUNT = "ambiguous_count"
LEASE_RECLAIMED = "lease_reclaimed"
GRANT_DENIED = "grant_denied"
PLAN_EMPTY = "plan_empty"
WRITE_INTENT_ANSWER_ONLY = "write_intent_answer_only"
EFFECT_INPUT_CHANGED = "effect_input_changed"
RECONCILED_SUCCEEDED = "reconciled_succeeded"
RECONCILED_NOT_EXECUTED = "reconciled_not_executed"
AUDIT_WRITE_FAILED = "audit_write_failed"
STEP_COMMIT_FENCED = "step_commit_fenced"
#: 规划修复轮异常（模型/解析/编程错误）；原计划仍按阻塞保留。
PLAN_REPAIR_FAILED = "plan_repair_failed"
#: 可观测性自身失败计数（绝不向上抛，只能靠这个自证）。
OBSERVABILITY_ERRORS = "observability_errors"

_lock = threading.Lock()
_counters: dict[str, int] = defaultdict(int)


def new_trace_id() -> str:
    """生成一次执行链路的 trace_id（32 位小写十六进制）。"""
    return uuid.uuid4().hex


def counter_key(metric: str, labels: dict[str, Any] | None = None) -> str:
    if not isinstance(metric, str) or not metric.strip():
        raise ValueError("metric 名称不能为空")
    if not labels:
        return metric
    parts = ",".join(f"{name}={labels[name]}" for name in sorted(labels))
    return f"{metric}{{{parts}}}"


def incr(
    metric: str, *, labels: dict[str, Any] | None = None, delta: int = 1,
) -> int:
    """计数 +delta 并返回当前值。标签顺序无关（按字母序归一化）。

        **绝不抛异常**：观测失败不得阻断业务事务。
        编程错误（如空指标名）由 ``counter_key`` 单独校验，这里一律吞掉并记
        ``observability_errors``。
    """
    try:
        key = counter_key(metric, labels)
        with _lock:
            _counters[key] += delta
            return _counters[key]
    except Exception:  # noqa: BLE001 —— 观测层兜底，绝不向上抛
        _record_internal_error()
        return 0


def get_counter(metric: str, *, labels: dict[str, Any] | None = None) -> int:
    try:
        key = counter_key(metric, labels)
        with _lock:
            return _counters.get(key, 0)
    except Exception:  # noqa: BLE001
        _record_internal_error()
        return 0


def snapshot() -> dict[str, int]:
    """返回全部计数器的拷贝（测试与启动日志读取）。"""
    try:
        with _lock:
            return dict(_counters)
    except Exception:  # noqa: BLE001
        return {}


def reset_counters() -> None:
    """清空计数器（测试隔离用；生产代码不应调用）。"""
    with _lock:
        _counters.clear()


def _record_internal_error() -> None:
    """记录一次可观测性自身失败；自身再失败就彻底放弃。"""
    try:
        with _lock:
            _counters[OBSERVABILITY_ERRORS] += 1
    except Exception:  # noqa: BLE001
        pass


def log_event(
    event: str, *, level: int = logging.INFO, **fields: Any,
) -> dict[str, Any]:
    """打一行结构化 JSON 日志并返回 payload（测试可直接断言返回值）。

    五个关联键从 ``fields`` 中取出；缺失补 ``None``。其余字段原样并入。
    非 JSON 原生值（datetime 等）用 ``str`` 兜底，保证永远是单行 JSON。

    **绝不抛异常**：序列化或 logging handler 出错时降级为最小安全 payload，
    并记 ``observability_errors``。
    """
    payload: dict[str, Any] = {"event": event}
    for key in CORRELATION_KEYS:
        payload[key] = fields.pop(key, None)
    payload.update(fields)
    try:
        logger.log(level, "%s", json.dumps(payload, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001 —— 观测层兜底，绝不向上抛
        _record_internal_error()
        try:
            logger.log(level, "%s", json.dumps({"event": str(event)}))
        except Exception:  # noqa: BLE001
            pass
    return payload


__all__ = [
    "AMBIGUOUS_COUNT", "AUDIT_WRITE_FAILED", "CORRELATION_KEYS",
    "EFFECT_INPUT_CHANGED", "GRANT_DENIED", "LEASE_RECLAIMED",
    "OBSERVABILITY_ERRORS",
    "PLAN_EMPTY", "RECONCILED_NOT_EXECUTED", "RECONCILED_SUCCEEDED",
    "STEP_COMMIT_FENCED", "STEP_FAILURE", "TASK_SUCCESS",
    "WRITE_INTENT_ANSWER_ONLY",
    "counter_key", "get_counter", "incr", "log_event", "logger",
    "new_trace_id", "reset_counters", "snapshot",
]
