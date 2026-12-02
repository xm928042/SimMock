"""单步超时（步骤级 timeout_ms）测试。

口径（规格"每步独立超时"）：
- 缺省 10s，区间 [100ms, 30s]，非法值回落缺省而不是抛错
- 超时以步骤配置为准，覆盖操作自身的 op.timeout_ms
- 步骤之间不共享预算（0037 的 PRE/POST_STEPS_BUDGET_MS 整段 wait_for 已删）
- required 显式 false 才算"失败继续"；null/缺省都算必填
"""

from __future__ import annotations

import time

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

    async def _capture(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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

    async def _capture(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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

    async def _capture(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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

    async def _boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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

    async def _boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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

    async def _boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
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

    async def _fake_query(datasource, sql, timeout_ms, max_rows, binds=None, *,
                          var_values=None):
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

    async def _fake_write(datasource, sql, timeout_ms, binds=None, *,
                          var_values=None):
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

    def _fake_sync(op, timeout_s, plan):
        # plan 是 0047 起新增的第三个参数（同步执行体不再自己读格式列）
        seen.append(timeout_s)
        return {"status": 200, "headers": {}, "body": ""}

    monkeypatch.setattr(step_runner, "_http_request_sync", _fake_sync)
    # http_url 必给：异步层备 body 之前要先过 SSRF 闸（0047 的 M7），读的就是它
    op = SimpleNamespace(name="op", timeout_ms=5000,
                         http_url="https://93.184.216.34/api")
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
# sqlite 超时：中断真的生效（行为变更，2026-09-28）
#
# 这一节验的是**运行时行为**，不是文案。上上一轮只做了诚实文案，遗留了一个
# 坏掉的功能：用户配的 timeout_ms 对 sqlite 根本不起作用。
#
# 实测过的因果链（真 aiosqlite 0.20.0 + 真 sqlite 3.45.3 / Python 3.13，不是推断）：
#   1. aiosqlite.connect(timeout=) 是 sqlite 的 **busy 等待超时**，不是语句超时；
#   2. 外层 asyncio.wait_for 确实在 timeout 处抛 TimeoutError（所以错误是有的），
#      但它只取消 await，工作线程里那条语句继续跑；
#   3. async with 退出的 close() 是 put_nowait 进**同一个 self._tx 队列**的，
#      会排在在飞语句后面等它跑完 → 调用方实等 = 语句真实耗时。
#      实测 4000 万行递归 CTE 配 0.3s：不调 interrupt 实等 4.4s。
#   4. aiosqlite 提供了 Connection.interrupt（core.py:228），内部就是
#      `self._conn.interrupt()`，**不走 FIFO 队列**，所以能在事件循环线程直接 await，
#      而且**必须**在 close() 之前调（close 排在同一个队列的后面）。
#      实测同样配 0.3s：调了 interrupt 实等 0.30s。
#   5. **commit 不调 interrupt**。中断进行中的 COMMIT 会让这次写入的状态真正不可知
#      （可能已落盘 / 可能未落 / 可能要回滚恢复）；让它跑完状态是确定的
#      ——close() 之后要么提交了要么回滚了。现有"可能已生效，重试前先确认数据"那句
#      文案的前提正是"commit 一定会跑完"，中断 commit 会亲手毁掉这个前提。
#   6. **fetchmany 超时也调**。CPython 的 sqlite3 在 execute() 里只 step 一次，
#      剩下的行是后面 fetchmany 逐步 step 出来的，驱动仍在流式吐行。
#      实测 2000 万行流式查询：execute 用时 0.0007s，fetchmany 配 0.1s
#      不调 interrupt 实等 6.1s、调了实等 0.11s。
#   7. 写路径的 execute 超时时**这次写入不会落库**：commit 排在语句之后，
#      步骤在这一层就返回错误，根本走不到 commit；close() 前从未提交过。
#      实测 600 万行 INSERT...SELECT 配 0.3s，调与不调 interrupt，dst 表都是 0 行。
#   8. 操作跑完后连接才关闭，**不泄漏**（aiosqlite close() 的 finally 里
#      _stop_running() 保证线程退出；实测 40 轮 interrupt 压测后残留线程 0 个，
#      且 close() 一次都没抛异常盖掉超时错误）。
#   9. 中断是**尽力而为**、不是保证。官方文档明说：语句快跑完时可能没机会停下、
#      继续跑完。实测也有超调：大 blob 生成（randomblob 64MB x 8）配 0.3s
#      实等 0.47s。VACUUM / 大排序 / 建索引 / integrity_check / GROUP BY
#      在 3.45.3 上实测都停下来了（见 task-12 报告），但文案不能承诺 100%。
#      所以口径是"已发出中断请求"，不是"已中断"。
#
# 覆盖查询两处（execute / fetchmany）与写两处（execute / commit）——写路径曾经
# 留着同款骗人文案「写入超时（0.1s），请调大 timeout_ms」，且 commit 当时连
# wait_for 都没有（无界等待，连超时错误都不会有）。
#
# **真 but 慢** 与 **假 but 快** 的分工：
# - 三条真 aiosqlite 用例（下面最前面）跑真的重查询，直接量墙钟时间：
#   这是唯一能证明"真的中断了"的东西，假连接证明不了 —— 假连接是自己
#   raise TimeoutError 的，wait_for 拆掉它照样抛同一个异常。
#   真查询选得便宜：中断生效后每条只要 ~0.1s（就等于配的 100ms），
#   套件只多 0.3s；一旦中断被谁拆掉，单条退化到 2~6s，红得干脆。
# - 分支级断言（哪个超时点调了 interrupt、commit 不调、interrupt 抛异常时
#   不许盖掉超时错误）用假连接。它们的红绿靠"记在假连接上的调用次数"，
#   与 SQL 有多慢无关，所以又快又不会漏。
# - 两条源码护栏钉住"wait_for 还在"和"interrupt 没被 wait_for 包住"：
#   行为测试证明不了这两条（见下面两处护栏的 docstring）。
# ---------------------------------------------------------------------------

_HEAVY_CTE = "40000000"    # 2000 万行递归：不调 interrupt 实等 2.2s


def _sqlite_stub():
    """最小数据源替身：sqlite 分支只读 id 与 database_name。"""
    from types import SimpleNamespace

    return SimpleNamespace(id=1, db_type="sqlite", database_name=":memory:")


def _sqlite_file_stub(path: str):
    """指向真 sqlite 文件的数据源替身（写路径要真落盘才谈得上"有没有落库"）。"""
    from types import SimpleNamespace

    return SimpleNamespace(id=1, db_type="sqlite", database_name=path)


# 真 aiosqlite 用的重查询：递归 CTE，不建表、不落盘，interrupt 生效后 ~0.1s 收工
_REAL_CTE_COUNT = (
    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<"
    + _HEAVY_CTE + ") SELECT count(*) FROM c"
)
# 同一个套路但逐行吐：execute() 只 step 一次（~0.0007s），慢的全在 fetchmany。
# 行数比上面那条少一半：断不断差别一样明显（真测 6.1s vs 0.11s），
# 但没中断时要吐的行数少一半，回归时的红不至于要等 25s。
_REAL_CTE_STREAM = (
    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<10000000) "
    "SELECT x FROM c"
)
_REAL_SLOW_INSERT = (
    "INSERT INTO dst(id) WITH RECURSIVE c(x) AS "
    "(SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<16000000) SELECT x FROM c"
)

# 上限 = 配 100ms 的 20 倍。打断后实等 ~0.1s；打断失效时 2.2s~6.1s，两者差一个量级，
# 阈值取哪边都不会被机器快慢带偏（实测快的机器 0.10s、慢的 0.15s）。
_DEADLINE_BUDGET_S = 1.5


@pytest.mark.asyncio
async def test_sqlite_query_execute_timeout_really_comes_back_at_the_deadline():
    """【行为·真驱动】配 100ms 的慢 sqlite 查询，必须在 ~100ms 就把错误抛回调用方。

    这是本文件唯一能证明"超时真的有界"的用例，也是上一轮那个坏功能的照妖镜：
    改造前同一条查询配 100ms 实等 2.2s（4000 万行时是 4.4s），因为 wait_for
    只取消 await、工作线程里那条语句跑完了 close() 才肯关。
    """
    started = time.monotonic()
    with pytest.raises(AppError) as ei:
        await step_runner._run_sqlite_query(
            _sqlite_stub(), _REAL_CTE_COUNT, {}, timeout_ms=100, max_rows=10)
    elapsed = time.monotonic() - started

    assert elapsed < _DEADLINE_BUDGET_S, (
        f"配了 100ms 却实等 {elapsed:.2f}s —— 语句没被中断，"
        f"调用方仍在替它买单（wait_for 只取消 await，工作线程里那条还在跑）"
    )
    assert "100ms" in ei.value.message


@pytest.mark.asyncio
async def test_sqlite_query_fetchmany_timeout_really_comes_back_at_the_deadline():
    """【行为·真驱动】慢在"取行"这一层时，超时也必须真的有界。

    CPython 的 sqlite3 在 execute() 里只 step 一次，剩下的行是后面
    fetchmany 逐步 step 出来的 —— 也就是说 execute 那层的 wait_for 早就返回了，
    真正卡住的是取行。实测：execute 用时 0.0007s，fetchmany 配 100ms，
    不调 interrupt 实等 6.1s。
    """
    started = time.monotonic()
    with pytest.raises(AppError) as ei:
        await step_runner._run_sqlite_query(
            _sqlite_stub(), _REAL_CTE_STREAM, {}, timeout_ms=100,
            max_rows=10_000_000,
        )
    elapsed = time.monotonic() - started

    assert elapsed < _DEADLINE_BUDGET_S, (
        f"配了 100ms 却实等 {elapsed:.2f}s —— 取行层没被中断"
    )
    assert "100ms" in ei.value.message


@pytest.mark.asyncio
async def test_sqlite_write_execute_timeout_really_comes_back_at_the_deadline(tmp_path):
    """【行为·真驱动】慢 sqlite 写入同样必须有界（旧实现要等 INSERT 跑完）。"""
    import sqlite3

    db_file = tmp_path / "slow.db"
    sqlite3.connect(db_file).executescript("CREATE TABLE dst(id INTEGER PRIMARY KEY)")

    started = time.monotonic()
    with pytest.raises(AppError) as ei:
        await step_runner._run_sqlite_write(
            _sqlite_file_stub(str(db_file)), _REAL_SLOW_INSERT, {}, timeout_ms=100)
    elapsed = time.monotonic() - started

    assert elapsed < _DEADLINE_BUDGET_S, (
        f"配了 100ms 却实等 {elapsed:.2f}s —— 写入语句没被中断"
    )
    assert "100ms" in ei.value.message
    assert "没有落库" in ei.value.message
    # 【数据级】文案里那句"没有落库"不能只靠文案自证——真去数行。
    # 便宜是因为 fixture 已经把 tmp_path 与 dst 表建好了，不额外建库。
    # 它守的是"语句超时的收尾状态 = 一行都没落"这件事本身。实测确认过的边界：
    # - 写路径在语句超时后**任何一次提交**都会让它红：把那个分支改成"不中断 +
    #   补一次 commit"，dst 会出现 1600 万行（commit 排进同一个 FIFO 队列，
    #   等语句跑完就提交）——所以这条断言不是摆设。
    # - 它**不是** autocommit 的守卫（这点纠正了本条第一版的说法）：实测把连接
    #   改成 `isolation_level=None` 再加中断，dst 仍是 0 行——sqlite 会撤销
    #   被中断语句已做的改动。autocommit 真正的风险在"语句跑完之后"，
    #   而那条路径压根不经过这个超时分支。
    landed = sqlite3.connect(db_file).execute("SELECT count(*) FROM dst").fetchone()[0]
    assert landed == 0, (
        f"语句超时后 dst 里有 {landed} 行，文案却说有'没有落库' —— "
        f"要么连接被改成了 autocommit，要么写闸门放行了事务外的东西"
    )


# ---------------------------------------------------------------------------
# 分支级：假连接（记 interrupt 调用次数，与 SQL 有多慢无关）
# ---------------------------------------------------------------------------


class _LiteCursor:
    """假 cursor：查询路径用 fetchmany，写路径用 rowcount。"""

    rowcount = 1

    def __init__(self, hang: bool):
        self._hang = hang
        self.fetch_calls: list[int] = []

    async def fetchmany(self, n):
        self.fetch_calls.append(n)
        if self._hang:
            raise TimeoutError()
        return [(1,)]


class _LiteConn:
    """假 aiosqlite 连接：async with + row_factory + execute/fetchmany/commit/interrupt。"""

    Row = object

    def __init__(self, *, hang_execute=False, hang_fetch=False, hang_commit=False,
                 interrupt_raises=False):
        self._hang_execute = hang_execute
        self._hang_fetch = hang_fetch
        self._hang_commit = hang_commit
        self._interrupt_raises = interrupt_raises
        self.row_factory = None
        self.entered = False
        self.closed = False
        self.commit_calls = 0
        # interrupt 调用次数 + 调用时刻的阶段：证明"在 close 之前调"且"只在语句层调"
        self.interrupt_calls: list[str] = []

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *exc):
        # 真实 aiosqlite 在这里 close()（core.py:171），走 FIFO 队列等在飞语句跑完，
        # finally 里 _stop_running() 保证线程退出——文案里"连接会正常关闭"说的就是
        # 这条路径。interrupt 必须排在这个 close 之前（同一个队列，先到先跑）。
        self.interrupt_calls.append("__aexit__:close")
        self.closed = True
        return False

    async def execute(self, *a, **k):
        if self._hang_execute:
            raise TimeoutError()
        return _LiteCursor(self._hang_fetch)

    async def commit(self):
        self.commit_calls += 1
        if self._hang_commit:
            raise TimeoutError()

    async def interrupt(self):
        self.interrupt_calls.append("commit" if self.commit_calls else "statement")
        if self._interrupt_raises:
            raise RuntimeError("驱动中断接口炸了")


def _install_fake_aiosqlite(monkeypatch, conn):
    """把 sys.modules 里的 aiosqlite 换成返回 conn 的假模块。"""
    import sys
    from types import SimpleNamespace as _NS

    monkeypatch.setitem(
        sys.modules, "aiosqlite",
        _NS(Row=object, connect=lambda *a, **k: conn),
    )
    return conn


async def _capture_sqlite_timeout(monkeypatch, *, timeout_ms, where, path="query",
                                  interrupt_raises=False):
    """驱动边界造超时，取回 (AppError, 假连接)。

    where ∈ {execute, fetchmany, commit}；path ∈ {query, write}。
    名字不叫 _sqlite_timeout_error：生产侧同名 helper 签名完全不同（那个返回
    AppError，这个驱动一次执行），同名必然在将来 `from ... import` 时撞车。
    """
    hang = {"execute": "hang_execute", "fetchmany": "hang_fetch", "commit": "hang_commit"}
    conn = _install_fake_aiosqlite(
        monkeypatch, _LiteConn(interrupt_raises=interrupt_raises, **{hang[where]: True})
    )
    with pytest.raises(AppError) as ei:
        if path == "query":
            await step_runner._run_sqlite_query(
                _sqlite_stub(), "SELECT 1", {}, timeout_ms=timeout_ms, max_rows=10)
        else:
            await step_runner._run_sqlite_write(
                _sqlite_stub(), "UPDATE t SET a=1", {}, timeout_ms=timeout_ms)
    return ei.value, conn


# ---------------------------------------------------------------------------
# 行为·分支级：谁调 interrupt、谁不许调
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("path,where,expect_interrupt", [
    ("query", "execute", True),    # 查询语句层：要调
    ("query", "fetchmany", True),  # 取行层：要调（驱动还在流式吐行）
    ("write", "execute", True),    # 写入语句层：要调
    ("write", "commit", False),    # 提交：绝对不调，见下面
], ids=["query-execute", "query-fetchmany", "write-execute", "write-commit"])
async def test_sqlite_interrupt_called_exactly_once_before_close(
    monkeypatch, path, where, expect_interrupt
):
    """语句层超时要调且只调一次 interrupt，并且必须排在 close() 之前。

    排在前面的依据不是风格：close() 是 put_nowait 进**同一个 self._tx 队列**的
    （core.py:171 → _execute），会排在在飞语句后面。先 close 再 interrupt，
    interrupt 就变成了对一条已经没人等的语句发信号，等于什么都没做。

    最后一格 `("write", "commit", False)` 是本文件里最贵的一条断言。
    **裁定 1 的另一半**：commit 超时不发中断请求。中断进行中的 COMMIT 会让这次
    写入的状态**真正不可知**（可能已落盘、可能未落、可能需要回滚恢复）；让它跑完，
    状态是确定的——close() 之后要么提交了要么回滚了。而"这次写入可能已经生效，
    重试前请先确认数据"这句文案的前提正是"commit 一定会跑完"，中断 commit 等于
    亲手毁掉这个前提。（sqlite3_interrupt 的官方语义是"调用时没有语句在跑就是
    空操作"，而 COMMIT 正在跑，所以那一调**是会生效的**——"不调"必须是自觉的
    选择，不能指望它碰巧无害。顺带用 commit_calls 钉住 commit 确实被调到过，
    免得"没调 interrupt"是因为"压根没走到 commit"这种假象。）
    """
    _, conn = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=100, where=where, path=path)

    calls = conn.interrupt_calls
    assert calls[-1:] == ["__aexit__:close"], f"close 必须是最后一次：{calls}"
    if expect_interrupt:
        assert calls == ["statement", "__aexit__:close"], f"应当只调一次：{calls}"
    else:
        assert calls == ["__aexit__:close"], f"提交路径不许调 interrupt：{calls}"
        assert conn.commit_calls == 1, "没调 interrupt 的前提是 commit 真被调到了"


