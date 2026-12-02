"""Example CRUD 测试。"""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _setup(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


@pytest.mark.asyncio
async def test_create_example(session):
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={
                "name": "ok",
                "status_code": 200,
                "response_body": '{"hello":"world"}',
                "is_default": True,
            },
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["is_default"] is True
    assert body["status_code"] == 200


@pytest.mark.asyncio
async def test_only_one_default_per_api(session):
    """两个 example 都设 is_default=True 时，旧的应被自动取消。"""
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r1 = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "v1", "is_default": True},
        )
        r2 = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "v2", "is_default": True},
        )
        assert r1.status_code == 201
        assert r2.status_code == 201

        lst = (
            await c.get(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
            )
        ).json()
    # 只能有一个 default，且是后创建的 v2
    defaults = [e for e in lst if e["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["name"] == "v2"


@pytest.mark.asyncio
async def test_update_example_switch_default(session):
    _, _, api = await _setup(session)
    e1 = ApiExample(api_id=api.id, name="a", is_default=True)
    e2 = ApiExample(api_id=api.id, name="b", is_default=False)
    session.add_all([e1, e2])
    await session.commit()
    await session.refresh(e1)
    await session.refresh(e2)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/examples/{e2.id}",
            headers=_bearer("alice"),
            json={"is_default": True},
        )
        assert r.status_code == 200

        lst = (
            await c.get(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
            )
        ).json()
    defaults = [e for e in lst if e["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == e2.id


@pytest.mark.asyncio
async def test_delete_example(session):
    _, _, api = await _setup(session)
    e = ApiExample(api_id=api.id, name="a")
    session.add(e)
    await session.commit()
    await session.refresh(e)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(
            f"/api/v1/examples/{e.id}", headers=_bearer("alice")
        )
    assert r.status_code == 204


@pytest.mark.asyncio
async def test_status_code_validation(session):
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"status_code": 999},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_non_member_cannot_create_example(session):
    _, _, api = await _setup(session)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("bob"),
            json={"name": "x"},
        )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_clone_example_copies_fields_and_renames(session):
    """POST /examples/{id}/clone：name 末尾追加（副本）；is_default 强制 False。

    复制场景：基于一个 success example 衍生一个超时变体；
    复制后用户只改差异部分，不必从头写 headers/body。
    """
    _, _, api = await _setup(session)
    src = ApiExample(
        api_id=api.id,
        name="ok",
        status_code=200,
        response_body='{"ok":true}',
        response_headers={"X-Src": "1"},
        match_headers={"X-User": "1"},
        match_query={"flag": "1"},
        response_delay=100,
        asset_delivery="attachment",
        is_default=True,
    )
    session.add(src)
    await session.commit()
    await session.refresh(src)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/examples/{src.id}/clone", headers=_bearer("alice")
        )
    assert r.status_code == 201, r.text
    body = r.json()
    import re as _re; assert _re.fullmatch(r"ok（副本-\d{4}）", body["name"]), body["name"]
    assert body["status_code"] == 200
    assert body["response_body"] == '{"ok":true}'
    assert body["response_headers"] == {"X-Src": "1"}
    assert body["match_headers"] == {"X-User": "1"}
    assert body["match_query"] == {"flag": "1"}
    assert body["response_delay"] == 100
    assert body["asset_delivery"] == "attachment"
    # 不可继承源 is_default，避免破坏 "唯一默认" 约束
    assert body["is_default"] is False
    assert body["id"] != src.id


@pytest.mark.asyncio
async def test_clone_example_handles_name_conflict(session):
    """同 API 下二次克隆：name 追加 -2 / -3 直到不冲突。"""
    _, _, api = await _setup(session)
    src = ApiExample(api_id=api.id, name="ok", status_code=200)
    session.add(src)
    await session.commit()
    await session.refresh(src)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r1 = await c.post(
            f"/api/v1/examples/{src.id}/clone", headers=_bearer("alice")
        )
        r2 = await c.post(
            f"/api/v1/examples/{src.id}/clone", headers=_bearer("alice")
        )
        r3 = await c.post(
            f"/api/v1/examples/{src.id}/clone", headers=_bearer("alice")
        )
    import re as _re2; assert _re2.fullmatch(r"ok（副本-\d{4}）", r1.json()["name"]), r1.json()["name"]
    assert r2.json()["name"].endswith("-2")
    assert r3.json()["name"].endswith("-3")


