"""确认卡必须绑定「被覆盖的那一版」——否则用户确认 A、实际执行 B（审计 I-4）。

## 洞在哪

`c4_payload_digest` 只覆盖**新载荷**（`response_body` / `pre_steps`），
`confirm_and_apply_template` 的 `before` 是在 **apply 那一刻**从库里读的，
从不与用户确认时看到的值比对。于是：

1. 用户预览：`X → Y`，签票；
2. 别人（或另一个标签页）把模板改成 `Z`；
3. 用户点「确认」→ 写入 `Y`，`Z` 静默丢失。

用户确认的是「X 变 Y」，实际执行的是「Z 变 Y」——这正是本项目的硬约束
「确认清单与执行清单必须逐项相等，不可出现确认 A 实际执行 B」要禁止的。

## 修法

把 `before` 并进载荷摘要。三个时点各自重算，任一窗口内的并发修改都会
让摘要对不上：

- preview → confirm-token：摘要不符 → 400「载荷与预览不一致，请重新预览」
- confirm-token → apply：票据校验不符 → 拒绝执行，**零写入**

摘要比对有个前提：比对时读到的旧值必须真的是库里的旧值。路由先把 ex
读进 identity map（expire_on_commit=False，不会过期），服务层再查拿到的
还是那个实例——所以 apply 在票据消费之后还要在行锁内重读一次并复核
（``test_apply_rejects_when_body_changes_inside_the_request`` 盯的就是这段）。

测试全部断言「并发写入的值仍在」，而不只是断言返回了错误码——拒绝
之后又把人家覆盖掉，等于没拒绝。
"""
from __future__ import annotations

import pathlib

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password

# B6-02 域 3：这些用例钉的是迁移前的 V1 模板写路径（preview/confirm/apply），
# 默认工作台已切 v2_only，需临时把代码默认置回 legacy 才能测旧路径。
pytestmark = pytest.mark.pre_migration_v1("bank_variable", "workbench", "steps")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"t9{username}", name=username, owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/tpl")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex1", response_body='{"old": 1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    session.add(UserAIPermission(
        user_id=u.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return u, proj, api, ex


async def _conv(session, user, project_id=None):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=project_id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def _grant(c, username, conv_id, project_id, capability):
    r = await c.post(
        "/api/v1/ai/assistant/actions/grant",
        json={"conversation_id": conv_id, "project_id": project_id,
              "capability": capability, "action": "update"},
        headers=_bearer(username),
    )
    assert r.status_code == 200, r.text[:300]


async def _concurrent_edit(session, ex, *, body=None, pre_steps=None, headers=None):
    """模拟「另一个标签页 / 另一个成员」在窗口期内改了同一条示例。"""
    await session.refresh(ex)
    if body is not None:
        ex.response_body = body
    if pre_steps is not None:
        ex.pre_steps = pre_steps
    if headers is not None:
        ex.response_headers = headers
    session.add(ex)
    await session.commit()


# ---------------------------------------------------------------------------
# C4：response_body
# ---------------------------------------------------------------------------


async def test_confirm_token_rejects_when_body_changed_after_preview(session):
    """preview 之后模板被改 → 旧摘要签不出票（先拦住，别等到 apply）。"""
    owner, proj, api, ex = await _seed(session, "t9a")
    conv = await _conv(session, owner, proj.id)
    new_body = '{"new": 2}'
    async with _client() as c:
        await _grant(c, "t9a", conv.id, proj.id, "response_template")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": new_body},
            headers=_bearer("t9a"),
        )
        assert r.status_code == 200, r.text[:300]
        digest = r.json()["payload_digest"]

    await _concurrent_edit(session, ex, body='{"someone": "else"}')

    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": new_body,
                  "payload_digest": digest},
            headers=_bearer("t9a"),
        )
    assert r.status_code == 400, f"模板已变却仍签出票据：{r.status_code} {r.text[:300]}"

    await session.refresh(ex)
    assert ex.response_body == '{"someone": "else"}', "签票被拒不该动库"


async def test_apply_rejects_when_body_changed_after_token(session):
    """签票之后模板被改 → apply 必须拒绝，**且并发写入的值不能被覆盖**。"""
    owner, proj, api, ex = await _seed(session, "t9b")
    conv = await _conv(session, owner, proj.id)
    new_body = '{"new": 2}'
    async with _client() as c:
        await _grant(c, "t9b", conv.id, proj.id, "response_template")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": new_body},
            headers=_bearer("t9b"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": new_body,
                  "payload_digest": digest},
            headers=_bearer("t9b"),
        )
        assert r.status_code == 200, r.text[:300]
        token = r.json()["token"]

    await _concurrent_edit(session, ex, body='{"someone": "else"}')

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": new_body,
                  "confirm_token": token},
            headers=_bearer("t9b"),
        )
    # 钉 400 而不是 >=400：500 也会满足 >=400，于是「崩溃」会被当成「按预期拒绝」。
    assert r.status_code == 400, f"模板已被别人改过，仍执行了写入：{r.status_code} {r.text[:300]}"

    await session.refresh(ex)
    assert ex.response_body == '{"someone": "else"}', (
        f"拒绝执行后又把并发写入覆盖掉了：{ex.response_body!r}"
    )