@pytest.mark.asyncio
@pytest.mark.parametrize("path,where", [
    ("query", "execute"), ("query", "fetchmany"), ("write", "execute"),
], ids=["query-execute", "query-fetchmany", "write-execute"])
async def test_sqlite_interrupt_failure_does_not_mask_the_timeout_error(
    monkeypatch, path, where
):
    """interrupt() 自己抛异常时，绝不能让用户看到驱动异常而不是超时错误。

    盖掉的后果很具体：文案纪律要求"超时"这句话告诉用户发生了什么、
    怎么调 timeout_ms；换成一句驱动异常，等于把"查询超时"翻译成了
    一个用户完全看不懂的词，还顺手把"重试前先确认数据"这类提示也弄丢了。
    """
    err, conn = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=100, where=where, path=path,
        interrupt_raises=True)
    assert conn.interrupt_calls[0] in ("statement", "commit")
    assert "100ms" in err.message
    assert "驱动中断接口炸了" not in err.message
    assert err.code_enum is ErrorCode.BAD_REQUEST


# ---------------------------------------------------------------------------
# 文案：共享骨架逐字一致 + 新事实 + 反向假话断言
# ---------------------------------------------------------------------------

# 三处（写进日志的那份 / 查询·写入文案 / 提交文案）必须**逐字**相同的骨架。
# 为什么单列成常量而不是各自断言：上一轮就是三份各写各的，说法慢慢漂开，
# 而文案漂移是静默的 —— 三份都在、都通读得通，只有逐字比对才拦得住。
_SHARED_SKELETON = (
    "调大 timeout_ms 才能让它跑得完",
    "连接会正常关闭，不会有连接堆积",
    "需要不依赖尽力而为中断的硬超时请改用 mysql / postgres / redis 数据源",
)

