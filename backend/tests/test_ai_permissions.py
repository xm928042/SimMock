"""AI 操作权限表 / 服务 / GET-PUT 契约（Task 1）。

所有断言都以服务端持久行为为准：默认全关、按用户隔离、读异常 fail closed。
"""
from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.errors import AppError, ErrorCode
from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assistant import permissions as perm_service
from app.services.ai_assistant.permissions import (
    ACTION_LABELS,
    ACTION_LABELS_EN,
    PERMISSION_ACTIONS,
    PERMISSION_DENIED_ERROR_CODE,
    UserAIPermissions,
    action_allowed,
    action_for_capability,
    action_for_grant,
    ensure_action_allowed,
    ensure_permission_or_403,
    load_permissions,
    missing_actions,
    set_permissions,
)
from app.services.ai_knowledge import knowledge_for_error

ALL_CLOSED = {
    "allow_create": False,
    "allow_update": False,
    "allow_delete": False,
    "allow_datasource_query": False,
}
ALL_OPEN = {key: True for key in ALL_CLOSED}
PATH = "/api/v1/ai/assistant/permissions"


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _put(client, username: str, flags: dict[str, bool]):
    return await client.put(PATH, json=flags, headers=_bearer(username))


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def _user(session, username: str, *, is_admin: bool = False) -> User:
    user = User(username=username, password_hash=hash_password("p"), is_admin=is_admin)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


def test_permission_value_object_and_pure_decision():
    """四固定动作 + frozen dataclass + 纯判定，未开启时抛带 p1 的双语 403。"""
    assert ACTION_LABELS == {
        "create": "新增数据", "update": "修改数据", "delete": "删除数据",
        "datasource_query": "数据源查询",
    }
    assert PERMISSION_ACTIONS == (
        "create", "update", "delete", "datasource_query",
    )
    closed = UserAIPermissions(False, False, False, False)
    open_one = UserAIPermissions(True, False, False, False)
    assert closed.as_dict() == ALL_CLOSED
    assert open_one.as_dict() == {**ALL_CLOSED, "allow_create": True}
    with pytest.raises(Exception):  # frozen dataclass 的具体异常由 dataclasses 给出
        open_one.allow_create = False
    assert action_allowed(open_one, "create") is True
    assert action_allowed(closed, "create") is False
    assert action_allowed(closed, "datasource_query") is False
    # 快照由 DB loader / 路由请求模型收口，但纯函数仍不能把 1 这类脏值当 True。
    dirty = UserAIPermissions(1, False, False, False)  # type: ignore[arg-type]
    assert action_allowed(dirty, "create") is False
    with pytest.raises(AppError):
        ensure_action_allowed(dirty, "create")
    assert ensure_action_allowed(open_one, "create") is None
    with pytest.raises(AppError) as exc:
        ensure_action_allowed(closed, "create")
    err = exc.value
    assert err.code_enum is ErrorCode.FORBIDDEN
    assert err.status == 403
    assert err.key == "errors.aiAssistant.permissionDenied"
    assert err.params == {"p1": "新增数据", "p1_en": "Create data"}
    assert err.message == "当前未开启 AI「新增数据」权限，请到 AI 助手设置中开启"
    assert "{}" not in err.message
    assert knowledge_for_error(err.message) is None  # 中文归因文本仍是合法输入
    with pytest.raises(AppError) as unknown:
        ensure_action_allowed(closed, "drop_everything")  # type: ignore[arg-type]
    assert unknown.value.params == {
        "p1": "未知操作", "p1_en": "Unknown action",
    }
    assert "{}" not in unknown.value.message


