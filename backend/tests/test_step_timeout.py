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
# sqlite 超时文案：如实说明「错误会发生，但实际等待由语句本身决定」
#
# 实测过的因果链（真 aiosqlite + 真 sqlite 文件，不是推断）：
#   1. aiosqlite.connect(timeout=) 是 sqlite 的 **busy 等待超时**，不是语句超时；
#   2. 外层 asyncio.wait_for 确实在 timeout 处抛 TimeoutError（所以错误是有的）；
#   3. 但工作线程里那条语句继续跑，async with 退出的 close() 走同一个 FIFO 队列
#      等它跑完 → 调用方实际等待 = 语句真实耗时；
#   4. 调大 timeout_ms **不改变实等时长**（等多久取决于语句本身），它只决定
#      "跑得完的语句会不会报错" —— 实测真耗 0.222s 的语句配 100ms 报错、实等
#      0.223s，配 1000ms 成功、实等 0.221s；真耗 2.2s 的语句配 2000ms 仍报错、
#      配 30000ms 成功。所以"调大无效"和"调大有用"都是半截话。
#   5. 当前实现**没有调用**驱动提供的中断接口（aiosqlite Connection.interrupt，
#      core.py:228），是"没调"不是"不能调"——后者是永久技术事实，前者是待修的债。
#   6. 操作跑完后连接才关闭，**不泄漏**（aiosqlite close() 的 finally 里
#      _stop_running() 保证线程退出；实测 5 次调用后残留线程 0 个）。
#   7. **commit 是唯一不对称的一支**：错误是在"等 commit 返回"这一刻抛的，随后
#      close() 仍会等 COMMIT 跑完 —— 调用方拿到错误，数据却已落库。实测真
#      Connection.commit：wait_for(commit, 0.1) 在 0.10s 抛错，close() 等它跑完，
#      rows=1、数据已落库。这个中间态是"给 commit 补 wait_for"时新造的，所以
#      它的文案必须单独写：说清可能已生效 + 重试前先确认，advice 也不能再指向
#      "优化这条 SQL"（提交卡住时 SQL 早就跑完了）。
#
# 覆盖查询两处（execute / fetchmany）与写两处（execute / commit）——写路径曾经
# 留着同款骗人文案「写入超时（0.1s），请调大 timeout_ms」，且 commit 当时连
# wait_for 都没有（无界等待，连超时错误都不会有）。
#
# 夹具只在**驱动边界**换假连接，step_runner 的 sqlite 分支、文案、日志全是真跑的；
# 不为了验一段文案去真跑几秒的慢 SQL（同 test_bank.py 里 _HangDB 的做法）。
# 假连接是**自己** raise TimeoutError，所以"wait_for 真的在 timeout_s 处抛错"这条
# 前提在行为测试里证明不了（拆掉包装后裸 await 抛的还是同一个异常），另由两道
# 源码护栏钉住：test_sqlite_paths_keep_wait_for（逐个 Await 节点看有没有被
# asyncio.wait_for 包住）、test_sqlite_paths_route_all_timeouts_to_shared_wording
# （超时分支数 == 走共享文案的条数）。
# ---------------------------------------------------------------------------


def _sqlite_stub():
    """最小数据源替身：sqlite 分支只读 id 与 database_name。"""
    from types import SimpleNamespace

    return SimpleNamespace(id=1, db_type="sqlite", database_name=":memory:")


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
    """假 aiosqlite 连接：async with + row_factory + execute/fetchmany/commit。"""

    Row = object

    def __init__(self, *, hang_execute=False, hang_fetch=False, hang_commit=False):
        self._hang_execute = hang_execute
        self._hang_fetch = hang_fetch
        self._hang_commit = hang_commit
        self.row_factory = None
        self.entered = False
        self.closed = False
        self.commit_calls = 0

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *exc):
        # 真实 aiosqlite 在这里 close()（core.py:171），走 FIFO 队列等在飞语句跑完，
        # finally 里 _stop_running() 保证线程退出——文案里"连接会正常关闭"说的就是
        # 这条路径：不泄漏，但也因此实际等待不可控。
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


