"""单步超时（步骤级 timeout_ms）测试。

口径（规格"每步独立超时"）：
- 缺省 10s，区间 [100ms, 30s]，非法值回落缺省而不是抛错
- 超时以步骤配置为准，覆盖操作自身的 op.timeout_ms
- 步骤之间不共享预算（0037 的 PRE/POST_STEPS_BUDGET_MS 整段 wait_for 已删）
- required 显式 false 才算"失败继续"；null/缺省都算必填
"""

from __future__ import annotations

import pytest

from app.errors import AppError, ErrorCode
from app.schemas.api import ApiStepIn, ApiUpdate, dump_steps
from app.services import step_runner
from app.services.step_runner import (
    STEP_TIMEOUT_DEFAULT_MS,
    STEP_TIMEOUT_MAX_MS,
    STEP_TIMEOUT_MIN_MS,
    execute_steps_detailed,
    resolve_step_timeout_ms,
    run_http_request,
)


# ---------------------------------------------------------------------------
# 等价类：归一化
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw,expect", [
    # 有效类
    (100, 100),                      # 下边界
    (10_000, 10_000),                # 缺省值
    (30_000, 30_000),                # 上边界
    (1234, 1234),                    # 区间内任意值
    # 越界类：夹到边界，不抛错
    (0, STEP_TIMEOUT_MIN_MS),
    (99, STEP_TIMEOUT_MIN_MS),
    (-1, STEP_TIMEOUT_MIN_MS),
    (30_001, STEP_TIMEOUT_MAX_MS),
    (10**9, STEP_TIMEOUT_MAX_MS),
    # 脏值类：回落缺省
    (None, STEP_TIMEOUT_DEFAULT_MS),
    ("", STEP_TIMEOUT_DEFAULT_MS),
    ("abc", STEP_TIMEOUT_DEFAULT_MS),
    (True, STEP_TIMEOUT_DEFAULT_MS),   # bool 是 int 子类，语义上不是毫秒
    (1.5, STEP_TIMEOUT_DEFAULT_MS),    # 非整浮点：截断会得到 150ms 这种假精度
    ([], STEP_TIMEOUT_DEFAULT_MS),
    # 整值浮点：JSON 里 1000.0 就是 1s，按整数收下
    (1000.0, 1000),
])
def test_resolve_step_timeout_ms(raw, expect):
    """等价类/边界值：越界夹边界，脏值回落 10s，一律不抛。"""
    assert resolve_step_timeout_ms(raw) == expect


def test_resolve_default_is_10s():
    """缺省必须是 10s（规格口径），不是 5s。"""
    assert STEP_TIMEOUT_DEFAULT_MS == 10_000
    assert resolve_step_timeout_ms(None) == 10_000
    assert resolve_step_timeout_ms({}) == 10_000


# ---------------------------------------------------------------------------
# 超时以步骤配置为准（覆盖 op 自身）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_execute_steps_passes_step_timeout(monkeypatch):
    """每步把自己配置的超时透传给执行器；缺省 10s。"""
    from types import SimpleNamespace

    seen: list[int | None] = []

    async def _capture(op, ds, binds=None, *, timeout_ms=None):
        seen.append(timeout_ms)
        return {"v": 1}

    monkeypatch.setattr(step_runner, "execute_operation", _capture)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         http_url=None, capture_rules=[], timeout_ms=500)
    ops = [(op, None), (op, None), (op, None)]
    steps = [{"op_id": 1, "timeout_ms": 2500}, {"op_id": 1}, {"op_id": 1, "timeout_ms": 99_999}]
    await execute_steps_detailed(ops, steps)
    assert seen == [2500, STEP_TIMEOUT_DEFAULT_MS, STEP_TIMEOUT_MAX_MS]


@pytest.mark.asyncio
async def test_step_timeout_overrides_op_timeout(monkeypatch):
    """操作自身 timeout_ms=500ms，步骤配 5s → 步骤赢（5s）。"""
    from types import SimpleNamespace

    seen: list[int | None] = []

    async def _capture(op, ds, binds=None, *, timeout_ms=None):
        seen.append(timeout_ms)
        return {"v": 1}

    monkeypatch.setattr(step_runner, "execute_operation", _capture)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         http_url=None, capture_rules=[], timeout_ms=500)
    await execute_steps_detailed([(op, None)], [{"op_id": 1, "timeout_ms": 5000}])
    assert seen == [5000]


