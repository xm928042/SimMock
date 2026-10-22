"""WP6：场景选择、故障注入与有状态 Mock 的端到端测试。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.counter import MockCounter
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password


async def _seed(session, code: str, **project_kwargs):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id, **project_kwargs)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _api(session, project, path="/s"):
    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_scenario_header_query_and_project_default(session):
    p = await _seed(session, "scn", active_scenario="proj")
    api = await _api(session, p)
    session.add_all([
        ApiExample(api_id=api.id, name="d", is_default=True, response_body="default"),
        ApiExample(api_id=api.id, name="fail", is_default=True,
                   scenario="fail", response_body="fail-body"),
        ApiExample(api_id=api.id, name="proj", is_default=True,
                   scenario="proj", response_body="proj-body"),
    ])
    await session.commit()

    async with _client() as c:
        r = await c.get("/mock/scn/s")
        assert r.text == "proj-body"  # 项目默认场景
        assert r.headers["x-mock-scenario"] == "proj"

        r = await c.get("/mock/scn/s", headers={"X-Mock-Scenario": "fail"})
        assert r.text == "fail-body"
        assert r.headers["x-mock-scenario"] == "fail"

        # 请求头优先于项目默认
        r = await c.get("/mock/scn/s", headers={"X-Mock-Scenario": "fail"},
                        params={"__scenario": "proj"})
        assert r.text == "fail-body"

        # 未命中场景回退默认模板
        r = await c.get("/mock/scn/s", headers={"X-Mock-Scenario": "nope"})
        assert r.text == "default"  # 未打标签的兜底模板
        assert r.headers["x-mock-scenario"] == "nope"


@pytest.mark.asyncio
async def test_scenario_query_when_project_default_absent(session):
    p = await _seed(session, "scn-q")
    api = await _api(session, p)
    session.add_all([
        ApiExample(api_id=api.id, name="d", is_default=True, response_body="d"),
        ApiExample(api_id=api.id, name="q", is_default=True,
                   scenario="qa", response_body="qa"),
    ])
    await session.commit()
    async with _client() as c:
        r = await c.get("/mock/scn-q/s?__scenario=qa")
        assert r.text == "qa"


@pytest.mark.asyncio
async def test_fault_error_timeout_abort_malformed(session):
    p = await _seed(session, "fault")
    api = await _api(session, p)
    session.add_all([
        ApiExample(api_id=api.id, name="e", is_default=True, scenario="error",
                   fault_type="error",
                   fault_config={"status_code": 503, "body": "boom", "error_rate": 100}),
        ApiExample(api_id=api.id, name="t", is_default=True, scenario="timeout",
                   fault_type="timeout"),
        ApiExample(api_id=api.id, name="a", is_default=True, scenario="abort",
                   fault_type="abort"),
        ApiExample(api_id=api.id, name="m", is_default=True, scenario="malformed",
                   fault_type="malformed"),
        ApiExample(api_id=api.id, name="ok", is_default=True, response_body="ok"),
    ])
    await session.commit()

    async with _client() as c:
        r = await c.get("/mock/fault/s", headers={"X-Mock-Scenario": "error"})
        assert r.status_code == 503
        assert r.text == "boom"
        assert r.headers["x-mock-fault"] == "error"

        r = await c.get("/mock/fault/s", headers={"X-Mock-Scenario": "timeout"})
        assert r.status_code == 504
        assert r.headers["x-mock-fault"] == "timeout"

        r = await c.get("/mock/fault/s", headers={"X-Mock-Scenario": "abort"})
        assert r.status_code == 502
        assert r.text == ""

        r = await c.get("/mock/fault/s", headers={"X-Mock-Scenario": "malformed"})
        assert r.status_code == 200
        assert r.text == '{"broken":'


@pytest.mark.asyncio
async def test_fault_error_rate_zero_returns_normal(session):
    p = await _seed(session, "fault0")
    api = await _api(session, p)
    session.add(ApiExample(
        api_id=api.id, name="e", is_default=True, response_body="normal",
        fault_type="error", fault_config={"error_rate": 0},
    ))
    await session.commit()
    async with _client() as c:
        r = await c.get("/mock/fault0/s")
        assert r.status_code == 200
        assert r.text == "normal"
        assert "x-mock-fault" not in r.headers


@pytest.mark.asyncio
async def test_state_counter_increments_and_isolated_by_scenario(session):
    p = await _seed(session, "state")
    api = await _api(session, p)
    session.add_all([
        ApiExample(api_id=api.id, name="d", is_default=True,
                   response_body='{"n": "${state.n}"}',
                   state_ops=[{"name": "n", "op": "inc", "value": 1}]),
        ApiExample(api_id=api.id, name="other", is_default=True, scenario="other",
                   response_body='{"n": "${state.n}"}',
                   state_ops=[{"name": "n", "op": "inc", "value": 10}]),
    ])
    await session.commit()

    async with _client() as c:
        r1 = await c.get("/mock/state/s")
        r2 = await c.get("/mock/state/s")
        assert r1.json() == {"n": 1}
        assert r2.json() == {"n": 2}
        r3 = await c.get("/mock/state/s", headers={"X-Mock-Scenario": "other"})
        assert r3.json() == {"n": 10}
        r4 = await c.get("/mock/state/s")
        assert r4.json() == {"n": 3}

    rows = (await session.execute(
        select(MockCounter).where(MockCounter.project_id == p.id)
    )).scalars().all()
    assert {(r.scenario, r.value) for r in rows} == {("", 3), ("other", 10)}


@pytest.mark.asyncio
async def test_state_set_operation(session):
    p = await _seed(session, "state-set")
    api = await _api(session, p)
    session.add(ApiExample(
        api_id=api.id, name="d", is_default=True,
        response_body='{"v": "${state.v}"}',
        state_ops=[{"name": "v", "op": "set", "value": 42}],
    ))
    await session.commit()
    async with _client() as c:
        r = await c.get("/mock/state-set/s")
        assert r.json() == {"v": 42}


@pytest.mark.asyncio
async def test_fault_and_state_are_logged(session):
    p = await _seed(session, "scn-log")
    api = await _api(session, p)
    session.add(ApiExample(
        api_id=api.id, name="e", is_default=True, response_body="ok",
        scenario="s1", fault_type="error", fault_config={"status_code": 500},
    ))
    await session.commit()
    async with _client() as c:
        r = await c.get("/mock/scn-log/s", headers={"X-Mock-Scenario": "s1"})
        assert r.status_code == 500
    log = (await session.execute(
        select(RequestLog).where(RequestLog.project_id == p.id)
    )).scalars().first()
    assert log is not None
    assert log.response_status == 500
    assert log.response_headers.get("X-Mock-Scenario") == "s1"
    assert log.response_headers.get("X-Mock-Fault") == "error"


@pytest.mark.asyncio
async def test_example_api_persists_scenario_fault_state(session):
    """创建接口白名单逐字段构造：4 个新字段必须真的落库。"""
    from app.security import create_access_token

    p = await _seed(session, "api-wp6")
    api = await _api(session, p)
    headers = {"Authorization": f"Bearer {create_access_token('u-api-wp6')}"}
    async with _client() as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=headers,
            json={
                "name": "e",
                "scenario": "fail",
                "fault_type": "error",
                "fault_config": {"status_code": 502, "error_rate": 50},
                "state_ops": [{"name": "n", "op": "inc", "value": 1}],
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["scenario"] == "fail"
        assert body["fault_type"] == "error"
        assert body["fault_config"]["status_code"] == 502
        assert body["state_ops"][0]["name"] == "n"

    row = (await session.execute(
        select(ApiExample).where(ApiExample.id == body["id"])
    )).scalar_one()
    assert row.scenario == "fail"
    assert row.fault_type == "error"
    assert row.state_ops[0]["value"] == 1


@pytest.mark.asyncio
async def test_project_api_persists_scenario_settings(session):
    from app.security import create_access_token

    p = await _seed(session, "proj-wp6")
    headers = {"Authorization": f"Bearer {create_access_token('u-proj-wp6')}"}
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}",
            headers=headers,
            json={"active_scenario": "smoke", "scenario_header": "X-Scenario"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["active_scenario"] == "smoke"
        assert r.json()["scenario_header"] == "X-Scenario"

        r = await c.put(
            f"/api/v1/projects/{p.id}",
            headers=headers,
            json={"scenario_header": None},
        )
        assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_scenario_schema_rejects_bad_config(session):
    from pydantic import ValidationError
    from app.schemas.example import ExampleCreate

    for kwargs in (
        {"fault_type": "error", "fault_config": {"status_code": 999}},
        {"fault_type": "none", "fault_config": {"error_rate": 10}},
        {"fault_type": "error", "fault_config": {"unknown": 1}},
        {"state_ops": [{"name": "1bad", "op": "inc", "value": 1}]},
        {"state_ops": [{"name": "n", "op": "inc", "value": True}]},
        {"state_ops": [{"name": "n", "op": "inc", "value": 1}] * 11},
    ):
        with pytest.raises(ValidationError):
            ExampleCreate(api_id=1, **kwargs)


@pytest.mark.asyncio
async def test_state_counter_concurrent_100(session):
    """验收：并发 100 次 incr 结果必须精确等于 100（原子 upsert）。"""
    import asyncio

    p = await _seed(session, "state-100")
    api = await _api(session, p)
    session.add(ApiExample(
        api_id=api.id, name="d", is_default=True,
        response_body='{"n": "${state.n}"}',
        state_ops=[{"name": "n", "op": "inc", "value": 1}],
    ))
    await session.commit()
    async with _client() as c:
        results = await asyncio.gather(*[
            c.get("/mock/state-100/s") for _ in range(100)
        ])
    assert all(r.status_code == 200 for r in results)
    # 100 并发会把日志写进异步队列；测试结束前停掉 worker 并 flush，
    # 否则下一个用例的 TRUNCATE/DELETE 会和批量 INSERT 抢锁（1205）。
    from app.services import log_writer
    await log_writer.stop()
    row = (await session.execute(
        select(MockCounter).where(
            MockCounter.project_id == p.id, MockCounter.name == "n",
        )
    )).scalar_one()
    assert row.value == 100


@pytest.mark.asyncio
async def test_counters_reset_endpoint(session):
    from app.security import create_access_token

    p = await _seed(session, "state-reset")
    api = await _api(session, p)
    session.add(ApiExample(
        api_id=api.id, name="d", is_default=True,
        response_body='{"n": "${state.n}"}',
        state_ops=[{"name": "n", "op": "inc", "value": 1}],
    ))
    await session.commit()
    async with _client() as c:
        await c.get("/mock/state-reset/s")
        await c.get("/mock/state-reset/s")
        headers = {"Authorization": f"Bearer {create_access_token('u-state-reset')}"}
        r = await c.post(f"/api/v1/projects/{p.id}/counters/reset", headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == 1
        r = await c.get("/mock/state-reset/s")
        assert r.json() == {"n": 1}