def _install_fake_aiosqlite(monkeypatch, conn):
    """把 sys.modules 里的 aiosqlite 换成返回 conn 的假模块。"""
    import sys
    from types import SimpleNamespace as _NS

    monkeypatch.setitem(
        sys.modules, "aiosqlite",
        _NS(Row=object, connect=lambda *a, **k: conn),
    )
    return conn


async def _capture_sqlite_timeout(monkeypatch, *, timeout_ms, where, path="query"):
    """驱动边界造超时，取回 (AppError, 假连接)。

    where ∈ {execute, fetchmany, commit}；path ∈ {query, write}。
    名字不叫 _sqlite_timeout_error：生产侧同名 helper 签名完全不同（那个返回
    AppError，这个驱动一次执行），同名必然在将来 `from ... import` 时撞车。
    """
    hang = {"execute": "hang_execute", "fetchmany": "hang_fetch", "commit": "hang_commit"}
    conn = _install_fake_aiosqlite(
        monkeypatch, _LiteConn(**{hang[where]: True}))
    with pytest.raises(AppError) as ei:
        if path == "query":
            await step_runner._run_sqlite_query(
                _sqlite_stub(), "SELECT 1", {}, timeout_ms=timeout_ms, max_rows=10)
        else:
            await step_runner._run_sqlite_write(
                _sqlite_stub(), "UPDATE t SET a=1", {}, timeout_ms=timeout_ms)
    return ei.value, conn


# 文案必须同时说清的三件事（缺一件就是又在骗人）：
#   - 为什么会等这么久：实现没调中断接口，语句继续跑，close 要等它；
#   - 调大 timeout_ms 会怎样：等的时间不变，只是让跑得完的语句不再报错；
#   - 想让等待变短怎么办：优化 SQL / 减少读写量（这半句是真的，别再删）。
_HONEST_FACTS = ("未调用", "中断接口", "远超", "调大", "优化", "正常关闭")
# 三个方向都不许出现的说法
_FALSE_CLAIMS = (
    "不生效",               # 错：wait_for 确实在 timeout_s 处抛错
    "驱动无法中断",          # 错：是实现没调，不是驱动不能
    "调大 timeout_ms 无效",  # 错：调大能让跑得完的语句跑完（不缩短等待 ≠ 无效）
    "请优化 SQL 或调大 timeout_ms",  # 错：暗示调大能解决等待
    "请调大 timeout_ms",     # 错：C1 消灭的正是这句（写路径原先的原话）
    "写入超时（",            # 错：报"（Xs）"式配置值 = 宣称已按配置超时
)


