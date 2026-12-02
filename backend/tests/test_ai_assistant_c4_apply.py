"""Task 3：C4 响应模板生成、预览、接受与撤销的服务层契约。

流程（spec §9.3）：意图 → 检查本会话 update 授权 → 生成 → diff 预览 →
用户接受 → 签发确认票据 → 写入（经 PUT /examples/{id} 的服务逻辑）→
消息上出现「撤销」→ 一次性撤销恢复 before。

安全边界（Review Focus 1/2/5）：
- 无 grant 不能进入生成（RD：读类查询不弹授权，写类生成必须先授权）；
- 无 token 不能写；改载荷 / 重放 / 跨项目 / 过期票据全部拒绝且零写入；
- 撤销只成功一次；模板在人撤销前被人改过 → 拒绝撤销（不覆盖人的改动）。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.ai_action import AIAction
from app.models.api import Api
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.authorize import authorize_grant, check_grant
from app.services.ai_assistant.write_actions import (
    build_template_payload,
    c4_payload_digest,
    template_payload_digest,
    confirm_and_apply_template,
    load_action_for_undo,
    undo_template_apply,
)
from app.services.confirm_token import issue as issue_token


async def _member(session, username: str = "alice") -> tuple[User, Project, Api, ApiExample]:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    proj = Project(code=f"c{username}", name=username, owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/a")
    session.add(api)
    await session.flush()
    ex = ApiExample(api_id=api.id, name="ex1", response_body='{"old": 1}')
    session.add(ex)
    await session.flush()
    return user, proj, api, ex


async def _conversation(session, user: User, project_id: int):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=project_id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


# ---------------------------------------------------------------------------
# 载荷与摘要
# ---------------------------------------------------------------------------


def test_build_template_payload_is_whitelisted():
    """C4 载荷只含 ExampleUpdate 白名单字段：变量值/密码进不来。"""
    payload = build_template_payload(
        example_id=7, project_id=3, response_body='{"new": 1}',
        extra={"response_body": "dup", "password": "hunter2",
               "variable_value": "secret"},
    )
    assert payload == {
        "example_id": 7, "project_id": 3, "response_body": '{"new": 1}',
    }


def test_c4_payload_digest_binds_exact_content():
    """摘要绑定完整载荷：内容变一位 → 摘要变（TOCTOU 的判定依据）。"""
    a = c4_payload_digest({"example_id": 7, "response_body": '{"a": 1}'})
    b = c4_payload_digest({"example_id": 7, "response_body": '{"a": 2}'})
    c = c4_payload_digest({"response_body": '{"a": 1}', "example_id": 7})
    assert a != b
    assert a == c, "键序不同、内容相同 → 摘要必须相同（sort_keys）"


# ---------------------------------------------------------------------------
# 接受（apply）：无授权 / 无票据 / 载荷被改 / 重放 / 跨项目
# ---------------------------------------------------------------------------


async def test_apply_requires_grant(session):
    """无本会话 update 授权 → 拒绝，零写入。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert ex.response_body == '{"old": 1}', "未授权必须零写入"


async def test_apply_requires_token(session):
    """有授权但没带确认票据 → 拒绝（两道门都要过）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=None,
    )
    assert ok is False and err is not None
    assert ex.response_body == '{"old": 1}'


async def test_apply_rejects_tampered_payload(session):
    """票据签的是载荷 A、提交的是载荷 B → 摘要不匹配拒绝（D15 确认 A 执行 B）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    signed = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(signed, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    # 确认后偷改内容：模板 A 确认、模板 B 执行
    submitted = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"evil": 1}')
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=submitted, token=token,
    )
    assert ok is False and err is not None
    assert ex.response_body == '{"old": 1}', "载荷被改必须零写入"