# 文案必须同时说清的三件事（缺一件就是又在骗人）：
#   - 到点做了什么：已向驱动发出中断请求（不是"已中断"，中断不保证成功）
#   - 调大 timeout_ms 会怎样：现在真的会生效——它给这条语句更多时间跑完
#   - 想让等待变短怎么办：优化 SQL / 减少读写量（这半句依然是真的）
_HONEST_FACTS = (
    "中断请求",     # 措辞是"发出请求"不是"已中断"
    "调大 timeout_ms",
    "正常关闭",
    "优化",
)
# 三个方向都不许出现的说法。
# 前一轮这里有一条"必须出现未调用"（断言驱动接口没被调）；本次真去调了它，
# 那条从"必须有的事实"翻成"不许再说的假话"——这正是同一件事的两种断言方向。
_FALSE_CLAIMS = (
    "不生效",               # 错：wait_for 确实在 timeout_s 处抛错
    "驱动无法中断",          # 错：驱动提供了 Connection.interrupt
    "未调用",               # 错：语句层超时时确实调了；"没调"是上一轮的说法
    "调大 timeout_ms 无效",  # 错：调大能让跑得完的语句跑完
    "调大 timeout_ms 不缩短",  # 错：上一轮的"调大没用"口径，已作废
    "请优化 SQL 或调大 timeout_ms",  # 错：暗示调大能解决等待
    "请调大 timeout_ms",     # 错：C1 消灭的正是这句（写路径原先的原话）
    "写入超时（",            # 错：报"（Xs）"式配置值 = 宣称已按配置超时
    "已中断",                # 错：中断是尽力而为，快跑完的语句可能不停
    "中断成功",              # 错：同上
)
# 上一版遗留措辞的黑名单。**刻意不叫"假话"**：这些短语在新文案里一处都没用，
# 语义上「实际等待可能远超该值」对提交支反而是成立的（提交不打断），所以不能
# 拿"它是假话"当禁令——那会让这道护栏在提交支上空转。
# 禁它们的理由是**口径一致性**：它们是上一轮那套"实等不可控"说法的残留，
# 重新出现在任何一支里都说明有人把旧文案搬了回来，要人工看一眼。
_LEGACY_PHRASES = ("实际等待可能远超该值", "实际等待不可控")
# 按分支的**正向**断言：真正要断的不变式，两头都有东西可断（不豁免、不空转）
_BRANCH_CLAIMS = {
    False: ("实际等待一般接近该值", "可能略超该值"),
    True: ("实际等待取决于提交本身", "不对提交发中断请求"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("path,where", [
    ("query", "execute"),   # 查询：execute 那一层的 wait_for
    ("query", "fetchmany"),  # 查询：fetchmany 那一层的 wait_for
    ("write", "execute"),   # 写：execute 那一层的 wait_for
    ("write", "commit"),     # 写：commit
], ids=["query-execute", "query-fetchmany", "write-execute", "write-commit"])
async def test_sqlite_timeout_message_states_real_cause(
    monkeypatch, path, where
):
    """查询两处 + 写两处的超时文案都必须落在真实因果上。

    四个超时点（查询 execute/fetchmany，写 execute/commit）共用一份 helper 的
    "到点做了什么"与"共享骨架"，文案一字不差——写路径曾经自己留着一份
    「写入超时（0.1s），请调大 timeout_ms」。commit 是唯一不对称的一支。
    """
    err, conn = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=100, where=where, path=path)
    msg = err.message

    # 错误码与 mysql/pg/redis 分支一致（都是 BAD_REQUEST → 400）
    assert err.code_enum is ErrorCode.BAD_REQUEST
    # 点名数据源与动作 + 给出实际生效的配置值（100ms 就是这步配的那个数）
    assert "sqlite" in msg.lower()
    assert {"query": "查询", "write": "提交" if where == "commit" else "写入"}[path] in msg
    assert "100ms" in msg
    # 真实因果三件套
    for fact in _HONEST_FACTS:
        assert fact in msg, f"文案缺了「{fact}」：{msg}"
    # 共享骨架逐字一致
    for frag in _SHARED_SKELETON:
        assert frag in msg, f"共享骨架缺了「{frag}」：{msg}"
    # 三个方向的假话一律不许出现（三支通用）
    for claim in _FALSE_CLAIMS:
        assert claim not in msg, f"文案出现假话「{claim}」：{msg}"
    # 上一版把「实际等待可能远超该值」放在 _FALSE_CLAIMS 里、又在三处把它豁免掉，
    # 结果对提交支是**空断言**：把那句塞回提交文案，七道护栏全绿。
    # 现在改成按分支的正向断言——那一支真正的不变式是"实等 ≈ 配置值、可能略超"，
    # 提交支则是"实等取决于提交本身"，两头都有东西可断。
    for frag in _BRANCH_CLAIMS[where == "commit"]:
        assert frag in msg, f"{where} 文案缺了「{frag}」：{msg}"
    # 连接不泄漏：异常照样走 __aexit__ 关闭（文案里最让人安心的那条事实）
    assert conn.closed is True


@pytest.mark.asyncio
async def test_sqlite_shared_skeleton_is_verbatim_in_log_and_both_messages(monkeypatch, caplog):
    """【上一轮立的规矩】日志 / 查询·写入文案 / 提交文案：骨架必须逐字相同。

    三处是同一个 helper 拼出来的，所以这不是"希望它们一致"，是"必须一致"。
    这道护栏拦的是文案漂移：有人只改其中一份、日志与用户读到的不一致时，
    它会红，而三种读法各自都通顺，不比对根本看不出来。
    """
    import logging

    seen: list[str] = []
    logs: list[str] = []
    for where, path in (("execute", "query"), ("commit", "write")):
        with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
            err, _ = await _capture_sqlite_timeout(
                monkeypatch, timeout_ms=300, where=where, path=path)
        seen.append(err.message)
        logs.append(caplog.text)

    # 用户消息：共享骨架逐字一致（不变）
    for frag in _SHARED_SKELETON:
        assert all(frag in s for s in seen), (
            f"共享骨架「{frag}」没在两处用户消息逐字出现：{seen}"
        )
    # 日志：固定字段集，不再承载人话骨架/SQL/target
    for text in logs:
        assert "dialect=sqlite" in text and "error_type=timeout" in text
        assert "datasource_id=" in text and "stage=" in text and "code=" in text
        for leaked in ("sql=", "target=", "共享骨架", "中断请求", "可能已经生效"):
            assert leaked not in text, (leaked, text)


@pytest.mark.asyncio
async def test_sqlite_commit_timeout_warns_write_may_have_landed(monkeypatch):
    """commit 超时必须说清「可能已经生效」——因为它一定会跑完。

    错误是在"等 commit 返回"这一刻抛的，随后 `async with` 退出的 close() 仍会等
    COMMIT 跑完：调用方拿到的是错误，数据却已经落库。实测真 aiosqlite + 真
    Connection.commit：wait_for(commit, 0.1) 在 0.10s 抛错，close() 等它跑完，
    rows=1、数据已落库。改造前是裸 `await db.commit()`，只会等到成功——所以这个
    中间态是给 commit 补 wait_for 时新造的，必须由文案兜住。
    对非幂等写入（自增键 INSERT、累加 UPDATE、扣库存），不提示就会引导用户重试
    → 重复写入。
    """
    err, _ = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=100, where="commit", path="write")
    msg = err.message

    assert "提交" in msg
    assert "可能已经生效" in msg and "重试前请先确认" in msg
    # 提交那一支的 advice 必须对提交有意义：SQL 早就跑完了，优化它一点用没有
    assert "优化这条 SQL 对提交没用" in msg
    # execute 那一支的 advice 不许漏进 commit 分支（指向错误的杠杆）
    assert "想让等待变短只能优化这条 SQL" not in msg
    # commit 不发中断请求，这句必须说清（否则"有没有中断"对用户是黑箱）
    assert "不对提交发中断请求" in msg
    # 共享骨架与另两支一致
    for frag in _SHARED_SKELETON:
        assert frag in msg, f"提交文案缺了「{frag}」：{msg}"


