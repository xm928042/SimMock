"""手动级联删除工具。

部署到无 REFERENCES 权限的共享 MySQL 时，DDL 不创建外键约束，
数据库不会自动 ON DELETE CASCADE。本模块在应用层补齐级联删除，
保证删项目 / 删用户时子表数据被正确清理，行为与有外键时一致。
"""

from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog  # noqa: F401  (0010 起审计不随项目删除；保留 import 供类型参考)
from app.models.bank_operation_capture import BankOperationCaptureCache
from app.models.bank_variable import BankVariable
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember


async def cascade_delete_apis(session: AsyncSession, api_ids: list[int]) -> None:
    """级联删除一组接口及其 interface 级变量行。

    删除顺序（子表在前）：api_examples → bank_variables → apis。

    两张子表分两种情况，但结论一样——**本函数是它们唯一的清理路径**：

    - ``bank_variables``：**模型层就没有 api_id 外键**（2026-10-13 裁决：MySQL
      拒绝「STORED 生成列基列 + CASCADE 外键」，而 conftest 的
      ``create_all`` 在 MySQL 测试模式下也用它建表，声明 FK 会让整条 MySQL
      路径 error）。没有 FK 兜底，漏了这一趟就只剩孤儿行。
    - ``api_examples``：模型层**有** ``api_id → apis`` 的 ON DELETE CASCADE，
      但本模块的存在前提是「部署到无 REFERENCES 权限的共享 MySQL 时 DDL 不建
      外键」（见模块 docstring），那条部署路径上同样没有兜底。

    不调本函数 = 接口没了、它的 interface 变量行还在，而 ``api_key`` 生成列里
    存的正是那个已不存在的 api_id —— 新接口复用同一个 id 时，这些孤儿会出现在
    **别人**的接口变量列表里（与 0042 快照表「孤儿浮现在新项目」同一个失效模式）。

    只删 interface 行（``api_id`` 非空）：global 行属于项目不属于接口，
    删接口不该动它们；确实要连 global 一起清的场景是删项目，走
    :func:`cascade_delete_projects`。
    """
    if not api_ids:
        return

    await session.execute(
        delete(ApiExample).where(ApiExample.api_id.in_(api_ids))
    )
    await session.execute(
        delete(BankVariable).where(BankVariable.api_id.in_(api_ids))
    )
    await session.execute(delete(Api).where(Api.id.in_(api_ids)))


async def cascade_delete_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """级联删除一组项目及其全部子表记录。

    删除顺序（子表在前，避免残留引用）：
    assets → api_examples → bank_variables(interface) → apis → directories
    → bank_variables(global) → project_members → audit_logs → projects
    其中 assets 与 api_examples 两段彼此独立：无外键互引、谓词互不引用，
    最终行集与先后无关，此处顺序只是阅读一致性（父表排在被引用子表之后），
    不承载功能约束。若将来引入跨表校验（如删除前检查是否仍被引用），
    需重新评估该顺序。
    request_logs 不带外键、不级联，保留原行为（project_id 留空指向已删项目）。
    """
    if not project_ids:
        return

    api_ids = [
        aid
        for (aid,) in (
            await session.execute(
                select(Api.id).where(Api.project_id.in_(project_ids))
            )
        ).all()
    ]
    # 见 docstring：此顺序仅为阅读一致性，非功能约束
    await session.execute(
        delete(Asset).where(Asset.project_id.in_(project_ids))
    )
    # api_examples + interface 变量 + apis 三趟（api 级级联，见该函数 docstring）
    await cascade_delete_apis(session, api_ids)
    await session.execute(
        delete(Directory).where(Directory.project_id.in_(project_ids))
    )
    # 0051：bank_variables 零外键（mockapi_schema.sql 全项目不建外键），删项目
    # 必须显式清一趟，且**两个 scope 都要清**——上面 cascade_delete_apis 只带走
    # 了 interface 行（api_id 非空），global 行（api_id 为 NULL）不在它的谓词里。
    # 按 project_id 一把删比"补一遍 global"更稳：项目没了，它的变量行没有
    # 存在理由，无论 scope 叫什么。
    await session.execute(
        delete(BankVariable).where(BankVariable.project_id.in_(project_ids))
    )
    # 0042：捕获快照表**无外键**（mockapi_schema.sql 第 4 行），所以删项目必须
    # 显式清一趟。不清的话这些行会永久留在库里——它们不含真值（B 方案只存
    # 名字/类型/掩码样例），但仍是已删项目的残留数据，而且
    # 「(project_id, operation_id) 复合主键」意味着新项目复用同一个
    # project_id 时可能读到**别人的**快照，preview 会显示来路不明的值。
    await session.execute(
        delete(BankOperationCaptureCache).where(
            BankOperationCaptureCache.project_id.in_(project_ids)
        )
    )
    await session.execute(
        delete(ProjectMember).where(ProjectMember.project_id.in_(project_ids))
    )
    # 审计日志不随项目删除（0010 迁移把 FK 改为 SET NULL）。这里再显式置空
    # project_id 一次：SQLite 连接未开外键时 DB 层 SET NULL 不生效，显式
    # update 保证两种方言行为一致——审计记录必须比被审计对象活得久。
    await session.execute(
        update(AuditLog)
        .where(AuditLog.project_id.in_(project_ids))
        .values(project_id=None)
    )
    await session.execute(delete(Project).where(Project.id.in_(project_ids)))
