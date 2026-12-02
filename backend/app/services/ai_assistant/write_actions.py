"""C4-C8 写操作的统一执行层。

C4 的三段流程：
``build_template_payload`` / ``c4_payload_digest``：白名单载荷 + 摘要。
  确认票据绑定的是**摘要**——确认之后载荷变一位就是另一张票。
``confirm_and_apply_template``：两道门（AI 代办授权 + 确认票据）→
  目标校验（存在性/归属/项目一致）→ 写入 → AIAction.applied 行
``undo_template_apply``：一次性撤销恢复 before；模板在 apply 之后
  被人改过（内容 != snapshot_after）→ 拒绝，不覆盖人的改动。

D15 五道约束里这里落的是：ID 绑定（载荷带 example_id+project_id，
名称不参与定位）、执行前回查（_load_target 校验归属）、载荷摘要绑定
（TOCTOU → 拒执行）。全有或全无由单事务保证。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation
from app.models.ai_usage import AIUsage
from app.models.api import Api
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.data_source import DataSource
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.project_token import ProjectApiToken
from app.models.upstream_snapshot import UpstreamSnapshot
from app.services.ai_assistant.authorize import check_grant, filter_payload
from app.services.confirm_token import (
    check_shape, stored_versions, verify as verify_token,
)
from app.services.example_versions import ensure_current_state_versioned, record_version

# C4 载荷白名单：ExampleUpdate 中 AI 可写的字段子集。
# C4 只改响应体（模板生成的主产物）；其余字段留给 C5（pre_steps）扩展，
# 每加一个字段都是一次显式的白名单变更，不是顺手放开。
_C4_PAYLOAD_FIELDS = frozenset({"example_id", "project_id", "response_body"})


def build_template_payload(
    *,
    example_id: int,
    project_id: int,
    response_body: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 C4 载荷：白名单外字段一律丢弃。"""
    base: dict[str, Any] = {
        "example_id": example_id,
        "project_id": project_id,
        "response_body": response_body,
    }
    # 主参优先于 extra：extra 是调用方的扩展口子，不能反向覆盖核心字段
    # （实测缺陷：extra 传 {"response_body": "dup"} 会把真模板盖成 "dup"）。
    return filter_payload({**(extra or {}), **base}, set(_C4_PAYLOAD_FIELDS))


def c4_payload_digest(
    payload: dict[str, Any], *, before: dict[str, Any] | None = None,
) -> str:
    """载荷摘要：sort_keys 序列化后 sha256 前 32 位（与 sql_digest 同形）。

        sort_keys 是承重的：``{"a":1,"b":2}`` 与 ``{"b":2,"a":1}`` 语义相同，
        键序不同就换摘要会让票据在无意义的地方失效。

        ``before`` 是**被覆盖的那一版**。不传 = 只绑新载荷；
        C4/C5/C7/C8 必须传，否则票据只绑了「要写成什么」，没绑「基于什么改」
        用户在卡上确认的是 `X → Y`，中间有人把库改成 `Z`，apply 仍会写
        `Y` 并静默丢掉 `Z`，正是「确认 A 实际执行 B」。C6 的 create 不覆盖
        既有行（并发同 code 由唯一索引兜底），沿用不传的旧口径。
    """
    blob_src: Any = payload if before is None else {"payload": payload, "before": before}
    blob = json.dumps(blob_src, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


#: 摘要失配的文案按能力分开写：主语与「下一步做什么」都是该能力自己的。
#: 原先写死「SQL 已变更，请重新试运行」，于是模板用户被告知 SQL 变了（他
#: 没写过 SQL），建项目的用户被叫去「重新试运行」（没有这个动作）。
#: 每个 ``verify_token`` 调用点都必须显式传，见 tests/.../confirm_toctou 的 AST 守卫。
_TEMPLATE_CHANGED = "模板已变更，请重新预览"
_TEMPLATE_CONTEXT_CHANGED = "项目或目标模板已变更，请重新预览"
_TEMPLATE_RETRY = "请重新预览"
_SQL_CHANGED = "SQL 已变更，请重新试运行"
_SQL_CONTEXT_CHANGED = "数据源或绑定参数已变更，请重新试运行"
_SQL_RETRY = "请重新试运行"
_CONTENT_CHANGED = "内容已变更，请重新确认"
_CONTENT_RETRY = "请重新确认"


class TargetVersionConflict(Exception):
    """业务对象版本前置失败。"""

    #: 与 V2 ``WorkflowError("target_version_conflict")`` 同一机器码：
    #: 双入口必须返回同一个 code，前端/日志才能按一个判据处理。
    code = "target_version_conflict"

    def __init__(
        self, expected: Any, actual: Any, *, reason: str = "version_drift",
    ) -> None:
        self.expected = expected
        self.actual = actual
        #: 三种来源同码不同因：``version_drift`` = 声明过版本且库内已变；
        #: ``ticket_not_version_bound`` = 票据是旧协议签的（上下文里没有
        #: 版本段），新协议无法确认它当初看到的版本；``ticket_version_drift``
        #: = 新协议票在 0095 里存了签发版本，重建上下文后确认「只有版本漂移」。
        self.reason = reason
        super().__init__(self.code)


def assert_target_version(expected: Any, actual: Any) -> None:
    """双入口共用的业务对象版本校验。

        ``expected is None`` = 调用方没有版本声明（旧任务 / 旧客户端），保持旧
        行为；显式声明的版本（含 0）必须与库内当前值一致，否则抛 typed
        ``target_version_conflict``。比较前用 ``str`` 归一：ETag 从 HTTP 头来
        可能是 ``"3"``，行上是 ``3``——口径以字符串相等为准，不玩数字魔法。
    """
    if expected is None:
        return
    if actual is None or str(expected) != str(actual):
        raise TargetVersionConflict(expected, actual)


def normalize_target_version(value: Any) -> str:
    """版本事实的唯一序列化口径。

        datetime 一律转 UTC ISO（带时区/不带时区都归一），None 用空串；其它
        标量直接 ``str``。两个入口必须走这一个函数——上一层给 datetime、
        下一层给字符串，比较就永远不相等（假冲突或假放行）。
    """
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(
            tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(
            timespec="microseconds")
    if value is None:
        return ""
    return str(value)


def target_version_token(row: Any) -> str:
    """单个业务对象的版本事实。

        有 ``latest_version_no`` 的对象（ApiExample 等）优先用计数器；删除/更新
        链的目标（Api / BankVariable / Project）没有版本列，按
        「无版本用 updated_at + 关键列」：关键列取改名/改路径也必须失效的
        身份列，否则一次改名会绕过版本前置。

        判型按**属性存在性**，不按类名：ORM 实体与 ``select(...)`` 的 Row
        必须走同一份实现（Row 的 ``__class__`` 是 Row，按类名判型会让
        context_bundle 与执行期各算一套版本，漂移是必然的）。
    """
    latest = getattr(row, "latest_version_no", None)
    if latest is not None:
        return f"v:{int(latest)}"
    updated = normalize_target_version(getattr(row, "updated_at", None))
    if hasattr(row, "method") and hasattr(row, "path"):
        key = f"{getattr(row, 'method', '')} {getattr(row, 'path', '')}"
    elif hasattr(row, "code") and hasattr(row, "name"):
        key = f"{getattr(row, 'code', '')}|{getattr(row, 'name', '')}"
    else:
        key = str(getattr(row, "name", ""))
    return f"t:{updated}|{key}"


async def delete_target_versions(
    session: AsyncSession, *, target_type: str, target_ids: list[int],
    lock: bool = False,
) -> list[str]:
    """服务端版本快照，与 ``sorted(set(target_ids))`` 逐位对齐。

    只能在**服务端构建载荷**处调用；绝不接受请求体 / step input 里的
    ``target_version``（客户端能伪造一个匹配当前值，等于没校验）。
    """
    ids = sorted({int(tid) for tid in target_ids})
    model = {
        "api": Api, "bank_variable": BankVariable, "project": Project,
    }.get(target_type)
    if model is None:
        raise ValueError(f"不允许删除类型: {target_type}")
    stmt = select(model).where(model.id.in_(ids))
    if lock:
        stmt = stmt.with_for_update()
    rows = {
        row.id: row for row in (await session.execute(
            stmt.execution_options(populate_existing=True))).scalars().all()
    }
    return [target_version_token(rows[tid]) if tid in rows else "" for tid in ids]


def template_pre_image(ex: Any, kind: str) -> dict[str, Any]:
    """C4/C5 载荷的「被覆盖的那一版」，取 apply 前一刻的库内真值。

    ``response_template`` 还绑 ``response_headers``：``upstream_refs`` 是拿
    headers 算出来的派生列，headers 在窗口内被改掉时，只绑正文的摘要会放行
    一次「用确认时没看到的 headers 重算引用」——数据库里 headers 是新值、
    refs 却按旧值算，运行时按列路由就漂了。
    """
    if kind == "pre_steps":
        return {"pre_steps": ex.pre_steps}
    return {
        "response_body": ex.response_body,
        "response_headers": ex.response_headers,
    }


def template_payload_digest(payload: dict[str, Any], ex: Any) -> str:
    """C4/C5 的摘要口径**唯一入口**：新载荷 + 当前库内旧值。

    preview / 签票 / apply 三处都走它——任何一处另写一份（哪怕只是漏传
    ``before``）都会让三者的摘要对不上或悄悄放过并发修改。C6/C7 不走这里。
    """
    kind = "pre_steps" if "pre_steps" in payload else "response_template"
    return c4_payload_digest(payload, before=template_pre_image(ex, kind))


def sql_operation_pre_image(op: Any = None, ex: Any = None) -> dict[str, Any]:
    """C8 的「被覆盖的那一版」：update 绑操作行，create 绑挂接示例。

        update 虽然只改 ``sql_text``，但卡与撤销判据都覆盖 name /
        datasource_id——pre-image 必须与「AI 会写/会用于判定」的列同口径，
        否则并发换源后 SQL 仍会写进一条用户没确认的操作。
        create 不覆盖既有行，但会把新步骤 append 进示例的 ``pre_steps``：
        并发追加的步骤会被整体赋值覆盖，所以 ``pre_steps`` 就是它的 pre-image。
    """
    if op is not None:
        return {
            "sql_text": op.sql_text,
            "name": op.name,
            "datasource_id": op.datasource_id,
        }
    if ex is not None:
        return {"bind_example_id": ex.id, "pre_steps": ex.pre_steps}
    return {}


def sql_payload_digest(
    payload: dict[str, Any], *, op: Any = None, ex: Any = None,
) -> str:
    """C8 摘要口径**唯一入口**：新载荷 + 被覆盖的那一版。

        preview / 签票 / apply 三处都走它。不传 pre-image 时票据只绑「要写成
        什么」，并发改成 C 后再 apply 会写回 B、C 静默丢失。
    """
    return c4_payload_digest(payload, before=sql_operation_pre_image(op, ex))


def _token_context(payload: dict[str, Any]) -> dict[str, Any]:
    """票据上下文摘要的输入：目标 id + 项目 id（与载荷同源，不另造真相）。"""
    return {
        "example_id": payload.get("example_id"),
        "project_id": payload.get("project_id"),
    }


async def load_example_target(
    session: AsyncSession, example_id: int, project_id: int,
) -> tuple[ApiExample | None, str | None]:
    """执行前回查（D15 第 3 道）：存在性 + 归属。

    名称不参与定位（D15 第 1 道）——名称只用于展示；模板挂在别的项目下
    就是另一个对象，无论叫什么名字。
    """
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.id == example_id).limit(1)
    )).scalars().first()
    if ex is None:
        return None, "目标模板不存在，可能已被删除，请重新生成"
    from app.models.api import Api

    api = (await session.execute(
        select(Api).where(Api.id == ex.api_id).limit(1)
    )).scalars().first()
    if api is None or api.project_id != project_id:
        return None, "目标模板不属于当前项目，已拒绝执行"
    return ex, None


