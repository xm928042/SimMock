"""资源删除编排：目录树 / 示例 / 银行操作资产。

为什么独立成 service
- 人工 router 与 AI 删除路径必须共用同一份级联谓词。此前编排内联在三个
  product router 里，AI 接入只能复制一份——本仓库已多次踩过「两份手写实现
  必漂移」。
- ``dry_run`` 与执行走**同一段采集代码**，只跳过 lock/purge/delete；预览与
  实际删除的计数/清单不会分叉。注意：dry_run 不加锁、不是快照，正式执行
  仍以调用方锁内复核为准。

零外键契约
生产库由 ``simmock_schema.sql`` 建，不创建外键，模型上的 ``ON DELETE`` 不
生效；本模块显式清理每一条子表引用（清单见各函数 docstring）。
``purge_ai_conversations`` 已覆盖 ai_images / ai_messages /
ai_capability_grants / ai_actions 归属置空 / ai_conversations，本模块不
重复手写删除（双真源会漂移）；``ai_effects.conversation_id`` 与
``ai_workflow_tasks.conversation_id`` 是无 FK 普通整数，按 B5 Effect Ledger
/任务生命周期保留，不在删除编排里清。

impact 六栏映射（25 接入用）
- directory：``api_count`` / ``example_count`` / ``interface_variable_count``
  / ``comment_count`` / ``example_version_count`` /
  ``upstream_snapshot_count``（``directory_count`` 为目标自身）；
- example：``example_count`` / ``comment_count`` /
  ``example_version_count`` / ``upstream_snapshot_count``；
- bank_operation：``bank_operation_count`` / ``ai_conversation_count`` /
  ``ai_message_count`` / ``ai_image_count`` / ``ai_capability_grant_count`` /
  ``ai_action_count``（``ai_action`` 是**置空 conversation_id**，不是删行）。
  另有 ``step_reference_count``：**被影响的 pre/post_steps 引用数，不是删除
  行数**，impact 应展示为风险提示栏而不是删除栏；引用位置见
  ``DeleteOutcome.references``。
``cascade_ids`` 的键是上述计数的复数形式（``apis`` / ``comments`` / ...），
值在删除前物化并排序。``references`` 刻意不放进 ``cascade_ids``——后者的
契约是「将被删除的行 id」，把引用位置混进去会被 impact 当成删除实体。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_image import AIImage
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.upstream_snapshot import UpstreamSnapshot
from app.services.ai_chain_cleanup import purge_ai_conversations
from app.services.ai_image_cleanup import purge_image_rows, queue_image_rows_for_purge
from app.services.cascade import (
    purge_comments_for_apis,
    purge_comments_for_examples,
    purge_example_versions_for_apis,
    purge_example_versions_for_examples,
    purge_interface_variables_for_apis,
    purge_upstream_snapshots_for_examples,
)
from app.services.directory_locks import lock_directory_for_write
from app.services.step_references import StepReference, scan_step_references

#: 计数键 → cascade_ids 键。显式映射，避免 naive 复数化（example_versions）。
_CASCADE_KEYS = {
    "directory": "directories",
    "api": "apis",
    "example": "examples",
    "interface_variable": "interface_variables",
    "comment": "comments",
    "example_version": "example_versions",
    "upstream_snapshot": "upstream_snapshots",
    "bank_operation": "bank_operations",
    "ai_conversation": "ai_conversations",
    "ai_message": "ai_messages",
    "ai_image": "ai_images",
    "ai_capability_grant": "ai_capability_grants",
    "ai_action": "ai_actions",
}

_DIRECTORY_KEYS = (
    "directory", "api", "example", "interface_variable",
    "comment", "example_version", "upstream_snapshot",
)
_EXAMPLE_KEYS = ("example", "comment", "example_version", "upstream_snapshot")
_OPERATION_KEYS = (
    "bank_operation", "ai_conversation", "ai_message", "ai_image",
    "ai_capability_grant", "ai_action",
)


class DeleteImpactChanged(Exception):
    """锁内重算的级联集合与审批时集合不一致：**零删除**，要求重新确认。

    只有调用方显式传 ``expected_cascade_ids`` 时才会抛（V2 审批执行链）。
    产品路由不传 —— 产品删除没有「审批时的集合」可比，语义保持原样。
    抛点必须在任何 purge / DELETE 之前（见 ``delete_directory_tree``），
    调用方捕获后映射成自己的 typed 错误（V2 是 ``delete_impact_changed``）。
    """


@dataclass(frozen=True)
class DeleteOutcome:
    """删除编排的机械结果。

    ``dry_run``：本次是否只预览（不锁、不改库）。
    ``applied``：是否**真的删掉了根对象**（dry_run 或目标已不存在时为 False；
    rowcount=0 是幂等成功，调用方保持原响应码，不因此改判 404）。
    ``counts`` / ``cascade_ids``：受影响行数与删除前物化的 id 清单。
    ``references``：删除**不会**清理的 pre/post_steps 引用位置（目前仅
    bank_operation 有；见 ``services/step_references.py``）。它们是风险提示，
    不是删除行，因此不进 ``cascade_ids``。
    """

    target_type: str
    dry_run: bool
    applied: bool
    root_ids: tuple[int, ...]
    names: tuple[str, ...]
    counts: dict[str, int]
    cascade_ids: dict[str, tuple[int, ...]]
    references: tuple[StepReference, ...] = ()


def _outcome(
    *, target_type: str, dry_run: bool, applied: bool,
    root_ids: Iterable[int] = (), names: Iterable[str] = (),
    counts: dict[str, int] | None = None,
    cascade_ids: dict[str, Iterable[int]] | None = None,
    references: Iterable[StepReference] = (),
) -> DeleteOutcome:
    return DeleteOutcome(
        target_type=target_type,
        dry_run=dry_run,
        applied=applied,
        root_ids=tuple(int(i) for i in root_ids),
        names=tuple(names),
        counts={f"{key}_count": int(value)
                for key, value in (counts or {}).items()},
        cascade_ids={
            _CASCADE_KEYS[key]: tuple(sorted(int(i) for i in ids))
            for key, ids in (cascade_ids or {}).items()
        },
        references=tuple(references),
    )


def _empty(target_type: str, keys: Sequence[str], dry_run: bool,
           names: Iterable[str] = (),
           extra_counts: dict[str, int] | None = None) -> DeleteOutcome:
    counts = {key: 0 for key in keys}
    counts.update(extra_counts or {})
    return _outcome(
        target_type=target_type, dry_run=dry_run, applied=False,
        names=names, counts=counts,
        cascade_ids={key: () for key in keys},
    )


async def _scalar_ids(session: AsyncSession, stmt) -> list[int]:
    """物化 id 并排序。MySQL 1093：DELETE 的子查询不能自引用，先查后删。"""
    return sorted(int(x) for x in (await session.execute(stmt)).scalars().all())


async def _walk_directory_tree(
    session: AsyncSession, *, root_id: int, project_id: int, lock: bool,
) -> list[int]:
    """逐层 BFS 收集子树目录 id（父→子；结果按 id 升序）。

    ``lock=True`` 是执行路径的**串行化边界**，不是可选优化：

    - 每层用锁定读（``FOR UPDATE``，当前值）。普通快照读会漏掉「本事务快照
      之后、加锁之前已提交」的子目录 —— 删完父行它就是孤儿（P1-3 实测）。
    - 父层锁住后，任何要往这些父下插入/移入子目录的写入方必须先锁父行
      （见 ``services.directory_locks``），在本事务提交前一律阻塞；提交后
      父行已删，它们的「复核父存在」会失败。
    - 并发把子目录移出本树：移动方要锁该子目录行，同样阻塞；若移动方先
      提交，本层的当前读看到新 ``parent_id``，SQL 谓词自然过滤掉它。

    ``lock=False`` 只用于 dry_run 预览（预览不是快照，执行以锁内重算 +
    ``expected_cascade_ids`` 为准）。
    """
    seen = {int(root_id)}
    frontier = [int(root_id)]
    while frontier:
        stmt = (
            select(Directory)
            .where(
                Directory.parent_id.in_(frontier),
                Directory.project_id == project_id,
            )
            .order_by(Directory.id.asc())
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(
                populate_existing=True)
        rows = (await session.execute(stmt)).scalars().all()
        children = [int(row.id) for row in rows if int(row.id) not in seen]
        # seen 防脏数据成环（正常路由禁止成环）。
        seen.update(children)
        frontier = children
    return sorted(seen)


async def _collect_directory_cascade(
    session: AsyncSession, *, directory_ids: list[int], project_id: int,
    lock_apis: bool,
) -> dict[str, list[int]]:
    """物化目录树的级联子表 id（dry_run 与执行共用这一段，禁止各写一份）。

    ``lock_apis=True`` 时 Api 的采集是**锁定读**：

    - 拿当前值。普通读会把「审批后已移出本树的接口」按旧 ``directory_id``
      算进来（删掉用户已移走的接口），也会漏掉「刚移入的」。
    - 把接口行锁到本事务结束 —— 「目录锁在 Api 锁之前」的全局锁序由此
      保证（见 ``services.directory_locks``）。

    示例/评论/版本/快照/变量挂在已锁的 Api 行下，保持普通读；它们与删除的
    并发窗口（如同时给将被删的接口新增示例）不在本协议的串行化范围内。
    """
    api_stmt = (
        select(Api.id)
        .where(
            Api.directory_id.in_(directory_ids),
            Api.project_id == project_id,
        )
        .order_by(Api.id.asc())
    )
    if lock_apis:
        api_stmt = api_stmt.with_for_update()
    api_ids = await _scalar_ids(session, api_stmt)
    example_ids = (
        await _scalar_ids(session, select(ApiExample.id).where(
            ApiExample.api_id.in_(api_ids)))
        if api_ids else []
    )
    comment_filter = []
    if api_ids:
        comment_filter.append(Comment.api_id.in_(api_ids))
    if example_ids:
        comment_filter.append(Comment.example_id.in_(example_ids))
    comment_ids = (
        await _scalar_ids(session, select(Comment.id).where(or_(*comment_filter)))
        if comment_filter else []
    )
    version_ids = (
        await _scalar_ids(session, select(ExampleVersion.id).where(
            ExampleVersion.example_id.in_(example_ids)))
        if example_ids else []
    )
    snapshot_ids = (
        await _scalar_ids(session, select(UpstreamSnapshot.id).where(
            UpstreamSnapshot.api_id.in_(api_ids)))
        if api_ids else []
    )
    variable_ids = (
        await _scalar_ids(session, select(BankVariable.id).where(
            BankVariable.api_id.in_(api_ids)))
        if api_ids else []
    )
    # 单数键：与 ``_outcome`` 的 out 入参契约一致（它统一映射成 cascade_ids
    # 的复数键）；审批载荷里的 cascade_ids 是复数，比对由
    # ``_normalized_cascade_ids`` 两边归一。
    return {
        "directory": list(directory_ids),
        "api": api_ids,
        "example": example_ids,
        "interface_variable": variable_ids,
        "comment": comment_ids,
        "example_version": version_ids,
        "upstream_snapshot": snapshot_ids,
    }


def _normalized_cascade_ids(
    cascade_ids: dict[str, Iterable[int]],
) -> dict[str, tuple[int, ...]]:
    return {
        _CASCADE_KEYS.get(str(key), str(key)): tuple(sorted(int(i) for i in ids))
        for key, ids in cascade_ids.items()
    }


def _ensure_expected_cascade(
    actual: dict[str, Iterable[int]], expected: dict[str, Iterable[int]],
) -> None:
    """审批集合与锁内重算集合**逐类型逐 id 完全相等**，否则零删除。

    键集合也参与严格比较：某类从「有」变「无」（例如审批后新增了第一个
    示例）同样是影响变化；把缺失键当空处理会悄悄放过这种漂移。
    """
    if _normalized_cascade_ids(actual) == _normalized_cascade_ids(expected):
        return
    raise DeleteImpactChanged(
        "delete impact changed between approval and locked recount"
    )


async def delete_directory_tree(
    session: AsyncSession, *, directory_id: int, project_id: int,
    dry_run: bool = False,
    expected_cascade_ids: dict[str, Iterable[int]] | None = None,
) -> DeleteOutcome:
    """删除整棵目录子树（含子目录、接口、模板及其全部子表）。

    零外键清理清单（生产库无 FK，全部显式）：
    - ``simmock_comments``：api_id ∪ 该接口下 example_id，**必须在删
      api_examples 之前**；
    - ``simmock_example_versions``：按 api→example 子查询，**必须在删
      api_examples 之前**（本函数相对旧路由修复的孤儿点）；
    - ``simmock_api_examples``、``simmock_apis``、``simmock_directories``；
    - ``simmock_bank_variables`` + ``simmock_upstream_snapshots``：由
      ``purge_interface_variables_for_apis`` 统一按 api_id 清（upstream 的
      api_id/example_id 均为 NOT NULL，按 api 清即可全覆盖）。
    按设计保留：``simmock_request_logs``（历史日志，写入时另存 api_name /
    example_name 快照）。

    ``project_id`` 是删除谓词作用域（防调用方传错 id 跨租户删）；根目录不在
    该项目时返回全零 outcome，不抛错——404/权限已由调用方在 router 层判过。

    **串行化边界（P1-3）**：执行路径先锁根目录行，再逐层锁定读子目录
    （父→子、层内升序），锁内重新采集目录树与接口；随后才锁 Api / purge /
    DELETE。锁序为「目录按 id 升序、父在子前、目录锁在 Api 锁之前」。

    ``expected_cascade_ids``（可选）：V2 审批执行链传入审批载荷里的
    ``impact.cascade_ids``。锁内重算后必须与其逐类型逐 id 完全相等，否则
    在任何 purge / DELETE 之前抛 ``DeleteImpactChanged``（零删除）。产品路由
    不传——产品删除没有「审批时的集合」可比。
    """
    if dry_run:
        root_name = (await session.execute(
            select(Directory.name).where(
                Directory.id == directory_id,
                Directory.project_id == project_id,
            )
        )).scalar_one_or_none()
        if root_name is None:
            return _empty("directory", _DIRECTORY_KEYS, dry_run)
        ids = await _walk_directory_tree(
            session, root_id=directory_id, project_id=project_id, lock=False)
        cascade_ids = await _collect_directory_cascade(
            session, directory_ids=ids, project_id=project_id, lock_apis=False)
        return _outcome(
            target_type="directory", dry_run=True, applied=False,
            root_ids=[directory_id], names=[root_name],
            counts={key: len(value) for key, value in cascade_ids.items()},
            cascade_ids=cascade_ids,
        )

    # ---- 执行：串行化边界 = 根行锁 + 逐层目录锁定读 ----
    root = await lock_directory_for_write(
        session, directory_id, project_id=project_id)
    if root is None:
        return _empty("directory", _DIRECTORY_KEYS, dry_run)
    root_name = root.name
    ids = await _walk_directory_tree(
        session, root_id=root.id, project_id=project_id, lock=True)
    cascade_ids = await _collect_directory_cascade(
        session, directory_ids=ids, project_id=project_id, lock_apis=True)
    # 比对必须在任何 purge / DELETE 之前：不一致时零删除。
    if expected_cascade_ids is not None:
        _ensure_expected_cascade(cascade_ids, expected_cascade_ids)

    api_ids = cascade_ids["api"]
    if api_ids:
        # 评论/版本必须在删模板之前清（都要靠 example_id 反查）。
        await purge_comments_for_apis(session, api_ids)
        await purge_example_versions_for_apis(session, api_ids)
        await session.execute(
            delete(ApiExample).where(ApiExample.api_id.in_(api_ids)))
        # 接口变量 + 上游快照（按 api_id）。
        await purge_interface_variables_for_apis(session, api_ids)
        await session.execute(delete(Api).where(Api.id.in_(api_ids)))
    result = await session.execute(
        delete(Directory).where(
            Directory.id.in_(ids), Directory.project_id == project_id))
    applied = bool(result.rowcount and result.rowcount > 0)
    return _outcome(
        target_type="directory", dry_run=False, applied=applied,
        root_ids=[directory_id], names=[root_name],
        counts={key: len(value) for key, value in cascade_ids.items()},
        cascade_ids=cascade_ids,
    )


async def delete_examples(
    session: AsyncSession, *, api_id: int, project_id: int,
    example_ids: Sequence[int], dry_run: bool = False,
    expected_cascade_ids: dict[str, Iterable[int]] | None = None,
) -> DeleteOutcome:
    """删除同一接口下的一批示例（单删 = 长度 1，批量 = body.ids）。

    归属过滤留在本函数内：``example_ids`` 是调用方给的，可能混入别的接口的
    id；只清**确实属于本 api** 的行（与旧 batch_delete 的 owned_example_ids
    同口径，并额外校验 api 属于 project_id）。

    ``expected_cascade_ids``（可选）：V2 审批执行链传入审批载荷里的
    ``impact.cascade_ids``。``dry_run=False`` 时按 Api -> ApiExample ->
    子表（按 id 升序）依次加 ``FOR UPDATE`` 锁定读，并在任何 purge/DELETE
    前严格比对；不一致时零删除抛 ``DeleteImpactChanged``。

    零外键清理：``simmock_upstream_snapshots``（example_id）、
    ``simmock_comments``（example_id，必须在删模板之前）、
    ``simmock_example_versions``（example_id，同样必须在删模板之前）。
    ``simmock_request_logs`` 按历史日志保留。
    """
    ids_in = sorted({int(i) for i in example_ids})
    lock = not dry_run
    api_stmt = select(Api.id).where(Api.id == api_id, Api.project_id == project_id)
    if lock:
        api_stmt = api_stmt.with_for_update()
    api_exists = (await session.execute(api_stmt)).scalar_one_or_none()
    if api_exists is None or not ids_in:
        return _empty("example", _EXAMPLE_KEYS, dry_run)

    ex_stmt = (
        select(ApiExample.id, ApiExample.name)
        .where(ApiExample.id.in_(ids_in), ApiExample.api_id == api_id)
        .order_by(ApiExample.id.asc())
    )
    if lock:
        ex_stmt = ex_stmt.with_for_update()
    rows = (await session.execute(ex_stmt)).all()
    owned = [int(row[0]) for row in rows]
    names = [str(row[1]) for row in rows]
    if not owned:
        return _empty("example", _EXAMPLE_KEYS, dry_run)

    ver_stmt = select(ExampleVersion.id).where(ExampleVersion.example_id.in_(owned)).order_by(ExampleVersion.id.asc())
    cmt_stmt = select(Comment.id).where(Comment.example_id.in_(owned)).order_by(Comment.id.asc())
    snap_stmt = select(UpstreamSnapshot.id).where(UpstreamSnapshot.example_id.in_(owned)).order_by(UpstreamSnapshot.id.asc())
    if lock:
        ver_stmt = ver_stmt.with_for_update()
        cmt_stmt = cmt_stmt.with_for_update()
        snap_stmt = snap_stmt.with_for_update()

    version_ids = await _scalar_ids(session, ver_stmt)
    comment_ids = await _scalar_ids(session, cmt_stmt)
    snapshot_ids = await _scalar_ids(session, snap_stmt)

    counts = {
        "example": len(owned),
        "comment": len(comment_ids),
        "example_version": len(version_ids),
        "upstream_snapshot": len(snapshot_ids),
    }
    cascade_ids = {
        "example": owned,
        "comment": comment_ids,
        "example_version": version_ids,
        "upstream_snapshot": snapshot_ids,
    }

    if dry_run:
        return _outcome(
            target_type="example", dry_run=True, applied=False,
            root_ids=owned, names=names,
            counts=counts, cascade_ids=cascade_ids,
        )

    if expected_cascade_ids is not None:
        _ensure_expected_cascade(cascade_ids, expected_cascade_ids)

    await purge_upstream_snapshots_for_examples(session, owned)
    await purge_comments_for_examples(session, owned)
    await purge_example_versions_for_examples(session, owned)
    result = await session.execute(
        delete(ApiExample).where(
            ApiExample.id.in_(owned), ApiExample.api_id == api_id))
    applied = bool(result.rowcount and result.rowcount > 0)
    return _outcome(
        target_type="example", dry_run=False, applied=applied,
        root_ids=owned, names=names,
        counts=counts, cascade_ids=cascade_ids,
    )


async def delete_bank_operation(
    session: AsyncSession, *, op_id: int, project_id: int,
    dry_run: bool = False,
    expected_cascade_ids: dict[str, Iterable[int]] | None = None,
) -> DeleteOutcome:
    """删除银行操作资产，并显式清掉绑定到它的 AI 会话链。

    零外键清理：``purge_ai_conversations`` 已覆盖 ai_images（含对象行）/
    ai_messages / ai_capability_grants / ai_actions 归属置空 /
    ai_conversations，本函数不再手写第二份。``ai_effects.conversation_id``
    与 ``ai_workflow_tasks.conversation_id`` 按 B5 生命周期保留。
    ``dry_run=False`` 时按 BankOperation -> AIConversation -> 子表（升序）加
    ``FOR UPDATE`` 锁定读并校验 ``expected_cascade_ids``；同时将带 commit 的
    ``purge_image_rows`` 延后到 BankOperation 与关系行 DELETE/flush 之后执行，
    避免删图后中途异常或漂移留下孤立操作行（Zero-FK 下 AIImage 无外键约束）。

    rowcount=0 语义：目标已被并发删除时 ``applied=False``，**不抛错**；router
    保持 204 幂等（404 已由 ``_get_project_operation`` 在 router 层判过）。

    步骤引用（三选一裁决：**报告，不清理、不阻断**）：
    - 本函数**不改写** ``Api.pre_steps/post_steps`` 与
      ``ApiExample.pre_steps`` 里的 JSON。静默改写用户配置比报错更隐蔽；
      而且历史版本快照（``ExampleVersion`` 的 pre_steps）与回收站快照仍会
      把同一 op_id 带回来，清理建立不了不变量。
    - 悬空的运行期后果是**响亮失败**：mock 解析期查不到操作即中断，返回
      500 ``pre_steps_failed`` / ``post_steps_failed``（``required:false``
      也救不了，见 ``routers/mock.py::_resolve_and_run_steps``）。
    - 引用位置由 ``services/step_references.py`` 扫描（与 bank-usage 同一
      份谓词），dry_run 与执行采集结果一致，供删除确认卡/impact 展示。
    """
    lock = not dry_run
    op_stmt = select(BankOperation.name).where(
        BankOperation.id == op_id,
        BankOperation.project_id == project_id,
    )
    if lock:
        op_stmt = op_stmt.with_for_update()
    op_name = (await session.execute(op_stmt)).scalar_one_or_none()
    if op_name is None:
        return _empty(
            "bank_operation", _OPERATION_KEYS, dry_run,
            extra_counts={"step_reference": 0},
        )

    references = await scan_step_references(
        session, project_id=project_id, op_id=op_id)

    conv_stmt = (
        select(AIConversation.id)
        .where(
            AIConversation.op_id == op_id,
            AIConversation.project_id == project_id,
        )
        .order_by(AIConversation.id.asc())
    )
    if lock:
        conv_stmt = conv_stmt.with_for_update()
    conv_ids = await _scalar_ids(session, conv_stmt)

    if conv_ids:
        msg_stmt = select(AIMessage.id).where(AIMessage.conversation_id.in_(conv_ids)).order_by(AIMessage.id.asc())
        img_stmt = select(AIImage).where(AIImage.conversation_id.in_(conv_ids)).order_by(AIImage.id.asc())
        grant_stmt = select(AICapabilityGrant.id).where(AICapabilityGrant.conversation_id.in_(conv_ids)).order_by(AICapabilityGrant.id.asc())
        act_stmt = select(AIAction.id).where(AIAction.conversation_id.in_(conv_ids)).order_by(AIAction.id.asc())
        if lock:
            msg_stmt = msg_stmt.with_for_update()
            img_stmt = img_stmt.with_for_update()
            grant_stmt = grant_stmt.with_for_update()
            act_stmt = act_stmt.with_for_update()
        message_ids = await _scalar_ids(session, msg_stmt)
        image_rows = list((await session.execute(img_stmt)).scalars().all())
        image_ids = [int(row.id) for row in image_rows]
        grant_ids = await _scalar_ids(session, grant_stmt)
        action_ids = await _scalar_ids(session, act_stmt)
    else:
        message_ids = []
        image_rows = []
        image_ids = []
        grant_ids = []
        action_ids = []

    counts = {
        "bank_operation": 1,
        "ai_conversation": len(conv_ids),
        "ai_message": len(message_ids),
        "ai_image": len(image_ids),
        "ai_capability_grant": len(grant_ids),
        "ai_action": len(action_ids),
        "step_reference": len(references),
    }
    cascade_ids = {
        "bank_operation": [op_id],
        "ai_conversation": conv_ids,
        "ai_message": message_ids,
        "ai_image": image_ids,
        "ai_capability_grant": grant_ids,
        "ai_action": action_ids,
    }

    if dry_run:
        return _outcome(
            target_type="bank_operation", dry_run=True, applied=False,
            root_ids=[op_id], names=[str(op_name)],
            counts=counts, cascade_ids=cascade_ids,
            references=references,
        )

    if expected_cascade_ids is not None:
        _ensure_expected_cascade(cascade_ids, expected_cascade_ids)

    deferred_images: list[AIImage] = []
    if conv_ids:
        deferred_images = await purge_ai_conversations(
            session, conv_ids, defer_image_purge=True,
        )
    result = await session.execute(
        delete(BankOperation).where(
            BankOperation.id == op_id,
            BankOperation.project_id == project_id,
        )
    )
    applied = bool(result.rowcount and result.rowcount > 0)
    if deferred_images:
        if getattr(session, "_supports_post_commit_purge", False):
            await queue_image_rows_for_purge(session, deferred_images)
        else:
            await session.flush()
            # 降级路径（未启用 post-commit 队列的会话）：purge_image_rows 自带 commit()
            await purge_image_rows(session, deferred_images, purge_object_rows=True)
    return _outcome(
        target_type="bank_operation", dry_run=False, applied=applied,
        root_ids=[op_id], names=[str(op_name)],
        counts=counts, cascade_ids=cascade_ids,
        references=references,
    )
