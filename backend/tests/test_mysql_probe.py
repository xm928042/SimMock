"""tests/_mysql_probe.py 的纯函数单测（不建库、不连 MySQL）。

为什么值得单独钉：这个 helper 的主打承诺是「脚手架失败时给一句能照做的
可读错误」，而这句承诺的实现全在 `_describe` 这个把驱动异常压成一行的小
函数上。它自己若抛 IndexError，调用方的 `raise RuntimeError(...) from exc`
就永远到不了 —— 用户看到的恰好是本 helper 想消灭的那种读不出「该做什么」
的报错（2026-10-14 复审实测：`TimeoutError()` / `Exception()` 这类无参构造的
异常 args 为空元组，下标 `[0]` 直接 IndexError）。
"""

from __future__ import annotations

import pytest

from tests import _mysql_probe


@pytest.mark.parametrize(
    "exc",
    [TimeoutError(), Exception(), OSError(), RuntimeError()],
    ids=["TimeoutError", "Exception", "OSError", "RuntimeError"],
)
def test_describe_handles_exception_with_empty_args(exc):
    """无参构造的异常（args 为空元组）也必须给出文本，不许 IndexError。"""
    text = _mysql_probe._describe(exc)

    assert isinstance(text, str) and text.strip(), text
    # 没有错误号时退回「类名: str(exc)」，不能是空串
    assert exc.__class__.__name__ in text, text


def test_describe_surfaces_mysql_errno():
    """带 errno 的驱动异常要把错误号带出来（便于对上 MySQL 文档）。"""
    text = _mysql_probe._describe(OSError(1410, "not allowed to create user"))

    assert "1410" in text and "1410" in text.split("MySQL 错误")[-1], text


async def test_recreate_db_readable_error_when_driver_raises_bare_exception(
        monkeypatch):
    """驱动抛无参异常时，脚手架必须抛带文案的 RuntimeError，而不是 IndexError。

    端到端钉住整条路径：monkeypatch 掉 aiomysql.connect 让它抛
    `TimeoutError()`（args 为空），断言 `_recreate_mysql_db` 抛出的
    **是 RuntimeError**（不是 IndexError）且文案里含「连不上 MySQL」。
    变异验证：把 `_describe` 改回 `getattr(exc, "args", (None,))[0]`，
    这条会以 IndexError 红。
    """
    import aiomysql

    async def _boom(**_kwargs):
        raise TimeoutError()

    monkeypatch.setattr(aiomysql, "connect", _boom)

    with pytest.raises(RuntimeError) as excinfo:
        await _mysql_probe._recreate_mysql_db("mockapi_probe_unit")

    msg = str(excinfo.value)
    assert "连不上 MySQL" in msg, msg
    assert _mysql_probe.MYSQL_HOST in msg and str(_mysql_probe.MYSQL_PORT) in msg


@pytest.mark.parametrize("db", ["mockapi_0037tmp_h", "mockapi_test_gw0",
                                "mockapi_cascade_nofk", "mockapi_reqlogtmp"])
def test_check_db_name_accepts_real_scaffolding_names(db):
    """真实用到的临时库名都要通过白名单（曾经写严到不许下划线）。"""
    assert _mysql_probe._check_db_name(db) == db


@pytest.mark.parametrize("db", ["", "mysql", "mockapi_", "mockapi_x; DROP TABLE y",
                                "mockapi`x`", "other_db"])
def test_check_db_name_rejects_bad_names(db):
    """会被拼进 DROP/CREATE/GRANT 的名字必须在入口处就炸。"""
    with pytest.raises(ValueError):
        _mysql_probe._check_db_name(db)
