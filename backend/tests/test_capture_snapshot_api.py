"""捕获快照的**接口级**回归：预览喂快照 / 新鲜度标注 / 试一试写快照。

这一份专门盯「用户看得见的那一面」：
- 预览不再报「变量未定义」，而是真渲染出变量
- 标注两种形态都对，且 stale 判定会随 SQL 改动翻面
- 「试一试」把快照写进去（不必先有真实 mock 调用）
- 不传 project_id 时行为与 0042 之前**逐字一致**（不回归既有用户）

跑法（必须用 MySQL 独占库）：
    MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_snap \\
        .venv/bin/pytest tests/test_capture_snapshot_api.py -q
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.bank_operation import BankOperation
from app.models.bank_operation_capture import BankOperationCaptureCache
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.capture_cache import record_capture, reset_memo


@pytest.fixture(autouse=True)
def _clean_memo():
    reset_memo()
    yield
    reset_memo()


async def _seed(session):
    """admin 用户 + 项目 + 自建数据源，返回 (headers, project_id, ds_id)。

    数据源是必需的：db_query 操作没绑源时 run_operation 会 400
    「db_query 操作必须选择数据源」（真实守卫，不该为了测试去绕）。
    execute_operation 被 monkeypatch 掉，所以这个源**不会真被连**。
    """
    from app.models.data_source import DataSource

    u = User(username="snap_api", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    p = Project(code="snap_api_p", name="snap_api_p", owner_id=u.id)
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


async def _seed_op(session, pid: int, sql: str, rules: list,
                   ds_id: int | None = None) -> int:
    op = BankOperation(
        project_id=pid, name="查用户", op_type="db_query", sql_text=sql,
        capture_rules=rules, timeout_ms=5000, max_rows=100, is_write=False,
        datasource_id=ds_id,
    )
    session.add(op)
    await session.commit()
    return op.id


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# 预览喂快照
# ---------------------------------------------------------------------------

async def test_preview_renders_bank_var_from_snapshot(session):
    """核心价值：快照存在时，预览真渲染出变量（不再报「变量未定义」）。"""
    headers, pid, _ds = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT id, name FROM users LIMIT 1",
                           [{"var": "uid", "path": "$.id"},
                            {"var": "user_name", "path": "$.name"}])
    assert await record_capture(
        session, pid, op_id,
        type("Op", (), {
            "id": op_id, "project_id": pid, "op_type": "db_query",
            "sql_text": "SELECT id, name FROM users LIMIT 1", "http_url": None,
            "capture_rules": [{"var": "uid", "path": "$.id"},
                              {"var": "user_name", "path": "$.name"}],
        })(),
        {"uid": 10086, "user_name": "张三"}, force=True,
    ) == "wrote"
    await session.commit()

    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview", headers=headers,
            json={
                "template": '{"id": "${vars.global.uid}", "n": "${vars.global.user_name}"}',
                "mode": "auto", "project_id": pid,
            },
        )
    body = r.json()
    assert body["ok"] is True, body
    # uid 是 number → 样例值还原成**原生 int**（模板里 ${x+1} 该报错就报错，
    # 不该因为样例是字符串而静默给出另一个答案）
    assert body["output"] == '{"id": 10086, "n": "张三"}'
    assert body["snapshot"]["used"] is True
    assert body["snapshot"]["stale"] is False
    assert body["snapshot"]["ops"][0]["operation_id"] == op_id
    assert body["snapshot"]["ops"][0]["captured_at"] > 0
    assert set(body["snapshot"]["ops"][0]["vars"]) == {"uid", "user_name"}


async def test_preview_without_project_id_behaves_exactly_as_before(session):
    """不传 project_id（老前端形态）→ snapshot 为 null，行为与 0042 前一致。"""
    headers, pid, _ds = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT id FROM users",
                           [{"var": "uid", "path": "$.id"}])
    await record_capture(session, pid, op_id,
                         type("Op", (), {
                             "id": op_id, "project_id": pid, "op_type": "db_query",
                             "sql_text": "SELECT id FROM users", "http_url": None,
                             "capture_rules": [{"var": "uid", "path": "$.id"}],
                         })(), {"uid": 1}, force=True)
    await session.commit()

    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview", headers=headers,
            json={"template": '{"id": "${vars.global.uid}"}', "mode": "auto"},
        )
    body = r.json()
    assert body["ok"] is False
    assert "变量未定义" in body["error"]["message"]
    # 语义断言而非精确相等：这里要验的是"没有任何快照被用上"，
    # 不是响应 JSON 的字段集合（PreviewSnapshot 加字段不该把这个测试打碎）。
    snap = body.get("snapshot")
    assert snap is None or (
        snap.get("used") is False and snap.get("ops") == [] and snap.get("fallback") == []
    )


async def test_preview_without_snapshot_keeps_the_existing_hint(session):
    """没有快照 → 保持现状：报「变量未定义」并引导去点试一试。"""
    headers, pid, _ds = await _seed(session)
    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview", headers=headers,
            json={"template": "${vars.global.uid}", "mode": "text",
                  "project_id": pid},
        )
    body = r.json()
    assert body["ok"] is False
    assert "变量未定义" in body["error"]["message"]
    assert "试一试" in body["error"]["message"], body["error"]["message"]
    assert body["snapshot"]["used"] is False


async def test_preview_snapshot_missing_var_still_names_the_variable(session):
    """快照有 A/B，模板要 C → 明确说 C 不在里面（不是笼统报错）。"""
    headers, pid, _ds = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT id FROM users",
                           [{"var": "uid", "path": "$.id"}])
    await record_capture(session, pid, op_id,
                         type("Op", (), {
                             "id": op_id, "project_id": pid, "op_type": "db_query",
                             "sql_text": "SELECT id FROM users", "http_url": None,
                             "capture_rules": [{"var": "uid", "path": "$.id"}],
                         })(), {"uid": 1}, force=True)
    await session.commit()

    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview", headers=headers,
            json={"template": "${vars.global.nope}", "mode": "text",
                  "project_id": pid},
        )
    body = r.json()
    assert body["ok"] is False
    assert "nope" in body["error"]["message"], body["error"]["message"]


async def test_preview_ignores_snapshots_for_unreferenced_vars(session):
    """模板没引用 → 不读快照、不标注（标注必须只讲真正用到的）。"""
    headers, pid, _ds = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT id FROM users",
                           [{"var": "uid", "path": "$.id"}])
    await record_capture(session, pid, op_id,
                         type("Op", (), {
                             "id": op_id, "project_id": pid, "op_type": "db_query",
                             "sql_text": "SELECT id FROM users", "http_url": None,
                             "capture_rules": [{"var": "uid", "path": "$.id"}],
                         })(), {"uid": 1}, force=True)
    await session.commit()

    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview", headers=headers,
            json={"template": "${request.query.x}", "mode": "text",
                  "request": {"query": {"x": "v"}}, "project_id": pid},
        )
    body = r.json()
    assert body["ok"] is True
    assert body["snapshot"]["used"] is False
    assert body["snapshot"]["ops"] == []


# ---------------------------------------------------------------------------
# 新鲜度标注：配置改了
# ---------------------------------------------------------------------------

async def test_snapshot_marked_stale_after_sql_changed(session):
    """改完 SQL 没重跑 → snapshot.stale=true（前端据此显示「⚠ 配置已改」）。"""
    headers, pid, _ds = await _seed(session)
    sql = "SELECT id, name FROM users LIMIT 1"
    rules = [{"var": "uid", "path": "$.id"}]
    op_id = await _seed_op(session, pid, sql, rules)
    op_like = type("Op", (), {
        "id": op_id, "project_id": pid, "op_type": "db_query", "sql_text": sql,
        "http_url": None, "capture_rules": rules,
    })()
    await record_capture(session, pid, op_id, op_like, {"uid": 1}, force=True)
    await session.commit()

    payload = {"template": "${vars.global.uid}", "mode": "text", "project_id": pid}
    async with _client() as c:
        fresh = (await c.post("/api/v1/template/preview", headers=headers,
                              json=payload)).json()
    assert fresh["snapshot"]["stale"] is False

    # 改 SQL（模拟用户在弹窗里改了但还没跑）
    row = await session.get(BankOperation, op_id)
    row.sql_text = "SELECT id, name FROM users WHERE id = :request.query.uid"
    await session.commit()

    async with _client() as c:
        stale = (await c.post("/api/v1/template/preview", headers=headers,
                              json=payload)).json()
    assert stale["snapshot"]["stale"] is True
    assert stale["snapshot"]["ops"][0]["stale"] is True
    # **关键**：即使标了 stale，预览仍要能渲染出变量（否则改个 SQL 就白改了）
    assert stale["ok"] is True, stale
    assert stale["output"] == "1"


async def test_preview_failure_still_returns_snapshot_annotation(session):
    """渲染失败时标注也必须回传（用户同样要知道那个值有多旧）。"""
    headers, pid, _ds = await _seed(session)
    sql = "SELECT id FROM users"
    rules = [{"var": "uid", "path": "$.id"}]
    op_id = await _seed_op(session, pid, sql, rules)
    op_like = type("Op", (), {
        "id": op_id, "project_id": pid, "op_type": "db_query", "sql_text": sql,
        "http_url": None, "capture_rules": rules,
    })()
    await record_capture(session, pid, op_id, op_like, {"uid": 1}, force=True)
    await session.commit()
    row = await session.get(BankOperation, op_id)
    row.sql_text = "SELECT id FROM users WHERE x = 1"
    await session.commit()

    async with _client() as c:
        # bad() 是未定义函数 → 渲染失败
        body = (await c.post("/api/v1/template/preview", headers=headers, json={
            "template": "${no_such_fn()}", "mode": "text", "project_id": pid,
        })).json()
    assert body["ok"] is False
    assert body["snapshot"] is not None


# ---------------------------------------------------------------------------
# 「试一试」写快照
# ---------------------------------------------------------------------------

async def test_run_operation_writes_snapshot(session, monkeypatch):
    """数据银行列表的「试运行」（run_operation）→ 总是写快照。"""
    from app.routers import bank as bank_router

    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT 1 AS id",
                           [{"var": "one", "path": "$.id"}], ds_id)

    async def _fake_execute(op, ds, binds=None, **kw):
        return {"id": 1}

    monkeypatch.setattr(bank_router, "execute_operation", _fake_execute, raising=False)
    monkeypatch.setattr(
        "app.services.step_runner.execute_operation", _fake_execute, raising=False)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={"request_ctx": {"query": {}}},
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture"] == {"one": 1}

    snap = await session.get(BankOperationCaptureCache, (pid, op_id))
    assert snap is not None, "试一试必须写快照（且已提交，不只是挂在事务里）"
    assert snap.captures == [{"var": "one", "type": "number", "sample": "1"}]


async def test_run_operation_masks_sensitive_var_in_snapshot(session, monkeypatch):
    """试一试捕获到 token → 快照里是掩码，真值不落库。"""
    from app.routers import bank as bank_router

    headers, pid, ds_id = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT 1",
                           [{"var": "access_token", "path": "$.t"}], ds_id)

    async def _fake_execute(op, ds, binds=None, **kw):
        return {"t": "REAL-SECRET-JWT"}

    monkeypatch.setattr(bank_router, "execute_operation", _fake_execute, raising=False)
    monkeypatch.setattr(
        "app.services.step_runner.execute_operation", _fake_execute, raising=False)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
            headers=headers, json={"request_ctx": {"query": {}}},
        )
    # 响应里照常给真值（用户自己跑的，看得见），库里必须是掩码
    assert r.json()["capture"] == {"access_token": "REAL-SECRET-JWT"}
    snap = await session.get(BankOperationCaptureCache, (pid, op_id))
    assert "REAL-SECRET-JWT" not in str(snap.captures)
    assert snap.captures[0]["sample"] == "***"


async def test_run_snapshot_refreshes_after_config_change(session, monkeypatch):
    """改完 SQL 再点试一试 → 快照的 config_fp 跟上，不再是 stale。"""
    from app.routers import bank as bank_router

    headers, pid, ds_id = await _seed(session)
    sql = "SELECT 1 AS id"
    rules = [{"var": "one", "path": "$.id"}]
    op_id = await _seed_op(session, pid, sql, rules, ds_id)
    op_like = type("Op", (), {
        "id": op_id, "project_id": pid, "op_type": "db_query", "sql_text": sql,
        "http_url": None, "capture_rules": rules,
    })()
    await record_capture(session, pid, op_id, op_like, {"one": 1}, force=True)
    await session.commit()
    row = await session.get(BankOperation, op_id)
    row.sql_text = "SELECT 2 AS id"
    await session.commit()

    async def _fake_execute(op, ds, binds=None, **kw):
        return {"id": 2}

    monkeypatch.setattr(bank_router, "execute_operation", _fake_execute, raising=False)
    monkeypatch.setattr(
        "app.services.step_runner.execute_operation", _fake_execute, raising=False)

    async with _client() as c:
        await c.post(f"/api/v1/projects/{pid}/bank-operations/{op_id}/run",
                     headers=headers, json={"request_ctx": {"query": {}}})
    snap = await session.get(BankOperationCaptureCache, (pid, op_id))
    from app.services.capture_cache import fingerprint_of
    fresh = await session.get(BankOperation, op_id)
    assert snap.config_fp == fingerprint_of(fresh)
    assert snap.captures[0]["sample"] == "2"

    async with _client() as c:
        body = (await c.post("/api/v1/template/preview", headers=headers, json={
            "template": "${vars.global.one}", "mode": "text",
            "project_id": pid,
        })).json()
    assert body["snapshot"]["stale"] is False
    assert body["output"] == "2"


# ---------------------------------------------------------------------------
# 快照读失败降级
# ---------------------------------------------------------------------------

async def test_snapshot_read_failure_degrades_to_no_snapshot(session, monkeypatch):
    """快照表读炸了 → 预览仍可用（只是没有快照），不整体 500。"""
    from app.routers import template_tools

    headers, pid, _ds = await _seed(session)

    async def _boom(_session, _pid):
        raise RuntimeError("表不存在")

    monkeypatch.setattr(template_tools, "load_snapshots", _boom)
    async with _client() as c:
        r = await c.post("/api/v1/template/preview", headers=headers, json={
            "template": "${request.query.x}", "mode": "text",
            "request": {"query": {"x": "v"}}, "project_id": pid,
        })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["output"] == "v"
    assert body["snapshot"]["used"] is False


async def test_preview_only_reads_own_project_snapshots(session):
    """跨项目隔离：别的项目的快照不能被喂进来（信息泄露闸）。

    project_id 来自**请求体**，客户端可以随便填。快照里非敏感变量的
    sample 是真实片段（只有「像凭据的」变量名才掩码），所以不设成员闸就等于
    任何登录用户换一个数字就能读到别的项目捕获到的样例。
    """
    headers, pid, _ds = await _seed(session)
    op_id = await _seed_op(session, pid, "SELECT id FROM users",
                           [{"var": "uid", "path": "$.id"}])
    await record_capture(session, pid, op_id,
                         type("Op", (), {
                             "id": op_id, "project_id": pid, "op_type": "db_query",
                             "sql_text": "SELECT id FROM users", "http_url": None,
                             "capture_rules": [{"var": "uid", "path": "$.id"}],
                         })(), {"uid": 1}, force=True)
    await session.commit()
    assert (await session.execute(select(BankOperationCaptureCache))).scalars().all()

    async with _client() as c:
        body = (await c.post("/api/v1/template/preview", headers=headers, json={
            "template": "${vars.global.uid}", "mode": "text",
            "project_id": pid + 999,
        })).json()
    assert body["ok"] is False, "别的项目的快照不得被喂进来"
    assert "变量未定义" in body["error"]["message"]


async def _seed_intruder(session, username: str) -> dict[str, str]:
    """造一个与被测项目**毫无关系**的用户，返回它的 Authorization 头。"""
    from app.models.user import User

    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    return {"Authorization": f"Bearer {create_access_token(u.username)}"}


async def test_preview_denies_non_member_project_snapshot(session):
    """**非成员**读不到别人的项目快照（跨项目信息泄露闸）。

    这一条是 2026-10-02 审计自查补的：``project_id`` 走请求体，此前只校验了
    「已登录」，等于任何登录用户填个数字就能读到别的项目捕获到的样例。
    """
    headers_admin, pid_admin, _ds = await _seed(session)
    op_id = await _seed_op(session, pid_admin, "SELECT id FROM users",
                           [{"var": "uid", "path": "$.id"}])
    await record_capture(session, pid_admin, op_id,
                         type("Op", (), {
                             "id": op_id, "project_id": pid_admin,
                             "op_type": "db_query",
                             "sql_text": "SELECT id FROM users", "http_url": None,
                             "capture_rules": [{"var": "uid", "path": "$.id"}],
                         })(), {"uid": 999}, force=True)
    await session.commit()

    # owner 自己看得到（admin 也是 owner，且 is_admin 也放行）
    async with _client() as c:
        ok = (await c.post("/api/v1/template/preview", headers=headers_admin, json={
            "template": "${vars.global.uid}", "mode": "text",
            "project_id": pid_admin,
        })).json()
    assert ok["ok"] is True, ok
    assert ok["output"] == "999"

    # 另一个（与该项目毫无关系的）用户看**看不到**
    headers_intruder = await _seed_intruder(session, "intruder1")
    async with _client() as c:
        denied = (await c.post("/api/v1/template/preview",
                               headers=headers_intruder, json={
            "template": "${vars.global.uid}", "mode": "text",
            "project_id": pid_admin,
        })).json()
    assert denied["ok"] is False, "非成员不得读到别人的项目快照"
    assert "变量未定义" in denied["error"]["message"]
    assert denied["snapshot"]["used"] is False
    assert denied["snapshot"]["ops"] == []


async def test_preview_denied_case_still_renders_normal_template(session):
    """被闸拦下时**普通模板照常预览**（闸只掐快照，不掐预览本身）。"""
    headers_admin, pid_admin, _ds = await _seed(session)
    op_id = await _seed_op(session, pid_admin, "SELECT id FROM users",
                           [{"var": "uid", "path": "$.id"}])
    await record_capture(session, pid_admin, op_id,
                         type("Op", (), {
                             "id": op_id, "project_id": pid_admin,
                             "op_type": "db_query",
                             "sql_text": "SELECT id FROM users", "http_url": None,
                             "capture_rules": [{"var": "uid", "path": "$.id"}],
                         })(), {"uid": 1}, force=True)
    await session.commit()

    headers_intruder = await _seed_intruder(session, "intruder2")
    async with _client() as c:
        body = (await c.post("/api/v1/template/preview",
                             headers=headers_intruder, json={
            "template": "hi ${request.query.x}", "mode": "text",
            "request": {"query": {"x": "v"}},
            "project_id": pid_admin,
        })).json()
    assert body["ok"] is True, "没权限只是拿不到快照，不该让预览整体失败"
    assert body["output"] == "hi v"
    assert body["snapshot"]["used"] is False