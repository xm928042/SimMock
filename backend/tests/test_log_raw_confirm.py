"""日志录制原文发布的显式确认（P2）。

背景：日志详情展示的是脱敏副本，``POST /logs/{id}/to-example`` 却优先写
``response_body_raw``（未脱敏原文）。公开项目的 Mock 模板可免认证读取，
于是「用户看到掩码、实际发布原文」在点击那一刻没有知情确认。

本文件只钉住录制门的行为：
- 原文与展示副本无差异：保持现有静默幂等；
- 有差异：先 409 ``errors.log.rawConfirmRequired``，零写入；
- 显式 ``confirm_raw=true`` 才发布原文，重复确认幂等；
- private / public 同判据；
- 既有 400/404/403 校验先于确认门。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password

RAW = '{"access_token":"real-secret","ok":1}'
MASKED = '{"access_token":"***","ok":1}'
PLAIN = '{"ok":true}'


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(
    session,
    *,
    public: bool = False,
    display: str | None = MASKED,
    raw: str | None = RAW,
    api_id: bool = True,
    matched_rule: str = "exact",
    response_headers: dict | None = None,
    username: str = "raw-confirm-owner",
    code: str = "raw-confirm",
):
    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code=code, name=code, owner_id=user.id, is_public=public)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    api = None
    if api_id:
        api = Api(project_id=project.id, method="GET", path="/x", match_type="exact")
        session.add(api)
        await session.commit()
        await session.refresh(api)
    log = RequestLog(
        project_id=project.id,
        api_id=api.id if api else None,
        request_method="GET",
        request_path="/mock/demo/x",
        response_status=200,
        matched_rule=matched_rule,
        response_body=display,
        response_body_raw=raw,
        response_headers=(
            response_headers
            if response_headers is not None
            else {"Content-Type": "application/json"}
        ),
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    return user, project, api, log


async def _post(
    project_id: int, log_id: int, username: str, *, confirm_raw: bool | None = None
):
    body = None if confirm_raw is None else {"confirm_raw": confirm_raw}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.post(
            f"/api/v1/projects/{project_id}/logs/{log_id}/to-example",
            headers=_bearer(username),
            json=body,
        )


async def _rows(session, api_id: int) -> list[ApiExample]:
    session.expire_all()
    return list(
        (await session.execute(
            select(ApiExample).where(ApiExample.api_id == api_id)
        )).scalars().all()
    )


@pytest.mark.asyncio
async def test_raw_diff_requires_confirmation_and_writes_nothing(session):
    _user, project, api, log = await _seed(session)
    project_id, log_id, api_id = project.id, log.id, api.id

    r = await _post(project_id, log_id, "raw-confirm-owner")

    assert r.status_code == 409, r.text
    body = r.json()
    assert body["error"] == "conflict"
    assert body["message_key"] == "errors.log.rawConfirmRequired"
    assert await _rows(session, api_id) == []


@pytest.mark.asyncio
async def test_confirm_publishes_raw_then_is_idempotent(session):
    _user, project, api, log = await _seed(session)
    project_id, log_id, api_id = project.id, log.id, api.id

    first = await _post(
        project_id, log_id, "raw-confirm-owner", confirm_raw=True,
    )
    assert first.status_code == 200, first.text
    assert json.loads(first.json()["response_body"]) == json.loads(RAW)
    assert "***" not in first.json()["response_body"]

    second = await _post(
        project_id, log_id, "raw-confirm-owner", confirm_raw=True,
    )
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]

    # 已经发布过同正文的模板时，再点一次不必再次弹确认，保持原幂等行为。
    third = await _post(project_id, log_id, "raw-confirm-owner")
    assert third.status_code == 200, third.text
    assert third.json()["id"] == first.json()["id"]
    assert len(await _rows(session, api_id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("public", [False, True])
async def test_private_and_public_share_the_same_gate(session, public):
    _user, project, api, log = await _seed(
        session, public=public, code=f"raw-demo-{public}",
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    blocked = await _post(project_id, log_id, "raw-confirm-owner")
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["message_key"] == "errors.log.rawConfirmRequired"
    assert await _rows(session, api_id) == []

    confirmed = await _post(
        project_id, log_id, "raw-confirm-owner", confirm_raw=True,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert json.loads(confirmed.json()["response_body"]) == json.loads(RAW)


@pytest.mark.asyncio
async def test_no_diff_keeps_silent_idempotent_behavior(session):
    _user, project, api, log = await _seed(
        session, display=PLAIN, raw=PLAIN,
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    first = await _post(project_id, log_id, "raw-confirm-owner")
    assert first.status_code == 200, first.text
    second = await _post(project_id, log_id, "raw-confirm-owner")
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert len(await _rows(session, api_id)) == 1


@pytest.mark.asyncio
async def test_equal_sensitive_literal_does_not_prompt(session):
    """展示副本与原文逐字相同（即使含敏感字面量）不得误拦。"""
    sensitive = '{"password":"literal-secret","ok":1}'
    _user, project, api, log = await _seed(
        session, display=sensitive, raw=sensitive,
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    r = await _post(project_id, log_id, "raw-confirm-owner")
    assert r.status_code == 200, r.text
    assert r.json()["response_body"] == sensitive
    assert len(await _rows(session, api_id)) == 1


@pytest.mark.asyncio
async def test_legacy_unmasked_body_masked_only_on_read_is_rejected(session):
    """0067 前的旧行 raw 为 NULL，存储体是原文，但详情读侧会再脱敏。

    此时录制会用存储体（原文）而用户看到的是掩码；必须按旧口径拒绝，
    不能让「raw is None」成为绕过知情确认的通道。
    """
    _user, project, api, log = await _seed(
        session,
        display='{"password":"literal-secret","ok":1}',
        raw=None,
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    r = await _post(project_id, log_id, "raw-confirm-owner", confirm_raw=True)
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.log.maskedBody"
    assert await _rows(session, api_id) == []


@pytest.mark.asyncio
async def test_legacy_unmasked_response_header_is_rejected(session):
    """旧行的响应头也可能在详情读侧被掩码，录制不能把未展示的值写进 Stub。"""
    _user, project, api, log = await _seed(
        session,
        display=PLAIN,
        raw=None,
        response_headers={
            "Content-Type": "application/json",
            "X-Trace": "https://example.test/?token=literal-secret",
        },
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    r = await _post(project_id, log_id, "raw-confirm-owner", confirm_raw=True)
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.log.maskedBody"
    assert await _rows(session, api_id) == []


@pytest.mark.asyncio
async def test_large_raw_body_idempotent_after_confirm(session):
    """写侧正文上限 1MB；查重必须用同一截断后的正文，否则重复点击会反复确认并叠加模板。"""
    big_raw = '{"data":"' + "x" * 1_000_000 + '"}'
    _user, project, api, log = await _seed(session, display=MASKED, raw=big_raw)
    project_id, log_id, api_id = project.id, log.id, api.id
    existing = ApiExample(
        api_id=api_id, name="existing", status_code=200,
        response_body=big_raw[:1_000_000], is_default=True,
    )
    session.add(existing)
    await session.commit()
    await session.refresh(existing)
    existing_id = existing.id

    r = await _post(project_id, log_id, "raw-confirm-owner")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == existing_id
    assert len(await _rows(session, api_id)) == 1


@pytest.mark.asyncio
async def test_legacy_masked_copy_without_raw_still_rejected(session):
    _user, project, api, log = await _seed(
        session, display=MASKED, raw=None,
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    r = await _post(project_id, log_id, "raw-confirm-owner", confirm_raw=True)
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.log.maskedBody"
    assert await _rows(session, api_id) == []


@pytest.mark.asyncio
async def test_no_api_error_precedes_confirmation(session):
    _user, project, _api, log = await _seed(session, api_id=False)
    project_id, log_id = project.id, log.id

    r = await _post(project_id, log_id, "raw-confirm-owner")
    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.log.noApiForRecord"


@pytest.mark.asyncio
async def test_public_visitor_permission_error_precedes_confirmation(session):
    _user, project, _api, log = await _seed(session, public=True)
    project_id, log_id = project.id, log.id
    visitor = User(username="raw-confirm-visitor", password_hash=hash_password("p"))
    session.add(visitor)
    await session.commit()

    r = await _post(project_id, log_id, "raw-confirm-visitor")
    assert r.status_code == 403, r.text
    assert r.json()["message_key"] == "errors.project.publicReadOnly"


@pytest.mark.asyncio
async def test_wrong_project_still_404(session):
    _user, project, _api, log = await _seed(session)
    log_id = log.id
    _other_user, other, _other_api, _other_log = await _seed(
        session, username="raw-confirm-other", code="raw-confirm-other",
    )
    other_id = other.id

    r = await _post(other_id, log_id, "raw-confirm-other")
    assert r.status_code == 404, r.text
    assert r.json()["message_key"] == "errors.log.notFound"


@pytest.mark.asyncio
async def test_legacy_row_with_existing_template_stays_idempotent(session):
    """旧行已经有同正文模板时，重放应命中 existing 静默返回，不再 400。

    历史行 raw=NULL 的隐藏内容守卫只管「这次会不会把没展示的内容写出去」；
    既然没写、模板早已存在，就不该让幂等语义退化成拒绝。
    """
    _user, project, api, log = await _seed(
        session,
        display='{"password":"literal-secret","ok":1}',
        raw=None,
    )
    project_id, log_id, api_id = project.id, log.id, api.id
    existing = ApiExample(
        api_id=api_id, name="legacy-existing", status_code=200,
        response_body='{"password":"literal-secret","ok":1}', is_default=True,
    )
    session.add(existing)
    await session.commit()
    await session.refresh(existing)
    existing_id = existing.id

    r = await _post(project_id, log_id, "raw-confirm-owner")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == existing_id
    assert len(await _rows(session, api_id)) == 1


@pytest.mark.asyncio
async def test_legacy_dropped_response_header_is_not_over_rejected(session):
    """Set-Cookie 展示时被掩码、写入时本就被丢弃：不构成「发布未展示内容」。

    只比较真正会被写进模板的头；否则安全的历史行也会被全字典比较误杀。
    """
    _user, project, api, log = await _seed(
        session,
        display=PLAIN,
        raw=None,
        response_headers={
            "Content-Type": "application/json",
            "Set-Cookie": "session=literal-secret",
        },
    )
    project_id, log_id, api_id = project.id, log.id, api.id

    r = await _post(project_id, log_id, "raw-confirm-owner")
    assert r.status_code == 200, r.text
    rows = await _rows(session, api_id)
    assert len(rows) == 1
    assert rows[0].response_headers == {"Content-Type": "application/json"}
    assert "literal-secret" not in json.dumps(rows[0].response_headers)


@pytest.mark.asyncio
async def test_large_raw_body_second_call_without_confirm_is_idempotent(session):
    """首次确认发布后，第二次点击（未带确认）应命中 existing，不再 409/叠加模板。"""
    big_raw = '{"data":"' + "x" * 1_000_000 + '"}'
    _user, project, api, log = await _seed(session, display=MASKED, raw=big_raw)
    project_id, log_id, api_id = project.id, log.id, api.id

    first = await _post(
        project_id, log_id, "raw-confirm-owner", confirm_raw=True,
    )
    assert first.status_code == 200, first.text
    second = await _post(project_id, log_id, "raw-confirm-owner")
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert len(await _rows(session, api_id)) == 1