@pytest.mark.asyncio
async def test_details_record_effective_timeout(monkeypatch):
    """调用日志明细带上该步实际生效的超时（排障要看的就是这个数）。"""
    from types import SimpleNamespace

    async def _capture(op, ds, binds=None, *, timeout_ms=None):
        return {"v": 1}

    monkeypatch.setattr(step_runner, "execute_operation", _capture)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         http_url=None, capture_rules=[])
    _, _, details = await execute_steps_detailed(
        [(op, None)], [{"op_id": 1, "timeout_ms": 1234}])
    assert details[0]["timeout_ms"] == 1234


@pytest.mark.asyncio
async def test_details_record_timeout_on_failure(monkeypatch):
    """失败步的明细同样带 timeout_ms（超时排障全靠这行）。"""
    from types import SimpleNamespace

    async def _boom(op, ds, binds=None, *, timeout_ms=None):
        raise AppError(ErrorCode.BAD_REQUEST, "查询超时（1.2s）")

    monkeypatch.setattr(step_runner, "execute_operation", _boom)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         http_url=None, capture_rules=[])
    details: list = []
    with pytest.raises(AppError):
        await execute_steps_detailed([(op, None)], [{"op_id": 1, "timeout_ms": 1200}],
                                     details=details)
    assert details[0]["status"] == "failed"
    assert details[0]["timeout_ms"] == 1200


@pytest.mark.asyncio
async def test_optional_step_timeout_uses_fallback(monkeypatch):
    """勾了失败继续的步骤超时 → 跳过 + 用兜底变量，不抛错。"""
    from types import SimpleNamespace

    async def _boom(op, ds, binds=None, *, timeout_ms=None):
        raise AppError(ErrorCode.BAD_REQUEST, "查询超时")

    monkeypatch.setattr(step_runner, "execute_operation", _boom)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         http_url=None, capture_rules=[])
    details: list = []
    bank, _, _ = await execute_steps_detailed(
        [(op, None)],
        [{"op_id": 1, "required": False, "fallback": {"tk": "fb"}, "timeout_ms": 100}],
        details=details,
    )
    assert bank == {"tk": "fb"}
    assert details[0]["status"] == "skipped"


# ---------------------------------------------------------------------------
# required 语义（null 不等于"失败继续"）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("required_val", [None, 0, "", "false", 1, True])
async def test_required_only_false_is_optional(monkeypatch, required_val):
    """只有显式 false 是"失败继续"；null 与各类脏值都保持必填（抛错）。

    入参侧 ApiStepIn 会把 0/"false" 收敛成真正的布尔，所以这些形状只可能
    来自手改库/外部直写——一律按必填（fail-closed）处理：把用户配成必填的
    步骤静默降级成"失败继续"，比反过来危险。

    0037 之前用 cfg.get("required", True) 取值，存成 null 会被判成假值
    → 静默降级成"失败继续"，与用户配的意图相反。
    """
    from types import SimpleNamespace

    async def _boom(op, ds, binds=None, *, timeout_ms=None):
        raise AppError(ErrorCode.BAD_REQUEST, "down")

    monkeypatch.setattr(step_runner, "execute_operation", _boom)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         http_url=None, capture_rules=[])
    if required_val is None:
        step = {"op_id": 1, "required": None}
    else:
        step = {"op_id": 1, "required": required_val}
    with pytest.raises(AppError):
        await execute_steps_detailed([(op, None)], [step])


# ---------------------------------------------------------------------------
# execute_operation 自身：不传 timeout_ms 时保持老语义（试运行/连通测试）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_execute_operation_without_override_uses_op_timeout(monkeypatch):
    """不传 timeout_ms → 用 op.timeout_ms（试运行路径行为不变）。"""
    from types import SimpleNamespace

    seen: dict = {}

    async def _fake_query(datasource, sql, timeout_ms, max_rows, binds=None):
        seen["timeout_ms"] = timeout_ms
        return {"rows": [], "row_count": 0}

    monkeypatch.setattr(step_runner, "run_db_query", _fake_query)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                         timeout_ms=1234, max_rows=10, is_write=False)
    await step_runner.execute_operation(op, object())
    assert seen["timeout_ms"] == 1234

    seen.clear()
    await step_runner.execute_operation(op, object(), timeout_ms=7000)
    assert seen["timeout_ms"] == 7000