# 旧名保留：模块内既有调用与注释都按 `_load_target` 引用过，改一次名容易
# 漏改某处。
_load_target = load_example_target


async def confirm_and_apply_template(
    session: AsyncSession,
    *,
    user,  # User ORM
    conversation_id: int,
    project_id: int,
    payload: dict[str, Any],
    token: str | None,
) -> tuple[bool, str | None, int | None]:
    """C4 接受执行：授权 → 票据 → 回查 → 写入 → applied 行。

        返回 ``(ok, err, action_id)``。任何一步不过都**零写入**并返回中文短语；
        action_id 只在成功时非空。

        票据校验在**所有检查之后、写入之前**：verify 是一次性消费（写库），
        先把可以无副作用判定的都判完，别让格式错误的票据在消费表里留垃圾行
        （与 confirm_token.verify 自身的次序原则一致）。

        capability 按载荷内容路由：载荷含 response_body → response_template；
        含 pre_steps → pre_steps。同一函数承载 C4/C5（同一 proposal/confirm/
        apply 流程），授权键跟着能力走——response_template 的授权改不了
        pre_steps（能力×动作分开授权，spec D7）。
    """
    capability = (
        "pre_steps" if "pre_steps" in payload else "response_template"
    )
    # 门 1：AI 代办授权（本会话 × 本项目 × capability × update）
    if not await check_grant(
        session, user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, capability=capability, action="update",
    ):
        return False, f"本会话未获得{capability}修改授权，请先授权", None

    # 目标回查：存在性 + 归属（在消费票据之前，404 类失败不烧票据）
    example_id = payload.get("example_id")
    if not isinstance(example_id, int):
        return False, "载荷缺少目标模板 ID", None
    ex, why = await _load_target(session, example_id, project_id)
    if ex is None:
        return False, why or "目标不可用", None

    # 门 2：确认票据（载荷摘要 + 上下文摘要）。
    # 摘要里带上**此刻库里的旧值**：票据签出之后若有人改过这条
    # 模板，重算的摘要与票据对不上 → 拒执行、零写入。少这一项，用户确认的
    # 「X → Y」会变成「Z → Y」，Z 静默丢失。
    _pre_image = template_pre_image(ex, capability)
    _digest = template_payload_digest(payload, ex)
    # 写入前的**纯校验**全部放在消费票据之前：票据一旦消费就作废
    # （见 confirm_token._consume_row 的注释），正文里有未闭合的占位符会让
    _refs: Any = None
    if capability != "pre_steps":
        from app.errors import I18nValueError
        from app.services.upstream_snapshots import (
            refs_for_save_template,
            refs_to_column,
        )

        try:
            _refs = await asyncio.to_thread(
                refs_for_save_template, payload["response_body"],
                ex.response_headers, strict=True,
            )
        except I18nValueError as e:
            return False, str(e), None
    ok, why = await verify_token(
        session, token, _digest,
        None, _token_context(payload), True,
        mismatch_message=_TEMPLATE_CHANGED,
        context_mismatch_message=_TEMPLATE_CONTEXT_CHANGED,
        retry_hint=_TEMPLATE_RETRY,
    )
    if not ok:
        return False, why, None

    # 票据消费会 commit（_consume_row），那次 commit 结束了上一个事务；而
    # 路由早在进入本函数之前就把 ex 读进了 identity map，expire_on_commit=False
    # 下它不会过期，_load_target 再查拿到的还是同一个旧实例。于是「路由
    # SELECT」到「下面 UPDATE」之间别人提交的修改会被静默覆盖，AIAction 的
    # snapshot_before 还会写成旧值。
    # 锁内重读 + 复核 pre-image：对不上就拒执行、零写入；行锁一直持有到
    # 调用方 commit，窗口就此关闭。populate_existing 是关键——没有它，这条
    # SELECT 又会被 identity map 挡回去，读到还是旧值。
    locked = (await session.execute(
        select(ApiExample)
        .where(ApiExample.id == ex.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().first()
    if locked is None:
        return False, "目标模板不存在，可能已被删除，请重新生成", None
    if template_pre_image(locked, capability) != _pre_image:
        return False, _TEMPLATE_CHANGED, None

    if capability == "pre_steps":
        # 前置步骤引用的操作也要在锁内复核：确认时它们还在，票据落库后
        # 可能被删或移到别的项目，写入就会留下悬空引用。
        steps = payload.get("pre_steps") or []
        op_ids: set[int] = set()
        for step in steps:
            if not isinstance(step, dict) or not isinstance(step.get("op_id"), int):
                return False, "前置步骤格式不正确，请重新生成", None
            op_ids.add(int(step["op_id"]))
        if op_ids:
            locked_ops = (await session.execute(
                select(BankOperation)
                .where(BankOperation.id.in_(sorted(op_ids)),
                       BankOperation.project_id == project_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )).scalars().all()
            if len(locked_ops) != len(op_ids):
                return False, "前置步骤引用的操作已被删除或不属于本项目，请重新生成", None

    # 写入（与 PUT /examples/{id} 同语义：只改 response_body；
    # AI 经 AIAction 行 + 调用方的 audit_writer 承担）。
    # 与人类保存路径同口径：正文变化时 strict 扫描（截断抛错，
    # 不落残缺引用）+ 重算 upstream_refs——运行时按列路由上游快照，
    # AI 绕过重算会让引用漂移。
    # 版本历史（UI 实测缺陷）：AI 应用必须与人类保存一样落版本——否则
    # 版本历史看不到这次改动、ETag 不前进，开着页面的旧编辑器点 Save
    # （If-Match 命中旧版本）会用旧正文静默覆盖 AI 改动。先把改动前的
    # 当前内容变成基线（存量补 v1；历史漂移补一版）。
    await ensure_current_state_versioned(session, ex, user_id=user.id)
    if capability == "pre_steps":
        before = {"pre_steps": ex.pre_steps}
        after = {"pre_steps": payload["pre_steps"]}
        ex.pre_steps = payload["pre_steps"]
    else:
        before = {"response_body": ex.response_body}
        after = {"response_body": payload["response_body"]}
        ex.response_body = payload["response_body"]
        ex.upstream_refs = refs_to_column(_refs)
        ex._upstream_refs_precomputed = True
    # 实例名称进快照：撤销的 resource_name 从这里取
    # apply 时点记下，undo 原样读，两侧同源。
    before["example_name"] = ex.name
    after["example_name"] = ex.name
    # 落版本（source=ai_apply）：版本历史可见 + ETag 前进（前端旧编辑器
    # 再保存会 409，而不是静默覆盖）。快照含 pre_steps，C5 同一条路径覆盖。
    await record_version(session, ex, source="ai_apply", user_id=user.id)
    action = AIAction(
        user_id=user.id,
        conversation_id=conversation_id,
        project_id=project_id,
        capability=capability,
        action_type="applied",
        status="applied",
        target_type="example",
        target_id=ex.id,
        # 与票据同一口径（含 pre-image）：对账时能复原「基于哪一版改的」
        payload_digest=_digest,
        payload=filter_payload(payload, set(_C4_PAYLOAD_FIELDS)),
        snapshot_before=before,
        snapshot_after=after,
    )
    session.add(action)
    await session.flush()
    return True, None, action.id


async def load_action_for_undo(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int,
    action_id: int,
) -> tuple[AIAction | None, str | None]:
    """撤销前置：action 必须存在、属于本用户本会话本项目、状态为 applied。

    归属四元组任一不符一律返回 None（不区分「不存在」与「不是你的」，
    避免给探测者回显他人动作的存在性）。
    """
    action = (await session.execute(
        select(AIAction).where(
            AIAction.id == action_id,
            AIAction.user_id == user.id,
            AIAction.conversation_id == conversation_id,
            AIAction.project_id == project_id,
        ).limit(1)
    )).scalars().first()
    if action is None:
        return None, "撤销目标不存在或不属于当前会话"
    if action.status != "applied":
        return None, "该动作已撤销或未生效，无需再次撤销"
    return action, None


async def undo_template_apply(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int,
    action_id: int,
) -> tuple[bool, str | None]:
    """一次性撤销：恢复 before；人改过（内容 != snapshot_after）拒绝。

    「人改过」的判据是**内容**不是时间戳：时间戳会被任何写操作刷新，
    而内容相等才真正意味着「没有第三只手碰过模板」。
    """
    action, why = await load_action_for_undo(
        session, user=user, conversation_id=conversation_id,
        project_id=project_id, action_id=action_id,
    )
    if action is None:
        return False, why

    example_id = action.target_id
    # 行锁 + populate_existing：判据与写入必须在同一把锁内。identity map
    # （expire_on_commit=False）会返回旧实例，check-then-write 之间并发
    # 提交的修改会被下面的赋值静默覆盖。
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.id == example_id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    if ex is None:
        # 模板已被删除：无处恢复，标记 undone（动作闭环）但不能写回
        action.status = "undone"
        action.undone_at = action.undone_at or __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        )
        return False, "目标模板已被删除，无法撤销"

    if "pre_steps" in (action.snapshot_after or {}):
        # C5 撤销：内容判据同 C4（pre_steps != snapshot_after 即人改过）
        after_steps = action.snapshot_after.get("pre_steps")
        if ex.pre_steps != after_steps:
            return False, "前置步骤在应用后已被手动修改，撤销会覆盖你的改动；请手动处理"
        field, restored = "pre_steps", action.snapshot_before.get("pre_steps")
    else:
        after_body = (action.snapshot_after or {}).get("response_body")
        if ex.response_body != after_body:
            return False, "模板在应用后已被手动修改，撤销会覆盖你的改动；请手动处理"
        field, restored = "response_body", action.snapshot_before.get("response_body")
    # 判据通过后才落基线（拒绝路径不留副作用）：撤销前的内容记一版，
    # 否则下面的 rollback 快照会把「撤销后」误记成第 1 版。
    await ensure_current_state_versioned(session, ex, user_id=user.id)
    setattr(ex, field, restored)
    # 撤销也落版本（source=rollback，与人类回滚同口径）：时间线完整，
    # 用户还能从版本历史再回到被撤销的 AI 版。
    await record_version(session, ex, source="rollback", user_id=user.id)
    action.status = "undone"
    from datetime import datetime, timezone

    action.undone_at = datetime.now(timezone.utc)
    await session.flush()
    return True, None


# ---------------------------------------------------------------------------
# C5：前置步骤（pre_steps）——与 C4 同一 proposal/confirm/apply 流程
# ---------------------------------------------------------------------------

# C5 白名单：pre_steps 列表（≤10，与 ExampleUpdate.max_length 同口径）。
C5_PAYLOAD_FIELDS = frozenset({"example_id", "project_id", "pre_steps"})
MAX_PRE_STEPS = 10


def build_pre_steps_payload(
    *,
    example_id: int,
    project_id: int,
    pre_steps: list[dict[str, Any]],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 C5 载荷；>10 步拒绝（与 PUT /examples 的 schema 同口径）。"""
    if len(pre_steps) > MAX_PRE_STEPS:
        raise ValueError(f"前置步骤最多 {MAX_PRE_STEPS} 条，收到 {len(pre_steps)} 条")
    base: dict[str, Any] = {
        "example_id": example_id,
        "project_id": project_id,
        "pre_steps": pre_steps,
    }
    # 主参优先于 extra
    return filter_payload({**(extra or {}), **base}, set(C5_PAYLOAD_FIELDS))


# ---------------------------------------------------------------------------
# C8：数据银行 SQL 操作（只读约束 + 关联完整）
# ---------------------------------------------------------------------------

_C8_CREATE_FIELDS = frozenset({
    "project_id", "name", "datasource_id", "sql_text",
    "operation_id", "bind_example_id", "creating", "operation_id_out",
})
_C8_SENSITIVE_COLUMN_RE = (
    "password", "passwd", "secret", "token", "api_key", "apikey",
    "private_key", "credential", "salt", "authorization",
)


def _ensure_select_only(sql_text: str) -> None:
    """只读约束：写入口直接调执行层的 validate_readonly_sql。

        此前的 20 字符前缀检查是玩具闸门——CTE 夹带 DELETE、多语句、
        INTO OUTFILE、/*!版本注释 全部放行，承重全靠执行层兜底。换真闸门
        （step_runner.validate_readonly_sql，同步纯函数）后对抗形态在
        落库前就拒，两道口同一个强度级。
    """
    from app.services.step_runner import validate_readonly_sql

    validate_readonly_sql(sql_text)


def build_sql_operation_payload(
    *,
    project_id: int,
    name: str | None,
    datasource_id: int | None,
    sql_text: str,
    bind_example_id: int | None,
    operation_id: int | None = None,
    creating: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 C8 载荷。creating=True 必须带 bind_example_id（关联完整，
    不能创建孤儿操作——brief 明文）；operation_id 在 update 时必填。"""
    _ensure_select_only(sql_text)
    if creating and bind_example_id is None:
        raise ValueError(
            "新建 SQL 操作必须指定要挂接的示例（bind_example_id），"
            "不能创建未挂接的孤儿操作"
        )
    if creating and not name:
        raise ValueError("新建 SQL 操作必须提供名称")
    if creating and datasource_id is None:
        raise ValueError("新建 SQL 操作必须提供数据源")
    if not creating and operation_id is None:
        raise ValueError("更新 SQL 操作必须提供 operation_id")
    base: dict[str, Any] = {
        "project_id": project_id,
        "name": name,
        "datasource_id": datasource_id,
        "sql_text": sql_text,
        "bind_example_id": bind_example_id,
        "operation_id": operation_id,
        "creating": creating,
    }
    return filter_payload({**(extra or {}), **base}, set(_C8_CREATE_FIELDS))


def table_structure_for_prompt(structure: dict[str, Any]) -> dict[str, Any]:
    """C8 提示词的表结构白名单。

        剥掉 rows（行数据）与任何连接串形态的顶层字段；
        敏感列名（password/token/api_key/secret…）整列剔除：列名本身
          不算密钥，但把「password_hash 这一列存在」告诉模型没有收益，
          反而诱导它 SELECT 出来进样本行。
    """
    sensitive = _C8_SENSITIVE_COLUMN_RE
    tables = []
    for t in structure.get("tables") or []:
        cols = [
            c for c in (t.get("columns") or [])
            if not any(s in (c.get("name") or "").lower() for s in sensitive)
        ]
        tables.append({"name": t.get("name"), "columns": cols})
    return {"tables": tables}


async def assert_c8_datasource(session: AsyncSession, project, datasource_id: int, user) -> None:
    """C8 数据源闸：归属 + 编辑闸，与人类路径同源。

        人类 ``POST/PUT /projects/{id}/bank-operations`` 走的是
        ``_get_project_datasource``（归属）→ ``check_datasource_configure_access``
        （项目级 + 个人级）。AI 路径此前**完全不校验** datasource_id，于是：

        非 owner 成员可把预设跟随源挂进只读操作（人类路径 403），公开 mock
          执行只做项目级闸 → 未获个人授权的成员让匿名调用者拿到预设库数据；
        不存在的 id 拖到 apply 变 FK IntegrityError（500）；
        跨项目 id 建出运行必败的操作。

        归属与存在性合并成同一句 400（不区分，避免泄露他项目数据源的存在性）。
    """
    from app.models.data_source import DataSource
    from app.services.step_runner import check_datasource_configure_access

    ds = (await session.execute(
        select(DataSource).where(
            DataSource.id == datasource_id,
            DataSource.project_id == project.id,
        ).limit(1)
    )).scalars().first()
    if ds is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "数据源不存在或不属于当前项目",
            key="errors.aiAssistant.invalidForm",
        )
    # 个人级闸抛 AppError(403)「预设『X』需要个人授权」——与人类路径逐字一致，
    # 不做成 (False, why) 业务拒绝：这是配置权限问题，不是「重试就好」。
    await check_datasource_configure_access(session, project, ds, user)


async def confirm_and_apply_sql_operation(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int,
    payload: dict[str, Any],
    token: str | None,
) -> tuple[bool, str | None, int | None]:
    """C8 执行：授权（capability=sql，create/update 分开）→ 票据 →
    创建（+挂接）或更新 → applied 行。

    创建 = 新建 BankOperation（只读 SQL）+ 把 op_id 写进目标示例的
    pre_steps（同一事务）；更新 = 改既有操作的 sql_text。
    """
    creating = bool(payload.get("creating"))
    action_kind = "create" if creating else "update"
    if not await check_grant(
        session, user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, capability="sql", action=action_kind,
    ):
        return False, f"本会话未获得 SQL 操作{'创建' if creating else '修改'}授权，请先授权", None

    # 数据源编辑闸的判据需要项目对象（个人级闸按 project.owner_id 短路）
    project = await session.get(Project, project_id)
    if project is None:
        return False, "项目不存在或已被删除", None

    if creating:
        bind_example_id = payload.get("bind_example_id")
        if not isinstance(bind_example_id, int):
            return False, "缺少挂接目标（bind_example_id）", None
        ex, why = await _load_target(session, bind_example_id, project_id)
        if ex is None:
            return False, why or "挂接目标不可用", None
        # 被覆盖的那一版：示例现有的 pre_steps（并发追加会被整体赋值覆盖）
        _pre_image = sql_operation_pre_image(ex=ex)

        # 挂接不得绕过 10 步上限：人类侧上限来自
        # ExampleUpdate.pre_steps 的 max_length=10，防的正是公开 mock 端点
        # 串行放大；AI 路径此前直接 append，可反复追加绕过。
        existing_steps = list(ex.pre_steps or [])
        if len(existing_steps) >= MAX_PRE_STEPS:
            return False, (
                f"该示例的前置步骤已达上限（{MAX_PRE_STEPS} 条），无法再挂接；"
                "请先移除部分前置步骤"
            ), None

        # 数据源闸：无副作用的判定全放在消费票据之前
        await assert_c8_datasource(
            session, project, payload["datasource_id"], user,
        )

        token_ok, why = await verify_token(
            session, token, sql_payload_digest(payload, ex=ex), None,
            {"project_id": project_id, "bind_example_id": bind_example_id}, True,
            mismatch_message=_SQL_CHANGED,
            context_mismatch_message=_SQL_CONTEXT_CHANGED,
            retry_hint=_SQL_RETRY,
        )
        if not token_ok:
            return False, why, None

        # verify 会 commit 消费记录（结束事务、释放锁）：之后必须在行锁内
        # 重读并复核 pre-image，否则「签票后别人追加了一步」仍会被下面的
        # 整体赋值覆盖。FOR UPDATE 同时挡住新步骤的并发插入。
        from app.models.api import Api

        locked_ex = (await session.execute(
            select(ApiExample)
            .join(Api, ApiExample.api_id == Api.id)
            .where(ApiExample.id == bind_example_id,
                   Api.project_id == project_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )).scalars().first()
        if locked_ex is None:
            return False, "挂接目标不存在或已移出当前项目，请重新预览", None
        if sql_operation_pre_image(ex=locked_ex) != _pre_image:
            return False, "示例的前置步骤已变更，请重新预览", None
        if len(list(locked_ex.pre_steps or [])) >= MAX_PRE_STEPS:
            return False, (
                f"该示例的前置步骤已达上限（{MAX_PRE_STEPS} 条），无法再挂接；"
                "请先移除部分前置步骤"
            ), None

        # 版本历史（与 C4/C5 同口径）：C8 改的也是示例的 pre_steps——不落
        # 版本则版本历史不可见、ETag 不前进，旧编辑器保存会用旧 pre_steps
        # 静默覆盖 AI 刚挂上的步骤。先落改动前基线，再在写后落 ai_apply。
        await ensure_current_state_versioned(session, locked_ex, user_id=user.id)
        op = BankOperation(
            project_id=project_id,
            name=payload["name"],
            # M-1：合法枚举只有 db_query / http_request（bank 路由 Literal
            # 与执行分派都认这两个）——"sql" 进不了执行链，接线后必 500。
            op_type="db_query",
            datasource_id=payload["datasource_id"],
            sql_text=payload["sql_text"],
            # 与人类创建默认一致：模型默认 100 会让
            # AI 建的操作静默少取行，人类 schema 是 1000。
            max_rows=1000,
        )
        session.add(op)
        await session.flush()  # 拿 op.id
        # 挂接：写进示例 pre_steps（同一事务，孤儿不可能存在）。
        # 列表来自锁内重读（见上），不能再用 verify 前那份旧列表。
        steps = list(locked_ex.pre_steps or [])
        steps.append({"op_id": op.id, "order": len(steps),
                      "continue_on_error": False})
        locked_ex.pre_steps = steps
        # 落版本（source=ai_apply）：版本历史可见 + ETag 前进，旧编辑器
        # 再保存会 409 而不是静默覆盖挂接。
        await record_version(session, locked_ex, source="ai_apply", user_id=user.id)
        action = AIAction(
            user_id=user.id, conversation_id=conversation_id,
            project_id=project_id, capability="sql",
            action_type="applied", status="applied",
            target_type="bank_operation", target_id=op.id,
            payload_digest=c4_payload_digest(payload),
            payload=filter_payload(payload, set(_C8_CREATE_FIELDS)),
            snapshot_before=None,
            snapshot_after={
                "sql_text": payload["sql_text"],
                # 服务端写入的真值：撤销的
                # resource_name 从这里取——create 撤销时操作行已被删，
                # 只有这一份快照还记得它叫什么。
                "name": op.name,
                # 人改判据要覆盖的字段：
                # 只比 sql_text 时，人改名/换源后撤销会静默删掉整行。
                "datasource_id": op.datasource_id,
                "bound_example_id": ex.id,
                "bound_steps": steps,
            },
        )
        session.add(action)
        await session.flush()
        payload["operation_id_out"] = op.id
        return True, None, action.id

    # update：改既有操作
    op_id = payload.get("operation_id")
    if not isinstance(op_id, int):
        return False, "缺少操作 ID", None
    op = (await session.execute(
        select(BankOperation).where(
            BankOperation.id == op_id,
            BankOperation.project_id == project_id,
        ).limit(1)
    )).scalars().first()
    if op is None:
        return False, "目标操作不存在或不属于当前项目", None

    # C8 只处理 db_query（与 preview 同判据）：http_request 操作被写入
    # sql_text 会留下自相矛盾的脏行。
    if op.op_type != "db_query":
        return False, "更新只支持 SQL 查询操作（db_query）", None

    # update 只改 SQL：name / datasource_id 进了载荷摘要
    # 与确认卡，就必须与执行一致。声明了不同值 → 显式拒绝（400），
    # 而不是「卡片显示换源、实际只改 SQL」的静默漂移。
    declared_name = payload.get("name")
    if declared_name is not None and declared_name != op.name:
        return False, "更新只支持修改 SQL 文本，名称与当前值不一致", None
    declared_ds = payload.get("datasource_id")
    if declared_ds is not None and declared_ds != op.datasource_id:
        return False, "更新只支持修改 SQL 文本，数据源与当前值不一致", None

    # 数据源闸：按生效后的数据源判——改 SQL 同样是把
    # 预设数据经 mock 暴露出去的路子（人类 PUT 的注释口径）。
    effective_ds_id = declared_ds if declared_ds is not None else op.datasource_id
    if effective_ds_id is not None:
        await assert_c8_datasource(session, project, effective_ds_id, user)

    # 被覆盖的那一版：update 只改 SQL，但换源/改名同样改变运行语义，
    # pre-image 与/撤销判据同口径（sql_text + name + datasource_id）。
    _pre_image = sql_operation_pre_image(op=op)

    token_ok, why = await verify_token(
        session, token, sql_payload_digest(payload, op=op), None,
        {"project_id": project_id, "operation_id": op_id}, True,
        mismatch_message=_SQL_CHANGED,
        context_mismatch_message=_SQL_CONTEXT_CHANGED,
        retry_hint=_SQL_RETRY,
    )
    if not token_ok:
        return False, why, None

    # verify 的消费记录 commit 会结束事务、释放锁：锁内重读复核 pre-image
    # 。否则「签票后别人把 SQL 改成 C」仍会被写回 B，C 静默丢失。
    locked_op = (await session.execute(
        select(BankOperation).where(
            BankOperation.id == op_id,
            BankOperation.project_id == project_id,
        ).with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    if locked_op is None:
        return False, "目标操作不存在，可能已被删除，请重新预览", None
    if sql_operation_pre_image(op=locked_op) != _pre_image:
        return False, _SQL_CHANGED, None
    if locked_op.op_type != "db_query":
        return False, "更新只支持 SQL 查询操作（db_query）", None

    before_sql = locked_op.sql_text
    locked_op.sql_text = payload["sql_text"]
    action = AIAction(
        user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, capability="sql",
        action_type="applied", status="applied",
        target_type="bank_operation", target_id=op.id,
        payload_digest=c4_payload_digest(payload),
        payload=filter_payload(payload, set(_C8_CREATE_FIELDS)),
        snapshot_before={"sql_text": before_sql},
        snapshot_after={"sql_text": payload["sql_text"], "name": locked_op.name,
                        "datasource_id": locked_op.datasource_id},
    )
    session.add(action)
    await session.flush()
    return True, None, action.id


async def undo_sql_operation(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int,
    action_id: int,
) -> tuple[bool, str | None]:
    """C8 撤销：update → 恢复原 SQL；create → 删操作 + 摘掉挂接。"""
    action, why = await load_action_for_undo(
        session, user=user, conversation_id=conversation_id,
        project_id=project_id, action_id=action_id,
    )
    if action is None:
        return False, why
    op_id = action.target_id
    creating = bool(action.payload and action.payload.get("creating"))
    bound = (action.snapshot_after or {}).get("bound_example_id")
    # 锁序与 C5（confirm_and_apply_template 的 pre_steps 分支）统一：
    # **先 ApiExample 再 BankOperation**。反向锁序在两端并发时实测 1213
    # 死锁；应用层没有重试，用户侧就是 500。
    ex = None
    if creating and isinstance(bound, int):
        ex = (await session.execute(
            select(ApiExample).where(ApiExample.id == bound)
            .with_for_update().execution_options(populate_existing=True)
        )).scalars().first()
    # 同 undo_template_apply：内容判据与写入在行锁内
    op = (await session.execute(
        select(BankOperation).where(
            BankOperation.id == op_id,
            BankOperation.project_id == project_id,
        ).with_for_update().execution_options(populate_existing=True)
    )).scalars().first()

    if creating:
        # create 的撤销：操作行删除 + 示例 pre_steps 摘掉挂接。
        # 「人改过」判据同 C4/C5：内容 != snapshot_after
        # 即第三只手碰过，此时删行会把人的改动一并抹掉。判据是内容不是
        # 时间戳——时间戳会被任何写操作刷新，内容相等才真的没人动过。
        if op is not None:
            after = action.snapshot_after or {}
            # 判据覆盖所有 AI 写过的列：只比
            # sql_text 时，人改名/换源后撤销会 200 删掉整行，人的改动被
            # 静默销毁。键存在才比——旧版本 action 的快照没有 name/
            # datasource_id，缺失当作「当时没记录」而不是「被改成 None」。
            drift = [
                label for label, key, cur in (
                    ("SQL", "sql_text", op.sql_text),
                    ("名称", "name", op.name),
                    ("数据源", "datasource_id", op.datasource_id),
                )
                if key in after and cur != after[key]
            ]
            if drift:
                return False, (
                    f"该操作在应用后已被手动修改（{'、'.join(drift)}），"
                    "撤销会连同你的改动一起删除；请手动处理"
                )
            await session.delete(op)
        if ex is not None:
            # 版本（与 C4/C5 撤销同口径）：先落撤销前基线，摘掉挂接后
            # 落 rollback——否则版本历史看不到这次撤销、ETag 也不前进。
            await ensure_current_state_versioned(session, ex, user_id=user.id)
            if ex.pre_steps:
                ex.pre_steps = [s for s in ex.pre_steps if s.get("op_id") != op_id]
            await record_version(session, ex, source="rollback", user_id=user.id)
    else:
        if op is None:
            return False, "目标操作已被删除，无法撤销"
        after_sql = (action.snapshot_after or {}).get("sql_text")
        if op.sql_text != after_sql:
            return False, "SQL 在应用后已被手动修改，撤销会覆盖你的改动；请手动处理"
        op.sql_text = (action.snapshot_before or {}).get("sql_text")

    action.status = "undone"
    from datetime import datetime, timezone

    action.undone_at = datetime.now(timezone.utc)
    await session.flush()
    return True, None


# ---------------------------------------------------------------------------
# C6：创建项目（账户级能力，project_id=NULL）
# ---------------------------------------------------------------------------

_C6_FIELDS = frozenset({
    "code", "name", "description", "is_public", "creating",
})
_CODE_RE = r"^[a-zA-Z0-9_-]+$"


def build_project_payload(
    *,
    code: str,
    name: str,
    description: str | None = None,
    is_public: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 C6 载荷：code/name 校验与 POST /projects 的 schema 同口径。

    缺字段的「收集」在路由层（表单状态），这里拿到的一定是最终表单值——
    不猜值（brief 明文）。
    """
    import re

    if not (3 <= len(code) <= 50 and re.fullmatch(_CODE_RE, code)):
        raise ValueError(
            "项目编码需 3-50 个字符，仅允许字母数字下划线连字符"
        )
    if not (1 <= len(name) <= 100):
        raise ValueError("项目名称需 1-100 个字符")
    base: dict[str, Any] = {
        "code": code,
        "name": name,
        "description": description,
        "is_public": is_public,
        "creating": True,
    }
    return filter_payload({**(extra or {}), **base}, set(_C6_FIELDS))


async def confirm_and_create_project(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    payload: dict[str, Any],
    token: str | None,
) -> tuple[bool, str | None, int | None]:
    """C6 执行：create 授权（project_id=NULL）→ 票据 → 查重 → 建行 →
        applied 行。由调用方 write_audit 承担（与 POST /projects 同表）。

        返回 ``(ok, err, action_id)``；项目 id 在 action.target_id。
    """
    if not await check_grant(
        session, user_id=user.id, conversation_id=conversation_id,
        project_id=None, capability="project", action="create",
    ):
        return False, "本会话未获得创建项目授权，请先授权", None

    from app.models.project import Project

    code = payload.get("code")
    existing = (await session.execute(
        select(Project).where(Project.code == code).limit(1)
    )).scalars().first()
    if existing is not None:
        return False, f"项目编码 {code} 已存在", None

    token_ok, why = await verify_token(
        session, token, c4_payload_digest(payload), None,
        {"account": user.id}, True,
        mismatch_message=_CONTENT_CHANGED,
        context_mismatch_message="账号信息已变更，请重新确认",
        retry_hint=_CONTENT_RETRY,
    )
    if not token_ok:
        return False, why, None

    project = Project(
        code=code,
        name=payload["name"],
        description=payload.get("description"),
        is_public=bool(payload.get("is_public", False)),
        owner_id=user.id,
    )
    session.add(project)
    try:
        await session.flush()
    except IntegrityError:
        # 查重与插入之间的并发窗口：唯一索引是最后一道。
        await session.rollback()
        return False, f"项目编码 {code} 已被占用，请重新生成", None
    action = AIAction(
        user_id=user.id, conversation_id=conversation_id,
        project_id=None, capability="project",
        action_type="applied", status="applied",
        target_type="project", target_id=project.id,
        payload_digest=c4_payload_digest(payload),
        payload=filter_payload(payload, set(_C6_FIELDS)),
        snapshot_before=None,
        snapshot_after={"code": code, "name": payload["name"],
                        "project_id": project.id},
    )
    session.add(action)
    await session.flush()
    return True, None, action.id


async def undo_project_create(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    action_id: int,
) -> tuple[bool, str | None]:
    """C6 撤销：删掉本次新建的项目（一次性）。

    归属校验同 load_action_for_undo，但项目级动作 project_id=None，
    用 (user, conversation) 二元组定位。项目被建后有人往里加了数据
    （接口/成员/AI 会话……）→ **拒绝撤销**，交给人手动处理；没有新增
    数据时通过 cascade 删除走正规清理，不是裸 DELETE。撤销前还要确认
    项目仍归动作发起人所有（转让后不得跨用户删除）。
    """
    action, why = await load_action_for_undo(
        session, user=user, conversation_id=conversation_id,
        project_id=None, action_id=action_id,
    )
    if action is None:
        return False, why
    if action.target_type != "project":
        return False, "撤销目标不是项目创建动作"

    from app.models.project import Project
    from app.services.cascade import cascade_delete_projects

    project_id = action.target_id
    if project_id is None:
        return False, "撤销目标缺少项目 ID，无法定位"
    # 项目行是第一把锁：撤销同样要删项目，必须先取
    # Project X 再锁 Api 行。全局锁序固定 Project → Directory → Api；写作
    # 守卫持 Project S，反序（Api → Project）会与并发写入成环，实测 1213。
    project = (await session.execute(
        select(Project).where(Project.id == project_id).limit(1)
        .with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    if project is None:
        action.status = "undone"
        return False, "项目已被删除，无需再次撤销"
    from app.services.example_defaults import lock_apis_for_delete

    api_ids = list((await session.execute(
        select(Api.id).where(Api.project_id == project_id)
    )).scalars().all())
    await lock_apis_for_delete(session, api_ids)
    # 归属校验：撤销 = 删整个项目，必须仍由动作发起人
    # 持有。转让给他人后再撤销会把别人的项目删掉——路由层的成员校验对
    # project 级动作（project_id=NULL）是跳过的，这里补上唯一有效的一道。
    if project.owner_id != user.id:
        return False, "项目归属已变更，无法撤销，请由当前负责人处理"
    # ID 复用防御：动作只记 target_id，删库重建/手工改库后同 id 可能已是
    # 另一个项目。以签发时的 code/name 快照为准，不一致就拒绝（名字被改
    # 过也拒绝——宁可让人手动删，不能删错对象）。
    snap = action.snapshot_after or {}
    if snap.get("code") and (
        project.code != snap["code"] or project.name != snap.get("name")
    ):
        return False, "项目已不是当初创建的那个（编码或名称已变更），无法撤销"
    # 已有真实数据（别人开始用了）→ 不静默清掉，交给人处理。
    # 检查集合必须与 cascade_delete_projects 的删除集合一致：少一张表，
    # 撤销就会把「建项目后新增的该类数据」静默级联删掉。
    # 逐表看一眼并加行锁，尽量在「检查后马上插入」的窗口里挡住后来者
    # （子行插入需要父项目行的 FK 锁，上面已 FOR UPDATE 住项目行）。
    checks: tuple[tuple[str, Any], ...] = (
        ("接口", Api.project_id),
        ("变量", BankVariable.project_id),
        ("数据银行操作", BankOperation.project_id),
        ("目录", Directory.project_id),
        ("附件", Asset.project_id),
        ("数据源", DataSource.project_id),
        ("评论", Comment.project_id),
        ("项目成员", ProjectMember.project_id),
        ("API Token", ProjectApiToken.project_id),
        ("AI 会话", AIConversation.project_id),
        ("数据源授权", DataSourceUserGrant.project_id),
        ("数据源预设授权", DataSourcePresetGrant.project_id),
        ("上游快照", UpstreamSnapshot.project_id),
        ("AI 用量", AIUsage.project_id),
    )
    for label, column in checks:
        exists = (await session.execute(
            select(column).where(column == project_id).limit(1)
            .with_for_update()
        )).first()
        if exists is not None:
            return False, f"项目已有{label}数据，请手动确认后删除（避免误删）"
    # 能力授权有两种归属（project_id / 会话），不能用上面的单列谓词。
    grant_exists = (await session.execute(
        select(AICapabilityGrant.id).where(or_(
            AICapabilityGrant.project_id == project_id,
            AICapabilityGrant.conversation_id.in_(
                select(AIConversation.id).where(
                    AIConversation.project_id == project_id)),
        )).limit(1).with_for_update()
    )).first()
    if grant_exists is not None:
        return False, "项目已有 AI 能力授权数据，请手动确认后删除（避免误删）"
    await cascade_delete_projects(session, [project_id])
    action.status = "undone"
    from datetime import datetime, timezone

    action.undone_at = datetime.now(timezone.utc)
    await session.flush()
    return True, None


# ---------------------------------------------------------------------------
# C7：删除（项目/接口/变量）——影响范围 + 每次确认 + 执行前重读 + 对账
# ---------------------------------------------------------------------------

# C7 可删除类型白名单：之外类型没有删除路径（连 preview 都不给）。
_DELETE_TYPES = frozenset({"project", "api", "bank_variable"})


def build_delete_payload(
    *,
    target_type: str,
    target_ids: list[int],
    project_id: int | None,
    names: list[str] | None = None,
    target_versions: list[str] | None = None,
) -> dict[str, Any]:
    """构造 C7 载荷：ID 集合 + 名称快照 + 影响范围摘要。

    - 名称不参与定位（D15 第 1 道），但进载荷做「执行前重读比对」的依据；
    - impact_digest 绑定影响范围：确认卡上写「12 个接口、5 个变量」，
      票据就是按这个范围签的——范围变了票据作废；
    - target_versions 由**服务端**在调用本函数前读取（``delete_target_versions``），
      与 ids 逐位对齐；它不进 ``delete_payload_digest``（票据摘要保持向后兼容），
      而是进票据上下文的版本段，既能区分版本漂移，也不让旧票变成「内容变
      更」的另一种说法。缺省 None = 老调用点不声明版本（保持旧行为）。
    """
    import hashlib as _hashlib
    import json as _json

    if target_type not in _DELETE_TYPES:
        raise ValueError(f"不允许删除类型: {target_type}")
    ids = sorted(set(target_ids))
    if not ids:
        raise ValueError("删除目标为空")
    # names 与 ids 对齐（I-5 补遗）：约定 names 与 sorted(set(ids)) 逐位
    # 并行（与执行端「按 sorted ids 重建 current 再比对」同口径）。数量
    # 不足补空串、多余丢弃；None/空列表保持空——空列表是「未带快照」
    # 的信号，执行端据此跳过名称比对，不能膨胀成空串列表（那会触发
    # 比对且永远不等 → 假拒）。
    name_list = list(names or [])
    if name_list:
        name_list = (name_list + [""] * len(ids))[:len(ids)]
    payload = {
        "target_type": target_type,
        "target_ids": ids,
        "project_id": project_id,
        "names": name_list,
    }
    if target_versions is not None:
        version_list = list(target_versions)
        version_list = (version_list + [""] * len(ids))[:len(ids)]
        payload["target_versions"] = version_list
    payload["impact_digest"] = _hashlib.sha256(
        _json.dumps({"t": target_type, "ids": ids, "p": project_id},
                    sort_keys=True).encode()
    ).hexdigest()[:32]
    return payload


async def _snapshot_ids(session, stmt, lock: bool) -> list[int]:
    """跑一个单列 id 查询；``lock=True`` 时 FOR UPDATE（当前读 + 间隙锁）。"""
    if lock:
        stmt = stmt.with_for_update()
    return sorted(int(row[0]) for row in (await session.execute(stmt)).all())


async def delete_impact_snapshot(
    session: AsyncSession, payload: dict[str, Any], *, lock: bool = False,
) -> dict[str, Any]:
    """删除会级联的子项身份快照（票据必须绑住「到底删哪些数据」）。

        只绑计数不够：并发「删 1 加 1」计数不变，但删的是用户
        没确认的那一行。所以绑子项 id 集合，任何增删都会让摘要对不上。

        **绑定集合 = cascade.py 实际会删的顶层行**。两处若漂移，用户确认的清单就不再是
        实际删除的清单；新增级联表时必须同步这里（tests 有「预览后新增 →
        409 且零删除」的逐类用例）。

        不绑 ``AIMessage`` / ``AIUsage``：前者是已绑定会话的内容（删会话即含
        其消息），后者是计费遥测；且 AI 对话本身会在预览与确认之间写入，绑住
        它们会让正常删除流程被自己的活动打断（假 409）。

        ``lock=True`` 用于 verify 之后：``FOR UPDATE`` 是当前读，能看到并发
        已提交的行，同时挡住新的子项插入（子行插入需要父行 FK 锁）。
    """
    target_type = payload["target_type"]
    ids: list[int] = payload["target_ids"]

    if target_type == "api":
        stmt = select(ApiExample.api_id, ApiExample.id).where(
            ApiExample.api_id.in_(ids))
        if lock:
            stmt = stmt.with_for_update()
        examples: dict[int, list[int]] = {i: [] for i in ids}
        for api_id, ex_id in (await session.execute(stmt)).all():
            examples[int(api_id)].append(int(ex_id))
        stmt = select(BankVariable.api_id, BankVariable.id).where(
            BankVariable.api_id.in_(ids))
        if lock:
            stmt = stmt.with_for_update()
        variables: dict[int, list[int]] = {i: [] for i in ids}
        for api_id, var_id in (await session.execute(stmt)).all():
            variables[int(api_id)].append(int(var_id))
        example_ids = sorted(
            e for rows in examples.values() for e in rows)
        comment_stmt = (
            select(Comment.id).where(Comment.example_id.in_(example_ids))
            if example_ids
            else select(Comment.id).where(Comment.api_id.in_(ids))
        )
        if example_ids:
            comment_stmt = select(Comment.id).where(
                Comment.api_id.in_(ids) | Comment.example_id.in_(example_ids))
        version_stmt = select(ExampleVersion.id).where(
            ExampleVersion.example_id.in_(
                select(ApiExample.id).where(ApiExample.api_id.in_(ids))))
        return {"apis": {
            str(i): {
                "examples": sorted(examples[i]),
                "variables": sorted(variables[i]),
            }
            for i in sorted(ids)
        }, "cascade": {
            "comments": await _snapshot_ids(session, comment_stmt, lock),
            "example_versions": await _snapshot_ids(
                session, version_stmt, lock),
            "upstream_snapshots": await _snapshot_ids(
                session,
                select(UpstreamSnapshot.id).where(
                    UpstreamSnapshot.api_id.in_(ids)),
                lock,
            ),
        }}

    if target_type == "project":
        stmt = select(Api.project_id, Api.id).where(Api.project_id.in_(ids))
        if lock:
            stmt = stmt.with_for_update()
        apis: dict[int, list[int]] = {i: [] for i in ids}
        api_project: dict[int, int] = {}
        for pid, api_id in (await session.execute(stmt)).all():
            apis[int(pid)].append(int(api_id))
            api_project[int(api_id)] = int(pid)
        stmt = select(BankVariable.project_id, BankVariable.id).where(
            BankVariable.project_id.in_(ids))
        if lock:
            stmt = stmt.with_for_update()
        variables = {i: [] for i in ids}
        for pid, var_id in (await session.execute(stmt)).all():
            variables[int(pid)].append(int(var_id))
        # 孙级数据也要进快照：示例挂在 api 上、操作挂在项目上，两者都会被
        # cascade_delete_projects 一并删除。只绑 apis/variables 时，预览后
        # 清单里根本没有它。
        examples: dict[int, list[int]] = {i: [] for i in ids}
        api_ids = sorted(api_project)
        if api_ids:
            stmt = select(ApiExample.api_id, ApiExample.id).where(
                ApiExample.api_id.in_(api_ids))
            if lock:
                # InnoDB 上 IN 范围 + FOR UPDATE 会锁住这些 api_id 的间隙，
                # 重算之后的新插入会被挡住直到本事务结束。
                stmt = stmt.with_for_update()
            for api_id, ex_id in (await session.execute(stmt)).all():
                examples[api_project[int(api_id)]].append(int(ex_id))
        stmt = select(BankOperation.project_id, BankOperation.id).where(
            BankOperation.project_id.in_(ids))
        if lock:
            stmt = stmt.with_for_update()
        operations = {i: [] for i in ids}
        for pid, op_id in (await session.execute(stmt)).all():
            operations[int(pid)].append(int(op_id))
        # 其余会被级联删除的顶层行。每张表独立查询并锁行：少一张，预览后
        # 新增的该类数据就会被静默删除。
        extra: dict[str, list[int]] = {
            "directories": await _snapshot_ids(
                session, select(Directory.id).where(
                    Directory.project_id.in_(ids)), lock),
            "assets": await _snapshot_ids(
                session, select(Asset.id).where(
                    Asset.project_id.in_(ids)), lock),
            "comments": await _snapshot_ids(
                session, select(Comment.id).where(
                    Comment.project_id.in_(ids)), lock),
            "members": await _snapshot_ids(
                session, select(ProjectMember.id).where(
                    ProjectMember.project_id.in_(ids)), lock),
            "tokens": await _snapshot_ids(
                session, select(ProjectApiToken.id).where(
                    ProjectApiToken.project_id.in_(ids)), lock),
            "conversations": await _snapshot_ids(
                session, select(AIConversation.id).where(
                    AIConversation.project_id.in_(ids)), lock),
            "datasources": await _snapshot_ids(
                session, select(DataSource.id).where(
                    DataSource.project_id.in_(ids)), lock),
            "datasource_preset_grants": await _snapshot_ids(
                session, select(DataSourcePresetGrant.id).where(
                    DataSourcePresetGrant.project_id.in_(ids)), lock),
            "datasource_user_grants": await _snapshot_ids(
                session, select(DataSourceUserGrant.id).where(
                    DataSourceUserGrant.project_id.in_(ids)), lock),
            "upstream_snapshots": await _snapshot_ids(
                session, select(UpstreamSnapshot.id).where(
                    UpstreamSnapshot.project_id.in_(ids)), lock),
            # 能力授权挂在会话上：删项目会随会话级联删掉它，且 project_id
            # 也可能直接指向项目（全局会话 + 项目作用域）。两种归属都要绑，
            # 少一种就会让「预览后新增授权」静默通过。
            "ai_capability_grants": await _snapshot_ids(
                session,
                select(AICapabilityGrant.id).where(or_(
                    AICapabilityGrant.project_id.in_(ids),
                    AICapabilityGrant.conversation_id.in_(
                        select(AIConversation.id).where(
                            AIConversation.project_id.in_(ids))),
                )),
                lock,
            ),
            "example_versions": (
                await _snapshot_ids(
                    session,
                    select(ExampleVersion.id).where(
                        ExampleVersion.example_id.in_(
                            select(ApiExample.id).where(
                                ApiExample.api_id.in_(api_ids)))),
                    lock,
                )
                if api_ids else []
            ),
        }
        return {"projects": {
            str(i): {
                "apis": sorted(apis[i]),
                "variables": sorted(variables[i]),
                "examples": sorted(examples[i]),
                "operations": sorted(operations[i]),
            }
            for i in sorted(ids)
        }, "cascade": extra}

    return {"variables": sorted(ids)}


def delete_payload_digest(
    payload: dict[str, Any], snapshot: dict[str, Any],
) -> str:
    """C7 摘要口径**唯一入口**：载荷 + 级联子项身份。

    ``target_versions`` 不进摘要：版本漂移由票据上下文单独承担（见
    :func:`confirm_and_delete_targets`），否则「版本变了」与「内容变了」
    会共用同一个 token 失配，验收 62 要求的同码分不清。
    """
    core = {
        key: value for key, value in payload.items() if key != "target_versions"
    }
    return c4_payload_digest(core, before=snapshot)


def delete_impact_binding(
    payload: dict[str, Any], snapshot: dict[str, Any],
) -> str:
    """V2 审批用的 64 字符影响绑定：前 32 影响摘要 + 后 32 版本摘要。

    只存一个 hash 时，审批→执行之间无论是「级联范围变了」还是「目标版本
    变了」都只能报同一句 ``delete_impact_changed``；拆成两段后，
    ``execute_delete_step`` 能按前段是否相同把版本漂移单独报
    ``target_version_conflict``（验收 62），其余仍报影响变化。
    """
    base = delete_payload_digest(payload, snapshot)
    versions = json.dumps(
        list(payload.get("target_versions") or []),
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    bound = hashlib.sha256(f"{base}|{versions}".encode("utf-8")).hexdigest()[:32]
    return base + bound


async def deletion_impact_preview(
    session: AsyncSession,
    *,
    user,
    project_id: int | None,
    target_type: str,
    target_ids: list[int],
) -> dict[str, Any]:
    """影响范围预览：目标 + 关联计数 + 可恢复性。

        只对**本项目内**的目标给信息：跨项目/不存在的 ID 一律 404 语义
        （存在性不泄露）。project 类型的删除走 cascade_delete_projects，
        其余类型逐个校验归属。
    """
    if target_type not in _DELETE_TYPES:
        raise ValueError(f"不允许删除类型: {target_type}")
    from app.deps import assert_member_strict

    project = None
    if project_id is not None:
        from app.deps import load_project_or_404

        project = await load_project_or_404(session, project_id)
        await assert_member_strict(session, project, user)

    targets: list[dict[str, Any]] = []
    if target_type == "api":
        rows = (await session.execute(
            select(Api).where(Api.id.in_(target_ids))
        )).scalars().all()
        for api in rows:
            if api.project_id != project_id:
                raise LookupError("目标不存在或不属于当前项目")
            n_ex = (await session.execute(
                select(func.count()).select_from(ApiExample)
                .where(ApiExample.api_id == api.id)
            )).scalar_one()
            n_var = (await session.execute(
                select(func.count()).select_from(BankVariable)
                .where(BankVariable.api_id == api.id)
            )).scalar_one()
            # 级联删除的其余顶层行：确认卡不列出来，
            # 用户就看不到自己实际会删掉什么。
            # 评论可以只挂模板（api_id 为 NULL）：cascade 删接口时会按
            # example_id 一并删，预览只按 api_id 数就会少报。
            n_comment = (await session.execute(
                select(func.count()).select_from(Comment).where(or_(
                    Comment.api_id == api.id,
                    Comment.example_id.in_(
                        select(ApiExample.id).where(
                            ApiExample.api_id == api.id)),
                ))
            )).scalar_one()
            n_version = (await session.execute(
                select(func.count()).select_from(ExampleVersion)
                .join(ApiExample, ApiExample.id == ExampleVersion.example_id)
                .where(ApiExample.api_id == api.id)
            )).scalar_one()
            n_snap = (await session.execute(
                select(func.count()).select_from(UpstreamSnapshot)
                .where(UpstreamSnapshot.api_id == api.id)
            )).scalar_one()
            targets.append({
                "id": api.id, "type": "api", "name": api.path,
                "example_count": n_ex, "variable_count": n_var,
                "comment_count": n_comment, "version_count": n_version,
                "upstream_snapshot_count": n_snap,
            })
        missing = set(target_ids) - {t["id"] for t in targets}
        if missing:
            raise LookupError(f"目标不存在: {sorted(missing)}")
        return {"targets": targets, "recoverable": False}

    if target_type == "bank_variable":
        rows = (await session.execute(
            select(BankVariable).where(BankVariable.id.in_(target_ids))
        )).scalars().all()
        for v in rows:
            if v.project_id != project_id:
                raise LookupError("目标不存在或不属于当前项目")
            targets.append({
                "id": v.id, "type": "bank_variable", "name": v.name,
            })
        missing = set(target_ids) - {t["id"] for t in targets}
        if missing:
            raise LookupError(f"目标不存在: {sorted(missing)}")
        return {"targets": targets, "recoverable": False}

    # project：只报计数，删除走全量级联。
    # 归属校验：人类删项目的口径是
    # require_owner（owner 或全局管理员）——AI 链同口径；项目管理员
    # （ProjectMember.role == "admin"）不放开。任一目标不可删 → 404 语义
    # （存在性/结构不泄露）。
    if project_id is None or user is None or user.id is None:
        raise LookupError("目标不存在")
    owned_stmt = select(Project.id).where(Project.id.in_(target_ids))
    if not getattr(user, "is_admin", False):
        owned_stmt = owned_stmt.where(Project.owner_id == user.id)
    owned_ids = set((await session.execute(owned_stmt)).scalars().all())
    rows = (await session.execute(
        select(Project).where(Project.id.in_(target_ids))
    )).scalars().all()
    for p in rows:
        if p.id not in owned_ids:
            # 不区分「不存在」与「不是你的」：不给探测者回显他人项目结构
            raise LookupError("目标不存在")
    for p in rows:
        n_api = (await session.execute(
            select(func.count()).select_from(Api)
            .where(Api.project_id == p.id)
        )).scalar_one()
        n_var = (await session.execute(
            select(func.count()).select_from(BankVariable)
            .where(BankVariable.project_id == p.id)
        )).scalar_one()
        # 示例/操作也会被级联删除，确认卡必须把它们列出来，
        # 否则「预览后新增的数据被静默删掉」时用户无从判断。
        n_ex = (await session.execute(
            select(func.count()).select_from(ApiExample)
            .join(Api, Api.id == ApiExample.api_id)
            .where(Api.project_id == p.id)
        )).scalar_one()
        n_op = (await session.execute(
            select(func.count()).select_from(BankOperation)
            .where(BankOperation.project_id == p.id)
        )).scalar_one()
        # 其余会被 cascade_delete_projects 删除的顶层行。与快照同源
        # 卡上不列，用户就无法判断「预览后新增」的数据。
        extra_counts: dict[str, int] = {}
        for key, model in (
            ("directory_count", Directory),
            ("asset_count", Asset),
            ("comment_count", Comment),
            ("member_count", ProjectMember),
            ("token_count", ProjectApiToken),
            ("conversation_count", AIConversation),
            ("datasource_count", DataSource),
            ("upstream_snapshot_count", UpstreamSnapshot),
            ("datasource_preset_grant_count", DataSourcePresetGrant),
            ("datasource_user_grant_count", DataSourceUserGrant),
        ):
            extra_counts[key] = (await session.execute(
                select(func.count()).select_from(model)
                .where(model.project_id == p.id)
            )).scalar_one()
        extra_counts["example_version_count"] = (await session.execute(
            select(func.count()).select_from(ExampleVersion)
            .join(ApiExample, ApiExample.id == ExampleVersion.example_id)
            .join(Api, Api.id == ApiExample.api_id)
            .where(Api.project_id == p.id)
        )).scalar_one()
        # 能力授权有两种归属（project_id / 会话），与快照同一谓词。
        extra_counts["ai_capability_grant_count"] = (await session.execute(
            select(func.count()).select_from(AICapabilityGrant).where(or_(
                AICapabilityGrant.project_id == p.id,
                AICapabilityGrant.conversation_id.in_(
                    select(AIConversation.id).where(
                        AIConversation.project_id == p.id)),
            ))
        )).scalar_one()
        targets.append({
            "id": p.id, "type": "project", "name": p.name,
            "api_count": n_api, "variable_count": n_var,
            "example_count": n_ex, "operation_count": n_op,
            **extra_counts,
        })
    missing = set(target_ids) - {t["id"] for t in targets}
    if missing:
        raise LookupError(f"目标不存在: {sorted(missing)}")
    return {"targets": targets, "recoverable": False}


async def _check_delete_member_write_access(
    session: AsyncSession,
    *,
    user,
    project_id: int | None,
    lock_shared: bool,
) -> str | None:
    """Verify caller has active write permission on project for api/bank_variable deletes."""
    from app.deps import can_write_project, refresh_actor_current
    from app.services.project_locks import lock_project_shared

    if project_id is None:
        return "目标项目已不存在，请重新确认"
    if lock_shared and not await lock_project_shared(session, project_id):
        return "目标项目已不存在，请重新确认"
    fresh_user = None if user is None else await refresh_actor_current(session, user)
    if fresh_user is None:
        return "账号已失效或无权执行删除，请重新确认"
    if not bool(getattr(fresh_user, "is_admin", False)):
        proj_row = (await session.execute(
            select(Project).where(Project.id == project_id)
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        if proj_row is None or not await can_write_project(
            session, proj_row, fresh_user, current=True,
        ):
            return "无权执行删除，请重新确认"
    return None


async def confirm_and_delete_targets(
    session: AsyncSession,
    *,
    user,
    conversation_id: int,
    project_id: int | None,
    payload: dict[str, Any],
    token: str | None,
) -> tuple[bool, str | None, int | None]:
    """C7 执行：票据（每次删除都要问，D8）→ 执行前重读 → 删除 → 对账。

    执行前重读（D15 第 3 道）：ID/归属/名称任一与载荷不符 → 拒绝。
    批量在同一事务内（调用方 commit 前异常全回滚 = 全有或全无）。
    执行后对账（第 5 道）：实际删除 ID 集合必须与票据集合逐项相等。
    """
    from app.services.cascade import (
        cascade_delete_apis, cascade_delete_projects,
        detach_ai_actions_for_projects,
    )

    target_type = payload["target_type"]
    ids: list[int] = payload["target_ids"]
    is_admin = bool(getattr(user, "is_admin", False))
    if target_type == "api":
        rows = (await session.execute(
            select(Api).where(Api.id.in_(ids))
        )).scalars().all()
        by_id = {r.id: r for r in rows}
        for tid in ids:
            row = by_id.get(tid)
            if row is None or row.project_id != project_id:
                return False, f"目标 {tid} 不存在或不属于当前项目，已中止", None
    elif target_type == "bank_variable":
        rows = (await session.execute(
            select(BankVariable).where(BankVariable.id.in_(ids))
        )).scalars().all()
        by_id = {r.id: r for r in rows}
        for tid in ids:
            row = by_id.get(tid)
            if row is None or row.project_id != project_id:
                return False, f"目标 {tid} 不存在或不属于当前项目，已中止", None
    else:  # project
        # 归属校验：与 preview 同口径
        # owner 或全局管理员（require_owner 语义）。重读、锁定读与删除
        # 谓词三处必须同一判据，否则会出现「预览给管理员看、执行拒」。
        is_admin = bool(getattr(user, "is_admin", False))
        if project_id is None or user is None or user.id is None:
            return False, "目标不存在，已中止", None
        read_stmt = select(Project).where(Project.id.in_(ids))
        if not is_admin:
            read_stmt = read_stmt.where(Project.owner_id == user.id)
        rows = (await session.execute(read_stmt)).scalars().all()
        by_id = {r.id: r for r in rows}
        for tid in ids:
            if tid not in by_id:
                return False, f"目标 {tid} 不存在，已中止", None

    if target_type in ("api", "bank_variable"):
        precheck_err = await _check_delete_member_write_access(
            session, user=user, project_id=project_id, lock_shared=False,
        )
        if precheck_err is not None:
            return False, precheck_err, None

    # 名称比对（载荷带了名称快照时才比——preview 与 confirm 用同一来源）
    names_in_payload = payload.get("names") or []
    if names_in_payload:
        current = []
        for tid in ids:
            row = by_id.get(tid)
            current.append(
                row.path if target_type == "api"
                else row.name if row is not None else ""
            )
        if list(names_in_payload) != current:
            return False, "目标与确认时不一致（名称已变化），请重新确认", None

    # 版本前置：载荷里的版本由服务端构建时读取；这里重读
    # 当前值逐位比对。客户端从不参与——伪造一个匹配当前值的版本等于没校验。
    versions_in_payload = list(payload.get("target_versions") or [])
    current_versions: list[str] = []
    if versions_in_payload:
        current_versions = await delete_target_versions(
            session, target_type=target_type, target_ids=ids,
        )
        assert_target_version(versions_in_payload, current_versions)

    # 票据（C7 没有 grant 落库——每次删除都要一张新票）。
    # 摘要绑级联子项身份：预览后有人给接口加了示例，票就作废。
    _impact = await delete_impact_snapshot(session, payload)
    _ctx: dict[str, Any] = {
        "project_id": project_id, "impact": payload["impact_digest"],
    }
    # 不声明版本的旧载荷/旧票保持原上下文形状（手工签票的既有链路不退）。
    if versions_in_payload:
        _ctx["versions"] = versions_in_payload
    token_ok, why = await verify_token(
        session, token, delete_payload_digest(payload, _impact), None,
        _ctx, True,
        mismatch_message=_CONTENT_CHANGED,
        context_mismatch_message="删除目标已变更，请重新确认",
        retry_hint=_CONTENT_RETRY,
    )
    if not token_ok:
        # 票据的上下文摘要是一个整体哈希，**无法反解**「变的是版本还是
        # 内容」。能分类的只有一种情形：票据是旧协议签的（上下文只有
        # project_id/impact、没有版本段），此时用旧形状再算一次——
        # 通过说明摘要与内容上下文都没变，票据缺的正是版本绑定 →
        # typed 冲突，令其按新协议重新确认。新协议的票（上下文含版本段）
        # 对不上时无法再分因，只能走通用拒绝（调用方文案提示重新确认）。
        if versions_in_payload and token:
            shaped, _why = check_shape(
                token, delete_payload_digest(payload, _impact), None,
                {"project_id": project_id, "impact": payload["impact_digest"]},
                True,
                mismatch_message=_CONTENT_CHANGED,
                context_mismatch_message=_CONTENT_CHANGED,
                retry_hint=_CONTENT_RETRY,
            )
            if shaped:
                raise TargetVersionConflict(
                    versions_in_payload, current_versions,
                    reason="ticket_not_version_bound",
                )
            # 新协议票：0095 在签发时存了服务端读到的版本列表。用「签发
            # 版本段」重建上下文再跑一次**无副作用**的 check_shape——
            # 通过说明签名/过期/内容摘要/影响范围都没变，缺的只是当前
            # 版本 vs 签发版本（纯漂移）；此时按 typed 返回且**不消费票据**
            # （verify 在 check_shape 失败时本来就没走到消费那一步）。
            # 重建也失败 = 内容/影响范围也变了，保持通用拒绝。
            issued_versions = await stored_versions(session, token)
            # 必须同时满足「存在漂移」：票据可能已在别的请求里被消费
            # （``_consume_row`` 是独立 commit，业务失败后消费态仍保留），
            # 此时内容/上下文全都对得上、重建必然通过，但语义是「已用过」
            # 而不是版本漂移。P2-1 回归测试钉住这一对照。
            if (
                issued_versions is not None
                and issued_versions != current_versions
            ):
                shaped_issued, _why_issued = check_shape(
                    token, delete_payload_digest(payload, _impact), None,
                    {"project_id": project_id,
                     "impact": payload["impact_digest"],
                     "versions": issued_versions},
                    True,
                    mismatch_message=_CONTENT_CHANGED,
                    context_mismatch_message=_CONTENT_CHANGED,
                    retry_hint=_CONTENT_RETRY,
                )
                if shaped_issued:
                    raise TargetVersionConflict(
                        versions_in_payload, current_versions,
                        reason="ticket_version_drift",
                    )
        return False, why, None

    # verify 的消费记录 commit 释放了锁：先重取 Project S 锁并刷新操作者权限（F-4），
    # 再锁目标行（按全仓锁序 Project → User → Api/BankVariable）并重读子项。
    if target_type in ("api", "bank_variable"):
        postcheck_err = await _check_delete_member_write_access(
            session, user=user, project_id=project_id, lock_shared=True,
        )
        if postcheck_err is not None:
            return False, postcheck_err, None
    if target_type == "api":
        locked_rows = (await session.execute(
            select(Api).where(Api.id.in_(ids), Api.project_id == project_id)
            .with_for_update().execution_options(populate_existing=True)
        )).scalars().all()
    elif target_type == "bank_variable":
        locked_rows = (await session.execute(
            select(BankVariable).where(
                BankVariable.id.in_(ids), BankVariable.project_id == project_id)
            .with_for_update().execution_options(populate_existing=True)
        )).scalars().all()
    else:
        # 项目行是第一把锁：先 Project X，再按 id
        # 升序锁 Api。全项目锁序固定 Project → Directory → Api；写作守卫
        # 持 Project S，若这里反过来先锁 Api，会与并发写入成环（1213）。
        # 不带 owner 条件取 X：请求对象里的 is_admin 是请求开始时的快照，
        # 等待锁期间可能被降权；锁后再当前读身份并复核归属。
        # 先锁后判会让无权请求短暂持有别人的项目行，但随后立即返回、事务
        # 回滚，不会写入。
        locked_rows = (await session.execute(
            select(Project).where(Project.id.in_(ids))
            .with_for_update().execution_options(populate_existing=True)
        )).scalars().all()
        from app.deps import refresh_actor_current

        fresh_user = None if user is None else await refresh_actor_current(session, user)
        fresh_admin = bool(
            fresh_user is not None and getattr(fresh_user, "is_admin", False)
        )
        if not fresh_admin:
            if fresh_user is None or any(
                row.owner_id != fresh_user.id for row in locked_rows
            ):
                return False, "目标不存在或无权删除该项目，请重新确认", None
        # 后续 delete_stmt 的 owner 条件（以及票据校验里的 admin 旁路）
        # 必须用刷新后的身份，而不是请求开始时的 is_admin。
        is_admin = fresh_admin
        if len(locked_rows) == len(ids):
            from app.services.example_defaults import lock_apis_for_delete

            api_ids = list((await session.execute(
                select(Api.id).where(Api.project_id.in_(ids))
                # 当前读：本事务在等到 Project X 之前可能已有旧快照，
                # 等待期间提交的根级接口用普通 SELECT 会漏掉，随后
                # cascade_delete_projects 按 id 删就留下孤儿。
                .with_for_update()
            )).scalars().all())
            await lock_apis_for_delete(session, api_ids)
    if len(locked_rows) != len(ids):
        return False, "目标不存在或已被删除，请重新确认", None
    if versions_in_payload:
        # 锁内复核不是上面那次检查的重复：verify 的消费记录 commit 释放过
        # 锁，窗口内目标仍可能被改；这里持锁当前读，拿到的就是删除前的值。
        locked_versions = await delete_target_versions(
            session, target_type=target_type, target_ids=ids, lock=True,
        )
        assert_target_version(versions_in_payload, locked_versions)
    if await delete_impact_snapshot(session, payload, lock=True) != _impact:
        return False, "影响范围已变更（关联数据有增删），请重新确认", None

    # 删除前全量快照：页的「还原」只看
    # snapshot_before 是否非空。此前写的是占位字典 —— 按钮出现，点下去
    # 项目变空壳、接口 500。这里在持锁状态下用人工删除同一套 dump 函数
    # 取真快照；bank_variable 没有还原实现，保持 None（按钮不出现），
    # 不写一个会被误判为可还原的占位。
    snapshots_before: dict[int, dict[str, Any]] = {}
    if target_type == "api":
        from app.services.recycle import dump_api_full

        for row in locked_rows:
            snapshots_before[row.id] = await dump_api_full(session, row)
    elif target_type == "project":
        from app.services.recycle import dump_project_full

        for row in locked_rows:
            snapshots_before[row.id] = await dump_project_full(session, row)

    # 快照只作留痕：C7 卡片本身 recoverable=False，
    # 而 project/api 的级联删除面（数据源/令牌/评论/AI 会话等）不在快照结构里。
    # 不标记的话页会把它当可还原对象，点下去返回成功却少数据。
    if snapshots_before:
        from app.services.recycle import RESTORE_BLOCKED_KEY

        for _snap in snapshots_before.values():
            _snap[RESTORE_BLOCKED_KEY] = "ai_assistant_delete"

    # 执行（同一事务；调用方 commit 前异常全回滚）。
    # 对账（D15 第 5 道）用 DELETE 的 rowcount：它是当前读、与删除原子，
    # 而删后 SELECT 在 REPEATABLE READ 快照下仍看到已删的行（实测假报
    # "结果不一致"）——rowcount != len(ids) 即目标被并发改动，拒绝提交。
    if target_type == "api":
        from sqlalchemy import delete as _delete

        res = await session.execute(
            _delete(Api).where(Api.id.in_(ids), Api.project_id == project_id)
        )
        if res.rowcount != len(ids):
            return False, "删除结果与确认清单不一致，请检查", None
        await cascade_delete_apis(session, ids)
    elif target_type == "bank_variable":
        from sqlalchemy import delete as _delete

        res = await session.execute(
            _delete(BankVariable).where(BankVariable.id.in_(ids),
                                        BankVariable.project_id == project_id)
        )
        if res.rowcount != len(ids):
            return False, "删除结果与确认清单不一致，请检查", None
    else:
        from sqlalchemy import delete as _delete

        # 先置空动作的归属键，再删项目：有外键的库里删 Project 会立刻
        # 级联删掉会话，之后按会话子查询就定位不到动作行了（第三轮
        # P2-1，半外键库实测）。零外键库则没有 DB 兜底，同样靠这一步。
        await detach_ai_actions_for_projects(session, ids)
        delete_stmt = _delete(Project).where(Project.id.in_(ids))
        if not is_admin:
            delete_stmt = delete_stmt.where(Project.owner_id == user.id)
        res = await session.execute(delete_stmt)
        if res.rowcount != len(ids):
            return False, "删除结果与确认清单不一致，请检查", None
        await cascade_delete_projects(session, ids)

    # 删除留痕：行是**唯一**一份全量快照。
    # 不再往 AIAction.snapshot_before 抄第二份：那是没有上限的 JSON 列，
    # 大项目删除时会与行重复存储，并可能撞 MySQL max_allowed_packet
    # （票据已被消费 → 500）。write_audit 统一做 256 KiB 字段瘦身，
    # 还原链路（含 truncated_fields 拒绝）与人工删除完全同源。
    from app.services.audit_writer import write_audit

    audit_project_id = None if target_type == "project" else project_id
    for tid in sorted(ids):
        row = by_id[tid]
        name = row.path if target_type == "api" else getattr(row, "name", "")
        await write_audit(
            session,
            project_id=audit_project_id,
            user=f"ai:{user.username}"[:50],
            action="delete",
            resource_type=target_type,
            resource_id=tid,
            # resource_name 列是 VARCHAR(200)，API path 最长 255；
            # 不截断会在 strict mode 抛 1406，把整个删除回滚成 500。
            resource_name=str(name or ""),
            snapshot_before=snapshots_before.get(tid),
            snapshot_after=None,
        )

    action = AIAction(
        user_id=user.id,
        # 删项目时项目行与会话行都已不存在：写 project_id/conversation_id
        # 会触发外键失败（开发/维护库有 FK，生产 schema 零外键），整个删除
        # 回滚成 500。记录必须比被对象活得久，两个
        # 归属键都置空、从 payload 追溯。
        conversation_id=None if target_type == "project" else conversation_id,
        project_id=project_id if target_type != "project" else None,
        capability="delete",
        action_type="applied", status="applied",
        target_type=target_type, target_id=ids[0] if len(ids) == 1 else None,
        payload_digest=c4_payload_digest(payload),
        payload=filter_payload(payload, {
            "target_type", "target_ids", "project_id", "names",
            "impact_digest", "target_versions",
        }),
        # 全量快照只留在行（write_audit 会瘦身）；这里再存一份没有
        # 上限的副本会重复膨胀并可能撞包体上限。
        snapshot_before=None,
        # 实时名称快照：来自执行前重读的 ORM 行，不是客户端
        # names——业务表（人查的主表）用它回答「删了哪些数据」。
        snapshot_after={"deleted_ids": sorted(ids),
                        "deleted": [{"id": tid, "name": (
                            (by_id[tid].path if target_type == "api"
                             else getattr(by_id[tid], "name", ""))
                        )} for tid in sorted(ids)]},
    )
    session.add(action)
    await session.flush()
    return True, None, action.id
