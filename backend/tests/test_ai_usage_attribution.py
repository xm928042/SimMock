"""AIUsage 归因：purpose 可空、可读回，并穿过记账入口。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.ai_usage import AIUsage
from app.services.ai_usage import record_usage


@pytest.mark.asyncio
async def test_ai_usage_purpose_column_round_trips(session):
    row = AIUsage(
        project_id=None,
        user_id=None,
        ai_config_id=None,
        model="attribution-test",
        prompt_tokens=1,
        completion_tokens=0,
        total_tokens=1,
        purpose="planner",
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)

    stored = (
        await session.execute(select(AIUsage).where(AIUsage.id == row.id))
    ).scalar_one()
    assert stored.purpose == "planner"


@pytest.mark.asyncio
async def test_record_usage_passes_purpose_and_defaults_none(session):
    with_purpose = await record_usage(
        session,
        project_id=None,
        user_id=None,
        model="attribution-test",
        usage={"prompt_tokens": 1, "completion_tokens": 0},
        purpose="planner",
    )
    assert with_purpose is not None
    assert with_purpose.purpose == "planner"

    legacy = await record_usage(
        session,
        project_id=None,
        user_id=None,
        model="attribution-test",
        usage={"prompt_tokens": 1, "completion_tokens": 0},
    )
    assert legacy is not None
    assert legacy.purpose is None


def test_every_record_usage_call_site_passes_a_known_purpose():
    """记账调用点必须显式归因：新增调用忘了传 purpose 时不能静默记 NULL。

    扫描 ``app/`` 全部 Python 源码（跳过定义处 services/ai_usage.py），
    只认字面量——变量或表达式无法保证落在约定值域内，按未归因处理。
    """
    import ast
    import pathlib
    import typing

    from app.services.ai_usage import UsagePurpose

    # 取值域单一真源：直接读 UsagePurpose，新增归因标签不必再改这里。
    allowed = set(typing.get_args(UsagePurpose))
    app_root = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders: list[str] = []
    seen = 0
    for path in sorted(app_root.rglob("*.py")):
        if path.name == "ai_usage.py" and path.parent.name == "services":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id if isinstance(func, ast.Name)
                else func.attr if isinstance(func, ast.Attribute)
                else None
            )
            if name != "record_usage":
                continue
            seen += 1
            purpose = next(
                (kw.value for kw in node.keywords if kw.arg == "purpose"), None,
            )
            if not (
                isinstance(purpose, ast.Constant)
                and isinstance(purpose.value, str)
                and purpose.value in allowed
            ):
                offenders.append(f"{path}:{node.lineno}")

    assert seen >= 4, f"调用点数量异常：{seen}"
    assert not offenders, "未显式归因的 record_usage 调用：" + ", ".join(offenders)
