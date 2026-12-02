from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import event, select

from app.main import audit_existing_regexes
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable, SOURCE_AUTO, SOURCE_MANUAL
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.routers.mock import _resolve_and_run_steps
from app.security import hash_password
from app.services import (
    bank_vars,
    fallback_proxy,
    http_pool,
    log_retention,
    log_stats,
    log_writer,
    mock_cache,
    mock_router,
    project_var_writeback,
    regex_isolated,
)


async def _seed_project(session, code: str = "w3a") -> tuple[User, Project]:
    u = User(username=f"u_{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def test_exact_route_short_circuit_skips_regex_ipc(session, monkeypatch):
    """命中 exact 路由时走 O(1) exact_index 短路，完全跳过 _match_all 与 regex_eval IPC。"""
    _, p = await _seed_project(session, "exact_sc")
    regex_api = Api(
        project_id=p.id,
        method="GET",
        path="^/orders/[0-9]+$",
        match_type="regex",
        name="正则订单",
    )
    exact_api = Api(
        project_id=p.id,
        method="GET",
        path="/orders/42",
        match_type="exact",
        name="精确订单",
    )
    session.add_all([regex_api, exact_api])
    await session.commit()
    await session.refresh(regex_api)
    await session.refresh(exact_api)

    session.add_all([
        ApiExample(api_id=regex_api.id, name="r", is_default=True, response_body='{"m":"regex"}'),
        ApiExample(api_id=exact_api.id, name="e", is_default=True, response_body='{"m":"exact"}'),
    ])
    await session.commit()

    calls = 0

    def _boom_regex_eval(jobs, **kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("exact 命中不应触发 regex_eval")

    monkeypatch.setattr(regex_isolated, "regex_eval", _boom_regex_eval)
    res = await mock_router.match_request(session, p.code, "GET", "/orders/42", {}, {})
    assert res is not None
    assert res.api.id == exact_api.id
    assert calls == 0

    monkeypatch.undo()
    res_regex = await mock_router.match_request(session, p.code, "GET", "/orders/99", {}, {})
    assert res_regex is not None
    assert res_regex.api.id == regex_api.id


async def test_bank_vars_domain_invalidation_preserves_route_cache(session):
    """只改 BankVariable 时只递增 bank_vars_epoch，保留 project/candidates/examples 缓存。"""
    _, p = await _seed_project(session, "bv_scope")
    api = Api(project_id=p.id, method="GET", path="/bv", match_type="exact", name="bv")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="d", is_default=True, response_body="ok"))
    session.add(
        BankVariable(project_id=p.id, name="tok", value="v1", scope="global", api_id=None)
    )
    await session.commit()

    proj1 = await mock_cache.get_project(session, p.code)
    cand1 = await mock_cache.get_candidates(session, p.id, "GET")
    ex1 = await mock_cache.get_examples(session, api.id)
    g1, i1 = await mock_cache.get_bank_vars(session, p.id, api.id)
    assert proj1 is not None and len(cand1) == 1 and len(ex1[0]) == 1
    assert g1 == {"tok": "v1"} and i1 == {}

    ep_before = mock_cache.current_epoch()
    bank_ep_before = mock_cache.current_bank_vars_epoch()

    await project_var_writeback.upsert_project_writes(
        session,
        p.id,
        {"tok": {"value": "v2", "scope": "global"}},
    )
    await session.commit()

    assert mock_cache.current_epoch() == ep_before
    assert mock_cache.current_bank_vars_epoch() > bank_ep_before
    cand2 = await mock_cache.get_candidates(session, p.id, "GET")
    assert cand2 is cand1
    g2, i2 = await mock_cache.get_bank_vars(session, p.id, api.id)
    assert g2 == {"tok": "v2"} and i2 == {}


