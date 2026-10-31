"""Task 5：C6 创建项目的服务层契约。

流程（spec §9.4）：RBAC（创建项目当前对所有已登录用户开放）→ 请求 AI
代办 create 授权 → 收集 code/name（缺项返回表单状态，不调模型猜值）→
确认卡（票据绑定表单摘要）→ 执行（复用 create_project 语义：查重 →
建行 → 审计）→ 返回项目路由。

D8：同会话第二次创建不再问授权（grant 留存），只重确认；跨会话授权
不可复用（M5）。
"""
from __future__ import annotations

import pytest

from app.models.ai_action import AIAction
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.write_actions import (
    build_project_payload,
    c4_payload_digest,
    confirm_and_create_project,
    undo_project_create,
)
from app.services.confirm_token import issue as issue_token


async def _user(session, username: str = "c6user") -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _conv(session, user: User):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=None, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


def test_project_payload_whitelist_and_defaults():
    """C6 载荷：code/name 必填；未收集到的可选字段不进载荷（表单状态）。"""
    p = build_project_payload(code="demo", name="演示项目")
    assert p["code"] == "demo" and p["name"] == "演示项目"
    assert p["creating"] is True
    assert set(p) <= {"code", "name", "description", "is_public", "creating"}
    with pytest.raises(ValueError):
        build_project_payload(code="ab", name="x")  # code <3 字符
    with pytest.raises(ValueError):
        build_project_payload(code="包含中文", name="x")  # pattern 白名单外
    with pytest.raises(ValueError):
        build_project_payload(code="", name="x")


async def test_c6_requires_create_grant(session):
    """无 create 授权 → 拒绝零写入（D9 两道门之二）。"""
    user = await _user(session)
    conv = await _conv(session, user)
    payload = build_project_payload(code="proj1", name="项目一")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is False and err is not None
    rows = (await session.execute(
        Project.__table__.select().where(Project.code == "proj1")
    )).fetchall()
    assert not rows, "未授权必须零写入"


async def test_c6_duplicate_code_rejected(session):
    """重复 code → 拒绝（与 POST /projects 同口径 409 语义）。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    existing = Project(code="dup01", name="已有", owner_id=user.id)
    session.add(existing)
    await session.flush()

    payload = build_project_payload(code="dup01", name="新项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert "已存在" in (err or "")


async def test_c6_no_token_rejected(session):
    """授权过但没带确认票据 → 拒绝。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="notok1", name="项目")
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=None,
    )
    assert ok is False and err is not None


