"""Wave 8A 回归测试：SQL 闸门、代理头覆盖、DNS 线程卸载、出站兜底、模板沙箱、正则与响应头合并。"""
from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

import httpx
import pytest
from markupsafe import Markup

from app.errors import AppError
from app.models.api import Api
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services import fallback_proxy as fp
from app.services import outbound_guard as og
from app.services import step_runner as sr
from app.services.mock_router import _check_condition, _regex_trial_safe_uncached
from app.services.secret_box import encrypt_secret
from app.template.engine import render_text


def test_sql_gate_blocks_postgres_dollar_quotes_and_unterminated():
    """P0-1: PostgreSQL $$ / $tag$ 美元引号不得吞掉伪造单引号后面的攻击语句。"""
    with pytest.raises(AppError):
        sr.validate_readonly_sql(
            "SELECT $$'$$ || pg_read_file($$/etc/passwd$$) || $$'$$",
            "postgres",
        )
    with pytest.raises(AppError):
        sr.validate_readonly_sql(
            "WITH a AS (SELECT $tag$'$tag$), b AS (DELETE FROM users) SELECT $tag$'$tag$",
            "postgres",
        )
    with pytest.raises(AppError):
        sr.validate_write_sql(
            "UPDATE t SET x = $$'$$; DROP TABLE users; --'",
            "postgres",
        )
    with pytest.raises(AppError):
        sr.validate_readonly_sql("SELECT $$unterminated", "postgres")
    # 合法 pg 美元引号字符串字面量应正常放行
    assert sr.validate_readonly_sql("SELECT $$hello world$$ AS msg", "postgres")


def test_sql_gate_sqlite_and_pg_line_comment_without_space():
    """P0-2: sqlite/postgres 的 `--'` 立即开启行注释，不得和下一行引号失步。"""
    with pytest.raises(AppError):
        sr.validate_readonly_sql(
            "SELECT 1 --'\n, (SELECT sql FROM sqlite_master LIMIT 1) --'",
            "sqlite",
        )
    with pytest.raises(AppError):
        sr.validate_readonly_sql(
            "WITH a AS (SELECT 1) --'\n, b AS (DELETE FROM users) SELECT 1 --'",
            "postgres",
        )
    with pytest.raises(AppError):
        sr.validate_write_sql(
            "UPDATE t SET x = 1 --'\n; DROP TABLE users --'",
            "postgres",
        )


@pytest.mark.asyncio
async def test_pg_write_prefers_extended_protocol_prepare(monkeypatch):
    """P0-1 写路径：真实 asyncpg.Connection 具备 prepare() 时走扩展协议而非简单协议 execute()。"""
    calls: list[str] = []

    class _FakeStmt:
        async def fetch(self, *args, timeout=None):
            calls.append(f"stmt.fetch:{list(args)}:{timeout}")
            return []

        def get_statusmsg(self):
            return "UPDATE 2"

    class _FakeConn:
        async def prepare(self, query, *, name=None, timeout=None):
            calls.append(f"conn.prepare:{query}")
            return _FakeStmt()

        async def execute(self, *args, **kwargs):
            raise AssertionError("不得回退到 Simple Query execute()")

        async def close(self):
            calls.append("conn.close")

    class _FakePg:
        @staticmethod
        async def connect(**kwargs):
            return _FakeConn()

    monkeypatch.setitem(sys.modules, "asyncpg", _FakePg)
    ds = DataSource(
        project_id=1, name="pg", db_type="postgres", host="8.8.8.8",
        port=5432, database_name="d", username="u",
        password_enc=encrypt_secret("p"),
    )
    out = await sr.run_db_write(ds, "UPDATE items SET v = 1", 5000)
    assert out == {"rows": [], "row_count": 2}
    assert any(c.startswith("conn.prepare:") for c in calls)
    assert any(c.startswith("stmt.fetch:") for c in calls)


def test_fallback_proxy_headers_override_case_insensitively():
    """P1-3: 配置的请求头与 Host 覆写必须大小写无关移除入站同名键。"""
    fwd = fp._forward_headers(
        {"x-api-key": "attacker", "X-Other": "1", "host": "evil.example"},
        {"headers": {"X-Api-Key": "real-secret"}},
    )
    keys_lower = [k.lower() for k in fwd]
    assert keys_lower.count("x-api-key") == 1
    assert fwd["X-Api-Key"] == "real-secret"
    assert fwd["X-Other"] == "1"