async def test_bank_vars_api_key_isolation_and_batch_upsert(session):
    """验证 api_key 生成列索引查询与 batch IN writeback 行为（含超限跳过与 manual->auto 翻转）。"""
    _, p1 = await _seed_project(session, "bv_a")
    _, p2 = await _seed_project(session, "bv_b")
    a1 = Api(project_id=p1.id, method="GET", path="/a1", name="a1")
    a2 = Api(project_id=p1.id, method="GET", path="/a2", name="a2")
    b1 = Api(project_id=p2.id, method="GET", path="/b1", name="b1")
    session.add_all([a1, a2, b1])
    await session.commit()
    await session.refresh(a1)
    await session.refresh(a2)
    await session.refresh(b1)

    session.add_all([
        BankVariable(project_id=p1.id, name="g", value="p1g", scope="global", api_id=None),
        BankVariable(
            project_id=p1.id,
            name="same_val",
            value="keep",
            scope="global",
            api_id=None,
            source=SOURCE_MANUAL,
        ),
        BankVariable(project_id=p1.id, name="loc", value="a2v", scope="interface", api_id=a2.id),
        BankVariable(project_id=p2.id, name="g", value="p2g", scope="global", api_id=None),
    ])
    await session.commit()

    oversized = "x" * (project_var_writeback.MAX_WRITE_VALUE_BYTES + 10)
    skipped = await project_var_writeback.upsert_project_writes(
        session,
        p1.id,
        {
            "g": {"value": "p1g", "scope": "global"},
            "same_val": {"value": "keep", "scope": "global"},
            "loc": {"value": "a1v", "scope": "interface"},
            "too_big": {"value": oversized, "scope": "global"},
        },
        api_id=a1.id,
    )
    await session.commit()
    assert [name for name, _ in skipped] == ["too_big"]

    g_a1, i_a1 = await bank_vars.load_bank_vars(session, p1.id, a1.id)
    assert g_a1["g"] == "p1g"
    assert g_a1["same_val"] == "keep"
    assert i_a1 == {"loc": "a1v"}

    g_none, i_none = await bank_vars.load_bank_vars(session, p1.id, None)
    assert i_none == {}
    assert g_none["g"] == "p1g"

    row_flipped = (
        await session.execute(
            select(BankVariable).where(
                BankVariable.project_id == p1.id,
                BankVariable.api_key == 0,
                BankVariable.name == "same_val",
            )
        )
    ).scalar_one()
    assert row_flipped.source == SOURCE_AUTO


async def test_mock_resolve_and_run_steps_batch_prefetch(session, monkeypatch):
    """多步骤批量预查 BankOperation 与 DataSource，消除循环内逐条 N+1 SELECT。"""
    _, p = await _seed_project(session, "batch_steps")
    ds1 = DataSource(
        project_id=p.id,
        name="ds1",
        db_type="mysql",
        host="127.0.0.1",
        port=3306,
        database_name="d1",
        username="u",
        password_enc="enc",
    )
    ds2 = DataSource(
        project_id=p.id,
        name="ds2",
        db_type="mysql",
        host="127.0.0.1",
        port=3306,
        database_name="d2",
        username="u",
        password_enc="enc",
    )
    session.add_all([ds1, ds2])
    await session.commit()
    await session.refresh(ds1)
    await session.refresh(ds2)

    op1 = BankOperation(
        project_id=p.id, name="op1", op_type="db_query", datasource_id=ds1.id, sql_text="SELECT 1"
    )
    op2 = BankOperation(
        project_id=p.id, name="op2", op_type="db_query", datasource_id=ds2.id, sql_text="SELECT 2"
    )
    op3 = BankOperation(
        project_id=p.id, name="op3", op_type="db_query", datasource_id=ds1.id, sql_text="SELECT 3"
    )
    session.add_all([op1, op2, op3])
    await session.commit()
    await session.refresh(op1)
    await session.refresh(op2)
    await session.refresh(op3)

    from app.routers import mock as mock_router_mod

    seen_ops: list[int] = []

    async def _fake_exec_steps(ops, cfgs, binds, **kwargs):
        seen_ops.extend(o.id for o, _ds in ops)
        return {}, {}, None

    monkeypatch.setattr(mock_router_mod, "execute_steps_detailed", _fake_exec_steps)

    sql_counts = {"ops": 0, "ds": 0}
    sync_engine = session.get_bind()

    def _count_sql(conn, cursor, statement, parameters, context, executemany):
        low = statement.lower()
        if "from simmock_bank_operations" in low:
            sql_counts["ops"] += 1
        elif "from simmock_data_sources" in low:
            sql_counts["ds"] += 1

    event.listen(sync_engine, "before_cursor_execute", _count_sql)
    try:
        details: list = []
        bank, _ = await _resolve_and_run_steps(
            session,
            p.id,
            [
                {"op_id": op1.id},
                {"op_id": op2.id},
                {"op_id": op3.id},
            ],
            details=details,
            phase="前置",
        )
    finally:
        event.remove(sync_engine, "before_cursor_execute", _count_sql)

    assert seen_ops == [op1.id, op2.id, op3.id]
    assert bank == {}
    assert sql_counts["ops"] == 1
    assert sql_counts["ds"] == 1