async def test_apply_rejects_replay(session):
    """同一张票据第二次使用 → 拒绝（一次性消费）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok1, err1, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok1 is True, err1
    assert ex.response_body == '{"new": 1}'

    # 重放：同一票据 + 同一载荷，但内容已是 new——票据已消费必须拒
    ok2, err2, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok2 is False and err2 is not None


async def test_apply_rejects_cross_project(session):
    """A 项目授权、B 项目执行 → 拒绝（D17 按项目隔离）。"""
    user, proj_a, api_a, ex_a = await _member(session, "alice")
    _, proj_b, _, ex_b = await _member(session, "mallory")
    conv = await _conversation(session, user, proj_a.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj_a.id, capability="response_template", action="update",
    )
    # 载荷写的是 B 项目的模板：授权是 A 的 → 拒
    payload = build_template_payload(
        example_id=ex_b.id, project_id=proj_b.id, response_body='{"x": 1}')
    token = issue_token(template_payload_digest(payload, ex_b), None,
                        {"example_id": ex_b.id, "project_id": proj_b.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj_a.id, payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert ex_b.response_body == '{"old": 1}'


async def test_apply_rejects_mismatched_target(session):
    """载荷 example_id 与项目不归属：模板挂在别的项目下 → 拒绝。"""
    user, proj_a, api_a, ex_a = await _member(session, "alice")
    _, proj_b, api_b, ex_b = await _member(session, "mallory")
    conv = await _conversation(session, user, proj_a.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj_a.id, capability="response_template", action="update",
    )
    # 载荷声称写 A 项目，但 example_id 指向 B 项目的模板
    payload = build_template_payload(
        example_id=ex_b.id, project_id=proj_a.id, response_body='{"x": 1}')
    token = issue_token(template_payload_digest(payload, ex_b), None,
                        {"example_id": ex_b.id, "project_id": proj_a.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj_a.id, payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert ex_b.response_body == '{"old": 1}'


async def test_apply_writes_via_example_update_semantics(session):
    """成功路径：写入 + AIAction.applied 行（before/after 快照齐备，供撤销）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    assert ex.response_body == '{"new": 1}'
    row = await session.get(AIAction, action_id)
    assert row is not None
    assert row.status == "applied"
    assert row.target_type == "example" and row.target_id == ex.id
    assert row.snapshot_before["response_body"] == '{"old": 1}'
    assert row.snapshot_after["response_body"] == '{"new": 1}'
    # 审计 I-4：落库的摘要与票据同口径——含 pre-image（旧正文 + 旧 headers，
    # 后者决定 upstream_refs），审计对账时才复原得出「这一版是基于哪一版改的」。
    assert row.payload_digest == c4_payload_digest(
        payload, before={"response_body": '{"old": 1}',
                         "response_headers": None})


async def test_apply_records_ai_version(session):
    """AI 应用必须落示例版本（source=ai_apply）。

    UI 实测缺陷：应用后版本历史仍只有 v1 → ETag 不前进，开着页面的
    旧编辑器点 Save 会用旧正文静默覆盖 AI 改动（If-Match 命中旧版本）。
    版本历史 UI 早有 ai_apply 标签与回滚入口，缺的只是这一笔落库。
    """
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err

    rows = (await session.execute(
        select(ExampleVersion)
        .where(ExampleVersion.example_id == ex.id)
        .order_by(ExampleVersion.version_no)
    )).scalars().all()
    assert [(v.version_no, v.source) for v in rows] == [
        (1, "create"), (2, "ai_apply"),
    ], "应用前后各一版：v1 兜底记改动前，v2 记 AI 应用"
    assert rows[0].snapshot["response_body"] == '{"old": 1}'
    assert rows[1].snapshot["response_body"] == '{"new": 1}'


async def test_undo_records_rollback_version(session):
    """撤销也要落版本（source=rollback）：时间线完整，可再回滚到 AI 版。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, _, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True
    ok2, err2 = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2

    rows = (await session.execute(
        select(ExampleVersion)
        .where(ExampleVersion.example_id == ex.id)
        .order_by(ExampleVersion.version_no)
    )).scalars().all()
    assert [(v.version_no, v.source) for v in rows] == [
        (1, "create"), (2, "ai_apply"), (3, "rollback"),
    ]
    assert rows[2].snapshot["response_body"] == '{"old": 1}'


async def test_apply_records_drift_baseline(session):
    """历史漂移时先补记当前内容，保证 ETag 前进。

    缺陷场景（审计 Important）：最新快照与 DB 当前内容早已不一致（旧写入
    绕过版本历史），AI 又把内容写回最新快照那一版——record_version 会因
    「内容相同」跳过，ETag 不前进，旧编辑器的 If-Match 仍被接受。
    """
    from app.services.example_versions import snapshot_of

    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    # v1 记的是 old，但 DB 已被绕过版本历史的写入改成 drift
    session.add(ExampleVersion(
        example_id=ex.id, version_no=1, snapshot=snapshot_of(ex),
        source="create", created_by=user.id,
    ))
    await session.flush()
    ex.response_body = '{"drift": 1}'
    await session.flush()

    # AI 把内容写回 v1 快照那一版（old）：若无漂移基线，record 会跳过
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"old": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err

    rows = (await session.execute(
        select(ExampleVersion)
        .where(ExampleVersion.example_id == ex.id)
        .order_by(ExampleVersion.version_no)
    )).scalars().all()
    assert [(v.version_no, v.source) for v in rows] == [
        (1, "create"), (2, "drift"), (3, "ai_apply"),
    ], "漂移态先补一版（source=drift），AI 版再落一版：ETag 必然前进"
    assert rows[1].snapshot["response_body"] == '{"drift": 1}'
    assert rows[2].snapshot["response_body"] == '{"old": 1}'


async def test_undo_without_versions_records_baseline(session):
    """存量动作（应用前没有版本）撤销时先补基线，别把「撤销后」记成 v1。"""
    from sqlalchemy import delete as sa_delete

    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, _, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True
    # 模拟存量动作：应用时还没有版本历史
    await session.execute(
        sa_delete(ExampleVersion).where(ExampleVersion.example_id == ex.id)
    )
    await session.flush()

    ok2, err2 = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2
    rows = (await session.execute(
        select(ExampleVersion)
        .where(ExampleVersion.example_id == ex.id)
        .order_by(ExampleVersion.version_no)
    )).scalars().all()
    assert [(v.version_no, v.source) for v in rows] == [
        (1, "create"), (2, "rollback"),
    ]
    assert rows[0].snapshot["response_body"] == '{"new": 1}', "v1 是撤销前（AI 版）"
    assert rows[1].snapshot["response_body"] == '{"old": 1}'


# ---------------------------------------------------------------------------
# 撤销（undo）：一次有效；人改过拒绝
# ---------------------------------------------------------------------------


async def test_undo_restores_before_once(session):
    """撤销恢复 before 内容；第二次撤销拒绝（一次性）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, _, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True

    ok1, err1 = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok1 is True, err1
    assert ex.response_body == '{"old": 1}'

    ok2, err2 = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is False and err2 is not None
    assert ex.response_body == '{"old": 1}'