@pytest.mark.asyncio
async def test_execute_operation_write_path_uses_override(monkeypatch):
    """写操作同样吃步骤级超时（否则写路径会退回 op 的 5s 默认）。"""
    from types import SimpleNamespace

    seen: dict = {}

    async def _fake_write(datasource, sql, timeout_ms, binds=None):
        seen["timeout_ms"] = timeout_ms
        return {"affected": 1}

    monkeypatch.setattr(step_runner, "run_db_write", _fake_write)
    op = SimpleNamespace(name="op", op_type="db_query", sql_text="UPDATE t SET a=1",
                         timeout_ms=500, max_rows=10, is_write=True)
    ds = SimpleNamespace(preset_id=None)
    await step_runner.execute_operation(op, ds, timeout_ms=9000)
    assert seen["timeout_ms"] == 9000


@pytest.mark.asyncio
async def test_run_http_request_timeout_override(monkeypatch):
    """http_request 步骤级超时透传到同步执行体（不是 op 的 5s）。"""
    from types import SimpleNamespace

    seen: list[float] = []

    def _fake_sync(op, timeout_s):
        seen.append(timeout_s)
        return {"status": 200, "headers": {}, "body": ""}

    monkeypatch.setattr(step_runner, "_http_request_sync", _fake_sync)
    op = SimpleNamespace(name="op", timeout_ms=5000)
    await run_http_request(op, timeout_ms=12_000)
    await run_http_request(op)
    assert seen == [12.0, 5.0]


# ---------------------------------------------------------------------------
# 入参校验（422 文案是人话，不是 pydantic 英文）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad,frag", [
    ({"op_id": 0}, "op_id 必须是正整数"),
    ({"op_id": -1}, "op_id 必须是正整数"),
    ({"op_id": "5"}, "op_id 必须是正整数"),
    ({"op_id": 1, "timeout_ms": 50}, "单步超时需在 100ms ~ 30000ms 之间"),
    ({"op_id": 1, "timeout_ms": 30_001}, "单步超时需在 100ms ~ 30000ms 之间"),
    ({"op_id": 1, "timeout_ms": "5s"}, "单步超时需为整数毫秒"),
    ({"op_id": 1, "timeout_ms": 1.5}, "单步超时需为整数毫秒"),
])
def test_step_validation_zh_message(bad, frag):
    """越界/脏值 422 的 msg 首句说结论（前端 422 直出 msg）。"""
    with pytest.raises(ValueError) as e:
        ApiStepIn.model_validate(bad)
    assert frag in str(e.value)


def test_step_validation_accepts_boundaries():
    """边界值 100 / 30000 放行（等号含端点）。"""
    assert ApiStepIn.model_validate({"op_id": 1, "timeout_ms": 100}).timeout_ms == 100
    assert ApiStepIn.model_validate({"op_id": 1, "timeout_ms": 30_000}).timeout_ms == 30_000


def test_step_validation_drops_extra_keys():
    """extra="ignore"：历史脏字段（id 等）保存时丢弃而不是 422。"""
    s = ApiStepIn.model_validate({"op_id": 5, "id": 99, "未知": "x"})
    assert s.model_dump() == {"op_id": 5, "required": None, "fallback": None, "timeout_ms": None}


def test_dump_steps_strips_none():
    """落库形态不带一堆 null（JSON 列要保持干净）。"""
    out = dump_steps([ApiStepIn.model_validate({"op_id": 5})])
    assert out == [{"op_id": 5}]
    assert dump_steps(None) is None


def test_api_update_preserves_step_fields():
    """update 路径 model_dump(exclude_unset=True) 不吃步骤字段。"""
    u = ApiUpdate.model_validate({
        "pre_steps": [{"op_id": 5, "required": False, "fallback": {"a": 1}, "timeout_ms": 3000}],
    })
    assert u.model_dump(exclude_unset=True) == {
        "pre_steps": [{"op_id": 5, "required": False, "fallback": {"a": 1}, "timeout_ms": 3000}],
    }