@pytest.mark.asyncio
async def test_sqlite_write_timeout_says_the_write_did_not_land(monkeypatch):
    """写入的 execute 超时 = 提交没走到，所以这次写入没有落库。

    这是本次行为变更给写路径带来的**新事实**：写路径的 commit 排在语句之后，
    语句这层一超时就直接返回错误，commit 根本轮不到；close() 之前从未提交过，
    连接关闭时未提交的事务被回滚。实测 600 万行 INSERT...SELECT 配 0.3s，
    调与不调 interrupt，dst 表都是 0 行。
    （与 commit 超时那支正相反——那一支提交已经跑完了，恰恰可能已落库。）
    """
    err, _ = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=100, where="execute", path="write")
    assert "没有落库" in err.message
    # 不许把"可能已生效"的话说给语句层：这里说它就是错的方向，会把用户推向重试
    assert "可能已经生效" not in err.message
    assert "重试前请先确认" not in err.message


@pytest.mark.asyncio
async def test_sqlite_write_commit_is_covered_by_timeout(monkeypatch):
    """写路径的 commit 必须被 wait_for 覆盖，且超时后真的给得出错误。

    改造前 `await db.commit()` 裸 await：同一个 FIFO 队列排在在飞语句后面
    **无界等待**，连超时错误都不会有——用户看到的只是一直转圈。
    """
    err, conn = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=200, where="commit", path="write")
    # commit 真的被调到了（不是提前 return / 不是根本没走到）
    assert conn.commit_calls == 1
    assert "写入" in err.message and "200ms" in err.message
    for fact in _HONEST_FACTS:
        assert fact in err.message, f"文案缺了「{fact}」：{err.message}"