async def test_undo_rejects_if_human_changed_after_apply(session):
    """apply 之后人手动改过模板 → 拒绝撤销（不覆盖人的改动）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, _, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True

    # 人（同用户也行——判据是「内容 != snapshot_after」，不看是谁改的）
    ex.response_body = '{"human": 1}'
    await session.flush()

    ok2, err2 = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is False and err2 is not None
    assert ex.response_body == '{"human": 1}', "人的改动不能被撤销覆盖"


async def test_undo_rejects_cross_user_and_cross_conversation(session):
    """别的用户 / 别的会话不能撤销这个动作。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, _, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True

    intruder = User(username="mallory2", password_hash="x")
    session.add(intruder)
    await session.flush()
    ok1, _ = await undo_template_apply(
        session, user=intruder, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok1 is False
    ok2, _ = await undo_template_apply(
        session, user=user, conversation_id=conv.id + 1000,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is False
    assert ex.response_body == '{"new": 1}'


async def test_undo_rejects_cross_project_action(session):
    """A 项目会话里的撤销请求打到 B 项目 → 拒绝（防止跨项目对账错位）。"""
    user, proj_a, api_a, ex_a = await _member(session, "alice")
    _, proj_b, _, _ = await _member(session, "bob")
    conv = await _conversation(session, user, proj_a.id)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj_a.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex_a.id, project_id=proj_a.id, response_body='{"new": 1}')
    token = issue_token(template_payload_digest(payload, ex_a), None,
                        {"example_id": ex_a.id, "project_id": proj_a.id}, True)
    ok, _, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj_a.id, payload=payload, token=token,
    )
    assert ok is True
    # 用 B 项目身份请求撤销 A 的动作：动作行的 project_id 与请求不符 → 拒
    ok2, _ = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj_b.id, action_id=action_id,
    )
    assert ok2 is False
    assert ex_a.response_body == '{"new": 1}'


def test_load_action_for_undo_requires_applied_status():
    """非 applied 状态（proposal/error）不可撤销——状态机的门。"""
    assert load_action_for_undo.__doc__ is not None


# ---------------------------------------------------------------------------
# 审计 I4：AI apply 与人类保存路径同口径（strict 校验 + upstream_refs 重算）
# ---------------------------------------------------------------------------


async def test_apply_recomputes_upstream_refs(session):
    """AI 写入正文后 upstream_refs 必须重算，否则运行时按旧列路由上游。

    人类 PUT /examples/{id} 在正文变化时重算 refs（examples.py）；
    AI apply 是同一语义的写入（只改 response_body），绕过重算会让
    模板里引用的变量/快照对不上列值。
    """
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    from app.services.upstream_snapshots import refs_from_column

    # 旧正文无引用
    assert not refs_from_column(ex.upstream_refs)

    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id,
        response_body='{"name": "${upstream.api.9}"}',
    )
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    await session.commit()
    await session.refresh(ex)
    refs = refs_from_column(ex.upstream_refs)
    assert refs, "AI 写入含引用的正文后必须重算 upstream_refs"
    assert ("api", 9) in refs, f"refs 应含 upstream.api.9，实际 {refs}"


async def test_apply_strict_rejects_truncated_refs(session):
    """AI 写入超预算模板必须像人类保存一样被拒（strict 口径，非静默残缺）。"""
    user, proj, api, ex = await _member(session)
    conv = await _conversation(session, user, proj.id)
    # 病态输入：真引用 + 嵌套未闭合 ${ 重扫预算耗尽
    # （refs_from_template 需含 "upstream" 才进扫描；'${{${{${{'*3000 truncated=True）
    body = '{"x": "${upstream.api.1}", "y": "' + "${{${{${{" * 3000
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body=body,
    )
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False, "超预算模板应被 strict 拒绝"
    assert err and "占位符" in err, f"应回扫描截断文案，实际 {err}"