@pytest.mark.asyncio
async def test_clone_example_requires_member(session):
    _, _, api = await _setup(session)
    src = ApiExample(api_id=api.id, name="ok", status_code=200)
    session.add(src)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()
    await session.refresh(src)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/examples/{src.id}/clone", headers=_bearer("bob")
        )
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# M14 match-test：模拟一次请求，看本 example 能不能命中
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_match_test_hits_when_headers_and_query_satisfy(session):
    """本 example 是唯一 example，条件被满足 → matches & would_be_selected 全 True。"""
    _, _, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id,
        name="vip",
        status_code=200,
        match_headers={"X-Role": "vip"},
        match_query={"plan": "pro"},
        is_default=False,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json={"headers": {"x-role": "vip"}, "query": {"plan": "pro"}},
        )
    body = r.json()
    assert body["matches"] is True
    assert body["would_be_selected"] is True
    assert body["selected_example_id"] == ex.id


@pytest.mark.asyncio
async def test_match_test_exposes_defined_variable_condition(session):
    """已定义 ${vars.global.*} 条件渲染、命中，并逐条回传 rendered。"""
    _, project, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id,
        name="uid",
        match_query={"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}},
        is_default=True,
    )
    session.add(ex)
    session.add(BankVariable(
        project_id=project.id, name="uid", value="7", scope="global",
    ))
    await session.commit()
    await session.refresh(ex)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json={"query": {"uid": "7"}},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matches"] is True and body["would_be_selected"] is True
    row = next(x for x in body["conditions"] if x["key"] == "uid")
    assert row["rendered"] == "7" and row["actual"] == "7"
    assert row["ok"] is True and row["error"] is None
    assert row["raw"] == "${vars.global.uid}"
    assert all(row["ok"] for row in body["conditions"])


@pytest.mark.asyncio
async def test_match_test_native_values_agree_with_conditions(session):
    """原生 bool/None/dict/list 条件：conditions 与真跑汇总结论一致。"""
    _, _, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id,
        name="native",
        is_default=True,
        match_query={
            "flag": {"operator": "equalTo", "value": True},
            "nil": {"operator": "equalTo", "value": None},
            "obj": {"operator": "equalTo", "value": {"a": 1}},
            "arr": {"operator": "equalTo", "value": [1, 2]},
        },
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json={"query": {
                "flag": "True", "nil": "None",
                "obj": "{'a': 1}", "arr": "[1, 2]",
            }},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matches"] is True and body["would_be_selected"] is True
    assert len(body["conditions"]) == 4
    assert all(row["ok"] is True and row["rendered"] is None
               and row["error"] is None for row in body["conditions"])
    assert {row["raw"] for row in body["conditions"]} == {
        "True", "None", "{'a': 1}", "[1, 2]",
    }


@pytest.mark.asyncio
async def test_match_test_undefined_variable_diagnosis_and_agreement(session):
    """未定义变量：逐条结论、matches、would_be_selected 与 reason 同口径。"""
    _, project, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id,
        name="nope",
        match_query={"uid": {"operator": "equalTo", "value": "${vars.global.nope}"}},
        is_default=True,
    )
    session.add(ex)
    session.add(BankVariable(
        project_id=project.id, name="secret", value="RESOLVED-SECRET",
        scope="global",
    ))
    await session.commit()
    await session.refresh(ex)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json={"query": {"uid": "anything"}},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matches"] is False and body["would_be_selected"] is False
    assert len(body["conditions"]) == 1
    row = body["conditions"][0]
    assert row["ok"] is False and row["error"] == "variable_undefined"
    assert row["missing"] == ["vars.global.nope"]
    assert row["rendered"] is None and row["raw"] == "${vars.global.nope}"
    assert "vars.global.nope" in body["reason"]
    assert "RESOLVED-SECRET" not in body["reason"]


@pytest.mark.asyncio
async def test_match_test_explains_header_mismatch(session):
    """请求头不对：matches=False，reason 应指出具体哪一项不对。"""
    _, _, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id,
        name="vip",
        status_code=200,
        match_headers={"X-Role": "vip"},
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json={"headers": {"x-role": "guest"}, "query": {}},
        )
    body = r.json()
    assert body["matches"] is False
    assert body["would_be_selected"] is False
    # reason 中文：「请求头 X-Role 实际为 'guest'，期望 'vip'」
    assert "X-Role" in body["reason"] and "vip" in body["reason"]