@pytest.mark.asyncio
async def test_sqlite_write_commit_timeout_log_names_commit(monkeypatch, caplog):
    """commit 超时日志以固定字段 `stage=commit_timeout` 表达提交，而非字面 COMMIT。"""
    import logging

    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        err, _ = await _capture_sqlite_timeout(
            monkeypatch, timeout_ms=200, where="commit", path="write")

    text = caplog.text
    assert "stage=commit_timeout" in text
    assert "dialect=sqlite" in text and "error_type=timeout" in text
    assert "code=errors.step.writeTimeoutHint" in text
    assert "datasource_id=" in text and "elapsed_ms=" in text
    # 日志不再输出 SQL/target/字面 COMMIT；"可能已生效"只在用户文案里
    for leaked in ("COMMIT", "sql=", "target=", "可能已经生效", "250ms", "200ms"):
        assert leaked not in text, (leaked, text)
    assert "数据源写入超时（0.2s）" not in text
    assert "可能已经生效" in err.message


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
    err, _ = await _capture_sqlite_timeout(
        monkeypatch, timeout_ms=timeout_ms, where="execute", path="query")
    assert f"{shown_ms}ms" in err.message


@pytest.mark.asyncio
@pytest.mark.parametrize("path,where,subject", [
    ("query", "execute", "语句"),
    ("query", "fetchmany", "语句"),
    ("write", "execute", "语句"),
    ("write", "commit", "提交"),   # 日志与正文必须同样精确到"提交"
])
async def test_sqlite_timeout_log_records_real_facts(
    monkeypatch, caplog, path, where, subject
):
    """运维看的是日志：日志也必须记真实的东西，不能继续说「查询超时（0.1s）」。

    日志只承载固定字段集（datasource_id/dialect/stage/elapsed_ms/
    error_type/code），不再复述 SQL、target、毫秒配置值或人话骨架；
    真实因果与操作建议由同一 helper 生成的用户消息承担（另有骨架断言）。
    """
    import logging

    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        await _capture_sqlite_timeout(
            monkeypatch, timeout_ms=250, where=where, path=path)

    text = caplog.text
    stage = {
        ("query", "execute"): "query_timeout",
        ("query", "fetchmany"): "query_timeout",
        ("write", "execute"): "write_timeout",
        ("write", "commit"): "commit_timeout",
    }[(path, where)]
    code = (
        "errors.step.queryTimeoutHint" if path == "query"
        else "errors.step.writeTimeoutHint"
    )
    assert f"stage={stage}" in text
    assert "datasource_id=" in text and "dialect=sqlite" in text
    assert "elapsed_ms=" in text and "error_type=timeout" in text
    assert f"code={code}" in text
    for leaked in (
        "sql=", "target=", "250ms", "中断请求", "已中断",
        "数据源查询超时（0.25s）", "数据源写入超时（0.25s）",
        "实际等待不可控",
    ):
        assert leaked not in text, (leaked, text)


