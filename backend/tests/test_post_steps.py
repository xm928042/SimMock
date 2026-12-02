"""任务3：Api 级 pre/post 步骤 + post_steps_failed + steps_detail 一行合记。

历史注记：test_post_failure_code 曾在无 post 链路时 FAIL（200 而非 500），现链路已实现，常绿。
"""

from __future__ import annotations

import json
import logging

import pytest
import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import SOURCE_AUTO, BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str = "postdemo"):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _seed_api(session, project, path="/v", method="GET", **kw):
    api = Api(project_id=project.id, method=method, path=path,
              match_type="exact", **kw)
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _seed_example(session, api, body='{"ok": true}', **kw):
    kw.setdefault("name", "默认")
    kw.setdefault("is_default", True)
    kw.setdefault("response_format", "json")
    ex = ApiExample(api_id=api.id, response_body=body, **kw)
    session.add(ex)
    await session.commit()
    return ex


async def _seed_sqlite_op(session, project, name="写回", sql="SELECT 'v1' AS tk",
                          rules=None):
    """免外部服务的 sqlite 内存操作（SELECT 常量，无需建表）。"""
    ds = DataSource(project_id=project.id, name=f"ds-{name}", db_type="sqlite",
                    host="localhost", port=None, database_name=":memory:",
                    username="", password_enc=encrypt_secret("pwd"))
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(project_id=project.id, name=name, op_type="db_query",
                       datasource_id=ds.id, sql_text=sql,
                       capture_rules=rules if rules is not None else [])
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return ds, op


async def _last_log(session) -> RequestLog:
    rows = (await session.execute(
        select(RequestLog).order_by(RequestLog.id.desc()))).scalars().all()
    assert rows, "应有一条调用日志"
    return rows[0]


# ---------------------------------------------------------------------------
# 步骤 1（简报逐字）：后置失败 → post_steps_failed 500 + 脱敏 + 日志合记
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_failure_code(session):
    """后置失败返回 post_steps_failed 500 + 脱敏 body + 日志一行合记。"""
    _, p = await _seed(session, "postfail")
    api = await _seed_api(session, p, post_steps=[{"op_id": 99999}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "post_steps_failed"
    # 脱敏：通用文案，不泄露 op_id 与内部 detail
    body = r.json()
    assert "后置步骤执行失败" in body["message"]
    assert "99999" not in body["message"]
    assert "detail" not in body
    assert body["code"] == "not_found"
    # 日志一行合记：含 detail + steps_detail.post
    log = await _last_log(session)
    assert log.matched_rule == "post_steps_failed"
    assert "detail" in (log.response_body or "")
    assert (log.steps_detail or {}).get("post"), "steps_detail 应合记 post 明细"
    step = log.steps_detail["post"][0]
    assert step["status"] == "failed"
    assert step["op_name"]
    assert "password" not in json.dumps(log.steps_detail)


@pytest.mark.asyncio
async def test_post_success_project_write_and_body_invariant(session):
    """post 成功：scope=global 写回落库（source=自动写入），响应体不受影响（禁改 body）。"""
    _, p = await _seed(session, "postok")
    _, op = await _seed_sqlite_op(
        session, p, name="回写员",
        rules=[{"var": "tk", "path": "$.rows[0].tk", "scope": "global"}])
    api = await _seed_api(session, p, post_steps=[{"op_id": op.id}])
    await _seed_example(session, api, body='{"ok": true}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    # 禁改 body：post 再怎么写回，响应仍是渲染结果原样
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}
    # 写回落库：同项目同名 insert，source=自动写入
    row = (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id,
                                   BankVariable.name == "tk"))).scalar_one_or_none()
    assert row is not None and row.value == "v1" and row.source == SOURCE_AUTO
    # 合记：post 单步 ok + 捕获变量名 + 掩码值（无明文口令）
    log = await _last_log(session)
    post = (log.steps_detail or {}).get("post") or []
    assert len(post) == 1 and post[0]["status"] == "ok"
    assert post[0]["captured_vars"] == ["tk"]
    assert "v1" not in json.dumps(post[0].get("captured") or {})


