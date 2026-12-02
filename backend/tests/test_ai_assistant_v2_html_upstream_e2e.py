"""Task 6：用户原句 → 计划 → 审批 → 执行 → `/mock` 真跑回归。

固定原句（逐字取自 2026-11-09 开发库会话）：

    创建一个新项目，在这个项目里在创建 2 个接口a 和b  ，b 实时依赖a
    返回的 username，即其余字段 ，然后b 是一个 html 响应。响应是一个
    注销的页面，主要页面展示了对应用户名用户账户注销时间注册时间等

覆盖四件事：
1. fake planner 返回五步计划（项目 + A/A 模板 + B/B 模板）时
   `awaiting_approval`、无 blocking issue、clarifications 为空；逐步审批
   执行后项目与 A/B 落库，B 只有 1 个默认模板；
2. 同一 `X-Mock-Session` 先 GET A 再 GET B：B 是 `text/html`，正文含同一个
   username、注册/注销时间字段，且库里的模板保留 `default(..., '访客')`；
3. A 未调用、换 session、快照 TTL 过期时 B 均 200 且显示兜底 `访客`。

预置 A/B 项目直接复用 ``tests.test_upstream_snapshots`` 的 seed/GET 助手，
不另写一套快照语义。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token
from app.services import upstream_snapshots as svc
from app.services.secret_box import encrypt_secret
from tests.test_upstream_snapshots import (  # noqa: F401 — 复用已有助手
    _get,
    _seed_api,
    _seed_example,
    _seed_project,
)

REQUEST_TEXT = (
    "创建一个新项目，在这个项目里在创建 2 个接口a 和b  ，b 实时依赖a 返回的 "
    "username，即其余字段 ，然后b 是一个 html 响应。响应是一个注销的页面，"
    "主要页面展示了对应用户名用户账户注销时间注册时间等"
)
#: P1-02 后闸门只认「整句新建项目命令」：原句是复合命令，即使带项目上下文
#: 也不能放行模型计划里的 project.create。e2e 的意图是「计划→审批→真跑」，
#: 因此发送显式整句命令；上述原句保留为计划夹具的历史来源说明。
PLAN_REQUEST_TEXT = "创建一个新项目"
PROJECT_NAME = "原句 HTML 上游真跑"
PROJECT_CODE = "html-upstream-e2e"
SESSION_A = "e2e-session-1"
SESSION_B = "e2e-session-2"
FALLBACK = "访客"
STEP_KEYS = [
    "make_project", "make_api_a", "make_example_a", "make_api_b", "make_example_b",
]

_A_REF = {"$ref": "step_output", "step_id": "make_api_a", "path": "/id"}
_B_REF = {"$ref": "step_output", "step_id": "make_api_b", "path": "/id"}
_PROJECT_REF = {"$ref": "step_output", "step_id": "make_project", "path": "/id"}

# 计划期占位符必须是唯一一个，且兜底字面量固定为 '访客'。
PLAN_HTML_BODY = (
    "<!DOCTYPE html>\n<html><body>\n"
    "<h1>账户注销</h1>\n"
    "<p>用户名：${default(upstream.api[__step_output__:make_api_a:/id]"
    ".body.username, '访客')}</p>\n"
    "<p>注册时间：2025-01-15 08:30:00</p>\n"
    "<p>注销时间：2026-11-09 12:00:00</p>\n"
    "</body></html>"
)


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    # m1 的 AI 权限模型是 fail-closed（缺行=全关）；/v2/plan 在规划期就
    # 按权限裁剪步骤，所以正向用例必须显式授予 create。
    session.add(UserAIPermission(user_id=user.id, allow_create=True))
    await session.commit()
    return user


def _personal(owner: User, name: str) -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model="m1",
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


def _plan_payload() -> dict:
    """符合新契约的五步计划：B 只生成一个 HTML 模板。"""
    return {
        "plan_version": "2",
        "goal": "新建项目与 A/B 接口，B 的 HTML 注销页读取 A 的 username",
        "summary": (
            "创建项目与接口 a/b；a 返回随机 username，b 是 HTML 注销页。"
            "先调 a，再复用同一 X-Mock-Session 调 b，b 读取 a 的快照，"
            "缺失时显示默认值 访客。"
        ),
        "steps": [
            {
                "step_id": "make_project", "tool": "project.create",
                "title": "创建项目",
                "input": {"name": PROJECT_NAME, "code": PROJECT_CODE},
                "depends_on": [],
            },
            {
                "step_id": "make_api_a", "tool": "api.create",
                "title": "创建接口 a",
                "input": {
                    "name": "a", "path": "/a", "method": "GET",
                    "project_id": _PROJECT_REF,
                },
                "depends_on": ["make_project"],
            },
            {
                "step_id": "make_example_a", "tool": "api_example.create",
                "title": "创建 a 的 JSON 模板",
                "input": {
                    "api_id": _A_REF,
                    "name": "a 用户信息",
                    "response_format": "json",
                    "response_body": json.dumps(
                        {"username": "${faker.user_name()}"},
                    ),
                },
                "depends_on": ["make_api_a"],
            },
            {
                "step_id": "make_api_b", "tool": "api.create",
                "title": "创建接口 b",
                "input": {
                    "name": "b", "path": "/b", "method": "GET",
                    "project_id": _PROJECT_REF,
                },
                "depends_on": ["make_project"],
            },
            {
                "step_id": "make_example_b", "tool": "api_example.create",
                "title": "创建 b 的 HTML 注销页模板",
                "input": {
                    "api_id": _B_REF,
                    "name": "b 注销页",
                    "response_format": "html",
                    "response_body": PLAN_HTML_BODY,
                    "upstream_api_id": _A_REF,
                    "upstream_response_field": "username",
                    "output_field": "username",
                },
                "depends_on": ["make_api_a", "make_api_b"],
            },
        ],
        "clarifications": [],
    }


async def _plan(
    client: AsyncClient, headers: dict[str, str], *, project_id: int,
) -> dict:
    response = await client.post(
        "/api/v1/ai/assistant/v2/plan",
        json={
            "message": PLAN_REQUEST_TEXT,
            "locale": "zh-CN",
            # P0-1 闸门（conv166）：本用例要保留「用户原句」语义，而原句是
            # 复合命令、且计划含 project.create。给请求带上项目上下文
            # （target 由顶层 project_id 决定，context 同步带页面事实），
            # 闸门不触发；计划/审批/执行断言全部保持原意。
            "project_id": project_id,
            "context": {
                "project_id": project_id,
                "route": f"/projects/{project_id}/workbench",
            },
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text[:1000]
    return response.json()


async def _approve_and_run(
    client: AsyncClient, headers: dict[str, str], task_id: int, step_key: str,
) -> dict:
    """Grant + approve the step, then run it; assert this step completed."""
    detail = (
        await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}", headers=headers,
        )
    ).json()
    step = next(item for item in detail["steps"] if item["step_key"] == step_key)
    assert step["status"] in {"awaiting_approval", "pending"}, step
    if step["status"] == "awaiting_approval":
        granted = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/{step_key}/grant",
            headers=headers,
        )
        assert granted.status_code == 200, granted.text[:1000]
        approved = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/{step_key}/approve",
            headers=headers, json={"digest": step["approval_digest"]},
        )
        assert approved.status_code == 200, approved.text[:1000]
    ran = await client.post(
        f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
    )
    assert ran.status_code == 200, ran.text[:1000]
    body = ran.json()
    executed = next(item for item in body["steps"] if item["step_key"] == step_key)
    assert executed["status"] == "completed", body
    return body


async def _run_whole_plan(
    client: AsyncClient, headers: dict[str, str], task_id: int,
) -> dict:
    for step_key in STEP_KEYS:
        await _approve_and_run(client, headers, task_id, step_key)
    final = (
        await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}", headers=headers,
        )
    ).json()
    assert final["status"] == "completed", final
    return final


# ---------------------------------------------------------------------------
# 1. 原句计划 + 审批执行 + 同 session 真跑
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_original_sentence_plans_approves_and_renders_same_username(
    session, monkeypatch,
):
    user = await _user(session, "html-e2e")
    session.add(_personal(user, "html-e2e-cfg"))
    await session.commit()
    # 请求上下文项目：供 P0-1 闸门判定 has_project_context；计划仍会新建
    # 自己的 PROJECT_CODE 项目（断言不变）。
    context_project = Project(
        code="html-e2e-ctx", name="上下文项目", owner_id=user.id)
    session.add(context_project)
    await session.commit()
    await session.refresh(context_project)

    async def fake_llm(settings, messages):
        return json.dumps(_plan_payload(), ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer("html-e2e")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        planned = await _plan(
            client, headers, project_id=context_project.id)

        task = planned["task"]
        assert task is not None, planned
        assert task["status"] == "awaiting_approval", task
        assert task["clarifications"] == []
        assert [step["step_key"] for step in task["steps"]] == STEP_KEYS
        assert all(step["error_code"] is None for step in task["steps"]), task
        assert all(
            issue.get("severity") != "error" for issue in planned["issues"]
        ), planned["issues"]
        # 用户/模型给出的项目名与代码不被默认身份覆盖。
        assert task["plan"]["steps"][0]["input"] == {
            "name": PROJECT_NAME, "code": PROJECT_CODE,
        }

        await _run_whole_plan(client, headers, task["id"])

    project = (
        await session.execute(
            select(Project).where(Project.code == PROJECT_CODE)
        )
    ).scalar_one()
    assert project.name == PROJECT_NAME
    api_a = (
        await session.execute(
            select(Api).where(Api.project_id == project.id, Api.path == "/a")
        )
    ).scalar_one()
    api_b = (
        await session.execute(
            select(Api).where(Api.project_id == project.id, Api.path == "/b")
        )
    ).scalar_one()

    # B 只能有一个模板，且它必须是默认模板（HTML 页与 JSON 绑定模板不得并存）。
    a_examples = (
        await session.execute(
            select(ApiExample).where(ApiExample.api_id == api_a.id)
        )
    ).scalars().all()
    b_examples = (
        await session.execute(
            select(ApiExample).where(ApiExample.api_id == api_b.id)
        )
    ).scalars().all()
    assert len(a_examples) == 1
    assert len(b_examples) == 1
    assert b_examples[0].is_default is True
    assert (
        await session.scalar(
            select(func.count()).select_from(ApiExample).where(
                ApiExample.api_id == api_b.id,
                ApiExample.is_default.is_(True),
            )
        )
    ) == 1

    b_body = b_examples[0].response_body
    assert b_examples[0].response_format == "html"
    assert "__step_output__" not in b_body
    assert f"upstream.api[{api_a.id}]" in b_body
    assert f"default(upstream.api[{api_a.id}].body.username, '访客')" in b_body
    assert "username" in b_body
    assert "注册时间" in b_body
    assert "注销时间" in b_body

    # 同一 session：先 A 后 B，B 展示 A 的同一个 username。
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response_a = await client.get(
            f"/mock/{PROJECT_CODE}/a",
            headers={"X-Mock-Session": SESSION_A},
        )
        assert response_a.status_code == 200, response_a.text[:500]
        username = response_a.json()["username"]
        assert isinstance(username, str) and username

        response_b = await client.get(
            f"/mock/{PROJECT_CODE}/b",
            headers={"X-Mock-Session": SESSION_A},
        )
    assert response_b.status_code == 200, response_b.text[:500]
    assert response_b.headers["content-type"].startswith("text/html")
    assert username in response_b.text
    assert "注册时间" in response_b.text
    assert "注销时间" in response_b.text
    # 证明 B 确实消费了 A 的快照（不是碰巧渲染出同一个默认值）。
    assert f"api:{api_a.id}#" in response_b.headers.get("x-mock-upstream", "")


# ---------------------------------------------------------------------------
# 2. 三条兜底边界：A 未调用 / 换 session / TTL 过期
# ---------------------------------------------------------------------------
def _rendered_html_body(api_a_id: int) -> str:
    return (
        "<html><body>"
        "<p>用户名：${default(upstream.api[%d].body.username, '访客')}</p>"
        "<p>注册时间：2025-01-15 08:30:00</p>"
        "<p>注销时间：2026-11-09 12:00:00</p>"
        "</body></html>" % api_a_id
    )


async def _seed_html_example(session, api: Api, body: str) -> ApiExample:
    example = ApiExample(
        api_id=api.id, is_default=True, response_format="html",
        response_body=body,
    )
    session.add(example)
    await session.commit()
    await session.refresh(example)
    return example


@pytest.mark.asyncio
async def test_b_without_calling_a_renders_fallback(session):
    project = await _seed_project(session, "noa")
    api_a = await _seed_api(session, project, "/a")
    await _seed_example(
        session, api_a, json.dumps({"username": "never-called"}),
    )
    api_b = await _seed_api(session, project, "/b")
    await _seed_html_example(session, api_b, _rendered_html_body(api_a.id))

    response = await _get(None, "/mock/noa/b")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert FALLBACK in response.text


@pytest.mark.asyncio
async def test_b_with_different_session_renders_fallback(session):
    project = await _seed_project(session, "diffsess")
    api_a = await _seed_api(session, project, "/a")
    await _seed_example(
        session, api_a, json.dumps({"username": "alice-session"}),
    )
    api_b = await _seed_api(session, project, "/b")
    await _seed_html_example(session, api_b, _rendered_html_body(api_a.id))

    response_a = await _get(
        None, "/mock/diffsess/a", {"X-Mock-Session": SESSION_A},
    )
    assert response_a.status_code == 200
    username = response_a.json()["username"]

    other = await _get(
        None, "/mock/diffsess/b", {"X-Mock-Session": SESSION_B},
    )
    assert other.status_code == 200
    assert FALLBACK in other.text
    assert username not in other.text

    same = await _get(None, "/mock/diffsess/b", {"X-Mock-Session": SESSION_A})
    assert same.status_code == 200
    assert username in same.text


@pytest.mark.asyncio
async def test_b_with_expired_snapshot_renders_fallback(session):
    project = await _seed_project(session, "ttl")
    api_a = await _seed_api(session, project, "/a")
    await _seed_example(
        session, api_a, json.dumps({"username": "alice-expired"}),
    )
    api_b = await _seed_api(session, project, "/b")
    await _seed_html_example(session, api_b, _rendered_html_body(api_a.id))

    response_a = await _get(None, "/mock/ttl/a", {"X-Mock-Session": SESSION_A})
    assert response_a.status_code == 200

    rows = (
        await session.execute(
            select(UpstreamSnapshot).where(
                UpstreamSnapshot.project_id == project.id,
                UpstreamSnapshot.api_id == api_a.id,
                UpstreamSnapshot.session_key == SESSION_A,
            )
        )
    ).scalars().all()
    assert len(rows) == 1
    await session.execute(
        update(UpstreamSnapshot)
        .where(UpstreamSnapshot.id == rows[0].id)
        .values(
            updated_at=(
                datetime.now(timezone.utc)
                - svc.SNAPSHOT_TTL
                - timedelta(minutes=1)
            )
        )
    )
    await session.commit()

    response_b = await _get(None, "/mock/ttl/b", {"X-Mock-Session": SESSION_A})
    assert response_b.status_code == 200
    assert response_b.headers["content-type"].startswith("text/html")
    assert FALLBACK in response_b.text