# ---------------------------------------------------------------------------
# 整段预算已删（防止有人把 5s 硬线加回来）
# ---------------------------------------------------------------------------


def test_no_phase_budget_constants():
    """0037 的整段预算常量必须不存在（超时改成按步计时）。"""
    import app.routers.mock as mock_mod

    assert not hasattr(mock_mod, "PRE_STEPS_BUDGET_MS")
    assert not hasattr(mock_mod, "POST_STEPS_BUDGET_MS")


# ---------------------------------------------------------------------------
# sqlite 超时文案：如实说明「错误会发生，但等待时长不可控」
#
# 实测过的因果链（不是推断）：
#   1. aiosqlite.connect(timeout=) 是 sqlite 的 **busy 等待超时**，不是语句超时；
#   2. 外层 asyncio.wait_for 确实在 timeout 处抛 TimeoutError（所以错误是有的）；
#   3. 但工作线程里那条语句继续跑，async with 退出的 close() 等它跑完；
#   4. 于是调用方实际等待 = 语句真实耗时，且调大 timeout_ms 完全无效
#      （40M 行递归 CTE：配 0.1s 实际占住 4.37s，配 1s 仍是 4.38s）。
# 旧文案「查询超时（0.1s），请优化 SQL 或调大 timeout_ms」后半句在骗用户。
#
# 夹具只在**驱动边界**换假连接，step_runner 的 sqlite 分支、文案、日志全是真跑的；
# 不为了验一段文案去真跑几秒的递归 CTE（同 test_bank.py 里 _HangDB 的做法）。
# ---------------------------------------------------------------------------


def _sqlite_stub():
    """最小数据源替身：_run_sqlite_query 只读 id 与 database_name。"""
    from types import SimpleNamespace

    return SimpleNamespace(id=1, db_type="sqlite", database_name=":memory:")


class _LiteCursor:
    """假 cursor：step_runner 只用到 fetchmany。"""

    def __init__(self, hang: bool):
        self._hang = hang
        self.fetch_calls: list[int] = []

    async def fetchmany(self, n):
        self.fetch_calls.append(n)
        if self._hang:
            raise TimeoutError()
        return [(1,)]


class _LiteConn:
    """假 aiosqlite 连接：async with + row_factory + execute/fetchmany。"""

    Row = object

    def __init__(self, *, hang_execute=False, hang_fetch=False):
        self._hang_execute = hang_execute
        self._hang_fetch = hang_fetch
        self.row_factory = None
        self.entered = False
        self.closed = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *exc):
        # 真实 aiosqlite 在这里 close()，会等在飞语句跑完——文案里"连接会正常关闭"
        # 说的就是这条路径：不泄漏，但也因此等待不可控。
        self.closed = True
        return False

    async def execute(self, *a, **k):
        if self._hang_execute:
            raise TimeoutError()
        return _LiteCursor(self._hang_fetch)


def _install_fake_aiosqlite(monkeypatch, conn):
    """把 sys.modules 里的 aiosqlite 换成返回 conn 的假模块。"""
    import sys
    from types import SimpleNamespace as _NS

    monkeypatch.setitem(
        sys.modules, "aiosqlite",
        _NS(Row=object, connect=lambda *a, **k: conn),
    )
    return conn


async def _sqlite_timeout_error(monkeypatch, *, timeout_ms, hang_execute, hang_fetch):
    """驱动边界造超时，取回 AppError。走 _run_sqlite_query 的真实代码。"""
    conn = _install_fake_aiosqlite(
        monkeypatch, _LiteConn(hang_execute=hang_execute, hang_fetch=hang_fetch))
    with pytest.raises(AppError) as ei:
        await step_runner._run_sqlite_query(
            _sqlite_stub(), "SELECT 1", {}, timeout_ms=timeout_ms, max_rows=10)
    return ei.value, conn