async def test_c6_happy_path_creates_and_audits(session):
    """成功路径：建项目（owner=用户）+ applied 行 + 可撤销删除。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="ok01proj", name="正式项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    proj = (await session.execute(
        Project.__table__.select().where(Project.code == "ok01proj")
    )).mappings().first()
    assert proj is not None
    assert proj["owner_id"] == user.id
    row = await session.get(AIAction, action_id)
    assert row.status == "applied"
    assert row.capability == "project"
    assert row.target_id == proj["id"]
    assert row.snapshot_after["code"] == "ok01proj"

    # 撤销：删掉新建项目（一次性）
    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is True, err2
    gone = (await session.execute(
        Project.__table__.select().where(Project.code == "ok01proj")
    )).first()
    assert gone is None


async def test_c6_second_create_same_session_no_regrant(session):
    """同会话第二次创建：授权仍在（不新增行），只重确认（D8）。"""
    user = await _user(session)
    conv = await _conv(session, user)
    from app.models.ai_capability_grant import AICapabilityGrant
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    for i in range(2):
        payload = build_project_payload(code=f"multi{i}ok", name=f"项目{i}")
        token = issue_token(
            c4_payload_digest(payload), None, {"account": user.id}, True,
        )
        ok, err, _ = await confirm_and_create_project(
            session, user=user, conversation_id=conv.id,
            payload=payload, token=token,
        )
        assert ok is True, err
    grants = (await session.execute(
        AICapabilityGrant.__table__.select().where(
            AICapabilityGrant.user_id == user.id)
    )).fetchall()
    assert len(grants) == 1, f"授权应幂等只有一行，实际 {len(grants)}"


async def test_c6_grant_not_reusable_across_conversations(session):
    """会话 A 的授权在会话 B 不可用（M5）。"""
    user = await _user(session)
    conv_a = await _conv(session, user)
    conv_b = await _conv(session, user)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv_a.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="cross01x", name="跨会话")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, _ = await confirm_and_create_project(
        session, user=user, conversation_id=conv_b.id,
        payload=payload, token=token,
    )
    assert ok is False and err is not None


async def test_c6_undo_rejects_when_project_has_apis(session):
    """项目被建后加了接口 → 撤销拒绝交给人处理（不静默清别人的数据）。"""
    user = await _user(session, "c6guard")
    conv = await _conv(session, user)
    from app.models.api import Api
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="guarded1", name="有数据项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    action = await session.get(AIAction, action_id)
    # 项目里长出了接口（人开始用了）
    session.add(Api(project_id=action.target_id, directory_id=0,
                    method="GET", path="/x"))
    await session.flush()
    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is False and err2 is not None
    still = (await session.execute(
        Project.__table__.select().where(Project.code == "guarded1")
    )).first()
    assert still is not None, "有数据的项目不能被静默删除"


@pytest.mark.parametrize("kind,label", [
    ("variable", "变量"),
    ("operation", "数据银行操作"),
    ("datasource", "数据源"),
    ("directory", "目录"),
    ("asset", "附件"),
    ("comment", "评论"),
    ("member", "项目成员"),
    ("token", "API Token"),
    ("conversation", "AI 会话"),
    ("ai_config", "项目 AI 配置"),
    ("ai_config_grant", "AI 配置授权"),
    ("ai_config_user_grant", "AI 配置用户授权"),
    ("datasource_preset_grant", "数据源预设授权"),
    ("datasource_user_grant", "数据源授权"),
    ("upstream_snapshot", "上游快照"),
    ("ai_usage", "AI 用量"),
    ("ai_capability_grant", "AI 能力授权"),
])
async def test_c6_undo_rejects_when_project_has_other_data(session, kind, label):
    """建项目后长了任何一类级联数据都要拒绝撤销（审计 P1-1）。

    检查集合必须与 cascade_delete_projects 的删除集合一致：少一张表，
    撤销就等于静默清掉别人建项目后新增的那类数据。每个分支一条用例，
    避免「删掉某个检查后整套件仍然全绿」。
    """
    from app.models.ai_config import AIConfig
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.models.ai_conversation import AIConversation
    from app.models.asset import Asset
    from app.models.ai_capability_grant import AICapabilityGrant
    from app.models.ai_usage import AIUsage
    from app.models.bank_operation import BankOperation
    from app.models.bank_variable import BankVariable
    from app.models.comment import Comment
    from app.models.data_source import DataSource
    from app.models.datasource_preset import DataSourcePreset
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.models.directory import Directory
    from app.models.preset_grant import AIConfigGrant, DataSourcePresetGrant
    from app.models.project import ProjectMember
    from app.models.project_token import ProjectApiToken
    from app.models.upstream_snapshot import UpstreamSnapshot
    from app.services.ai_assistant.authorize import authorize_grant

    user = await _user(session, f"c6g{kind}")
    conv = await _conv(session, user)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code=f"guard{kind}", name="有数据项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    action = await session.get(AIAction, action_id)
    pid = action.target_id

    system_cfg_id = None
    if kind in ("ai_config_grant", "ai_config_user_grant"):
        sys_cfg = AIConfig(scope="system", project_id=None, name="sys",
                           base_url="http://x", model="m")
        session.add(sys_cfg)
        await session.flush()
        system_cfg_id = sys_cfg.id
    preset_id = None
    if kind in ("datasource_preset_grant", "datasource_user_grant"):
        preset = DataSourcePreset(name="p1")
        session.add(preset)
        await session.flush()
        preset_id = preset.id

    if kind == "variable":
        row = BankVariable(
            project_id=pid, api_id=None, name="g1", value="1",
            scope="global", source="手动",
        )
    elif kind == "operation":
        row = BankOperation(
            project_id=pid, name="op1", op_type="db_query",
            sql_text="SELECT 1",
        )
    elif kind == "datasource":
        row = DataSource(
            project_id=pid, name="ds1", db_type="mysql", host="127.0.0.1",
            port=3306, database_name="demo", username="u", password_enc="enc",
        )
    elif kind == "directory":
        row = Directory(project_id=pid, name="d1")
    elif kind == "asset":
        row = Asset(project_id=pid, name="a1", mime="text/plain",
                    filename="a.txt")
    elif kind == "comment":
        row = Comment(project_id=pid, user_id=user.id, body="hi")
    elif kind == "member":
        row = ProjectMember(project_id=pid, user_id=user.id)
    elif kind == "token":
        row = ProjectApiToken(project_id=pid, name="t1",
                              token_hash="a" * 64)
    elif kind == "conversation":
        row = AIConversation(project_id=pid, user_id=user.id, scope="global",
                             kind="assistant", title="t")
    elif kind == "ai_config":
        row = AIConfig(scope="project", project_id=pid, name="pcfg",
                       base_url="http://x", model="m")
    elif kind == "ai_config_grant":
        row = AIConfigGrant(system_config_id=system_cfg_id, project_id=pid,
                            granted_by=user.id)
    elif kind == "ai_config_user_grant":
        row = AIConfigUserGrant(system_config_id=system_cfg_id,
                                project_id=pid, user_id=user.id,
                                granted_by=user.id)
    elif kind == "datasource_preset_grant":
        row = DataSourcePresetGrant(preset_id=preset_id, project_id=pid)
    elif kind == "datasource_user_grant":
        row = DataSourceUserGrant(preset_id=preset_id, project_id=pid,
                                  user_id=user.id)
    elif kind == "ai_usage":
        row = AIUsage(project_id=pid, user_id=user.id, model="m",
                      total_tokens=1)
    elif kind == "ai_capability_grant":
        row = AICapabilityGrant(
            user_id=user.id, conversation_id=conv.id, project_id=pid,
            capability="sql", action="create")
    else:
        row = UpstreamSnapshot(project_id=pid, api_id=999999,
                               example_id=999999, status_code=200, body="{}")
    session.add(row)
    await session.flush()

    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is False, "有用户数据的项目不能被静默级联删除"
    assert label in (err2 or ""), err2
    still = (await session.execute(
        Project.__table__.select().where(Project.code == f"guard{kind}")
    )).first()
    assert still is not None


async def test_c6_undo_rejects_after_ownership_transfer(session):
    """项目转让后，原创建人不得再撤销（跨用户删项目）。

    第三轮审计 P1-2：``undo_project_create`` 只按 id 取项目，不校验 owner；
    路由层的成员校验又对 project 级动作（project_id=NULL）跳过。A 建项目 →
    转让给 B → 移除 A 后，A 仍能把 B 的项目整个删掉。
    """
    from sqlalchemy import delete, select, update

    from app.models.project import ProjectMember
    from app.services.ai_assistant.authorize import authorize_grant

    user = await _user(session)
    other = await _user(session, "c6other")
    conv = await _conv(session, user)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="transfer1", name="转让项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    action = await session.get(AIAction, action_id)
    pid = action.target_id

    # 转让给 other，并移除原 owner 的成员关系（若建项目时自动加过）
    await session.execute(
        update(Project).where(Project.id == pid).values(owner_id=other.id)
    )
    await session.execute(
        delete(ProjectMember).where(
            ProjectMember.project_id == pid,
            ProjectMember.user_id == user.id,
        )
    )
    await session.commit()

    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is False, "非 owner 撤销成功 —— 跨用户删掉了别人的项目"
    assert err2 and "归属" in err2, err2
    still = (await session.execute(
        select(Project.id).where(Project.id == pid)
    )).scalar_one_or_none()
    assert still == pid, "撤销被拒后项目必须还在"


async def test_c6_undo_rejects_when_target_id_reused(session):
    """项目行被删后又复用同一 id：撤销必须拒绝，不能删掉「另一个项目」。

    第三轮审计 P1-2 的附带建议：动作只记 target_id，删库重建/手工改库后
    同 id 可能对应完全不同的项目。以动作签发时的 code/name 快照为准。
    """
    from sqlalchemy import delete, select

    from app.services.ai_assistant.authorize import authorize_grant

    user = await _user(session)
    conv = await _conv(session, user)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="reuse1", name="原项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    action = await session.get(AIAction, action_id)
    pid = action.target_id

    # 模拟「原项目行被删、同 id 被另一个项目复用」
    await session.execute(delete(Project).where(Project.id == pid))
    session.add(Project(id=pid, code="reused", name="另一个项目",
                        owner_id=user.id))
    await session.commit()

    ok2, err2 = await undo_project_create(
        session, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is False, "id 复用后撤销成功 —— 删错了项目"
    assert err2 and "不是当初创建" in err2, err2
    still = (await session.execute(
        select(Project.code).where(Project.id == pid)
    )).scalar_one()
    assert still == "reused", "撤销被拒后「另一个项目」必须还在"


async def test_undo_project_create_locks_apis_before_project(session):
    """撤销删项目也必须先锁 Api 再锁 Project（与人工删项目同序）。

    第三轮审计 P2-3：项目里有接口时，撤销先持有 Project 行锁、再在
    「已有接口」检查里锁 Api；人工删项目则先锁 Api、最后删 Project ——
    两端并发成环。用代理 session 钉住顺序。项目里有接口时撤销必然被拒，
    这里只验证锁序，不要求删除成功。
    """
    from sqlalchemy import select

    from app.models.api import Api
    from app.services.ai_assistant.authorize import authorize_grant

    user = await _user(session)
    conv = await _conv(session, user)
    await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="lockorder1", name="锁序项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": user.id}, True,
    )
    ok, err, action_id = await confirm_and_create_project(
        session, user=user, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    action = await session.get(AIAction, action_id)
    session.add(Api(project_id=action.target_id, directory_id=0,
                    method="GET", path="/lock"))
    await session.commit()

    class _Recording:
        def __init__(self, real):
            self._real = real
            self.events: list[str] = []

        async def execute(self, stmt, *args, **kwargs):
            sql = " ".join(str(stmt).split()).upper()
            if "FOR UPDATE" in sql and "MOCKPLAT_APIS" in sql:
                self.events.append("api_lock")
            elif "FOR UPDATE" in sql and "MOCKPLAT_PROJECTS" in sql:
                self.events.append("project_lock")
            return await self._real.execute(stmt, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    rec = _Recording(session)
    ok2, err2 = await undo_project_create(
        rec, user=user, conversation_id=conv.id, action_id=action_id,
    )
    assert ok2 is False and "接口" in (err2 or ""), err2
    assert "api_lock" in rec.events and "project_lock" in rec.events, rec.events
    assert rec.events.index("api_lock") < rec.events.index("project_lock"), (
        f"锁序反了（应为 Api → Project）：{rec.events}"
    )
