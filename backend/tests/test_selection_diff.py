"""Task 9：选区锚点 + 选区外变更检测。

契约（spec §4.4 / plan Task 9）：
- outside_changes(before, after, selection)：JSON 模板双侧 json.loads 后
  深比较（缩进/空格不算变更），选区按 before 中选中文本首次出现映射到
  JSON 路径；值摘要截 120 字符。非 JSON 用 difflib 行级 diff 排除选区行
  区间。选区文本在 before 中找不到 → [{"unlocated": True}]（诚实降级，
  前端不弹二次确认也不静默）。
- _c8_target_example 加 example_id 参数：target_example_id / 选区
  example_id 优先，非该接口的示例或不存在 → 回落默认示例（spec §4.4：
  多示例时 selection 必须带 example_id，C4 以它为准）。
- _template_action：selection 存在 → intent 附选区说明（text 截 2000）；
  diff 卡 payload 加 outside_changes。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assistant.runner as runner_mod
import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.main import app as _app  # noqa: F401  (ASGITransport 需要 app 装载路由)
from app.models.ai_config import AIConfig
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password
from app.services.ai_assistant.selection_diff import outside_changes
from app.services.secret_box import encrypt_secret

# B6-02 起 workbench 默认 v2_only：这两条 HTTP 用例走 V1 的
# _template_action（选区 diff 卡片），必须显式置回迁移前默认。
pytestmark = pytest.mark.pre_migration_v1("workbench")


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    """兜底 LLM 桩（Task 8 同款）：C4 分支之外的调用不被真实网络拖挂。"""
    async def fake_call(settings, messages):
        return "流式答案"
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    yield


# ---------------------------------------------------------------------------
# outside_changes：纯函数六用例（brief Step 1）
# ---------------------------------------------------------------------------

_JSON_BEFORE = json.dumps({
    "code": 0,
    "data": {"ok": True, "msg": "hello"},
    "trace": "abc",
}, ensure_ascii=False)
# 选区定位用：before 中首次出现 "hello" 的原文片段（含引号）
_SEL_TEXT = '"hello"'
# 选区外改 trace；选区内改 msg —— 期望检出 1 处（trace），msg 的改动在选区内不计
_JSON_AFTER = _JSON_BEFORE.replace('"hello"', '"你好"').replace('"abc"', '"xyz"')


def test_json_detects_outside_change():
    """选区内改 + 选区外同改 → 只检出选区外 1 处，带路径与前后值。"""
    out = outside_changes(_JSON_BEFORE, _JSON_AFTER, {
        "field": "response_template", "start": 1, "end": 8,
        "text": _SEL_TEXT,
    })
    assert len(out) == 1, out
    assert out[0]["path"] == "trace", out
    assert out[0]["before"] == "abc" and out[0]["after"] == "xyz"


def test_json_only_inside_selection_zero_changes():
    """仅选区内改 → 0 处选区外变更。"""
    after = _JSON_BEFORE.replace('"hello"', '"你好"')
    out = outside_changes(_JSON_BEFORE, after, {
        "field": "response_template", "start": 1, "end": 8,
        "text": _SEL_TEXT,
    })
    assert out == []


def test_json_indent_reordering_not_a_change():
    """缩进重排 / 键序不变值不变 → 结构深比较不算变更。

    before 用多行缩进样本（真实编辑器里的模板长这样）：文本口径会把
    每一行的缩进变化都当变更，结构比较必须一个不报。
    """
    before = json.dumps(json.loads(_JSON_BEFORE), indent=2, ensure_ascii=False)
    after = json.dumps(json.loads(_JSON_BEFORE), indent=4, ensure_ascii=False)
    out = outside_changes(before, after, {
        "field": "response_template", "start": 1, "end": 8,
        "text": _SEL_TEXT,
    })
    assert out == [], out


def test_html_line_diff_excludes_selection_lines():
    """非 JSON（HTML/文本）：行级 diff，选区行区间内的改动不计。"""
    before = "<html>\n<h1>标题</h1>\n<p>第一段</p>\n<p>第二段</p>\n</html>"
    after = "<html>\n<h1>新标题</h1>\n<p>第一段改</p>\n<p>第二段</p>\n</html>"
    # 选区 = 「<h1>标题</h1>」那一行（第 2 行，0 基 1）
    out = outside_changes(before, after, {
        "field": "response_template", "start": 7, "end": 22,
        "text": "<h1>标题</h1>",
    })
    assert len(out) == 1, out
    assert "第一段改" in json.dumps(out, ensure_ascii=False)


def test_selection_not_found_returns_unlocated():
    """选区文本在 before 中找不到 → [{"unlocated": True}]（诚实降级）。"""
    out = outside_changes(_JSON_BEFORE, _JSON_AFTER, {
        "field": "response_template", "start": 1, "end": 8,
        "text": "不存在的选区文本",
    })
    assert out == [{"unlocated": True}]


def test_invalid_json_falls_to_text_diff():
    """非法 JSON 双侧 → 文本 diff 路径（不抛异常）。"""
    before = "a: 1\nb: 2\nc: 3"
    after = "a: 1\nb: 22\nc: 3"
    out = outside_changes(before, after, None)
    assert len(out) == 1, out
    # None selection：全文都是「选区外」——所有差异都报出来
    assert out[0].get("unlocated") is not True


def test_none_selection_json_change_reported():
    """无选区（selection=None）：JSON 路径同样全量报差异（等价于全选区外）。"""
    out = outside_changes(_JSON_BEFORE, _JSON_AFTER, None)
    assert len(out) == 2, out  # msg 与 trace 两处都报（没有豁免区）
    paths = {item["path"] for item in out}
    assert paths == {"data.msg", "trace"}


# ---------------------------------------------------------------------------
# _c8_target_example example_id 参数（spec §4.4：多示例时以选区 example_id 为准）
# ---------------------------------------------------------------------------

async def _seed_user(session, username: str) -> User:
    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    session.add(AIConfig(
        name="sys", scope="system", base_url="http://ai.local/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
    ))
    await session.commit()
    await session.refresh(user)
    session.add(UserAIPermission(
        user_id=user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return user


async def _seed_api_two_examples(session, user: User, code: str):
    project = Project(code=code, name=code, owner_id=user.id, is_public=True)
    session.add(project)
    await session.commit()
    api = Api(project_id=project.id, method="GET", path="/orders", name="/orders")
    session.add(api)
    await session.commit()
    ex_default = ApiExample(
        api_id=api.id, name="默认", status_code=200,
        response_body=_JSON_BEFORE, is_default=True,
    )
    session.add(ex_default)
    ex_second = ApiExample(
        api_id=api.id, name="错误分支", status_code=200,
        response_body=json.dumps({"err": 1}), is_default=False,
    )
    session.add(ex_second)
    await session.commit()
    await session.refresh(ex_default)
    await session.refresh(ex_second)
    return project, api, ex_default, ex_second


async def test_c8_target_example_prefers_selection_example_id(session):
    """target_example_id 指到非默认示例 → 以它为准（不再回落默认）。"""
    user = await _seed_user(session, "sd1")
    project, api, ex_default, ex_second = await _seed_api_two_examples(session, user, "sd1-p")
    found = await runner_mod._c8_target_example(
        session, api.id, project.id, example_id=ex_second.id)
    assert found is not None
    assert found[1].id == ex_second.id


async def test_c8_target_example_wrong_example_falls_back_to_default(session):
    """example_id 不属于该接口（或不存在）→ 回落默认示例，不猜不炸。"""
    user = await _seed_user(session, "sd2")
    project, api, ex_default, _ex_second = await _seed_api_two_examples(session, user, "sd2-p")
    # 别家接口 + 挂在它下面的示例（FK 真实存在：simmock_api_examples.api_id）
    other_api = Api(project_id=project.id, method="POST", path="/others", name="/others")
    session.add(other_api)
    await session.commit()
    other = ApiExample(
        api_id=other_api.id, name="别家", status_code=200,
        response_body="{}", is_default=True,
    )
    session.add(other)
    await session.commit()
    await session.refresh(other)
    found = await runner_mod._c8_target_example(
        session, api.id, project.id, example_id=other.id)
    assert found is not None
    assert found[1].id == ex_default.id


# ---------------------------------------------------------------------------
# _template_action：selection → intent 说明 + diff 卡 outside_changes（HTTP 集成）
# ---------------------------------------------------------------------------

def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _post_stream(payload: dict, username: str) -> dict:
    async with AsyncClient(
        transport=ASGITransport(app=_app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/stream", json=payload,
            headers=_bearer(username),
        )
    assert response.status_code == 200, response.text[:500]
    body = (await response.aread()).decode()
    done = [line for line in body.splitlines()
            if line.startswith("data: ") and '"answer"' in line]
    return json.loads(done[-1].removeprefix("data: ")) if done else {}


async def test_stream_selection_reaches_intent_and_card(session, monkeypatch):
    """带 target + selection → intent 含选区说明；diff 卡带 outside_changes。"""
    user = await _seed_user(session, "sd3")
    project, api, ex_default, ex_second = await _seed_api_two_examples(
        session, user, "sd3-p")

    import app.services.ai_assistant.authorize as auth_mod
    async def _grant_true(*a, **k):
        return True
    monkeypatch.setattr(auth_mod, "check_grant", _grant_true)

    captured = {}

    async def fake_assist(session_, project_id_, *, intent, **kwargs):
        captured["intent"] = intent
        # 模型「生成」：改了选区内的 hello + 选区外的 trace（复现用户场景）
        return {"template": _JSON_AFTER, "explain": "x", "render_ok": True}

    monkeypatch.setattr(ai_assist_mod, "assist", fake_assist)
    data = await _post_stream({
        "message": "把选中区域的模板改成中文",
        "locale": "zh-CN",
        "context": {
            "project_id": project.id,
            "items": [{"client_id": "cA", "kind": "api", "id": api.id}],
            "selection": {
                "client_id": "cA", "field": "response_template",
                "start": 1, "end": 8, "text": _SEL_TEXT,
                "example_id": ex_default.id,
            },
        },
        "target_client_id": "cA",
    }, "sd3")
    action = data.get("action") or {}
    assert action.get("kind") == "diff", data
    # intent 注入实测：选区说明进了 prompt
    assert "选中" in captured["intent"], captured["intent"]
    assert _SEL_TEXT in captured["intent"]
    # 卡片带选区外变更检测结果：trace 的改动在选区外
    oc = action.get("outside_changes")
    assert isinstance(oc, list) and len(oc) == 1, oc
    assert oc[0]["path"] == "trace"


async def test_stream_selection_unlocated_marks_card(session, monkeypatch):
    """选区文本与生成前模板对不上 → 卡 outside_changes=[{unlocated:true}]。"""
    user = await _seed_user(session, "sd4")
    project, api, ex_default, ex_second = await _seed_api_two_examples(
        session, user, "sd4-p")

    import app.services.ai_assistant.authorize as auth_mod
    async def _grant_true(*a, **k):
        return True
    monkeypatch.setattr(auth_mod, "check_grant", _grant_true)

    async def fake_assist(session_, project_id_, *, intent, **kwargs):
        return {"template": _JSON_AFTER, "explain": "", "render_ok": True}

    monkeypatch.setattr(ai_assist_mod, "assist", fake_assist)
    data = await _post_stream({
        "message": "把选中的模板内容改一下",
        "locale": "zh-CN",
        "context": {
            "project_id": project.id,
            "items": [{"client_id": "cA", "kind": "api", "id": api.id}],
            "selection": {
                "client_id": "cA", "field": "response_template",
                "start": 1, "end": 8, "text": "选区漂移的文本",
            },
        },
        "target_client_id": "cA",
    }, "sd4")
    action = data.get("action") or {}
    assert action.get("kind") == "diff", data
    assert action.get("outside_changes") == [{"unlocated": True}]


async def test_stream_done_carries_plan_targets(session):
    """Task 10：SSE done 帧带 plan_targets/plan_context_usage 字段（空申报合法）。

    /stream 走 capabilities.Plan（无 targets 申报属性）；申报的真实来源是
    /v2/plan 响应（Task 7 顶层 plan dict）。本用例钉住：字段恒在、空列表
    语义 = 无申报，前端徽标空渲染不报错。
    """
    user = await _seed_user(session, "sd7")
    project, api, ex_default, ex_second = await _seed_api_two_examples(
        session, user, "sd7-p")
    data = await _post_stream({
        "message": "随便问问",
        "locale": "zh-CN",
        "context": {"project_id": project.id},
    }, "sd7")
    assert data.get("plan_targets") == [], data
    assert data.get("plan_context_usage") == [], data
