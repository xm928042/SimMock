"""REQ-048：可选前置步骤失败降级（fallback 变量 + 继续执行）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AppError, ErrorCode
from app.services import step_runner
from app.services.step_runner import execute_pre_steps


def _op(name="op"):
    return SimpleNamespace(name=name, capture_rules=[{"var": "v", "path": "$.v"}])


@pytest.mark.asyncio
async def test_optional_step_failure_uses_fallback(monkeypatch):
    async def boom(op, ds):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    async def ok(op, ds):
        return {"v": 1}

    calls = {"n": 0}

    async def route(op, ds):
        calls["n"] += 1
        if op.name == "bad":
            return await boom(op, ds)
        return await ok(op, ds)

    monkeypatch.setattr(step_runner, "execute_operation", route)
    bank = await execute_pre_steps(
        [(_op("bad"), None), (_op("good"), None)],
        [{"op_id": 1, "required": False, "fallback": {"token": "fb"}}, {"op_id": 2}],
    )
    assert bank == {"token": "fb", "v": 1}
    assert calls["n"] == 2  # 失败不阻断后续步骤


@pytest.mark.asyncio
async def test_required_step_still_raises(monkeypatch):
    async def boom(op, ds):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    monkeypatch.setattr(step_runner, "execute_operation", boom)
    with pytest.raises(AppError):
        await execute_pre_steps([(_op("bad"), None)], [{"op_id": 1}])
    # 默认（不写 required）同样抛错，保持旧语义
    with pytest.raises(AppError):
        await execute_pre_steps([(_op("bad"), None)], None)
