"""`/run` 的「写入全局变量」开关（2026-10-12）。

四件事必须钉住：
1. `write_project_vars=true` + scope=global 规则 → 真落 bank_variables，
   且响应体 `written_vars` 报得出写了什么
2. 同上但规则是 bank 作用域 → **不落库**（bank 是本次调用内可见，不是全局）
3. **不传开关 → 不落库**：这条是承重墙。/run 另有 DataBankDrawer 的「运行」
   与 ExampleEditor 的「测试这一步」两个消费方，它们都只想看结果。
   哪天有人把默认值改成 true，这两个地方就会顺手改掉项目级共享变量。
   （承重的是 `test_default_does_not_write` —— 实测把默认值翻成 True 它会红；
   另一条 `..._even_with_empty_body` 钉的是 body 为 None 的兜底，不读默认值）
4. 值超 65535 字节 → 仍 200、`skipped_vars` 说清哪个变量为什么没写进去、不落库

试运行不产生调用日志，所以"没写进去"只能从响应体说 —— 第 4 条钉的正是这个面。

跑法（必须用 MySQL 独占库，规约拒绝 sqlite）：
    MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \\
        .venv/bin/pytest tests/test_bank_run_write_project_vars.py -q
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


async def _seed(session):
    """admin 用户 + 项目 + 自建数据源，返回 (headers, project_id, ds_id)。

    数据源必需：db_query 操作没绑源时 run_operation 会真 400
    「db_query 操作必须选择数据源」。execute_operation 被 monkeypatch 掉，
    所以这个源不会真被连（同一个 sqlite 内存源替身的写法全仓通用；
    早期那版示范在 test_capture_snapshot_api.py，该文件已随三期 Task 11 的
    快照层退役删除）。
    """
    from app.models.data_source import DataSource

    u = User(username="run_write", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    p = Project(code="run_write_p", name="run_write_p", owner_id=u.id)
    session.add(p)
    await session.flush()
    ds = DataSource(
        project_id=p.id, name="测试源", db_type="sqlite", host="127.0.0.1",
        port=None, database_name=":memory:", username="u", password_enc="ENC",
        is_enabled=True,
    )
    session.add(ds)
    await session.commit()
    return (
        {"Authorization": f"Bearer {create_access_token(u.username)}"},
        p.id,
        ds.id,
    )


async def _seed_op(session, pid: int, rules: list, ds_id: int) -> int:
    op = BankOperation(
        project_id=pid, name="查用户", op_type="db_query", sql_text="SELECT 1",
        capture_rules=rules, timeout_ms=5000, max_rows=100, is_write=False,
        datasource_id=ds_id,
    )
    session.add(op)
    await session.commit()
    return op.id


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _patch_exec(monkeypatch, result: dict):
    """双处 monkeypatch execute_operation。

    路由函数内是**函数内 import**（`from app.services.step_runner import
    execute_operation`），只打一处另一处仍拿真身，两处都得打。
    """
    from app.routers import bank as bank_router

    async def _fake_execute(op, ds, binds=None, **kw):
        return result

    monkeypatch.setattr(bank_router, "execute_operation", _fake_execute, raising=False)
    monkeypatch.setattr(
        "app.services.step_runner.execute_operation", _fake_execute, raising=False)


async def _vars(session, pid: int) -> dict:
    rows = (await session.execute(
        select(BankVariable).where(BankVariable.project_id == pid)
    )).scalars().all()
    return {v.name: v.value for v in rows}


async def test_project_scope_written_when_opted_in(session, monkeypatch):
    """显式要写 + scope=global → 落库，且响应体报得出写了什么。"""
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [{"var": "bcd", "path": "$.rows[0].created_at", "scope": "global"}],
        ds_id,
    )
    _patch_exec(monkeypatch, {"rows": [{"created_at": "2026-10-12 10:00:00"}]})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={"write_project_vars": True},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["written_vars"] == {"bcd": "2026-10-12 10:00:00"}
    assert body["skipped_vars"] == []
    # 第 47 轮 P2：响应 capture 必须包含 global 规则的捕获 —— 只取 interface 桶
    # 会让"运行"面板显示"无新增变量"（写回正常，用户看不出捕获到了）。
    assert body["capture"] == {"bcd": "2026-10-12 10:00:00"}
    assert await _vars(session, pid) == {"bcd": "2026-10-12 10:00:00"}


async def test_bank_scope_never_written_even_when_opted_in(session, monkeypatch):
    """bank 作用域是「本次调用内可见」，不是全局 —— 要写也不该落库。"""
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid, [{"var": "bcd", "path": "$.rows[0].created_at"}], ds_id,
    )
    _patch_exec(monkeypatch, {"rows": [{"created_at": "2026-10-12 10:00:00"}]})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={"write_project_vars": True},
        )
    assert r.status_code == 200, r.text
    assert r.json()["written_vars"] == {}
    assert await _vars(session, pid) == {}, "bank 作用域不许落 bank_variables"


async def test_default_does_not_write(session, monkeypatch):
    """**承重墙**：不传开关 → 不落库。

    /run 的另两个消费方（DataBankDrawer「运行」/ ExampleEditor「测试这一步」）
    都不传这个字段。默认值一旦翻成 true，它们就会顺手改掉项目级共享变量。
    """
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [{"var": "bcd", "path": "$.rows[0].created_at", "scope": "global"}],
        ds_id,
    )
    _patch_exec(monkeypatch, {"rows": [{"created_at": "2026-10-12 10:00:00"}]})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={"request_ctx": {"query": {}}},
        )
    assert r.status_code == 200, r.text
    assert r.json()["written_vars"] == {}
    assert await _vars(session, pid) == {}


async def test_default_does_not_write_even_with_empty_body(session, monkeypatch):
    """body 整个不发时也不落库（runOperation 无 requestCtx 时就不发 body）。

    **注意这条不承重「默认值翻车」**：body 为 None 时后端走
    `getattr(body, ..., False)` 兜底，压根不读默认值（实测：把默认值临时改成
    True，本条仍绿）。它钉的是 None 兜底这条路径本身；默认值由上面那条
    `test_default_does_not_write` 钉（那条实测会红）。
    """
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [{"var": "bcd", "path": "$.rows[0].created_at", "scope": "global"}],
        ds_id,
    )
    _patch_exec(monkeypatch, {"rows": [{"created_at": "2026-10-12 10:00:00"}]})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers,
        )
    assert r.status_code == 200, r.text
    assert await _vars(session, pid) == {}


async def test_oversized_value_skipped_and_reported(session, monkeypatch):
    """值超 65535 字节 → 仍 200，说清哪个变量为什么没写进去，且不落库。"""
    from app.services.project_var_writeback import MAX_WRITE_VALUE_BYTES

    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [{"var": "big", "path": "$.rows[0].blob", "scope": "global"}],
        ds_id,
    )
    _patch_exec(monkeypatch, {"rows": [{"blob": "x" * (MAX_WRITE_VALUE_BYTES + 1)}]})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={"write_project_vars": True},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["written_vars"] == {}
    assert [s["name"] for s in body["skipped_vars"]] == ["big"]
    # 理由要能读懂，且不能把整个超长值塞进响应体
    reason = body["skipped_vars"][0]["reason"]
    assert "big" in reason and str(MAX_WRITE_VALUE_BYTES) in reason
    assert len(reason) < 400, "理由不该把超长值原文带出来"
    assert await _vars(session, pid) == {}


async def test_dirty_scope_rule_does_not_borrow_other_bucket_value(
    session, monkeypatch
):
    """钉住口径：脏 `scope` 的规则不进任何桶，面板按"未捕获"显示。

    `split_captures` 用键存在性判定（`r.get("scope","interface")`），显式
    `null` / `""` / 未知值两个桶都不收；响应装配必须**同口径**，不能把它们
    "当成 interface"。

    ⚠️ 这条**不是**行为修复：审计 C 第 49 轮 P3-1 担心 `or "interface"` 会
    借用同名变量的桶值，但逐例比对（182 组 scope 组合，见 commit 正文）证明两种
    写法输出**完全一致** —— 桶里只可能有同 scope 规则产出的键。这里把口径钉死，
    防止以后有人"顺手优化"成另一套判定。
    另：脏 scope 规则整体退出 capture 是**第 46 轮**引入 `split_captures` 时的
    既有差异（对第 45 轮旧语义 182 例里有 130 例不同），已作为 P3 记入下轮。
    """
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [
            {"var": "x", "path": "$.a"},                              # 正常接口级
            {"var": "x", "path": "$.g", "scope": None},                # 脏：两桶都不收
        ],
        ds_id,
    )
    _patch_exec(monkeypatch, {"a": "iface-value", "g": "global-value"})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={},
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture"] == {"x": "iface-value"}, r.json()["capture"]


async def test_three_rules_dirty_scope_does_not_overwrite_global(
    session, monkeypatch
):
    """第 50 轮 P3-1：n=3 时旧写法会把 global 规则刚写入的值顶成 interface 值。

    第 49 轮曾断言「`or "interface"` 与对齐写法在 182 组组合上差异 0」——
    **结论错误**（只枚举到 n≤2）。审计 F 用 n=3 找到最小反例：
    interface 规则 + global 规则 + 同 var 的脏 scope 规则，旧写法让脏规则借用
    interface 桶值，把 global 已写入的 `global-value` 覆盖成 `iface-value`。
    本用例是那条回归的判别力守卫（回退 `or "interface"` 必须变红）。
    """
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [
            {"var": "x", "path": "$.a"},                        # interface
            {"var": "x", "path": "$.g", "scope": "global"},     # global
            {"var": "x", "path": "$.a", "scope": None},         # 脏：两桶都不收
        ],
        ds_id,
    )
    _patch_exec(monkeypatch, {"a": "iface-value", "g": "global-value"})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={},
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture"] == {"x": "global-value"}, r.json()["capture"]


async def test_cross_scope_same_var_keeps_rule_order(session, monkeypatch):
    """第 48 轮 P3：跨 scope 同名 var 的响应 capture 必须保持「后写覆盖」。

    第 47 轮把响应 capture 写成 `{**interface, **global}` —— 恒让 global 胜，
    与 `4def7b2^` 的 `capture_values(result, op.capture_rules)`（全部规则按原始
    顺序）不等价：global 规则在前、interface 规则在后且同名时，旧语义给
    interface 值、合并式给 global 值。本用例钉住修复后的语义。
    """
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [
            {"var": "x", "path": "$.g", "scope": "global"},
            {"var": "x", "path": "$.a", "scope": "interface"},
        ],
        ds_id,
    )
    _patch_exec(monkeypatch, {"a": "iface-value", "g": "global-value"})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={},
        )
    assert r.status_code == 200, r.text
    # 后写的 interface 规则胜出（旧语义），不是恒 global 胜
    assert r.json()["capture"] == {"x": "iface-value"}, r.json()["capture"]


async def test_cross_scope_later_miss_is_not_overwritten_by_stale_value(
    session, monkeypatch
):
    """后写规则未命中（None）时，不能被另一 scope 的已捕获值顶掉。

    旧语义（`4def7b2^`）：最后一条规则没捕获到 → 响应 `capture` 是该变量的
    None（"没捕获到"可见）。`{**iface, **global}` 会把它覆盖成 global 的值，
    于是一个**没被捕获到的**变量在"运行"面板里显示成有值 —— 静默给错值。
    """
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [
            {"var": "x", "path": "$.g", "scope": "global"},
            {"var": "x", "path": "$.missing", "scope": "interface"},
        ],
        ds_id,
    )
    _patch_exec(monkeypatch, {"a": "iface-value", "g": "global-value"})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={},
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture"] == {"x": None}, r.json()["capture"]


async def test_run_reports_capture_skipped_when_budget_exhausted(
    session, monkeypatch
):
    """第 53 轮：预算耗尽时响应体要报 `capture_skipped`（审计 L 的 P3-2）。

    没有这条，把 `bank.py` 里取数挪到 `with request_budget()` 块外（恒 0）
    现有测试全绿 —— 可观测性等于没有回归保护。
    """
    from app.services import regex_isolated as ri

    monkeypatch.setattr(ri, "_REQUEST_BUDGET_S", 1e-9)
    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(
        session, pid,
        [{"var": "x", "path": "$.a"}, {"var": "y", "path": "$.g"}],
        ds_id,
    )
    _patch_exec(monkeypatch, {"a": "v1", "g": "v2"})

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["capture"] == {"x": None, "y": None}, body["capture"]
    assert body["capture_skipped"] == 2, body
