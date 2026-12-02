"""406 not_matched 的具体原因：响应体、日志落库与 AI 诊断。

实拍缺陷：用户配置好接口与响应模板后调用，返回 406；助手只复述
「未匹配到接口 / 规则 not_matched」，没有告诉他「是请求头没匹配上」。
本文件钉住三件事：

1. 失败条件在选模板时**顺带采集**（复用 `_example_match_score` 已算出的
   ok，不重复求值 matches 正则）；
2. 响应体只给键名与失败类别，**不含期望值/实际值**（406 是未认证路径）；
3. 逐模板明细落进调用日志（`match_diagnostics`），AI 诊断据此给出具体原因。
"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password
from app.services.ai_assistant.log_diagnosis import (
    describe_match_failure,
    render_fact_answer,
)


async def _seed_project(session, code: str = "demo") -> Project:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _add_api(
    session, project: Project, path: str = "/orders",
    match_type: str = "exact", **kwargs,
) -> Api:
    api = Api(
        project_id=project.id, method="GET", path=path,
        match_type=match_type, **kwargs,
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _get(path: str = "/mock/demo/orders", **kwargs):
    return await _request("GET", path, **kwargs)


async def _request(method: str, path: str = "/mock/demo/orders", **kwargs):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.request(method, path, **kwargs)


async def _only_log(session) -> RequestLog:
    return (await session.execute(select(RequestLog))).scalars().one()


# ---------------------------------------------------------------------------
# 1. 请求头：缺失 + 值不匹配，且不泄露值
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_reports_missing_and_mismatched_header(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="Tagged",
        is_default=False,
        match_headers={"X-Tag": "vip-secret-9", "X-Env": "prod"},
        response_body="{}",
    ))
    await session.commit()

    r = await _get(headers={"X-Tag": "guest-9"})
    assert r.status_code == 406
    body = r.json()
    assert body["error"] == "not_matched"
    assert body["reason"] == "conditions_failed"
    kinds = {(m["group"], m["key"], m["kind"]) for m in body["mismatches"]}
    assert ("headers", "x-tag", "mismatch") in kinds
    assert ("headers", "x-env", "missing") in kinds
    # 406 面向未认证调用方：只给键名与类别，不给任何值
    dumped = json.dumps(body, ensure_ascii=False)
    assert "vip-secret-9" not in dumped
    assert "guest-9" not in dumped

    log = await _only_log(session)
    diag = log.match_diagnostics
    assert diag["reason"] == "conditions_failed"
    example = diag["examples"][0]
    assert example["name"] == "Tagged"
    # 没有显式默认时，id 最小的模板视同默认（产品规则 2026-11-08）；
    # 它带条件且不满足时**不兜底**，这正是 406 的高频来源。
    assert example["is_default"] is True
    assert {(c["key"], c["kind"]) for c in example["failed"]} == {
        ("x-tag", "mismatch"), ("x-env", "missing"),
    }
    assert "vip-secret-9" not in json.dumps(diag, ensure_ascii=False)
    assert "guest-9" not in json.dumps(diag, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 2. 默认模板带条件且不满足：也要说清楚（默认不兜底是高频误解）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_marks_default_template_and_explains_no_fallback(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="OnlyDefault",
        is_default=True,
        match_headers={"X-Tag": "vip"},
        response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 406
    diag = (await _only_log(session)).match_diagnostics
    example = diag["examples"][0]
    assert example["is_default"] is True
    assert example["failed"][0]["group"] == "headers"
    assert example["failed"][0]["key"] == "x-tag"
    assert example["failed"][0]["kind"] == "missing"

    text = describe_match_failure(diag, False)
    assert text is not None
    assert "默认" in text
    assert "x-tag" in text and "缺失" in text


# ---------------------------------------------------------------------------
# 3. query / body / path 三个分组
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_reports_query_body_and_path_groups(session):
    p = await _seed_project(session)
    api = await _add_api(session, p, path="/items/{id}", match_type="template")
    session.add(ApiExample(
        api_id=api.id,
        name="Strict",
        is_default=False,
        match_query={"env": "prod"},
        match_body={"user.id": "42"},
        match_path_params={"id": "42"},
        response_body="{}",
    ))
    await session.commit()

    r = await _get(
        "/mock/demo/items/41?env=uat",
        json={"user": {"id": "41"}},
    )
    assert r.status_code == 406
    kinds = {(m["group"], m["key"], m["kind"]) for m in r.json()["mismatches"]}
    assert ("query", "env", "mismatch") in kinds
    assert ("body", "user.id", "mismatch") in kinds
    assert ("path", "id", "mismatch") in kinds


# ---------------------------------------------------------------------------
# 4. 变量未定义：给变量名（不含值）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_reports_undefined_variable_names(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="VarBound",
        is_default=False,
        match_query={"uid": "${vars.global.secret_token}"},
        response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 406
    # 响应体是公开面：只给类别，连变量名都不给（变量名只进日志）
    conds = r.json()["mismatches"]
    assert any(c["group"] == "query" and c["kind"] == "variable_undefined"
               for c in conds)
    assert "missing_vars" not in json.dumps(conds)
    assert "secret_token" not in json.dumps(conds)

    diag = (await _only_log(session)).match_diagnostics
    cond = diag["examples"][0]["failed"][0]
    assert cond["kind"] == "variable_undefined"
    assert any("secret_token" in name for name in cond["missing_vars"])


# ---------------------------------------------------------------------------
# 5. 条件全禁用且非默认：模板根本没参与匹配
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_reports_disabled_conditions_template(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    # 显式默认模板也带一个不满足的条件（否则它会兜底命中，不会 406）
    session.add(ApiExample(
        api_id=api.id,
        name="DefaultGated",
        is_default=True,
        match_headers={"X-Required": "yes"},
        response_body="{}",
    ))
    session.add(ApiExample(
        api_id=api.id,
        name="DisabledOnly",
        is_default=False,
        match_headers={"X-Tag": {"value": "vip", "enabled": False}},
        response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 406
    body = r.json()
    # 显式默认模板带条件不满足 → 顶层是条件不满足；禁用模板不出 mismatch 行
    assert body["reason"] == "conditions_failed"
    assert {m["key"] for m in body["mismatches"]} == {"x-required"}
    diag = (await _only_log(session)).match_diagnostics
    disabled = [e for e in diag["examples"]
                if e["reason"] == "no_enabled_conditions"]
    assert len(disabled) == 1
    assert disabled[0]["name"] == "DisabledOnly"
    assert disabled[0]["failed"] == []
    text = describe_match_failure(diag, False)
    # 文案必须同时覆盖「未声明条件」与「全部禁用」；只说「禁用」会误导
    assert text is not None and "没有生效" in text and "全部禁用" in text


@pytest.mark.asyncio
async def test_406_disabled_only_template_is_still_a_fallback(session):
    """唯一的模板（视同默认）条件全禁用 = 空条件兜底 → 200，不是 406。

    这一条钉住「no_enabled_conditions 顶层原因不可达」的边界：写侧结构
    仍支持该原因（create/未来调用方），但引擎不会把唯一模板拒之门外。
    """
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="DisabledOnly",
        is_default=False,
        match_headers={"X-Tag": {"value": "vip", "enabled": False}},
        response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# 6. 没有响应模板
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_without_examples_says_no_templates(session):
    p = await _seed_project(session)
    await _add_api(session, p)

    r = await _get()
    assert r.status_code == 406
    body = r.json()
    assert body["error"] == "not_matched"
    assert body["reason"] == "no_response_templates"
    assert "mismatches" not in body
    assert "mismatches_truncated" not in body

    diag = (await _only_log(session)).match_diagnostics
    assert diag["reason"] == "no_response_templates"
    assert diag["examples"] == []
    assert describe_match_failure(diag, False) == "该接口还没有配置响应模板。"
    assert describe_match_failure(diag, True) == (
        "The API has no response templates configured."
    )


# ---------------------------------------------------------------------------
# 7. 有界：模板数 / 条件数 / 响应体清单
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_406_diagnostics_are_bounded(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    # 7 个模板全部失败（超过 MATCH_DIAG_MAX_EXAMPLES=5）
    for i in range(7):
        session.add(ApiExample(
            api_id=api.id,
            name=f"T{i}",
            is_default=False,
            match_headers={f"X-Need-{i}": "yes"},
            response_body="{}",
        ))
    await session.commit()

    r = await _get()
    assert r.status_code == 406
    diag = (await _only_log(session)).match_diagnostics
    assert diag["truncated"] is True
    assert len(diag["examples"]) == 5

    # 单个模板 12 条失败条件：每模板最多 6 条 + failed_truncated
    p2 = await _seed_project(session, code="demo2")
    api2 = await _add_api(session, p2)
    session.add(ApiExample(
        api_id=api2.id,
        name="ManyConds",
        is_default=False,
        match_query={f"q{i}": "v" for i in range(12)},
        response_body="{}",
    ))
    await session.commit()

    r2 = await _get("/mock/demo2/orders")
    assert r2.status_code == 406
    body2 = r2.json()
    # 单模板 6 条上限必须对调用方可见，否则用户以为只差这 6 个条件
    assert body2["reason"] == "conditions_failed"
    assert len(body2["mismatches"]) == 6
    assert body2["mismatches_truncated"] is True
    diag2 = (await session.execute(
        select(RequestLog).order_by(RequestLog.id.desc()).limit(1)
    )).scalars().one().match_diagnostics
    example = diag2["examples"][0]
    assert len(example["failed"]) == 6
    assert example["failed_truncated"] is True


# ---------------------------------------------------------------------------
# 8. AI 诊断：显式日志与最近异常都带具体原因
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ai_diagnosis_includes_match_failure(session):
    from app.services.ai_assistant.log_diagnosis import diagnose_call_logs

    p = await _seed_project(session)
    u = (await session.execute(select(User))).scalars().first()
    log = RequestLog(
        project_id=p.id,
        api_id=None,
        api_name="时间戳",
        response_status=406,
        matched_rule="not_matched",
        request_method="GET",
        request_path="/mock/demo/timestamp",
        match_diagnostics={
            "reason": "conditions_failed",
            "examples": [{
                "example_id": 12, "name": "vip", "is_default": True,
                "mode": "all", "reason": "conditions_failed",
                "failed": [{
                    "group": "headers", "key": "x-tag",
                    "operator": "equalTo", "kind": "missing",
                }],
                "failed_truncated": False,
            }],
            "truncated": False,
        },
    )
    session.add(log)
    await session.commit()

    result = await diagnose_call_logs(
        session, u,
        text=f"日志 ID：{log.id} 为什么失败",
        args={"log_id": log.id},
        context=None,
        locale="zh-CN",
    )
    payload = result.payload
    explicit = payload["explicit_log"]
    assert explicit["match_failure"] is not None
    assert "x-tag" in explicit["match_failure"]
    assert "具体原因" in payload["direct_answer"]
    assert "x-tag" in payload["direct_answer"]

    answer = render_fact_answer(payload, "zh-CN")
    assert "x-tag" in answer

    # 最近异常列表同样带具体原因（用户不点日志 ID 也能看到）
    recent = await diagnose_call_logs(
        session, u,
        text="最近有异常的调用记录吗",
        args={},
        context=None,
        locale="zh-CN",
    )
    rows = recent.payload["recent_anomalies"]
    assert rows and rows[0]["match_failure"] is not None
    assert "x-tag" in rows[0]["match_failure"]
    recent_answer = render_fact_answer(recent.payload, "zh-CN")
    assert "x-tag" in recent_answer


# ---------------------------------------------------------------------------
# 9. 诊断结构归一化：脏数据只降级、不 500；对外清单去重去值
# ---------------------------------------------------------------------------

def test_normalize_match_diagnostics_handles_dirty_values():
    from app.services.match_diagnostics import normalize_match_diagnostics

    assert normalize_match_diagnostics(None) is None
    assert normalize_match_diagnostics("not json") is None
    assert normalize_match_diagnostics([1, 2]) is None
    assert normalize_match_diagnostics({"reason": "weird"}) == {
        "reason": "no_response_templates", "examples": [], "truncated": False,
    }
    clean = normalize_match_diagnostics({
        "reason": "conditions_failed",
        "examples": [
            "junk",
            {
                "example_id": "12",
                "name": "T",
                "is_default": 1,
                "mode": "ANY",
                "reason": "conditions_failed",
                "failed": [
                    {"group": "HEADER", "key": "X-A", "operator": "equalTo",
                     "kind": "nope", "expected": "secret", "actual": "secret"},
                    "junk",
                ],
                "failed_truncated": "yes",
            },
        ],
        "truncated": 1,
    })
    assert clean["examples"][0]["example_id"] == 12
    assert clean["examples"][0]["mode"] == "any"
    assert clean["examples"][0]["is_default"] is True
    # 未知 kind 降级为 mismatch；expected/actual 永远不进入结构
    cond = clean["examples"][0]["failed"][0]
    assert cond == {
        "group": "headers", "key": "X-A", "operator": "equalTo",
        "kind": "mismatch",
    }
    assert "secret" not in json.dumps(clean, ensure_ascii=False)
    # 模板级 reason 不接受 no_response_templates（那是顶层结论）
    assert normalize_match_diagnostics({
        "reason": "conditions_failed",
        "examples": [{"reason": "no_response_templates"}],
    })["examples"] == []
    # 原始 examples 非空但全被丢弃（未知 reason / 手改脏值）：不能断言
    # 「一个模板都没有」，否则会误导用户去新建模板。
    assert normalize_match_diagnostics({
        "reason": "weird", "examples": [{"reason": "nope"}],
    })["reason"] == "conditions_failed"


def test_build_match_diagnostics_bounds_write_side_contract():
    """写侧就有界：读侧归一化也会截断，只测读侧会把写侧的截断洞掩盖掉。"""
    from app.services.match_diagnostics import (
        MATCH_DIAG_MAX_CONDITIONS,
        MATCH_DIAG_MAX_EXAMPLES,
        build_match_diagnostics,
    )

    failures = [
        {
            "example_id": i, "name": f"T{i}", "is_default": False,
            "mode": "all", "reason": "conditions_failed",
            "failed": [
                {"group": "query", "key": f"q{j}", "operator": "equalTo",
                 "kind": "missing"}
                for j in range(12)
            ],
            "failed_truncated": True,
        }
        for i in range(7)
    ]
    diag = build_match_diagnostics(failures)
    assert MATCH_DIAG_MAX_EXAMPLES == 5
    assert MATCH_DIAG_MAX_CONDITIONS == 6
    assert len(diag["examples"]) == 5
    assert diag["truncated"] is True
    assert all(len(ex["failed"]) == 6 for ex in diag["examples"])
    # 模板级 reason 只有两种；no_response_templates 是顶层结论，不进模板
    assert build_match_diagnostics(
        [{"reason": "no_response_templates", "failed": []}]
    )["examples"] == []


def test_public_mismatches_dedupes_and_drops_template_details():
    from app.services.match_diagnostics import public_mismatches

    diag = {
        "reason": "conditions_failed",
        "examples": [
            {"example_id": 1, "name": "A", "is_default": True, "mode": "all",
             "reason": "conditions_failed", "failed_truncated": False,
             "failed": [
                 {"group": "headers", "key": "X-A", "operator": "equalTo",
                  "kind": "missing", "missing_vars": ["vars.global.token"]},
             ]},
            {"example_id": 2, "name": "B", "is_default": False, "mode": "all",
             "reason": "conditions_failed", "failed_truncated": False,
             "failed": [
                 {"group": "headers", "key": "X-A", "operator": "equalTo",
                  "kind": "missing"},
             ]},
        ],
        "truncated": False,
    }
    out, truncated = public_mismatches(diag)
    assert out == [{
        "group": "headers", "key": "X-A", "operator": "equalTo",
        "kind": "missing",
    }]
    assert truncated is False
    # 模板名 / 默认标记 / 变量名只进日志，不进 406 响应
    dumped = json.dumps(out, ensure_ascii=False)
    assert "token" not in dumped and '"A"' not in dumped
    # 单模板条件被裁掉同样要告诉调用方「还有更多」
    _, cut = public_mismatches({
        "reason": "conditions_failed",
        "examples": [{
            "reason": "conditions_failed", "failed_truncated": True,
            "failed": [],
        }],
        "truncated": False,
    })
    assert cut is True


# ---------------------------------------------------------------------------
# 9. T2 边界：选择语义 / any / exists·absent / bad_expr / 脏库 / 上界 / 转义
# ---------------------------------------------------------------------------

class _Ex:
    """select_example 的最小模板桩（不落库，只测选择语义）。"""

    def __init__(
        self, id: int, name: str = "T", *, is_default: bool = False,
        mode: str = "all", headers: dict | None = None,
        query: dict | None = None,
    ):
        self.id = id
        self.name = name
        self.is_default = is_default
        self.match_mode = mode
        self.sort_order = 0
        self.created_at = None
        self.match_headers = headers or {}
        self.match_query = query or {}
        self.match_body = {}
        self.match_path_params = {}


def test_example_match_score_bounds_collected_failures():
    """采集上限 MAX+1：成功路径也会先采集再丢弃，不能为每次请求分配上千条。"""
    from app.services.match_diagnostics import MATCH_DIAG_MAX_CONDITIONS
    from app.services.mock_router import _example_match_score

    ex = _Ex(1, headers={f"X-{i}": "v" for i in range(20)})
    failed: list = []
    assert _example_match_score(ex, {}, {}, failed=failed) is None
    assert len(failed) == MATCH_DIAG_MAX_CONDITIONS + 1


def test_select_example_choice_is_unchanged_by_diagnostics():
    """诊断是纯旁路：带不带 diagnostics，选中的模板必须相同。"""
    from app.services.mock_router import select_example

    hit = _Ex(1, "Hit", headers={"X-Env": "vip"})
    miss = _Ex(2, "Miss", headers={"X-Env": "other"})
    fallback = _Ex(3, "Fallback", is_default=True)
    examples = [hit, miss, fallback]

    plain = select_example(examples, {"X-Env": "vip"}, {})
    diag: list = []
    traced = select_example(examples, {"X-Env": "vip"}, {}, diagnostics=diag)
    assert plain is hit and traced is hit
    # 只有失败的 Miss 进诊断；命中的 Hit 与兜底 Fallback 都不算失败
    assert [d["name"] for d in diag] == ["Miss"]
    assert diag[0]["failed"][0]["kind"] == "mismatch"


@pytest.mark.asyncio
async def test_406_any_mode_reports_every_unsatisfied_condition(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="AnyMode",
        is_default=False,
        match_mode="any",
        match_headers={"X-A": "1", "X-B": "2"},
        match_query={"need": {"operator": "exists"}},
        response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 406
    ex = (await _only_log(session)).match_diagnostics["examples"][0]
    assert ex["mode"] == "any"
    assert {(c["group"], c["key"], c["kind"]) for c in ex["failed"]} == {
        ("headers", "x-a", "missing"),
        ("headers", "x-b", "missing"),
        ("query", "need", "missing"),
    }
    text = describe_match_failure(
        (await _only_log(session)).match_diagnostics, False,
    )
    assert text is not None and "任一匹配条件都未满足" in text


@pytest.mark.asyncio
async def test_406_absent_operator_reports_unexpected(session):
    """absent 失败 = 字段存在，类别必须是 unexpected，不能说成 missing。"""
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="NoDebug",
        is_default=False,
        match_headers={"X-Debug": {"operator": "absent"}},
        response_body="{}",
    ))
    await session.commit()

    r = await _get(headers={"X-Debug": "1"})
    assert r.status_code == 406
    assert r.json()["mismatches"] == [{
        "group": "headers", "key": "x-debug", "operator": "absent",
        "kind": "unexpected",
    }]


@pytest.mark.asyncio
async def test_406_bad_expr_reports_kind_without_expression_text(session):
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id,
        name="BadExpr",
        is_default=False,
        match_query={
            "uid": {"operator": "equalTo", "value": "${request.query.id}"},
        },
        response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 406
    diag = (await _only_log(session)).match_diagnostics
    cond = diag["examples"][0]["failed"][0]
    assert cond["kind"] == "bad_expr"
    # 表达式原文（可能含密钥路径）不落库、不返回
    assert "request.query" not in json.dumps(diag, ensure_ascii=False)
    assert "request.query" not in json.dumps(r.json(), ensure_ascii=False)


def test_log_detail_degrades_dirty_match_diagnostics():
    """脏 JSON 只降级不 500：日志详情是排障最后一站。"""
    from datetime import datetime

    from app.schemas.log import LogDetail

    base = dict(
        id=1, project_id=None, api_id=None, example_id=None,
        request_method="GET", request_path="/mock/x", request_headers=None,
        request_query=None, request_body=None, response_status=406,
        response_headers=None, response_body=None, latency_ms=1,
        client_ip=None, matched_rule="not_matched",
        created_at=datetime(2026, 1, 1),
    )
    for dirty in ("not json", [1, 2], 42, {"examples": "x"}):
        detail = LogDetail.model_validate({**base, "match_diagnostics": dirty})
        assert detail.match_diagnostics in (
            None,
            {"reason": "no_response_templates", "examples": [], "truncated": False},
        )
    detail = LogDetail.model_validate({
        **base,
        "match_diagnostics": {
            "reason": "conditions_failed",
            "examples": ["junk", {"reason": "conditions_failed", "failed": "x"}],
        },
    })
    assert detail.match_diagnostics == {
        "reason": "conditions_failed",
        "examples": [{
            "example_id": None, "name": None, "is_default": False,
            "mode": "all", "reason": "conditions_failed",
            "failed": [], "failed_truncated": False,
        }],
        "truncated": False,
    }


def test_public_mismatches_bounds_at_ten_with_truncation_flag():
    from app.services.match_diagnostics import public_mismatches

    def make(n_examples: int, per: int) -> dict:
        return {
            "reason": "conditions_failed", "truncated": False,
            "examples": [
                {
                    "reason": "conditions_failed",
                    "failed": [
                        {"group": "query", "key": f"q{i}-{j}",
                         "operator": "equalTo", "kind": "missing"}
                        for j in range(per)
                    ],
                }
                for i in range(n_examples)
            ],
        }

    out, truncated = public_mismatches(make(2, 5))
    assert len(out) == 10 and truncated is False
    out, truncated = public_mismatches(make(3, 4))
    assert len(out) == 10 and truncated is True


def test_describe_match_failure_english_and_name_escaping():
    from app.services.match_diagnostics import (
        MATCH_DIAG_MAX_CONDITIONS, MATCH_DIAG_MAX_EXAMPLES,
    )

    assert MATCH_DIAG_MAX_EXAMPLES == 5
    assert MATCH_DIAG_MAX_CONDITIONS == 6
    diag = {
        "reason": "conditions_failed",
        "examples": [{
            "example_id": 1,
            "name": "T",
            "is_default": False,
            "mode": "all",
            "reason": "conditions_failed",
            "failed": [
                {"group": "headers", "key": "x-a", "operator": "equalTo",
                 "kind": "missing"},
                {"group": "query", "key": "uid", "operator": "equalTo",
                 "kind": "variable_undefined",
                 "missing_vars": ["vars.global.uid"]},
            ],
        }],
    }
    assert describe_match_failure(diag, True) == (
        'template "T" (#1): header x-a is missing; query parameter uid '
        "references undefined variable vars.global.uid."
    )

    evil = {
        "reason": "conditions_failed",
        "examples": [{
            "example_id": 7,
            "name": "[官方](https://evil.example) <b>`x`",
            "reason": "conditions_failed",
            "failed": [{"group": "headers", "key": "X-A",
                        "operator": "equalTo", "kind": "missing"}],
        }],
    }
    text = describe_match_failure(evil, False)
    assert text is not None and "https://evil.example" in text
    assert not ({"[", "]", "<", ">", "`"} & set(text))


# ---------------------------------------------------------------------------
# 10. 404 的各类场景：项目编码 / 方法 / 路径 / 引擎未选中
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_404_project_not_found_says_so(session):
    r = await _get("/mock/no-such-project/orders")
    assert r.status_code == 404
    body = r.json()
    assert body["error"] == "not_found_api"
    assert body["reason"] == "project_not_found"
    assert "allowed_methods" not in body

    diag = (await _only_log(session)).match_diagnostics
    assert diag["reason"] == "project_not_found"
    assert describe_match_failure(diag, False) == (
        "URL 里的项目编码不存在，请检查项目编码（不是项目名称）。"
    )
    assert describe_match_failure(diag, True).startswith(
        "The project code in the URL does not exist"
    )


@pytest.mark.asyncio
async def test_404_method_mismatch_lists_configured_methods(session):
    p = await _seed_project(session)
    await _add_api(session, p)  # GET /orders

    r = await _request("POST", "/mock/demo/orders", json={})
    assert r.status_code == 404
    body = r.json()
    assert body["reason"] == "method_not_matched"
    assert body["allowed_methods"] == ["GET"]
    # 既有消费者仍拿得到 error / suggestions
    assert body["error"] == "not_found_api"
    assert isinstance(body["suggestions"], list)

    diag = (await _only_log(session)).match_diagnostics
    text = describe_match_failure(diag, False)
    assert text is not None and "请求方法不匹配" in text and "GET" in text


@pytest.mark.asyncio
async def test_404_template_path_with_wrong_method(session):
    p = await _seed_project(session)
    await _add_api(
        session, p, path="/items/{id}", match_type="template",
    )
    r = await _request("POST", "/mock/demo/items/42", json={})
    assert r.status_code == 404
    assert r.json()["reason"] == "method_not_matched"
    assert r.json()["allowed_methods"] == ["GET"]


@pytest.mark.asyncio
async def test_404_path_not_matched(session):
    p = await _seed_project(session)
    await _add_api(session, p)  # GET /orders

    r = await _get("/mock/demo/other")
    assert r.status_code == 404
    body = r.json()
    assert body["reason"] == "path_not_matched"
    assert "allowed_methods" not in body
    assert describe_match_failure(
        (await _only_log(session)).match_diagnostics, False,
    ) == "该项目里没有匹配这个请求路径的接口。"


@pytest.mark.asyncio
async def test_ai_answer_explains_404_method_mismatch(session):
    from app.services.ai_assistant.log_diagnosis import diagnose_call_logs

    p = await _seed_project(session)
    u = (await session.execute(select(User))).scalars().first()
    await _add_api(session, p)
    r = await _request("POST", "/mock/demo/orders", json={})
    assert r.status_code == 404

    log = await _only_log(session)
    result = await diagnose_call_logs(
        session, u,
        text=f"日志 ID：{log.id} 为什么失败",
        args={"log_id": log.id},
        context=None,
        locale="zh-CN",
    )
    payload = result.payload
    assert payload["explicit_log"]["match_failure"] is not None
    assert "请求方法不匹配" in payload["direct_answer"]
    assert "GET" in payload["direct_answer"]
    answer = render_fact_answer(payload, "zh-CN")
    assert "请求方法不匹配" in answer


def test_normalize_api_lookup_diagnostics_bounds_methods():
    from app.services.match_diagnostics import (
        MAX_ALLOWED_METHODS,
        normalize_match_diagnostics,
        public_api_failure,
    )

    clean = normalize_match_diagnostics({
        "reason": "METHOD_NOT_MATCHED",
        "allowed_methods": [
            "get", "GET", 7, "<b>", "p" * 20,
        ] + [f"M{i}" for i in range(20)],
    })
    assert clean["reason"] == "method_not_matched"
    assert clean["allowed_methods"][0] == "GET"
    assert len(clean["allowed_methods"]) <= MAX_ALLOWED_METHODS
    assert "<b>" not in json.dumps(clean, ensure_ascii=False)
    assert all(
        isinstance(m, str) and m.isalpha() and m.isascii()
        for m in clean["allowed_methods"]
    )
    public = public_api_failure(clean)
    assert set(public) <= {"reason", "allowed_methods"}
    # 406 的模板诊断不会伪装成 404 原因
    assert public_api_failure({
        "reason": "conditions_failed", "examples": [],
    }) is None


def test_describe_path_match_failed_is_honest():
    """同方法路径存在但引擎未选中：给方向，不反过来说用户配错路径。"""
    from app.services.match_diagnostics import build_api_lookup_diagnostics

    diag = build_api_lookup_diagnostics("path_match_failed")
    text = describe_match_failure(diag, False)
    assert text is not None and "没有选中" in text and "正则" in text
    english = describe_match_failure(diag, True)
    assert english is not None and "did not select it" in english


def test_prompt_requires_concrete_reason_for_404_and_406():
    from app.services.ai_assistant.prompt import _SYSTEM_EN, _SYSTEM_ZH

    for rule in ("project_not_found", "method_not_matched",
                 "path_not_matched"):
        assert rule in _SYSTEM_ZH and rule in _SYSTEM_EN
    assert "match_failure" in _SYSTEM_ZH and "match_failure" in _SYSTEM_EN


def test_template_path_hit_is_linear_and_conservative():
    """404 诊断的模板路径匹配：分段线性比较，绝不在线外跑用户正则。"""
    from app.services.mock_router import _template_path_hit

    assert _template_path_hit("/items/{id}", "/items/42")
    assert _template_path_hit("/a/{x}/{y}", "/a/1/2")
    assert not _template_path_hit("/items/{id}", "/items")
    assert not _template_path_hit("/items/{id}", "/items/42/extra")
    # 混合段按前后缀线性比较（首版直接返回 False，会把方法不匹配误报成路径不匹配）
    assert _template_path_hit("/v{ver}/x", "/v1/x")
    assert _template_path_hit("/{name}.json", "/a.json")
    assert not _template_path_hit("/v{ver}/x", "/1/x")
    assert not _template_path_hit("/{name}.json", "/.json")
    # 相邻占位符无法线性区分 → None（上层据此报 path_not_evaluated）
    assert _template_path_hit("/{a}{b}{c}", "/" + "x" * 200) is None


@pytest.mark.asyncio
async def test_404_mixed_template_path_with_wrong_method(session):
    """`/v{ver}/users` 混合段也要认出来是「方法不对」，不能报路径不匹配。"""
    p = await _seed_project(session)
    await _add_api(session, p, path="/v{ver}/users", match_type="template")

    r = await _request("POST", "/mock/demo/v2/users", json={})
    assert r.status_code == 404
    body = r.json()
    assert body["reason"] == "method_not_matched"
    assert body["allowed_methods"] == ["GET"]


@pytest.mark.asyncio
async def test_404_adjacent_placeholder_path_not_evaluated(session):
    """相邻占位符无法线性比较：诚实说「无法确认」，不冒充路径不匹配。"""
    p = await _seed_project(session)
    await _add_api(session, p, path="/{a}{b}", match_type="template")

    r = await _request("POST", "/mock/demo/xy", json={})
    assert r.status_code == 404
    body = r.json()
    assert body["reason"] == "path_not_evaluated"
    assert "allowed_methods" not in body
    text = describe_match_failure(
        (await _only_log(session)).match_diagnostics, False,
    )
    assert text is not None and "无法" in text


@pytest.mark.asyncio
async def test_404_regex_path_not_evaluated(session):
    """正则接口不在未认证 404 路径上二次求值（ReDoS 面），原因必须是「无法确认」。"""
    p = await _seed_project(session)
    await _add_api(session, p, path="/r.*", match_type="regex")

    r = await _request("POST", "/mock/demo/rx", json={})
    assert r.status_code == 404
    assert r.json()["reason"] == "path_not_evaluated"


def test_api_lookup_failure_candidate_truncated_is_not_evaluated():
    """候选被 LIMIT 截断时，不能断言「项目里没有这个路径」。"""
    from app.services.mock_router import api_lookup_failure

    class _Api:
        def __init__(self, path: str, method: str, match_type: str = "exact"):
            self.path = path
            self.method = method
            self.match_type = match_type

    diag = api_lookup_failure(
        [_Api("/other", "GET")], "POST", "/orders", candidate_truncated=True,
    )
    assert diag["reason"] == "path_not_evaluated"
    # 未截断时同样的输入才是 path_not_matched
    assert api_lookup_failure(
        [_Api("/other", "GET")], "POST", "/orders",
    )["reason"] == "path_not_matched"


@pytest.mark.asyncio
async def test_successful_request_has_no_match_diagnostics(session):
    """成功路径不写诊断：列保持 NULL，日志详情不会被塞一块失败说明。"""
    p = await _seed_project(session)
    api = await _add_api(session, p)
    session.add(ApiExample(
        api_id=api.id, name="Open", is_default=False, response_body="{}",
    ))
    await session.commit()

    r = await _get()
    assert r.status_code == 200
    assert (await _only_log(session)).match_diagnostics is None


def test_fact_answer_names_failed_step_in_recent_anomalies():
    """无模型事实回答也要说清失败在哪个步骤，不只「前置步骤失败」。"""
    payload = {
        "direct_answer": "最近有 1 条异常。",
        "recent_anomalies": [{
            "at": "2026-11-17 10:00", "project": "p", "api": "a",
            "status": 500, "rule": "pre_steps_failed",
            "reason": "前置步骤失败",
            "failed_step": {"phase": "pre", "op_name": "查余额", "status": 0},
            "match_failure": None,
        }],
    }
    zh = render_fact_answer(payload, "zh-CN")
    assert "查余额" in zh and "前置步骤" in zh
    en = render_fact_answer(payload, "en-US")
    assert "查余额" in en and "Pre step" in en
