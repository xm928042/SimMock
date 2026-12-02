"""H9：人工资产操作与前后置步骤变更必须进项目审计 / 活动流。"""
from __future__ import annotations

import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.v2.project_activity import build_project_activity


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user_project(session, tag: str):
    user = User(username=f"h9-{tag}-{uuid.uuid4().hex[:6]}", password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(
        code=f"h9-{tag}-{uuid.uuid4().hex[:6]}", name=tag, owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return user, project


async def _asset(session, project_id: int, tag: str, *, kind: str = "upload"):
    row = Asset(
        project_id=project_id, kind=kind, name=f"{tag}-{uuid.uuid4().hex[:5]}",
        mime="image/png", filename="x.png", size_bytes=12,
        content_b64=None, delivery="attachment",
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _audit_rows(session, project_id: int, resource_type: str):
    return (await session.execute(
        select(AuditLog)
        .where(
            AuditLog.project_id == project_id,
            AuditLog.resource_type == resource_type,
        )
        .order_by(AuditLog.id)
    )).scalars().all()


def _assert_asset_snapshot(snapshot: dict) -> None:
    core = {"name", "kind", "mime", "size", "delivery"}
    assert set(snapshot) in (core, core | {"url_changed"})
    assert "content" not in snapshot and "base64" not in snapshot
    assert "url" not in snapshot


async def test_asset_crud_paths_write_manual_audits(session):
    user, project = await _user_project(session, "asset")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        created = await client.post(
            f"/api/v1/projects/{project.id}/assets/url",
            headers=headers,
            json={"name": "外链资源", "url": "https://example.com/a.png"},
        )
        assert created.status_code == 201, created.text[:400]
        url_asset_id = created.json()["id"]

        updated = await client.put(
            f"/api/v1/projects/{project.id}/assets/{url_asset_id}",
            headers=headers, json={"name": "改名资源"},
        )
        assert updated.status_code == 200, updated.text[:400]

        upload = await _asset(session, project.id, "convert")
        converted = await client.post(
            f"/api/v1/projects/{project.id}/assets/{upload.id}/convert-to-url",
            headers=headers, json={"url": "https://example.com/b.png"},
        )
        assert converted.status_code == 200, converted.text[:400]

        deleted = await _asset(session, project.id, "delete")
        response = await client.delete(
            f"/api/v1/projects/{project.id}/assets/{deleted.id}",
            headers=headers,
        )
        assert response.status_code == 204, response.text[:400]

        batch_a = await _asset(session, project.id, "batch-a")
        batch_b = await _asset(session, project.id, "batch-b")
        batch = await client.post(
            f"/api/v1/projects/{project.id}/assets/batch-delete",
            headers=headers, json={"ids": [batch_a.id, batch_b.id]},
        )
        assert batch.status_code == 200, batch.text[:400]
        assert sorted(batch.json()["deleted"]) == sorted([batch_a.id, batch_b.id])

    rows = await _audit_rows(session, project.id, "asset")
    assert {row.action for row in rows} >= {"create", "update", "delete"}
    assert any(row.resource_name == "改名资源" for row in rows)
    for row in rows:
        assert row.username == user.username
        if row.snapshot_before is not None:
            _assert_asset_snapshot(row.snapshot_before)
        if row.snapshot_after is not None:
            _assert_asset_snapshot(row.snapshot_after)

    activity = await build_project_activity(session, project.id)
    assert "asset" in activity.text
    assert "改名资源" in activity.text


async def test_api_step_changes_write_separate_audit(session):
    user, project = await _user_project(session, "steps")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        created = await client.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=headers,
            json={
                "method": "GET", "path": "/audited-steps",
                "name": "步骤审计接口", "pre_steps": [{"op_id": 1}],
            },
        )
        assert created.status_code == 201, created.text[:400]
        api_id = created.json()["id"]

        rows = await _audit_rows(session, project.id, "api_steps")
        assert len(rows) == 1
        assert rows[0].action == "update"
        assert rows[0].snapshot_before is None
        assert rows[0].snapshot_after["pre"] == 1
        assert rows[0].snapshot_after["post"] == 0
        assert rows[0].resource_name == "步骤审计接口"

        updated = await client.put(
            f"/api/v1/apis/{api_id}",
            headers=headers, json={"post_steps": [{"op_id": 2}]},
        )
        assert updated.status_code == 200, updated.text[:400]
        rows = await _audit_rows(session, project.id, "api_steps")
        assert len(rows) == 2
        assert rows[1].snapshot_before["pre"] == 1
        assert rows[1].snapshot_before["post"] == 0
        assert rows[1].snapshot_after["pre"] == 1
        assert rows[1].snapshot_after["post"] == 1
        assert rows[1].snapshot_after["post_op_ids"] == [2]

        # 同一 op_id 的配置变化（required）也算步骤变更：必须再写一行
        reconfigured = await client.put(
            f"/api/v1/apis/{api_id}",
            headers=headers,
            json={"pre_steps": [{"op_id": 1, "required": False}]},
        )
        assert reconfigured.status_code == 200, reconfigured.text[:400]
        assert len(await _audit_rows(session, project.id, "api_steps")) == 3

        # 与步骤无关的更新不得再写 api_steps 行
        untouched = await client.put(
            f"/api/v1/apis/{api_id}",
            headers=headers, json={"description": "只改描述"},
        )
        assert untouched.status_code == 200, untouched.text[:400]
        assert len(await _audit_rows(session, project.id, "api_steps")) == 3

    activity = await build_project_activity(session, project.id)
    assert "api_steps" in activity.text
    assert "步骤审计接口" in activity.text


async def test_audits_and_activity_are_project_scoped(session):
    user_a, project_a = await _user_project(session, "iso-a")
    user_b, project_b = await _user_project(session, "iso-b")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        r = await client.post(
            f"/api/v1/projects/{project_b.id}/assets/url",
            headers=_bearer(user_b.username),
            json={"name": "B项目资源", "url": "https://example.com/b.png"},
        )
        assert r.status_code == 201, r.text[:400]

    assert await _audit_rows(session, project_a.id, "asset") == []
    activity = await build_project_activity(session, project_a.id)
    assert "B项目资源" not in activity.text
