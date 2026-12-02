"""C5 前置步骤生成的接线（意图 → 授权 → 生成 → diff 卡）。

与 C4/C8 同一套前提顺序，差别在「生成什么」：
- C4 生成响应模板正文（自由文本，模型写什么就是什么）；
- C5 只能从**本项目已有的数据银行操作**里选 id 并排序——模型输出是
  untrusted 的，op_id 必须逐个回查真值，编造的 id 一律不落卡。

本文件钉五件事：
1. 未授权只发 grant 卡，且**不调模型**；
2. 已授权出 payload_kind=pre_steps 的 diff 卡，before/after 都是 JSON 文本；
3. 模型编造 op_id → 不造卡（回落手册），不静默丢弃；
4. 项目里没有可用操作 → 不调模型、不造卡（没有可选项就不猜）；
5. 降级成 viewer 后不再生成（审计 I-1 同口径）。
"""
from __future__ import annotations

import json

import pytest

from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn

# B6-02 域 5：本文件钉的是迁移前 V1 的 C5 生成路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1("steps")

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


async def _seed(session, username: str, ops: bool = True):
    u = User(username=username, password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"c5{username}", name=f"proj-{username}", owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/c5")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id, name="ex", response_body='{"a":1}',
        pre_steps=[{"op_id": 9001}],
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    if ops:
        session.add_all([
            BankOperation(
                project_id=proj.id, name="查订单", op_type="db_query",
                sql_text="SELECT id FROM orders WHERE id = 1",
            ),
            BankOperation(
                project_id=proj.id, name="查用户", op_type="db_query",
                sql_text="SELECT id FROM users WHERE id = 1",
            ),
        ])
        await session.commit()
    return u, proj, api, ex


async def _grant(session, user, project, conv_id, capability, action):
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=project.id,
        capability=capability, action=action,
    ))
    await session.commit()


def _fake_generate(monkeypatch, steps: list[dict] | None = None,
                   explain: str = "先查订单，后查用户"):
    """替换 service 层 generate_pre_steps()：计数 + 记录入参，不真连模型。"""
    import app.services.ai_assist as ai_assist_mod

    calls: dict = {
        "n": 0, "intent": None, "allowed": None, "preferred": "unset",
    }

    async def fake(session_, project_id, intent, **kw):
        calls["n"] += 1
        calls["intent"] = intent
        calls["allowed"] = sorted(kw.get("allowed_ids") or [])
        calls["preferred"] = kw.get("preferred_config_id", "missing")
        if steps is None:
            return {"steps": [], "explain": "", "error": "模型无输出", "attempts": 1}
        return {"steps": steps, "explain": explain, "error": None, "attempts": 1}

    monkeypatch.setattr(ai_assist_mod, "generate_pre_steps", fake)
    return calls


def _ctx(proj, api):
    return {"route": "/api", "project_id": proj.id, "api_id": api.id}


async def _op_ids(session, project_id):
    from sqlalchemy import select

    rows = (await session.execute(
        select(BankOperation.id).where(BankOperation.project_id == project_id)
    )).scalars().all()
    return sorted(rows)


async def test_c5_unauthorized_returns_grant_card_without_calling_model(
    session, monkeypatch,
):
    """未授权：只发授权卡，模型一次都不能跑。

    变异锚点：授权键从 pre_steps 改成 response_template → 第一条红
    （C4 的授权不能替 C5 签票）。
    """
    calls = _fake_generate(monkeypatch, [{"op_id": 1}])
    u, proj, api, ex = await _seed(session, "c5a")
    conv = await create_global_conversation(session, user_id=u.id, title="t")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="给这个接口加前置步骤", locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None, "有 api_id 且有可用操作时应给出授权卡"
    assert a["kind"] == "grant", a
    assert a["capability"] == "pre_steps", a
    assert a["action"] == "update", "C5 与 preview_template_apply 同为 update"
    assert a["project_id"] == proj.id
    assert a["example_id"] == ex.id
    assert calls["n"] == 0, "未授权不得白跑模型"