async def test_http_pool_cookie_isolation_and_sni_partition(session, monkeypatch):
    """共享 httpx 连接池必须丢弃 Set-Cookie，并严格按 SNI hostname 分池。"""
    c_plain = await http_pool.get_shared_async_client()
    c_a1 = await http_pool.get_shared_async_client(sni_hostname="a.example")
    c_b = await http_pool.get_shared_async_client(sni_hostname="b.example")
    c_a2 = await http_pool.get_shared_async_client(sni_hostname="a.example")

    assert c_a1 is c_a2
    assert c_plain is not c_a1
    assert c_a1 is not c_b

    req = httpx.Request("GET", "https://a.example/test")
    resp = httpx.Response(200, request=req, headers={"set-cookie": "sid=secret; Path=/"})
    c_a1.cookies.extract_cookies(resp)
    assert len(c_a1.cookies.jar) == 0

    # 验证 fallback_proxy 使用共享客户端（未 monkeypatch AsyncClient 时）
    from contextlib import asynccontextmanager

    captured_sni: list[str | None] = []
    orig_acquire = http_pool.acquire_shared_async_client

    @asynccontextmanager
    async def _wrapped_acquire(sni_hostname: str | None = None):
        captured_sni.append(sni_hostname)
        transport = httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                content=b'{"ok":true}',
                headers={"set-cookie": "upstream=bad"},
            )
        )
        async with httpx.AsyncClient(
            transport=transport,
            cookies=http_pool._NoOpCookieJar(),
        ) as c:
            yield c

    monkeypatch.setattr(http_pool, "acquire_shared_async_client", _wrapped_acquire)
    monkeypatch.setattr(
        fallback_proxy,
        "_check_url",
        lambda cfg: ("https://127.0.0.1", "up.example", "up.example"),
    )
    _, p = await _seed_project(session, "fb_pool")
    p.fallback_upstream = {"enabled": True, "base_url": "https://up.example", "timeout_s": 5}
    res = await fallback_proxy.forward(
        p, method="GET", path="/ping", query=None, headers={}, body=None
    )
    assert res is not None and res.status == 200
    assert captured_sni == ["up.example"]
    monkeypatch.setattr(http_pool, "acquire_shared_async_client", orig_acquire)


