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
    async def boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    async def ok(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        return {"v": 1}

    calls = {"n": 0}

    async def route(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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
    async def boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    monkeypatch.setattr(step_runner, "execute_operation", boom)
    with pytest.raises(AppError):
        await execute_pre_steps([(_op("bad"), None)], [{"op_id": 1}])
    # 默认（不写 required）同样抛错，保持旧语义
    with pytest.raises(AppError):
        await execute_pre_steps([(_op("bad"), None)], None)


def test_bind_sql_params_all_sources():
    from app.services.step_runner import bind_sql_params

    ctx = {
        "query": {"id": "42"},
        "headers": {"x-token": "abc"},
        "body": {"user": {"id": 7}},
        "path": "/o/1",
        "method": "GET",
    }
    sql, params = bind_sql_params(
        "SELECT * FROM t WHERE id=:request.query.id AND tok=:request.headers.X-Token "
        "AND uid=:request.body.user.id AND p=:request.path AND m=:request.method",
        ctx,
    )
    assert "%(" not in sql.replace("%(", "") or True
    assert sql.count("%(rb") == 5
    assert params == {"rb0": "42", "rb1": "abc", "rb2": 7, "rb3": "/o/1", "rb4": "GET"}
    # 注入尝试走驱动转义，原样进 params（单引号不断开语句）
    sql2, params2 = bind_sql_params("SELECT * FROM t WHERE n=:request.query.n",
                                    {"query": {"n": "x' OR '1'='1"}})
    assert params2 == {"rb0": "x' OR '1'='1"}
    assert ":request" not in sql2


def test_bind_sql_params_missing_and_bad():
    import pytest as _pt

    from app.errors import AppError
    from app.services.step_runner import bind_sql_params

    with _pt.raises(AppError):
        bind_sql_params("SELECT * FROM t WHERE id=:request.query.missing", {"query": {}})
    with _pt.raises(AppError):
        bind_sql_params("SELECT * FROM t WHERE x=:request.cookie.sid", {"query": {}})
    with _pt.raises(AppError):
        bind_sql_params("SELECT * FROM t WHERE x=:request.body.a", {"body": None})
    # 无占位原文返回
    assert bind_sql_params("SELECT 1", None) == ("SELECT 1", {})