@pytest.mark.asyncio
async def test_match_test_default_loses_to_specific_example(session):
    """default example 被同 API 下条件 example 抢先 → reason 解释路由优先级。"""
    _, _, api = await _setup(session)
    specific = ApiExample(
        api_id=api.id,
        name="vip-only",
        status_code=200,
        match_query={"plan": "pro"},
        is_default=False,
    )
    fallback = ApiExample(
        api_id=api.id,
        name="default",
        status_code=200,
        is_default=True,
    )
    session.add_all([specific, fallback])
    await session.commit()
    await session.refresh(specific)
    await session.refresh(fallback)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 站在 default 视角问：query=plan=pro 时会被抢
        r = await c.post(
            f"/api/v1/examples/{fallback.id}/match-test",
            headers=_bearer("alice"),
            json={"headers": {}, "query": {"plan": "pro"}},
        )
    body = r.json()
    assert body["matches"] is True  # default 本身没条件，永远 match
    assert body["would_be_selected"] is False
    assert body["selected_example_id"] == specific.id
    assert "vip-only" in body["reason"]


@pytest.mark.asyncio
async def test_match_test_requires_member(session):
    _, _, api = await _setup(session)
    ex = ApiExample(api_id=api.id, name="x", status_code=200)
    session.add(ex)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()
    await session.refresh(ex)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("bob"),
            json={"headers": {}, "query": {}},
        )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_body_conds_rejected_on_bodiless_method(session):
    """REQ-011：GET 接口配 Body 条件，创建/更新直接 400。"""
    _, _, api = await _setup(session)  # GET /x
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "bad", "match_body": {"a": "1"}},
        )
        assert r.status_code == 400, r.text
        assert "body" in r.json()["message"].lower() or "Body" in r.json()["message"]
        # POST 接口不受影响
        api.method = "POST"
        await session.commit()
        r2 = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "ok", "match_body": {"a": "1"}},
        )
        assert r2.status_code == 201, r2.text
        ex_id = r2.json()["id"]
        # 切回 GET 后再更新 Body 条件同样被拦
        api.method = "GET"
        await session.commit()
        r3 = await c.put(
            f"/api/v1/examples/{ex_id}",
            headers=_bearer("alice"),
            json={"match_body": {"b": "2"}},
        )
        assert r3.status_code == 400, r3.text


@pytest.mark.asyncio
async def test_match_test_does_not_block_event_loop(session):
    """第 27 轮 P1-1：`match-test` 的整块求值必须离开事件循环。

    实测（修复前）：5 条 `a*aa*b` 类条件让**事件循环**停顿 2339ms —— 一次
    认证态请求就能冻住整个进程（含匿名 `/mock`）。这里用心跳量最大停顿：
    计算在 `to_thread` 里时心跳间隔保持毫秒级；留在 loop 里就会看到 ~1s+。
    """
    import asyncio
    import time

    from app.services import regex_isolated as ri

    # 黑名单是模块级状态（TTL 300s）：不清空的话，炸弹 pattern 可能已被别的
    # 用例拉黑 → 求值 0ms → 即使删掉 to_thread 断言也会通过（第 28 轮 A2）。
    ri._clear_poison()
    _, _, api = await _setup(session)
    # 5 条**不同**的炸弹模式（黑名单按 pattern 记，重复的会被 300s 内跳过）
    bombs = [f"a*aa*{ch}" for ch in "bcdef"]
    examples = []
    for i, pat in enumerate(bombs):
        ex = ApiExample(
            api_id=api.id, name=f"bomb{i}", status_code=200, is_default=False,
            match_query={"q": {"operator": "matches", "value": pat}},
        )
        examples.append(ex)
    session.add_all(examples)
    await session.commit()
    await session.refresh(examples[0])

    gaps: list[float] = []
    stop = asyncio.Event()

    async def _heartbeat() -> None:
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(_heartbeat())
    t0 = time.monotonic()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{examples[0].id}/match-test",
            headers=_bearer("alice"),
            json={"method": "GET", "query": {"q": "a" * 5000}},
        )
    elapsed = time.monotonic() - t0
    stop.set()
    await hb

    assert r.status_code == 200, r.text
    # "求值确实发生过"：5 条炸弹 × 250ms 硬超时，总耗时必然 ≥ 1s。没有这条，
    # 池启动失败（regex_worker_error 立即返回）时也会假绿。
    assert elapsed >= 1.0, f"求值没有真正发生（{elapsed:.2f}s）"
    assert max(gaps) < 0.5, f"事件循环被阻塞 {max(gaps):.2f}s（应 < 0.5s）"


