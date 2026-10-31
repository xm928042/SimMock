"""手动级联删除工具。

部署到无 REFERENCES 权限的共享 MySQL 时，DDL 不创建外键约束，
数据库不会自动 ON DELETE CASCADE。本模块在应用层补齐级联删除，
保证删项目 / 删用户时子表数据被正确清理，行为与有外键时一致。

本模块有两档：
- :func:`cascade_delete_projects` / :func:`cascade_delete_apis` —— 整套级联；
- :func:`purge_interface_variables_for_apis` —— **聚焦**清理（无返回值），给那些
  「自己已有删除流程、只是需要带走变量行」的路由用（删接口的 5 条路径见该函数
  docstring 与 tests/test_bank_variable_cascade.py 的接线用例）。
"""

from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_capability_grant import AICapabilityGrant
from app.services.ai_chain_cleanup import (
    detach_ai_actions_for_projects,
    purge_ai_conversations,
)
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_conversation import AIConversation
from app.models.ai_usage import AIUsage
from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog  # noqa: F401  (0010 起审计不随项目删除；保留 import 供类型参考)
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.data_source import DataSource
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.preset_grant import AIConfigGrant, DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.project_token import ProjectApiToken
from app.models.upstream_snapshot import UpstreamSnapshot


async def purge_interface_variables_for_apis(
    session: AsyncSession, api_ids: list[int]
) -> None:
    """删除一组接口名下的 **interface 级变量行**（无返回值，纯副作用）。

    契约说明（2026-10-13）：本函数曾返回删除行数，但四个调用方无一读取它
    （复审 Minor-2：宣称返回却没人用，是"看着像有反馈、其实没人看"的死接口）。
    删掉返回值而不是补一条测试去钉它 —— 真要观测删了多少行，调用方自己
    ``select count`` 更直观，也不必让每个调用点背一个没人看的 int。

    这是「删接口」路径的**聚焦清理**：动 bank_variables 与上游快照（0053），不碰别的实体 ——
    调用方各自保留原有的删除语义（有的还要删 ApiExample、写审计、重建目录）。

    为什么每条删接口路径都必须调它：`api_id` **没有外键**（2026-10-13 裁决，
    见 app/models/bank_variable.py 的 api_id 注释），模型层也没有 relationship
    兜底，所以删接口**不会**带走它的 interface 变量行。不调 = 孤儿行：
    `api_key` 生成列里存的还是那个已不存在的 api_id，而唯一约束是
    (project_id, api_key, name) —— **新接口拿到同一个 id 时，孤儿会出现在
    别人的接口变量列表里**（与 0042 快照表「孤儿浮现在新项目」同一个失效模式）。

    与 :func:`cascade_delete_apis` 的分工：那个是「接口级联删除」的全套
    （含 api_examples 与 apis 本身），供 cascade_delete_projects 与需要整段
    级联的调用方使用；本函数只负责变量这一块，给「已经有自己删除流程」的
    路由复用。**两边的谓词必须是同一份**，所以 cascade_delete_apis 也调本函数，
    而不是各写一遍 `BankVariable.api_id.in_(...)`。
    """
    if not api_ids:
        return
    await session.execute(
        delete(BankVariable).where(BankVariable.api_id.in_(api_ids))
    )
    # 上游快照（0053）同样按 api_id 清：所有"直接 delete(Api)"的真实路由都
    # 调本函数（apis.py/tree.py/directories.py/port.py），放在这里一处覆盖全部，
    # 避免"只在 cascade_delete_apis 里清"的假绿（第 13 轮审计 P2）。
    await purge_upstream_snapshots_for_apis(session, api_ids)


async def purge_upstream_snapshots_for_apis(
    session: AsyncSession, api_ids: list[int],
) -> None:
    """删除一组接口名下的上游快照（0053）。

    所有"直接 delete(Api)"的真实路由都必须调它：快照按 api_id/example_id
    存，删接口后若不清就是孤儿行 —— 占项目 5000 行 cap、id 复用时 TTL 内
    可能读到陈旧数据（第 13 轮测试 P2）。
    """
    if not api_ids:
        return
    await session.execute(
        delete(UpstreamSnapshot).where(
            UpstreamSnapshot.api_id.in_(api_ids)
        )
    )