# ---------------------------------------------------------------------------
# 源码护栏：AST 扫真实会执行的代码
# ---------------------------------------------------------------------------


def _code_only(func) -> str:
    """函数源码去掉 docstring 与注释，只留**会执行、会发给用户**的那些字面量。

    为什么不能用 inspect.getsource 直接扫子串：docstring 里为了讲清"别写什么"
    而引用旧文案（"别沿用 mysql 那句「请优化 SQL…」"）会被扫成真命中——护栏自己
    制造假阳，就没人会再信它。ast.unparse 天然丢注释，docstring 逐个摘掉。
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                node.body = body[1:] or [ast.Pass()]
    return ast.unparse(ast.fix_missing_locations(tree))


_SQLITE_PATHS = ("_run_sqlite_query", "_run_sqlite_write")

# 确实不需要超时的 await（按 (函数名, await 源码) 登记）。
# 唯一一条登记项是中断请求：它**必须**被 wait_for 排除在外。
#   包上 wait_for 反而更糟：wait_for 超时只会把这次中断请求自己掐掉，
#   工作线程里的语句照跑不误，于是"有中断代码"和"没中断"效果一样，
#   却多了一份"我们处理了超时"的假象。所以它由另一道护栏
#   （test_sqlite_interrupt_await_is_never_wrapped_in_wait_for）反向钉住。
#
# **这张表现在只允许一种形态**（第一版是无约束白名单，被 M11 变异整条打穿：
# 把 commit 改成无界裸 await 再登记进来，七道护栏全绿——白名单成了后门，
# 等于"给 wait_for 加了开关"而不是"列出了例外"。所以例外必须是封闭的一组，
# 不是任意字符串；将来若真需要第二条，必须连同它的形状与理由一起加进
# _ALLOWED_EXEMPT_AWAITS 并让对应护栏跟着改。
_ALLOWED_EXEMPT_AWAITS = ("await _sqlite_interrupt(db)",)

_AWAIT_EXEMPT: dict[str, tuple[str, ...]] = {
    "_run_sqlite_query": _ALLOWED_EXEMPT_AWAITS,
    "_run_sqlite_write": _ALLOWED_EXEMPT_AWAITS,
}

# 提交那支**不许**发中断请求：它一旦出现在上面那张表里，就等于把 commit
# 重新变成无界等待而没人拦。这半句上一版只写在注释里（只活在注释里的不变式），
# 现在由 test_sqlite_await_exempt_is_a_closed_set 强制。
# 两种 await 源码形态各留一个名字：带 await 关键字的给 _bare_awaits（它扫整棵树的
# Await 节点），不带的那份给"不许被 wait_for 包住"那道护栏（它扫 wait_for 的第一个
# 实参，是 Call 不是 Await）。写混过一次，护栏因此永远绿。
_INTERRUPT_CALL_SRC = "_sqlite_interrupt(db)"
_INTERRUPT_AWAIT_SRC = "await " + _INTERRUPT_CALL_SRC


def _bare_awaits(func) -> list[str]:
    """列出函数里**没有被 asyncio.wait_for(...) 直接包裹**的 await。

    为什么必须走 AST 而不是子串/计数：
    - 按次数数（第一版）：`execute` 写在 if/else 两个分支里，裸 await 的 commit
      照样让计数达标 —— 这条护栏被自己的 if/else 骗过去了；
    - 按名字"至少出现一次"（第二版）：只把**无参 SQL 那条 else 分支**的 wait_for
      拆掉，`db.execute` 在另一分支里还包着，护栏照样绿 —— 而无参分支恰恰是
      最常见的调用形态（bind 为空就走它）。
    逐个 Await 节点看它自己被什么包着，才没有这两种漏法。
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    bare: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Await):
            continue
        val = node.value
        wrapped = (
            isinstance(val, ast.Call)
            and isinstance(val.func, ast.Attribute)
            and val.func.attr == "wait_for"
            and isinstance(val.func.value, ast.Name)
            and val.func.value.id == "asyncio"
        )
        if not wrapped:
            bare.append(ast.unparse(node))
    return [a for a in bare if a not in _AWAIT_EXEMPT.get(func.__name__, ())]


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_paths_keep_wait_for(name):
    """每个 await 都必须被 wait_for 覆盖（或在 _AWAIT_EXEMPT 里登记理由）。

    为什么这道护栏是必需的：夹具的假连接是**自己** raise TimeoutError，所以
    "wait_for 在 timeout_s 处抛错"这条前提在行为测试里证明不了——把某个 await
    的 wait_for 拆掉，裸 await 抛的还是同一个 TimeoutError（py3.13 下
    `asyncio.TimeoutError is TimeoutError`），行为测试与另外几道护栏全绿。
    而文案第一句恰恰是靠它才成立的。
    """
    bare = _bare_awaits(getattr(step_runner, name))
    assert not bare, (
        f"{name}：{bare} 是裸 await，没有 asyncio.wait_for 包装 —— "
        f"要么等下去没有上限，要么超时了也不给错误。"
        f"确实不需要超时的 await 请登记到 _AWAIT_EXEMPT 并说明理由"
    )


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_await_exempt_is_a_closed_set(name):
    """_AWAIT_EXEMPT 只允许登记 _ALLOWED_EXEMPT_AWAITS 里那几条。

    为什么这道护栏必需：第一版 _AWAIT_EXEMPT 是无约束白名单，于是
    "把 commit 改成裸 await、再登记进白名单"这个变异能让七道护栏全绿——
    白名单成了 wait_for 的后门，保护被自己撤销掉而不留痕迹。
    例外必须是**封闭的一组**：能进白名单的只有登记在案的那几种 await，
    每一种都有自己的反向护栏兜着（目前只有中断请求，由
    test_sqlite_interrupt_await_is_never_wrapped_in_wait_for 反向钉）。
    """
    extra = [a for a in _AWAIT_EXEMPT.get(name, ()) if a not in _ALLOWED_EXEMPT_AWAITS]
    assert not extra, (
        f"{name}：_AWAIT_EXEMPT 里登记了没进 _ALLOWED_EXEMPT_AWAITS 的 await {extra} —— "
        f"白名单是封闭的，不是任意字符串；真需要新的例外，先把它连同形状与理由"
        f"加进 _ALLOWED_EXEMPT_AWAITS，并给它配一条反向护栏"
    )


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_commit_await_is_never_exempt(name):
    """commit 的 await 不许被登记成豁免（登记了它就变回无界等待，且没人拦）。"""
    for src in _AWAIT_EXEMPT.get(name, ()):
        assert "commit" not in src, (
            f"{name}：把 {src} 登记成豁免了 —— 提交那一步会退回无界等待，"
            f"连超时错误都不会有，而所有护栏仍然全绿"
        )


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_paths_route_all_timeouts_to_shared_wording(name):
    """sqlite 每一条路径的每个超时分支都必须走同一个文案 helper。

    比"数出现次数"强：断言 **except asyncio.TimeoutError 的条数 == 走 helper 的条数**。
    少一条 = 有人给某个 await 新写了字面量文案（新增第三处超时的典型触发）；
    多一条 = 有人把文案内联回函数体，两条路径的说法开始漂移。
    """
    code = _code_only(getattr(step_runner, name))
    handlers = code.count("except asyncio.TimeoutError")
    shared = code.count("raise _sqlite_timeout_error(")
    assert handlers == shared, (
        f"{name}：{handlers} 处超时分支，只有 {shared} 处走了共享文案 helper；"
        f"新增 await 时必须复用 _sqlite_timeout_error，不得自写一份字面量"
    )


