"""Task 6：C7 删除项目/接口/变量与影响范围。

D15 五道约束在本能力上的落法：
1. ID 绑定：载荷只有 ID 集合；名称只用于展示与「执行前重读比对」。
2. 影响范围：preview 返回目标 + 关联对象计数 + 可恢复性。
3. 执行前重读：ID/类型/项目/名称任一与预览不符 → 拒绝。
4. 全有或全无：批量删除在同一事务（调用方 commit 前异常全回滚）。
5. 执行后对账：实际删除的 ID 集合与票据集合逐项相等，不等 → 拒绝提交。

C7 没有 grant 落库（D8 每次现问），只有确认票据——每次删除都要一张
绑定了影响范围摘要的新票。
"""
from __future__ import annotations

import pytest

from app.models.ai_conversation import AIConversation
from app.models.api import Api
from sqlalchemy.ext.asyncio import create_async_engine
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.write_actions import (
    build_delete_payload,
    confirm_and_delete_targets,
    delete_impact_snapshot,
    delete_payload_digest,
    deletion_impact_preview,
)
from app.config import get_settings
from app.services.confirm_token import issue as issue_token


async def _seed_full(session, username: str = "c7user"):
    """用户 + 项目 + 2 接口 + 示例 + 变量（interface/global 各一）。"""
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    proj = Project(code=f"t6{username}", name=username, owner_id=user.id)
    session.add(proj)
    await session.flush()
    api1 = Api(project_id=proj.id, directory_id=0, method="GET", path="/a")
    api2 = Api(project_id=proj.id, directory_id=0, method="POST", path="/b")
    session.add_all([api1, api2])
    await session.flush()
    ex = ApiExample(api_id=api1.id, name="ex1", response_body="{}")
    session.add(ex)
    v1 = BankVariable(project_id=proj.id, api_id=api1.id, name="v1",
                      value="1", scope="interface", source="手动")
    v2 = BankVariable(project_id=proj.id, api_id=None, name="g1",
                      value="2", scope="global", source="手动")
    session.add_all([v1, v2])
    await session.flush()
    conv = AIConversation(
        project_id=proj.id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return user, proj, api1, api2, ex, v1, v2, conv.id


# ---------------------------------------------------------------------------
# 影响范围预览
# ---------------------------------------------------------------------------


async def test_impact_preview_counts_children(session):
    """删接口的影响范围：示例数、interface 变量数、可恢复性。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    impact = await deletion_impact_preview(
        session, user=user, project_id=proj.id,
        target_type="api", target_ids=[api1.id],
    )
    assert impact["targets"][0]["id"] == api1.id
    assert impact["targets"][0]["name"] == api1.path
    assert impact["targets"][0]["example_count"] >= 1
    assert impact["targets"][0]["variable_count"] >= 1
    assert impact["recoverable"] is False, "接口删除走级联，不可一键恢复"


async def test_impact_preview_var_and_project(session):
    """变量与项目的影响范围：变量可恢复性 False（无回收站的行直接删）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    v_impact = await deletion_impact_preview(
        session, user=user, project_id=proj.id,
        target_type="bank_variable", target_ids=[v1.id, v2.id],
    )
    assert len(v_impact["targets"]) == 2
    p_impact = await deletion_impact_preview(
        session, user=user, project_id=proj.id,
        target_type="project", target_ids=[proj.id],
    )
    assert p_impact["targets"][0]["api_count"] == 2
    assert p_impact["targets"][0]["variable_count"] >= 2


async def test_impact_preview_rejects_cross_project(session):
    """跨项目目标：影响范围都不给看（存在性不泄露）。"""
    user_a, proj_a = None, None
    user = User(username="c7owner", password_hash="x")
    session.add(user)
    await session.flush()
    proj = Project(code="c7mine1", name="mine", owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/a")
    session.add(api)
    await session.flush()
    intruder = User(username="c7evil1", password_hash="x")
    session.add(intruder)
    await session.flush()
    other_proj = Project(code="c7evilp", name="evil", owner_id=intruder.id)
    session.add(other_proj)
    await session.flush()
    other_api = Api(project_id=other_proj.id, directory_id=0, method="GET", path="/x")
    session.add(other_api)
    await session.flush()
    with pytest.raises(Exception):
        await deletion_impact_preview(
            session, user=intruder, project_id=other_proj.id,
            target_type="api", target_ids=[api.id],  # 别人的接口
        )


# ---------------------------------------------------------------------------
# 执行：确认 A 执行 B / 重放 / 跨项目 / 名称变化
# ---------------------------------------------------------------------------


async def test_delete_api_happy_and_audit(session):
    """删接口：票据 → 执行 → applied 行（对账 ID 相等）→ 级联生效。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="api", target_ids=[api1.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    assert (await session.get(Api, api1.id)) is None
    # 删除前全量快照写审计行（第五轮审计 P1：AIAction 不再存第二份）。
    from sqlalchemy import select

    from app.models.ai_action import AIAction
    from app.models.audit_log import AuditLog

    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.username == "ai:c7user", AuditLog.action == "delete",
            AuditLog.resource_type == "api", AuditLog.resource_id == api1.id,
        ).order_by(AuditLog.id.desc()).limit(1)
    )).scalar_one()
    snap = audit.snapshot_before
    assert snap["method"] == "GET" and snap["path"] == "/a"
    assert [e["name"] for e in snap["examples"]] == ["ex1"]
    # 第二份全量副本会让大项目删除撞包体上限；AIAction 只留对账摘要。
    assert (await session.get(AIAction, action_id)).snapshot_before is None
    # 级联：interface 变量行也没了（cascade_delete_apis）
    gone_var = (await session.execute(
        BankVariable.__table__.select().where(BankVariable.id == v1.id)
    )).first()
    assert gone_var is None
    # global 变量不受影响
    keep_var = await session.get(BankVariable, v2.id)
    assert keep_var is not None


async def test_delete_rejects_confirmed_a_execute_b(session):
    """确认的是接口 A、载荷换成接口 B → 摘要不匹配拒绝（D15 核心）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    signed = build_delete_payload(
        target_type="api", target_ids=[api1.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            signed, await delete_impact_snapshot(session, signed)), None,
        {"project_id": proj.id, "impact": signed["impact_digest"]}, True,
    )
    submitted = build_delete_payload(
        target_type="api", target_ids=[api2.id], project_id=proj.id)
    ok, err, _ = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=submitted, token=token,
    )
    assert ok is False and err is not None
    assert (await session.get(Api, api2.id)) is not None, "B 不能被删"


async def test_delete_rejects_replay(session):
    """同一票据第二次用 → 拒绝（一次性）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="bank_variable", target_ids=[v1.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    ok1, err1, _ = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok1 is True, err1
    ok2, err2, _ = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok2 is False and err2 is not None


async def test_delete_rejects_name_changed_after_confirm(session):
    """确认后目标改名 → 执行前重读比对失败 → 拒绝（D15 第 3 道）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    # preview 时把名称快照写进载荷（执行前重读比对的依据）
    payload = build_delete_payload(
        target_type="api", target_ids=[api1.id], project_id=proj.id,
        names=[api1.path],
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    # 确认后人改名
    api1.path = "/renamed"
    await session.flush()
    ok, err, _ = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert (await session.get(Api, api1.id)) is not None


async def test_delete_requires_token_every_time(session):
    """C7 无授权落库：每次都要新票据（D8 删除每次都要问）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="bank_variable", target_ids=[v1.id], project_id=proj.id)
    ok, err, _ = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=None,
    )
    assert ok is False and err is not None
    assert await session.get(BankVariable, v1.id) is not None


async def test_delete_batch_all_or_nothing_on_unknown_id(session):
    """批量里混入不存在的 ID → 整体拒绝（全有或全无）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="bank_variable", target_ids=[v1.id, 999999],
        project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    ok, err, _ = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert await session.get(BankVariable, v1.id) is not None, "v1 不能被删"


async def test_delete_rowcount_mismatch_rejected(session):
    """重读通过后、DELETE 前目标被并发删走 → rowcount 对账拒绝提交。

    REPEATABLE READ 下删后 SELECT 会看到已删的行（快照读），对账必须用
    DELETE 的 rowcount（当前读）——本测试同时钉住这两个点。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="bank_variable", target_ids=[v1.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    from sqlalchemy import delete as _del

    # 复现生产 REPEATABLE READ 形态：conftest 的 session 是 AUTOCOMMIT
    # （重读会看到并发删除，走「重读先拒」）；生产 app 会话是 RR——preview
    # 建快照后并发删除不可见，重读通过，唯一能拒掉它的就是 DELETE 的
    # rowcount 对账（当前读）。删后 SELECT 对账在 RR 下仍看到已删的行，
    # 会漏放（实测假绿）——本测试同时钉住这两个点。
    from sqlalchemy.ext.asyncio import async_sessionmaker

    rr_engine = create_async_engine(get_settings().db_url)  # 默认 RR
    rr_session = async_sessionmaker(rr_engine, expire_on_commit=False)()
    other = create_async_engine(get_settings().db_url)
    try:
        # preview 阶段的效果：开事务 + 一次 SELECT 建立 RR 快照（此时两行都在）。
        # 不能 commit——commit 会结束事务，下一条读语句开新快照，并发删除
        # 就「被看见」了，重读先拒（实测验证过这条路径）。
        from sqlalchemy import select as _sel

        await rr_session.execute(_sel(BankVariable.id).where(
            BankVariable.project_id == proj.id))
        async with other.connect() as oc:
            await oc.execute(_del(BankVariable).where(
                BankVariable.id == v1.id))
            await oc.commit()

        ok, err, _ = await confirm_and_delete_targets(
            rr_session, user=user, conversation_id=conv_id,
            project_id=proj.id, payload=payload, token=token,
        )
        await rr_session.commit()
    finally:
        await rr_session.close()
        await other.dispose()
        await rr_engine.dispose()
    # 2026-10-31 起 verify 之后还要在行锁内重读目标：并发删除会被
    # 「目标不存在」提前拦下；DELETE 的 rowcount 对账仍在（锁内理论上
    # 不可达，留给级联/驱动差异）。两条拒绝文案都算合格。
    assert ok is False and err is not None, f"并发删走后必须拒绝，实际 ok={ok} err={err}"
    assert "目标不存在" in (err or "") or "不一致" in (err or ""), (
        f"应报目标已消失或 rowcount 对账失败，实际: {err}")


async def test_delete_unknown_target_type_rejected(session):
    """未知 target_type 直接拒（白名单外类型没有删除路径）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    with pytest.raises(ValueError):
        build_delete_payload(
            target_type="user", target_ids=[1], project_id=proj.id)


# ---------------------------------------------------------------------------
# 载荷对齐（审计 I-5 补遗）：names 必须与 sorted(set(ids)) 并行
# ---------------------------------------------------------------------------


def test_build_delete_payload_names_align_with_sorted_ids():
    """names 按 sorted ids 并行：调用方传乱序/多目标时逐位对齐，不得错位。

    build_delete_payload 去重排序 ids 后，payload["names"] 必须与
    payload["target_ids"] 一一对应——digest 与「执行前重读比对」（按
    sorted ids 重建 current）都以此为输入，错位 = 名称比对张冠李戴。
    """
    # 乱序多目标：调用方按 sorted(ids) 顺序给 names（preview 端点的约定）
    payload = build_delete_payload(
        target_type="bank_variable",
        target_ids=[33, 11, 22],
        project_id=7,
        names=["alpha", "beta", "gamma"],  # id=11→alpha, 22→beta, 33→gamma
    )
    assert payload["target_ids"] == [11, 22, 33]
    assert payload["names"] == ["alpha", "beta", "gamma"]


def test_build_delete_payload_names_pad_and_truncate():
    """names 数量不匹配时补空串/截断——数量必须等于去重后的 ids。"""
    payload = build_delete_payload(
        target_type="bank_variable", target_ids=[5, 3, 3], project_id=1,
        names=["x"],  # 去重后 2 个 id，只给了 1 个名字
    )
    assert payload["target_ids"] == [3, 5]
    assert payload["names"] == ["x", ""]  # 缺失补空串
    payload2 = build_delete_payload(
        target_type="bank_variable", target_ids=[5, 3], project_id=1,
        names=["a", "b", "c"],  # 多余丢弃
    )
    assert payload2["names"] == ["a", "b"]


def test_build_delete_payload_names_none_gives_empty_list():
    """names=None → 空列表（沿用旧签名；执行端 names 空则跳过比对）。"""
    payload = build_delete_payload(
        target_type="api", target_ids=[9, 1], project_id=2)
    assert payload["names"] == []


# ---------------------------------------------------------------------------
# 审计 P0-1 / P0-2 回归：项目级联快照、预览计数、审计行归属键
# ---------------------------------------------------------------------------


async def test_project_snapshot_binds_examples_and_operations(session):
    """项目快照必须绑孙级数据：预览后新增示例/操作 → 摘要变化。"""
    from app.models.bank_operation import BankOperation

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.flush()

    payload = build_delete_payload(
        target_type="project", target_ids=[proj.id], project_id=proj.id)
    snap = await delete_impact_snapshot(session, payload)
    node = snap["projects"][str(proj.id)]
    assert ex.id in node["examples"]
    assert op.id in node["operations"]
    digest_before = delete_payload_digest(payload, snap)

    # 预览之后才新增的示例（api2 上）也必须改变摘要，否则确认时被静默删
    late = ApiExample(api_id=api2.id, name="late", response_body="{}")
    session.add(late)
    await session.flush()
    snap2 = await delete_impact_snapshot(session, payload)
    assert late.id in snap2["projects"][str(proj.id)]["examples"]
    assert delete_payload_digest(payload, snap2) != digest_before


async def test_project_preview_reports_example_and_operation_counts(session):
    """确认卡要把级联删掉的示例/操作列出来（否则用户无从判断）。"""
    from app.models.bank_operation import BankOperation

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.flush()
    impact = await deletion_impact_preview(
        session, user=user, project_id=proj.id,
        target_type="project", target_ids=[proj.id],
    )
    target = impact["targets"][0]
    assert target["example_count"] == 1
    assert target["operation_count"] == 1


async def test_delete_project_action_keeps_ownership_keys_null(session):
    """删项目后审计行不写 project_id/conversation_id。

    有 FK 的部署上写非空会让整个删除 500（审计 P0-2）；审计记录本身也
    不该随项目/会话一起消失。归属从 payload 追溯。
    """
    from app.models.ai_action import AIAction

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="project", target_ids=[proj.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    row = await session.get(AIAction, action_id)
    assert row is not None
    assert row.project_id is None
    assert row.conversation_id is None
    # 项目删除也留全量审计快照（P1-2）：code/name/root_apis 必须在，
    # 占位字典只会建出一个名为 restored 的空壳。
    from sqlalchemy import select

    from app.models.audit_log import AuditLog

    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.username == "ai:c7user", AuditLog.action == "delete",
            AuditLog.resource_type == "project", AuditLog.resource_id == proj.id,
        ).order_by(AuditLog.id.desc()).limit(1)
    )).scalar_one()
    snap = audit.snapshot_before
    assert snap["code"] == proj.code and snap["name"] == proj.name
    assert len(snap["root_apis"]) == 2
    assert row.snapshot_before is None
    # 第三轮审计 P1-1：快照不含数据源/令牌/评论/AI 会话等完整级联面，
    # 必须显式禁止一键还原，不能返回"已还原"却丢数据。
    from app.errors import AppError
    from app.services.recycle import (
        RESTORE_BLOCKED_KEY,
        restore_project_from_snapshot,
    )

    assert snap[RESTORE_BLOCKED_KEY] == "ai_assistant_delete"
    with pytest.raises(AppError) as ei:
        await restore_project_from_snapshot(
            session, snap, fallback_owner_id=user.id)
    assert ei.value.code_enum.value == "bad_request"