@pytest.mark.asyncio
async def test_pre_project_write_visible_same_request(session):
    """pre 的 scope=global 写回：落库后重载，同请求模板经 ${vars.global.*} 可见。"""
    _, p = await _seed(session, "prewrite")
    _, op = await _seed_sqlite_op(
        session, p, name="预写员",
        rules=[{"var": "tk", "path": "$.rows[0].tk", "scope": "global"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_example(session, api, body='{"tk": "${vars.global.tk}"}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    assert r.json() == {"tk": "v1"}


@pytest.mark.asyncio
async def test_pre_writeback_visible_under_global_name(session):
    """同一个写回，用规范名 ${vars.global.*} 也必须看得到。

    2026-10-12 vars.global 迁移的端到端回归（UI 教用户写的就是这个名字）。
    关键在于项目里**先有一个变量**：这样 global 在初始化时就是非空 dict，
    写回后若哪一处重载忘了同步 global，它就停在旧的非空 dict 上——
    context.py 的「只补空侧」镜像救不了它，${vars.global.tk} 会当场
    报 undefined_variable（已实测复现：500 template_render_failed）。
    只新建变量、不留存量的测法会把这条缺陷放过去。

    2026-10-13 起后半段反过来：vars.project 已删除，旧写法应当失败（见下）。
    """
    _, p = await _seed(session, "prewriteglobal")
    session.add(BankVariable(project_id=p.id, name="env_name", value="staging"))
    await session.commit()
    _, op = await _seed_sqlite_op(
        session, p, name="预写员",
        rules=[{"var": "tk", "path": "$.rows[0].tk", "scope": "global"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    ex = await _seed_example(
        session, api,
        body='{"tk": "${vars.global.tk}", "env": "${vars.global.env_name}"}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    assert r.json() == {"tk": "v1", "env": "staging"}
    # 2026-10-13：vars.project 已删除（统一到 global，**不做别名**）。
    # 旧写法现在必须**失败**——若哪天它又能求出值，说明别名被悄悄加回来了，
    # 那是本用例要防的回归（用户会以为两种写法都对，改起来没有抓手）。
    ex.response_body = '{"tk": "${vars.project.tk}", "env": "${vars.project.env_name}"}'
    await session.commit()
    async with _client() as c:
        r2 = await c.get(f"/mock/{p.code}/v")
    assert r2.status_code == 500, r2.text
    assert r2.json().get("code") == "undefined_variable", r2.text


@pytest.mark.asyncio
async def test_post_project_write_visible_next_request(session):
    """post 写回持久化：下一次请求经 ${vars.global.*} 可见。"""
    _, p = await _seed(session, "postnext")
    _, op = await _seed_sqlite_op(
        session, p, name="后写员",
        rules=[{"var": "tk", "path": "$.rows[0].tk", "scope": "global"}])
    api = await _seed_api(session, p, post_steps=[{"op_id": op.id}])
    ex = await _seed_example(session, api, body='{"ok": true}')
    async with _client() as c:
        r1 = await c.get(f"/mock/{p.code}/v")
        assert r1.status_code == 200, r1.text
        ex.response_body = '{"tk": "${vars.global.tk}"}'
        await session.commit()
        r2 = await c.get(f"/mock/{p.code}/v")
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"tk": "v1"}


@pytest.mark.asyncio
async def test_pre_fallback_to_example_warns(session, caplog):
    """api 列为空且 example 有值 → 回落 example.pre_steps + warning。"""
    _, p = await _seed(session, "fallback")
    api = await _seed_api(session, p)
    assert not api.pre_steps
    await _seed_example(session, api, pre_steps=[{"op_id": 99998}])
    with caplog.at_level(logging.WARNING, logger="app.routers.mock"):
        async with _client() as c:
            r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "pre_steps_failed"
    assert "回落" in caplog.text


@pytest.mark.asyncio
async def test_api_pre_steps_precedence_over_example(session):
    """api.pre_steps 非空时优先于 example.pre_steps（不回落）。"""
    _, p = await _seed(session, "precede")
    api = await _seed_api(session, p, pre_steps=[{"op_id": 99999}])
    await _seed_example(session, api, pre_steps=[{"op_id": 99998}])
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    log = await _last_log(session)
    assert "99999" in (log.response_body or "")
    assert "99998" not in (log.response_body or "")


@pytest.mark.asyncio
async def test_api_crud_steps_fields(session):
    """apis 接口透传 pre_steps/post_steps（创建/更新/详情回读）。"""
    u, p = await _seed(session, "apicrud")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/apis", headers=_bearer(u.username),
            json={"method": "GET", "path": "/s", "pre_steps": [{"op_id": 1}],
                  "post_steps": [{"op_id": 2, "required": False}]})
        assert r.status_code == 201, r.text
        api_id = r.json()["id"]
        assert r.json()["pre_steps"] == [{"op_id": 1}]
        assert r.json()["post_steps"] == [{"op_id": 2, "required": False}]
        r2 = await c.put(
            f"/api/v1/apis/{api_id}", headers=_bearer(u.username),
            json={"post_steps": [{"op_id": 3}]})
        assert r2.status_code == 200, r2.text
        assert r2.json()["post_steps"] == [{"op_id": 3}]
        assert r2.json()["pre_steps"] == [{"op_id": 1}]
        # 超限 10 步 → 422
        r3 = await c.put(
            f"/api/v1/apis/{api_id}", headers=_bearer(u.username),
            json={"pre_steps": [{"op_id": i} for i in range(11)]})
        assert r3.status_code == 422


@pytest.mark.asyncio
async def test_steps_detail_masks_and_truncates(session):
    """steps_detail：SQL 超 500 截断；变量值只记掩码；口令/headers 永不进。"""
    _, p = await _seed(session, "masking")
    long_sql = "SELECT '" + "x" * 600 + "' AS tk"
    _, op = await _seed_sqlite_op(
        session, p, name="掩码员", sql=long_sql,
        rules=[{"var": "tk", "path": "$.rows[0].tk"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    # 无 scope ⇒ 仅本次请求的接口级捕获，归 vars.interface（不是项目级 vars.global）
    await _seed_example(session, api, body='{"tk": "${vars.interface.tk}"}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    log = await _last_log(session)
    dump = json.dumps(log.steps_detail or {}, ensure_ascii=False)
    assert "x" * 600 not in dump, "SQL 明文超长不得进日志"
    pre = (log.steps_detail or {}).get("pre") or []
    assert pre and len(pre[0].get("sql_trunc") or "") <= 500
    assert "***" in dump, "变量值应记掩码"
    for banned in ("password", "http_headers", "secret"):
        assert banned not in dump


@pytest.mark.asyncio
async def test_upsert_updates_existing_var(session):
    """同项目同名变量已存在 → update 值并置 source=自动写入（非新建）。"""
    _, p = await _seed(session, "upsert")
    session.add(BankVariable(project_id=p.id, name="tk", value="old",
                             scope="project", source="手动"))
    await session.commit()
    _, op = await _seed_sqlite_op(
        session, p, name="覆盖员",
        rules=[{"var": "tk", "path": "$.rows[0].tk", "scope": "global"}])
    api = await _seed_api(session, p, post_steps=[{"op_id": op.id}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    rows = (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id,
                                   BankVariable.name == "tk"))).scalars().all()
    assert len(rows) == 1
    assert rows[0].value == "v1" and rows[0].source == SOURCE_AUTO


@pytest.mark.asyncio
async def test_post_step_timeout_fails(session, monkeypatch):
    """单步超时 → 按该步失败规则走 post_steps_failed（不 hang 住 mock）。

    超时不再是整段预算，而是这一步自己的 timeout_ms（这里配 50ms，
    假执行器睡 0.3s 再抛超时，模拟驱动侧行为）。
    """
    import asyncio as _asyncio

    import app.services.step_runner as _sr

    async def _slow(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        await _asyncio.sleep(0.3)
        raise _sr.AppError(_sr.ErrorCode.BAD_REQUEST, "查询超时（0.05s）")

    monkeypatch.setattr(_sr, "execute_operation", _slow)
    _, p = await _seed(session, "budget")
    op = BankOperation(project_id=p.id, name="慢操作", op_type="http_request",
                       http_method="GET", http_url="http://example.com/")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = await _seed_api(session, p, post_steps=[{"op_id": op.id, "timeout_ms": 50}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "post_steps_failed"


@pytest.mark.asyncio
async def test_pre_step_timeout_fails(session, monkeypatch):
    """前置单步超时 → 按失败走 pre_steps_failed（不 hang 住 mock）。"""
    import asyncio as _asyncio

    import app.services.step_runner as _sr

    async def _slow(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        await _asyncio.sleep(0.3)
        raise _sr.AppError(_sr.ErrorCode.BAD_REQUEST, "查询超时（0.05s）")

    monkeypatch.setattr(_sr, "execute_operation", _slow)
    _, p = await _seed(session, "prebudget")
    op = BankOperation(project_id=p.id, name="慢前置", op_type="http_request",
                       http_method="GET", http_url="http://example.com/")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id, "timeout_ms": 50}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "pre_steps_failed"


@pytest.mark.asyncio
async def test_steps_have_no_shared_phase_budget(session, monkeypatch):
    """多步慢前置不再被整段预算腰斩：每步只受自己的 timeout_ms 约束。

    0037 之前这里有 PRE_STEPS_BUDGET_MS=5000 的 wait_for 包着整段；
    现在按步计时，2 步各睡 0.2s（合计 0.4s）都能跑完，捕获照常进模板。
    """
    import asyncio as _asyncio

    import app.services.step_runner as _sr

    seen: list[int | None] = []

    async def _slow(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        seen.append(timeout_ms)
        await _asyncio.sleep(0.2)
        return {"v": 1}

    monkeypatch.setattr(_sr, "execute_operation", _slow)
    u, p = await _seed(session, "nobudget")
    d1, op1 = await _seed_sqlite_op(session, p, name="慢1")
    d2, op2 = await _seed_sqlite_op(session, p, name="慢2")
    for o in (op1, op2):
        o.capture_rules = [{"var": f"v{o.id}", "path": "$.v"}]
    await session.commit()
    api = await _seed_api(session, p, pre_steps=[
        {"op_id": op1.id, "timeout_ms": 5000},
        {"op_id": op2.id, "timeout_ms": 5000},
    ])
    await _seed_example(session, api, body='{"a": "${vars.interface.v' + str(op1.id) + '}"}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    # 每步拿到的都是自己配置的超时，没有共享的 5s 整段线
    assert seen == [5000, 5000]


@pytest.mark.asyncio
async def test_step_timeout_default_10s(session, monkeypatch):
    """没配 timeout_ms 的存量步骤 → 10s 缺省，且不再读 op 自身的 timeout_ms。"""
    import app.services.step_runner as _sr

    seen: list[int | None] = []

    async def _ok(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        seen.append(timeout_ms)
        return {"v": 1}

    monkeypatch.setattr(_sr, "execute_operation", _ok)
    u, p = await _seed(session, "stepdefault")
    _, op = await _seed_sqlite_op(session, p, name="默认超时")
    op.timeout_ms = 500  # 操作自身的老配置：挂在步骤上时应被步骤缺省 10s 覆盖
    await session.commit()
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    assert seen == [10_000]


@pytest.mark.asyncio
async def test_bank_usage_covers_api_steps(session):
    """bank-usage 同步 api 级 pre/post 引用（爆炸半径含 api 级）。"""
    u, p = await _seed(session, "usage")
    _, op = await _seed_sqlite_op(session, p, name="被引")
    await _seed_api(session, p, pre_steps=[{"op_id": op.id}],
                    post_steps=[{"op_id": op.id}])
    async with _client() as c:
        r = await c.get(f"/api/v1/projects/{p.id}/bank-usage",
                        headers=_bearer(u.username))
    assert r.status_code == 200, r.text
    used_by = r.json()["operations"][0]["used_by"]
    # pre+post 各记一行，且标出 api 级（example_id 为空）
    assert len(used_by) == 2
    assert all(e["example_id"] is None for e in used_by)


@pytest.mark.asyncio
async def test_port_roundtrip_keeps_api_steps(session):
    """port 导出/导入携带 api 级 pre/post（加缺失引用 warning）。"""
    u, p = await _seed(session, "portsrc")
    await _seed_api(session, p, path="/s",
                    pre_steps=[{"op_id": 111}], post_steps=[{"op_id": 222}])
    u2, p2 = await _seed(session, "portdst")
    async with _client() as c:
        r = await c.post(f"/api/v1/projects/{p.id}/export",
                         headers=_bearer(u.username))
        assert r.status_code == 200, r.text
        entry = r.json()["apis"][0]
        assert entry["pre_steps"] == [{"op_id": 111}]
        assert entry["post_steps"] == [{"op_id": 222}]
        r2 = await c.post(
            f"/api/v1/projects/{p2.id}/import", headers=_bearer(u2.username),
            json={"data": r.json(), "conflict_strategy": "rename"})
        assert r2.status_code == 200, r2.text
        assert any("111" in w or "222" in w for w in r2.json()["warnings"])
    got = (await session.execute(
        select(Api).where(Api.project_id == p2.id))).scalars().all()
    assert got and got[0].pre_steps == [{"op_id": 111}]
    assert got[0].post_steps == [{"op_id": 222}]


@pytest.mark.asyncio
async def test_recycle_restore_keeps_api_steps(session):
    """recycle 还原 api 快照携带 pre/post（老快照缺键 → None 兼容）。"""
    from app.services.recycle import restore_api_from_snapshot

    _, p = await _seed(session, "recycle")
    snap = {"method": "GET", "path": "/r", "match_type": "exact",
            "pre_steps": [{"op_id": 5}], "post_steps": [{"op_id": 6}],
            "examples": []}
    api = await restore_api_from_snapshot(session, p.id, snap, directory_id=0)
    assert api.pre_steps == [{"op_id": 5}]
    assert api.post_steps == [{"op_id": 6}]
    old = {"method": "GET", "path": "/old", "examples": []}
    api2 = await restore_api_from_snapshot(session, p.id, old, directory_id=0)
    assert api2.pre_steps is None and api2.post_steps is None


# ---------------------------------------------------------------------------
# 边界 hardening（覆盖率/DoD 真缺口定向回归）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pre_steps_malformed_config_fail_closed(session):
    """脏步骤配置（缺 op_id / fallback 非对象）→ pre_steps_failed，不 500 逃逸。"""
    _, p = await _seed(session, "malformed")
    api = await _seed_api(session, p, pre_steps=[{"noid": 1}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "pre_steps_failed"
    assert r.json()["code"] == "bad_request"
    log = await _last_log(session)
    pre = (log.steps_detail or {}).get("pre") or []
    assert pre and pre[0]["status"] == "failed" and "配置非法" in pre[0]["op_name"]
    # fallback 非对象同样 fail-closed
    api.pre_steps = [{"op_id": 1, "fallback": "nope"}]
    await session.commit()
    async with _client() as c:
        r2 = await c.get(f"/mock/{p.code}/v")
    assert r2.status_code == 500 and r2.json()["error"] == "pre_steps_failed"


@pytest.mark.asyncio
async def test_pre_db_query_without_datasource_fails(session):
    """db_query 操作缺数据源 → pre_steps_failed（code=bad_request，明细记操作名）。"""
    from app.models.bank_operation import BankOperation as _Op

    _, p = await _seed(session, "nods")
    op = _Op(project_id=p.id, name="无源查", op_type="db_query",
             datasource_id=None, sql_text="SELECT 1", capture_rules=[])
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "pre_steps_failed" and body["code"] == "bad_request"
    log = await _last_log(session)
    pre = (log.steps_detail or {}).get("pre") or []
    assert pre and pre[0]["op_name"] == "无源查" and pre[0]["status"] == "failed"


async def _seed_follow_preset_op(session, project, name="跟随查", sql="SELECT 1 AS tk",
                                 op_timeout_ms=999):
    """系统数据源 + 操作；**不建项目授权行** → 出站门必然 403。

    走真实 check_datasource_project_access 路径（不 monkeypatch）：系统行
    （preset_id 非空）必过"项目授权"这一关，而本夹具**不建**
    DataSourcePresetGrant 行，于是项目级闸抛 403「预设「…」未授权或已禁用」——
    比个人级闸更早触发，报错文案里不含"个人授权"可据此区分。mock 渲染走的是
    项目级（用户规则 2026-09-30：调用所有人都可以调，所以渲染侧压根不查个人级）；
    本夹具缺的是**项目授权行**，项目级闸照样 fail-closed；因此这里必然命中
    routers/mock.py 里「门失败 + required=false」的 skipped 分支。

    op_timeout_ms 故意取 999（≠ 列默认 5000）：这样"明细里的数字到底取自哪里"
    就无歧义了——步骤配了就必须是步骤的数，没配必须是 10000；谁要是误抄
    op.timeout_ms 或 execute_operation 的 5000 兜底，下面的断言立刻红。
    """
    from app.models.datasource_preset import DataSourcePreset

    preset = DataSourcePreset(name=f"预-{name}", db_type="mysql",
                              host="127.0.0.1", port=3306,
                              database_name="d", username="u")
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    ds = DataSource(project_id=project.id, name=f"ds-{name}", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="d",
                    username="", password_enc=encrypt_secret("pwd"),
                    preset_id=preset.id)
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(project_id=project.id, name=name, op_type="db_query",
                       datasource_id=ds.id, sql_text=sql,
                       timeout_ms=op_timeout_ms,
                       capture_rules=[{"var": "tk", "path": "$.rows[0].tk"}])
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_timeout,expect", [
    (4321, 4321),                    # 正常配置：日志里就是用户配的那个数
    (100, 100),                      # 下边界（与 op 自身的 999 拉开差距）
    (30_000, 30_000),                 # 上边界
    (None, 10_000),                   # 没配 → 步骤缺省 10s（**不是** op 的 999，
                                      #  也不是 execute_operation 的 5000 兜底）
    ("5s", 10_000),                   # 脏值 → 回落缺省（入参层拦不住手改库/导入）
    (True, 10_000),                   # bool 是 int 子类，语义上不是毫秒
    (1.5, 10_000),                    # 非整浮点：截断会得到 150ms 这种假精度
    (-1, 100),                        # 下溢 → 夹到下界
    (99_999, 30_000),                 # 上溢 → 夹到上限，与执行器同一口径
])
async def test_pre_optional_step_denied_grant_records_timeout(
    session, raw_timeout, expect
):
    """门失败被跳过的步骤，明细里**也**有 timeout_ms（手册承诺每步都有）。

    为什么这一处必须有：op 已解析出来、步骤配置也已存在，这个数一旦放行就
    立刻生效（execute_steps_detailed 内部正是用
    resolve_step_timeout_ms(cfg["timeout_ms"]) 算它）——恰恰是排障最想看的值，
    却曾经整个缺失。手册 docs/user-manual.md:816 承诺「调用日志的步骤明细里记着
    每步实际生效的超时毫秒数」，缺这一行就是静默口子。

    断言的是字段本身（不是"没报错"）：entry 必须带 timeout_ms，且等于
    resolve_step_timeout_ms(step.timeout_ms) 的归一结果。op 自身的 timeout_ms
    被故意设成 999，所以"取错了源"同样会红。
    """
    from app.services.step_runner import resolve_step_timeout_ms

    _, p = await _seed(session, f"g{raw_timeout}")
    op = await _seed_follow_preset_op(session, p)
    step = {"op_id": op.id, "required": False, "fallback": {"tk": "fb"}}
    if raw_timeout is not None:
        step["timeout_ms"] = raw_timeout
    api = await _seed_api(session, p, pre_steps=[step])
    # 无 scope ⇒ 接口级捕获，归 vars.interface；fallback 也是在接口级桶缺名时兜底
    await _seed_example(session, api, body='{"tk": "${vars.interface.tk}"}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    # 门失败的是「可选」步 → 跳过并用 fallback 继续，渲染仍是 200
    assert r.status_code == 200, r.text
    assert r.json()["tk"] == "fb", "fallback 生效才能证明确实走了 skipped 分支"
    log = await _last_log(session)
    pre = (log.steps_detail or {}).get("pre") or []
    assert pre and pre[0]["status"] == "skipped", pre
    # 点名是哪一道门：夹具缺的是**项目授权行**。写死这句既
    # 证明走的是真实 check_datasource_project_access（不是被 monkeypatch 掉的
    # 假路径），也让上面 docstring 里"哪道门先触发"的说明可被验证。
    assert "未授权或已禁用" in pre[0]["error"], pre[0]["error"]
    assert pre[0].get("timeout_ms") == expect, (
        f"skipped 步骤明细缺/错 timeout_ms（实际 {pre[0].get('timeout_ms')!r}，"
        f"期望 {expect}；op.timeout_ms=999 不是正确答案）"
    )
    # 归一口径与执行器完全一致（同一函数，不另写一份夹取）
    assert expect == resolve_step_timeout_ms(raw_timeout)


@pytest.mark.asyncio
async def test_pre_required_step_denied_grant_detail_has_no_timeout(session):
    """**反向护栏**：必填步被门拦下时明细不带 timeout_ms——这是有意的。

    与上面那条的区别在解析期：这里走 `_resolution_failed`，op/数据源尚未
    解析出来，"实际生效的超时"没有对应物（压根不会执行）。给一个不会执行
    的步骤记一个超时数字，是在日志里造一条不存在的执行事实。

    写死这条断言，是为了让"顺手把两处补齐"这种改动**必须显式推翻本决策**，
    而不是当作补漏洞悄悄做掉。要改的话连同 routers/mock.py 里
    `_resolution_failed` 上方的注释一起改。
    """
    _, p = await _seed(session, "grantreq")
    op = await _seed_follow_preset_op(session, p)
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id, "timeout_ms": 4321}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "pre_steps_failed"
    log = await _last_log(session)
    pre = (log.steps_detail or {}).get("pre") or []
    assert pre and pre[0]["status"] == "failed" and "无权执行" in pre[0]["error"]
    assert "timeout_ms" not in pre[0], (
        f"解析期失败步不应带 timeout_ms（实际 {pre[0]}）"
    )


@pytest.mark.asyncio
async def test_capture_scalar_struct_none_serialization(session):
    """写回值序列化：int→str、list→JSON；零命中（None）**不落库**（§3.1）。"""
    _, p = await _seed(session, "serdes")
    _, op = await _seed_sqlite_op(
        session, p, name="序列化员", sql="SELECT 1 AS n, 's' AS s",
        rules=[{"var": "n", "path": "$.rows[0].n", "scope": "global"},
               {"var": "rows", "path": "$.rows", "scope": "global"},
               {"var": "nope", "path": "$.rows[9].x", "scope": "global"},
               {"var": "n2", "path": "$.rows[0].n"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    # n2 无 scope ⇒ 接口级捕获，归 vars.interface（保持原生 int，不进落库序列化）
    await _seed_example(session, api, body='{"n": "${vars.interface.n2}"}')
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    # 接口级上下文保持原生类型；写回落库才序列化（int→str、list→JSON）。
    # 零命中的 nope **没有行**：捕到但为空不是值，落 NULL 会让下一次请求的
    # 「上次持久值」兜底读到 NULL（2026-10-14 与 bank.py 侧同口径）。
    assert r.json() == {"n": 1}
    rows = {v.name: v.value for v in (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id))).scalars().all()}
    assert rows["n"] == "1"
    assert json.loads(rows["rows"]) == [{"n": 1, "s": "s"}]
    assert "nope" not in rows, "零命中不落库（写 NULL 会击穿下一次请求的兜底）"


@pytest.mark.asyncio
async def test_upsert_integrity_retry_then_best_effort(session):
    """并发撞唯一约束：回滚重试一次成功；屡败则 best-effort 放弃且不抛错。

    注：用独立会话实例级 patch commit（类级 patch 会破坏 SQLAlchemy
    greenlet 上下文，实测 MissingGreenlet），直接驱动 _upsert_project_writes。
    """
    from sqlalchemy.exc import IntegrityError as _IE

    from app.db import SessionLocal
    from app.routers.mock import _upsert_project_writes

    _, p = await _seed(session, "retry")
    writes = {"tk": {"value": "v1", "source": "重试员"}}

    async with SessionLocal() as s2:
        real_commit = s2.commit
        calls = {"n": 0}

        async def flaky_once():
            calls["n"] += 1
            if calls["n"] == 1:
                raise _IE("INSERT", {"x": 1}, Exception("Duplicate entry"))
            return await real_commit()

        s2.commit = flaky_once
        await _upsert_project_writes(s2, p.id, writes)
    row = (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id,
                                   BankVariable.name == "tk"))).scalar_one_or_none()
    assert row is not None and row.value == "v1" and row.source == SOURCE_AUTO

    async with SessionLocal() as s3:
        async def always_fail():
            raise _IE("INSERT", {"x": 1}, Exception("Duplicate entry"))

        s3.commit = always_fail
        # 写回是增值语义：屡败也不抛错（mock 侧照常 200 由调用链保证）
        await _upsert_project_writes(s3, p.id, {"other": {"value": "x"}})


@pytest.mark.asyncio
async def test_post_response_binds_and_text_body(session):
    """post 输入=响应 status/body：:response.status 可绑定；文本体截断进 binds；空体为 None。"""
    _, p = await _seed(session, "respbind")
    _, op = await _seed_sqlite_op(
        session, p, name="响应读", sql="SELECT :response.status AS st",
        rules=[{"var": "st", "path": "$.rows[0].st"}])
    api = await _seed_api(session, p, method="POST", path="/v",
                          post_steps=[{"op_id": op.id}])
    ex = await _seed_example(session, api, body="status Logged",
                             response_format="text")
    async with _client() as c:
        # 文本请求体：body_json 解析失败走 None（fail-open.bind 侧无 :request 占位）
        r = await c.post(f"/mock/{p.code}/v", content="not-json{{{",
                         headers={"Content-Type": "text/plain"})
    assert r.status_code == 200, r.text
    log = await _last_log(session)
    post = (log.steps_detail or {}).get("post") or []
    assert post and post[0]["captured_vars"] == ["st"]
    assert post[0]["captured"] == {"st": "***"}
    # 空体 post：resp_body=None，步骤照常跑
    ex.response_body = ""
    await session.commit()
    async with _client() as c:
        r2 = await c.post(f"/mock/{p.code}/v")
    assert r2.status_code == 200, r2.text


@pytest.mark.asyncio
async def test_post_response_body_bind(session):
    """text 响应体进 :response.body 绑定（4KB 截断语义：短体原值绑定）。"""
    _, p = await _seed(session, "respbody")
    _, op = await _seed_sqlite_op(
        session, p, name="体读", sql="SELECT :response.body AS b",
        rules=[{"var": "b", "path": "$.rows[0].b"}])
    api = await _seed_api(session, p, method="POST", path="/v",
                          post_steps=[{"op_id": op.id}])
    await _seed_example(session, api, body="hi", response_format="text")
    async with _client() as c:
        r = await c.post(f"/mock/{p.code}/v", json={"k": "v"})
    assert r.status_code == 200, r.text
    assert r.text == "hi"
    log = await _last_log(session)
    post = (log.steps_detail or {}).get("post") or []
    assert post and post[0]["captured_vars"] == ["b"]


@pytest.mark.asyncio
async def test_post_large_json_body_truncated(session):
    """I1 回归：超 4KB 合法 JSON 响应进 post 时先判长度截断为文本。

    修前：json.loads 全量解析 → 完整对象进 binds → :response.body 非标量
    → post_steps_failed 500。修后：截断文本绑定，200 且调用方响应体原样。
    """
    from app.routers.mock import POST_RESPONSE_TRUNCATE

    _, p = await _seed(session, "bigjson")
    _, op = await _seed_sqlite_op(
        session, p, name="大体读", sql="SELECT :response.body AS b",
        rules=[{"var": "b", "path": "$.rows[0].b"}])
    api = await _seed_api(session, p, post_steps=[{"op_id": op.id}])
    full = {"pad": "x" * (POST_RESPONSE_TRUNCATE + 1000)}
    await _seed_example(session, api, body=json.dumps(full))
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text[:200]
    # 调用方拿到的仍是完整响应（截断只发生在 post binds 侧）
    assert r.json() == full
    log = await _last_log(session)
    post = (log.steps_detail or {}).get("post") or []
    assert post and post[0]["status"] == "ok"
    assert post[0]["captured_vars"] == ["b"]


@pytest.mark.asyncio
async def test_total_warn_logged(session, monkeypatch, caplog):
    """前后置+渲染合计超慢请求线 → warning（仅记录，不拦截，响应照常）。

    这条线是排障线索，不是超时上限：每步超时由步骤自己的 timeout_ms 管。
    """
    import app.routers.mock as _mock

    monkeypatch.setattr(_mock, "STEPS_TOTAL_WARN_MS", -1)
    _, p = await _seed(session, "totalwarn")
    api = await _seed_api(session, p)
    await _seed_example(session, api)
    with caplog.at_level(logging.WARNING, logger="app.routers.mock"):
        async with _client() as c:
            r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    assert "超慢请求线" in caplog.text
    assert "仅记录，不拦截" in caplog.text


def test_response_placeholder_variants():
    """bind 单元：:response.* 取值/缺失/非标量/非法名 + sqlite/postgres 方言 + 闸门不误杀。"""
    from app.errors import AppError
    from app.services.step_runner import bind_sql_params, validate_readonly_sql

    ctx = {"query": {}, "headers": {}, "body": None, "path": "/v",
           "method": "GET",
           "response": {"status": 201, "body": {"user": {"id": 7}}}}
    sql, params = bind_sql_params(
        "SELECT * FROM t WHERE st=:response.status AND uid=:response.body.user.id",
        ctx, "sqlite")
    assert sql.count(":rb") == 2 and params == {"rb0": 201, "rb1": 7}
    sql_pg, params_pg = bind_sql_params("SELECT :response.status", ctx, "postgres")
    assert sql_pg == "SELECT $1" and params_pg == [201]
    import pytest as _pt
    with _pt.raises(AppError):
        bind_sql_params("SELECT :response.nope", ctx)
    with _pt.raises(AppError):
        bind_sql_params("SELECT :response.body.user", ctx)  # 非标量
    with _pt.raises(AppError):
        bind_sql_params("SELECT :response.status", {"response": {}})
    # 闸门：占位名含写关键字（body 的 key 叫 delete）不得误杀
    assert validate_readonly_sql(
        "SELECT * FROM t WHERE x=:response.body.delete").startswith("SELECT")


@pytest.mark.asyncio
async def test_executor_unexpected_exception_paths(monkeypatch):
    """执行器非 AppError：必填向上传播（明细 failed），可选记 skipped + fallback。"""
    from types import SimpleNamespace

    from app.services import step_runner
    from app.services.step_runner import execute_steps_detailed

    async def boom(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        raise RuntimeError("crashed")

    monkeypatch.setattr(step_runner, "execute_operation", boom)
    ruler = SimpleNamespace(name="op", op_type="db_query", sql_text="SELECT 1",
                            http_url=None, capture_rules=[])

    details: list = []
    with pytest.raises(RuntimeError):
        await execute_steps_detailed([(ruler, None)], [{"op_id": 1}],
                                     details=details)
    assert details and details[0]["status"] == "failed"
    assert details[0]["error"] == "error_type=unknown code=step_unexpected_error"
    assert "RuntimeError" not in details[0]["error"]
    assert "crashed" not in details[0]["error"]
    bank, _, details2 = await execute_steps_detailed(
        [(ruler, None)], [{"op_id": 1, "required": False,
                           "fallback": {"t": "fb"}}], details=[])
    assert bank == {"t": "fb"} and details2[0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_port_invalid_api_steps_400(session):
    """导入包 api 级步骤非法（非列表/超限）→ 400，不入库。"""
    u, p = await _seed(session, "portbad")
    async with _client() as c:
        base = {"schema_version": 2, "directories": [], "apis": [
            {"method": "GET", "path": "/a", "examples": []}]}
        bad = json.loads(json.dumps(base))
        bad["apis"][0]["pre_steps"] = "nope"
        r = await c.post(f"/api/v1/projects/{p.id}/import",
                         headers=_bearer(u.username),
                         json={"data": bad, "conflict_strategy": "rename"})
        assert r.status_code == 400
        bad2 = json.loads(json.dumps(base))
        bad2["apis"][0]["post_steps"] = [{"op_id": i} for i in range(11)]
        r2 = await c.post(f"/api/v1/projects/{p.id}/import",
                          headers=_bearer(u.username),
                          json={"data": bad2, "conflict_strategy": "rename"})
        assert r2.status_code == 400
    assert (await session.execute(select(Api))).scalars().all() == []


@pytest.mark.asyncio
async def test_oversized_write_value_skipped(session, caplog):
    """超大写回值（按**字节**超 TEXT 的 65535）跳过该变量并 warning，不 500、不污染其他变量。

    2026-09-30：判据从 60000 **字符**改成 65535 **字节**。字符线对中文是假闸门
    （21846 个汉字 = 21846 字符能过线，却有 65538 字节 > 65535，insert 时 500），
    所以这里跟着用字节。多字节形态的用例见 tests/test_bank_variable_size.py。
    """
    from app.db import SessionLocal
    from app.models.bank_variable import VALUE_MAX_BYTES
    from app.routers.mock import _upsert_project_writes

    _, p = await _seed(session, "oversize")
    big = "x" * (VALUE_MAX_BYTES + 1)
    with caplog.at_level(logging.WARNING, logger="app.routers.mock"):
        async with SessionLocal() as s2:
            await _upsert_project_writes(s2, p.id, {
                "big": {"value": big, "source": "大写"},
                "ok": {"value": "v", "source": "小写"},
            })
    rows = {v.name: v.value for v in (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id))).scalars().all()}
    assert "big" not in rows and rows.get("ok") == "v"
    assert "超" in caplog.text or "跳过" in caplog.text


# ---------------------------------------------------------------------------
# 任务 2：URL 凭据脱敏（禁入日志与 steps_detail）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_step_url_credentials_not_persisted(session, monkeypatch):
    """http_url 里的 userinfo/query 凭据不得原样落进 steps_detail。

    缺陷原文：entry["url"] 直接取 http_url，而 http_url 允许
    https://u:p@host/ 与 ?api_key=...，于是口令/密钥明文进
    request_logs.steps_detail，与手册「口令/密钥永不入库」冲突。

    断言写成「两条 not in」的同时**必须**正向断言脱敏后的 url 仍在
    （host 与参数名保留），否则 url 字段整个消失也能让 not in 恒真，
    回归用例就成了摆设。
    """
    import app.services.step_runner as _sr

    async def _fake_exec(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        return {"ok": True}

    # 只桩执行器不打真网：entry["url"] 在 execute_operation 之前就已写入，
    # 故 SSRF 守门与出网都不需要参与，本例只验「明细里写了什么」。
    monkeypatch.setattr(_sr, "execute_operation", _fake_exec)

    _, p = await _seed(session, "urlcred")
    op = BankOperation(
        project_id=p.id, name="带凭据的回调", op_type="http_request",
        http_method="GET",
        http_url="https://cbuser:cbpass@api.example.com/x?api_key=AKIA_LEAK&page=2")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = await _seed_api(session, p, post_steps=[{"op_id": op.id}])
    await _seed_example(session, api)

    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text

    log = await _last_log(session)
    post = (log.steps_detail or {}).get("post") or []
    assert len(post) == 1 and post[0]["status"] == "ok", post
    # 正向：脱敏后仍可定位（host、路径、非敏感参数、敏感参数名都保留）
    url = post[0]["url"]
    assert url, "http 步骤明细应记 url"
    assert "api.example.com" in url and "/x" in url
    assert "cbuser" not in url and "cbpass" not in url
    assert "api_key" in url, "敏感参数名应保留（排障需要知道带了哪个参数）"
    assert "page=2" in url, "非敏感参数不应被误脱敏"
    # 反向：凭据明文不得出现在整段 steps_detail 的任何角落
    dump = json.dumps(log.steps_detail, ensure_ascii=False)
    assert "AKIA_LEAK" not in dump
    assert "cbuser:cbpass" not in dump


@pytest.mark.asyncio
async def test_non_str_http_url_does_not_escape_execution(monkeypatch):
    """op-like 替身给出非 str http_url 时，redact_url 不得把整体执行打逃。

    背景：调用点上一行注释写明「调用方可能传入仅具 name/capture_rules 的
    op-like（单元测试替身）」，即非 str 的 http_url 是**被支持的输入形态**。
    redact_url 只兜 ValueError，int 会抛 AttributeError、list 抛 TypeError；
    而该调用点在 try/except AppError 之外，异常一旦逃出，
    entry 不 append、步骤级 failed/skipped/fallback 逻辑全不执行——
    一个纯日志/落库辅助函数会把业务请求打成 500。故调用点用 str(...) 收敛。
    """
    from types import SimpleNamespace

    from app.services import step_runner
    from app.services.step_runner import execute_steps_detailed

    async def _ok(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        return {"v": 1}

    monkeypatch.setattr(step_runner, "execute_operation", _ok)
    for bad in (123, b"bytes", ["x"]):
        op_like = SimpleNamespace(name="op", op_type="http_request",
                                  http_url=bad, capture_rules=[])
        details: list = []
        # 不加 pytest.raises：这里就是要证明「不抛」
        _, _, out = await execute_steps_detailed(
            [(op_like, None)], [{"op_id": 1}], details=details)
        assert out[0]["status"] == "ok", f"{bad!r} 让步骤整体逃逸了"
        assert isinstance(out[0]["url"], str), f"{bad!r} 未被 str() 收敛"


@pytest.mark.asyncio
@pytest.mark.parametrize("exc_cls", [httpx.ConnectError, RuntimeError])
async def test_http_failure_logs_carry_no_credentials(monkeypatch, caplog, exc_cls):
    """两条失败日志（warning / logger.exception）都不得带出 URL 凭据。

    这两处是 commit 标题「禁入**日志**」的兑现点，只测 redact_url 等于
    没测接线。分别覆盖 httpx.HTTPError 分支与兜底 Exception 分支。

    host 用公网 IP 字面量：域名会走 _is_private 的 DNS 解析（查不到即
    判私网 fail-closed），而 198.51.100/24、203.0.113/24 这类文档段
    都在 _PRIVATE_NETS 里，会被 SSRF 门先拦下、根本到不了日志那一步。
    """
    import app.services.step_runner as _sr

    class _Boom:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, *a, **kw):
            raise exc_cls("boom")

    # 1) userinfo URL 直接被 outbound_guard 拦截，不发送请求且不泄密
    blocked_op = BankOperation(
        project_id=1, name="含 userinfo 的操作", op_type="http_request",
        http_method="GET",
        http_url="https://cbuser:cbpass@93.184.216.34/x?api_key=AKIA_LEAK",
    )
    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        with pytest.raises(_sr.AppError) as blocked_exc:
            _sr._http_request_sync(blocked_op, timeout_s=1, plan=_sr.HttpBodyPlan(content="{}"))
    assert "cbuser" not in str(blocked_exc.value) and "cbpass" not in str(blocked_exc.value)
    assert "cbuser" not in caplog.text and "cbpass" not in caplog.text and "AKIA_LEAK" not in caplog.text
    caplog.clear()

    # 2) 无 userinfo 但含 query 凭据的公网 IP 触发 HTTP 失败日志，确认凭据脱敏且 host 保留
    monkeypatch.setattr(_sr.httpx, "Client", _Boom)
    op = BankOperation(
        project_id=1, name="带凭据的操作", op_type="http_request",
        http_method="GET",
        http_url="https://93.184.216.34/x?api_key=AKIA_LEAK&token=SECRET_TOK",
    )
    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        with pytest.raises(_sr.AppError):
            _sr._http_request_sync(op, timeout_s=1,
                                   plan=_sr.HttpBodyPlan(content="{}"))
    assert caplog.text, "本例要求日志确实被记录，否则 not in 恒真"
    assert "AKIA_LEAK" not in caplog.text and "SECRET_TOK" not in caplog.text
    # 正向：host 仍可见，日志不至于失去定位能力
    assert "93.184.216.34" in caplog.text


# ---------------------------------------------------------------------------
# 步骤边界兜底：步骤执行器抛非 AppError（驱动 bug / NoneType / 三方库炸了）
# 两处边界原本只 except AppError，别的异常一路逃到全局兜底中间件：
# 响应退化成 internal_error 通用体（丢掉 pre/post_steps_failed 的归因，
# 前端只能渲染"服务器内部错误"），且 write_log 不执行 → 那次请求在
# 调用日志里根本没记录，steps_detail 随异常一起丢，排障没有入口。
#
# 顺带的可观测收益：修复后驱动崩溃也带 pre/post_steps_failed，
# 前端 TryRunner/LogDetailDrawer 既有的这两个分支（含"查看调用日志"入口）
# 对这类故障重新可达，无需改前端。
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target_phase,cfg_key,expect_error",
    [
        ("前置", "pre_steps", "pre_steps_failed"),
        ("后置", "post_steps", "post_steps_failed"),
    ],
)
async def test_non_apperror_in_step_returns_standard_body(
    session, monkeypatch, target_phase, cfg_key, expect_error
):
    """步骤执行器抛非 AppError（驱动 bug/NoneType）时：标准错误体 + 写调用日志。

    两处边界都要兜住：只补前置会让后置继续逃逸，所以参数化跑两个相位。
    非目标相位返回空 bank，好让链路走到目标相位（后置有前置/渲染成功的前置条件）。
    """
    from app.routers import mock as mock_mod

    async def boom(_s, _pid, _steps, binds=None, *, phase="前置",
                   details=None, user=None, **kwargs):
        if phase == target_phase:
            raise TypeError("模拟驱动内部 NoneType")
        return {}, {}

    monkeypatch.setattr(mock_mod, "_resolve_and_run_steps", boom)
    _, p = await _seed(session, f"boom-{cfg_key}")
    api = await _seed_api(session, p, **{cfg_key: [{"op_id": 1}]})
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == expect_error
    # 兜底分支的 AppError 用 ErrorCode.INTERNAL（映射 500），与该体裁一致
    assert body["code"] == "internal_error"
    assert "Traceback" not in r.text and "NoneType" not in r.text   # 不外泄
    # 连异常类名都不进响应（对外只给通用文案，细节留给日志）
    assert "TypeError" not in r.text
    assert "detail" not in body
    # 调用日志里必须留痕（原来这条路径直接逃逸，日志也没写）
    log = await _last_log(session)
    assert log.response_status == 500
    assert log.matched_rule == expect_error
    assert "TypeError" in (log.response_body or ""), "detail 应带异常类名供排障"
    assert log.steps_detail is not None, "步骤明细也要合记，否则无从定位是哪一步"


@pytest.mark.asyncio
async def test_non_apperror_message_never_leaks_to_client(session, monkeypatch, caplog):
    """异常原文（连接串形态）只进服务端 warning，响应体与调用日志都不带。

    为什么单独一条：驱动异常常含连接串/SQL/内部路径。对外文案一旦回显 str(e)
    就等于把凭据发到免认证调用者手里（与 redact 那轮同源风险）。
    """
    from app.routers import mock as mock_mod

    async def boom(*a, **k):
        raise AttributeError(
            "'NoneType' object has no attribute 'cursor' "
            "connect mysql://root:s3cr3t@10.0.0.9:3306/app?ssl=false"
        )

    monkeypatch.setattr(mock_mod, "_resolve_and_run_steps", boom)
    _, p = await _seed(session, "boomleak")
    api = await _seed_api(session, p, pre_steps=[{"op_id": 1}])
    await _seed_example(session, api)
    with caplog.at_level(logging.WARNING, logger="app.routers.mock"):
        async with _client() as c:
            r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500 and r.json()["error"] == "pre_steps_failed"
    for leak in ("s3cr3t", "10.0.0.9", "mysql://", "cursor", "ssl=false"):
        assert leak not in r.text, f"响应体泄露了 {leak}"
    # 服务端日志保留原文（排障主入口），且不吞掉上下文
    assert caplog.text, "本例要求日志确实被记录，否则 not in 恒真"
    assert "AttributeError" in caplog.text and "s3cr3t" in caplog.text
    # 调用日志只落异常类名（原文留在服务端日志，不进 DB）
    log = await _last_log(session)
    assert "AttributeError" in (log.response_body or "")
    assert "s3cr3t" not in (log.response_body or "")


@pytest.mark.asyncio
async def test_fallback_survives_exception_with_broken_str(session, monkeypatch):
    """异常连 __str__ 都不给（脏异常）时，兜底自己不能二次炸掉。

    边界来源（本例首轮实现后确实红过）：兜底分支要把 str(e) 打进日志，而
    logger.warning 的实参在**调用点**就求值——logging 只延迟 `%` 插值、不延迟
    实参求值，所以 str(e) 跑在任何 try 之外；__str__ 抛异常时这一行会替代原
    异常逃逸，又变回 internal_error + 无日志。故 str(e) 必须经 _safe_exc_detail
    收敛，这条用例就是它的回归守卫。
    """
    from app.routers import mock as mock_mod

    class _Weird(Exception):
        def __str__(self):
            raise ValueError("__str__ 也炸了")

    async def boom(*a, **k):
        raise _Weird()

    monkeypatch.setattr(mock_mod, "_resolve_and_run_steps", boom)
    _, p = await _seed(session, "boomweird")
    api = await _seed_api(session, p, pre_steps=[{"op_id": 1}])
    await _seed_example(session, api)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    assert r.json()["error"] == "pre_steps_failed"
    # 类名取自 type()（不碰 __str__），照旧能定位到是哪种异常
    log = await _last_log(session)
    assert "_Weird" in (log.response_body or "")


@pytest.mark.asyncio
async def test_fallback_does_not_swallow_cancellation(session, monkeypatch):
    """兜底不许吞 CancelledError（它继承 BaseException，不在 except Exception 内）。

    为什么钉：吞掉会把"客户端断开/上游取消"伪装成一次步骤失败——
    调用日志多一条假的 500 失败、告警统计被污染，anyio 的取消语义也被破坏。

    实测当前链路：CancelledError 逐层上抛，被全局兜底中间件接住转成
    internal_error 通用 500（与本任务无关的既有行为）。本例只钉两件事：
    不是 pre_steps_failed、且没有写调用日志。
    """
    import asyncio

    from app.routers import mock as mock_mod

    async def boom(*a, **k):
        raise asyncio.CancelledError("客户端断开")

    monkeypatch.setattr(mock_mod, "_resolve_and_run_steps", boom)
    _, p = await _seed(session, "boomcancel")
    api = await _seed_api(session, p, pre_steps=[{"op_id": 1}])
    await _seed_example(session, api)
    async with _client() as c:
        with pytest.raises(asyncio.CancelledError):
            await c.get(f"/mock/{p.code}/v")
    # CancelledError 不得被吞并伪装成步骤失败或写入调用日志
    rows = (await session.execute(select(RequestLog))).scalars().all()
    assert not rows, f"取消被写成了调用日志：{rows}"
