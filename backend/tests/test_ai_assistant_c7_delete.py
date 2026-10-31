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
