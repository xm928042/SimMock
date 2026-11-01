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


async def test_ai_disabled_returns_error_in_conversation(session):
    """未启用 AI：对话化——user 消息已落库，返回 200 + 失败回复（引导文案在 error 里）。"""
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
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["render_ok"] is False
    assert "AI 助手未启用" in body["error"] and "项目设置" in body["error"]
    assert body["conversation_id"] > 0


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


async def test_resolve_priority_project_over_public_over_env(session, ai_env):
    """解析优先级：本项目行 > 环境变量；历史 public 行已拍平为惰性（不再解析）。

    （拍平后无公共激活链路；历史 public 行由 0035 转为未授权系统行，不可见。）
    """
    _, p = await _seed(session, "aimkt3")
    # 无 DB 配置 → env 兜底
    s0 = await resolve_ai_settings(session, p.id)
    assert s0.source == "env"
    # 历史 public 行：解析直接忽略，仍走 env
    session.add(AIConfig(scope="public", name="pub", base_url="https://pub/v1",
                         api_key_enc=encrypt_secret("pub-key"), model="pub-model",
                         is_active=True))
    await session.commit()
    s1 = await resolve_ai_settings(session, p.id)
    assert s1.source == "env"
    # 项目行走队列，覆盖 env
    session.add(AIConfig(scope="project", project_id=p.id, name="proj",
                         base_url="https://proj/v1",
                         api_key_enc=encrypt_secret("proj-key"), model="proj-model",
                         is_active=True))
    await session.commit()
    s2 = await resolve_ai_settings(session, p.id)
    assert s2.source == "queue" and s2.model == "proj-model"
    # 其他项目同样不受 public 行影响（bob 非 admin，不影响解析）
    _, p2 = await _seed(session, "aimkt4", username="bob")
    s3 = await resolve_ai_settings(session, p2.id)
    assert s3.source == "env"


async def test_assist_uses_bank_config(session, ai_env, monkeypatch):
    """AI 助手走数据银行配置：DB 本项目行优先于 env。"""
    _, p = await _seed(session, "aimktuse")
    session.add(AIConfig(scope="project", project_id=p.id, name="银行配置",
                         base_url="https://market/v1",
                         api_key_enc=encrypt_secret("market-key"), model="market-model"))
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
    assert body["enabled"] is True and body["source"] == "queue"
    assert body["name"] == "银行配置"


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


async def test_sql_assist_rejects_redis_before_llm(session, ai_env):
    """Redis 源：生成前 400，不烧模型轮（审计 2026-11-01 二轮发现 2）。

    ai_env 只保证 AI 已配置，让请求真正走到生成入口；变异验证：删掉
    路由里的 redis 前置判定 → 本用例红（表结构阶段给「无表结构」提示、
    试跑阶段被只读命令白名单拒绝，最终 run_ok=False 的 200）。
    """
    _, p = await _seed(session, "aisqlredis")
    from app.models.data_source import DataSource

    ds = DataSource(
        project_id=p.id, name="r", db_type="redis", host="127.0.0.1",
        port=6379, database_name="0", username="-", password_enc="enc",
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
    assert r.status_code == 400
    # 文案与 errors.step.unsupportedDatasourceType 模板对齐；变异下该断言
    # 变成「AI 服务地址不可用/未启用」等下游错误，此处立即红。
    assert "不支持的数据源类型" in r.json()["message"]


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


def test_upstream_4xx_is_not_retryable():
    """上游 401/404 属确定性配置错误：不重试、映射 502 并带指引。"""
    from app.services.ai_assist import AIUpstreamError

    e401 = AIUpstreamError(401, "Key 无效")
    assert e401.retryable is False and e401.status == 502
    e404 = AIUpstreamError(404, "模型不存在")
    assert e404.retryable is False
    e503 = AIUpstreamError(503, "过载")
    assert e503.retryable is True


async def test_assist_stops_immediately_on_upstream_4xx(session, ai_env, monkeypatch):
    """上游配置类错误（401）：立即终止，不再 3 轮重试轰炸。"""
    _, p = await _seed(session, "aifix2")
    calls = []

    async def fake_llm(settings, messages):
        calls.append(1)
        raise ai_mod.AIUpstreamError(401, "API Key 无效")

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "x"},
        )
    # 对话化后返回 200 + render_ok=false（错误入会话记录），核心语义不变：
    # 只调 1 次，不重试轰炸
    assert r.status_code == 200, r.text
    assert len(calls) == 1, "配置类错误不应重试"
    body = r.json()
    assert body["render_ok"] is False
    assert "API Key 无效" in body["error"]


# ---------------------------------------------------------------------------
# 会话式 AI 助手：历史记录 + 继续修复
# ---------------------------------------------------------------------------


async def test_conversation_history_and_followup(session, ai_env, monkeypatch):
    """首问建会话 → 反馈续问带历史 → 消息落库可回看。"""
    _, p = await _seed(session, "aiconv")
    seen_histories = []
    templates = [
        {"limit": 10},   # 第一轮
        {"limit": 200},  # 第二轮（按反馈修改）
    ]

    async def fake_llm(settings, messages):
        # 记录每轮收到的历史（不含 system 与本轮 user）
        seen_histories.append([m for m in messages if m["role"] in ("user", "assistant")])
        return json.dumps(
            {"template": json.dumps(templates[len(seen_histories) - 1]),
             "explain": "", "syntax_notes": ["$switch 必须用数组分支"]}
        )

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 第一轮：新建会话
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "返回限额 10", "mode": "json",
                  "context": {"query": {"plan": "free"}}},
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["conversation_id"]
        assert conv_id > 0
        assert r1.json()["syntax_notes"]

        # 第二轮：同会话反馈修复
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "把 limit 改成 200", "conversation_id": conv_id,
                  "mode": "json", "context": {"query": {"plan": "free"}}},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["conversation_id"] == conv_id
        tpl_val = r2.json()["template"]
        assert json.loads(tpl_val)["limit"] == 200

        # 历史注入验证：第二轮的输入包含第一轮 user+assistant 消息
        h2 = seen_histories[1]
        assert any("返回限额 10" in m["content"] for m in h2), "第二轮应带上第一轮用户意图"
        assert any(
            m["role"] == "assistant" and "limit" in m["content"] for m in h2
        ), "第二轮应带上第一轮 AI 回复"

        # 消息流端点：4 条消息（2 轮 × user+assistant）
        r3 = await c.get(
            f"/api/v1/projects/{p.id}/ai/conversations/{conv_id}/messages",
            headers=_bearer("alice"),
        )
        body = r3.json()
        assert body["kind"] == "template"
        assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user", "assistant"]
        meta = body["messages"][1]["meta"]
        assert meta["render_ok"] is True

        # 会话列表
        r4 = await c.get(
            f"/api/v1/projects/{p.id}/ai/conversations?kind=template", headers=_bearer("alice")
        )
        assert any(item["id"] == conv_id for item in r4.json())


async def test_conversation_isolated_by_project(session, ai_env, monkeypatch):
    """会话归属项目：其他项目引用返回 404。"""
    _, p1 = await _seed(session, "aiconv1")
    # 只测会话路由，不依赖真实 LLM
    async def fake_llm(settings, messages):
        return json.dumps({"template": json.dumps({"v": 1}), "explain": "", "syntax_notes": []})

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r1 = await c.post(
            f"/api/v1/projects/{p1.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "任意"},
        )
        conv_id = r1.json()["conversation_id"]
        # 新项目
        p2 = Project(code="aiconv2", name="aiconv2", owner_id=p1.owner_id)
        session.add(p2)
        await session.commit()
        await session.refresh(p2)
        r2 = await c.post(
            f"/api/v1/projects/{p2.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "继续", "conversation_id": conv_id},
        )
    assert r2.status_code == 404


# ---------------------------------------------------------------------------
# 链路层用例（SQLite 可跑）：monkeypatch run_db_query，保护编排逻辑
# （此前 sql-assist 编排被 MySQL-only e2e 绑架，SQLite 日常基线零覆盖）
# ---------------------------------------------------------------------------