async def test_apply_succeeds_when_nothing_changed(session):
    """正向对照：没人动过就必须正常执行——否则上面的拒绝可能只是「永远拒绝」。"""
    owner, proj, api, ex = await _seed(session, "t9c")
    conv = await _conv(session, owner, proj.id)
    new_body = '{"new": 2}'
    async with _client() as c:
        await _grant(c, "t9c", conv.id, proj.id, "response_template")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": new_body},
            headers=_bearer("t9c"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": new_body,
                  "payload_digest": digest},
            headers=_bearer("t9c"),
        )
        token = r.json()["token"]
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": new_body,
                  "confirm_token": token},
            headers=_bearer("t9c"),
        )
    assert r.status_code == 200, r.text[:300]
    await session.refresh(ex)
    assert ex.response_body == new_body


async def test_apply_rejects_when_headers_changed_after_token(session):
    """headers 也在 pre-image 里：它决定 upstream_refs 这个派生列。

    只绑正文时，并发改 headers 会被放行——apply 用确认时没看到的 headers
    重算引用，数据库里 headers 是新值、refs 却按旧值算，运行时按列路由就漂了。
    """
    owner, proj, api, ex = await _seed(session, "t9g")
    conv = await _conv(session, owner, proj.id)
    new_body = '{"new": 2}'
    async with _client() as c:
        await _grant(c, "t9g", conv.id, proj.id, "response_template")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": new_body},
            headers=_bearer("t9g"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": new_body,
                  "payload_digest": digest},
            headers=_bearer("t9g"),
        )
        token = r.json()["token"]

    await _concurrent_edit(session, ex, headers='{"X-Trace": "2"}')

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": new_body,
                  "confirm_token": token},
            headers=_bearer("t9g"),
        )
    assert r.status_code == 400, (
        f"headers 被并发改过仍写入（refs 会按旧 headers 算）：{r.status_code} {r.text[:300]}"
    )
    await session.refresh(ex)
    assert ex.response_headers == '{"X-Trace": "2"}'


async def test_apply_rejects_when_body_changes_inside_the_request(session, monkeypatch):
    """窗口不止在请求之间：apply 请求**内部**提交的修改也不能被覆盖。

    前两条用例都是在 apply 之前把库改好，apply 的第一次 SELECT 就看得见。
    真正的窄窗口在请求内部：路由先把 ex 读进 identity map（expire_on_commit
    =False，不会过期），服务层的 _load_target 再查拿到的还是那个旧实例；
    票据消费又 commit 了一次（结束事务、释放锁）。这期间别人提交的修改，
    没有「锁内重读 + 复核」就会被 UPDATE 静默盖掉。

    这里把并发提交插在 verify 通过之后（= 票据已消费、写入尚未发生），
    并用 synchronize_session=False 保证本地实例仍是旧的——正是真实场景。
    """
    from sqlalchemy import update as _update

    from app.services.ai_assistant import write_actions as wa

    owner, proj, api, ex = await _seed(session, "t9f")
    conv = await _conv(session, owner, proj.id)
    new_body = '{"new": 2}'
    async with _client() as c:
        await _grant(c, "t9f", conv.id, proj.id, "response_template")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": new_body},
            headers=_bearer("t9f"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": new_body,
                  "payload_digest": digest},
            headers=_bearer("t9f"),
        )
        token = r.json()["token"]

        real_verify = wa.verify_token

        async def _verify_then_commit_elsewhere(*args, **kwargs):
            ok, why = await real_verify(*args, **kwargs)
            if ok:
                # 另一个会话在「票据已消费、写入未发生」的窗口里提交了新正文。
                await session.execute(
                    _update(ApiExample)
                    .where(ApiExample.id == ex.id)
                    .values(response_body='{"someone": "else"}')
                    .execution_options(synchronize_session=False)
                )
            return ok, why

        monkeypatch.setattr(wa, "verify_token", _verify_then_commit_elsewhere)
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": new_body,
                  "confirm_token": token},
            headers=_bearer("t9f"),
        )
    assert r.status_code == 400, (
        f"请求内部被并发改过仍写入：{r.status_code} {r.text[:300]}"
    )
    await session.refresh(ex)
    assert ex.response_body == '{"someone": "else"}', (
        f"锁内复核没兜住，并发写入被覆盖：{ex.response_body!r}"
    )


# ---------------------------------------------------------------------------
# C5：pre_steps（同一条链，同样的窗口）
# ---------------------------------------------------------------------------