async def purge_upstream_snapshots_for_examples(
    session: AsyncSession, example_ids: list[int],
) -> None:
    """删除一组模板名下的上游快照（删单个/批量模板时用）。"""
    if not example_ids:
        return
    await session.execute(
        delete(UpstreamSnapshot).where(
            UpstreamSnapshot.example_id.in_(example_ids)
        )
    )


async def purge_comments_for_apis(
    session: AsyncSession, api_ids: list[int]
) -> None:
    """删除一组接口及其模板名下的评论（comments）。

    **必须在 `delete(ApiExample)` 之前调用**：评论可能挂在模板上
    （``example_id``），模板随接口一起删；等模板删完再查 ``api_examples``
    就找不到这些 id 了，这些评论会成孤儿。所以本函数**不是**塞进
    :func:`purge_interface_variables_for_apis` 里，而是各调用点显式前置
    （6 个删接口路径的接线位置见 tests/test_comment_cascade.py）。

    为什么每条删接口路径都必须调它：``comments.api_id`` /
    ``comments.example_id`` 在模型里声明的是 ``ON DELETE CASCADE``，但
    ``mockapi_schema.sql`` 建的生产库**零外键**（无 REFERENCES 权限的共享库
    场景），那条 CASCADE 在生产库上是死参数；模型也没有 relationship 兜底。

    不调的后果不止「垃圾行」：``app/routers/comments.py`` 删评论时要
    ``select(Project)`` 取 ``owner_id`` 做权限判定，项目已删 → 模型里的
    ``project_id`` 外键在库上不存在 → 评论成孤儿 → ``NoResultFound`` →
    **DELETE /comments/{id} 直接 500**。孤儿评论还会污染评论列表与统计口径。
    """
    if not api_ids:
        return
    await session.execute(delete(Comment).where(Comment.api_id.in_(api_ids)))
    await session.execute(
        delete(Comment).where(
            Comment.example_id.in_(
                select(ApiExample.id).where(ApiExample.api_id.in_(api_ids))
            )
        )
    )


async def purge_comments_for_examples(
    session: AsyncSession, example_ids: list[int]
) -> None:
    """删除一组模板名下的评论（删单个 / 批量模板时用）。

    同样必须在 ``delete(ApiExample)`` **之前**调用：删完模板就查不到
    ``example_id`` 与模板的对应关系，只能按 id 精确删。
    """
    if not example_ids:
        return
    await session.execute(
        delete(Comment).where(Comment.example_id.in_(example_ids))
    )


async def purge_example_versions_for_examples(
    session: AsyncSession, example_ids: list[int]
) -> None:
    """删除一组模板的**历史版本行**（``example_versions.example_id`` CASCADE）。

    生产库零外键，DB 不兜底：删模板不清版本，版本行就永久残留（每条含一份
    完整响应体快照，是这套表里最占空间的孤儿）。
    """
    if not example_ids:
        return
    await session.execute(
        delete(ExampleVersion).where(ExampleVersion.example_id.in_(example_ids))
    )


async def purge_example_versions_for_apis(
    session: AsyncSession, api_ids: list[int]
) -> None:
    """删除一组接口名下**全部模板的历史版本行**。

    **必须在 ``delete(ApiExample)`` 之前调用** —— 版本行只能靠
    ``example_id in (select id from api_examples where api_id in ...)`` 反查，
    模板行删掉之后就再也定位不到它们了。
    """
    if not api_ids:
        return
    await session.execute(
        delete(ExampleVersion).where(
            ExampleVersion.example_id.in_(
                select(ApiExample.id).where(ApiExample.api_id.in_(api_ids))
            )
        )
    )