async def test_sql_assist_orchestration_on_sqlite(session, ai_env, monkeypatch):
    """SQLite 链路层：生成 → 只读闸门 → （mock 的）数据源试运行 → 回喂 → 应用。"""
    _, p = await _seed(session, "aisqlite")
    from app.models.data_source import DataSource

    ds = DataSource(
        project_id=p.id, name="链路层库", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="x", username="u",
        password_enc=encrypt_secret("p"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    replies = [
        # 第一轮：写 SQL（闸门拒绝，AppError 路径）
        json.dumps({"sql": "DROP TABLE x", "explain": "", "capture_suggestions": []}),
        # 第二轮：合法 SELECT（编排继续，mock 查询返回固定行）
        json.dumps({"sql": "SELECT 1 AS ok", "explain": "探活", "capture_suggestions": []}),
    ]

    async def fake_llm(settings, messages):
        return replies.pop(0)

    async def fake_query(datasource, sql, timeout_ms, max_rows):
        if "information_schema" in sql:
            return {"rows": [], "row_count": 0}  # 表结构摘要为空即可
        # 校验编排把只读 SQL 传给了执行器
        assert sql.startswith("SELECT")
        return {"rows": [{"ok": 1}], "row_count": 1}

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    import app.services.step_runner as sr_mod
    monkeypatch.setattr(sr_mod, "run_db_query", fake_query)

    result = await ai_mod.generate_sql(session, ds, "探活", max_attempts=3)
    assert result["run_ok"] is True
    assert result["attempts"] == 2
    assert result["sql"] == "SELECT 1 AS ok"
    assert result["sample_rows"] == [{"ok": 1}]


async def test_sql_assist_dirty_output_is_fed_back_not_500(session, ai_env, monkeypatch):
    """模型输出 JSON 后带尾巴文本：应回喂重试而不是 500（评审实测的 500 路径）。"""
    _, p = await _seed(session, "aidirty")
    from app.models.data_source import DataSource

    ds = DataSource(
        project_id=p.id, name="脏输出库", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="x", username="u",
        password_enc=encrypt_secret("p"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    async def fake_llm(settings, messages):
        return '{"sql": "SELECT 1", "explain": ""} 以上是我的回答，希望有帮助'

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)

    async def fake_query(datasource, sql, timeout_ms, max_rows):
        return {"rows": [], "row_count": 0}

    import app.services.step_runner as sr_mod
    monkeypatch.setattr(sr_mod, "run_db_query", fake_query)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "查", "datasource_id": ds.id, "max_attempts": 1},
        )
    # 修复验证：不再 500；兜底截取成功提取 SQL 并完成真实编排
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["run_ok"] is True
    assert body["sql"] == "SELECT 1"



# ---------------------------------------------------------------------------
# 第二轮评审修复的对抗用例（红绿验证）
# ---------------------------------------------------------------------------


async def test_idor_cross_project_messages_and_delete_404(session, ai_env, monkeypatch):
    """IDOR 红绿：跨项目读取/删除他人 AI 会话必须 404（含正确归属的 200 对照）。"""
    _, p1 = await _seed(session, "idor1")
    # 只测会话路由，不依赖真实 LLM
    async def fake_llm(settings, messages):
        return json.dumps({"template": json.dumps({"v": 1}), "explain": "", "syntax_notes": []})

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r1 = await c.post(
            f"/api/v1/projects/{p1.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "会话主体"},
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["conversation_id"]
        # p2 归属同一 alice，但会话属于 p1 → 404（防越权）
        p2 = Project(code="idor2", name="idor2", owner_id=p1.owner_id)
        session.add(p2)
        await session.commit()
        await session.refresh(p2)
        r_get = await c.get(
            f"/api/v1/projects/{p2.id}/ai/conversations/{conv_id}/messages",
            headers=_bearer("alice"),
        )
        r_del = await c.delete(
            f"/api/v1/projects/{p2.id}/ai/conversations/{conv_id}",
            headers=_bearer("alice"),
        )
        # 对照：归属项目内 200/204
        r_get_ok = await c.get(
            f"/api/v1/projects/{p1.id}/ai/conversations/{conv_id}/messages",
            headers=_bearer("alice"),
        )
    assert r_get.status_code == 404, r_get.text
    assert r_del.status_code == 404
    assert r_get_ok.status_code == 200


async def test_sql_conversation_roundtrip(session, ai_env, monkeypatch):
    """SQL 会话两轮往返回归：kind 错配（第二轮必 404 的回归）的守卫。"""
    _, p = await _seed(session, "sqlconv")
    from app.models.data_source import DataSource

    ds = DataSource(
        project_id=p.id, name="ds", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="x", username="u",
        password_enc=encrypt_secret("p"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    async def fake_llm(settings, messages):
        return json.dumps({"sql": "SELECT 42 AS v", "explain": "", "capture_suggestions": []})

    async def fake_query(datasource, sql, timeout_ms, max_rows):
        if "information_schema" in sql:
            return {"rows": [], "row_count": 0}
        return {"rows": [{"v": 42}], "row_count": 1}

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    import app.services.step_runner as sr_mod
    monkeypatch.setattr(sr_mod, "run_db_query", fake_query)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "查一下", "datasource_id": ds.id},
        )
        assert r1.status_code == 200, r1.text
        conv_id = r1.json()["conversation_id"]
        # 第二轮（kind=sql 会话续用）：修复前此路径必 404
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "再查一次", "datasource_id": ds.id,
                  "conversation_id": conv_id},
        )
    assert r2.status_code == 200, r2.text
    assert r2.json()["conversation_id"] == conv_id
    assert r2.json()["sql"] == "SELECT 42 AS v"


async def test_test_connectivity_requires_manage_permission(session):
    """bindings test 跨项目按 404（防用他人 key 探测，与旧口径对称）。"""
    _, p = await _seed(session, "tconn")
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret as _enc

    session.add(AIConfig(scope="project", project_id=p.id, name="b",
                         base_url="https://x/v1", api_key_enc=_enc("k"),
                         model="m", is_enabled=True))
    await session.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings",
                        headers=_bearer("alice"))
        bid = r.json()[0]["id"]
        bob = User(username="bob", password_hash=hash_password("p"), is_admin=False)
        session.add(bob)
        await session.commit()
        await session.refresh(bob)
        # bob 建自己的项目，拿 alice 项目的 binding → 404
        bob_p = Project(code="tconnbob", name="tconnbob", owner_id=bob.id)
        session.add(bob_p)
        await session.commit()
        await session.refresh(bob_p)
        r_test = await c.post(
            f"/api/v1/projects/{bob_p.id}/ai-bindings/{bid}/test",
            headers=_bearer("bob"),
        )
    assert r_test.status_code == 404


async def test_double_active_config_no_500(session, ai_env):
    """脏数据容错：坏 Key 行全部跳过，回落 env，不 500。"""
    _, p = await _seed(session, "dblact")
    from app.models.ai_config import AIConfig

    session.add(AIConfig(scope="project", project_id=p.id, name="a",
                         base_url="https://a/v1",
                         api_key_enc="not-cipher", model="m1"))
    session.add(AIConfig(scope="project", project_id=p.id, name="b",
                         base_url="https://b/v1",
                         api_key_enc="not-cipher", model="m2"))
    await session.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r1 = await c.get(f"/api/v1/projects/{p.id}/ai/status", headers=_bearer("alice"))
        r2 = await c.get(
            f"/api/v1/projects/{p.id}/ai/current-config", headers=_bearer("alice")
        )
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r1.json()["enabled"] is True


async def test_template_assist_upstream_4xx_no_retry_loop(session, ai_env, monkeypatch):
    """上游 4xx（配置错误）立即终止：不进入 3 轮回喂轰炸；对话化返回 200。"""
    _, p = await _seed(session, "up4xx")
    calls = []

    async def fake_llm(settings, messages):
        calls.append(1)
        raise ai_mod.AIUpstreamError(401, "Key 无效")

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "x"},
        )
    assert r.status_code == 200, r.text
    assert r.json()["render_ok"] is False
    assert len(calls) == 1, "上游 4xx 不应重试"


# ---------------------------------------------------------------------------
# 第六轮评审守卫：空白/None base_url、limit 方向、解密包装
# ---------------------------------------------------------------------------


async def test_blank_base_url_rejected_on_create_and_assist(session):
    """bindings 创建空白 base_url → 400；落库空串 → assist 失败回复（不 500）。"""
    _, p = await _seed(session, "blankurl")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai-bindings",
            headers=_bearer("alice"),
            json={"name": "空白", "base_url": "   ",
                  "api_key": "k", "model": "m"},
        )
        assert r.status_code == 400, r.text
        # 直接入库空串（模拟存量脏数据）→ 对话化：user 消息已落库，
        # 返回 200 + 失败回复（base_url 错误文案在 error 里），不再 500/400 空视图
        from app.models.ai_config import AIConfig
        session.add(AIConfig(scope="project", project_id=p.id, name="空串", base_url="",
                             api_key_enc=encrypt_secret("k"), model="m"))
        await session.commit()
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "x"},
        )
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["render_ok"] is False
    assert "base_url 无效或为空" in body["error"]


async def test_update_base_url_none_rejected(session):
    """bindings 更新显式 base_url=null/空白 → 400。"""
    _, p = await _seed(session, "nullurl")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/ai-bindings",
            headers=_bearer("alice"),
            json={"name": "有值", "base_url": "https://ok/v1",
                  "api_key": "k", "model": "m"},
        )
        cfg_id = r1.json()["id"]
        r2 = await c.put(
            f"/api/v1/projects/{p.id}/ai-bindings/{cfg_id}",
            headers=_bearer("alice"),
            json={"base_url": None},
        )
        assert r2.status_code == 400, r2.text
        # 空白字符串路径（与 None 对称）
        r3 = await c.put(
            f"/api/v1/projects/{p.id}/ai-bindings/{cfg_id}",
            headers=_bearer("alice"),
            json={"base_url": "   "},
        )
    assert r3.status_code == 400, r3.text


async def test_test_connectivity_decrypt_error_400(session):
    """bindings test 对损坏密文 400 带指引（与 assist 路径对称）。"""
    _, p = await _seed(session, "tcdcry")
    from app.models.ai_config import AIConfig
    session.add(AIConfig(scope="project", project_id=p.id, name="坏密文",
                         base_url="https://x/v1",
                         api_key_enc="not-a-valid-fernet-token!!", model="m",
                         is_enabled=True))
    await session.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get(f"/api/v1/projects/{p.id}/ai-bindings",
                        headers=_bearer("alice"))
        bid = r.json()[0]["id"]
        r = await c.post(f"/api/v1/projects/{p.id}/ai-bindings/{bid}/test",
                         headers=_bearer("alice"))
    assert r.status_code == 400
    assert "密文无效" in r.text


async def test_conversation_messages_limit_returns_latest(session, ai_env, monkeypatch):
    """limit 200 取最新切片（方向回归守卫）：250 条时最新消息必须在。"""
    _, p = await _seed(session, "limitdir")

    async def fake_llm(settings, messages):
        return json.dumps({"template": json.dumps({"v": 1}), "explain": "", "syntax_notes": []})

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "首问"},
        )
        conv_id = r1.json()["conversation_id"]
        # 直接落库 250 条消息（含最新标记）
        from app.models.ai_conversation import AIMessage
        for i in range(250):
            session.add(AIMessage(conversation_id=conv_id, role="user",
                                  content=f"msg-{i}"))
        await session.commit()
        r2 = await c.get(
            f"/api/v1/projects/{p.id}/ai/conversations/{conv_id}/messages",
            headers=_bearer("alice"),
        )
    body = r2.json()
    contents = [m["content"] for m in body["messages"]]
    assert len(contents) == 200
    assert "msg-249" in contents, "最新消息必须在返回中（升序 limit 曾截走最新）"
    assert "msg-0" not in contents, "最早的应被截走"


# ---------------------------------------------------------------------------
# 用户实测场景修复（2026-08-31）：default 对字段缺失生效 + repeat 容忍数字字符串
# ---------------------------------------------------------------------------


from app.template.context import build_default_context
from app.template.json_ast import render_json as _rj


def test_default_handles_undefined_field():
    """default(request.json.num, 3) 在 num 缺失时必须返回 3（曾抛 UndefinedError）。"""
    ctx = build_default_context(
        method="POST", path="/o", body=json.dumps({"other": 1})
    )
    # 场景：AI 生成的模板 ${repeat(default(request.json.num, 3))}
    out = _rj(
        json.dumps({"n": "${default(request.json.num, 3)}"}), ctx
    )
    assert json.loads(out)["n"] == 3