@pytest.mark.asyncio
@pytest.mark.parametrize("path,where", [
    ("query", "execute"),   # 查询：execute 那一层的 wait_for
    ("query", "fetchmany"),  # 查询：fetchmany 那一层的 wait_for
    ("write", "execute"),   # 写：execute 那一层的 wait_for
    ("write", "commit"),     # 写：commit（改造前裸 await，无界等待）
], ids=["query-execute", "query-fetchmany", "write-execute", "write-commit"])
async def test_sqlite_timeout_message_states_real_cause(
    monkeypatch, path, where
):
    """查询两处 + 写两处的超时文案都必须落在真实因果上。

    四个超时点（查询 execute/fetchmany，写 execute/commit）共用一份 helper 的
    "为什么会等这么久"，文案一字不差——写路径曾经自己留着一份
    「写入超时（0.1s），请调大 timeout_ms」，而那半句"调大"会把用户引向一个
    不缩短等待、只决定成败的旋钮。commit 是唯一不对称的一支（见下面两条）。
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
    # 三个方向的假话一律不许出现
    for claim in _FALSE_CLAIMS:
        assert claim not in msg, f"文案出现假话「{claim}」：{msg}"
    # 连接不泄漏：异常照样走 __aexit__ 关闭（文案里最让人安心的那条事实）
    assert "正常关闭" in msg
    assert conn.closed is True


@pytest.mark.asyncio
async def test_sqlite_commit_timeout_warns_write_may_have_landed(monkeypatch):
    """commit 超时必须说清「可能已经生效」——这是本次修复自己造出来的中间态。

    错误是在"等 commit 返回"这一刻抛的，随后 `async with` 退出的 close() 仍会等
    COMMIT 跑完：调用方拿到的是错误，数据却已经落库。实测真 aiosqlite + 真
    Connection.commit：wait_for(commit, 0.1) 在 0.10s 抛错，close() 等它跑完，
    rows=1、数据已落库。改造前是裸 `await db.commit()`，只会等到成功——所以这个
    中间态是本次给 commit 补 wait_for 时新造的，必须由文案兜住。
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
    # 但"为什么会等这么久"那段仍与另两支一致
    for fact in ("未调用", "中断接口", "调大", "正常关闭"):
        assert fact in msg, f"提交文案缺了「{fact}」：{msg}"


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
    """commit 超时的日志要能看出是卡在提交上（sql=COMMIT），不是笼统"写入超时"。"""
    import logging

    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        await _capture_sqlite_timeout(
            monkeypatch, timeout_ms=200, where="commit", path="write")

    text = caplog.text
    assert "COMMIT" in text
    assert "未调用" in text and "中断接口" in text
    # 旧日志措辞（暗示已按配置超时）不许残留在 sqlite 写路径上
    assert "数据源写入超时（0.2s）" not in text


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

    日志要能回答"为什么等了这么久"：配置值 + 已超 + 实现没调中断接口。
    并且日志与正文**同一精度**：正文说"等多久取决于语句/提交本身"，日志就不许用
    更松的"实际等待不可控"——运维读到的不能比用户读到的更含糊。
    """
    import logging

    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        await _capture_sqlite_timeout(
            monkeypatch, timeout_ms=250, where=where, path=path)

    text = caplog.text
    assert "250ms" in text
    assert "未调用" in text and "中断接口" in text
    assert f"实际等待取决于{subject}本身" in text
    assert "实际等待不可控" not in text   # 比正文松一刀的说法，不许出现
    # 旧日志措辞（暗示已按配置超时）不许残留在 sqlite 路径上
    assert "数据源查询超时（0.25s）" not in text
    assert "数据源写入超时（0.25s）" not in text
    # commit 那一支的日志也要带"可能已生效"——运维同样需要知道数据可能已落库
    if where == "commit":
        assert "可能已经生效" in text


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

# 确实不需要超时的 await（按 (函数名, await 源码) 登记）。留空是有意的：sqlite
# 这两个函数里的每个 await 都可能无限期挂住（工作线程 + FIFO 队列），谁要加一个
# 真的不需要超时的 await，必须在这里显式登记并说明理由——不能靠"忘了包"蒙混过关。
_AWAIT_EXEMPT: dict[str, tuple[str, ...]] = {}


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
    """每个 await 都必须被 wait_for 覆盖：拆掉任一分支的包装都要红。

    为什么这道护栏是必需的：夹具的假连接是**自己** raise TimeoutError，所以
    "wait_for 在 timeout_s 处抛错"这条前提在行为测试里证明不了——把某个 await
    的 wait_for 拆掉，裸 await 抛的还是同一个 TimeoutError（py3.13 下
    `asyncio.TimeoutError is TimeoutError`），行为测试与另外三道护栏全绿。
    而文案第一句恰恰是靠它才成立的。
    """
    bare = _bare_awaits(getattr(step_runner, name))
    assert not bare, (
        f"{name}：{bare} 是裸 await，没有 asyncio.wait_for 包装 —— "
        f"要么等下去没有上限，要么超时了也不给错误。"
        f"确实不需要超时的 await 请登记到 _AWAIT_EXEMPT 并说明理由"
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


@pytest.mark.parametrize("name", _SQLITE_PATHS)
def test_sqlite_paths_have_no_false_claims_in_code(name):
    """护栏扫**代码行**：sqlite 两条路径里不许出现任何一条假话字面量。"""
    code = _code_only(getattr(step_runner, name))
    for claim in _FALSE_CLAIMS:
        assert claim not in code, f"{name} 代码里出现假话「{claim}」"


def test_sqlite_wording_helper_has_no_false_claims_in_code():
    """文案 helper 本体同样受护栏（它是唯一发文案给用户的地方）。"""
    code = _code_only(step_runner._sqlite_timeout_error)
    for claim in _FALSE_CLAIMS:
        assert claim not in code, f"文案 helper 里出现假话「{claim}」"
    for fact in _HONEST_FACTS:
        assert fact in code, f"文案 helper 里缺了「{fact}」"

