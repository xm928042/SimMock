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
from sqlalchemy import select

import app.services.ai_assist as ai_mod
from app.config import get_settings
from app.db import engine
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


async def _seed(session, code: str = "aidemo", username: str = "alice"):
    u = User(username=username, password_hash=hash_password("p"), is_admin=True)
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
    assert "AI 助手未启用" in r.text and "数据银行" in r.text


async def test_ai_assist_good_first_attempt(session, ai_env, monkeypatch):
    _, p = await _seed(session, "aiok")
    calls = []

    async def fake_llm(settings, messages):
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

    async def fake_llm(settings, messages):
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

    async def fake_llm(settings, messages):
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


# ---------------------------------------------------------------------------
# 数据银行：AI 配置 CRUD / 激活切换 / 解析优先级
# ---------------------------------------------------------------------------

from app.models.ai_config import AIConfig
from app.services.ai_assist import resolve_ai_settings
from app.services.secret_box import encrypt_secret
from app.services.secret_box import decrypt_secret


async def test_ai_config_crud_and_key_never_leaks(session):
    """admin 建 public 配置：key 加密落库、列表不回显、激活同维度唯一。"""
    _, p = await _seed(session, "aimkt")  # alice is_admin=True
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            "/api/v1/ai-configs",
            headers=_bearer("alice"),
            json={
                "name": "DeepSeek 主力",
                "scope": "public",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-super-secret",
                "model": "deepseek-chat",
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["is_active"] is True
        assert body["has_key"] is True
        assert "sk-super-secret" not in r.text
        assert "api_key_enc" not in r.text

        cfg_id = body["id"]
        # 再建一个不激活的，然后激活它 → 旧激活自动让位
        r2 = await c.post(
            "/api/v1/ai-configs",
            headers=_bearer("alice"),
            json={
                "name": "备用",
                "scope": "public",
                "base_url": "https://bak.example/v1",
                "api_key": "sk-bak",
                "model": "bak-model",
                "activate": False,
            },
        )
        cfg2 = r2.json()
        assert cfg2["is_active"] is False
        r_act = await c.post(
            f"/api/v1/ai-configs/{cfg2['id']}/activate", headers=_bearer("alice")
        )
        assert r_act.status_code == 200
        assert r_act.json()["is_active"] is True
        r_first = await c.get("/api/v1/ai-configs", headers=_bearer("alice"))
        states = {c["id"]: c["is_active"] for c in r_first.json()}
        assert states[cfg_id] is False and states[cfg2["id"]] is True

        # key 落库为密文
        rows = (await session.execute(select(AIConfig))).scalars().all()
        assert all(decrypt_secret(c.api_key_enc) for c in rows)
        assert all(c.api_key_enc != "sk-super-secret" for c in rows if "super" not in c.api_key_enc)


async def test_ai_config_public_requires_admin(session):
    """非管理员不能创建公共配置（key 是计费凭据）。"""
    u, p = await _seed(session, "aimkt2")
    # 把 alice 降为普通用户
    u.is_admin = False
    await session.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            "/api/v1/ai-configs",
            headers=_bearer("alice"),
            json={
                "name": "x", "scope": "public",
                "base_url": "https://x/v1", "api_key": "k", "model": "m",
            },
        )
        assert r.status_code == 403
        # 但项目级配置项目成员（owner=alice）可建
        r2 = await c.post(
            "/api/v1/ai-configs",
            headers=_bearer("alice"),
            json={
                "name": "项目专属", "scope": "project", "project_id": p.id,
                "base_url": "https://x/v1", "api_key": "k", "model": "m",
            },
        )
        assert r2.status_code == 201, r2.text


async def test_resolve_priority_project_over_public_over_env(session, ai_env):
    """解析优先级：项目激活 > 公共激活 > 环境变量。"""
    _, p = await _seed(session, "aimkt3")
    # 无 DB 配置 → env 兜底
    s0 = await resolve_ai_settings(session, p.id)
    assert s0.source == "env"
    # 公共激活
    session.add(AIConfig(scope="public", name="pub", base_url="https://pub/v1",
                         api_key_enc=encrypt_secret("pub-key"), model="pub-model",
                         is_active=True))
    await session.commit()
    s1 = await resolve_ai_settings(session, p.id)
    assert s1.source == "public_config" and s1.model == "pub-model"
    # 项目激活覆盖公共
    session.add(AIConfig(scope="project", project_id=p.id, name="proj",
                         base_url="https://proj/v1",
                         api_key_enc=encrypt_secret("proj-key"), model="proj-model",
                         is_active=True))
    await session.commit()
    s2 = await resolve_ai_settings(session, p.id)
    assert s2.source == "project_config" and s2.model == "proj-model"
    # 其他项目仍走公共（bob 非 admin，不影响解析）
    _, p2 = await _seed(session, "aimkt4", username="bob")
    s3 = await resolve_ai_settings(session, p2.id)
    assert s3.source == "public_config"