@pytest.mark.asyncio
async def test_step_outbound_checks_offloaded_to_thread(monkeypatch):
    """P1-4: _assert_datasource_outbound 与 run_http_request 的同步 DNS/安全校验不得在事件循环线程运行。"""
    loop_tid = None
    import threading
    loop_tid = threading.get_ident()
    observed_tids: list[int] = []

    def fake_assert_host_allowed(host, port, **kw):
        observed_tids.append(threading.get_ident())
        return "93.184.216.34"

    monkeypatch.setattr(sr, "assert_host_allowed", fake_assert_host_allowed)
    ds = DataSource(
        project_id=1, name="pg", db_type="postgres", host="example.com",
        port=5432, database_name="d", username="u", password_enc="",
    )
    await sr._assert_datasource_outbound(ds, "postgres")
    assert observed_tids and observed_tids[0] != loop_tid

    safe_tids: list[int] = []

    def fake_safe_url(u: str) -> bool:
        safe_tids.append(threading.get_ident())
        return False

    monkeypatch.setattr(sr, "_safe_url", fake_safe_url)
    op = SimpleNamespace(http_url="https://example.com/a", timeout_ms=1000)
    with pytest.raises(AppError):
        await sr.run_http_request(op, 1000)
    assert safe_tids and safe_tids[0] != loop_tid


@pytest.mark.asyncio
async def test_outbound_policy_db_error_preserves_env_denylist(monkeypatch):
    """P1-5: DB 策略读失败时仍保留 SIMMOCK_OUTBOUND_DENYLIST（禁止 fail-open）。"""
    from app.config import get_settings

    monkeypatch.setenv("SIMMOCK_OUTBOUND_DENYLIST", "93.184.216.34")
    get_settings.cache_clear()
    try:
        def boom(_keys):
            raise RuntimeError("db down")

        monkeypatch.setattr(og, "_read_many_sync", boom)
        pol_sync = og.get_outbound_policy_sync()
        assert pol_sync.allow_private is False
        assert "93.184.216.34" in pol_sync.denylist

        from app import db as app_db

        class _BoomCtx:
            async def __aenter__(self):
                raise RuntimeError("db down")

            async def __aexit__(self, *a):
                return False

        monkeypatch.setattr(app_db, "SessionLocal", lambda: _BoomCtx())
        pol_async = await og.get_outbound_policy_async()
        assert pol_async.allow_private is False
        assert "93.184.216.34" in pol_async.denylist
    finally:
        get_settings.cache_clear()


def test_sandbox_bounds_expandtabs_kwarg_and_markup_subclass():
    """P2-6: expandtabs(tabsize=...) 关键字与 Markup 子类字符串宽度均受上界限制。"""
    out1 = render_text('${"\\t".expandtabs(tabsize=10**8)}', {})
    assert len(out1) == 10_000
    out2 = render_text('${(x|safe).ljust(10**8)}', {"x": "a"})
    assert len(out2) == 10_000
    out3 = render_text('${(x|escape).center(10**8)}', {"x": Markup("b")})
    assert len(out3) == 10_000


def test_regex_matches_case_insensitive_preserves_escape_classes():
    """P2-7: matches + caseInsensitive=True 不得把 \\D 折成 \\d。"""
    assert _check_condition("123", "matches", r"^\D+$", True) is False
    assert _check_condition("abc", "matches", r"^\D+$", True) is True
    assert _check_condition("HelloWorld", "matches", r"^helloworld$", True) is True
    assert _check_condition("end", "matches", r"end\Z", True) is True


def test_regex_trial_safe_closes_process_and_queue(monkeypatch):
    """P2-10: 正则试跑无论成功、超时还是启动失败，都要释放 Process 与 Queue。"""
    events: list[str] = []

    class _FakeQ:
        def get(self, timeout=None):
            return True

        def close(self):
            events.append("q.close")

        def cancel_join_thread(self):
            events.append("q.cancel")

    class _FakeProc:
        exitcode = 0

        def start(self):
            events.append("p.start")

        def join(self, timeout=None):
            events.append("p.join")

        def is_alive(self):
            return False

        def close(self):
            events.append("p.close")

    class _FakeCtx:
        def Queue(self):
            return _FakeQ()

        def Process(self, **kw):
            return _FakeProc()

    import multiprocessing
    monkeypatch.setattr(multiprocessing, "get_context", lambda _: _FakeCtx())
    assert _regex_trial_safe_uncached("^abc$") is True
    assert "p.close" in events and "q.close" in events and "q.cancel" in events