async def test_permission_error_renders_in_both_locales_bilingual():
    """message_key + params.p1 必须在 zh-CN / en 两侧都渲染，不留占位符。"""
    import json
    import subprocess
    import sys

    node_script = r"""
import { readFileSync } from 'node:fs';
const { createI18n } = await import('vue-i18n');
const zh = (await import('./src/locales/zh-CN/errors.ts')).default.aiAssistant;
const en = (await import('./src/locales/en/errors.ts')).default.aiAssistant;
const map = JSON.parse(readFileSync('../backend/scripts/i18n/errors_map.json', 'utf8'));
const entry = map.entries.find(e => e.key === 'errors.aiAssistant.permissionDenied');
if (!entry) throw new Error('errors_map.json 缺少 permissionDenied');
const i18n = createI18n({ legacy: false, locale: 'zh-CN', messages: {
  'zh-CN': { errors: { aiAssistant: zh } },
  en: { errors: { aiAssistant: en } },
}});
const params = { p1: '新增数据', p1_en: 'Create data' };
i18n.global.locale.value = 'zh-CN';
const gotZh = i18n.global.t(entry.key, params);
i18n.global.locale.value = 'en';
const gotEn = i18n.global.t(entry.key, params);
if (gotZh !== '当前未开启 AI「新增数据」权限，请到 AI 助手设置中开启') {
  throw new Error(`zh render drift: ${gotZh}`);
}
// 英文侧必须用后端下发的 p1_en，不得混入中文，也不得留下占位符。
if (!gotEn.includes('Create data') || gotEn.includes('新增数据')
    || gotEn.includes('{p1}') || gotEn.includes('{p1_en}') || gotEn.includes('{}')) {
  throw new Error(`en render drift: ${gotEn}`);
}
console.log(JSON.stringify({ zh: gotZh, en: gotEn }));
"""
    proc = subprocess.run(
        [sys.executable, "-c", "print('python-only')"], capture_output=True, text=True
    )
    assert proc.returncode == 0
    frontend = __import__("pathlib").Path(__file__).resolve().parents[2] / "frontend"
    import os

    env = {**os.environ, "PATH": os.environ.get("PATH", "")}
    node = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", node_script],
        cwd=frontend, env=env, capture_output=True, text=True,
    )
    assert node.returncode == 0, node.stderr + node.stdout
    rendered = json.loads(node.stdout.strip().splitlines()[-1])
    assert "新增数据" in rendered["zh"]
    assert "Create data" in rendered["en"] and "新增数据" not in rendered["en"]


async def test_missing_row_defaults_closed_and_put_is_isolated(session):
    """缺行 GET 全关、PUT 整体覆盖回读、另一用户仍全关。"""
    user = await _user(session, "perm-owner")
    other = await _user(session, "perm-other")
    assert await load_permissions(session, user.id) == UserAIPermissions(
        False, False, False, False,
    )
    async with _client() as client:
        r = await client.get(PATH, headers=_bearer(user.username))
        assert r.status_code == 200, r.text[:300]
        assert r.json() == ALL_CLOSED
        r2 = await client.put(
            PATH, json={**ALL_CLOSED, "allow_create": True},
            headers=_bearer(user.username),
        )
        assert r2.status_code == 200, r2.text[:300]
        assert r2.json() == {**ALL_CLOSED, "allow_create": True}
        r3 = await client.get(PATH, headers=_bearer(user.username))
        assert r3.json() == {**ALL_CLOSED, "allow_create": True}
        r4 = await client.get(PATH, headers=_bearer(other.username))
        assert r4.status_code == 200 and r4.json() == ALL_CLOSED
        r5 = await client.put(PATH, json=ALL_OPEN, headers=_bearer(user.username))
        assert r5.status_code == 200 and r5.json() == ALL_OPEN
        r6 = await client.get(PATH, headers=_bearer(user.username))
        assert r6.json() == ALL_OPEN


async def test_put_is_strict_about_all_four_booleans(session):
    """缺字段 / 多余字段 / 非 bool（含 0/1 与字符串）一律 422，且不写坏行。"""
    user = await _user(session, "perm-strict")
    bad_payloads = [
        {k: v for k, v in ALL_OPEN.items() if k != "allow_delete"},
        {**ALL_OPEN, "allow_everything": True},
        {**ALL_OPEN, "allow_create": 1},
        {**ALL_OPEN, "allow_update": "true"},
        {**ALL_OPEN, "allow_delete": None},
    ]
    async with _client() as client:
        for payload in bad_payloads:
            r = await client.put(PATH, json=payload, headers=_bearer(user.username))
            assert r.status_code == 422, (payload, r.text[:300])
        assert (await client.get(PATH, headers=_bearer(user.username))).json() == ALL_CLOSED


