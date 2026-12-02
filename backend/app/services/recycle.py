"""删除快照 dump 与还原重建。

设计：
删除时把"整棵子树"（目录含子目录/API/模板，API 含模板）一次性快照进
  audit_logs.snapshot_before，单条即一次可还原的删除单元。
还原时用快照重建（新 ID），目录/接口重名不校验（用户可后续整理）；
  模板 is_default 按快照原样恢复（重建的 API 上约束自洽）。
老格式快照（只有单行字段、无 tree/examples）仍按空壳重建，保证向后兼容。
"""

from __future__ import annotations

import asyncio

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.directory_conflicts import (
    is_duplicate_directory_name, name_taken_error,
)
from app.models.api import Api
from app.models.directory import Directory
from app.models.example import ApiExample
from app.schemas.api import ApiRead
from app.schemas.directory import DirectoryRead
from app.schemas.example import ExampleRead
from app.template import faker_locales

# 快照上的"禁止一键还原"标记。AI 助手删除（C7）明确不提供撤销
# （卡片 recoverable=False），但快照会被页当成可还原对象。
# 更关键的是：项目/接口的级联删除面包含数据源、令牌、评论、AI 会话等
# 不在快照结构里的数据，恢复只能还原骨架 —— 返回"已还原"就是假成功。
# 标记由 write_actions 在删除时写入，还原入口据此明确拒绝。
RESTORE_BLOCKED_KEY = "__restore_blocked__"


def _reject_blocked(
    snapshot: dict[str, Any], *, allow: tuple[str, ...] = (),
) -> None:
    """blocked 快照的唯一判据点。

        ``allow`` 只放行**精确值匹配**的标记：V2
        ``project.undo_delete`` 是 AI 删除的撤销入口，消费的正是
        ``ai_assistant_delete`` 留痕快照；产品 /audit restore 路径不传
        allow，行为不变（继续拒绝）。放行集合必须逐个列值，不能传 True/
        "any" 之类开关——那种开关一旦被复用就等于把标记废掉。
    """
    marker = snapshot.get(RESTORE_BLOCKED_KEY)
    if not marker or marker in allow:
        return
    from app.errors import AppError, ErrorCode

    raise AppError(
        ErrorCode.BAD_REQUEST,
        "这条审计来自 AI 助手删除，快照仅用于留痕，不支持一键还原",
        key="errors.audit.aiDeleteNotRestorable",
    )


def example_kwargs(snapshot: dict[str, Any], *, api_id: int, force_non_default: bool) -> dict[str, Any]:
    """从快照拼 ApiExample 构造参数（与克隆/导入同字段集，防 parity 漂移）。"""
    return {
        "api_id": api_id,
        "name": snapshot.get("name") or "默认响应",
        "match_headers": snapshot.get("match_headers"),
        "match_query": snapshot.get("match_query"),
        "match_body": snapshot.get("match_body"),
        "match_mode": snapshot.get("match_mode") or "all",
        "match_path_params": snapshot.get("match_path_params"),
        "pre_steps": snapshot.get("pre_steps"),
        "status_code": snapshot.get("status_code", 200),
        "response_headers": snapshot.get("response_headers"),
        "response_body": snapshot.get("response_body"),
        "response_format": snapshot.get("response_format"),
        "response_delay": snapshot.get("response_delay", 0),
        "delay_strategy": snapshot.get("delay_strategy", "none"),
        "delay_min": snapshot.get("delay_min"),
        "delay_max": snapshot.get("delay_max"),
        # 展示档位随快照还原；旧快照没有该键时回落 None（继承资源库）。
        # 与版本回滚“缺键保留当前值”不同是有意的：回收站是重建已删除行，
        # 版本回滚是改现有行；两者对“未知旧值”的安全方向相反。
        "asset_delivery": snapshot.get("asset_delivery"),
        "is_recorded": bool(snapshot.get("is_recorded", False)),
        "sort_order": snapshot.get("sort_order", 0) or 0,
        "is_default": False if force_non_default else bool(snapshot.get("is_default")),
    }


async def dump_api_full(session: AsyncSession, api: Api) -> dict[str, Any]:
    """API 全量快照：自身字段 + 全部模板。"""
    examples = (
        (await session.execute(select(ApiExample).where(ApiExample.api_id == api.id)))
        .scalars()
        .all()
    )
    snap: dict[str, Any] = ApiRead.model_validate(api).model_dump(mode="json")
    # ApiRead 暂未暴露 sort_order 时也要带上，否则还原/克隆链路丢排序
    snap.setdefault("sort_order", api.sort_order or 0)
    snap["examples"] = [
        ExampleRead.model_validate(e).model_dump(mode="json") for e in examples
    ]
    return snap