async def test_log_stats_cache_deepcopy_and_invalidation(session):
    """log_stats 短缓存返回深拷贝，且经同步/异步写日志或批量清理均立即失效。"""
    _, p = await _seed_project(session, "stats_c")
    p.log_retention_days = 1
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(
        RequestLog(
            project_id=p.id,
            request_method="GET",
            request_path="/s1",
            response_status=200,
            latency_ms=10,
            total_ms=10,
            created_at=now - timedelta(hours=1),
        )
    )
    await session.commit()

    since = now - timedelta(hours=2)
    until = now + timedelta(hours=1)
    r1 = await log_stats.compute_stats(session, p.id, since=since, until=until)
    assert r1.summary.total == 1
    r1.summary.total = 999

    r2 = await log_stats.compute_stats(session, p.id, since=since, until=until)
    assert r2.summary.total == 1

    # 1) 同步 write_log 失效缓存
    await log_writer.write_log(
        session,
        project_id=p.id,
        api_id=None,
        api_name=None,
        example_id=None,
        example_name=None,
        request_method="GET",
        request_path="/s2",
        request_headers={},
        request_query={},
        request_body=None,
        response_status=200,
        response_headers={},
        response_body="ok",
        latency_ms=5,
        client_ip="127.0.0.1",
        matched_rule="exact",
        need_id=True,
    )
    r3 = await log_stats.compute_stats(session, p.id, since=since, until=until)
    assert r3.summary.total == 2

    # 2) 异步 log_writer batch flush 失效缓存
    await log_writer.start()
    try:
        await log_writer.write_log(
            session,
            project_id=p.id,
            api_id=None,
            api_name=None,
            example_id=None,
            example_name=None,
            request_method="GET",
            request_path="/s3",
            request_headers={},
            request_query={},
            request_body=None,
            response_status=200,
            response_headers={},
            response_body="ok",
            latency_ms=5,
            client_ip="127.0.0.1",
            matched_rule="exact",
            need_id=False,
        )
        await log_writer.flush_now()
    finally:
        await log_writer.stop()

    r4 = await log_stats.compute_stats(session, p.id, since=since, until=until)
    assert r4.summary.total == 3

    # 3) log_retention 清理触发失效
    old_log = RequestLog(
        project_id=p.id,
        request_method="GET",
        request_path="/old",
        response_status=200,
        latency_ms=5,
        total_ms=5,
        created_at=now - timedelta(days=5),
    )
    session.add(old_log)
    await session.commit()
    r_pre = await log_stats.compute_stats(
        session, p.id, since=now - timedelta(days=6), until=until
    )
    assert r_pre.summary.total == 4
    res_ret = await log_retention.cleanup_once(project_id=p.id, now=now)
    assert res_ret["deleted"] >= 1
    r5 = await log_stats.compute_stats(
        session, p.id, since=now - timedelta(days=6), until=until
    )
    assert r5.summary.total == 3


async def test_log_writer_batch_sync_and_audit_regexes_merged_queries(session):
    """验证 _materialize_batch_sync 混合批次脱敏容错，及 audit_existing_regexes 合并查询。"""
    items, failed = log_writer._materialize_batch_sync([
        (
            "__raw__",
            {
                "project_id": 1,
                "api_id": None,
                "api_name": "a",
                "example_id": None,
                "example_name": None,
                "request_method": "POST",
                "request_path": "/login",
                "request_headers": {"authorization": "Bearer supersecret123"},
                "request_query": {},
                "request_body": '{"password": "p1"}',
                "response_status": 200,
                "response_headers": {},
                "response_body": "x" * 10000,
                "latency_ms": 1,
                "client_ip": "127.0.0.1",
                "matched_rule": "exact",
                "delay_ms": 0,
                "steps_detail": None,
                "upstream_refs": None,
            },
        ),
        ("__raw__", {"invalid_kwarg": True}),
    ])
    assert failed == 1
    assert len(items) == 1
    assert "supersecret123" not in (items[0].get("request_headers") or "")
    assert "p1" not in (items[0].get("request_body") or "")

    _, p = await _seed_project(session, "audit_m")
    bad_api = Api(
        project_id=p.id,
        method="GET",
        path="([a-z]+)+$",
        match_type="regex",
        name="bad_regex",
    )
    bad_tpl = Api(
        project_id=p.id,
        method="GET",
        path="/{a}{b}",
        match_type="template",
        name="bad_tpl",
    )
    op = BankOperation(
        project_id=p.id,
        name="bad_cap",
        op_type="http_request",
        http_method="GET",
        http_url="https://example.com",
        capture_rules=[{"name": "x", "jsonpath": "$.a", "regex": "(a+)+$"}],
    )
    session.add_all([bad_api, bad_tpl, op])
    await session.commit()
    await session.refresh(bad_api)
    session.add(
        ApiExample(
            api_id=bad_api.id,
            name="bad_ex",
            match_query={"q": {"operator": "matches", "value": "(a+)+$"}},
        )
    )
    await session.commit()

    selects = 0
    sync_engine = session.get_bind()

    def _cnt(conn, cursor, statement, parameters, context, executemany):
        nonlocal selects
        if statement.lstrip().lower().startswith("select"):
            selects += 1

    event.listen(sync_engine, "before_cursor_execute", _cnt)
    try:
        bad = await audit_existing_regexes(session)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _cnt)

    assert selects == 3
    sources = {b[0] for b in bad}
    assert {"api.path", "api.path(template)", "bank_operation.capture_rules", "example.matches"} <= sources