def _wrapped_awaits(func) -> list[str]:
    """列出被 asyncio.wait_for(...) 直接包裹的 await 源码。"""
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Await):
            continue
        val = node.value
        if (isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute)
                and val.func.attr == "wait_for"
                and isinstance(val.func.value, ast.Name)
                and val.func.value.id == "asyncio"):
            inner = val.args[0] if val.args else None
            out.append(ast.unparse(node) if inner is None else ast.unparse(inner))
    return out


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_interrupt_await_is_never_wrapped_in_wait_for(name):
    """中断请求不许被 asyncio.wait_for 包住——包了就等于没中断。

    配平不变式：这两道护栏是一对。keep_wait_for 盯"每个 await 要么被 wait_for
    包住、要么在 _AWAIT_EXEMPT 里登记"，本道盯"登记进来的这一条偏偏不许被包"。
    只留前一道的话，有人"好心"给中断请求也套上 timeout，
    wait_for 超时只会把这次请求自己掐掉：工作线程里的语句照跑不误，
    代码看起来处理了超时，效果与中断前完全一样。
    """
    wrapped = _wrapped_awaits(getattr(step_runner, name))
    # 比的是**内层调用**形态（_wrapped_awaits 剥掉 asyncio.wait_for 与 await 关键字）。
    # 这里第一版写成了带 await 的形态，于是这条护栏永远是绿的——它自己骗了自己，
    # 比没有还坏：以为"包住就有人拦"，实际没人拦。护栏必须自己先被变异验证。
    assert _INTERRUPT_CALL_SRC not in wrapped, (
        f"{name}：中断请求被 asyncio.wait_for 包住了 —— "
        f"wait_for 超时会把它自己掐掉，语句继续跑到底，等于没中断"
    )


