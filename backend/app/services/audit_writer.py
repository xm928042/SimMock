"""日志写入器。

与 log_writer 不同，write_audit 不自行 commit —— 调用方在业务操作的
同一事务中 commit，保证「业务操作成功 = 记录落库」的原子性。

快照瘦身
``snapshot_before/after`` 存的是资源对象的**完整** JSON，其中 ``response_body``
这类载荷字段可以任意大。实测库里 id=844 一行的 ``snapshot_after`` 有
16,000,425 字节（15.3MB，全表 15.85MB 的 96%）—— 一条记录吃掉整张表。
后果不只是占空间：任何「把这些宽列拖进排序」的分页都会撞上 MySQL
``ERROR 1038 Out of sort memory``（``sort_buffer_size`` 默认 256KB，装不下单行），
冒泡成通用 500。

所以超过阈值的字符串值会被替换成一个**显式标记**：

    {"__truncated__": true, "original_bytes": 16000005}

其余字段一个不少 —— 要回答的是「谁、什么时候、把哪些配置从什么改成什么」，
配置字段就是关键数据；载荷正文不是。

为什么标记必须是对象、不能是「截断后的字符串」
前端 ``auditDiff.ts`` 对 ``typeof === 'object'`` 走 JSON 分支、对字符串走
「短串/长串」分支。截断后的字符串在界面上**看起来和真值一模一样**
这就是本项目吃过两次的「绿灯 + 静默」陷阱的新形态：用户以为看到了改后的正文，
其实那是前 256KB。做成对象后界面明确显示「已截断」，不可能被误认。

为什么阈值按**字节**而不是字符
本项目已经吃过字符/字节差的亏（``VALUE_MAX_BYTES``：21846 个汉字 = 65538 字节，
过了 60000 字符的线却撞上 MySQL 1406）。表要bound的是**存储**，所以按
UTF-8 字节数判，与列型（``mediumtext``）的约束口径一致。

阈值取 256KiB 的依据（实测分布，非拍脑袋）：现存 154 个带响应体的示例，
平均 52,084 字符，**只有 2 个超过 262,144 字节**（都是 ~3MB 的那两条），
即 98.7% 的正常使用完全不受影响。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog
from app.models.user import User

#: 单个字符串字段在快照里的字节上限（256 KiB）。超出的整条替换成
#: data:`_TRUNCATED_KEY` 标记，不留预览 —— 预览既会再次撑大行，又会诱使人
#: 把它当成真值。真正的数据在资源表里，只需要说清「这里被截断过」。
MAX_SNAPSHOT_FIELD_BYTES = 262_144

#: 截断标记的键名。带前后下划线是为了不与真实业务字段名相撞。
_TRUNCATED_KEY = "__truncated__"


def _shrink(value: Any, path: str, out: list[str]) -> Any:
    """递归把超限字符串换成截断标记；把被截断的字段路径记进 ``out``。"""
    if isinstance(value, str):
        # 按字节判：见模块 docstring「为什么阈值按字节而不是字符」
        nbytes = len(value.encode("utf-8", "surrogatepass"))
        if nbytes > MAX_SNAPSHOT_FIELD_BYTES:
            out.append(path)
            return {
                _TRUNCATED_KEY: True,
                "original_bytes": nbytes,
                "original_chars": len(value),
                "limit_bytes": MAX_SNAPSHOT_FIELD_BYTES,
            }
        return value
    if isinstance(value, dict):
        return {k: _shrink(v, f"{path}.{k}" if path else str(k), out)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_shrink(v, f"{path}[{i}]", out) for i, v in enumerate(value)]
    # int / bool / None / float / datetime 之类：原样
    return value


def shrink_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """把快照里超限的字符串字段换成截断标记。None / 空 dict 原样返回。"""
    if not snapshot:
        return snapshot
    out: list[str] = []
    shrunk = _shrink(snapshot, "", out)
    return shrunk


def truncated_fields(snapshot: dict[str, Any] | None) -> list[str]:
    """列出快照里被截断的字段路径（点号路径，数组带下标）。

    还原前必须查这个：截断过的快照**不能**拿去还原 —— 那会把一个被砍掉尾部的
    响应体写回示例，造成真实的数据损坏。宁可明确拒绝，也不静默写半份。
    """
    if not snapshot:
        return []

    found: list[str] = []

    def _walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            if value.get(_TRUNCATED_KEY) is True:
                found.append(path or "(根)")
                return
            for k, v in value.items():
                _walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                _walk(v, f"{path}[{i}]")

    _walk(snapshot, "")
    return found


async def write_audit(
    session: AsyncSession,
    *,
    project_id: int | None,
    user: User | str,
    action: str,
    resource_type: str,
    resource_id: int | None,
    resource_name: str,
    snapshot_before: dict[str, Any] | None,
    snapshot_after: dict[str, Any] | None,
    ai_step_id: int | None = None,
) -> AuditLog:
    """写入一条日志（不 commit，由调用方提交事务）。

        快照在**这里**瘦身（而不是各调用方自己处理）：这里是唯一必经之路，
        放外面迟早有调用方漏掉 —— 而漏掉的后果就是又一条 15MB 的行。

        Args:
            session: 当前数据库会话
            project_id: 所属项目 ID；系统级操作（如个人授权）可为 None
            user: 当前操作用户 ORM 对象，或 "token:<name>"（API Token 调用，user_id 记空）
            action: create / update / delete
            resource_type: project / api / example / directory / member
            resource_id: 资源主键（删除后可设为 None）
            resource_name: 资源可读名称
            snapshot_before: 变更前 JSON（create 时为 None）；超限字段会被截断标记
            snapshot_after: 变更后 JSON（delete 时为 None）；超限字段会被截断标记
            ai_step_id: AI 工作流步骤 id；``None`` 时从执行上下文读取。
                显式传值优先，便于非 contextvar 调用点覆盖。
    """
    if isinstance(user, str):
        user_id, username = None, user[:50]
    else:
        user_id, username = user.id, user.username
    # AI 步骤执行期间的归因。用 contextvar 而不是给 17 个工具
    # executor 加参数；显式传入的 ai_step_id 优先，保证少数特殊调用点能覆盖。
    if ai_step_id is None:
        from app.services.ai_assistant.v2.execution_context import (
            current_step_context,
        )

        context = current_step_context()
        if context is not None:
            ai_step_id = context.step_id
    # 名称也在这里收口：此前各路由各写各的，超长 API
    # path（最长 255）撞上 resource_name String(200) → MySQL 1406 → 整个
    # 业务请求 500。名称只是展示名，截断不丢关键信息；长度从列定义取。
    # None 保持 None（列本身 nullable），不把缺失名称变成空字符串。
    if resource_name is not None:
        name_max = AuditLog.__table__.c.resource_name.type.length or 0
        resource_name = str(resource_name)
        if name_max:
            resource_name = resource_name[:name_max]
    log = AuditLog(
        project_id=project_id,
        user_id=user_id,
        username=username,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        snapshot_before=shrink_snapshot(snapshot_before),
        snapshot_after=shrink_snapshot(snapshot_after),
        ai_step_id=ai_step_id,
    )
    session.add(log)
    return log