async def _add_cascade_rows(session, user, proj, api1, ex, conv_id):
    """给项目造齐其余会被级联删除的顶层行，返回 {key: id}。

    清单与 ``cascade_delete_projects`` 的删除面逐表对应：少造一类，
    「all cascade」用例就会对那一类假绿（第二轮审计 P0-1/P1-1 实测）。
    """
    from app.models.ai_capability_grant import AICapabilityGrant
    from app.models.ai_config import AIConfig
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.models.asset import Asset
    from app.models.comment import Comment
    from app.models.data_source import DataSource
    from app.models.datasource_preset import DataSourcePreset
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.models.directory import Directory
    from app.models.example_version import ExampleVersion
    from app.models.preset_grant import AIConfigGrant, DataSourcePresetGrant
    from app.models.project import ProjectMember
    from app.models.project_token import ProjectApiToken
    from app.models.upstream_snapshot import UpstreamSnapshot

    d = Directory(project_id=proj.id, name="d1")
    a = Asset(project_id=proj.id, name="a1", mime="text/plain",
              filename="a.txt")
    c = Comment(project_id=proj.id, user_id=user.id, body="hi")
    ds = DataSource(project_id=proj.id, name="ds1", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="demo",
                    username="u", password_enc="enc")
    m = ProjectMember(project_id=proj.id, user_id=user.id)
    tok = ProjectApiToken(project_id=proj.id, name="t1",
                          token_hash="a" * 64)
    ver = ExampleVersion(example_id=ex.id, version_no=1, snapshot={})
    snap = UpstreamSnapshot(project_id=proj.id, api_id=api1.id,
                            example_id=ex.id, status_code=200, body="{}")
    cfg = AIConfig(scope="project", project_id=proj.id, name="pcfg",
                   base_url="http://x", model="m")
    sys_cfg = AIConfig(scope="system", project_id=None, name="sys",
                       base_url="http://x", model="m")
    preset = DataSourcePreset(name="p1")
    session.add_all([d, a, c, ds, m, tok, ver, snap, cfg, sys_cfg, preset])
    await session.flush()
    cfg_grant = AIConfigGrant(system_config_id=sys_cfg.id,
                              project_id=proj.id, granted_by=user.id)
    cfg_user_grant = AIConfigUserGrant(
        system_config_id=sys_cfg.id, project_id=proj.id,
        user_id=user.id, granted_by=user.id)
    preset_grant = DataSourcePresetGrant(
        preset_id=preset.id, project_id=proj.id)
    preset_user_grant = DataSourceUserGrant(
        preset_id=preset.id, project_id=proj.id, user_id=user.id)
    # 能力授权有两种归属，快照/预览必须**两条都**覆盖（第三轮审计 P2-2）：
    # 只造「项目会话 + project_id」时，删掉任一归属分支测试仍全绿。
    gconv = AIConversation(
        project_id=None, user_id=user.id, scope="global",
        kind="assistant", title="g")
    session.add(gconv)
    await session.flush()
    cap_grant = AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=proj.id,
        capability="sql", action="create")
    cap_grant_by_project = AICapabilityGrant(
        user_id=user.id, conversation_id=gconv.id, project_id=proj.id,
        capability="project", action="create")
    cap_grant_by_conv = AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=None,
        capability="project", action="create")
    session.add_all([cfg_grant, cfg_user_grant, preset_grant,
                     preset_user_grant, cap_grant, cap_grant_by_project,
                     cap_grant_by_conv])
    await session.flush()
    return {
        "directories": d.id, "assets": a.id, "comments": c.id,
        "datasources": ds.id, "members": m.id, "tokens": tok.id,
        "example_versions": ver.id, "upstream_snapshots": snap.id,
        "ai_configs": cfg.id, "ai_config_grants": cfg_grant.id,
        "ai_config_user_grants": cfg_user_grant.id,
        "datasource_preset_grants": preset_grant.id,
        "datasource_user_grants": preset_user_grant.id,
        "ai_capability_grants": [
            cap_grant.id, cap_grant_by_project.id, cap_grant_by_conv.id,
        ],
    }