def test_repeat_accepts_numeric_string():
    """repeat 容忍数字字符串（HTTP 请求体数字常为字符串）。"""
    ctx = build_default_context(method="POST", path="/o", body=json.dumps({"num": "5"}))
    out = _rj(
        json.dumps({"items": ["${repeat(request.json.num)}", {"i": "${index}"}]}), ctx
    )
    assert len(json.loads(out)["items"]) == 5


def test_user_scenario_num_driven_list():
    """用户真实场景端到端：按 num 生成对应数量 list（num 数字/字符串/缺失三态）。"""
    ctx = build_default_context(method="POST", path="/o", body=json.dumps({"num": 5}))
    tpl = '["${repeat(default(request.json.num, 3))}", {"id": "${uuid_short()}", "name": "${faker.name()}"}]'
    out = json.loads(_rj(tpl, ctx))
    assert len(out) == 5

    ctx2 = build_default_context(method="POST", path="/o", body=json.dumps({"num": "7"}))
    out2 = json.loads(_rj(tpl, ctx2))
    assert len(out2) == 7

    ctx3 = build_default_context(method="POST", path="/o", body=json.dumps({"other": 1}))
    out3 = json.loads(_rj(tpl, ctx3))
    assert len(out3) == 3  # default 兜底 3


# ---------------------------------------------------------------------------
# dict NoneType 同类问题回归（2026-08-31）：畸形 AI 回复必须转 400/可回喂错误，
# 不能让 AttributeError/TypeError 逃逸成 500
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["null", "[1,2]", '"text"', "123"])
def test_extract_template_payload_rejects_non_object(bad):
    from app.errors import AppError
    from app.services.ai_assist import _extract_template_payload

    with pytest.raises(AppError):
        _extract_template_payload(bad)


@pytest.mark.parametrize("bad", ["null", "[1,2]", '"text"', "123"])
def test_extract_sql_payload_rejects_non_object(bad):
    from app.errors import AppError
    from app.services.ai_assist import _extract_sql_payload

    with pytest.raises(AppError):
        _extract_sql_payload(bad)


def test_extract_chat_content_defends_malformed():
    from app.errors import AppError
    from app.services.ai_assist import _extract_chat_content

    with pytest.raises(AppError):
        _extract_chat_content([1, 2])  # 响应体是数组
    with pytest.raises(AppError):
        _extract_chat_content({"choices": []})  # choices 为空
    with pytest.raises(AppError):
        _extract_chat_content({"choices": [{"message": None}]})  # message=null
    with pytest.raises(AppError):
        _extract_chat_content({"choices": [{"message": {"content": None}}]})
    with pytest.raises(AppError):
        _extract_chat_content({"choices": [{"message": {"content": "  "}}]})
    assert (
        _extract_chat_content({"choices": [{"message": {"content": "hi"}}]}) == "hi"
    )


async def test_assist_survives_null_reply(session, ai_env, monkeypatch):
    """模型回复 "null" 时应走回喂循环耗尽，返回 render_ok=False 而不是 500。"""
    _, p = await _seed(session, "ainull")

    async def fake_llm(settings, messages):
        return "null"

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    result = await ai_mod.assist(session, p.id, "生成订单列表", mode="json")
    assert result["render_ok"] is False
    assert result["attempts"] == 3
    assert "JSON 对象" in (result["error"] or "")


# ---------------------------------------------------------------------------
# "AI 返回内容无法解析为 JSON" 根因加固回归（2026-08-31 用户实测：会话重试 3 轮全挂）
# ---------------------------------------------------------------------------


def test_parse_reply_strips_think_block():
    """思考模型把 <think> 段并进 content：剥掉后应能解析。

    思考里的 {"a": 1} 会把"第一个 { 到最后一个 }"的截取兜底带偏——
    旧实现的锚定 fence + 截取都处理不了这种回复。
    """
    raw = (
        '<think>方案A: {"a": 1} 不行；用方案B</think>'
        '{"template": "{}", "explain": "ok"}'
    )
    parsed = ai_mod._extract_template_payload(raw)
    assert parsed["template"] == "{}"


def test_parse_reply_fence_with_prose():
    """代码块前后带解释文字（旧实现锚定 ^$ 的 fence 匹配不到）。"""
    raw = (
        '好的，这是模板：\n```json\n{"template": "X", "explain": "e"}\n```\n'
        "希望能帮到你！"
    )
    parsed = ai_mod._extract_template_payload(raw)
    assert parsed["template"] == "X"


def test_parse_reply_think_unclosed_gives_clear_error():
    """思考未闭合 = 没有最终答案：给精确文案而不是笼统的无法解析。"""
    from app.errors import AppError

    with pytest.raises(AppError) as ei:
        ai_mod._parse_reply_object('<think>思考了一半被掐断 {"a":')
    assert "思考" in str(ei.value)


def test_parse_reply_failure_includes_preview():
    """彻底无法解析时报错附回复预览，用户不用猜模型到底回了什么。"""
    from app.errors import AppError

    with pytest.raises(AppError) as ei:
        ai_mod._parse_reply_object("抱歉我不明白你的意思，请换个说法试试？")
    assert "回复预览" in str(ei.value)
    assert "抱歉" in str(ei.value)


def test_is_truncated_detects_finish_reason_length():
    assert ai_mod._is_truncated({"choices": [{"finish_reason": "length"}]}) is True
    assert ai_mod._is_truncated({"choices": [{"finish_reason": "stop"}]}) is False
    assert ai_mod._is_truncated({}) is False
    assert ai_mod._is_truncated([1]) is False


# ---------------------------------------------------------------------------
# 回复协议事前约束（2026-08-31 用户要求）：提示词硬协议 + response_format 强制
# ---------------------------------------------------------------------------


def test_system_prompt_reply_protocol():
    """系统提示必须包含"违反即失败"的回复协议（解释与交付物分离）。"""
    prompt = ai_mod.build_system_prompt()
    assert "回复协议" in prompt and "违反即失败" in prompt
    assert "第一个字符是 {" in prompt
    assert "<think>" in prompt  # 明确禁止思考过程混入
    assert '"explain"' in prompt and '"template"' in prompt


def test_sql_system_prompt_reply_protocol():
    """SQL 提示同样带回复协议，且不再有新旧两个输出段。"""
    prompt = ai_mod.build_sql_system_prompt()
    assert "回复协议" in prompt and "第一个字符是 {" in prompt
    assert prompt.count("## 输出格式") == 0  # 旧输出段已清理，不与协议重复
    assert '"capture_suggestions"' in prompt


