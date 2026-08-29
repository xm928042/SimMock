"""AI 模板助手测试（LLM 全程 mock，不依赖网络）。

核心验证的是「生成 → 本地试运行 → 失败回喂修复」闭环本身：
1. 未配置 AI 时明确 400
2. 一次生成即渲染通过 → attempts=1
3. 第一次用了错误语法（$cases 对象写法）→ 本地校验失败 → 回喂错误信息 →
   第二次修正 → render_ok=true，attempts=2
4. validate_template 的真渲染校验（undefined / json_parse / 通过）
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assist as ai_mod
from app.config import get_settings
from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assist import validate_template


@pytest.fixture
def ai_env(monkeypatch):
    monkeypatch.setenv("MOCKAPI_AI_BASE_URL", "http://fake-ai.local/v1")
    monkeypatch.setenv("MOCKAPI_AI_API_KEY", "test-key")
    monkeypatch.setenv("MOCKAPI_AI_MODEL", "fake-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, code: str = "aidemo"):
    u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


CONTEXT = {
    "method": "POST",
    "path": "/orders",
    "query": {"plan": "pro"},
    "headers": {"X-Vip": "true"},
    "body": {"user": {"id": "u-1", "vip": True}, "amount": 99},
}


def test_validate_template_true_render():
    tpl = json.dumps(
        {
            "echo": "${request.json.user.id}",
            "limit": {
                "$switch": [
                    {"$if": "request.query.plan == 'pro'", "$then": 100},
                    {"$else": 0},
                ]
            },
        }
    )
    ok, out, err = validate_template(tpl, "json", CONTEXT)
    assert ok, err
    assert json.loads(out)["limit"] == 100


def test_validate_template_undefined_var():
    ok, out, err = validate_template('{"x": "${no_such_var}"}', "json", CONTEXT)
    assert not ok
    assert "undefined_variable" in (err or "")


def test_validate_template_not_json():
    ok, out, err = validate_template("just text", "json", CONTEXT)
    assert not ok
    assert "JSON" in (err or "")


async def test_ai_disabled_returns_400(session):
    _, p = await _seed(session, "aioff")
    get_settings.cache_clear()  # 确保未配置 AI
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "返回订单列表"},
        )
    assert r.status_code == 400
    assert "AI 助手未启用" in r.text


async def test_ai_assist_good_first_attempt(session, ai_env, monkeypatch):
    _, p = await _seed(session, "aiok")
    calls = []

    async def fake_llm(messages):
        calls.append(messages)
        template = json.dumps(
            {
                "order_id": "${request.json.user.id}",
                "vip_price": "${request.json.amount * 8}",
                "plan": "${request.query.plan}",
            }
        )
        return json.dumps(
            {"template": template, "explain": "回显请求字段并按 8 折计价"}
        )

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "回显订单用户与价格", "mode": "json", "context": CONTEXT},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["render_ok"] is True
    assert body["attempts"] == 1
    assert json.loads(body["sample_output"])["order_id"] == "u-1"
    assert len(calls) == 1


async def test_ai_assist_repairs_after_render_failure(session, ai_env, monkeypatch):
    """第一次生成错误语法（$cases），本地渲染失败后回喂，第二次修正。"""
    _, p = await _seed(session, "aifix")
    replies = [
        # 第一轮：AI 常见的错误写法（$cases 对象语法）
        json.dumps(
            {
                "template": json.dumps(
                    {
                        "$switch": "${request.query.plan}",
                        "$cases": {"pro": {"limit": 100}},
                    }
                ),
                "explain": "错误示范",
            }
        ),
        # 第二轮：修正为平台数组分支语法
        json.dumps(
            {
                "template": json.dumps(
                    {
                        "$switch": [
                            {
                                "$if": "request.query.plan == 'pro'",
                                "$then": {"limit": 100},
                            },
                            {"$else": {"limit": 0}},
                        ]
                    }
                ),
                "explain": "已修正",
            }
        ),
    ]

    async def fake_llm(messages):
        return replies.pop(0)

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "按 plan 返回限额", "mode": "json", "context": CONTEXT},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["render_ok"] is True, body
    assert body["attempts"] == 2
    assert json.loads(body["sample_output"])["limit"] == 100


async def test_ai_assist_reports_failure_after_max_attempts(session, ai_env, monkeypatch):
    """模型始终产出错误模板：不得假装成功，诚实返回 render_ok=false。"""
    _, p = await _seed(session, "aibad")

    async def fake_llm(messages):
        return json.dumps(
            {"template": "{not valid json", "explain": "坏模板"}
        )

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "任意", "mode": "json", "context": CONTEXT, "max_attempts": 2},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["render_ok"] is False
    assert body["attempts"] == 2
    assert body["error"]


async def test_ai_status_endpoint(session, ai_env):
    _, p = await _seed(session, "aistatus")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/ai/status", headers=_bearer("alice")
        )
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert "key" not in body
    assert "api_key" not in body


def test_system_prompt_teaches_engine_truth():
    """AI 系统提示必须教"引擎真实语法"且来自平台元数据（防 AI 教错语法）。"""
    prompt = ai_mod.build_system_prompt()
    assert '"$switch": [' in prompt or "$switch：值必须是**数组**" in prompt
    assert "$cases" not in prompt.replace("不要用 $cases/$default 对象写法", "")
    assert "不要包" in prompt  # $if 不包 ${} 的教学
    # 函数目录来自 manual.py 元数据（uuid_v4 是真实注册名）
    assert "uuid_v4" in prompt
    assert "http_get" in prompt


def test_validate_template_placeholder_wrapper_gets_flagged():
    """AI 生成 $if 包 ${} 的模板时本地校验必须失败（这正是要拦的漂移）。"""
    ok, _, err = validate_template(
        json.dumps({"a": {"$if": "${x == 1}", "$then": 1}}), "json", {"query": {}}
    )
    assert not ok
