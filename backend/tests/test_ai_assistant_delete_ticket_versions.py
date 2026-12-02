"""0095：删除票据 → 目标版本绑定（跨请求 typed 漂移分类）。

验收口径：
- 纯版本漂移 = 用 stored versions 重建上下文跑 check_shape 通过 → typed，
  且**票据不消费**；
- 内容/影响范围也变 → 通用拒绝；
- 旧票（无 stored row）走既有 legacy typed 分支（gray 测试覆盖）；
- GC：过期 0 行 / 未过期 1 行；versions_json 不进任何响应体。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.models.ai_conversation import AIConversation
from app.models.api import Api
from app.models.confirm_token_binding import ConfirmTokenBinding
from app.models.confirm_token_use import ConfirmTokenUse
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.write_actions import (
    TargetVersionConflict,
    build_delete_payload,
    confirm_and_delete_targets,
    delete_impact_snapshot,
    delete_payload_digest,
    delete_target_versions,
)
from app.services.confirm_token import (
    TTL_SECONDS,
    bind_versions,
    gc_bindings,
    issue as issue_token,
    stored_versions,
)


async def _seed_api(session):
    user = User(username=f"b95_{uuid.uuid4().hex[:8]}", password_hash="x")
    session.add(user)
    await session.flush()
    project = Project(code=f"b95-{uuid.uuid4().hex[:8]}", name="绑定项目",
                      owner_id=user.id)
    session.add(project)
    await session.flush()
    api = Api(project_id=project.id, directory_id=0, method="GET", path="/a")
    session.add(api)
    await session.flush()
    conv = AIConversation(project_id=project.id, user_id=user.id,
                          scope="global", kind="assistant", title="t")
    session.add(conv)
    await session.flush()
    return user, project, api, conv


async def _issue_bound_ticket(session, project, api):
    """模拟 preview → confirm-token：服务端读版本 → 签票 → 落 0095 绑定。"""
    versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    payload = build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=versions,
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": project.id, "impact": payload["impact_digest"],
         "versions": versions},
        True,
    )
    await bind_versions(session, token, versions)
    return token, versions


async def _apply_payload(session, project, api):
    """模拟 apply：执行期重新构建载荷（版本由服务端当前读）。"""
    versions = await delete_target_versions(
        session, target_type="api", target_ids=[api.id],
    )
    return build_delete_payload(
        target_type="api", target_ids=[api.id], project_id=project.id,
        names=[api.path], target_versions=versions,
    )


def _bump(api: Api) -> None:
    """只改版本事实（updated_at），不动方法/路径 → 载荷摘要不变。"""
    api.updated_at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


async def _used_token_rows(session, token: str):
    return (await session.execute(
        select(ConfirmTokenUse).where(ConfirmTokenUse.token == token)
    )).scalars().all()


# ---------------------------------------------------------------------------
# 存储契约：GC / 绑定 / 过期
# ---------------------------------------------------------------------------


async def test_gc_bindings_removes_expired_only(session):
    """过期行删掉、未过期行保留——GC 与票据 TTL 同寿命。"""
    now = int(time.time())
    session.add_all([
        ConfirmTokenBinding(token_digest="a" * 64,
                            versions_json='["v:1"]', expires_at=now - 1),
        ConfirmTokenBinding(token_digest="b" * 64,
                            versions_json='["v:2"]',
                            expires_at=now + TTL_SECONDS),
    ])
    await session.commit()
    assert await gc_bindings(session, now=now) == 1
    rows = (await session.execute(select(ConfirmTokenBinding))).scalars().all()
    assert [r.token_digest for r in rows] == ["b" * 64], "未过期行必须保留"


async def test_bind_versions_roundtrip_expiry_and_empty(session):
    token = f"tok.{uuid.uuid4().hex}"
    assert await stored_versions(session, token) is None, "未绑定 → None"
    versions = ["v:1", "t:2026-01-02T03:04:05.000000+00:00|GET /a"]
    await bind_versions(session, token, versions)
    got = await stored_versions(session, token)
    assert got == versions
    assert isinstance(got, list) and all(isinstance(v, str) for v in got), (
        "只返回解析后的字符串列表，不把原始列交给调用方"
    )
    assert await stored_versions(
        session, token, now=int(time.time()) + TTL_SECONDS + 1,
    ) is None, "过期绑定不可用于分类"
    empty = f"tok.{uuid.uuid4().hex}"
    await bind_versions(session, empty, [])
    assert await stored_versions(session, empty) is None, "空版本不绑定"


# ---------------------------------------------------------------------------
# 分类：纯漂移 typed / 影响变化通用
# ---------------------------------------------------------------------------


async def test_drift_plus_content_change_stays_generic(session):
    """版本漂移 + 级联内容也变 → 内容变化优先，仍是通用拒绝。

    只判「版本有漂移」就报 typed，会把「要删的范围被人改了」伪装成
    「版本刷新一下就能删」——用户按提示重新预览后仍会看到更大的范围。
    重建时用签发版本段 + 当前载荷摘要，只有内容也没变才会通过。
    """
    user, project, api, conv = await _seed_api(session)
    token, issued_versions = await _issue_bound_ticket(session, project, api)
    session.add(ApiExample(api_id=api.id, name="late", response_body="{}"))
    _bump(api)
    await session.flush()
    payload = await _apply_payload(session, project, api)
    assert payload["target_versions"] != issued_versions, "夹具必须真的漂移"

    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv.id,
        project_id=project.id, payload=payload, token=token,
    )
    assert ok is False and action_id is None
    assert err, "通用拒绝必须带回可展示原因"
    assert await session.get(Api, api.id) is not None, "拒绝必须零删除"


async def test_pure_version_drift_is_typed_and_token_unconsumed(session):
    """跨请求：签发后只动 updated_at → typed + 零删除 + 票据未消费。"""
    user, project, api, conv = await _seed_api(session)
    token, issued_versions = await _issue_bound_ticket(session, project, api)

    _bump(api)
    await session.flush()
    payload = await _apply_payload(session, project, api)
    assert payload["target_versions"] != issued_versions, "夹具必须真的漂移"

    with pytest.raises(TargetVersionConflict) as exc:
        await confirm_and_delete_targets(
            session, user=user, conversation_id=conv.id,
            project_id=project.id, payload=payload, token=token,
        )
    assert exc.value.code == "target_version_conflict"
    assert exc.value.reason == "ticket_version_drift"
    assert await session.get(Api, api.id) is not None, "typed 冲突必须零删除"
    assert await _used_token_rows(session, token) == [], "纯漂移不得消费票据"


async def test_consumed_token_without_drift_stays_generic(session):
    """P2-1：票据已被消费且版本没变 → 通用「已用过」，不能误报 typed。

    ``_consume_row`` 是独立 commit：校验通过、消费落库后业务失败时，
    票据保持已消费而目标完全没变。此时重建上下文必然通过；若只看
    「重建通过」就报 ticket_version_drift，会把「重复点确认」误判成
    「版本被人改了」——两者的下一步都相同，但原因不能撒谎。
    """
    user, project, api, conv = await _seed_api(session)
    token, _versions = await _issue_bound_ticket(session, project, api)
    # 模拟 _consume_row 已提交（业务随后失败，目标零变化）。
    session.add(ConfirmTokenUse(token=token))
    await session.commit()
    payload = await _apply_payload(session, project, api)
    # 消费冲突会让 verify 走 session.rollback()，rollback 会过期全部 ORM
    # 实例；在调用前缓存主键，否则 ``api.id`` 的取值本身会触发同步 IO。
    api_pk = api.id

    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv.id,
        project_id=project.id, payload=payload, token=token,
    )
    assert ok is False and action_id is None
    assert err and "已用过" in err, f"应报已消费，实际：{err!r}"
    assert await session.get(Api, api_pk) is not None, "拒绝必须零删除"
    assert len(await _used_token_rows(session, token)) == 1, (
        "消费态保持不变（不得因分类回滚）"
    )


async def test_impact_change_stays_generic_rejection(session):
    """签发后新增级联子项 → 上下文重建也失败 → 通用拒绝，不冒充版本冲突。"""
    user, project, api, conv = await _seed_api(session)
    token, _versions = await _issue_bound_ticket(session, project, api)
    session.add(ApiExample(api_id=api.id, name="late", response_body="{}"))
    await session.flush()
    payload = await _apply_payload(session, project, api)

    ok, err, action_id = await confirm_and_delete_targets(
        session, user=user, conversation_id=conv.id,
        project_id=project.id, payload=payload, token=token,
    )
    assert ok is False and action_id is None
    assert err, "通用拒绝必须带回可展示原因"
    assert await session.get(Api, api.id) is not None
    assert await _used_token_rows(session, token) == [], (
        "verify 在消费之前失败：票据保持未消费"
    )