async def dump_directory_tree(session: AsyncSession, directory: Directory) -> dict[str, Any]:
    """目录子树快照：{"directory": ..., "subdirectories": [...], "apis": [...]}，递归。"""
    children = (
        (
            await session.execute(
                select(Directory)
                .where(
                    Directory.project_id == directory.project_id,
                    Directory.parent_id == directory.id,
                )
                .order_by(Directory.id)
            )
        )
        .scalars()
        .all()
    )
    apis = (
        (
            await session.execute(
                select(Api)
                .where(
                    Api.project_id == directory.project_id,
                    Api.directory_id == directory.id,
                )
                .order_by(Api.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "directory": DirectoryRead.model_validate(directory).model_dump(mode="json"),
        "subdirectories": [await dump_directory_tree(session, c) for c in children],
        "apis": [await dump_api_full(session, a) for a in apis],
    }


async def restore_example_from_snapshot(
    session: AsyncSession,
    snapshot: dict[str, Any],
    *,
    api_id: int | None = None,
    force_non_default: bool = True,
) -> ApiExample:
    """用模板快照重建模板。单条 example 还原默认 force 非默认（防顶掉现默认）；
    API/目录整树还原时传 force_non_default=False，按快照原样恢复（新 API 上自洽）。
    api_id 显式传入时优先（整树重建场景快照里没有新 id）。"""
    _reject_blocked(snapshot)
    if api_id is None:
        api_id = snapshot.get("api_id")
    if api_id and force_non_default:
        api = (
            await session.execute(select(Api).where(Api.id == api_id))
        ).scalar_one_or_none()
        if api is None:
            from app.errors import AppError, ErrorCode

            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"原 API {api_id} 已不存在，请先还原对应 API",
                key="errors.recycle.apiGone",
                params={"p1": str(api_id)},
            )
    # 还原同样是"复制已存数据"，静态体检 + 响亮日志
    from app.services.copy_guard import warn_unsafe_copy

    warn_unsafe_copy(snapshot, "还原响应模板")
    kwargs = example_kwargs(snapshot, api_id=api_id, force_non_default=force_non_default)
    # 老快照无 sort_order 时单条还原应挂到末尾，而非顶到最前（0）
    if "sort_order" not in snapshot and force_non_default and api_id:
        from sqlalchemy import func as _sa_func

        _max = (
            await session.execute(
                select(_sa_func.max(ApiExample.sort_order)).where(
                    ApiExample.api_id == api_id
                )
            )
        ).scalar() or 0
        kwargs["sort_order"] = _max + 1
    from app.services.upstream_snapshots import (
        refs_for_save_template, refs_to_column,
    )

    _report: list[bool] = []
    _refs = await asyncio.to_thread(
        refs_for_save_template,
        kwargs.get("response_body"), kwargs.get("response_headers"),
        report=_report,
    )
    kwargs["upstream_refs"] = None if _report else refs_to_column(_refs)
    example = ApiExample(**kwargs)
    example._upstream_refs_precomputed = True
    session.add(example)
    await session.flush()
    await session.refresh(example)
    return example


async def restore_api_from_snapshot(
    session: AsyncSession,
    project_id: int,
    snapshot: dict[str, Any],
    *,
    directory_id: int | None = None,
) -> Api:
    """用 API 快照重建接口（含快照里的模板，原样恢复 is_default）。

    目标目录用**锁定读**复核（P1-3，零外键，见 ``services.directory_locks``）：
    快照里的旧 ``directory_id`` 可能已被删除或移到别的项目。不存在时还原到
    根（0）——把接口写到一个悬空目录 id 下，列表里看不见、删目录也带不走。
    """
    _reject_blocked(snapshot)
    from app.services.copy_guard import warn_unsafe_copy

    warn_unsafe_copy(snapshot, "还原接口")
    target_directory_id = (
        directory_id if directory_id is not None
        else (snapshot.get("directory_id", 0) or 0)
    )
    if target_directory_id:
        from app.services.directory_locks import lock_directory_for_write

        locked = await lock_directory_for_write(
            session, target_directory_id, project_id=project_id)
        if locked is None:
            target_directory_id = 0
    api = Api(
        project_id=project_id,
        directory_id=target_directory_id,
        method=snapshot["method"],
        path=snapshot["path"],
        match_type=snapshot.get("match_type", "exact"),
        priority=snapshot.get("priority", 0),
        sort_order=snapshot.get("sort_order", 0) or 0,
        name=snapshot.get("name"),
        description=snapshot.get("description"),
        # Api 级前后置（0037）：老快照缺键 → None（向后兼容）
        pre_steps=snapshot.get("pre_steps"),
        post_steps=snapshot.get("post_steps"),
    )
    session.add(api)
    await session.flush()
    await session.refresh(api)
    for ex_snap in snapshot.get("examples") or []:
        await restore_example_from_snapshot(
            session, ex_snap, api_id=api.id, force_non_default=False
        )
    await session.refresh(api)
    return api


async def _restore_tree_node(
    session: AsyncSession, project_id: int, node: dict[str, Any], parent_id: int
) -> Directory:
    d_snap = node.get("directory") or {}
    directory = Directory(
        project_id=project_id,
        parent_id=parent_id,
        name=d_snap.get("name") or "已还原目录",
    )
    name = directory.name
    session.add(directory)
    try:
        await session.flush()
    except IntegrityError as exc:
        if not is_duplicate_directory_name(exc):
            raise
        await session.rollback()
        raise name_taken_error(name) from exc
    await session.refresh(directory)
    for child in node.get("subdirectories") or []:
        await _restore_tree_node(session, project_id, child, directory.id)
    for api_snap in node.get("apis") or []:
        await restore_api_from_snapshot(
            session, project_id, api_snap, directory_id=directory.id
        )
    return directory


async def restore_directory_tree(
    session: AsyncSession, project_id: int, snapshot: dict[str, Any]
) -> Directory:
    """用目录树快照重建整棵子树。快照须为 dump_directory_tree 形态
    （{"directory", "subdirectories", "apis"}），重建到原 parent_id 下。

    原父目录用**锁定读**复核（P1-3）：它可能已被删除或移走。不存在时重建到
    根（0），不写悬空 parent_id（零外键，见 ``services.directory_locks``）。
    """
    node = {"directory": snapshot.get("directory") or snapshot,
            "subdirectories": snapshot.get("subdirectories") or [],
            "apis": snapshot.get("apis") or []}
    parent_id = (node["directory"].get("parent_id", 0)) or 0
    if parent_id:
        from app.services.directory_locks import lock_directory_for_write

        locked = await lock_directory_for_write(
            session, int(parent_id), project_id=project_id)
        if locked is None:
            parent_id = 0
    return await _restore_tree_node(session, project_id, node, parent_id)


async def dump_project_full(session: AsyncSession, project) -> dict[str, Any]:
    """项目全量快照：自身 + 根目录树 + 根接口 + 成员。"""
    from app.models.project import ProjectMember
    from app.schemas.project import ProjectRead

    roots = (
        (
            await session.execute(
                select(Directory)
                .where(Directory.project_id == project.id, Directory.parent_id == 0)
                .order_by(Directory.id)
            )
        )
        .scalars()
        .all()
    )
    root_apis = (
        (
            await session.execute(
                select(Api)
                .where(Api.project_id == project.id, Api.directory_id == 0)
                .order_by(Api.id)
            )
        )
        .scalars()
        .all()
    )
    members = (
        (await session.execute(select(ProjectMember).where(ProjectMember.project_id == project.id)))
        .scalars()
        .all()
    )
    snap: dict[str, Any] = ProjectRead.model_validate(project).model_dump(mode="json")
    snap["directories"] = [await dump_directory_tree(session, d) for d in roots]
    snap["root_apis"] = [await dump_api_full(session, a) for a in root_apis]
    # 角色必须进快照：只存 user_id 时，还原会落
    # ProjectMember.role 的默认值 member —— 原 viewer 被静默提升为可写，
    # 原 admin 被降级。role 是授权状态，属于"删了再还原不能变"的字段。
    snap["members"] = [
        {
            "user_id": m.user_id,
            "role": m.role if m.role in ("member", "viewer", "admin") else "viewer",
        }
        for m in members
    ]
    return snap


def _restored_faker_locale(value: Any) -> str:
    """快照里的假数据语言 → 可落库的值；非法/缺失退回默认。

    快照是历史数据：可能是 null、非字符串（TypeError → 500）、上游 Faker
    已删掉 / 超长的 locale（MySQL 1406 → 500）。就算落进去，更新接口也会
    拒绝这个值，用户再也改不回去 —— 一律在还原时收敛成受支持的值。

    长度上限**从列定义取**而不是抄字面量 10：将来加宽列时这里自动跟上，
    反过来也不会出现「sanitizer 放行、DB 拒收」的裂缝。
    """
    from app.models.project import Project

    max_len = Project.__table__.c.faker_locale.type.length or 0
    if isinstance(value, str):
        # 旧快照可能带空白（手工编辑/第三方写入）：先 strip 再判定，
        # 否则 " en " 会被当成非法值丢掉。
        value = value.strip()
        if len(value) <= max_len and faker_locales.is_supported(value):
            return value
    return faker_locales.DEFAULT_LOCALE


async def restore_project_from_snapshot(
    session: AsyncSession, snapshot: dict[str, Any], *, fallback_owner_id: int,
    allow_blocked: tuple[str, ...] = (),
) -> Any:
    """用项目快照重建项目（新 ID）。code 冲突自动加 -restored 后缀；
        原负责人不存在则由操作人接管；成员仅恢复仍存在的用户。

        ``allow_blocked`` 只给 AI 删除撤销入口（V2 ``project.undo_delete``）传；
        产品页的还原路径保持默认值 → 仍拒绝 AI 留痕快照。
    """
    _reject_blocked(snapshot, allow=allow_blocked)
    from app.models.project import Project, ProjectMember
    from app.models.user import User
    from app.schemas.project import LEGACY_DEFAULT_LOG_RETENTION_DAYS

    base = str(snapshot.get("code") or "restored")[:50]
    code, i = base, 2
    while (
        await session.execute(select(Project.id).where(Project.code == code))
    ).scalar_one_or_none() is not None:
        suffix = "-restored" if i == 2 else f"-restored-{i}"
        code = f"{base[: 50 - len(suffix)]}{suffix}"
        i += 1
    owner_id = snapshot.get("owner_id") or fallback_owner_id
    if (
        await session.execute(select(User.id).where(User.id == owner_id))
    ).scalar_one_or_none() is None:
        owner_id = fallback_owner_id
    project = Project(
        code=code,
        name=snapshot.get("name") or code,
        description=snapshot.get("description"),
        global_headers=snapshot.get("global_headers"),
        cors_origins=snapshot.get("cors_origins"),
        fallback_upstream=snapshot.get("fallback_upstream"),
        record_misses=bool(snapshot.get("record_misses", False)),
        owner_id=owner_id,
        is_public=bool(snapshot.get("is_public")),
        is_disabled=bool(snapshot.get("is_disabled", False)),
        # 还原要带回假数据语言（D22 相邻）：不带就是「删项目顺手把语言重置成
        # 中文」。老快照没有这个键 → 退回默认 zh_CN（当年的默认值）。
        # 快照是历史数据，值可能不是字符串（TypeError）或已下线/超长
        # （MySQL 1406 → 500）；非法一律退回默认，不让还原被一份脏快照卡死。
        faker_locale=_restored_faker_locale(snapshot.get("faker_locale")),
        # 还原要**带回**保留期，不带就是「删项目顺手把保留策略清了」。
        # 老快照（没有这个键）退回当年默认 90，不能退回今天的新建默认 30；
        # 键存在但为 null 则是当年就是「永久保留」，照原样保留。
        log_retention_days=snapshot.get(
            "log_retention_days", LEGACY_DEFAULT_LOG_RETENTION_DAYS
        ),
    )
    session.add(project)
    await session.flush()
    await session.refresh(project)
    for m in snapshot.get("members") or []:
        uid = (m or {}).get("user_id")
        if not uid or uid == owner_id:
            continue
        exists = (
            await session.execute(select(User.id).where(User.id == uid))
        ).scalar_one_or_none()
        if exists is None:
            continue
        # 旧快照没有 role：不能默认 member（那是把未知的只读成员提升为可写）。
        # 缺省按 viewer 恢复，宁可少给权限，也不静默提权。
        role = (m or {}).get("role")
        if role not in ("member", "viewer", "admin"):
            role = "viewer"
        session.add(ProjectMember(project_id=project.id, user_id=uid, role=role))
    for node in snapshot.get("directories") or []:
        d_snap = node.get("directory") or {}
        if (d_snap.get("parent_id", 0) or 0) != 0:
            continue  # 脏快照防御：顶层只收 parent 0
        await _restore_tree_node(session, project.id, node, 0)
    for api_snap in snapshot.get("root_apis") or []:
        await restore_api_from_snapshot(session, project.id, api_snap, directory_id=0)
    await session.flush()
    return project
