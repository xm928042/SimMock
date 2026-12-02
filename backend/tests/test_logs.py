"""日志查询接口测试。

覆盖：
- 列表 + 筛选
- 详情（含权限）
- 统计
- 清理（仅 owner）+ 按条件清理
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _add_log(
    session, project, *, method="GET", status=200, path="/x", rule="exact"
) -> RequestLog:
    log = RequestLog(
        project_id=project.id,
        request_method=method,
        request_path=path,
        response_status=status,
        matched_rule=rule,
        request_body="hello",
        response_body="world",
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    return log


@pytest.mark.asyncio
async def test_list_logs_and_filter(session):
    _, p = await _seed(session)
    for i in range(3):
        await _add_log(session, p, method="GET", path=f"/x/{i}")
    await _add_log(session, p, method="POST", path="/y", status=500)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r_all = await c.get(
            f"/api/v1/projects/{p.id}/logs",
            headers=_bearer("alice"),
        )
        assert r_all.status_code == 200
        assert r_all.json()["total"] == 4

        r_filt = await c.get(
            f"/api/v1/projects/{p.id}/logs?method=post",
            headers=_bearer("alice"),
        )
        assert r_filt.json()["total"] == 1

        r_status = await c.get(
            f"/api/v1/projects/{p.id}/logs?status=500",
            headers=_bearer("alice"),
        )
        assert r_status.json()["total"] == 1


@pytest.mark.asyncio
async def test_log_detail(session):
    _, p = await _seed(session)
    log = await _add_log(session, p, path="/detail")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/logs/{log.id}",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == log.id
    assert body["request_path"] == "/detail"
    assert body["request_body"] == "hello"


@pytest.mark.asyncio
async def test_log_detail_non_member_403(session):
    _, p = await _seed(session)
    log = await _add_log(session, p)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("bob"))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_clear_logs_by_status(session):
    _, p = await _seed(session)
    await _add_log(session, p, status=200)
    await _add_log(session, p, status=200)
    await _add_log(session, p, status=500)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(
            f"/api/v1/projects/{p.id}/logs?status=200",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200
        assert r.json()["deleted"] == 2

    remaining = (await session.execute(select(RequestLog))).scalars().all()
    assert len(remaining) == 1
    assert remaining[0].response_status == 500


@pytest.mark.asyncio
async def test_clear_logs_owner_only(session):
    """非 owner 不能清日志。"""
    _, p = await _seed(session)
    await _add_log(session, p)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()
    # 把 bob 加成 member
    from app.models.project import ProjectMember

    session.add(ProjectMember(project_id=p.id, user_id=bob.id))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(
            f"/api/v1/projects/{p.id}/logs",
            headers=_bearer("bob"),
        )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_export_logs_csv_and_json(session):
    """REQ-023：导出沿用筛选，CSV 带 BOM，JSON 结构一致。"""
    _, p = await _seed(session)
    await _add_log(session, p, method="GET", path="/a", status=200)
    await _add_log(session, p, method="POST", path="/b", status=404)
    await _add_log(session, p, method="GET", path="/m;x=1&access_token=sk-live2", status=200)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p.id}/logs/export?format=csv",
                        headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert "text/csv" in r.headers["content-type"]
        text = r.text
        assert "request_path" in text and "/a" in text and "/b" in text
        assert "sk-live" not in text and "access_token=***" in text
        r2 = await c.get(
            f"/api/v1/projects/{p.id}/logs/export?format=json&method=POST",
            headers=_bearer("alice"))
        assert r2.status_code == 200, r2.text
        rows = r2.json()
        assert len(rows) == 1 and rows[0]["request_path"] == "/b"
        r4 = await c.get(
            f"/api/v1/projects/{p.id}/logs/export?format=json",
            headers=_bearer("alice"))
        assert all("sk-live" not in row["request_path"] for row in r4.json())
        r3 = await c.get(f"/api/v1/projects/{p.id}/logs/export?format=xml",
                         headers=_bearer("alice"))
        assert r3.status_code == 422


@pytest.mark.asyncio
async def test_clean_expired_logs(session):
    """REQ-023：保留期清理删旧留新；未设置 400。"""
    from datetime import datetime, timedelta

    _, p = await _seed(session)
    old = await _add_log(session, p, path="/old")
    old.created_at = datetime.utcnow() - timedelta(days=40)
    await session.commit()
    await _add_log(session, p, path="/new")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # owner 是 alice（_seed 的 owner）；未设置保留期先 400
        r0 = await c.post(f"/api/v1/projects/{p.id}/logs/clean-expired",
                          headers=_bearer("alice"))
        assert r0.status_code == 400, r0.text
        p.log_retention_days = 30
        await session.commit()
        r = await c.post(f"/api/v1/projects/{p.id}/logs/clean-expired",
                         headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == 1
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        left = (await s2.execute(select(RequestLog).where(RequestLog.project_id == p.id))).scalars().all()
        assert [x.request_path for x in left] == ["/new"]


# ---------------------------------------------------------------------------
# 任务 7：steps_detail 读路径
#
# 写入侧自 0037 起就齐全（mock.py 组装 → log_writer → JSON 列），但 LogDetail
# 一直不带该字段，前端零消费；用户手册「步骤明细里记着每步实际生效的超时毫秒
# 数」「变量值只记掩码」两处承诺在界面上无处可看。本组锁死读路径：
#   - 真数据原样返回（手册两处承诺必须真的看得到）
#   - 脏数据全部降级，GET /logs/{id} 绝不 500
# ---------------------------------------------------------------------------

# 写入侧真实形态：单步 {op_name, ms, status, captured_vars, captured(掩码),
# timeout_ms, sql_trunc?|url?}；一行合记 {"pre": [...], "post": [...]}。
_STEP_OK = {
    "op_name": "查余额",
    "ms": 12,
    "status": "ok",
    "captured_vars": ["acct"],
    "captured": {"acct": "6222***"},
    "timeout_ms": 10000,
    "sql_trunc": "SELECT balance FROM acct WHERE id = ?",
}

# 深嵌套 JSON 字符串，用来触发 json.loads 的 RecursionError。
# 深度 20000 的来历（Python 3.13 / CPython 实测）：触发点在 9500~10000 之间，
# 且**不受 sys.setrecursionlimit 影响**（压到 200 仍只得到 JSONDecodeError）——
# 说明它来自 C 栈而非 Python 递归计数，所以没法用「调低上限」来稳定复现，
# 只能留 2 倍余量硬扛。5000 这种「看起来很大」的值只会抛 JSONDecodeError
# （ValueError 子类），那种输入锁不住宽 catch，属于假防线。
_DEEP_JSON = "[" * 20000


@pytest.mark.asyncio
async def test_log_detail_exposes_steps_detail(session):
    """详情必须带出 steps_detail：手册承诺的超时毫秒数与掩码变量值都要看得见。"""
    _, p = await _seed(session)
    log = await _add_log(session, p, path="/steps")
    log.steps_detail = {
        "pre": [_STEP_OK],
        "post": [{**_STEP_OK, "op_name": "写流水", "ms": 3, "status": "skipped"}],
    }
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert "steps_detail" in body, "LogDetail 必须带 steps_detail 字段（手册两处承诺）"
    detail = body["steps_detail"]
    assert detail["pre"][0]["timeout_ms"] == 10000, "每步实际生效的超时毫秒数要能读到"
    assert detail["pre"][0]["captured"] == {"acct": "6222***"}, "变量值原样透传（后端已掩码）"
    assert detail["pre"][0]["sql_trunc"].startswith("SELECT")
    assert detail["post"][0]["op_name"] == "写流水"
    assert detail["post"][0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_log_detail_steps_detail_null_is_none(session):
    """最常见形态：本次调用没配步骤，写入侧存 SQL NULL → 字段为 null，不 500。"""
    _, p = await _seed(session)
    log = await _add_log(session, p, path="/no-steps")
    assert log.steps_detail is None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json()["steps_detail"] is None


@pytest.mark.asyncio
async def test_log_detail_steps_detail_json_null_is_none(session):
    """JSON null（列非 NULL，值是 JSON 字面量 null）→ 同样降级为 null。"""
    from sqlalchemy import JSON

    _, p = await _seed(session)
    log = await _add_log(session, p, path="/json-null")
    log.steps_detail = JSON.NULL
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json()["steps_detail"] is None


@pytest.mark.asyncio
async def test_log_detail_steps_detail_string_value_degrades(session):
    """库里存的是 JSON 字符串（历史行被人 json.dumps 过）：能解析就取，
    解析不出就降级为 null，两条路都不许 500。"""
    _, p = await _seed(session)
    ok = await _add_log(session, p, path="/str-ok")
    ok.steps_detail = '{"pre": [{"op_name": "查余额", "timeout_ms": 250}]}'
    await session.commit()
    bad = await _add_log(session, p, path="/str-bad")
    bad.steps_detail = "这不是 JSON"
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r1 = await c.get(f"/api/v1/logs/{ok.id}", headers=_bearer("alice"))
        r2 = await c.get(f"/api/v1/logs/{bad.id}", headers=_bearer("alice"))
    assert r1.status_code == 200, r1.text
    assert r1.json()["steps_detail"]["pre"][0]["timeout_ms"] == 250
    assert r2.status_code == 200, r2.text
    assert r2.json()["steps_detail"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw,expected",
    [
        # 顶层不是 dict：list / 标量 / dict 形态不对，一律降级为 null
        ([{"op_name": "x"}], None),
        (123, None),
        (True, None),
        # pre/post 不是 list：整个键丢掉；空了就整体降级为 null
        ({"pre": {"op_name": "x"}, "post": 7}, None),
        # 元素不是 dict：只留 dict 元素，脏元素丢掉
        ({"pre": ["脏元素", 7, None, {"op_name": "查余额", "ms": 5}]}, {"pre": [{"op_name": "查余额", "ms": 5}]}),
        # 只有一半脏：好的那半照常返回
        ({"post": [{"op_name": "写流水"}], "pre": "不是 list"}, {"post": [{"op_name": "写流水"}]}),
        # pre/post 都是空 list：等价于没步骤，降级为 null（前端不必渲染空盒）
        ({"pre": [], "post": []}, None),
        # 空 dict：同上
        ({}, None),
    ],
)
async def test_log_detail_steps_detail_dirty_shapes(session, raw, expected):
    """脏数据不许把接口打挂：四种以上形态全部降级为 null 或安全子结构。"""
    _, p = await _seed(session)
    log = await _add_log(session, p, path="/dirty")
    log.steps_detail = raw
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("alice"))
    assert r.status_code == 200, f"脏 steps_detail 不许 500：raw={raw!r} → {r.text}"
    assert r.json()["steps_detail"] == expected


@pytest.mark.asyncio
async def test_log_brief_omits_steps_detail(session):
    """列表不要带 steps_detail：每行都多一坨步骤明细会放大 payload。"""
    _, p = await _seed(session)
    log = await _add_log(session, p, path="/brief")
    log.steps_detail = {"pre": [_STEP_OK]}
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p.id}/logs", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert "steps_detail" not in r.json()["items"][0]


def test_normalize_steps_detail_never_raises():
    """归一函数是纯函数：对任何输入都返回 dict|None，绝不抛异常。

    读路径唯一的防线就是它，一旦它抛，GET /logs/{id} 就 500。
    """
    from app.schemas.log import normalize_steps_detail

    # 逐个喂一批「正常人不会写、但脏数据里出现过」的形态
    for raw in (
        None, "", "null", "{}", "[]", 0, -1, 3.14, True, False, b"bytes",
        object(), set(), (), [[]], [{"a": 1}], {"pre": None}, {"pre": {}},
        {"pre": [None, 1, "x", [], {}, {"ok": 1}]},
        {"pre": [object()]}, "\x00\xff", "{", "[", '{"pre": [}', "nan",
        {"pre": [float("inf")]}, {"a": "b", "pre": [{"z": None}]},
        # 深嵌套字符串：json.loads 抛的是 RecursionError（RuntimeError 子类，
        # 不是 ValueError），只 catch (ValueError, TypeError) 会从这条缝逃出去
        # 打成 500。深度取值见 _DEEP_JSON 的说明。
        _DEEP_JSON,
    ):
        out = normalize_steps_detail(raw)
        assert out is None or isinstance(out, dict), raw
        if isinstance(out, dict):
            assert set(out) <= {"pre", "post"}, raw
            for v in out.values():
                assert isinstance(v, list) and all(isinstance(i, dict) for i in v)


def test_deep_json_really_triggers_recursion_error():
    """金丝雀：确认 _DEEP_JSON 此刻真的抛 RecursionError，且归一把它降级掉。

    为什么要有这条：RecursionError 的触发深度来自 C 栈，不受
    sys.setrecursionlimit 影响（实测压到 200 仍只得到 JSONDecodeError），
    只能靠加大余量硬扛。这条用例把「输入确实是 RecursionError 而不是
    ValueError 子类」变成显式断言——阈值哪天漂了、或后人把 except 退化成
    (ValueError, TypeError)，这里必须报错，而不是静默退化成又一条只测到
    ValueError、看起来照样绿的假防线。
    """
    import json

    from app.schemas.log import normalize_steps_detail

    try:
        json.loads(_DEEP_JSON)
        raised: type[BaseException] | None = None
    except BaseException as exc:  # noqa: BLE001 —— 就是要看它到底抛什么
        raised = type(exc)

    assert raised is not None and issubclass(raised, RecursionError), (
        f"前置条件失效：len={len(_DEEP_JSON)} 的输入现在抛 {raised!r}，"
        "已不再覆盖 RecursionError，请重新标定 _DEEP_JSON 的深度"
    )
    assert not issubclass(raised, ValueError), (
        "RecursionError 若变成 ValueError 子类，生产端的宽 catch 就失去必要性"
    )
    assert normalize_steps_detail(_DEEP_JSON) is None


def test_normalize_steps_detail_keeps_only_known_phases():
    """未知阶段键（如误加的 'middle'）不外泄给前端，只认 pre / post。"""
    from app.schemas.log import normalize_steps_detail

    out = normalize_steps_detail(
        {"pre": [{"op_name": "a"}], "post": [{"op_name": "b"}], "middle": [{"x": 1}]}
    )
    assert out == {"pre": [{"op_name": "a"}], "post": [{"op_name": "b"}]}


@pytest.mark.asyncio
async def test_log_to_example_and_idempotent(session):
    """WP7：日志录成默认 Stub，同内容重复调用不新增。"""
    from app.models.api import Api
    from app.models.example import ApiExample

    _, p = await _seed(session)
    api = Api(project_id=p.id, method="GET", path="/x", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    log = RequestLog(
        project_id=p.id, api_id=api.id, request_method="GET", request_path="/mock/demo/x",
        response_status=201, matched_rule="exact", response_body='{"ok":true}',
        response_headers={"Content-Type": "application/json"},
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/logs/{log.id}/to-example",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200, r.text
        assert r.json()["is_recorded"] is True and r.json()["status_code"] == 201
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/logs/{log.id}/to-example",
            headers=_bearer("alice"),
        )
        assert r2.status_code == 200
    rows = (await session.execute(select(ApiExample).where(ApiExample.api_id == api.id))).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_log_to_example_rejects_unmatched(session):
    _, p = await _seed(session)
    log = await _add_log(session, p)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/logs/{log.id}/to-example",
            headers=_bearer("alice"),
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_detail_masks_legacy_auth_and_cookie_headers(session):
    """读侧兜底：脱敏上线前写入的历史行也不能把凭证回放给 viewer。"""
    _, p = await _seed(session)
    log = RequestLog(
        project_id=p.id,
        request_method="GET",
        request_path="/legacy",
        response_status=200,
        request_headers={"Authorization": "Bearer old-token", "X-Trace": "keep"},
        response_headers={"Set-Cookie": "sid=old", "X-Trace": "keep"},
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["request_headers"]["Authorization"] == "***"
    assert body["request_headers"]["X-Trace"] == "keep"
    assert body["response_headers"]["Set-Cookie"] == "***"
    assert body["response_headers"]["X-Trace"] == "keep"


# ---------------------------------------------------------------------------
# 编辑器实时预览回显：该接口最近一次调用的请求上下文
# ---------------------------------------------------------------------------

async def _add_api(session, project, *, path="/health", method="GET") -> Api:
    api = Api(project_id=project.id, method=method, path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


def _log_at(
    project,
    api,
    *,
    created_at,
    query=None,
    headers=None,
    body="",
    path="/mock/demo/health",
    client_ip=None,
    response_status=200,
) -> RequestLog:
    return RequestLog(
        project_id=project.id,
        api_id=api.id,
        request_method="GET",
        request_path=path,
        request_headers=headers,
        request_query=query,
        request_body=body,
        response_status=response_status,
        matched_rule="exact",
        created_at=created_at,
        client_ip=client_ip,
    )


async def _get_last_ctx(project_id: int, api_id: int, user: str = "alice"):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(
            f"/api/v1/projects/{project_id}/logs/last-request",
            params={"api_id": api_id},
            headers=_bearer(user),
        )


@pytest.mark.asyncio
async def test_last_request_context_returns_latest(session):
    _, p = await _seed(session)
    api = await _add_api(session, p)
    older = _log_at(
        p, api, created_at=datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
        query={"page": "1"},
    )
    newer = _log_at(
        p, api, created_at=datetime(2026, 1, 1, 2, tzinfo=timezone.utc),
        query={"page": "2"}, client_ip="203.0.113.9",
    )
    session.add_all([older, newer])
    await session.commit()
    await session.refresh(newer)

    r = await _get_last_ctx(p.id, api.id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["log_id"] == newer.id
    assert body["request_method"] == "GET"
    assert body["request_path"] == "/mock/demo/health"
    assert body["request_query"] == {"page": "2"}
    assert body["client_ip"] == "203.0.113.9"


@pytest.mark.asyncio
async def test_last_request_context_same_timestamp_prefers_higher_id(session):
    """created_at 同微秒时用 id 兜底，保证「最近」是确定顺序。"""
    _, p = await _seed(session)
    api = await _add_api(session, p)
    same = datetime(2026, 1, 1, 1, tzinfo=timezone.utc)
    first = _log_at(p, api, created_at=same, query={"n": "1"})
    second = _log_at(p, api, created_at=same, query={"n": "2"})
    session.add_all([first, second])
    await session.commit()
    await session.refresh(second)

    r = await _get_last_ctx(p.id, api.id)
    assert r.status_code == 200, r.text
    assert r.json()["log_id"] == second.id


@pytest.mark.asyncio
async def test_last_request_context_null_when_never_called(session):
    _, p = await _seed(session)
    api = await _add_api(session, p)

    r = await _get_last_ctx(p.id, api.id)
    assert r.status_code == 200, r.text
    assert r.json() is None


@pytest.mark.asyncio
async def test_last_request_context_rejects_api_of_other_project(session):
    """api_id 必须属于路径里的项目，否则可借别人的接口探测日志。"""
    _, p = await _seed(session)
    other = Project(code="other", name="other", owner_id=p.owner_id)
    session.add(other)
    await session.commit()
    await session.refresh(other)
    other_api = await _add_api(session, other)
    session.add(_log_at(other, other_api, created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    await session.commit()

    r = await _get_last_ctx(p.id, other_api.id)
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_last_request_context_includes_failed_call(session):
    """失败调用（5xx）也要回显：用户排查的往往正是失败请求的上下文。"""
    _, p = await _seed(session)
    api = await _add_api(session, p)
    session.add(_log_at(
        p, api, created_at=datetime(2026, 1, 1, 3, tzinfo=timezone.utc),
        query={"page": "9"}, response_status=500,
    ))
    await session.commit()

    r = await _get_last_ctx(p.id, api.id)
    assert r.status_code == 200, r.text
    assert r.json()["request_query"] == {"page": "9"}


@pytest.mark.asyncio
async def test_last_request_context_does_not_mix_apis_in_same_project(session):
    """同项目的另一个接口有日志时，不能把它的记录当成当前接口的最近调用。"""
    _, p = await _seed(session)
    mine = await _add_api(session, p, path="/a")
    other = await _add_api(session, p, path="/b")
    session.add(_log_at(
        p, other, created_at=datetime(2026, 1, 1, 2, tzinfo=timezone.utc),
        query={"from": "other"},
    ))
    session.add(_log_at(
        p, mine, created_at=datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
        query={"from": "mine"},
    ))
    await session.commit()

    r = await _get_last_ctx(p.id, mine.id)
    assert r.status_code == 200, r.text
    assert r.json()["request_query"] == {"from": "mine"}


@pytest.mark.asyncio
async def test_last_request_context_non_member_403(session):
    _, p = await _seed(session)
    api = await _add_api(session, p)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    r = await _get_last_ctx(p.id, api.id, user="bob")
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_last_request_context_masks_sensitive_fields(session):
    """历史行（写入侧脱敏前）也必须走读侧掩码，不能把凭证回显进预览。"""
    _, p = await _seed(session)
    api = await _add_api(session, p)
    log = _log_at(
        p, api,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        query={"token": "SECRET-QUERY", "page": "2"},
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer SECRET-HEADER",
            "Cookie": "sid=SECRET-COOKIE",
            "X-Trace": "keep",
        },
        body='{"password": "SECRET-BODY", "user": "alice"}',
    )
    session.add(log)
    await session.commit()

    r = await _get_last_ctx(p.id, api.id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["request_query"]["token"] == "***"
    assert body["request_query"]["page"] == "2"
    assert body["request_headers"]["Authorization"] == "***"
    assert body["request_headers"]["Cookie"] == "***"
    assert body["request_headers"]["X-Trace"] == "keep"
    assert "SECRET-BODY" not in (body["request_body"] or "")
    assert "***" in (body["request_body"] or "")
