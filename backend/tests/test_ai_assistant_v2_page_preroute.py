"""/v2/plan 确定性预路由（spec §6.1）。

模板 / 前置步骤 / SQL 三类生成意图不进 V2 规划器：命中时直接返回
``task=null`` 的空计划，不落用户消息、不建任务、不调用规划模型；模板与
SQL 还带 ``generation={capability, page_kind}`` 供前端弹补充示例浮层。
其余能力（导航 / 查询 / 创建 / 删除）保持 V2 现有行为。

page_state 只作为**意图先验**：仅在 ``plan_capability`` 已经落到
``manual_answer`` 时，才用页面上下文把「再丰富一点」「再优化一下」升级成
模板 / SQL 生成；显式创建 / 删除 / 导航优先，不能被页面先验抢走。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret

_PLAN_URL = "/api/v1/ai/assistant/v2/plan"


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    """不依赖 shell 里的 SIMMOCK_AI_*：配置一律走测试里种下的个人配置行。"""
    import app.config as config_mod

    for key in ("SIMMOCK_AI_BASE_URL", "SIMMOCK_AI_API_KEY", "SIMMOCK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()
    yield
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        yield c


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


def _personal(owner: User, name: str, model: str = "m1") -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model=model,
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


async def _seed(session, username: str = "preroute1") -> User:
    """每个用例独立清库：显式种一个用户 + 可用的个人 AI 配置。"""
    user = await _user(session, username)
    # Task 4：/v2/plan 从服务端 DB 快照读权限；此文件测预路由/历史消息，
    # 不测权限拒绝，因此显式给该用户开四项，保持原有 baseline 语义。
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    session.add(_personal(user, f"{username}-cfg"))
    await session.commit()
    return user


_ZERO_STEPS_PLAN = """{
  "plan_version": "2",
  "goal": "Explain response templates",
  "summary": "This is a capability question; no tool is needed.",
  "steps": [],
  "clarifications": []
}"""


def _mock_llm(monkeypatch) -> dict[str, int]:
    """装一个返回 0 步计划的假规划模型，并返回调用计数。"""
    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return _ZERO_STEPS_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    return calls


def _forbid_llm(monkeypatch) -> None:
    """预路由命中时连规划模型都不该被调用。"""

    def boom(*args, **kwargs):
        raise AssertionError("pre-route must not call planner LLM")

    monkeypatch.setattr(ai_assist_mod, "_call_llm", boom)


def _editor_page(**overrides) -> dict:
    state = {
        "kind": "example_editor", "page_token": "t", "project_id": 1,
        "api_id": 10, "example_id": 20, "response_format": "json",
        "current_body": "{}", "readonly": False,
    }
    state.update(overrides)
    return state


def _bank_op_page(**overrides) -> dict:
    state = {
        "kind": "bank_op", "project_id": 1, "datasource_id": 3,
        "operation_id": 8, "current_sql": "SELECT 1", "readonly": False,
    }
    state.update(overrides)
    return state


@pytest.mark.pre_migration_v1("workbench")
async def test_template_intent_returns_generation_without_persisting(
    client, session, monkeypatch,
):
    user = await _seed(session)
    assert user.id

    _forbid_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "帮我生成响应模板",
        "page_state": _editor_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["task"] is None
    assert data["generation"]["capability"] == "generate_template"
    assert data["generation"]["page_kind"] == "example_editor"
    assert (await session.execute(select(AIMessage))).scalars().all() == []
    assert (await session.execute(select(AIWorkflowTask))).scalars().all() == []


@pytest.mark.pre_migration_v1("workbench")
async def test_editor_followup_is_upgraded_by_page_state(
    client, session, monkeypatch,
):
    await _seed(session)
    _forbid_llm(monkeypatch)

    # 只有 page_state 提供目标；消息本身不含「模板」名词。
    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "再丰富一点",
        "page_state": _editor_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["task"] is None
    assert data["generation"]["capability"] == "generate_template"
    assert data["generation"]["page_kind"] == "example_editor"


@pytest.mark.pre_migration_v1("bank_operation")
async def test_bank_op_sql_request_is_upgraded(client, session, monkeypatch):
    await _seed(session)
    _forbid_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "再优化一下",
        "page_state": _bank_op_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["task"] is None
    assert data["generation"]["capability"] == "generate_sql"
    assert data["generation"]["page_kind"] == "bank_op"


async def test_editor_page_does_not_hijack_explicit_create(
    client, session, monkeypatch,
):
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "创建一个接口并生成模板",
        "page_state": _editor_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None
    assert calls["n"] == 1  # 走 V2 规划，不被预路由劫持


@pytest.mark.parametrize("message", [
    "新增一个接口并生成模板",
    "添加一个接口，再生成模板",
    "建个接口并生成模板",
])
async def test_editor_page_does_not_hijack_create_verbs(
    client, session, monkeypatch, message,
):
    """创建口径与 `_CREATE_MULTI_RE` 对齐：新增/建立/添加/口语「建个」都算。"""
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": message,
        "page_state": _editor_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None, message
    assert calls["n"] == 1, message


async def test_bank_op_page_does_not_hijack_pure_query(
    client, session, monkeypatch,
):
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "SQL 怎么写",
        "page_state": _bank_op_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None
    # B2-01b 单入口契约：知识问句由 Router 判 answer，/v2/plan 直接返回
    # task=null + kind=answer（0 次规划器调用），前端按 kind 回落 /stream。
    # 预路由不得把它升级成生成卡；「不被劫持」的判据由「规划器被调 1 次」
    # 改成「answer 快路 + task 为空」。
    assert data["task"] is None
    assert data["kind"] == "answer"
    assert data["intent_reason"] == "read_question"
    assert calls["n"] == 0


@pytest.mark.parametrize("message", ["可以怎么优化", "可以告诉我怎么优化吗"])
@pytest.mark.parametrize("page_state", [
    pytest.param(_editor_page(), id="example_editor"),
    pytest.param(_bank_op_page(), id="bank_op"),
])
async def test_knowledge_question_is_not_upgraded(
    client, session, monkeypatch, message, page_state,
):
    """裸「可以」不是祈使：知识问句不能靠页面先验变成生成卡。"""
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": message,
        "page_state": page_state,
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None, message
    # 同上：知识问句走 answer 快路（task=null、kind=answer、0 次规划器），
    # 不是预路由生成卡，也不再依赖「规划器被调用」来证明没被劫持。
    assert data["task"] is None, message
    assert data["kind"] == "answer", message
    assert data["intent_reason"] == "read_question", message
    assert calls["n"] == 0, message


@pytest.mark.pre_migration_v1("steps")
async def test_pre_steps_intent_returns_null_task_without_generation(
    client, session, monkeypatch,
):
    """前置步骤只走 task=null；不返回 generation（补充示例浮层只服务 C4/C8）。"""
    await _seed(session)
    _forbid_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "给这个接口加前置步骤",
        "page_state": _editor_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["task"] is None
    assert data["generation"] is None
    assert (await session.execute(select(AIMessage))).scalars().all() == []
    assert (await session.execute(select(AIWorkflowTask))).scalars().all() == []


@pytest.mark.parametrize(
    "message",
    [
        "我想修改这个响应，做一个动态的，而不是现在静态的",
        "再丰富一点",
        "帮我生成响应模板",
        "再优化一下",
        "给这个接口加前置步骤",
    ],
)
async def test_v2_only_editor_dynamic_modification_stays_in_v2_planner(
    client, session, monkeypatch, message,
):
    """生产态（v2_only）在模板编辑页发送修改/生成/追问时不得被 V1 预路由甩给 /stream。"""
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": message,
        "page_state": _editor_page(),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None, message
    assert calls["n"] == 1, message


def _spy_planner_domain(monkeypatch) -> dict:
    """截获 build_planner_messages 的 domain 实参（路由→planner 的接线证据）。"""
    from app.services.ai_assistant.v2 import planner as planner_mod

    seen: dict = {}
    real = planner_mod.build_planner_messages

    def spy(*args, **kwargs):
        seen["domain"] = kwargs.get("domain")
        return real(*args, **kwargs)

    monkeypatch.setattr(planner_mod, "build_planner_messages", spy)
    return seen


async def test_planner_domain_is_none_for_create_project(
    client, session, monkeypatch,
):
    """32k 多阶段编排升级后全量传递工具 schema（domain=None），避免跨域隐藏工具。"""
    await _seed(session)
    _mock_llm(monkeypatch)
    seen = _spy_planner_domain(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "帮我新建一个项目",
    })
    assert res.status_code == 200, res.text[:500]
    assert seen, f"planner 未被调用（请求被短路）：{res.json()}"
    assert seen.get("domain") is None, seen


async def test_planner_domain_is_none_with_bank_op_page_state(
    client, session, monkeypatch,
):
    """全量工具 schema 模式下同样以 domain=None 进入规划，不被前置能力路由短路。"""
    await _seed(session)
    _mock_llm(monkeypatch)
    seen = _spy_planner_domain(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "把这个操作的名字改一下",
        "page_state": _bank_op_page(),
    })
    assert res.status_code == 200, res.text[:500]
    assert seen, f"planner 未被调用（请求被短路）：{res.json()}"
    assert seen.get("domain") is None, seen


async def test_planner_domain_is_none_for_explicit_write(
    client, session, monkeypatch,
):
    """显式写可能跨域（建项目 + 建接口），不做裁剪，保持全量。"""
    await _seed(session)
    _mock_llm(monkeypatch)
    seen = _spy_planner_domain(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "帮我新建一个接口",
    })
    assert res.status_code == 200, res.text[:500]
    assert seen.get("domain") is None, seen


async def test_readonly_editor_page_does_not_upgrade_followup(
    client, session, monkeypatch,
):
    """只读页面不提供编辑先验；按 /stream 的写权限门处理，不在 /plan 升级。"""
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "再丰富一点",
        "page_state": _editor_page(readonly=True),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None
    assert calls["n"] == 1  # 走 V2 规划，不被预路由劫持


async def test_invalid_page_state_is_ignored(client, session, monkeypatch):
    """严格类型：project_id 是字符串 → 整份 page_state 失败关闭，不升级。"""
    await _seed(session)
    calls = _mock_llm(monkeypatch)

    res = await client.post(_PLAN_URL, headers=_bearer("preroute1"), json={
        "message": "再丰富一点",
        "page_state": _editor_page(project_id="1"),
    })
    data = res.json()
    assert res.status_code == 200, res.text[:500]
    assert data["generation"] is None
    assert calls["n"] == 1  # 走 V2 规划，不被预路由劫持


def test_explicit_write_downgrades_generation_plan():
    """显式写/导航优先：基础结果是 generate_* 时降级为 manual_answer。

    这是给 /stream（Task 3）复用的内部判据；/v2/plan 预路由另有一道
    调用前短路。
    """
    from app.services.ai_assistant.capabilities import plan_capability_with_page

    plan = plan_capability_with_page(
        "创建一个接口并生成模板",
        {"api_id": 10},
        page_state={"page_kind": "example_editor", "project_id": 1, "api_id": 10},
    )
    assert plan.capability == "manual_answer"


def test_explicit_delete_is_not_upgraded_by_page_state():
    """基础判定是 manual_answer 时，显式删除也不能被页面先验改成生成。

    「删掉模板」是真正的删除请求：预路由跳过后交 V2 规划器，/stream 侧
    也必须拿到 manual_answer，而不是一张模板生成卡。
    """
    from app.services.ai_assistant.capabilities import plan_capability_with_page

    page_state = {
        "page_kind": "example_editor", "project_id": 1, "api_id": 10,
    }
    for message in ("删掉示例", "删掉模板", "移除模板"):
        plan = plan_capability_with_page(
            message, {"api_id": 10}, page_state=page_state,
        )
        assert plan.capability == "manual_answer", message


def test_template_field_edit_is_not_mistaken_for_template_delete():
    """「删掉模板里的字段」是改模板（删字段），不是删模板；必须升级生成。"""
    from app.services.ai_assistant.capabilities import plan_capability_with_page

    plan = plan_capability_with_page(
        "删掉模板里的字段",
        {"api_id": 10},
        page_state={
            "page_kind": "example_editor", "project_id": 1, "api_id": 10,
        },
    )
    assert plan.capability == "generate_template"


def test_imperative_knowledge_question_still_upgrades():
    """收紧知识问句门后，带「帮我」的祈使句仍然是编辑指令（反向钉）。"""
    from app.services.ai_assistant.capabilities import plan_capability_with_page

    plan = plan_capability_with_page(
        "可以帮我优化一下吗",
        {"api_id": 10},
        page_state={
            "page_kind": "example_editor", "project_id": 1, "api_id": 10,
        },
    )
    assert plan.capability == "generate_template"


def test_bank_op_operation_id_overrides_sql_mode():
    """页面里的 operation_id 决定 update/create，而不是靠消息里的改动词。"""
    from app.services.ai_assistant.capabilities import plan_capability_with_page

    plan = plan_capability_with_page(
        "生成 SQL 查询订单",
        {},
        page_state={
            "page_kind": "bank_op", "project_id": 1, "operation_id": 8,
        },
    )
    assert plan.capability == "generate_sql"
    assert plan.args["sql_mode"] == "update"

    no_op = plan_capability_with_page(
        "生成 SQL 查询订单",
        {},
        page_state={
            "page_kind": "bank_op", "project_id": 1, "operation_id": None,
        },
    )
    assert no_op.capability == "generate_sql"
    assert no_op.args["sql_mode"] == "create"