async def cascade_delete_apis(session: AsyncSession, api_ids: list[int]) -> None:
    """级联删除一组接口及其 interface 级变量行。

    删除顺序（子表在前）：example_versions → api_examples → bank_variables → apis。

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

    from app.services.example_defaults import lock_apis_for_delete

    # 与默认 Stub 保存统一「父 Api → 子 example」锁序，避免 1213。
    await lock_apis_for_delete(session, api_ids)
    # 上游响应快照（0053）：按 api_id 显式清；否则删接口后成孤儿行，
    # 占用项目 5000 行 cap，id 复用时 TTL 内可能串读（第 13 轮测试 P3-2）。
    await purge_upstream_snapshots_for_apis(session, api_ids)
    # 评论（comments）：模型声明 api/example 两个 CASCADE，生产库零外键，
    # 必须显式清；且必须在 delete(ApiExample) 之前（模板行还在才查得到
    # 挂在模板上的评论）。
    await purge_comments_for_apis(session, api_ids)
    # 模板历史版本（example_versions）：同理，必须在 delete(ApiExample) 之前。
    await purge_example_versions_for_apis(session, api_ids)
    await session.execute(
        delete(ApiExample).where(ApiExample.api_id.in_(api_ids))
    )
    # 谓词只此一处（见 purge_interface_variables_for_apis 的 docstring）
    await purge_interface_variables_for_apis(session, api_ids)
    await session.execute(delete(Api).where(Api.id.in_(api_ids)))


async def purge_ai_chain_for_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """删项目时清掉 AI 侧**整条链**（会话/消息/授权/项目域配置）。

    这 5 张表在模型上都对 projects 声明了 ``ON DELETE CASCADE``，但生产库
    （``mockapi_schema.sql`` 零外键）没有 DB 兜底，漏掉就是孤儿行。顺序：
    项目归属授权 → 消息 → 会话归属授权 → 动作归属置空 → 会话 → 配置授权
    → 项目域配置（动作行要比会话活得久，所以只置空、不删除）。

    ``ai_configs`` 只删 ``project_id`` 非空的（项目自建配置）；系统域配置
    （``scope='system'``，``project_id IS NULL``）是全局共享的，绝不能被某个
    项目删掉带走 —— 授权行由上面两趟按 ``project_id`` 清掉即可。
    """
    conv_ids = list((await session.execute(
        select(AIConversation.id).where(
            AIConversation.project_id.in_(project_ids)
        )
    )).scalars().all())
    # 能力授权挂在会话上（conversation_id CASCADE），也可能直接挂项目
    # （全局会话 + 项目作用域）。零外键部署两条都没有 DB 兜底：项目归属
    # 在这里清，会话归属由 purge_ai_conversations 按会话清（第二轮审计 P0-1）。
    await session.execute(
        delete(AICapabilityGrant).where(
            AICapabilityGrant.project_id.in_(project_ids)
        )
    )
    # 消息 → 会话归属授权 → 动作归属置空 → 会话（共用原语，防三条删除
    # 路径漂移；第三轮审计 P1-1/P2-4）。
    await purge_ai_conversations(session, conv_ids)
    await session.execute(
        delete(AIConfigUserGrant).where(
            AIConfigUserGrant.project_id.in_(project_ids)
        )
    )
    await session.execute(
        delete(AIConfigGrant).where(AIConfigGrant.project_id.in_(project_ids))
    )
    await session.execute(
        delete(AIConfig).where(
            AIConfig.project_id.in_(project_ids),
            AIConfig.project_id.is_not(None),
        )
    )


async def purge_datasource_chain_for_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """删项目时清掉数据银行侧的行（个人授权 → 项目授权 → 数据源）。

    ``data_sources`` / ``datasource_user_grants`` / ``datasource_preset_grants``
    对 projects 都是 ``ON DELETE CASCADE``，生产库零外键，必须显式清。
    **不动 ``datasource_presets``** —— 预设是系统级共享资源，不随项目删除。
    """
    await session.execute(
        delete(DataSourceUserGrant).where(
            DataSourceUserGrant.project_id.in_(project_ids)
        )
    )
    await session.execute(
        delete(DataSourcePresetGrant).where(
            DataSourcePresetGrant.project_id.in_(project_ids)
        )
    )
    await session.execute(
        delete(DataSource).where(DataSource.project_id.in_(project_ids))
    )


async def cascade_delete_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """级联删除一组项目及其全部子表记录。

    删除顺序（子表在前，避免残留引用）：
    assets → api_examples → bank_variables(interface) → apis → directories
    → bank_variables(global) → comments → ai_usage → project_members
    → audit_logs → upstream_snapshots → bank_operations
    → ai(消息→会话→用户授权→项目授权→项目域配置)
    → datasource(个人授权→项目授权→数据源) → project_tokens → projects
    其中 assets 与 api_examples 两段彼此独立：无外键互引、谓词互不引用，
    最终行集与先后无关，此处顺序只是阅读一致性（父表排在被引用子表之后），
    不承载功能约束。若将来引入跨表校验（如删除前检查是否仍被引用），
    需重新评估该顺序。
    request_logs 不带外键、不级联，保留原行为（project_id 留空指向已删项目）。
    """
    if not project_ids:
        return

    # AI 动作审计行必须比被审计对象活得久：必须在**任何删除之前**把归属键
    # 置空。有外键的库里删 Project 会立刻级联删掉会话，之后再按会话子查询
    # 就找不到 id 了（第三轮审计 P2-1）；零外键库则根本没有 DB 兜底。
    await detach_ai_actions_for_projects(session, project_ids)

    api_ids = [
        aid
        for (aid,) in (
            await session.execute(
                select(Api.id).where(Api.project_id.in_(project_ids))
            )
        ).all()
    ]
    # 见 docstring：此顺序仅为阅读一致性，非功能约束
    from app.services.example_defaults import lock_apis_for_delete

    # 删项目会级联删 Stub；先锁父 API，避免与"保存默认 Stub"的
    # 父→子加锁顺序相反（R4 P1-4 死锁）。
    await lock_apis_for_delete(session, api_ids)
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
    # 评论（comments）与 AI 用量（ai_usage）：模型声明 project_id 上 ON DELETE
    # CASCADE，生产库（mockapi_schema.sql 零外键）没有兜底，漏了就是孤儿行。
    # 这里按 project_id 一把删：cascade_delete_apis 只带走了挂在接口/模板上的
    # 评论（api_id / example_id 非空），项目级评论（两者皆 NULL）不在它的谓词里。
    await session.execute(
        delete(Comment).where(Comment.project_id.in_(project_ids))
    )
    await session.execute(
        delete(AIUsage).where(AIUsage.project_id.in_(project_ids))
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
    # 上游响应快照（0053）：临时数据，但按项目隔离；项目删了必须显式清，
    # 否则成永久孤儿行（每项目最多 5000 行，审计 P3-2）。
    await session.execute(
        delete(UpstreamSnapshot).where(
            UpstreamSnapshot.project_id.in_(project_ids)
        )
    )
    # 操作资产（bank_operations）与 AI 会话：操作行对 projects 是 CASCADE，
    # AI 会话对 bank_operations.op_id 也是 CASCADE —— 生产库零外键，两趟都得显式删。
    # 先删操作、再清 AI 链（会话/消息在 purge_ai_chain_for_projects 里按 project_id 走）。
    await session.execute(
        delete(BankOperation).where(BankOperation.project_id.in_(project_ids))
    )
    await purge_ai_chain_for_projects(session, project_ids)
    await purge_datasource_chain_for_projects(session, project_ids)
    # 项目 API Token：随项目失效，模型是 CASCADE，生产库零外键需显式删。
    await session.execute(
        delete(ProjectApiToken).where(ProjectApiToken.project_id.in_(project_ids))
    )
    await session.execute(delete(Project).where(Project.id.in_(project_ids)))