async def test_c5_generates_diff_card_when_granted(session, monkeypatch):
    """已授权：出 payload_kind=pre_steps 的 diff 卡。

    after 是 JSON 文本（前端解析成数组后走 preview→签票→apply），
    before 是现有步骤的 JSON 文本（用户要能看到「改成什么」）。
    """
    ids = None
    u, proj, api, ex = await _seed(session, "c5b")
    ids = await _op_ids(session, proj.id)
    calls = _fake_generate(monkeypatch, [
        {"op_id": ids[0], "required": True},
        {"op_id": ids[1], "required": False, "fallback": {"v": 0}},
    ])
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps", "update")
    conv.selected_config_id = 4242
    await session.commit()

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="给这个接口加前置步骤", locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["payload_kind"] == "pre_steps", "前端靠它走 pre_steps 通道"
    assert calls["preferred"] == 4242, "会话选中的个人配置必须传给生成层"
    assert a["capability"] == "pre_steps"
    assert a["action"] == "update"
    assert a["project_id"] == proj.id
    assert a["example_id"] == ex.id
    assert json.loads(a["before"]) == [{"op_id": 9001}]
    # required=true 是引擎默认值，归一化时省略（语义等价，卡片更短）；
    # required=false 与 fallback 必须原样保留——那是可观察的语义差别。
    assert json.loads(a["after"]) == [
        {"op_id": ids[0]},
        {"op_id": ids[1], "required": False, "fallback": {"v": 0}},
    ]
    # 披露字段（与 C4/C8 卡同口径）
    assert a["project_name"] == proj.name
    assert a["api_path"] == "GET /c5"
    assert a["example_name"] == "ex"
    assert a["explain"] == "先查订单，后查用户"
    # 确认清单的可读形态（审计 I-4）：只给裸 op_id 用户没法核对
    assert a["steps_detail"] == [
        {"op_id": ids[0], "name": "查订单", "required": True},
        {"op_id": ids[1], "name": "查用户", "required": False},
    ]
    assert calls["n"] == 1
    assert calls["intent"] == "给这个接口加前置步骤"
    assert calls["allowed"] == ids, "只把本项目的操作 id 交给模型"


async def test_c5_hallucinated_op_id_falls_back(session, monkeypatch):
    """模型编造 op_id（不在本项目清单）：不造卡。

    变异锚点：删掉 allowed_ids 回查 → 本用例红（会把别人的/不存在的
    op_id 写进卡片，apply 时才炸或指向他人数据）。
    """
    u, proj, api, ex = await _seed(session, "c5c")
    _fake_generate(monkeypatch, [{"op_id": 424242, "required": True}])
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="给这个接口加前置步骤", locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "编造的 op_id 不得落卡"


async def test_c5_no_operations_does_not_call_model(session, monkeypatch):
    """项目里没有任何数据银行操作：没有可选项，不调模型、不造卡。

    变异锚点：删掉「操作清单为空」判断 → 本用例红（会拿空清单调模型）。
    """
    calls = _fake_generate(monkeypatch, [{"op_id": 1}])
    u, proj, api, ex = await _seed(session, "c5d", ops=False)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "pre_steps", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="给这个接口加前置步骤", locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert calls["n"] == 0, "没有候选操作时不该白跑模型"


