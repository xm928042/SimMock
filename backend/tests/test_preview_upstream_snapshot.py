"""模板预览 / 表达式试用读取上游快照（2026-11-06）。

真跑（``routers/mock.py``）会加载 0053 快照再喂给模板；编辑器预览
（``/template/preview``）与变量悬浮试用（``/template/try``）原先把
``upstream`` 写死为 None，于是出现「01 已调用、02 真跑成功，但预览仍报
upstream.api[...] 未定义」。本文件钉住三条判据：

1. 同项目成员预览能读到项目内最近快照（空 session = 真跑未带会话的语义）；
2. ``/template/try`` 的裸表达式走同一条加载链路；
3. 非成员与跨项目都读不到快照（权限闸 + project_id 谓词）。

反向自证：
- 删掉 ``_build_ctx_with_vars`` 里的 ``load_snapshots`` 调用 → 前两条红；
- 把 ``load_snapshots`` 的 project_id 改成别的值 / 去掉成员闸 → 后两条红。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services import upstream_snapshots as svc


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_user(session, code: str) -> User:
    user = User(username=f"up-{code}", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _seed_project(session, code: str, owner: User) -> Project:
    project = Project(code=code, name=code, owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _seed_api(session, project: Project, path: str) -> Api:
    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _write_snapshot(
    session, project: Project, api: Api, username: str, session_key: str = "s1",
) -> None:
    await svc.record_snapshot(
        session,
        project_id=project.id,
        session_key=session_key,
        api_id=api.id,
        example_id=api.id + 1000,
        status_code=200,
        body_text=json.dumps({"username": username}, ensure_ascii=False),
    )


async def _preview(
    user: User, project: Project, api: Api, template: str,
    response_headers: dict | None = None,
) -> dict:
    payload = {
        "template": template,
        "mode": "json",
        "request": {
            "method": "GET", "path": "/", "headers": {},
            "query": {}, "path_params": {},
        },
        "project_id": project.id,
        "api_id": api.id,
    }
    if response_headers is not None:
        payload["response_headers"] = response_headers
    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=_bearer(user.username),
            json=payload,
        )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_preview_reads_latest_project_snapshot(session):
    user = await _seed_user(session, "owner")
    project = await _seed_project(session, "prev-up", user)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")
    await _write_snapshot(session, project, upstream_api, "alice")

    body = await _preview(
        user, project, target_api,
        json.dumps({"username": f"${{upstream.api[{upstream_api.id}].body.username}}"}),
    )
    assert body["ok"] is True, body
    assert json.loads(body["output"]) == {"username": "alice"}


@pytest.mark.asyncio
async def test_try_expression_reads_upstream_snapshot(session):
    user = await _seed_user(session, "try-owner")
    project = await _seed_project(session, "try-up", user)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")
    await _write_snapshot(session, project, upstream_api, "bob")

    async with _client() as c:
        r = await c.post(
            "/api/v1/template/try",
            headers=_bearer(user.username),
            json={
                "expression": f"upstream.api[{upstream_api.id}].body.username",
                "project_id": project.id,
                "api_id": target_api.id,
                "request": {"method": "GET", "path": "/", "headers": {},
                            "query": {}, "path_params": {}},
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True, body
    assert body["value"] == "bob"


@pytest.mark.asyncio
async def test_non_member_preview_cannot_read_snapshot(session):
    owner = await _seed_user(session, "secret-owner")
    project = await _seed_project(session, "prev-secret", owner)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")
    await _write_snapshot(session, project, upstream_api, "top-secret")
    outsider = await _seed_user(session, "outsider")

    body = await _preview(
        outsider, project, target_api,
        json.dumps({
            "username": (
                f"${{default(upstream.api[{upstream_api.id}].body.username, 'NO-SNAP')}}"
            ),
        }),
    )
    assert body["ok"] is True, body
    assert json.loads(body["output"]) == {"username": "NO-SNAP"}
    assert "top-secret" not in json.dumps(body, ensure_ascii=False)


@pytest.mark.asyncio
async def test_preview_snapshot_is_project_scoped(session):
    user = await _seed_user(session, "scope")
    project_a = await _seed_project(session, "prev-a", user)
    project_b = await _seed_project(session, "prev-b", user)
    upstream_a = await _seed_api(session, project_a, "/test01")
    target_a = await _seed_api(session, project_a, "/test02")
    upstream_b = await _seed_api(session, project_b, "/test01")
    # 两个项目里的 api id 不同；同一模板只应读项目 A 的快照。
    await _write_snapshot(session, project_a, upstream_a, "from-a")
    await _write_snapshot(session, project_b, upstream_b, "from-b")

    body = await _preview(
        user, project_a, target_a,
        json.dumps({"username": f"${{upstream.api[{upstream_a.id}].body.username}}"}),
    )
    assert body["ok"] is True, body
    assert json.loads(body["output"]) == {"username": "from-a"}
    assert "from-b" not in json.dumps(body, ensure_ascii=False)

    # 反向：模板引用**另一个项目**的 api id。若 load_snapshots 丢掉 project_id
    # 谓词，这里会读到项目 B 的快照（服务层有该谓词，但预览这一层也要钉住）。
    other = await _preview(
        user, project_a, target_a,
        json.dumps({
            "username": (
                f"${{default(upstream.api[{upstream_b.id}].body.username, 'CROSS')}}"
            ),
        }),
    )
    assert other["ok"] is True, other
    assert json.loads(other["output"]) == {"username": "CROSS"}
    assert "from-b" not in json.dumps(other, ensure_ascii=False)


@pytest.mark.asyncio
async def test_preview_without_snapshot_keeps_default_semantics(session):
    user = await _seed_user(session, "empty")
    project = await _seed_project(session, "prev-empty", user)
    target_api = await _seed_api(session, project, "/test02")

    body = await _preview(
        user, project, target_api,
        json.dumps({"username": "${default(upstream.api[999].body.username, 'NONE')}"}),
    )
    assert body["ok"] is True, body
    assert json.loads(body["output"]) == {"username": "NONE"}


@pytest.mark.asyncio
async def test_preview_loads_refs_from_response_headers(session, monkeypatch):
    """响应头里的上游引用也要参与加载（与正文同一条扫描路径）。"""
    user = await _seed_user(session, "hdr")
    project = await _seed_project(session, "prev-hdr", user)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")
    await _write_snapshot(session, project, upstream_api, "from-header")

    import app.routers.template_tools as tt
    seen: set[tuple[str, int]] = set()
    real = tt.load_snapshots

    async def spy(sess, project_id, session_key, refs):
        seen.update(refs)
        return await real(sess, project_id, session_key, refs)

    monkeypatch.setattr(tt, "load_snapshots", spy)
    body = await _preview(
        user, project, target_api, json.dumps({"ok": True}),
        response_headers={
            "X-Upstream": f"${{upstream.api[{upstream_api.id}].body.username}}",
        },
    )
    assert body["ok"] is True, body
    assert ("api", upstream_api.id) in seen


@pytest.mark.asyncio
async def test_preview_scanner_failure_degrades_to_fallback(session, monkeypatch):
    """扫描器异常也只能降级为空 upstream，不能把预览打成 500。"""
    user = await _seed_user(session, "scanfail")
    project = await _seed_project(session, "prev-scanfail", user)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")

    import app.routers.template_tools as tt

    def broken(*args, **kwargs):
        raise RuntimeError("scanner exploded")

    monkeypatch.setattr(tt, "refs_from_template", broken)
    body = await _preview(
        user, project, target_api,
        json.dumps({
            "username": (
                f"${{default(upstream.api[{upstream_api.id}].body.username, 'FALLBACK')}}"
            ),
        }),
    )
    assert body["ok"] is True, body
    assert json.loads(body["output"]) == {"username": "FALLBACK"}


@pytest.mark.asyncio
async def test_snapshot_load_runs_inside_savepoint(session, monkeypatch):
    """快照加载必须包在 SAVEPOINT 里。

    真跑 ``mock.py`` 有同款约束：吞掉异常但不在事务里回滚，PG 上一条失败语句
    会让请求事务进入 aborted 状态，后续 ``_project_global_headers`` 再查库就 500。
    这里直接钉住调用时处于 nested transaction，而不是等真库复现。
    """
    user = await _seed_user(session, "savepoint")
    project = await _seed_project(session, "prev-savepoint", user)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")

    import app.routers.template_tools as tt
    seen_nested: list[bool] = []
    real = tt.load_snapshots

    async def spy(sess, project_id, session_key, refs):
        seen_nested.append(bool(sess.in_nested_transaction()))
        return await real(sess, project_id, session_key, refs)

    monkeypatch.setattr(tt, "load_snapshots", spy)
    body = await _preview(
        user, project, target_api,
        json.dumps({
            "username": (
                f"${{default(upstream.api[{upstream_api.id}].body.username, 'NONE')}}"
            ),
        }),
    )
    assert body["ok"] is True, body
    assert seen_nested == [True], f"load_snapshots 不在 SAVEPOINT 内：{seen_nested}"


@pytest.mark.asyncio
async def test_snapshot_load_failure_degrades_and_leaves_session_usable(
    session, monkeypatch,
):
    """加载抛错也必须 200，且失败后的项目头查询不能连带把预览打成 500。

    SAVEPOINT 的作用是在失败语句后保住外层事务；这里让 load_snapshots 在
    nested 事务内抛错，随后 preview 仍会走 `_project_global_headers` 查询。
    若事务已被打坏（PG aborted），这条会 500 而不是兜底值。
    """
    user = await _seed_user(session, "loadfail")
    project = await _seed_project(session, "prev-loadfail", user)
    upstream_api = await _seed_api(session, project, "/test01")
    target_api = await _seed_api(session, project, "/test02")

    import app.routers.template_tools as tt

    async def boom(sess, project_id, session_key, refs):
        assert sess.in_nested_transaction(), "失败路径也必须先开 SAVEPOINT"
        raise RuntimeError("snapshot store unavailable")

    monkeypatch.setattr(tt, "load_snapshots", boom)
    body = await _preview(
        user, project, target_api,
        json.dumps({
            "username": (
                f"${{default(upstream.api[{upstream_api.id}].body.username, 'DEGRADED')}}"
            ),
        }),
    )
    assert body["ok"] is True, body
    assert json.loads(body["output"]) == {"username": "DEGRADED"}