async def test_assist_uses_market_config(session, ai_env, monkeypatch):
    """AI 助手走数据银行配置：DB 激活配置优先于 env。"""
    _, p = await _seed(session, "aimktuse")
    session.add(AIConfig(scope="public", name="市集", base_url="https://market/v1",
                         api_key_enc=encrypt_secret("market-key"), model="market-model",
                         is_active=True))
    await session.commit()
    seen = {}

    async def fake_llm(settings, messages):
        seen["model"] = settings.model
        seen["base_url"] = settings.base_url
        template = json.dumps({"v": "${request.query.x}"})
        return json.dumps({"template": template, "explain": ""})

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "回显 x", "mode": "json",
                  "context": {"query": {"x": "1"}}},
        )
        assert r.status_code == 200, r.text
        # 状态端点也指向数据银行
        r2 = await c.get(
            f"/api/v1/projects/{p.id}/ai/status", headers=_bearer("alice")
        )
    assert seen["model"] == "market-model"
    assert seen["base_url"] == "https://market/v1"
    body = r2.json()
    assert body["enabled"] is True and body["source"] == "public_config"
    assert body["name"] == "市集"


# ---------------------------------------------------------------------------
# 数据银行 · AI 生成 SQL（选数据源 → 生成 → 该数据源真实试运行校验）
# ---------------------------------------------------------------------------


async def test_sql_assist_missing_datasource_404(session):
    _, p = await _seed(session, "aisql404")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "查用户", "datasource_id": 999},
        )
    assert r.status_code == 404


async def test_sql_assist_requires_datasource_membership(session):
    """数据源必须属于当前项目（跨项目引用拒绝）。"""
    _, p = await _seed(session, "aisqlown")
    # 在另一个项目下登记数据源
    from app.models.data_source import DataSource
    other = Project(code="otherproj", name="other", owner_id=p.owner_id)
    session.add(other)
    await session.commit()
    await session.refresh(other)
    ds = DataSource(
        project_id=other.id, name="别家的库", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="x", username="u",
        password_enc=encrypt_secret("p"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "查", "datasource_id": ds.id},
        )
    assert r.status_code == 404


@pytest.mark.skipif(
    engine.dialect.name != "mysql",
    reason="SQL 真实试运行需要 MySQL 数据源",
)
async def test_sql_assist_repairs_write_sql_with_real_run(session, ai_env, monkeypatch):
    """闭环：第一轮生成写 SQL（只读闸门拒绝）→ 回喂 → 第二轮 SELECT 真跑通过。"""
    _, p = await _seed(session, "aisqle2e")
    from app.models.data_source import DataSource

    ds = DataSource(
        project_id=p.id, name="本机测试库", db_type="mysql", host="127.0.0.1",
        port=13306, database_name="mockapi_test", username="mockuser",
        password_enc=encrypt_secret("mockpass"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    replies = [
        # 第一轮：AI 生成写 SQL（平台禁止）
        json.dumps(
            {"sql": "DELETE FROM mockplat_users", "explain": "错误示范",
             "capture_suggestions": []}
        ),
        # 第二轮：修正为只读查询
        json.dumps(
            {"sql": "SELECT 1 AS ok, 'hello' AS greeting", "explain": "探活",
             "capture_suggestions": [{"var": "greeting", "path": "$.rows[0].greeting"}]}
        ),
    ]

    async def fake_llm(settings, messages):
        return replies.pop(0)

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "探活查询", "datasource_id": ds.id},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["run_ok"] is True, body
    assert body["attempts"] == 2
    assert body["row_count"] == 1
    assert body["sample_rows"][0]["ok"] == 1
    assert body["capture_suggestions"][0]["var"] == "greeting"