async def test_c5_demoted_viewer_does_not_generate(session, monkeypatch):
    """只读成员：即使有授权行也不生成（写身份复核，审计 I-1 同口径）。"""
    calls = _fake_generate(monkeypatch, [{"op_id": 1}])
    owner, proj, api, ex = await _seed(session, "c5e")
    viewer = User(username="c5ev", password_hash="x")
    session.add(viewer)
    await session.commit()
    await session.refresh(viewer)
    session.add(ProjectMember(
        project_id=proj.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    conv = await create_global_conversation(session, user_id=viewer.id, title="t")
    await _grant(session, viewer, proj, conv.id, "pre_steps", "update")

    turn = await run_assistant_turn(
        session, viewer, conversation_id=conv.id,
        message="给这个接口加前置步骤", locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "只读成员不得触发生成"
    assert calls["n"] == 0


# ---------------------------------------------------------------------------
# 归一化纯函数：「模型输出 → 落库」的唯一判据，单独钉住
# ---------------------------------------------------------------------------
# 这些用例不碰 DB：判据本身错了，上面五个端到端用例可能全都「绿」
# （例如把编造的 op_id 静默过滤掉，卡片仍然生成，只是少了步骤）。

def test_c5_normalize_rejects_hallucinated_op_id():
    import pytest

    from app.errors import AppError
    from app.services.ai_assist import _normalize_pre_steps

    with pytest.raises(AppError):
        _normalize_pre_steps([{"op_id": 99}], {1, 2})


def test_c5_normalize_dedupes_and_caps_at_ten():
    import pytest

    from app.errors import AppError
    from app.services.ai_assist import _normalize_pre_steps

    # 重复 op_id 去重（保留首次出现）
    assert _normalize_pre_steps(
        [{"op_id": 1}, {"op_id": 2}, {"op_id": 1}], {1, 2},
    ) == [{"op_id": 1}, {"op_id": 2}]
    # 去重后超 10 条拒绝（与 PUT /examples 的 schema 同口径）
    with pytest.raises(AppError):
        _normalize_pre_steps(
            [{"op_id": i} for i in range(1, 12)], set(range(1, 12)))


def test_c5_normalize_keeps_string_false_as_optional():
    """模型把布尔写成字符串时，"false" 不能被当成 truthy。

    变异锚点：`if item.get("required") is False` 原样恢复 → 第一条红
    （可选步骤静默变必需，执行失败会 500）。
    """
    from app.services.ai_assist import _normalize_pre_steps

    assert _normalize_pre_steps(
        [{"op_id": 1, "required": "false"}], {1},
    ) == [{"op_id": 1, "required": False}]
    assert _normalize_pre_steps(
        [{"op_id": 1, "required": "true"}], {1},
    ) == [{"op_id": 1}]
    # 字符串形式的 op_id 也接受（模型常见输出形态）
    assert _normalize_pre_steps([{"op_id": "1"}], {1}) == [{"op_id": 1}]


def test_c5_intent_noun_and_verb():
    """意图：名词 × 动词；问句与「删除前置步骤」都不进 C5。

    变异锚点：把 C5 判断挪到 C4 之后 → 第一条红（「给模板加前置步骤」
    会去生成响应体）。
    """
    from app.services.ai_assistant.capabilities import plan_capability

    ctx = {"api_id": 7}
    assert plan_capability(
        "给这个接口加前置步骤", ctx).capability == "generate_pre_steps"
    assert plan_capability(
        "给模板加前置步骤", ctx).capability == "generate_pre_steps"
    assert plan_capability(
        "生成前置步骤", ctx).capability == "generate_pre_steps"
    # 问句走手册
    assert plan_capability(
        "怎么加前置步骤", ctx).capability == "manual_answer"
    # 删除不在 C5 动词表里（清空前置步骤是删除能力）
    assert plan_capability(
        "删除前置步骤", ctx).capability != "generate_pre_steps"
    # 没有 api_id：不猜目标，回落手册
    assert plan_capability("加前置步骤", {}).capability == "manual_answer"
    # 含 SQL 名词时让给 C8（审计 I-3）：「银行操作」这个名词太宽，
    # 不排掉就会把「改一下银行操作的 SQL」吞成 C5——而 C5 改不了 SQL。
    for text in ("生成银行操作的SQL", "改一下银行操作的SQL",
                 "优化银行操作" + "的SQL"):
        plan = plan_capability(text, ctx)
        assert plan.capability != "generate_pre_steps", (text, plan)


def test_c5_catalog_masks_secrets_before_leaving():
    """操作清单进模型前必须脱敏（审计 I-1）。

    数据银行列表页对同一份数据做掩码（token='***'），AI 路径不掩码就是
    权限倒置：只读成员看不到明文，却能让模型看到并回显到 explain。
    """
    from types import SimpleNamespace

    from app.services.ai_assist import _format_op_catalog

    ops = [
        SimpleNamespace(
            id=1, name="查用户", op_type="db_query",
            sql_text="SELECT * FROM users WHERE token='sk-abc123' AND password='p@ss'",
        ),
        SimpleNamespace(
            id=2, name="回调", op_type="http_request", http_method="GET",
            http_url="https://x.test/a?signature=abcdef&page=1",
        ),
    ]
    text = _format_op_catalog(ops)
    assert "sk-abc123" not in text, "SQL 里的口令必须掩码"
    assert "p@ss" not in text, "SQL 里的口令必须掩码"
    assert "abcdef" not in text, "URL query 里的签名必须掩码"
    # 清单本身仍可用：id / 名字 / 类型 / 非敏感部分都在
    assert "op_id=1" in text and "op_id=2" in text
    assert "查用户" in text and "db_query" in text
    assert "page=1" in text


def test_c5_normalize_does_not_crash_on_unicode_digits():
    """'²'.isdigit() 为真但 int() 抛 ValueError（审计 M-1）。

    那个 ValueError 不是 AppError，会穿透 generate_pre_steps 的
    ``except ReplyParseError`` 一路打到 SSE 端点 → 500。必须归成可回喂错误。
    """
    import pytest

    from app.errors import AppError
    from app.services.ai_assist import _normalize_pre_steps

    with pytest.raises(AppError):
        _normalize_pre_steps([{"op_id": "²"}], {1})
    with pytest.raises(AppError):
        _normalize_pre_steps([{"op_id": "５"}], {5})  # 全角数字同理
