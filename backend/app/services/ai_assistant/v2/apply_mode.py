"""服务端确定性判定写操作的 apply_mode（prefill / direct）。

不把「代填还是直接执行」交给模型自由选择，而由页面状态与
计划形状共同决定。判定只回答「这条计划步骤是否允许走 prefill 协议」：

删除没有「代填」语义，一律 direct；
只有本版本白名单内的工具（数据银行操作 create/update）可能 prefill；
同任务同资源出现多个写步骤时逐条代填会互相覆盖同一张表单，一律 direct；
页面必须是数据银行操作页（``page_kind == "bank_op"``）。

``project_id`` / ``operation_id`` 只做类型守卫（``None`` 合法）：具体实体
是否与已打开的弹窗一致由前端 identity 匹配器负责，服务端不重复猜。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

ApplyMode = Literal["direct", "prefill"]

PREFILL_TOOL_NAMES: frozenset[str] = frozenset({
    "bank_operation.create",
    "bank_operation.update",
})

PrefillResourceKey = tuple[str, int]


def _valid_optional_id(value: int | None) -> bool:
    """id 允许缺省（新建 / 非本资源页），但给了就必须是正整数。"""
    return value is None or (type(value) is int and value > 0)


def prefill_resource_key(
    tool_name: str, step_input: dict[str, Any] | None,
) -> PrefillResourceKey | None:
    """一条白名单写步骤会覆盖的那张表单。

    - ``bank_operation.create`` 覆盖项目的「新建操作」弹窗：同项目多步 →
      同一个表单，逐条代填会互相覆盖；
    - ``bank_operation.update`` 覆盖某个操作的编辑弹窗：按 operation_id 区分，
      同一操作多步才是同一张表单；
    - 非白名单工具不在代填范围内，返回 None；
    - 对白名单工具，拿不到正整数 id（例如 id 还是步骤输出引用）时返回 None。
      **此时 None 的唯一语义是「无法判定目标资源」**：调用方（normalize 与
      registry）必须按「不可 prefill」处理，不能当作单步放行——否则两个
      经 ``$ref`` 指向同一资源的步骤会双双代填、互相覆盖。
    """
    if tool_name not in PREFILL_TOOL_NAMES:
        return None
    payload = step_input if isinstance(step_input, dict) else {}
    if tool_name == "bank_operation.update":
        operation_id = payload.get("operation_id")
        if type(operation_id) is int and operation_id > 0:
            return ("bank_operation.update", operation_id)
        # update 的目标表单只由 operation_id 标识：拿不到就不可判定，
        # 不能退化成「同项目新建表单」的 project_id 键。
        return None
    project_id = payload.get("project_id")
    if type(project_id) is int and project_id > 0:
        return ("bank_operation", project_id)
    return None


def prefill_resource_counts(
    steps: Iterable[tuple[str, dict[str, Any] | None]],
) -> dict[PrefillResourceKey, int]:
    """统计每条白名单写步骤落在同一张表单上的次数（review 与规划共用）。"""
    counts: dict[PrefillResourceKey, int] = {}
    for tool_name, step_input in steps:
        key = prefill_resource_key(tool_name, step_input)
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
    return counts


def decide_apply_mode(
    *,
    page_kind: str | None,
    project_id: int | None,
    operation_id: int | None,
    tool_name: str,
    same_resource_steps: int,
    is_delete: bool,
) -> ApplyMode:
    """按 的固定顺序判定，返回值只有 ``direct`` / ``prefill``。"""
    if is_delete:
        return "direct"
    if tool_name not in PREFILL_TOOL_NAMES:
        return "direct"
    if same_resource_steps != 1:
        return "direct"
    if not _valid_optional_id(project_id) or not _valid_optional_id(operation_id):
        return "direct"
    if page_kind != "bank_op":
        return "direct"
    return "prefill"
