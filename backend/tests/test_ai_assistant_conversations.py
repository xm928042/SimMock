"""全局会话的归属隔离。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    # m1 的 AI 权限模型是 fail-closed（缺行=全关）；/v2/plan 在规划期就
    # 按权限裁剪步骤，所以正向用例必须显式授予 create。
    session.add(UserAIPermission(user_id=u.id, allow_create=True))
    await session.commit()
    return u


async def test_create_list_delete_own_conversation(session):
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "hello"}, headers=_bearer("alice"))
        assert r.status_code == 201
        cid = r.json()["id"]

        r = await c.get("/api/v1/ai/assistant/conversations", headers=_bearer("alice"))
        assert [x["id"] for x in r.json()] == [cid]

        r = await c.delete(f"/api/v1/ai/assistant/conversations/{cid}",
                           headers=_bearer("alice"))
        assert r.status_code == 204


async def test_cross_user_conversation_is_404(session):
    await _seed(session, "alice")
    await _seed(session, "bob")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "alice-only"}, headers=_bearer("alice"))
        cid = r.json()["id"]

        r = await c.get(f"/api/v1/ai/assistant/conversations/{cid}/messages",
                        headers=_bearer("bob"))
        assert r.status_code == 404

        r = await c.delete(f"/api/v1/ai/assistant/conversations/{cid}",
                           headers=_bearer("bob"))
        assert r.status_code == 404


async def _seed_config(session, *, name: str, default_all: bool = True) -> int:
    from app.services.secret_box import encrypt_secret

    row = AIConfig(
        name=name, scope="system", base_url="http://x", model="m1",
        api_key_enc=encrypt_secret("sk"), default_all=default_all,
        is_enabled=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row.id


async def test_rename_and_model_selection_round_trip(session):
    """0074 的会话级模型选择与重命名：改完必须回读得到，置 null 也要生效。"""
    await _seed(session, "alice")
    config_id = await _seed_config(session, name="shared")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "hello"}, headers=_bearer("alice"))
        cid = r.json()["id"]

        r = await c.patch(f"/api/v1/ai/assistant/conversations/{cid}",
                          json={"title": "renamed"}, headers=_bearer("alice"))
        assert r.status_code == 200
        assert r.json()["title"] == "renamed"

        r = await c.put(f"/api/v1/ai/assistant/conversations/{cid}/model",
                        json={"selected_config_id": config_id}, headers=_bearer("alice"))
        assert r.status_code == 200
        assert r.json()["selected_config_id"] == config_id

        r = await c.put(f"/api/v1/ai/assistant/conversations/{cid}/model",
                        json={"selected_config_id": None}, headers=_bearer("alice"))
        assert r.status_code == 200
        assert r.json()["selected_config_id"] is None


async def test_create_rejects_blank_title(session):
    """创建与重命名同一口径：全空白标题会让历史列表出现无法辨认的会话。"""
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        for title in ("   ", ""):
            r = await c.post("/api/v1/ai/assistant/conversations",
                             json={"title": title}, headers=_bearer("alice"))
            assert r.status_code == 400, (title, r.status_code, r.text)
            assert r.json()["message_key"] == "errors.ai.conversationTitleRequired"


async def test_v2_missing_task_returns_404_not_500(session):
    """任务不存在/不属于当前用户：run 与 grant 必须 404，而不是全局兜底 500。

    这两个入口的 owned_task 原在 try 之外，WorkflowError 会冒到全局处理器。
    """
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        for path in (
            "/api/v1/ai/assistant/v2/tasks/999999/run",
            "/api/v1/ai/assistant/v2/tasks/999999/steps/s1/grant",
        ):
            r = await c.post(path, headers=_bearer("alice"))
            assert r.status_code == 404, (path, r.status_code, r.text)
            assert r.json()["message_key"] == "errors.ai.workflowTaskNotFound"


async def _seed_task(session, user_id: int) -> int:
    from app.models.ai_workflow import AIWorkflowTask

    task = AIWorkflowTask(
        user_id=user_id, request_text="t", goal="g", plan_json={"steps": []},
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return task.id


async def test_v2_cross_owner_task_is_404(session):
    """存在但属于别人 → 与不存在同样 404，不能泄露任务存在性。

    覆盖全部动作端点，而不只是 run/grant：run/grant 有外层 owned_task 映射，
    helper 主要是给 cancel/approve/pause/resume/retry/clarifications 兜底；
    只测 run/grant 的话，helper 被改坏也测不出来（三审变异实测）。
    """
    alice = await _seed(session, "alice")
    await _seed(session, "bob")
    task_id = await _seed_task(session, alice.id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cases = [
            ("post", f"/v2/tasks/{task_id}/run", None),
            ("post", f"/v2/tasks/{task_id}/steps/s1/grant", None),
            ("post", f"/v2/tasks/{task_id}/cancel", None),
            ("post", f"/v2/tasks/{task_id}/steps/s1/approve", {"digest": "a" * 64}),
            ("post", f"/v2/tasks/{task_id}/pause", None),
            ("post", f"/v2/tasks/{task_id}/resume", None),
            ("post", f"/v2/tasks/{task_id}/steps/s1/retry", None),
            ("post", f"/v2/tasks/{task_id}/clarifications", {"answers": {}}),
        ]
        for method, path, body in cases:
            kwargs: dict = {"headers": _bearer("bob")}
            if body is not None:
                kwargs["json"] = body
            r = await getattr(c, method)(f"/api/v1/ai/assistant{path}", **kwargs)
            assert r.status_code == 404, (method, path, r.status_code, r.text)
            assert r.json()["message_key"] == "errors.ai.workflowTaskNotFound"


async def test_v2_missing_task_actions_are_404(session):
    """动作端点也要把 task_not_found 映射 404，而不是「当前任务无法…」400。"""
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        cases = [
            ("post", "/v2/tasks/999999/cancel", None),
            ("post", "/v2/tasks/999999/steps/s1/approve", {"digest": "a" * 64}),
            ("post", "/v2/tasks/999999/pause", None),
            ("post", "/v2/tasks/999999/resume", None),
            ("post", "/v2/tasks/999999/steps/s1/retry", None),
            # edit 先校验 plan 再查任务：空/非法 plan 的 400 是入参错误，
            # 与「任务不存在」无关，所以这里不放 /plan（否则测的是校验顺序）。
            ("post", "/v2/tasks/999999/clarifications", {"answers": {}}),
        ]
        for method, path, body in cases:
            kwargs: dict = {"headers": _bearer("alice")}
            if body is not None:
                kwargs["json"] = body
            r = await getattr(c, method)(f"/api/v1/ai/assistant{path}", **kwargs)
            assert r.status_code == 404, (method, path, r.status_code, r.text)
            assert r.json()["message_key"] == "errors.ai.workflowTaskNotFound"


async def test_rename_rejects_blank_title(session):
    """全空白标题 strip 后为空：列表里会出现无法辨认的无名会话。"""
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "hello"}, headers=_bearer("alice"))
        cid = r.json()["id"]
        r = await c.patch(f"/api/v1/ai/assistant/conversations/{cid}",
                          json={"title": "   "}, headers=_bearer("alice"))
        assert r.status_code == 400


async def test_conversation_model_rejects_unavailable_config(session):
    """未开放个人使用/禁用的系统配置不能被会话选中。"""
    await _seed(session, "alice")
    config_id = await _seed_config(session, name="admin-only", default_all=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "hello"}, headers=_bearer("alice"))
        cid = r.json()["id"]
        r = await c.put(f"/api/v1/ai/assistant/conversations/{cid}/model",
                        json={"selected_config_id": config_id}, headers=_bearer("alice"))
        assert r.status_code == 400


_ZERO_STEPS_PLAN = """{
  "plan_version": "2",
  "goal": "Answer a question",
  "summary": "No tool is needed.",
  "steps": [],
  "clarifications": []
}"""

_ONE_STEP_PLAN = """{
  "plan_version": "2",
  "goal": "Create a project",
  "summary": "Create one project.",
  "steps": [{
    "step_id": "make_project", "tool": "project.create",
    "title": "Create project",
    "input": {"name": "utc-probe", "code": "utc-probe"},
    "depends_on": []
  }],
  "clarifications": []
}"""


@pytest.fixture
def pinned_local_tz(monkeypatch):
    """把进程本地时区钉到 Asia/Shanghai。

    naive ``datetime.now()`` 的 +8 平移只有在非 UTC 主机上才看得见；
    默认 UTC 的 CI/容器里该变异会全绿，所以测试自己钉时区。
    """
    import os
    import time

    original = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    if hasattr(time, "tzset"):
        time.tzset()
    yield
    if original is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", original)
    if hasattr(time, "tzset"):
        time.tzset()


@pytest.mark.parametrize(
    ("plan_output", "message", "has_task"),
    [
        (_ZERO_STEPS_PLAN, "什么是响应模板？", False),
        (_ONE_STEP_PLAN, "创建一个项目 utc-probe", True),
    ],
    ids=["zero-step-bypass", "persisted-task"],
)
async def test_plan_updates_conversation_time_in_utc(
    session, monkeypatch, pinned_local_tz, plan_output, message, has_task,
):
    """两处 /v2/plan 的 updated_at 必须写 UTC，列表序列化成 Z。

    写 naive ``datetime.now()`` 时，UTCDateTime 会把服务器本地墙钟当成
    UTC 存库，Asia/Shanghai 下立即变成 +8 小时未来时间；这里用真实时刻
    窗口把这种平移钉红。零步旁路与正常落任务两条路径都要覆盖。
    """
    await _seed(session, "utc1")
    await _seed_config(session, name="utc-cfg")

    async def fake_llm(settings, messages):
        return plan_output

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    before = datetime.now(timezone.utc)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": message, "locale": "zh-CN"},
            headers=_bearer("utc1"),
        )
        assert response.status_code == 200, response.text[:500]
        body = response.json()
        assert (body["task"] is not None) is has_task
        conversation_id = body["conversation_id"]
        listed = await client.get(
            "/api/v1/ai/assistant/conversations",
            headers=_bearer("utc1"),
        )
    after = datetime.now(timezone.utc)

    assert listed.status_code == 200, listed.text[:500]
    rows = listed.json()
    assert [row["id"] for row in rows] == [conversation_id]
    raw = rows[0]["updated_at"]
    assert raw.endswith("Z"), f"会话列表时间必须以 UTC 的 Z 结尾，得到 {raw!r}"
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0), raw
    assert before - timedelta(seconds=5) <= parsed <= after + timedelta(seconds=5), (
        f"updated_at 被时区平移了：before={before.isoformat()} "
        f"parsed={parsed.isoformat()} after={after.isoformat()}"
    )


@pytest.mark.parametrize(
    ("plan_output", "has_task"),
    [
        (_ZERO_STEPS_PLAN, False),
        (_ONE_STEP_PLAN, True),
    ],
    ids=["zero-step-bypass", "persisted-task"],
)
async def test_plan_refreshes_existing_conversation_time_in_utc(
    session, monkeypatch, pinned_local_tz, plan_output, has_task,
):
    """复用旧会话时必须刷新 updated_at；只建新会话的用例抓不到删掉写入行。"""
    from app.models.ai_conversation import AIConversation

    await _seed(session, "utc-refresh")
    await _seed_config(session, name="utc-refresh-cfg")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        created = await client.post(
            "/api/v1/ai/assistant/conversations",
            json={"title": "old"},
            headers=_bearer("utc-refresh"),
        )
        assert created.status_code == 201, created.text[:500]
        conversation_id = created.json()["id"]
    row = await session.get(AIConversation, conversation_id)
    old = datetime.now(timezone.utc) - timedelta(days=1)
    row.updated_at = old
    await session.commit()

    async def fake_llm(settings, messages):
        return plan_output

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    before = datetime.now(timezone.utc)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "创建一个项目 utc-refresh",
                "locale": "zh-CN",
                "conversation_id": conversation_id,
            },
            headers=_bearer("utc-refresh"),
        )
        assert response.status_code == 200, response.text[:500]
        assert (response.json()["task"] is not None) is has_task
        listed = await client.get(
            "/api/v1/ai/assistant/conversations",
            headers=_bearer("utc-refresh"),
        )
    after = datetime.now(timezone.utc)

    assert listed.status_code == 200, listed.text[:500]
    raw = next(
        item["updated_at"] for item in listed.json()
        if item["id"] == conversation_id
    )
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0), raw
    assert before - timedelta(seconds=5) <= parsed <= after + timedelta(seconds=5), (
        f"updated_at 未刷新：old={old.isoformat()} parsed={parsed.isoformat()}"
    )