@pytest.mark.asyncio
async def test_execute_steps_optional_capture_error_skips_with_fallback(monkeypatch):
    """P2-8: 可选步骤在 split_captures 抛 AppError 时应跳过并写入 details/fallback。"""
    async def fake_exec_op(op, ds, binds, **kw):
        return {"rows": [], "row_count": 0}

    def boom_split(rules, result):
        raise AppError(sr.ErrorCode.BAD_REQUEST, "capture bad")

    monkeypatch.setattr(sr, "execute_operation", fake_exec_op)
    monkeypatch.setattr(sr, "split_captures", boom_split)

    op = SimpleNamespace(
        id=1, name="opt-step", op_type="db_query", capture_rules=[],
        http_url=None, sql_text="SELECT 1", datasource_id=None,
    )
    vars_ctx = {"interface": {}, "global": {}}
    bank, pw, details = await sr.execute_steps_detailed(
        [(op, None)],
        [{"op_id": 1, "required": False, "fallback": {"tok": "fb"}}],
        vars_ctx=vars_ctx,
    )
    assert bank["tok"] == "fb"
    assert vars_ctx["interface"]["tok"] == "fb"
    assert len(details) == 1 and details[0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_mock_response_merges_example_headers_over_global_ci(session):
    """P2-9: example.response_headers 覆盖 project.global_headers 时大小写无关且正确选择 JSON 渲染。"""
    from httpx import ASGITransport
    from app.main import app

    u = User(username="w8a-hdr-user", password_hash="x")
    session.add(u)
    await session.flush()
    p = Project(
        name="w8a-hdr-proj",
        code="w8a-hdr-proj",
        owner_id=u.id,
        global_headers={"content-type": "text/plain", "X-Global": "old"},
    )
    session.add(p)
    await session.flush()
    api = Api(project_id=p.id, method="GET", path="/items", name="items")
    session.add(api)
    await session.flush()
    ex = ApiExample(
        api_id=api.id,
        name="json-override",
        status_code=200,
        response_headers={"Content-Type": "application/json", "x-global": "new"},
        response_body=json.dumps({"ok": True}),
        is_default=True,
    )
    session.add(ex)
    await session.commit()

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/mock/w8a-hdr-proj/items")
    assert resp.status_code == 200
    ct_values = resp.headers.get_list("content-type")
    assert len(ct_values) == 1 and ct_values[0].startswith("application/json")
    xg_values = resp.headers.get_list("x-global")
    assert xg_values == ["new"]


def test_pg_identifier_containing_dollar_does_not_open_dollar_quote():
    """R1-F1: PG 未引号标识符 `a$$` / `§$$` 不得被误判为美元引号起点绕过闸门。"""
    for payload in (
        "WITH x AS (SELECT 1 AS a$$), y AS (DELETE FROM users) SELECT 1 FROM (SELECT 1 AS b$$) t",
        "SELECT 1 AS §$$, pg_read_file('/etc/passwd'), 2 AS §$$",
    ):
        with pytest.raises(AppError):
            sr.validate_readonly_sql(payload, "postgres")
    with pytest.raises(AppError):
        sr.validate_write_sql(
            "UPDATE t SET x = 1 WHERE a$$ = 1; DROP TABLE users; SELECT 1 AS b$$",
            "postgres",
        )
    # 合法 PG E'...' 字符串及数字紧接 $$ 仍正常
    assert sr._lex_sql("SELECT E'it\\'s' FROM t", "postgres").unterminated is None
    assert sr.validate_readonly_sql("SELECT 1, $$ok$$ AS msg FROM t", "postgres")


def test_derive_count_sql_passes_db_type_for_pg_dollar_quotes():
    """R1-F3: derive_count_sql 必须把 db_type 透传给 _scan_top_level。"""
    count_sql, _ = sr.derive_count_sql(
        "UPDATE t SET x = $$WHERE 1=0$$ WHERE id = 1", db_type="postgres",
    )
    assert count_sql == "SELECT COUNT(*) AS _cnt FROM t WHERE id = 1"


def test_sandbox_getitem_width_guard_and_strict_int_type_contract():
    """R1-F2 & F5: 下标 str['ljust']/str['expandtabs'] 必须受限，非 int 仍按基线抛错。"""
    from app.template.sandbox import TemplateRenderError

    out_ljust = render_text('${"a"["ljust"](100000)}', {})
    assert len(out_ljust) == 10_000
    out_tabs = render_text('${"\\t"["expandtabs"](tabsize=100000)}', {})
    assert len(out_tabs) == 10_000
    with pytest.raises(TemplateRenderError):
        render_text('${"\\t".expandtabs(tabsize="100000")}', {})
    with pytest.raises(TemplateRenderError):
        render_text('${"a"["ljust"]("100000")}', {})


@pytest.mark.asyncio
async def test_outbound_policy_db_error_preserves_last_known_db_denylist(session, monkeypatch):
    """R1-F4: DB 短暂抖动失败时仍保留最近一次成功读取到的 DB denylist。"""
    from app.services.system_settings import set_setting

    monkeypatch.setattr(og, "_LAST_KNOWN_DB_DENYLIST", og._LAST_KNOWN_DB_DENYLIST)
    await set_setting(session, "outbound_denylist", "93.184.216.34", None)
    await session.commit()
    pol_ok = og.get_outbound_policy_sync()
    assert "93.184.216.34" in pol_ok.denylist

    monkeypatch.setattr(og, "_read_many_sync", lambda _k: (_ for _ in ()).throw(RuntimeError("db down")))
    pol_err = og.get_outbound_policy_sync()
    assert pol_err.allow_private is False
    assert "93.184.216.34" in pol_err.denylist


def test_regex_trial_safe_closes_resources_on_timeout_and_start_failure(monkeypatch):
    """R1-F6.5: 超时强杀与 start 抛错两条路径同样必须释放 Process 与 Queue。"""
    import multiprocessing

    events: list[str] = []

    class _BaseQ:
        def close(self):
            events.append("q.close")

        def cancel_join_thread(self):
            events.append("q.cancel")

    class _TimeoutProc:
        exitcode = None
        alive = True

        def start(self):
            events.append("t.start")

        def join(self, timeout=None):
            events.append("t.join")

        def is_alive(self):
            return self.alive

        def terminate(self):
            events.append("t.terminate")

        def kill(self):
            events.append("t.kill")
            self.alive = False

        def close(self):
            events.append("t.close")

    class _StartFailProc:
        def start(self):
            raise OSError("spawn fail")

        def is_alive(self):
            return False

        def close(self):
            events.append("sf.close")

    class _CtxTimeout:
        def Queue(self):
            return _BaseQ()

        def Process(self, **kw):
            return _TimeoutProc()

    monkeypatch.setattr(multiprocessing, "get_context", lambda _: _CtxTimeout())
    assert _regex_trial_safe_uncached("^abc$") is None
    assert "t.kill" in events and "t.close" in events and "q.close" in events

    events.clear()

    class _CtxFail:
        def Queue(self):
            return _BaseQ()

        def Process(self, **kw):
            return _StartFailProc()

    monkeypatch.setattr(multiprocessing, "get_context", lambda _: _CtxFail())
    with pytest.raises(ValueError):
        _regex_trial_safe_uncached("^abc$")
    assert "sf.close" in events and "q.close" in events and "q.cancel" in events


def test_mysql_line_comment_del_and_proxy_resp_headers_ci():
    """R1-F6.1 & F6.4: MySQL -- 后跟 DEL(0x7F) 认注释；响应辅助头大小写无关覆盖。"""
    assert sr._is_line_comment_start("SELECT 1--\x7f'", 8, "mysql") is True
    hdrs = httpx.Headers([("x-mock-fallback", "spoofed"), ("x-mock-truncated", "0")])
    out = fp._response_headers(hdrs)
    fp._set_header_ci(out, "X-Mock-Fallback", "upstream")
    fp._set_header_ci(out, "X-Mock-Truncated", "1")
    assert [k.lower() for k in out].count("x-mock-fallback") == 1
    assert [k.lower() for k in out].count("x-mock-truncated") == 1
    assert out["X-Mock-Fallback"] == "upstream" and out["X-Mock-Truncated"] == "1"


def test_pg_nbsp_before_dollar_is_identifier_not_dollar_quote():
    """R2-F1: PG 下 NBSP(\\u00a0) 不是空白，\\u00a0$$ 必须与 _lex_sql 同按标识符消费。"""
    with pytest.raises(AppError):
        sr.validate_readonly_sql(
            "SELECT 1 AS \u00a0$$, pg_read_file('/etc/passwd'), 2 AS \u00a0$$",
            "postgres",
        )


@pytest.mark.asyncio
async def test_execute_steps_records_capture_skipped_without_outer_budget(monkeypatch):
    """R2-F2: 无外层 request_budget 时，finally 必须在退出 with request_budget 前结算 capture_skipped。"""
    from app.services.regex_isolated import account_capture_skipped

    async def fake_exec_op(op, ds, binds, **kw):
        return {"rows": [], "row_count": 0}

    def fake_split(rules, result):
        account_capture_skipped(3)
        return {}, {}, {}

    monkeypatch.setattr(sr, "execute_operation", fake_exec_op)
    monkeypatch.setattr(sr, "split_captures", fake_split)

    op = SimpleNamespace(
        id=1, name="cap-step", op_type="db_query", capture_rules=[],
        http_url=None, sql_text="SELECT 1", datasource_id=None,
    )
    _, _, details = await sr.execute_steps_detailed([(op, None)], [{"op_id": 1}])
    assert details[0]["capture_skipped"] == 3