async def test_project_snapshot_binds_all_cascade_tables(session):
    """快照必须覆盖 cascade_delete_projects 会删的每个顶层表。

    只绑 apis/variables/examples/operations 时，预览后新增的目录/附件/
    评论/数据源/成员/Token/历史版本/上游快照不会改变摘要，确认时被静默
    删掉——用户确认的清单不是实际执行的清单（审计 P0-1 同类）。
    """
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    ids = await _add_cascade_rows(session, user, proj, api1, ex, conv_id)
    payload = build_delete_payload(
        target_type="project", target_ids=[proj.id], project_id=proj.id)
    snap = await delete_impact_snapshot(session, payload)
    cascade = snap["cascade"]
    for key, row_id in ids.items():
        expected = row_id if isinstance(row_id, list) else [row_id]
        for rid in expected:
            assert rid in cascade[key], f"{key} 未进快照：{cascade[key]}"
    digest_before = delete_payload_digest(payload, snap)

    # 预览后新增一条目录：摘要必须变化
    from app.models.directory import Directory

    late = Directory(project_id=proj.id, name="late")
    session.add(late)
    await session.flush()
    snap2 = await delete_impact_snapshot(session, payload)
    assert late.id in snap2["cascade"]["directories"]
    assert delete_payload_digest(payload, snap2) != digest_before