async def test_rejection_message_names_the_right_subject(session):
    """模板被并发改掉时，文案必须说「模板」，不能说「SQL」。

    票据校验原先写死「SQL 已变更，请重新试运行」，可 C4 的用户从没写过 SQL。
    并发保护一上线，这句话就变成用户最容易撞见的一句——它得说人话。
    """
    owner, proj, api, ex = await _seed(session, "t9e")
    conv = await _conv(session, owner, proj.id)
    new_body = '{"new": 2}'
    async with _client() as c:
        await _grant(c, "t9e", conv.id, proj.id, "response_template")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": new_body},
            headers=_bearer("t9e"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": new_body,
                  "payload_digest": digest},
            headers=_bearer("t9e"),
        )
        token = r.json()["token"]

    await _concurrent_edit(session, ex, body='{"someone": "else"}')

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "response_body": new_body,
                  "confirm_token": token},
            headers=_bearer("t9e"),
        )
    msg = r.text
    assert r.status_code >= 400, msg[:300]
    assert "模板已变更" in msg, f"模板变更却说成别的：{msg[:300]}"
    assert "SQL" not in msg, f"对模板用户说 SQL 变了：{msg[:300]}"


def test_every_verify_call_site_names_its_own_copy():
    """结构守卫：每个 ``verify_token`` 调用点都必须显式给出三句文案。

    省略参数会静默退回中性默认值——C6/C7 当初就是这样拿到「内容已变更，
    请重新试运行」的（既说错了对象，又指了个不存在的动作）。文本计数式
    断言（数某个字面量出现几次）既会随实现长大而假红，也会漏掉「什么都不
    传」，所以这里按 AST 走调用关系。
    """
    import ast

    src = (pathlib.Path(__file__).resolve().parents[1]
           / "app/services/ai_assistant/write_actions.py").read_text(encoding="utf-8")
    calls = [n for n in ast.walk(ast.parse(src))
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name)
             and n.func.id == "verify_token"]
    assert len(calls) == 5, (
        f"verify_token 调用点变成 {len(calls)} 个：新增/删除时请复核文案并更新本守卫"
    )
    for call in calls:
        kws = {k.arg: ast.unparse(k.value) for k in call.keywords if k.arg}
        for name in ("mismatch_message", "context_mismatch_message", "retry_hint"):
            assert name in kws, (
                f"write_actions.py:{call.lineno} 的 verify_token 没传 {name}，"
                "会静默退回中性文案"
            )
    # 模板路径（C4/C5）必须走模板口径，不能跟着别的能力一起漂
    template_sites = [c for c in calls
                      if {k.arg: ast.unparse(k.value) for k in c.keywords}
                      .get("mismatch_message") == "_TEMPLATE_CHANGED"]
    assert len(template_sites) == 1, "模板路径的摘要失配文案必须走 _TEMPLATE_CHANGED"


async def test_sql_token_still_says_sql(session):
    """反向穷举：C8 的 SQL 票据仍要说「SQL 已变更」（含中英文之间的空格）。"""
    from app.services.ai_assistant.write_actions import _SQL_CHANGED, c4_payload_digest
    from app.services.confirm_token import check_shape, issue as issue_token

    payload = {"sql_text": "SELECT 1"}
    token = issue_token(c4_payload_digest(payload), None, {"account": 1}, True)
    ok, why = check_shape(token, c4_payload_digest({"sql_text": "SELECT 2"}),
                          None, {"account": 1}, True,
                          mismatch_message=_SQL_CHANGED,
                          context_mismatch_message=_SQL_CHANGED,
                          retry_hint="请重新试运行")
    assert ok is False and why == "SQL 已变更，请重新试运行", why


# ---------------------------------------------------------------------------
# C5：pre_steps（同一条链，同样的窗口）
# ---------------------------------------------------------------------------


async def test_apply_rejects_when_pre_steps_changed_after_token(session):
    owner, proj, api, ex = await _seed(session, "t9d")
    op = BankOperation(project_id=proj.id, name="查订单", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    pre_steps = [{"op_id": op.id, "order": 0, "continue_on_error": False}]
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "t9d", conv.id, proj.id, "pre_steps")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": pre_steps},
            headers=_bearer("t9d"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "pre_steps": pre_steps,
                  "payload_digest": digest},
            headers=_bearer("t9d"),
        )
        assert r.status_code == 200, r.text[:300]
        token = r.json()["token"]

    concurrent = [{"op_id": op.id, "order": 0, "continue_on_error": True}]
    await _concurrent_edit(session, ex, pre_steps=concurrent)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "pre_steps": pre_steps,
                  "confirm_token": token},
            headers=_bearer("t9d"),
        )
    assert r.status_code == 400, f"pre_steps 已被改过仍写入：{r.status_code} {r.text[:300]}"
    await session.refresh(ex)
    assert ex.pre_steps == concurrent, (
        f"拒绝执行后又覆盖了并发写入：{ex.pre_steps!r}"
    )
