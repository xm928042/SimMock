"""V1 写路径的固定 ``v2_only`` 硬门。

决议：全部 7 域已完成 V2 迁移，运行时三态开关与系统设置项
``ai_v1_write_modes``（及「AI 助手」系统设置 Tab）已移除，不再读取
``simmock_system_settings``，也不再提供运行时回退到 V1 的配置阀。

本模块继续作为 V1 写门与 V1 动作卡生成门的**唯一真源**：

生产态全部 7 域固定为 ``v2_only``：V1 写端点一律返回 HTTP 409
  V1 动作卡生成门一律关闭（返回 ``False``）。
仅保留 ``DEFAULT_MODES`` 与 ``MODE_LEGACY`` 常量，供既有回归测试通过
  ``@pytest.mark.pre_migration_v1(...)`` 在内存里临时演练迁移前旧路径语义。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode

# 域清单。
DOMAINS: tuple[str, ...] = (
    "asset",           # 资源库
    "bank_variable",   # 全局变量
    "workbench",       # 工作台：api + api_example
    "bank_operation",  # 数据银行
    "steps",           # 前后置步骤
    "delete",          # 删除
    "project",         # 项目
)

MODE_LEGACY = "v1_legacy_write"
MODE_V2_ONLY = "v2_only"

# D1：C7 删除的 target_type → 所属域。守卫（tests/test_ai_assistant_v1_shutdown.py）
# 钉住它与 write_actions._DELETE_TYPES **集合相等**：新增 target_type 而这里
# 没跟上 → 测试红，避免「新删除类型悄悄绕过门」。
DELETE_TARGET_DOMAINS: dict[str, str] = {
    "project": "project",
    "api": "workbench",
    "bank_variable": "bank_variable",
}

# 全部 7 域固定收口为 v2_only；仅测试夹具（conftest.py::pre_migration_v1）可经
# monkeypatch 临时切回 MODE_LEGACY 以覆盖旧路径回归。
DEFAULT_MODES: dict[str, str] = {domain: MODE_V2_ONLY for domain in DOMAINS}


async def get_mode(session: AsyncSession | None, domain: str) -> str:
    """唯一判域入口：固定返回代码态（不读库、无运行时配置覆盖）。"""
    del session
    if domain not in DOMAINS:
        raise ValueError(f"unknown v1 write domain: {domain!r}")
    return DEFAULT_MODES[domain]


async def require_v1_write(session: AsyncSession | None, domain: str) -> str:
    """V1 写门：非 legacy 一律 typed 409 拒绝（生产恒拒绝）。"""
    mode = await get_mode(session, domain)
    if mode != MODE_LEGACY:
        raise AppError(
            ErrorCode.V2_ONLY,
            f"该能力已关闭 V1 写入（{domain}），请使用 AI V2 工作流",
            key="errors.aiAssistant.v2Only",
            params={"p1": str(domain)},
        )
    return mode


async def generation_allowed(session: AsyncSession | None, domain: str) -> bool:
    """V1 生成门：仅 legacy 放行（生产恒返回 False，fail-closed）。"""
    return await get_mode(session, domain) == MODE_LEGACY


def target_domains(targets: Iterable[dict[str, Any]]) -> set[str]:
    """C7 目标清单 → 所属域集合（D1 映射；未知类型忽略，由载荷校验报 400）。"""
    return {
        DELETE_TARGET_DOMAINS[item["type"]]
        for item in targets
        if isinstance(item, dict) and item.get("type") in DELETE_TARGET_DOMAINS
    }


def delete_governing_domains(
    targets: Iterable[dict[str, Any]],
) -> tuple[str, ...]:
    """C7 删除的组合判域（**有序**：对象域在前、``delete`` 最后）。

    对象域与 ``delete`` 域任一非 legacy 即拒绝；顺序用于错误归因稳定
    （对象域先拦），判据本身是集合。写门 ``require_delete_write`` 与生成门
    ``delete_generation_allowed`` 共用本函数，禁止二次拼装。
    """
    object_domains = target_domains(targets)
    ordered = [domain for domain in DOMAINS if domain in object_domains]
    return (*ordered, "delete")


async def require_delete_write(
    session: AsyncSession | None,
    target_type: str | None,
) -> None:
    """C7 写门（组合判）：对象域 ∪ delete 域，任一非 legacy 即拒绝。

    未知 ``target_type`` 不在这里拦——上游 ``build_delete_payload`` 会报 400，
    不能把「类型非法」误报成「域已关闭」。门必须在构造载荷/消费票据之前：
    拒绝时零落库、票据未用。
    """
    if DELETE_TARGET_DOMAINS.get(str(target_type or "")) is None:
        return
    for domain in delete_governing_domains(({"type": target_type},)):
        await require_v1_write(session, domain)


async def delete_generation_allowed(
    session: AsyncSession | None,
    targets: Iterable[dict[str, Any]],
) -> bool:
    """C7 生成门：组合判域集合里任一域未放行 → 整卡不出。"""
    for domain in delete_governing_domains(targets):
        if not await generation_allowed(session, domain):
            return False
    return True