@pytest.mark.asyncio
async def test_match_test_always_evaluates_the_target(session):
    """第 28 轮 B3：被测模板超出评估上限时也必须纳入，否则结论误导。

    旧实现：目标在第 201 位 → 未参与评估 → 输出"对方更精确"或"没有模板能
    匹配"，而目标明明命中。新实现把 target 强制放进评估集，并在响应里给
    `candidates_truncated` 让 UI 知道候选链不全。
    """
    _, _, api = await _setup(session)
    session.add_all([
        ApiExample(api_id=api.id, name=f"n{i}", is_default=False,
                   match_query={"q": f"v{i}"}, response_body="n")
        for i in range(200)
    ])
    target = ApiExample(
        api_id=api.id, name="TARGET", is_default=False,
        match_query={"q": "hit"}, response_body="t",
    )
    session.add(target)
    await session.commit()
    await session.refresh(target)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{target.id}/match-test",
            headers=_bearer("alice"),
            json={"method": "GET", "query": {"q": "hit"}},
        )
    body = r.json()
    assert r.status_code == 200, r.text
    assert body["matches"] is True
    assert body["would_be_selected"] is True, body["reason"]
    assert body["candidates_truncated"] is True
    assert any(c["example_id"] == target.id for c in body["candidates"])


@pytest.mark.asyncio
async def test_disabled_match_cond_http_contract(session):
    """「保留但不生效」条件的 HTTP 契约（前端按 enabled: false 存）。

    1. 带禁用条件（含一条写坏的 matches）能保存 → 201；
    2. GET 回读原样保留 operator/value/enabled —— 后端是**存起来**，不是丢弃；
    3. 把坏正则改回启用 → 保存期校验重新生效 → 400（没有安全旁路）；
    4. 再存回禁用 → 200。
    """
    _, _, api = await _setup(session)
    disabled = {
        "plan": {"operator": "equalTo", "value": "pro", "enabled": False},
        "re": {"operator": "matches", "value": "(", "enabled": False},
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "off", "match_query": disabled},
        )
        assert r.status_code == 201, r.text
        ex_id = r.json()["id"]

        got = await c.get(f"/api/v1/examples/{ex_id}", headers=_bearer("alice"))
        assert got.status_code == 200, got.text
        assert got.json()["match_query"] == disabled

        enabled_bad = {"re": {"operator": "matches", "value": "(", "enabled": True}}
        bad = await c.put(
            f"/api/v1/examples/{ex_id}",
            headers=_bearer("alice"),
            json={"match_query": enabled_bad},
        )
        assert bad.status_code == 400, bad.text

        back = await c.put(
            f"/api/v1/examples/{ex_id}",
            headers=_bearer("alice"),
            json={"match_query": disabled},
        )
        assert back.status_code == 200, back.text
        assert back.json()["match_query"] == disabled


@pytest.mark.asyncio
async def test_match_test_explains_all_disabled_conds(session):
    """全部条件取消勾选 = 无条件的副本模板：match-test 必须说清「不参选」。"""
    _, _, api = await _setup(session)
    off = ApiExample(
        api_id=api.id,
        name="off",
        is_default=False,
        match_query={"q": {"operator": "equalTo", "value": "1", "enabled": False}},
    )
    fallback = ApiExample(api_id=api.id, name="d", is_default=True)
    session.add_all([off, fallback])
    await session.commit()
    await session.refresh(off)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/examples/{off.id}/match-test",
            headers=_bearer("alice"),
            json={"method": "GET", "query": {}},
        )
    body = r.json()
    assert r.status_code == 200, r.text
    # 条件全部禁用 = 无条件（不会变成永不命中）
    assert body["matches"] is True
    assert body["would_be_selected"] is False
    assert body["selected_example_name"] == "d"
    assert "全部取消勾选" in body["reason"]