@pytest.mark.asyncio
@pytest.mark.parametrize("hang_execute,hang_fetch", [
    (True, False),   # execute 那一层的 wait_for
    (False, True),   # fetchmany 那一层的 wait_for
], ids=["execute", "fetchmany"])
async def test_sqlite_timeout_message_states_driver_cannot_interrupt(
    monkeypatch, hang_execute, hang_fetch
):
    """sqlite 两处超时分支的文案都必须落在真实因果上。

    真跑的那一步是「错误确实抛了，但驱动无法中断语句、等待时长不可控、调大
    timeout_ms 无效」。两个方向都不许说：既不能说"限制不生效"（错确实抛了，
    用户会以为连报错都没有），也不能说"调大 timeout_ms 有用"（实测完全无效）。
    """
    err, conn = await _sqlite_timeout_error(
        monkeypatch, timeout_ms=100, hang_execute=hang_execute, hang_fetch=hang_fetch)
    msg = err.message

    # 错误码与 mysql/pg/redis 分支一致（都是 BAD_REQUEST → 400）
    assert err.code_enum is ErrorCode.BAD_REQUEST
    # 点名 sqlite + 给出实际生效的配置值（100ms 就是这步配的那个数）
    assert "sqlite" in msg.lower()
    assert "100ms" in msg
    # 因果：驱动无法中断 → 实际等待可能远超该值
    assert "无法中断" in msg
    assert "远超" in msg
    # 结论：调大 timeout_ms 无效（不写这句，用户只会去把输入框往大调）
    assert "调大" in msg and "无效" in msg
    # 不许说谎的两个方向
    assert "请优化 SQL 或调大 timeout_ms" not in msg
    assert "不生效" not in msg
    # 连接不泄漏：异常照样走 __aexit__ 关闭
    assert conn.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_ms,shown_ms", [
    (100, 100),        # 下边界
    (10_000, 10_000),  # 区间内任意值
    (30_000, 30_000),  # 上边界
    (99, 100),         # 低于下界：wait_for 实际用夹后的 0.1s
    (99_999, 30_000),  # 高于上界：夹到 30s
    (0, 5_000),        # 0 是假值 → 走 `timeout_ms or 5000` 的缺省分支，报 5000ms
    (None, 5_000),     # 缺省同理
], ids=["min", "mid", "max", "clamp-low", "clamp-high", "zero", "none"])
async def test_sqlite_timeout_message_shows_effective_value(
    monkeypatch, timeout_ms, shown_ms
):
    """文案里的毫秒数是 wait_for 真正用的那个（夹过界的要报夹后的值）。

    报原始脏值会让人拿文案里的数去对照调用日志步骤明细里的数，排障时对不上。
    0/None 报 5000 而不是 100：这一步走的是 op.timeout_ms 原值，0 在
    `timeout_ms or 5000` 里是假值（步骤路径上的 0 早已被 resolve_step_timeout_ms
    夹成 100，到不了这里），如实报 5000 才是它真正等的那 5 秒。
    """
    err, _ = await _sqlite_timeout_error(
        monkeypatch, timeout_ms=timeout_ms, hang_execute=True, hang_fetch=False)
    assert f"{shown_ms}ms" in err.message


@pytest.mark.asyncio
async def test_sqlite_timeout_log_records_real_facts(monkeypatch, caplog):
    """运维看的是日志：日志也必须记真实的东西，不能继续说「查询超时（0.1s）」。

    日志要能回答"为什么等了这么久"：配置值 + 已超 + 驱动无法中断。
    """
    import logging

    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        await _sqlite_timeout_error(
            monkeypatch, timeout_ms=250, hang_execute=True, hang_fetch=False)

    text = caplog.text
    assert "250ms" in text
    assert "无法中断" in text
    # 旧日志措辞（暗示已按配置超时）不许残留在 sqlite 路径上
    assert "数据源查询超时（0.25s）" not in text


def test_sqlite_branch_source_has_no_lying_wording():
    """源码级护栏：_run_sqlite_query 里不许再出现骗人的那句。

    文案测试只覆盖已被参数化到的两条分支；这道护栏挡的是"以后又加了第三处超时
    分支、顺手抄了旧文案"，以及"把文案搬回函数体内、两处各写一份"这两种退化。
    """
    import inspect

    src = inspect.getsource(step_runner._run_sqlite_query)
    assert "请优化 SQL" not in src
    assert "不生效" not in src
    # 两处 wait_for 超时分支必须都走同一个文案定义（改一处就留下骗人的那句）
    assert src.count("raise _sqlite_timeout_error(") == 2, (
        "sqlite 的两处超时分支必须共用一份文案 helper，不得各写一份字面量"
    )