async def test_project_preview_reports_all_cascade_counts(session):
    """确认卡要列出每一类会被级联删除的对象（与快照同源）。"""
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    await _add_cascade_rows(session, user, proj, api1, ex, conv_id)
    impact = await deletion_impact_preview(
        session, user=user, project_id=proj.id,
        target_type="project", target_ids=[proj.id],
    )
    t = impact["targets"][0]
    assert t["directory_count"] == 1
    assert t["asset_count"] == 1
    assert t["comment_count"] == 1
    assert t["datasource_count"] == 1
    assert t["member_count"] == 1
    assert t["token_count"] == 1
    assert t["example_version_count"] == 1
    assert t["upstream_snapshot_count"] == 1
    assert t["conversation_count"] == 1
    assert t["ai_config_count"] == 1
    assert t["ai_config_grant_count"] == 1
    assert t["ai_config_user_grant_count"] == 1
    assert t["datasource_preset_grant_count"] == 1
    assert t["datasource_user_grant_count"] == 1
    # 三种归属各一条：项目会话+项目、全局会话+项目、项目会话+全局
    assert t["ai_capability_grant_count"] == 3


async def test_delete_project_locks_apis_before_project_delete(session):
    """AI 删项目必须与人工删项目同锁序（Api → Project），否则并发触发 1213。

    第三轮审计 P2-3：``delete_targets`` 先 ``DELETE Project`` 再让 cascade
    锁 Api，与人工路径 ``cascade_delete_projects``（先锁 Api、最后删项目）
    正好相反；两端并发实测死锁。用记录语句顺序的代理 session 钉住
    「第一次 Api 锁早于第一次 Project DELETE」。
    """
    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="project", target_ids=[proj.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )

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
            elif sql.startswith("DELETE") and "MOCKPLAT_PROJECTS" in sql:
                self.events.append("project_delete")
            return await self._real.execute(stmt, *args, **kwargs)

        async def commit(self):
            # 票据消费会 commit（释放此前所有锁）；真正决定死锁的是它之后
            # 的执行事务，所以按最后一个 commit 切分观察窗口。
            self.events.append("commit")
            await self._real.commit()

        def __getattr__(self, name):
            return getattr(self._real, name)

    rec = _Recording(session)
    ok, err, _ = await confirm_and_delete_targets(
        rec, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    # 只看票据 commit 之后的执行事务
    tail = rec.events[rec.events.index("commit") + 1:]
    assert "api_lock" in tail and "project_lock" in tail, rec.events
    assert tail.index("api_lock") < tail.index("project_lock"), (
        f"锁序反了（应为 Api → Project）：执行事务 {tail}"
    )


async def test_confirm_project_delete_rejects_late_directory(session):
    """预览后新增目录 → 确认拒绝且零删除（P0-1 同类，逐类钉住）。"""
    from app.models.directory import Directory

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="project", target_ids=[proj.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    late = Directory(project_id=proj.id, name="late")
    session.add(late)
    await session.flush()

    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False
    assert action_id is None
    assert "已变更" in (err or ""), err
    assert await session.get(Directory, late.id) is not None
    assert await session.get(Project, proj.id) is not None


async def test_confirm_project_delete_rejects_late_capability_grant(session):
    """预览后新增能力授权 → 确认拒绝（第二轮审计 P0-1）。

    能力授权挂在会话上：项目删除会随会话级联删掉它。只绑会话 id 时，
    新增一条授权不改变摘要，用户确认的清单里没有它，确认后却被静默删除。
    """
    from app.models.ai_capability_grant import AICapabilityGrant

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    payload = build_delete_payload(
        target_type="project", target_ids=[proj.id], project_id=proj.id)
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)), None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    late = AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=proj.id,
        capability="sql", action="create")
    session.add(late)
    await session.flush()

    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv_id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False
    assert action_id is None
    assert "已变更" in (err or ""), err
    assert await session.get(AICapabilityGrant, late.id) is not None
    assert await session.get(Project, proj.id) is not None