@pytest.mark.asyncio
async def test_full_form_put_allows_legacy_oversize_unchanged(session):
    """存量 >1MB 正文 / >256KB 头：整表单原样回传 200，改大才 400（P3-4）。"""
    _, _, api = await _setup(session)
    big_body = "${" * 500_000 + "upstream.api[1].body.x"
    big_headers = {"X-Big": "y" * 300_000}
    ex = ApiExample(
        api_id=api.id, name="legacy", status_code=200,
        response_body=big_body, response_headers=big_headers,
        is_default=True,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    base = {
        "name": "legacy-renamed",
        "status_code": 200,
        "response_body": big_body,
        "response_headers": big_headers,
        "is_default": True,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 前端整表单 PUT：正文/头未变，只改名 → 必须放行
        r = await c.put(
            f"/api/v1/examples/{ex.id}", headers=_bearer("alice"), json=base
        )
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "legacy-renamed"

        # 真的把正文改大 → 400，且不落库
        r = await c.put(
            f"/api/v1/examples/{ex.id}", headers=_bearer("alice"),
            json={**base, "response_body": "z" * 1_000_001},
        )
        assert r.status_code == 400, r.text
        assert "响应体" in r.text

        # 真的把响应头改大 → 400
        r = await c.put(
            f"/api/v1/examples/{ex.id}", headers=_bearer("alice"),
            json={**base, "response_headers": {"X-Big": "y" * 300_001}},
        )
        assert r.status_code == 400, r.text
        assert "响应头" in r.text

    await session.refresh(ex)
    assert ex.response_body == big_body
    assert ex.response_headers == big_headers


@pytest.mark.asyncio
async def test_optimistic_lock_and_version_diff(session):
    """WP10：If-Match 旧版本 409；新版本放行并返回 ETag；版本 diff 只列变化字段。"""
    _, _, api = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "v1", "status_code": 200, "response_body": "one"},
        )
        assert r.status_code == 201, r.text
        eid = r.json()["id"]
        versions = (await c.get(f"/api/v1/examples/{eid}/versions", headers=_bearer("alice"))).json()
        rev = versions[0]["version_no"]

        stale = await c.put(
            f"/api/v1/examples/{eid}",
            headers={**_bearer("alice"), "If-Match": f'"{rev - 1}"'},
            json={"response_body": "two"},
        )
        assert stale.status_code == 409, stale.text

        bad = await c.put(
            f"/api/v1/examples/{eid}",
            headers={**_bearer("alice"), "If-Match": "abc"},
            json={"response_body": "two"},
        )
        assert bad.status_code == 400, bad.text

        ok = await c.put(
            f"/api/v1/examples/{eid}",
            headers={**_bearer("alice"), "If-Match": f'w/"{rev}"'},
            json={"response_body": "two"},
        )
        assert ok.status_code == 200, ok.text
        assert ok.headers["etag"].strip('"').isdigit()

        diff = await c.get(
            f"/api/v1/examples/{eid}/versions/1/diff/2", headers=_bearer("alice")
        )
        assert diff.status_code == 200, diff.text
        fields = {c["field"] for c in diff.json()["changes"]}
        assert "response_body" in fields


@pytest.mark.asyncio
async def test_concurrent_if_match_never_500(session):
    """12 个并发 PUT 带同一 If-Match：只允许 1 个 200，其余 409，不能 500。"""
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        created = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "race", "status_code": 200, "response_body": "v0"},
        )
        assert created.status_code == 201, created.text
        eid = created.json()["id"]
        versions = (
            await c.get(f"/api/v1/examples/{eid}/versions", headers=_bearer("alice"))
        ).json()
        rev = versions[0]["version_no"]

        async def put(i: int):
            return await c.put(
                f"/api/v1/examples/{eid}",
                headers={**_bearer("alice"), "If-Match": f'"{rev}"'},
                json={"response_body": f"v{i}"},
            )

        # 从 1 开始：v0 与创建时正文相同，record_version 会跳过，不算一次成功写入。
        results = await asyncio.gather(*[put(i) for i in range(1, 13)])
        codes = [r.status_code for r in results]
        assert all(code in (200, 409) for code in codes), [r.text for r in results]
        assert codes.count(200) == 1, codes


# ---------------------------------------------------------------------------
# round2 P1-4：form_data 预判（body_rows）与真跑 multipart 同结论
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_match_test_form_data_rows_are_evaluated(session):
    """传 body_rows 时按 multipart 语义求值（停用/文件行不计），不传则判负。

    判别力：把 ``form_body_preview`` 挪出 ``preview_body`` 计算（或只在部分
    求值处替换）→ 第一条 matches 变 False；把 rows 恒当真 → 第二条变 True。
    """
    _, _, api = await _setup(session)
    ex = ApiExample(
        api_id=api.id,
        name="paid",
        status_code=200,
        match_body={"status": {"operator": "equalTo", "value": "paid"}},
        is_default=True,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    payload = {
        "method": "GET",
        "headers": {},
        "query": {},
        "body_format": "form_data",
        "body_rows": [
            {"key": "status", "value": "paid"},
            {"key": "off", "value": "x", "enabled": False},
            {"key": "avatar", "value": "a.png", "type": "file"},
        ],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        hit = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json=payload,
        )
        # 不传行：body 为空 → 同一条件必须判负（证明结论真的来自 rows）
        miss = await c.post(
            f"/api/v1/examples/{ex.id}/match-test",
            headers=_bearer("alice"),
            json={**payload, "body_rows": None},
        )
    assert hit.status_code == 200, hit.text
    hit_body = hit.json()
    assert hit_body["matches"] is True
    row = next(x for x in hit_body["conditions"] if x["key"] == "status")
    assert row["actual"] == "paid" and row["ok"] is True
    assert miss.status_code == 200, miss.text
    assert miss.json()["matches"] is False