async def test_writeback_case_insensitive_name_hits_existing_row(session):
    """MySQL 默认排序规则大小写不敏感：`tOK` 必须命中既有 `Tok` 行，不得插新行撞唯一约束丢写。"""
    _, p = await _seed_project(session, "wb_case")
    pid = p.id
    await project_var_writeback.upsert_project_writes(
        session, pid, {"Tok": {"value": "v1", "scope": "global"}}
    )
    await project_var_writeback.upsert_project_writes(
        session, pid, {"tOK": {"value": "v2", "scope": "global"}}
    )
    rows = (
        await session.execute(
            select(BankVariable).where(
                BankVariable.project_id == pid, BankVariable.api_key == 0
            )
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].value == "v2"


async def test_exact_index_bypasses_dirty_session_and_rejects_reloaded_list(session):
    """#1 回归：dirty session 不读不写 exact_index，且 candidates 重建后不命中旧索引。"""
    _, p = await _seed_project(session, "ex_dirty")
    pid, pcode = p.id, p.code
    a1 = Api(project_id=pid, method="GET", path="/v1", match_type="exact", name="v1")
    session.add(a1)
    await session.commit()
    await session.refresh(a1)
    a1_id = a1.id
    session.add(ApiExample(api_id=a1_id, name="d1", is_default=True, response_body="1"))
    await session.commit()

    r1 = await mock_router.match_request(session, pcode, "GET", "/v1", {}, {})
    assert r1 is not None and r1.api.id == a1_id

    from app.db import SessionLocal

    # dirty session（非 AUTOCOMMIT 事务）添加未提交 exact 路由，必须立即命中且不污染全局索引
    async with SessionLocal() as dirty_sess:
        a2 = Api(project_id=pid, method="GET", path="/v2", match_type="exact", name="v2")
        dirty_sess.add(a2)
        await dirty_sess.flush()
        a2_id = a2.id
        r2 = await mock_router.match_request(dirty_sess, pcode, "GET", "/v2", {}, {})
        assert r2 is not None and r2.api.id == a2_id
        await dirty_sess.rollback()

    r2_after_rb = await mock_router.match_request(session, pcode, "GET", "/v2", {}, {})
    assert r2_after_rb is None

    # 新列表对象传入同一 key，若与已缓存对象不是同一引用，必须重算而非错用旧映射
    fake_list = [Api(id=999, project_id=pid, method="GET", path="/fresh", match_type="exact", name="f")]
    fresh_idx = mock_cache.get_exact_index(session, pid, "GET", fake_list, 200)
    assert list(fresh_idx.keys()) == ["/fresh"]


async def test_resolve_steps_str_op_id_still_checks_ds_and_unhashable_op_id_no_typeerror(session):
    """#2 回归：字符串数字 op_id 兜底后仍必须加载 DataSource 过权限门；list op_id 不抛 TypeError。"""
    from app.errors import AppError

    _, p1 = await _seed_project(session, "step_str1")
    _, p2 = await _seed_project(session, "step_str2")
    ds_other = DataSource(
        project_id=p2.id,
        name="ds_other",
        db_type="mysql",
        host="127.0.0.1",
        port=3306,
        database_name="d",
        username="u",
        password_enc="enc",
    )
    session.add(ds_other)
    await session.commit()
    await session.refresh(ds_other)

    # 同项目 op_id="1" 兜底且缺少数据源或带有效数据源都能查出 ds，而列表 op_id 不抛 TypeError
    ds1 = DataSource(
        project_id=p1.id,
        name="ds1",
        db_type="mysql",
        host="127.0.0.1",
        port=3306,
        database_name="d",
        username="u",
        password_enc="enc",
    )
    session.add(ds1)
    await session.commit()
    await session.refresh(ds1)
    op = BankOperation(
        project_id=p1.id, name="op_s", op_type="db_query", datasource_id=ds1.id, sql_text="SELECT 1"
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)

    from unittest.mock import AsyncMock

    from app.routers import mock as mock_router_mod

    seen_ds: list = []

    async def _fake_exec(ops, cfgs, binds, **kwargs):
        seen_ds.extend(ds for _op, ds in ops)
        return {}, {}, None

    orig_exec = mock_router_mod.execute_steps_detailed
    mock_router_mod.execute_steps_detailed = _fake_exec
    try:
        await _resolve_and_run_steps(session, p1.id, [{"op_id": str(op.id)}])
    finally:
        mock_router_mod.execute_steps_detailed = orig_exec
    assert len(seen_ds) == 1 and seen_ds[0] is not None and seen_ds[0].id == ds1.id

    with pytest.raises(AppError):
        await _resolve_and_run_steps(session, p1.id, [{"op_id": [1, 2]}])


async def test_http_pool_inflight_survives_lru_eviction():
    """#3 回归：被 LRU 淘汰的客户端若有在途请求不被提前关闭，退出上下文后立即关闭。"""
    async with http_pool.acquire_shared_async_client(sni_hostname="inflight0.example") as c0:
        assert not c0.is_closed
        for idx in range(1, 70):
            async with http_pool.acquire_shared_async_client(sni_hostname=f"ev{idx}.example"):
                pass
        assert not c0.is_closed
    assert c0.is_closed


async def test_mock_cache_bulk_plus_orm_bank_variable_invalidates_both_projects(session):
    """#4 回归：同事务混用 bulk BankVariable UPDATE 与单项目 ORM 写，commit 后两者都失效。"""
    from sqlalchemy import update

    _, p1 = await _seed_project(session, "bv_mix1")
    _, p2 = await _seed_project(session, "bv_mix2")
    session.add_all([
        BankVariable(project_id=p1.id, name="v1", value="old1", scope="global", api_id=None),
        BankVariable(project_id=p2.id, name="v2", value="old2", scope="global", api_id=None),
    ])
    await session.commit()

    await mock_cache.get_bank_vars(session, p1.id, None)
    await mock_cache.get_bank_vars(session, p2.id, None)

    await session.execute(
        update(BankVariable)
        .where(BankVariable.project_id == p2.id, BankVariable.name == "v2")
        .values(value="new2")
    )
    row1 = (
        await session.execute(
            select(BankVariable).where(BankVariable.project_id == p1.id, BankVariable.name == "v1")
        )
    ).scalar_one()
    row1.value = "new1"
    await session.commit()

    g1, _ = await mock_cache.get_bank_vars(session, p1.id, None)
    g2, _ = await mock_cache.get_bank_vars(session, p2.id, None)
    assert g1["v1"] == "new1"
    assert g2["v2"] == "new2"


async def test_log_stats_project_scoped_clear_does_not_evict_other_project(session):
    """#6 回归：clear_cache(pid2) 仅淘汰 pid2，不误伤 pid1 已缓存统计。"""
    _, p1 = await _seed_project(session, "ls_p1")
    _, p2 = await _seed_project(session, "ls_p2")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(
        RequestLog(
            project_id=p1.id,
            request_method="GET",
            request_path="/a",
            response_status=200,
            latency_ms=1,
            total_ms=1,
            created_at=now - timedelta(minutes=10),
        )
    )
    await session.commit()
    since, until = now - timedelta(hours=1), now + timedelta(hours=1)
    r1 = await log_stats.compute_stats(session, p1.id, since=since, until=until)
    assert r1.summary.total == 1

    log_stats.clear_cache(p2.id)
    assert any(k[0] == p1.id for k in log_stats._stats_cache)


async def test_log_retention_cleanup_error_and_partial_batch_invalidation(session, monkeypatch):
    """R2 #7 回归：前置 SELECT 异常不掩盖原错（无 UnboundLocalError）；分批中途异常仍清已删项目缓存。"""
    import asyncio as _asyncio

    _, p = await _seed_project(session, "ret_err")
    p.log_retention_days = 1
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for i in range(2):
        session.add(
            RequestLog(
                project_id=p.id,
                request_method="GET",
                request_path=f"/old/{i}",
                response_status=200,
                latency_ms=1,
                total_ms=1,
                created_at=now - timedelta(days=5),
            )
        )
    await session.commit()

    since, until = now - timedelta(days=6), now + timedelta(hours=1)
    r_before = await log_stats.compute_stats(session, p.id, since=since, until=until)
    assert r_before.summary.total == 2

    # 1) 分批删第 1 条并提交后在 asyncio.sleep(0) 中断，log_stats 缓存必须已在 finally 清理
    orig_sleep = _asyncio.sleep

    async def _boom_sleep(delay):
        if delay == 0:
            raise RuntimeError("mid-batch abort")
        return await orig_sleep(delay)

    monkeypatch.setattr(_asyncio, "sleep", _boom_sleep)
    try:
        with pytest.raises(RuntimeError, match="mid-batch abort"):
            await log_retention.cleanup_once(project_id=p.id, batch_size=1, now=now)
    finally:
        monkeypatch.setattr(_asyncio, "sleep", orig_sleep)

    r_mid = await log_stats.compute_stats(session, p.id, since=since, until=until)
    assert r_mid.summary.total == 1

    # 2) 前置 SELECT 抛错不得被 finally 中 UnboundLocalError 掩盖
    class _BrokenConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, stmt, params=None):
            s = str(stmt)
            if "GET_LOCK" in s:
                return type("_R", (), {"scalar": staticmethod(lambda: 1)})()
            if "RELEASE_LOCK" in s:
                return type("_R", (), {})()
            raise RuntimeError("select boom")

        async def commit(self):
            pass

    monkeypatch.setattr(
        log_retention,
        "engine",
        type("_FakeEngine", (), {"connect": staticmethod(lambda: _BrokenConn())})(),
    )
    with pytest.raises(RuntimeError, match="select boom"):
        await log_retention.cleanup_once(project_id=p.id, now=now)


