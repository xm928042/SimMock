"""数据银行操作的步骤引用扫描（bank-usage 与删除域共用的**单一真源**）。

为什么独立成模块
``GET /projects/{id}/bank-usage``与删除编排都要回答
  「这个操作被哪些接口/模板的前后置步骤引用」。两份手写扫描必然漂移
  本仓库已多次踩过「两份手写实现必漂移」，所以只保留这一份。
删除域额外需要 ``phase`` 与 ``effective`` 两栏（见下），bank-usage 只取
  ``api_id / example_id / name``；同一个结构同时满足两边。

口径（与 ``routers/mock.py::_resolve_and_run_steps`` 的运行期解析对齐）
引用面：``Api.pre_steps``、``Api.post_steps``、``ApiExample.pre_steps``。
  **没有** ``ApiExample.post_steps`` 列；后置步骤只存在于 Api 级。
运行期优先级：``api.pre_steps or example.pre_steps``（mock.py 的选择式）。
  Api 级 pre_steps 非空时，模板级 pre_steps 会被**忽略**，因此这类引用
  ``effective=False``——配置还在、当前不会执行，但清空 Api 级或回滚历史
  版本后就会生效。Api 级 pre/post 引用恒为 ``True``。
缺 ``op_id`` / 非 dict 步骤 / 非正整数 op_id 一律跳过，绝不 500：
  与 bank-usage 既有行为一致；这类步骤本身在运行期走「配置非法」分支，
  与「引用了哪个操作」无关。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.example import ApiExample


@dataclass(frozen=True)
class StepReference:
    """一处 pre/post_steps 引用位置（**不是**要删除的行）。

    ``example_id is None`` 表示 Api 级步骤；``phase`` 取 ``"pre"`` / ``"post"``。
    ``effective`` 见模块 docstring 的运行期优先级说明。
    """

    op_id: int
    api_id: int
    example_id: int | None
    phase: str
    effective: bool
    name: str


def _step_op_id(step: object) -> int | None:
    """从一步配置里取正整数 op_id；脏配置返回 None（绝不抛错）。"""
    if not isinstance(step, dict):
        return None
    raw = step.get("op_id")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


async def scan_step_references(
    session: AsyncSession, *, project_id: int, op_id: int | None = None,
) -> tuple[StepReference, ...]:
    """扫描项目内全部步骤引用；``op_id`` 给定时只返回命中该操作的引用。

    只查本项目的接口与模板（与 mock 运行期 ``project_id`` 谓词同口径）。
    返回值按 ``(api_id, example_id, phase)`` 稳定排序，便于对账与测试。
    """
    apis = (await session.execute(
        select(Api.id, Api.name, Api.path, Api.pre_steps, Api.post_steps)
        .where(Api.project_id == project_id)
        .order_by(Api.id)
    )).all()
    if not apis:
        return ()

    api_ids = [int(row[0]) for row in apis]
    examples = (await session.execute(
        select(
            ApiExample.id, ApiExample.api_id, ApiExample.name,
            ApiExample.pre_steps,
        )
        .where(ApiExample.api_id.in_(api_ids))
        .order_by(ApiExample.api_id, ApiExample.id)
    )).all()

    # 展示名与优先级都从同一份行里派生，避免第二套口径。
    api_label = {int(row[0]): str(row[1] or row[2]) for row in apis}
    api_has_pre = {int(row[0]): bool(row[3]) for row in apis}

    refs: list[StepReference] = []

    def _add(*, oid: int, api_id: int, example_id: int | None,
             phase: str, effective: bool, name: str) -> None:
        if op_id is not None and oid != op_id:
            return
        refs.append(StepReference(
            op_id=oid, api_id=api_id, example_id=example_id,
            phase=phase, effective=effective, name=name,
        ))

    for row in apis:
        aid = int(row[0])
        label = api_label[aid]
        for phase, steps in (("pre", row[3]), ("post", row[4])):
            for step in steps or []:
                oid = _step_op_id(step)
                if oid is None:
                    continue
                _add(oid=oid, api_id=aid, example_id=None, phase=phase,
                     effective=True, name=f"{label}（api级）")

    for row in examples:
        example_id = int(row[0])
        aid = int(row[1])
        # Api 级非空 → 模板级被忽略（mock.py 的 `api.pre_steps or example.pre_steps`）。
        effective = not api_has_pre.get(aid, False)
        for step in row[3] or []:
            oid = _step_op_id(step)
            if oid is None:
                continue
            _add(oid=oid, api_id=aid, example_id=example_id, phase="pre",
                 effective=effective,
                 name=f"{api_label.get(aid, '')} / {row[2]}")

    refs.sort(key=lambda ref: (
        ref.api_id,
        -1 if ref.example_id is None else ref.example_id,
        ref.phase,
    ))
    return tuple(refs)