async def test_admin_is_not_exempt_and_cross_user_put_cannot_leak(session):
    """管理员不因角色自动全开，另一个用户 PUT 不改写管理员行。"""
    admin = await _user(session, "perm-admin", is_admin=True)
    other = await _user(session, "perm-non-admin")
    async with _client() as client:
        before = await client.get(PATH, headers=_bearer(admin.username))
        assert before.status_code == 200 and before.json() == ALL_CLOSED
        assert (await client.put(
            PATH, json=ALL_OPEN, headers=_bearer(other.username),
        )).status_code == 200
        after = await client.get(PATH, headers=_bearer(admin.username))
        assert after.json() == ALL_CLOSED
    assert await load_permissions(session, admin.id) == UserAIPermissions(
        False, False, False, False,
    )
    assert await load_permissions(session, other.id) == UserAIPermissions(
        True, True, True, True,
    )


async def test_loader_fails_closed_on_query_error_and_non_bool_fields(session, monkeypatch):
    """唯一 DB loader 遇查询异常、字段非 bool 均返回全 false。"""
    user = await _user(session, "perm-fail-closed")
    await set_permissions(session, user.id, **ALL_OPEN)

    class BrokenSession:
        async def execute(self, *_args, **_kwargs):
            raise RuntimeError("db unavailable")

    assert await load_permissions(BrokenSession(), user.id) == UserAIPermissions(
        False, False, False, False,
    )

    async def non_bool_execute(_self, *_args, **_kwargs):
        class Result:
            def scalar_one_or_none(self_inner):
                return type("Row", (), {"allow_create": 1, "allow_update": True,
                                        "allow_delete": True,
                                        "allow_datasource_query": True})()
        return Result()

    monkeypatch.setattr(type(session), "execute", non_bool_execute)
    assert await load_permissions(session, user.id) == UserAIPermissions(
        False, False, False, False,
    )
    monkeypatch.undo()


async def test_set_permissions_validates_keys_and_upserts_without_partial_row(session):
    """服务只收四键、整体覆盖，重复写按 user_id 更新而非冲突。"""
    user = await _user(session, "perm-upsert")
    with pytest.raises(ValueError):
        await set_permissions(session, user.id, **{**ALL_OPEN, "allow_everything": True})
    with pytest.raises(ValueError):
        await set_permissions(session, user.id, allow_create=True)
    await set_permissions(session, user.id, **ALL_OPEN)
    await set_permissions(
        session, user.id, **{**ALL_CLOSED, "allow_datasource_query": True},
    )
    assert (await load_permissions(session, user.id)).as_dict() == {
        **ALL_CLOSED, "allow_datasource_query": True,
    }
    from sqlalchemy import func, select
    from app.models.user_ai_permissions import UserAIPermission

    count = (await session.execute(
        select(func.count()).select_from(UserAIPermission).where(
            UserAIPermission.user_id == user.id,
        )
    )).scalar_one()
    assert count == 1


async def test_concurrent_first_puts_converge_without_500(session):
    """同用户并发首写：两次都 2xx，最终值为其一，始终单行（后写胜出）。"""
    from sqlalchemy import func, select
    from app.models.user_ai_permissions import UserAIPermission

    payload_a = {**ALL_CLOSED, "allow_create": True}
    payload_b = {**ALL_CLOSED, "allow_update": True}
    for index in range(3):
        user = await _user(session, f"perm-race-{index}")
        async with _client() as client:
            async def put(payload: dict[str, bool]):
                return await client.put(
                    PATH, json=payload, headers=_bearer(user.username),
                )
            responses = await asyncio.gather(put(payload_a), put(payload_b))
        assert [r.status_code for r in responses] == [200, 200], [
            r.text[:300] for r in responses
        ]
        final = await load_permissions(session, user.id)
        assert final.as_dict() in (payload_a, payload_b)
        count = (await session.execute(
            select(func.count()).select_from(UserAIPermission).where(
                UserAIPermission.user_id == user.id,
            )
        )).scalar_one()
        assert count == 1