async def test_log_writer_flush_batch_offload_threshold(monkeypatch):
    """小报文批次（<=8192B）主线程直脱，超阈值批次（>8192B）卸载到 asyncio.to_thread。"""
    import asyncio as _asyncio

    to_thread_calls = 0
    orig_to_thread = _asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        nonlocal to_thread_calls
        to_thread_calls += 1
        return await orig_to_thread(fn, *args, **kwargs)

    class _FakeSession:
        def __init__(self) -> None:
            self.added = []
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def add_all(self, objs):
            self.added.extend(objs)

        async def commit(self):
            self.committed = True

        async def rollback(self):
            pass

    monkeypatch.setattr(_asyncio, "to_thread", _spy_to_thread)
    monkeypatch.setattr(log_writer, "SessionLocal", lambda: _FakeSession())

    def _raw(body: str):
        return (
            "__raw__",
            {
                "project_id": None,
                "api_id": None,
                "api_name": None,
                "example_id": None,
                "example_name": None,
                "request_method": "GET",
                "request_path": "/t",
                "request_headers": {},
                "request_query": {},
                "request_body": "",
                "response_status": 200,
                "response_headers": {},
                "response_body": body,
                "latency_ms": 1,
                "client_ip": "127.0.0.1",
                "matched_rule": None,
                "delay_ms": 0,
                "steps_detail": None,
                "upstream_refs": None,
                "match_diagnostics": None,
                "ai_step_id": None,
                "ai_actor": None,
            },
        )

    log_writer._bind_loop()
    while not log_writer._queue.empty():
        log_writer._queue.get_nowait()

    # 1) 小批量（total == 8192 B）-> 不走 to_thread
    log_writer._enqueue_item(_raw("a" * log_writer._OFFLOAD_REDACT_BYTES))
    await log_writer._flush_batch()
    assert to_thread_calls == 0

    # 2) 大批量（total == 8193 B）-> 走 to_thread
    log_writer._enqueue_item(_raw("b" * (log_writer._OFFLOAD_REDACT_BYTES + 1)))
    await log_writer._flush_batch()
    assert to_thread_calls == 1