async def test_api_preview_counts_example_only_comment(session):
    """接口预览的评论数必须包含「只挂在模板上」的评论（第二轮审计 P2-1）。

    ``comments.api_id`` 可空；删除接口时 cascade 会按 example_id 一并删。
    预览只按 api_id 计数时，用户看到 0 条，实际却被删掉 1 条。
    """
    from app.models.comment import Comment

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    only_example = Comment(
        project_id=proj.id, user_id=user.id, api_id=None, example_id=ex.id,
        body="模板评论")
    session.add(only_example)
    await session.flush()
    impact = await deletion_impact_preview(
        session, user=user, project_id=proj.id,
        target_type="api", target_ids=[api1.id],
    )
    assert impact["targets"][0]["comment_count"] == 1
    snap = await delete_impact_snapshot(
        session, build_delete_payload(
            target_type="api", target_ids=[api1.id], project_id=proj.id))
    assert only_example.id in snap["cascade"]["comments"]


async def test_api_snapshot_binds_comments_versions_and_snapshots(session):
    """接口删除同样要绑评论/历史版本/上游快照（P0-1 同类）。"""
    from app.models.comment import Comment
    from app.models.example_version import ExampleVersion
    from app.models.upstream_snapshot import UpstreamSnapshot

    user, proj, api1, api2, ex, v1, v2, conv_id = await _seed_full(session)
    c = Comment(project_id=proj.id, user_id=user.id, api_id=api1.id, body="x")
    ver = ExampleVersion(example_id=ex.id, version_no=1, snapshot={})
    snap = UpstreamSnapshot(project_id=proj.id, api_id=api1.id,
                            example_id=ex.id, status_code=200, body="{}")
    session.add_all([c, ver, snap])
    await session.flush()
    payload = build_delete_payload(
        target_type="api", target_ids=[api1.id], project_id=proj.id)
    got = await delete_impact_snapshot(session, payload)
    assert c.id in got["cascade"]["comments"]
    assert ver.id in got["cascade"]["example_versions"]
    assert snap.id in got["cascade"]["upstream_snapshots"]
    digest_before = delete_payload_digest(payload, got)

    late = Comment(project_id=proj.id, user_id=user.id, api_id=api1.id,
                   body="late")
    session.add(late)
    await session.flush()
    got2 = await delete_impact_snapshot(session, payload)
    assert delete_payload_digest(payload, got2) != digest_before