async def test_set_permissions_uses_sqlite_upsert_branch(tmp_path):
    """方言守卫的 SQLite 分支也要能 upsert（应用生产库仍是 MySQL）。"""
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models.user_ai_permissions import UserAIPermission

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'perm.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(UserAIPermission.__table__.create)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as sqlite_session:
            await set_permissions(sqlite_session, 7, **ALL_OPEN)
            await set_permissions(
                sqlite_session, 7,
                **{**ALL_CLOSED, "allow_datasource_query": True},
            )
            assert (await load_permissions(
                sqlite_session, 7,
            )).as_dict() == {**ALL_CLOSED, "allow_datasource_query": True}
            count = (await sqlite_session.execute(
                select(func.count()).select_from(UserAIPermission).where(
                    UserAIPermission.user_id == 7,
                )
            )).scalar_one()
            assert count == 1
    finally:
        await engine.dispose()


async def test_delete_user_purges_permission_row_for_single_and_batch_paths(session):
    """单删与批删共用 `_purge_user_references`，两条入口都不得留下权限行。"""
    from sqlalchemy import func, select

    from app.models.user_ai_permissions import UserAIPermission

    admin = await _user(session, "perm-delete-admin", is_admin=True)
    single = await _user(session, "perm-delete-single")
    batched = await _user(session, "perm-delete-batch")
    await set_permissions(session, single.id, **ALL_OPEN)
    await set_permissions(session, batched.id, **ALL_OPEN)
    async with _client() as client:
        r = await client.delete(
            f"/api/v1/users/{single.id}", headers=_bearer(admin.username),
        )
        assert r.status_code == 204, r.text[:300]
        r = await client.post(
            "/api/v1/users/batch",
            json={"action": "delete", "user_ids": [batched.id]},
            headers=_bearer(admin.username),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["success"] == 1
    count = (await session.execute(
        select(func.count()).select_from(UserAIPermission).where(
            UserAIPermission.user_id.in_([single.id, batched.id]),
        )
    )).scalar_one()
    assert count == 0, "删用户后权限行必须为 0（零外键库靠应用层清理）"


async def test_ensure_helper_uses_single_loader_and_awaits_it(session, monkeypatch):
    """路由 helper 只调用 load_permissions 一次；缺行管理员也照样 403。"""
    user = await _user(session, "perm-helper", is_admin=True)
    calls: list[int] = []
    real_loader = perm_service.load_permissions

    async def counting_loader(s, user_id):
        calls.append(user_id)
        return await real_loader(s, user_id)

    monkeypatch.setattr(perm_service, "load_permissions", counting_loader)
    with pytest.raises(AppError) as exc:
        await ensure_permission_or_403(session, user.id, "delete")
    assert calls == [user.id]
    assert exc.value.params == {"p1": "删除数据", "p1_en": "Delete data"}
    await set_permissions(session, user.id, **{**ALL_CLOSED, "allow_delete": True})
    perms = await ensure_permission_or_403(session, user.id, "delete")
    assert perms.allow_delete is True
    assert calls == [user.id, user.id]


# ---------------------------------------------------------------------------
# Task 2：强制点单一真源、C 系列真值表与错误文案
# ---------------------------------------------------------------------------


def test_action_for_capability_truth_table():
    """C 系列 capability → 四动作的唯一真值表；只读/未知一律 None。"""
    assert action_for_capability("create_project") == "create"
    assert action_for_capability("generate_template") == "update"
    assert action_for_capability("generate_pre_steps") == "update"
    assert action_for_capability("delete_targets") == "delete"
    assert action_for_capability("generate_sql") == "datasource_query"
    assert action_for_capability("manual_answer") is None
    assert action_for_capability("navigate") is None
    # 平台调用日志是只读排障数据：不需要任何写/数据源权限，可见性由
    # log_visibility 按项目成员身份单独收口。
    assert action_for_capability("query_call_logs") is None
    assert action_for_capability("query_projects") is None
    assert action_for_capability("query_apis") is None
    assert action_for_capability("unknown_capability") is None
    assert action_for_capability("") is None
    # 禁止按用户文本 / apply mode 猜：签名里不允许再出现第二判据。
    import inspect

    assert list(inspect.signature(action_for_capability).parameters) == ["capability"]


def test_action_for_grant_whitelist():
    """/actions/grant 的 payload.action 白名单：只映射三个可签动作。"""
    assert action_for_grant("create") == "create"
    assert action_for_grant("update") == "update"
    # delete 可映射，但是否落库仍交给 authorize_grant 的 D8 规则拒收。
    assert action_for_grant("delete") == "delete"
    for invalid in ("", "read", "CREATE", "drop_everything", "datasource_query"):
        assert action_for_grant(invalid) is None
    # 运行时脏值也不能被当成合法动作（类型标注只是提示，不是校验）。
    assert action_for_grant(None) is None  # type: ignore[arg-type]
    assert action_for_grant(1) is None  # type: ignore[arg-type]


def test_missing_actions_dedupes_in_canonical_order():
    """缺失动作按 PERMISSION_ACTIONS 固定顺序去重；read/未知值不参与。"""
    closed = UserAIPermissions(False, False, False, False)
    assert missing_actions(closed, ["delete", "create", "delete"]) == [
        "create", "delete",
    ]
    assert missing_actions(closed, []) == []
    assert missing_actions(closed, PERMISSION_ACTIONS) == list(PERMISSION_ACTIONS)
    assert missing_actions(
        closed, ["datasource_query", "delete", "create", "update", "delete"],
    ) == list(PERMISSION_ACTIONS)
    # brief 骨架里的空权限快照写法（[]）也必须失败关闭。
    assert missing_actions([], ["delete", "create", "delete"]) == [  # type: ignore[arg-type]
        "create", "delete",
    ]
    all_open = UserAIPermissions(True, True, True, True)
    assert missing_actions(all_open, PERMISSION_ACTIONS) == []
    one_open = UserAIPermissions(False, True, False, False)
    assert missing_actions(one_open, PERMISSION_ACTIONS) == [
        "create", "delete", "datasource_query",
    ]
    # read 不是 PermissionAction；Task 3 的 plan 裁剪会先排除 read 分支。
    assert missing_actions(closed, ["read", "unknown"]) == []


def test_permission_helpers_have_single_source_of_truth():
    """唯一 DB 读取器 + 纯判定不接收 session + async helper 可 await。"""
    import inspect
    import pathlib

    app_root = pathlib.Path(__file__).resolve().parents[1] / "app"
    readers = [
        path.relative_to(app_root).as_posix()
        for path in app_root.rglob("*.py")
        if "select(UserAIPermission)" in path.read_text(encoding="utf-8")
    ]
    assert readers == ["services/ai_assistant/permissions.py"]
    assert inspect.iscoroutinefunction(perm_service.load_permissions)
    assert inspect.iscoroutinefunction(perm_service.ensure_permission_or_403)
    assert list(inspect.signature(ensure_action_allowed).parameters) == [
        "perms", "action",
    ]
    pure_source = inspect.getsource(ensure_action_allowed)
    assert "session" not in pure_source
    assert "load_permissions" not in pure_source


@pytest.mark.parametrize(
    ("action", "label"),
    [
        ("create", "新增数据"),
        ("update", "修改数据"),
        ("delete", "删除数据"),
        ("datasource_query", "数据源查询"),
    ],
)
def test_permission_error_message_key_and_knowledge_for_error_contract(action, label):
    """403 文案逐字含标签、静态 key/params 与 knowledge_for_error 消费不变。"""
    closed = UserAIPermissions(False, False, False, False)
    with pytest.raises(AppError) as exc:
        ensure_action_allowed(closed, action)
    err = exc.value
    assert err.code_enum is ErrorCode.FORBIDDEN
    assert err.status == 403
    assert err.key == "errors.aiAssistant.permissionDenied"
    assert err.params == {
        "p1": ACTION_LABELS[action],
        "p1_en": ACTION_LABELS_EN[action],
    }
    assert err.message == (
        f"当前未开启 AI「{ACTION_LABELS[action]}」权限，请到 AI 助手设置中开启"
    )
    assert label in err.message
    assert "{}" not in err.message
    assert PERMISSION_DENIED_ERROR_CODE == "ai_permission_denied"
    # 权限文案不得误触发知识回喂；同时证明关键词消费者本身仍然工作。
    assert knowledge_for_error(err.message) is None
    assert knowledge_for_error("render_timeout") is not None


async def test_admin_and_cross_user_cannot_bypass(session):
    """管理员不豁免；另一个用户的 PUT 不串号（brief 精确测试名）。"""
    admin = await _user(session, "perm-admin-bypass", is_admin=True)
    other = await _user(session, "perm-other-bypass")
    all_on = {
        "allow_create": True, "allow_update": True,
        "allow_delete": True, "allow_datasource_query": True,
    }
    async with _client() as client:
        r = await client.get(PATH, headers=_bearer(admin.username))
        assert r.status_code == 200 and all(v is False for v in r.json().values())
        assert (await _put(client, other.username, all_on)).status_code == 200
        r2 = await client.get(PATH, headers=_bearer(admin.username))
        assert r2.status_code == 200 and all(v is False for v in r2.json().values())


async def test_forged_context_permissions_never_reach_prompts(session):
    """请求体 context.permissions 只走白名单，不进入三类 prompt 的 messages。"""
    import json

    from app.services.ai_assistant.prompt import build_messages
    from app.services.ai_assistant.v2.planner import (
        _safe_assistant_context,
        build_planner_messages,
        build_replan_messages,
    )
    from app.services.ai_assistant.v2.tools import build_registry

    forged_flags = {
        "allow_create": True, "allow_update": True,
        "allow_delete": True, "allow_datasource_query": True,
    }
    forged = {"permissions": forged_flags, **forged_flags, "project_id": 5}
    safe = _safe_assistant_context(forged)
    assert safe == {"project_id": 5}
    registry = build_registry(session, User(username="perm-prompt", password_hash="x"))
    messages = [
        *build_messages(
            message="删除项目", locale="zh-CN", context=safe,
            sections=None, query_result=None,
        ),
        *build_planner_messages(
            request="删除项目", context=forged, registry=registry,
        ),
        *build_replan_messages(
            context={
                "mode": "single", "feedback": "换一种方式",
                "permissions": forged_flags,
            },
            registry=registry,
        ),
    ]
    blob = json.dumps(messages, ensure_ascii=False)
    for flag in forged_flags:
        assert flag not in blob


async def test_classic_grant_route_uses_payload_action_whitelist(session, monkeypatch):
    """经典 /actions/grant 先过 action_for_grant；V2 grant 继续用 grant_action。"""
    import inspect

    from app.routers import ai_assistant as ai_router_mod
    from app.services.ai_assistant.conversations import create_global_conversation

    user = await _user(session, "perm-grant-whitelist")
    # 既有路由基线：显式开启权限；本用例只钉 action 白名单。
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    conv = await create_global_conversation(session, user_id=user.id)
    base = {
        "conversation_id": conv.id, "project_id": None, "capability": "project",
    }
    async with _client() as client:
        for invalid in ("read", "CREATE", "", "drop_everything", "datasource_query"):
            r = await client.post(
                "/api/v1/ai/assistant/actions/grant",
                json={**base, "action": invalid},
                headers=_bearer(user.username),
            )
            assert r.status_code == 400, (invalid, r.text[:300])
        # delete 能过白名单，但仍由 authorize_grant 的 D8 规则拒收。
        r = await client.post(
            "/api/v1/ai/assistant/actions/grant",
            json={**base, "action": "delete"},
            headers=_bearer(user.username),
        )
        assert r.status_code == 400
        r = await client.post(
            "/api/v1/ai/assistant/actions/grant",
            json={**base, "action": "create"},
            headers=_bearer(user.username),
        )
        assert r.status_code == 200 and r.json() == {"granted": True}
        # 行为证明：路由确实消费 action_for_grant，而不是把 payload.action 直接下传。
        monkeypatch.setattr(ai_router_mod, "action_for_grant", lambda _action: None)
        r = await client.post(
            "/api/v1/ai/assistant/actions/grant",
            json={**base, "action": "create"},
            headers=_bearer(user.username),
        )
        assert r.status_code == 400
    classic_source = inspect.getsource(ai_router_mod.grant_capability)
    assert "action_for_grant(payload.action)" in classic_source
    v2_source = inspect.getsource(ai_router_mod.grant_v2_step_capability)
    assert 'definition.grant_action or "create"' in v2_source
    assert "action_for_grant" not in v2_source


def test_no_legacy_ai_assist_routes_or_callers():
    """R0：旧 sql-assist / template-assist 已删除，不得复活入口或旁路。"""
    import pathlib

    from app.main import app

    root = pathlib.Path(__file__).resolve().parents[1]
    paths = [r.path for r in app.routes]
    assert not any("sql-assist" in path or "template-assist" in path for path in paths)
    for rel in (
        "app/routers/ai_assist.py", "app/services/ai_assist.py",
        "app/services/ai_assistant/permissions.py",
        "app/routers/ai_assistant.py",
    ):
        path = root / rel
        assert path.exists(), rel
        source = path.read_text(encoding="utf-8")
        assert "sql-assist" not in source
        assert "template-assist" not in source
        assert "sql_assist" not in source
        assert "template_assist" not in source
        if rel == "app/routers/ai_assist.py":
            # 旧文件仍承载 AI 配置 probe 等无关路由；只断言它不能再挂
            # 任何 generate_sql / 模板生成的旁路。
            assert "generate_sql" not in source
            assert "generate_template" not in source
    assert not list((root / "app").rglob("*sql_assist*"))


async def test_legacy_ai_assist_paths_return_404(session):
    """R0：按 404 + 无可达旁路口径实测两条旧入口。"""
    user = await _user(session, "perm-legacy-routes")
    async with _client() as client:
        for project_id, suffix in ((1, "sql-assist"), (1, "template-assist")):
            r = await client.post(
                f"/api/v1/projects/{project_id}/ai/{suffix}",
                json={"message": "生成 SQL"}, headers=_bearer(user.username),
            )
            assert r.status_code == 404, (suffix, r.status_code, r.text[:200])
            assert "permissionDenied" not in r.text


async def test_permission_denied_http_contract_has_static_key(session):
    """真 HTTP 403 响应：固定 FORBIDDEN、静态 message_key、p1 且无字面 {}。"""
    import pathlib

    from app.main import app
    from app.services.ai_assistant.permissions import ensure_permission_or_403

    user = await _user(session, "perm-http-contract")
    # 挂一个临时诊断路由调用 Task 1 helper：所有生产路由调用点都必须 await；
    # 当前 Task 2 尚未接生产强制点，用真 ASGI 响应证明错误文案契约。
    from fastapi import APIRouter, Depends
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import get_session
    from app.deps import get_current_user
    from app.models.user import User as UserModel

    probe = APIRouter()

    @probe.get("/__task2_permission_probe")
    async def _probe(
        session: AsyncSession = Depends(get_session),
        current_user: UserModel = Depends(get_current_user),
    ):
        await ensure_permission_or_403(session, current_user.id, "create")
        return {"ok": True}

    app.include_router(probe)
    try:
        async with _client() as client:
            r = await client.get(
                "/__task2_permission_probe", headers=_bearer(user.username),
            )
        assert r.status_code == 403, r.text[:300]
        body = r.json()
        assert body["error"] == "forbidden"
        assert body["message_key"] == "errors.aiAssistant.permissionDenied"
        assert body["params"] == {
            "p1": ACTION_LABELS["create"],
            "p1_en": ACTION_LABELS_EN["create"],
        }
        assert body["message"] == (
            f"当前未开启 AI「{ACTION_LABELS['create']}」权限，请到 AI 助手设置中开启"
        )
        assert "{}" not in body["message"]
        assert "message_en" not in body
        assert knowledge_for_error(body["message"]) is None
    finally:
        app.router.routes = [
            route for route in app.router.routes
            if getattr(route, "path", None) != "/__task2_permission_probe"
        ]
    source = pathlib.Path(__file__).resolve()
    assert source.exists()
