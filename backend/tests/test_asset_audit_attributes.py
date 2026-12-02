"""资产更新只改展示方式或网址时也必须留审计（外部审计 H9，2026-11-20）。

旧实现用 ``_asset_audit_snapshot`` 一个字典同时做「变更检测」与「审计载荷」；
快照刻意不含 url（隐私口径），于是只改 url、或只改 delivery 的 PUT 被判定为
无变化，审计缺行。修复把检测条件扩展为「快照变化或 url 变化」，并在快照里
加入 delivery / url_changed（仍不存 URL 原文）。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from tests.test_manual_audit_coverage import (
    _assert_asset_snapshot,
    _audit_rows,
    _bearer,
    _user_project,
)


@pytest.mark.parametrize("patch", [
    {"url": "https://example.com/new.png"},
    # URL 型资源默认 delivery="inline"；必须真的改到 attachment 才是变更，
    # 审计原用例的 inline→inline 是无变化请求，不应产生审计。
    {"delivery": "attachment"},
])
async def test_asset_attribute_only_update_is_audited(session, patch):
    actor, project = await _user_project(session, "attr-audit")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        created = await client.post(
            f"/api/v1/projects/{project.id}/assets/url",
            headers=_bearer(actor.username),
            json={"name": "normal_external_link",
                  "url": "https://example.com/old.png"},
        )
        assert created.status_code == 201, created.text[:300]
        before = await _audit_rows(session, project.id, "asset")
        response = await client.put(
            f"/api/v1/projects/{project.id}/assets/{created.json()['id']}",
            headers=_bearer(actor.username), json=patch,
        )
        assert response.status_code == 200, response.text[:300]
        after = await _audit_rows(session, project.id, "asset")

    assert len(after) == len(before) + 1
    row = after[-1]
    assert row.action == "update"
    _assert_asset_snapshot(row.snapshot_before)
    _assert_asset_snapshot(row.snapshot_after)
    if "url" in patch:
        assert row.snapshot_before["url_changed"] is False
        assert row.snapshot_after["url_changed"] is True
    else:
        assert row.snapshot_before["delivery"] != row.snapshot_after["delivery"]