def test_sqlite_interrupt_await_exists_in_every_statement_branch():
    """【裁定 1 的正面】语句层超时的每个分支都必须发出中断请求。

    这条与 test_sqlite_paths_keep_wait_for 互为反面：那条管"别漏掉保护"，
    这条管"别只写保护不写中断"。缺了它，中断功能会静悄悄地退回到
    上一轮那个坏状态，而所有文案测试照样全绿（文案在 helper 里，与调用方无关）。
    """
    for name in _SQLITE_PATHS:
        code = _code_only(getattr(step_runner, name))
        got = code.count(_INTERRUPT_CALL_SRC)
        # 查询两处（execute/fetchmany）、写一处（execute）；commit 那处刻意没有
        expect = 2 if name == "_run_sqlite_query" else 1
        assert got == expect, (
            f"{name}：只找到 {got} 处中断请求，应为 {expect} 处"
            f"（commit 超时按裁定不中断）"
        )


def test_sqlite_interrupt_helper_never_raises():
    """中断请求必须包 try/except 且**不重新抛出**——它盖掉超时错误就是事故。

    用户看到"驱动异常"而不是"查询超时"，等于把一句能指导下一步的话
    换成了他看不懂的词，还顺手弄丢"重试前先确认数据"这类提示。
    """
    import ast
    import inspect
    import textwrap

    src = textwrap.dedent(inspect.getsource(step_runner._sqlite_interrupt))
    tree = ast.parse(src)
    handlers = [n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler)]
    assert handlers, "中断请求没有包 try/except：驱动一抛就盖掉超时错误"
    for h in handlers:
        # 抓漏网的 re-raise。裸 `raise`（exc is None）**同样**是漏网：
        # 它在 except 里原样抛出捕获的异常，对中断这个场景等价于"没包"。
        # 第一版这里带了 `and n.exc is not None`，恰好把裸 raise 漏在条件之外，
        # 而上面两行注释描述的正是裸 raise 那一支——注释描述的恰好是条件漏掉的
        # 那种，护栏自己骗自己。（M7 当时用的是 `raise e` 形态，所以没暴露。）
        assert not any(
            isinstance(n, ast.Raise) for n in ast.walk(h)
        ), f"except 分支里又 raise 了（含裸 raise）：{ast.unparse(h)}"
    # bare `except:`（BaseException）会把 CancelledError 也吃掉
    for h in handlers:
        assert not (h.type is None), "用了裸 except，会把 CancelledError 一起吞掉"


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_paths_have_no_false_claims_in_code(name):
    """护栏扫**代码行**：sqlite 两条路径里不许出现任何一条假话或上一版遗留措辞。"""
    code = _code_only(getattr(step_runner, name))
    for claim in _FALSE_CLAIMS + _LEGACY_PHRASES:
        assert claim not in code, f"{name} 代码里出现假话「{claim}」"


def test_sqlite_wording_helper_has_no_false_claims_in_code():
    """文案 helper 本体同样受护栏（它是唯一发文案给用户的地方）。"""
    code = _code_only(step_runner._sqlite_timeout_error)
    for claim in _FALSE_CLAIMS + _LEGACY_PHRASES:
        assert claim not in code, f"文案 helper 里出现假话「{claim}」"
    for fact in _HONEST_FACTS:
        assert fact in code, f"文案 helper 里缺了「{fact}」"
    for frag in _SHARED_SKELETON:
        assert frag in code, f"文案 helper 里缺了共享骨架「{frag}」"