class _FakeResp:
    def __init__(self, status_code, text, json_data=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data

    def json(self):
        return self._json


class _FakeAsyncClient:
    """记录每次 post 的 payload，按序回放预设响应。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.posts = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        # 必须存拷贝：_call_llm 降级时 payload.pop 会原地修改同一 dict
        self.posts.append(dict(json))
        return self._responses.pop(0)


async def test_call_llm_json_mode_downgrade_retry():
    """400 且报错提到 response_format → 去掉该参数重试同 URL 一次后成功。"""
    from httpx import HTTPStatusError  # noqa: F401 —— 仅确保 httpx 可用

    ok = _FakeResp(200, "", {"choices": [{"finish_reason": "stop",
                                          "message": {"content": '{"template": "x"}'}}]})
    bad = _FakeResp(400, '{"error": {"message": "response_format is not supported"}}')
    fake = _FakeAsyncClient([bad, ok])
    orig_client = ai_mod.httpx.AsyncClient
    ai_mod.httpx.AsyncClient = lambda timeout: fake
    orig_check = ai_mod._check_outbound_url

    async def _ok_url(url):
        return True, ""

    ai_mod._check_outbound_url = _ok_url
    orig_pinned = ai_mod._pinned_post

    async def _pinned(client, url, **kwargs):
        return await client.post(url, json=kwargs.get("json"), headers=kwargs.get("headers"))

    ai_mod._pinned_post = _pinned
    try:
        settings = ai_mod.AISettings(
            base_url="http://fake-ai.local/v1", api_key="k",
            model="m", timeout_s=5, source="env",
        )
        content = await ai_mod._call_llm(
            settings, [{"role": "user", "content": "hi"}]
        )
    finally:
        ai_mod.httpx.AsyncClient = orig_client
        ai_mod._check_outbound_url = orig_check
        ai_mod._pinned_post = orig_pinned
    assert content == '{"template": "x"}'
    assert len(fake.posts) == 2
    assert fake.posts[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in fake.posts[1]


async def test_call_llm_unrelated_400_no_downgrade():
    """400 与 response_format 无关（如模型名错）→ 不降级，正常抛上游错误。"""
    bad = _FakeResp(400, '{"error": {"message": "model not found"}}')
    fake = _FakeAsyncClient([bad])
    orig_client = ai_mod.httpx.AsyncClient
    ai_mod.httpx.AsyncClient = lambda timeout: fake
    orig_check = ai_mod._check_outbound_url

    async def _ok_url(url):
        return True, ""

    ai_mod._check_outbound_url = _ok_url
    orig_pinned = ai_mod._pinned_post

    async def _pinned(client, url, **kwargs):
        return await client.post(url, json=kwargs.get("json"), headers=kwargs.get("headers"))

    ai_mod._pinned_post = _pinned
    try:
        settings = ai_mod.AISettings(
            base_url="http://fake-ai.local/v1", api_key="k",
            model="m", timeout_s=5, source="env",
        )
        with pytest.raises(ai_mod.AIUpstreamError):
            await ai_mod._call_llm(
                settings, [{"role": "user", "content": "hi"}]
            )
    finally:
        ai_mod.httpx.AsyncClient = orig_client
        ai_mod._check_outbound_url = orig_check
        ai_mod._pinned_post = orig_pinned
    assert len(fake.posts) == 1  # 没有触发降级重试


# ---------------------------------------------------------------------------
# 发送历史接口（每次发送一条记录，跨会话倒序）
# ---------------------------------------------------------------------------


async def test_ai_history_endpoint(session, ai_env, monkeypatch):
    """每轮发送一条记录：intent + 配对的 assistant 状态（render_ok）。"""
    _, p = await _seed(session, "aihist")

    async def fake_llm(settings, messages):
        return json.dumps({"template": '{"ok": "${request.query.page}"}', "explain": "回显分页"})

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 两轮发送（同一会话）
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "第一轮需求"},
        )
        assert r1.status_code == 200, r1.text
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/ai/template-assist",
            headers=_bearer("alice"),
            json={"intent": "第二轮需求"},
        )
        assert r2.status_code == 200, r2.text
        r = await c.get(
            f"/api/v1/projects/{p.id}/ai/history?limit=10", headers=_bearer("alice")
        )
    assert r.status_code == 200, r.text
    items = r.json()
    assert len(items) == 2
    assert items[0]["intent"] == "第二轮需求"  # 倒序，最新在前
    assert items[1]["intent"] == "第一轮需求"
    # 两次独立 POST = 两个会话；状态来自配对 assistant 的 meta（bool 或 None）
    assert items[0]["conversation_id"] != items[1]["conversation_id"]
    assert all(isinstance(it["render_ok"], bool) for it in items)


async def test_sql_assist_legacy_overrides_ignored(session, ai_env, monkeypatch):
    """G4：SQL 助手调用级覆盖残留字段被静默忽略（extra=ignore），走正常链路 200。

    与模板助手 test_assist_override_binding_end_to_end 同口径。
    """
    from app.models.data_source import DataSource
    from app.services.secret_box import encrypt_secret

    _, p = await _seed(session, "aisqlignore")
    ds = DataSource(
        project_id=p.id, name="忽略库", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="x", username="u",
        password_enc=encrypt_secret("p"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    async def fake_llm(settings, messages):
        return json.dumps({"sql": "SELECT 1", "explain": "",
                           "capture_suggestions": []})

    async def fake_query(datasource, sql, timeout_ms, max_rows):
        return {"rows": [], "row_count": 0}

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    import app.services.step_runner as sr_mod
    monkeypatch.setattr(sr_mod, "run_db_query", fake_query)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 旧覆盖字段随请求发送：被忽略（extra=ignore），不 422，走正常编排
        r = await c.post(
            f"/api/v1/projects/{p.id}/ai/sql-assist",
            headers=_bearer("alice"),
            json={"intent": "查", "datasource_id": ds.id,
                  "binding_id": 999, "model": "m-override",
                  "temperature": 0.9, "max_tokens": 10},
        )
    assert r.status_code == 200, r.text
    assert r.json()["sql"] == "SELECT 1"


# ---------- 2026-10-15 基准校准阶段实测到的平台陷阱 → lint 规则 ----------

def test_lint_if_sibling_keys_rejected():
    """$if 与普通键并列时，引擎只返回 $then 子树、**静默丢掉兄弟键**。

    实测：{"status":"paid", "pay_time":"${now_iso()}", "$if":"...", "$then":{...}}
    渲染结果只有 $then 的内容，status/pay_time 消失且不报错。
    v1 基准的 complex-05 就栽在这里，且被判 render_ok=True。
    """
    from app.services.ai_assist import lint_template
    bad = ('{"status": "paid", "pay_time": "${now_iso()}", '
           '"$if": "request.json.invoice == true", "$then": {"invoice": {"url": "u"}}}')
    err = lint_template(bad)
    assert err is not None and "lint_if_sibling_keys" in err
    assert "status" in err or "pay_time" in err, "错误信息要点出被丢掉的键"


def test_lint_if_without_siblings_is_ok():
    from app.services.ai_assist import lint_template
    good = ('{"$if": "request.json.invoice == true", '
            '"$then": {"status": "paid", "invoice": {"url": "u"}}, '
            '"$else": {"status": "paid"}}')
    assert lint_template(good) is None


def test_lint_nested_if_sibling_also_caught():
    from app.services.ai_assist import lint_template
    bad = ('{"a": {"$if": "x", "$then": {"$if": "y", "$then": 1}, "extra": 2}}')
    err = lint_template(bad)
    assert err is not None and "lint_if_sibling_keys" in err


def test_lint_no_longer_flags_dict_method_names():
    """`request.json.items` 这类写法**不再**被拦——陷阱已在平台侧消除。

    2026-10-16：这条曾经是"必须拦住"的规则（`lint_request_json_method`）。
    后来字段优先搬到了求值层（`sandbox.py` 的 `getattr`/`getitem` 钩子），
    `request.json.items` 现在拿到的是**字段值**而不是方法对象——
    陷阱没了，那条 lint 就从"抓错"变成了**误报**：模型写对了也会被拦下来重生成，
    所以规则被删掉。这条测试改成**反向守卫**：不许再误报。

    判据是"lint 返回 None"，不是"lint 不存在"——直接删掉测试会丢掉这层保护。
    """
    from app.services.ai_assist import lint_template
    for key in ("items", "keys", "values", "get", "pop", "update", "copy", "clear",
                "popitem", "setdefault", "fromkeys"):
        assert lint_template('{"a": "${request.json.%s}"}' % key) is None, key
        # 下标写法同样不该被拦
        assert lint_template('{"a": "${request.json[\'%s\']}"}' % key) is None, key


def test_lint_request_json_normal_key_ok():
    from app.services.ai_assist import lint_template
    assert lint_template('{"a": "${request.json.items_list}"}') is None
    assert lint_template('{"a": "${request.json[\'items\']}"}') is None


def test_lint_random_str_range_charset():
    """random_str 的 charset 是**字符集**不是范围：'0-9' 会产出 199-00090-- 这类垃圾。"""
    from app.services.ai_assist import lint_template
    err = lint_template('{"m": "${random_str(10, \'0-9\')}"}')
    assert err is not None and "lint_random_str_charset" in err


def test_lint_random_str_explicit_charset_ok():
    from app.services.ai_assist import lint_template
    assert lint_template('{"m": "${random_str(10, \'0123456789\')}"}') is None
    assert lint_template('{"m": "${random_str(10)}"}') is None


def test_lint_js_operators_rejected():
    """表达式是 **Python 语法**：`&&`/`||`/`? :` 都是确定性语法错误（实测）。

    实测：`&&` → unexpected char '&'；`cond ? x : y` → unexpected char '?'。
    正确写法：`and` / `or` / `x if cond else y`（Python 三目是支持的）。
    """
    from app.services.ai_assist import lint_template
    for bad, code in (('{"a": "${x && y}"}', "lint_js_operator"),
                      ('{"a": "${x || y}"}', "lint_js_operator"),
                      ('{"a": "${x ? 1 : 2}"}', "lint_js_operator")):
        err = lint_template(bad)
        assert err is not None and code in err, bad


def test_lint_python_operators_ok():
    from app.services.ai_assist import lint_template
    assert lint_template('{"a": "${x and y}"}') is None
    assert lint_template('{"a": "${x or y}"}') is None
    assert lint_template('{"a": "${1 if x else 2}"}') is None


# ---------- 第三轮对抗验证发现（subagent 复验护栏）----------

def test_lint_js_operator_scans_if_conditions():
    """High-1：$if / $switch 的条件值也要扫 —— 那正是模型最常写 && 的地方。"""
    from app.services.ai_assist import lint_template
    assert "lint_js_operator" in (lint_template('{"$if": "a && b", "$then": 1}') or "")
    assert "lint_js_operator" in (lint_template(
        '{"$switch": [{"$if": "a && b", "$then": 1}]}') or "")
    assert "lint_js_operator" in (lint_template(
        '{"$if": "x ? 1 : 2", "$then": 1}') or "")
    # 合法条件不误伤
    assert lint_template('{"$if": "a and b", "$then": 1}') is None


def test_lint_rules_skip_raw_and_escape():
    """Medium-1：$raw 的值引擎不求值；$${ 是转义——两处都不该被文本规则误伤。"""
    from app.services.ai_assist import lint_template
    assert lint_template('{"$raw": "request.json.items 会取到方法"}') is None
    assert lint_template('{"a": "$${request.json.items}"}') is None
    assert lint_template('{"$raw": "random_str(10, \'0-9\') 是错的"}') is None
    assert lint_template('{"a": "$${x && y}"}') is None
    # 真的写在表达式里、且规则仍在的，仍要拦（用 js 运算符这条当代表）
    assert "lint_js_operator" in (lint_template('{"a": "${x && y}"}') or "")
    # 撞名那条规则已随陷阱一起删除，`request.json.items` 不再被拦
    assert lint_template('{"a": "${request.json.items}"}') is None


def test_lint_no_longer_flags_dict_method_names_in_other_containers():
    """同一个坑在 query/headers/form 上也一样消除了，同样不许误报。

    原名 `test_lint_request_json_method_covers_other_containers`（Medium-1 漏报）。
    规则删除后改成反向守卫——四个容器 + 相似名一起钉住。
    """
    from app.services.ai_assist import lint_template
    for c in ("json", "query", "headers", "form"):
        assert lint_template('{"a": "${request.%s.items}"}' % c) is None, c
    # 相似名（本就合法）也不能被误伤
    assert lint_template('{"a": "${request.json.items_list}"}') is None


def test_lint_if_without_then_is_not_sibling_violation():
    """M7 存活变异：$if 无 $then 时引擎**保留**兄弟键，不是违规。"""
    from app.services.ai_assist import lint_template
    assert lint_template('{"status": 1, "$if": "x"}') is None


def test_lint_js_operator_ignores_operators_inside_string_literals():
    """M8 存活变异：字符串字面量里的 && / ? 不算违规。"""
    from app.services.ai_assist import lint_template
    assert lint_template('{"a": "${default(x, \'a && b\')}"}') is None
    assert lint_template('{"a": "${default(x, \'what?\')}"}') is None


def test_lint_random_str_charset_accepts_literal_dash_charset():
    """M9 存活变异：两侧不是字母数字的字符集（如 'abc-def'）不算范围。"""
    from app.services.ai_assist import lint_template
    assert lint_template('{"m": "${random_str(8, \'abc-def\')}"}') is None
    assert lint_template('{"m": "${random_str(8, \'0123456789\')}"}') is None


def test_lint_dot_path_with_dash():
    """点号访问带连字符的键 → 报「变量未定义：request.json.user」这种**误导性**错误。"""
    from app.services.ai_assist import lint_template
    err = lint_template('{"uid": "${request.json.user-id}"}')
    assert err is not None and "lint_dot_path_dash" in err
    assert "user-id" in err
    # 方括号写法不拦
    assert lint_template('{"uid": "${request.json[\'user-id\']}"}') is None
    # 正常键名不误伤
    assert lint_template('{"a": "${request.json.orderNo}"}') is None
    assert lint_template('{"a": "${request.json.user_name}"}') is None


def test_lint_unquoted_expression():
    """裸表达式（没包引号）是确定性 JSON 错误——实测弱模型高频犯。

    模型写 `"vip_user": ${request.json.vip == true}`（值位置没引号），
    JSON 解析把 `{` 当成对象开头 → 报「缺少有效的 JSON 值」。
    正确写法：`"vip_user": "${request.json.vip == true}"`。
    实测来源：Kimi-K2.6 的 complex-02 / complex-06 三轮都栽在这（2026-10-15）。
    """
    from app.services.ai_assist import lint_template
    bad = '{"vip_user": ${request.json.vip == true}}'
    err = lint_template(bad)
    assert err is not None and "lint_unquoted_expression" in err
    assert "${request.json.vip" in err, "要点出坏片段"
    # 正确写法不误伤
    assert lint_template('{"vip_user": "${request.json.vip == true}"}') is None
    # 字符串里多个表达式也不误伤
    assert lint_template('{"a": "${x}${y}"}') is None
    # 转义写法不误伤
    assert lint_template('{"a": "$${x}"}') is None


def test_lint_unquoted_expression_in_array():
    from app.services.ai_assist import lint_template
    err = lint_template('{"a": [${repeat(3)}, {"b": 1}]}')
    assert err is not None and "lint_unquoted_expression" in err


# ---------- 2026-10-16 全局审计：两条 lint 规则的名单漏项 ----------

def test_lint_sibling_keys_covers_switch_and_raw_too():
    """`$switch` / `$raw` 与普通键并列时，同样**静默丢兄弟键**，必须拦。

    ⚠️ 原判据只认 `$if` + `$then`（函数名也因此叫 `_find_if_sibling_keys`）。
    实测引擎语义：`$raw` 立刻返回 `obj["$raw"]`、`$switch` 立刻返回命中分支 ——
    两者都**必丢**兄弟键，而 lint 全放行（2026-10-16 全局审计实测）：

        {"$switch": [{"$else": 1}], "b": 2}  ->  '1'   （b 消失，lint 放行）
        {"$raw": 5, "b": 2}                  ->  '5'   （b 消失，lint 放行）

    规则**键名**仍叫 `lint_if_sibling_keys`：那是外部契约（`ai_knowledge` 的反馈映射表
    与 benchmark 断言都按它取），改名会静默断掉回喂链路。
    """
    from app.services.ai_assist import lint_template
    for tpl, directive in (('{"$switch": [{"$else": 1}], "b": 2}', "$switch"),
                           ('{"$raw": 5, "b": 2}', "$raw"),
                           ('{"$if": "true", "$then": 1, "b": 2}', "$if")):
        err = lint_template(tpl)
        assert err is not None and "lint_if_sibling_keys" in err, tpl
        # 文案必须点名**真正触发的指令**（`$switch`/`$raw` 没有 `$then`）
        assert f"`{directive}`" in err, (tpl, err)
        assert "$then" not in err or directive == "$if", (tpl, err)


def test_lint_sibling_keys_does_not_over_fire():
    """反方向：只有指令、没有并列普通键时不许误报（含 `$if` 无 `$then` 的既定例外）。"""
    from app.services.ai_assist import lint_template
    for tpl in ('{"$switch": [{"$else": 1}]}', '{"$raw": 5}',
                '{"$if": "true", "$then": 1}', '{"$set": {"x": 1}, "v": "${x}", "b": 2}',
                '{"status": 1, "$if": "x"}'):
        assert lint_template(tpl) is None, tpl


def test_lint_unknown_function_scans_the_shielded_text():
    """`lint_unknown_function` 必须扫**屏蔽区**（`$raw` 的值 / `$${` 转义），不许误拒。

    ⚠️ 这是同一函数里 8 条规则中**唯一**没走 `_shielded_text` 的一条，而
    `_shielded_text` 的 docstring 自己就写着"同一位置的另 4 条规则都走了屏蔽"。
    实测：`{"x": {"$raw": "${nope_fn(1)}"}}` 与 `{"x": "$${nope_fn(1)}"}` 引擎渲染**正常**，
    却被这条规则拦下来 → AI 生成白白重试一轮（2026-10-16 全局审计）。
    """
    from app.services.ai_assist import lint_template
    # 屏蔽区里的"函数调用"是字面量，不该拦
    assert lint_template('{"x": {"$raw": "${nope_fn(1)}"}}') is None
    assert lint_template('{"x": "$${nope_fn(1)}"}') is None
    # 真写在表达式里仍要拦
    assert "lint_unknown_function" in (lint_template('{"x": "${nope_fn(1)}"}') or "")


# ---------- 2026-10-17 审计：静态判定必须对真引擎 sound ----------

_STATIC_ENGINE_AGREEMENT_CASES = [
    # (模板, 引擎侧错误码；None 表示引擎应正常)
    ('{"$swtich": [{"$if": "true", "$then": 1}], "b": 2}', "unknown_directive"),
    ('{"$Repeat": 3, "a": 1}', "unknown_directive"),
    ('{"$iff": "true"}', "unknown_directive"),
    ('{"$raww": 1}', "unknown_directive"),
    ('{"$repeat": 3, "a": 1}', "unknown_directive"),
    ('{"name": "${faker.name}"}', "method_not_called"),
    ('{"name": "${faker.nosuchmember_zzz}"}', "unknown_faker_member"),
    # 反方向：合法的 `$` 业务字段与正常调用，两侧都不该报
    ('{"$oid": "507f1f77bcf86cd799439011"}', None),
    ('{"$schema": "https://json-schema.org/"}', None),
    ('{"$ref": "#/x"}', None),
    ('{"$id": "y"}', None),
    ('{"name": "${faker.name()}"}', None),
    ('{"a": 1}', None),
    # 2026-10-17 审计补：引擎会报、而静态侧原来一条都不覆盖的
    ("{\"a\": \"${faker.name|default('x')}\"}", "method_not_called"),   # 值位置（带过滤器）
    ('{"a": "${[faker.name]}"}', "method_not_called"),                  # 值位置（容器里）
    ("{\"a\": \"${faker.name or 'x'}\"}", "expression_error"),           # 值位置（布尔运算）
    ('{"a": "${1 +}"}', "template_syntax_error"),                       # 表达式语法错
    ('{"$switch": "x"}', "switch_invalid"),                             # 指令形状
    ('{"$set": "x"}', "set_invalid"),                                   # 指令形状
    # 2026-10-17 审计补：**条件位置**（`$if` / `$switch[].$if` 的值是裸表达式，
    # 没有 `${}`，所以基于 `${}` 的规则扫不到它们）
    ('{"$if": "faker.name", "$then": "A"}', "method_not_called"),
    ('{"$if": "faker.aba", "$then": "A"}', "method_not_called"),
    ('{"$switch": [{"$if": "faker.aba", "$then": 1}]}', "method_not_called"),
    ('{"$if": "1 +", "$then": "A"}', "template_syntax_error"),
    ('{"$if": "faker.locale", "$then": "A"}', None),      # 属性当条件：引擎正常
    # 2026-10-17 审计：`find_unknown_directives` 的**数组递归分支**原来零覆盖 ——
    # 删掉它，13 条用例全绿，而引擎对这两种形态都抛 unknown_directive
    ('{"a": [{"$swtich": 1}]}', "unknown_directive"),
    ('[{"$swtich": 1}]', "unknown_directive"),
]

#: ⚠️ **静态判不到的那一类**（如实记录，不是漏网）：
#: 引擎会报错、但**静态阶段原理上无法判定**的，不在这条不变量的射程内 ——
#:   `${nope_var}` / `{"$if": "nope_var"}` → `undefined_variable`
#:     （变量来自数据银行与请求上下文，静态阶段不知道有没有值）
#:   `${().__class__}` → `sandbox_violation`（要真求值才知道触发了沙箱）
#:   `["${repeat('abc')}", 1]` → `repeat_invalid_args`（要真求值才知道参数类型）
#: 这条不变量保证的是「**结构上可判**的错误，静态与引擎同口径」——
#: 别把它读成"lint 放行就一定能跑"（那从来不是真的，2026-10-17 审计指出我上一轮的
#: commit message 把它说过头了）。
#: 引擎码 → 静态侧**允许**的 lint 规则名 / validate code。
#: ⚠️ 这两张表是**契约钉子**（2026-10-17 守卫质量审计 n14/n15）：早先只断言
#: "lint 有返回 / validate codes 非空"，于是把规则名或 code 改成随便一个字符串都全绿
#: —— 而它们分别是 AI 修复回路取知识条目的键、前端编辑器高亮的键。
#: 值取自**实测**（引擎码 → 两侧实际报出的名字），不是照代码推的。
_LINT_RULE_FOR_ENGINE: dict[str | None, set[str | None]] = {
    None: {None},
    "unknown_directive": {"lint_unknown_directive"},
    "method_not_called": {"lint_faker_member_not_called"},
    "unknown_faker_member": {"lint_faker_member_not_called"},
    "expression_error": {"lint_faker_member_not_called"},
    "template_syntax_error": {"lint_expression_syntax"},
    "switch_invalid": {"lint_directive_shape"},
    "set_invalid": {"lint_directive_shape"},
}

_VALIDATE_CODES_FOR_ENGINE: dict[str, set[str]] = {
    # ⚠️ **没有 `None` 项**（2026-10-17 第 6 轮守卫质量审计 F6）：`engine_code is None`
    # 那一支走的是 `assert not codes`，永不下标取它 —— 留着会让人以为它在守东西。
    # 表缺键是**响亮**的 KeyError（审计实测），所以这张表不会静默放行。
    # `$repeat` 作为对象键：引擎 `unknown_directive`，validate 走更精准的
    # `repeat_misplaced` —— 同一个缺陷，两条文案（`_walk_validate` 里 `$repeat` 先 continue）
    "unknown_directive": {"unknown_directive", "repeat_misplaced"},
    "method_not_called": {"faker_member_not_called"},
    "unknown_faker_member": {"faker_member_not_called"},
    "expression_error": {"faker_member_not_called"},
    "template_syntax_error": {"expression_syntax"},
    "switch_invalid": {"switch_must_be_list"},
    "set_invalid": {"set_must_be_dict"},
}


@pytest.mark.parametrize("tpl,engine_code", _STATIC_ENGINE_AGREEMENT_CASES)
def test_static_lint_agrees_with_the_engine(tpl: str, engine_code: str | None) -> None:
    """**静态 lint 放行的模板，引擎不该因为它报错**（这条不变量必须成立）。

    ⚠️ 2026-10-17 审计实测：引擎变严（`unknown_directive` / `method_not_called` /
    `unknown_faker_member`）之后，`lint_template` 与 `_walk_validate` **都没跟上** ——
    于是「lint 说 OK、真跑 500」，静态判定不再 sound：AI 生成的模板会被 lint 放行、
    再在渲染时 500（白烧一轮）。

    这条守卫钉的是**两侧的一致性**（不是逐条规则）：引擎报错的必须被 lint 拦下，
    引擎正常的必须被 lint 放行。**反方向也要成立** —— 否则收紧 lint 会把
    合法的 `$oid` / `$schema` 也拦掉。
    """
    from app.services.ai_assist import lint_template
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    ctx = build_default_context()
    try:
        render_json(tpl, ctx)
        engine_failed = None
    except TemplateRenderError as e:
        engine_failed = e.code

    assert engine_failed == engine_code, f"引擎侧行为变了：{engine_failed} != {engine_code}"
    lint = lint_template(tpl)
    assert (lint is None) == (engine_code is None), (
        f"静态 lint 与引擎不同口径：引擎 {engine_failed!r}，lint {lint!r}"
    )
    # ⚠️ **规则名也要钉死**（2026-10-17 守卫质量审计 n15）：只判"有没有返回"时，
    # 把文案里的 `[lint_unknown_directive]` 改成 `[lint_BOGUS_zzz]` 全绿 ——
    # 而 AI 修复回路正是按规则名取知识条目的（改名 = 静默断掉回喂链路）。
    rule = lint.split("]")[0][1:] if lint and lint.startswith("[") else None
    assert rule in _LINT_RULE_FOR_ENGINE[engine_code], (
        f"lint 规则名与引擎码对不上：引擎 {engine_code!r} → lint {rule!r}"
    )


@pytest.mark.parametrize("tpl,engine_code", _STATIC_ENGINE_AGREEMENT_CASES)
def test_static_validate_agrees_with_the_engine(tpl: str, engine_code: str | None) -> None:
    """`/template/validate` 的静态 walker 也必须与引擎同口径（同上一条）。"""
    import json as _json

    from app.routers.template_tools import _walk_validate

    issues = []
    _walk_validate(_json.loads(tpl), "$", issues)
    codes = {i.code for i in issues}
    if engine_code is None:
        assert not codes, f"引擎正常却被静态校验拦下：{sorted(codes)}"
    else:
        # ⚠️ 断言 `codes` **非空**是不够的（2026-10-17 守卫质量审计 n14）：把 code 改成
        # `totally_wrong_code_zzz` 全绿。code 是前端 setMarkers 与 AI 回喂的契约，
        # 必须钉到**具体集合**（集合而不是单值：`$repeat` 走的是更精准的
        # `repeat_misplaced`，与引擎的 `unknown_directive` 同指一个缺陷）。
        assert codes, "引擎会报错，静态校验却放行"
        assert codes <= _VALIDATE_CODES_FOR_ENGINE[engine_code], (
            f"静态校验的 code 与引擎码对不上：引擎 {engine_code!r} → {sorted(codes)}"
        )


# ---------- 2026-10-17 审计 F-3 / F-4：静态校验的两条假阳性 ----------

_RAW_AND_PROPERTY_CASES = [
    # F-3：`$raw` 的**值不参与渲染**，所以它子树里的 `$` 键是数据不是指令
    ('{"$raw": {"$swtich": [1]}}', None),
    ('{"$raw": {"$repeat": [1, 2]}}', None),
    ('{"$raw": {"$thenn": [1]}}', None),
    # F-4：`${faker.locale}` 是**文档化的属性**（不是漏括号），引擎正常返回
    ('{"v": "${faker.locale}"}', None),
]


@pytest.mark.parametrize("tpl,engine_code", _RAW_AND_PROPERTY_CASES)
def test_static_checks_have_no_false_positives_on_raw_and_properties(
    tpl: str, engine_code: str | None
) -> None:
    """静态校验不许对**引擎能跑的模板**报错（两条实测假阳性）。

    ⚠️ 2026-10-17 审计：
    - **F-3**：新加的 `find_unknown_directives` **递归进了 `$raw` 子树**，而引擎与
      `_walk_validate` 都跳过它（`$raw` 的值原样输出、不参与渲染）。于是
      `{"$raw": {"$swtich": [1]}}` 出现**三方差分**：引擎 200 / validate OK / lint 报错
      —— 而 `$raw` 正是我们自己的错误文案教用户用的逃生口。
    - **F-4**：新加的"`${faker.X}` 少写调用"规则把 `${faker.locale}` 也拦了 ——
      它是引擎侧**刻意保留的非方法属性**（`faker_doc` 单独出条目、手册 §8.5 教它）。
      289 个公开成员里**唯一**一条"引擎正常但静态报错"就是它。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate
    from app.services.ai_assist import lint_template
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    try:
        render_json(tpl, build_default_context())
        engine_failed = None
    except TemplateRenderError as e:
        engine_failed = e.code
    assert engine_failed == engine_code, f"引擎侧行为变了：{engine_failed}"

    assert lint_template(tpl) is None, f"lint 假阳性：{lint_template(tpl)}"
    issues = []
    _walk_validate(_json.loads(tpl), "$", issues)
    assert not issues, f"validate 假阳性：{[i.code for i in issues]}"


# ---------------------------------------------------------------------------
# 静态判定对引擎必须 sound（2026-10-17 第 5 轮审计 N-3 / FP-4 / FP-2）
# ---------------------------------------------------------------------------


def test_raw_subtree_is_not_scanned_by_static_checks() -> None:
    """`$raw` 子树**不求值** → 静态也不能进去扫（第 5 轮 N-3）。

    引擎实测：`{"$raw": {"$if": "1 == == 2"}}` → `{"$if": "1 == == 2"}`（200）。
    早先三个扫描器（条件收集 / 坏形状 / 丢兄弟键）都递归进 `$raw`，把**字面文案**
    当表达式校验。
    """
    import json as _json

    from app.routers.mock import render_body_with_fallback
    from app.services.ai_assist import (
        _find_bad_directive_shape,
        _iter_if_conditions,
        lint_template,
    )
    from app.template.context import build_default_context

    ctx = build_default_context()
    # (模板, 引擎应输出的值) —— 期望值**显式写出**：`$raw` 返回的是它的**值**，
    # 不是整个模板（写这条时我第一版按"输出 == 模板"断言，自己踩了一次）。
    cases = [
        ('{"$raw": {"$if": "1 == == 2"}}', {"$if": "1 == == 2"}),
        ('{"$raw": {"$switch": 5}}', {"$switch": 5}),
        ('{"$raw": {"$raw": 1, "b": 2}}', {"$raw": 1, "b": 2}),
        ('{"$raw": {"$set": 5}}', {"$set": 5}),
        ('{"$raw": {"$swtich": 1}}', {"$swtich": 1}),
        ('{"a": {"$raw": {"$if": "1 == == 2"}}}', {"a": {"$if": "1 == == 2"}}),
        ('{"a": [{"$raw": {"$switch": 5}}]}', {"a": [{"$switch": 5}]}),
        # ⚠️ 2026-10-17 第 7 轮审计 ①：**新加的两条规则**（孤分支键 / 非首位 `$set`）
        # 一开始忘了跳过 `$raw` 子树 —— 而 `$raw` 正是我们自己的错误文案教用户用的
        # 逃生口，里面写 `$then` 是**字面数据**。引擎 200 而 lint 报错 = 合法模板被
        # AI 回路的门拦下。
        ('{"$raw": {"$then": 1}}', {"$then": 1}),
        ('{"$raw": {"a": 1, "$set": {"x": 1}}}', {"a": 1, "$set": {"x": 1}}),
        ('{"a": {"$raw": {"$then": {"secret": 1}}}}', {"a": {"$then": {"secret": 1}}}),
        ('{"$raw": [{"$else": 1}]}', [{"$else": 1}]),
    ]
    for tpl, expect in cases:
        assert lint_template(tpl) is None, tpl
        got = render_body_with_fallback(tpl, ctx, is_json_mode=True)
        assert _json.loads(got) == expect, f"{tpl} → {got}"
        doc = _json.loads(tpl)
        assert _iter_if_conditions(doc) == [], tpl
        assert _find_bad_directive_shape(doc) is None, tpl
    # 反方向：`$raw` 的**真兄弟键**仍要判（那才是真会被静默丢掉的键）
    assert lint_template('{"$raw": 1, "b": 2}') is not None
    # 反方向：`$raw` 之外的坏条件仍要收
    assert _iter_if_conditions(_json.loads('{"$if": "1 == == 2"}')) == ["1 == == 2"]


def test_json_escaped_expressions_are_not_syntax_errors() -> None:
    """JSON 字符串里的**转义**要先解码再校验（第 5 轮 FP-4）。

    引擎先 `json.loads` 解码再求值，静态却拿带反斜杠的原文去编译：
    `{"v": "${faker(\"en_US\").ein()}"}` 引擎 200，lint 却报 `template_syntax_error`。
    """
    from app.services.ai_assist import lint_template

    assert lint_template(r'{"v": "${faker(\"en_US\").ein()}"}') is None
    # 反方向：真语法错仍要拦
    assert lint_template('{"v": "${1 +}"}') is not None
    assert lint_template('{"v": "${request.json.a && 1}"}') is not None
    assert lint_template('{"v": "${faker.name}"}') is not None


def test_directive_typo_rule_accepts_legitimate_dollar_keys() -> None:
    """合法 `$` 业务键不许被当笔误（第 5 轮 FP-2 / N-6）。

    实测磁盘上真有这些键：`$$description`（setuptools 的 JSON schema，22 处）、
    `$ease-in`（CSS 值键）、`$价格`。原判据是"名字不是纯 ASCII 标识符 → 就是笔误"，
    于是这些全被拦；改成"先 NFKC + 去空白 + 折叠大小写，再比编辑距离"后同一批笔误
    仍兜得住。
    """
    from app.template.json_ast import looks_like_directive_typo

    for k in ("$价格", "$$description", "$ease-in", "$1", "$", "$a-b",
              "$oid", "$schema", "$in", "$id", "$gt", "$ne", "$or",
              # ⚠️ 2026-10-17 第 6 轮审计 F12：判据一度是"长度 4 且与 `$if` 距离 1"，
              # 于是这些**真实英文词 / 真实业务键**被当成笔误（真实标识符语料 diff 出来的
              # 全部新增误伤就是这批）。收紧成"指令名是**前缀** + 多 ≤2 个字符"后放行：
              "$gif", "$GIF", "$tif", "$rif", "$inf",
              "$repeats", "$repeal", "$repent", "$reseat", "$reheat", "$rebeat",
              "$setter", "$settings", "$setOnInsert", "$switch_case", "$raw_data",
              "$switchable", "$elsewhere", "$increment", "$nothing",
              # ⚠️ 2026-10-17 第 7 轮审计 ⑤：把 235,976 个词典词逐个加 `$` 前缀过
              # 判据，新拦下的 9 个里 `$setup` / `$switcher` 是像样的业务键名 ——
              # 收紧成"多 2 个字符时至少要有一个非字母数字"后它们放行，而 `$sett`
              # （多 1 个）、`$if..`（多两个点）仍拦得住。
              "$iffy", "$switched", "$setae", "$setal", "$seton", "$setup",
              "$switchel", "$switcher", "$thenal", "$thenar", "$thence"):
        assert not looks_like_directive_typo(k), k
    # ⚠️ 2026-10-17 第 6 轮审计 F10（回归面与对抗面**各自独立**报的）：
    # 判据原本在原文上判 `startswith("$")`，于是"归一化后才是 `$` 开头"的笔误静默透出
    # （引擎当普通数据原样输出）。改判据后，**引擎与静态走同一个函数**，两侧自动同口径。
    for k in (" $if", "\ufeff$if", "$\ufeffif", "\u200b$set", " $ifx"):
        assert looks_like_directive_typo(k), k
    # 反方向：不以 `$` 开头的普通键（含带 BOM / 零宽的）不许误伤
    for k in (" id", "\ufeffid", "a\ufeffb", "价格", "x y"):
        assert not looks_like_directive_typo(k), k
    # ⚠️ **同形字**（西里尔/希腊里与拉丁同形的字母）：`"$іf"`（西里尔 і）肉眼就是 `$if`，
    # 而引擎按字母精确匹配 → 静默当数据原样输出（守卫失效 + 泄漏）。NFKC 折不掉它们
    # （不同字母，不是兼容字符），所以有这张**有界**的折叠表。
    # 反方向：非拉丁语的**真实业务键**不许误伤（`$цена` / `$ім'я` / `$дата` …）。
    # ⚠️ 只对**指令名**成立：`$оr`（希腊 ο）折成 `$or` 后并不是指令（是 Mongo 运算符），
    # 所以它**不该**被拦 —— 判据折的是"像不像指令笔误"，不是"像不像某个 `$` 键"。
    # ⚠️ 表是**有界**的：下面这批是 2026-10-17 实测（20 个同形字候选）后补进去的，
    # 全表扫不出第三类缺口。`palochka ӏ` 故意不折（肉眼像 `l` 不像 `i`）。
    # ⚠️ `ᶤ` 那条钉的是**顺序**：归一化链是 `strip_invisibles → NFKC → translate(表)`，
    # NFKC 在前 —— 表里必须写 NFKC **之后**的形态（`ᶤ` U+1DA4 → `ɨ` U+0268）。
    for k in ("$іf", "$еlse", "$rаw", "$sеt", "$swіtch", "$thеn",
              "$ιf", "$ıf", "$ɪf", "$ɩf", "$ᶦf", "$ᶤf", "$ɨf"):
        assert looks_like_directive_typo(k), k
    for k in ("$ім'я", "$цена", "$дата", "$привет", "$ключ", "$ідентифікатор",
              "$сум", "$світ", "$тест", "$сайт", "$село", "$θεν", "$σεν"):
        assert not looks_like_directive_typo(k), k

    # ⚠️ **已知并接受的代价**（基线就有，不是本轮的）：编辑距离那条判据（长度≥4 的名）
    # 会连带拦下与指令名差一个字符的真实英文词 —— `$see` / `$sent` / `$sew` /
    # `$witch` / `$thin`（分别距 `$set` / `$switch` / `$then` 一格）、以及 `$ease`。
    # 第 7 轮审计 ⑤ 用 235,976 个词典词穷举确认了这批，并建议**不改**（收紧会放走
    # `$raww` / `$thne` 这类现实的替换/换位笔误）。
    # 注：`$iffy` / `$switched` 一类曾也在这一族里，第 7 轮把"多 2 个字符"收紧成
    # "多 2 个字符时至少一个非字母数字"后已经放行 —— 见上面 must-pass 列表。
    for k in ("$see", "$sent", "$sew", "$witch", "$thin", "$ease"):
        assert looks_like_directive_typo(k), k
    for k in ("$if ", "$ifx", "$if_", "$rep", "$swtich", "$İf", "$ifｅ",
              "$$if", "$if.", "$thenn", "$if ",
              # ⚠️ 下面四条是**删掉判据 (a) 之后重开的洞**（2026-10-17 守卫质量审计实测）：
              # 判据 (a)（"名字不是纯 ASCII 标识符就是笔误"）被删是因为它误伤了
              # `$$description` / `$ease-in` / `$价格`；删掉后这四个**静默透出**
              # （引擎 200 原样输出、lint 放行）—— 它们是"指令名上糊了垃圾"，
              # 由新的骨架规则（(e)）接住。
              "$$iff", "$if..", "$iff.", "$$swtich",
              # ⚠️ 前缀型笔误**允许"多 2 个字符"**（2026-10-17 第 6 轮审计 F12）：
              # `$sett`（`$set` 打重复）实测既不被 (c) 接住（与 `$then`/`$else` 距离 4）
              # 也不被"多 1 个"接住，而它是最常见的双重笔误形态。
              "$sett", "$sett_", "$setx", "$rawx", "$else_", "$then2", "$raw1",
              "$if-1", "$set_1", "$then_x",
              # ⚠️ 下面四个是**只有判据 (c)（编辑距离 ≤1）能抓**的样本（2026-10-17 第 6 轮
              # 守卫质量审计实测：删掉 (c) 时 53 条测试全绿 —— 而 (c) 是 187 个键的
              # **唯一**防线，例如 `$aw`（`$raw` 少一个 r）、`$.et`（`$set` 换一个字符）。
              # 骨架判据 (e) 抓不到它们（骨架 `aw` 与 `raw` 既非"相等"、也非"指令名是前缀"）。
              "$aw", "$baw", "$.et", "$eaw"):
        assert looks_like_directive_typo(k), k
    # ⚠️ `$rep` 拦的是 `$repeat` 的截断 —— 而 `$repeat` **不在 `_RESERVED_KEYS` 里**
    # （它不是引擎指令，是「数组首元素 `"${repeat(N)}"`」那个平台概念；前端编辑器曾
    # 把它高亮成指令，故一并按"教过的名字"拦）。所以 `{"$rep": ...}` 作为**业务键**
    # 会被 500 —— 这是**故意**的取舍：`$rep` 更像笔误而不是业务键。
    # 2026-10-17 守卫质量审计指出这条是"把实现细节写死"，记录在此，不改判据。


# ---------------------------------------------------------------------------
# 第 6 轮审计 F3 / F7 / F8：`$raw` 容器值、孤立分支键、非首位 `$set`
# ---------------------------------------------------------------------------


def test_raw_container_values_are_shielded_from_text_rules() -> None:
    """`$raw` 的值是**容器**时，里面的字符串也不能被文本规则扫到（F3）。

    ⚠️ 引擎对 `$raw` 的值整棵原样输出、不求值；而 `_shielded_text` 原来只屏蔽
    `isinstance(raw, str)` 的直接值 —— 容器里的字符串留在扫描文本里，
    `lint_unknown_function` / `lint_request_double_dot` / `find_bare_member_use`
    继续误报（第 6 轮审计实测）。
    """
    from app.services.ai_assist import lint_template

    for tpl in ('{"b": {"$raw": {"v": "${my_fn()}"}}}',
                '{"b": {"$raw": {"v": "${request..x}"}}}',
                '{"b": {"$raw": {"v": "${faker.name}"}}}',
                '{"b": {"$raw": [{"v": "${request..x}"}]}}'):
        assert lint_template(tpl) is None, tpl
    # ⚠️ **反方向**（2026-10-17 第 7 轮审计 ③）：屏蔽必须是**位置级**的。原来的实现是
    # 全文 `str.replace(值, " ")` —— `$raw` 里出现过的串，在模板**别处**的同名串也被
    # 一起抹掉，于是真正的错误被静默放行。改成按 `$raw` 值区间屏蔽后，外面那段照旧报。
    assert lint_template('{"ok": {"$raw": {"note": ["my_fn()"]}}, "bad": "${my_fn()}"}'), (
        "raw 外面的 ${my_fn()} 被一起屏蔽了 —— 屏蔽退回了全文替换"
    )
    assert lint_template('{"ok": {"$raw": "my_fn()"}, "bad": "${my_fn()}"}')
    assert lint_template('{"ok": {"$raw": "x"}, "bad": "${request..x}"}')
    # 只有 `$raw` 里出现时仍然不报
    assert lint_template('{"ok": {"$raw": {"note": ["my_fn()"]}}}') is None
    assert lint_template('{"ok": {"$raw": "my_fn()"}}') is None


@pytest.mark.parametrize("tpl,rule", [
    ('{"$then": 1, "a": 2}', "lint_orphan_branch_key"),
    ('{"$then": {"secret": 1}}', "lint_orphan_branch_key"),
    ('{"$else": 1, "a": 2}', "lint_orphan_branch_key"),
    ('{"a": {"$then": 1}}', "lint_orphan_branch_key"),
    ('{"a": 2, "$set": {"x": 1}}', "lint_set_not_first"),
])
def test_engine_silently_dropped_directives_are_flagged(tpl: str, rule: str) -> None:
    """引擎**静默丢掉**的指令必须被 lint 拦（F7）。

    ⚠️ 实测（`json_ast._eval_object`）：`{"$then": {"secret": 1}}` → `{}`
    （**整个 payload 消失**）、`{"$then": 1, "a": 2}` → `{"a": 2}`、
    `{"a": 2, "$set": {"x": 1}}` → `{"a": 2}`（`$set` 只在**第一个键**时生效）——
    三个检查点原本全静默。
    """
    from app.services.ai_assist import lint_template
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    try:
        render_json(tpl, build_default_context())
    except TemplateRenderError as e:  # pragma: no cover —— 这几条引擎都是 200 静默
        raise AssertionError(f"这条引擎不再静默了，判据该重看：{e.code}") from None
    lint = lint_template(tpl)
    assert lint and lint.startswith(f"[{rule}]"), f"{tpl} -> {lint}"


@pytest.mark.parametrize("tpl", [
    '{"$if": "true", "$then": 1}',
    '{"$set": {"x": 1}, "a": "${x}"}',
    '{"$switch": [{"$if": "1", "$then": 2}, {"$else": 3}]}',
    # 分支的 `$then` 里写 `$set` 是**合法**的（那是普通对象）
    '{"$switch": [{"$if": "1", "$then": {"$set": {"a": 1}, "v": "${a}"}}]}',
])
def test_legitimate_branch_and_set_shapes_are_not_flagged(tpl: str) -> None:
    """反方向：合法的 `$if`/`$then`、首位 `$set`、`$switch` 分支里的 `$else` 不许被误伤。"""
    from app.services.ai_assist import lint_template

    assert lint_template(tpl) is None, tpl


@pytest.mark.parametrize("tpl", [
    '{"$switch": [{"$set": {"a": 1}, "$if": "true", "$then": "${a}"}]}',
    '{"$switch": [{"$if": "true", "$set": {"a": 1}, "$then": 1}]}',
])
def test_set_inside_a_switch_branch_is_flagged(tpl: str) -> None:
    """`$switch` 分支里的 `$set` **无论排第几都不生效**，必须报（第 7 轮审计 ④）。

    ⚠️ 引擎的 `_eval_switch` 直接读 `br["$if"]` / `br.get("$then")`，分支 dict
    **从不经过** `_eval_object` → 分支里的 `$set` 一次都不执行：引用了它的 `${变量}`
    报未定义，不引用则连错都没有（`$set` 里的副作用白写）。而 `set_not_first` 给出的
    修法（"挪到第一个键"）在分支里**照做也没用**，所以单列一条规则。
    """
    from app.services.ai_assist import lint_template

    lint = lint_template(tpl)
    assert lint and lint.startswith("[lint_set_in_switch_branch]"), f"{tpl} -> {lint}"


def test_engine_lint_and_validate_agree_on_normalized_dollar_keys() -> None:
    """"归一化后才是 `$` 开头"的键：引擎 / lint / validate **三处必须同口径**（F10）。

    ⚠️ 2026-10-17 第 6 轮审计：判据在原文上判 `startswith("$")`，而引擎侧
    （`_reject_unknown_dollar_keys`）**自己又过滤一次** —— 于是 `" $if"`（前导空格）/
    `"\ufeff$if"`（BOM）被引擎当普通数据放行、静态却报 unknown_directive，
    **两侧结论相反**（静态判定不 sound）。修法是让"像不像笔误"只由
    `looks_like_directive_typo` 一个函数判，引擎那层不再前置过滤。
    """
    import json as _json

    from app.routers.template_tools import _walk_validate
    from app.services.ai_assist import lint_template
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    ctx = build_default_context()
    cases = [
        (" $if", True), ("\ufeff$if", True), ("$\ufeffif", True), ("\u200b$set", True),
        # ⚠️ `{"$if": 1}` / `{"$set": 1}` **不放在这里**（2026-10-17 第 7 轮守卫质量
        # 审计 ④）：它们的值不是字符串/对象，会命中**另一条**存量规则
        # （`if_literal_value` / `set_must_be_dict`），只能靠 `continue` 跳过 —— 那等于
        # 留两条"看起来在断言、实际全跳过"的空样本。它们由 `test_template_tools.py`
        # 里各自的规则用例覆盖。
        (" id", False), ("\ufeffid", False),
        # ⚠️ 前导**不可见字符**要按 Unicode 类别判，不是枚举字面量（第 7 轮审计 B1）：
        # `_norm_directive_key` 原来只删 BOM/ZWSP/WJ 三个字面量，而 Cf 类别有 170 个 ——
        # 补集里任意一个都能让"肉眼是 `$if`"的键静默落进普通数据（三处一致地静默）。
        # 这里逐个钉住，任何"退回字面量清单"的改动都会红。
        ("\u200c$if", True), ("\u200d$if", True), ("\xad$if", True),
        ("\u200e$if", True), ("\u202a$if", True), ("\u2061$if", True),
        ("\u034f$if", True), ("\ufe0f$if", True), ("\u115f$if", True),
        ("\u3164$if", True), ("\uffa0$if", True), ("\u200c$set", True),
        # 反方向：这些字符出现在**普通键**前面不许误伤
        ("\u200cid", False), ("\xadid", False), ("\u3164id", False),
        ("$oid", False), ("$schema", False), ("$in", False), ("价格", False),
    ]
    for key, should_fail in cases:
        tpl = _json.dumps({key: 1})
        try:
            render_json(tpl, ctx)
            engine_failed = False
        except TemplateRenderError:
            engine_failed = True
        lint = lint_template(tpl)
        issues: list = []
        _walk_validate(_json.loads(tpl), "$", issues)
        # `{"$if": 1}` 这类"值不是字符串"另有一条规则（if_literal_value，第 9 轮降成 warning），与这条无关
        assert engine_failed == should_fail, f"{key!r} 引擎行为不符预期"
        assert (lint is None) == (not should_fail), f"{key!r} lint={lint!r}"
        assert bool(issues) == should_fail, f"{key!r} validate={issues}"


def test_unpaired_raw_value_does_not_shield_the_rest_of_the_template() -> None:
    """`$raw` 值括号**不配对**时不许一路屏蔽到文末（第 8 轮审计 ③）。

    ⚠️ 我第 7 轮引入的回归：`_json_value_end` 扫不到配对时返回文末 → 后面**所有**文本规则
    （`request..` / 非内置函数…）静默失效，而基线在这些形态上全报得出来。
    修法：拿不准就**不屏蔽**（宁可误报这个 `$raw` 内容，也不让真错被吞掉）。
    """
    from app.services.ai_assist import lint_template

    # `$raw` 值里的 `{` 没闭合（整个模板也少一个 `}`）→ 值区间判不了 → **不屏蔽**
    # → 值外面的 `${my_fn()}` 要报。
    # ⚠️ 我第一版用例写的是 `{"$raw": {"a": ["${my_fn()}"}, "c": "${my_fn()}"}` —— 那个
    # 值的 `{` 其实**被末尾的 `}` 闭合了**（配对成功）→ 屏蔽到文末是**正确**的，
    # 于是断言失败。判"配对"要看**值自己**的括号，不是整个模板。
    tpl = '{"$raw": {"a": ["${my_fn()}"}, "c": "${my_fn()}"'
    assert lint_template(tpl), "值区间判不了时把后面整篇都屏蔽了（真错被吞）"
    # 反方向：值区间**能**判出来时，值里的东西照旧不报
    assert lint_template('{"$raw": {"a": "${my_fn()}"}}') is None


@pytest.mark.parametrize("tpl", [
    '{"$raw": ["x',                        # $raw 值是数组、里面字符串未闭合
    '{"$raw": {"a": "unterminated',        # 对象里字符串未闭合
    '{"$raw": {"a": {"b": "x',             # 嵌套
    '{"$raw": "x',                         # 顶层字符串未闭合
])
def test_raw_shielding_never_hangs(tpl: str) -> None:
    """`_json_value_end` 遇到未闭合字符串时**必须终止**（第 10 轮审计 P0-1）。

    ⚠️ 我第 8 轮把"未闭合字符串"的返回从 `n` 改成 `i`（不屏蔽），但容器分支里
    `j = _json_value_end(text, j)` 会**返回同一个 j** → `continue` → 又进同一个 `"` →
    **无限循环**。`_shield_raw_regions` 只被 `lint_template` 调，而它在 async 端点里
    **同步直调** → 一次请求就能把整个事件循环永久卡死（实测 3 种形态全挂）。
    修法：递归调用无进展（`nj <= j`）就返回起点（不屏蔽）。

    ⚠️ 用**线程 + 超时**断言，别让守卫自己把测试套件挂死。
    """
    import threading

    from app.services.ai_assist import lint_template

    done: list = []
    th = threading.Thread(target=lambda: done.append(lint_template(tpl)), daemon=True)
    th.start()
    th.join(5.0)
    assert not th.is_alive(), f"lint_template 在 {tpl!r} 上挂死了（死循环）"
    assert done == [None] or done, done


@pytest.mark.parametrize("key", ["$Ɪf", "$Ɩf", "$Ɨf"])
def test_uppercase_forms_of_tabled_homoglyphs_are_caught(key: str) -> None:
    """表里已收同形字的**大写形态**也要拦（第 10 轮审计 P1-5）。

    ⚠️ 归一化链原来是 `NFKC → translate(表) → strip → casefold` —— 表在 casefold
    **之前**查，于是"自身不在表里、但 casefold 后落进表键"的字符永远折不到：
    `$Ɪf`（U+A7AE，`ɪ` 的大写）casefold 后是 `$ɪf`，可表已经查过了 → 漏网 →
    引擎静默当数据、`$then` 内容被丢掉（实测 200）。换序成
    `NFKC → strip → casefold → translate` 一次修掉整类。
    """
    from app.template.json_ast import looks_like_directive_typo

    assert looks_like_directive_typo(key), key


@pytest.mark.parametrize("key", ["$iꜰ", "$iϝ", "$iք"])
def test_f_homoglyphs_are_caught(key: str) -> None:
    """`f` 的同形字也要拦（第 11 轮审计 ④）。

    ⚠️ 同形字表里原来**没有 `f` 的映射**，于是 `$iꜰ`(U+A730) / `$iϝ`(U+03DD) /
    `$iք`(U+0584) 全部漏网 —— 而 `$if` 只有 3 字符、被设计性排除在模糊规则外，
    于是引擎当数据、守卫静默失效（实测 200 且 `$then` 内容被丢）。
    """
    from app.template.json_ast import looks_like_directive_typo

    assert looks_like_directive_typo(key), key
