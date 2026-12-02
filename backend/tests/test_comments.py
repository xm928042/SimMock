"""WP10：项目协作评论。"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.errors import AppError
from app.main import app
from app.models.api import Api
from app.models.comment import Comment
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.routers import comments as comments_module
from app.routers.comments import delete_comment
from app.security import create_access_token, hash_password
from app.services.project_locks import lock_project_exclusive
from tests.lock_wait import conn_id, wait_lock_wait


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="c-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="c-p", name="c-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


@pytest.mark.asyncio
async def test_comment_create_list_delete(session):
    u, p, a = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "这里要加边界值"},
        )
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}", headers=_bearer(u.username)
        )).json()
        assert len(rows) == 1 and rows[0]["body"] == "这里要加边界值"
        d = await c.delete(f"/api/v1/comments/{cid}", headers=_bearer(u.username))
        assert d.status_code == 204
        rows = (await c.get(f"/api/v1/projects/{p.id}/comments", headers=_bearer(u.username))).json()
        assert rows == []


@pytest.mark.asyncio
async def test_comment_boundaries(session):
    """空正文 422；不挂 api/example 400；非本人删除 403。"""
    u, p, a = await _seed(session)
    other = User(username="c-other", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        empty = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "   "},
        )
        assert empty.status_code == 400, empty.text
        no_target = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"body": "hello"},
        )
        assert no_target.status_code == 400, no_target.text
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "mine"},
        )
        cid = r.json()["id"]
        # 非成员与不存在统一 404，避免按 id 枚举评论
        forbidden = await c.delete(f"/api/v1/comments/{cid}", headers=_bearer(other.username))
        assert forbidden.status_code == 404, forbidden.text


@pytest.mark.asyncio
async def test_comment_rejects_cross_project_target(session):
    u, p, a = await _seed(session)
    other = Project(code="c-other", name="c-other", owner_id=u.id)
    session.add(other)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{other.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "wrong project"},
        )
        assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_viewer_cannot_create_comment(session):
    from app.models.project import ProjectMember

    u, p, a = await _seed(session)
    viewer = User(username="c-viewer", password_hash=hash_password("p"))
    session.add(viewer)
    await session.commit()
    await session.refresh(viewer)
    session.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(viewer.username),
            json={"api_id": a.id, "body": "viewer"},
        )
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_public_project_outsider_cannot_comment(session):
    u, p, a = await _seed(session)
    p.is_public = True
    outsider = User(username="c-outsider", password_hash=hash_password("p"))
    session.add(outsider)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(outsider.username),
            json={"api_id": a.id, "body": "outsider"},
        )
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_comment_rejects_api_example_mismatch(session):
    u, p, a = await _seed(session)
    from app.models.example import ApiExample
    a2 = Api(project_id=p.id, method="GET", path="/y")
    session.add(a2)
    await session.commit()
    await session.refresh(a2)
    ex = ApiExample(api_id=a2.id, name="e", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "example_id": ex.id, "body": "mismatch"},
        )
        assert r.status_code == 400, r.text




# ----------------------------------------------------------------------
# 昵称显示（2026-11-13）：评论应返回当前 display_name，用户被删后回退账号名
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_comment_returns_display_name(session):
    """评论接口应返回作者当前昵称（display_name），与设置页承诺一致。"""
    from app.models.project import ProjectMember

    owner = User(username="c-owner", password_hash=hash_password("p"))
    author = User(username="c-nick", display_name="昵称甲", password_hash=hash_password("p"))
    session.add_all([owner, author])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(author)
    p = Project(code="c-nick-p", name="c-nick-p", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=author.id))
    await session.commit()
    a = Api(project_id=p.id, method="GET", path="/nick")
    session.add(a)
    await session.commit()
    await session.refresh(a)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(author.username),
            json={"api_id": a.id, "body": "带昵称的评论"},
        )
        assert r.status_code == 201, r.text
        # 创建响应就应带昵称
        assert r.json()["display_name"] == "昵称甲"
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}", headers=_bearer(owner.username)
        )).json()
        assert rows[0]["display_name"] == "昵称甲"

        # 用户改昵称后，评论列表应实时跟随（显示当前昵称，2026-11-13 裁决）
        author.display_name = "昵称乙"
        await session.commit()
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}", headers=_bearer(owner.username)
        )).json()
        assert rows[0]["display_name"] == "昵称乙"

        # 用户被删除（user_id SET NULL）→ 昵称回退 None，前端退回显示账号名
        await session.delete(author)
        await session.commit()
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}", headers=_bearer(owner.username)
        )).json()
        assert rows[0]["display_name"] is None
        assert rows[0]["username"] is None
        assert rows[0]["avatar_url"] is None


@pytest.mark.asyncio
async def test_comment_returns_avatar_url(session):
    """评论应返回作者头像 URL；用户删除后回退 None（前端首字母兜底）。"""
    import base64
    import hashlib

    from app.models.project import ProjectMember
    from app.models.storage_object import StorageObject

    owner = User(username="c-av-owner", password_hash=hash_password("p"))
    author = User(username="c-av-author", display_name="有头像",
                  password_hash=hash_password("p"))
    session.add_all([owner, author])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(author)

    raw = b"pngbytes!"
    obj = StorageObject(
        source="db", mime="image/png", size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        content_b64=base64.b64encode(raw).decode("ascii"),
    )
    session.add(obj)
    await session.commit()
    await session.refresh(obj)
    author.avatar_object_id = obj.id
    await session.commit()

    p = Project(code="c-av-p", name="c-av-p", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=author.id))
    await session.commit()
    a = Api(project_id=p.id, method="GET", path="/av")
    session.add(a)
    await session.commit()
    await session.refresh(a)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(author.username),
            json={"api_id": a.id, "body": "带头像的评论"},
        )
        assert r.status_code == 201, r.text
        expected = f"/api/v1/users/avatars/{obj.id}"
        assert r.json()["avatar_url"] == expected

        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}",
            headers=_bearer(owner.username),
        )).json()
        assert rows[0]["avatar_url"] == expected

        # 头像 URL 登录即可读（评论场景所有成员都该能看到作者头像）
        img = await c.get(expected, headers=_bearer(owner.username))
        assert img.status_code == 200
        assert img.headers["content-type"].startswith("image/")

        # 用户删除 → 头像 URL 回退 None，前端首字母兜底
        await session.delete(author)
        await session.commit()
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}",
            headers=_bearer(owner.username),
        )).json()
        assert rows[0]["avatar_url"] is None


@pytest.mark.asyncio
async def test_demoted_admin_cannot_delete_others_comment_with_stale_identity(session):
    """等待期间被降权的管理员不能凭请求期 is_admin 删他人评论（Round 6 P2）。

    直接调用端点函数，才能构造「内存里仍是旧管理员」的请求期快照。
    """
    owner, p, a = await _seed(session)
    admin = User(
        username="c-admin", password_hash=hash_password("p"), is_admin=True,
    )
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    c = Comment(project_id=p.id, api_id=a.id, user_id=owner.id, body="别人的评论")
    session.add(c)
    await session.commit()
    await session.refresh(c)

    await session.execute(
        text("UPDATE simmock_users SET is_admin = 0 WHERE id = :uid"),
        {"uid": admin.id},
    )
    assert admin.is_admin is True, "测试前提：内存里仍是请求期快照"

    with pytest.raises(AppError) as excinfo:
        await delete_comment(comment_id=c.id, user=admin, session=session)
    assert excinfo.value.key == "errors.comment.notFound"
    assert (await session.get(Comment, c.id)) is not None, "评论竟然被删了"


# ---------------------------------------------------------------------------
# Round 5 §5.6 defer：被移出成员在 RR 旧快照下不得删自己的评论
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def poll_session():
    """AUTOCOMMIT 会话：轮询 performance_schema 的锁等待视图。"""
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def tx_maker():
    """非 AUTOCOMMIT 会话工厂：每个 session 持有真实事务与行锁（RR 快照）。"""
    engine = create_async_engine(get_settings().db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_removed_member_cannot_delete_own_comment_under_stale_snapshot(
    session, tx_maker, poll_session,
):
    """等待 Project 锁期间被移出项目：普通读会读回旧成员行，必须当前读。

    双连接模拟 RR：请求方先用 ``CONNECTION_ID()`` 建立快照（此刻成员行仍在），
    随后停在 Project S 锁上；另一事务在同一项目上持 X 锁、删成员行并提交。
    若成员判据是普通读，请求方拿到锁后仍会看到旧快照里的成员行并删评论。
    """
    owner, p, a = await _seed(session)
    member = User(username="c-member", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    session.add(ProjectMember(
        project_id=p.id, user_id=member.id, role="member"))
    await session.commit()
    c = Comment(
        project_id=p.id, api_id=a.id, user_id=member.id, body="我的评论")
    session.add(c)
    await session.commit()
    await session.refresh(c)

    async with tx_maker() as remover, tx_maker() as requester:
        assert await lock_project_exclusive(remover, p.id) is True
        await remover.execute(delete(ProjectMember).where(
            ProjectMember.project_id == p.id,
            ProjectMember.user_id == member.id,
        ))
        # 连接 id 必须在任务启动前取：任务运行期间会话正被它使用。
        requester_tid = await conn_id(requester)
        remover_tid = await conn_id(remover)
        task = asyncio.create_task(delete_comment(
            comment_id=c.id, user=member, session=requester,
        ))
        await wait_lock_wait(
            poll_session, blocker_tid=remover_tid, waiter_tid=requester_tid,
            object_name="simmock_projects", index_name="PRIMARY",
        )
        assert not task.done(), "请求方应停在 Project 共享锁上"
        await remover.commit()

        with pytest.raises(AppError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        assert excinfo.value.key == "errors.comment.notFound"
    assert (await session.get(Comment, c.id)) is not None, (
        "被移出的成员在旧快照下仍然删掉了评论")


@pytest.mark.asyncio
async def test_owner_and_current_member_can_still_delete(session):
    """当前读不得误伤：成员删自己的、owner 删成员的评论都照常。"""
    owner, p, a = await _seed(session)
    member = User(username="c-member2", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    session.add(ProjectMember(
        project_id=p.id, user_id=member.id, role="member"))
    await session.commit()

    own = Comment(
        project_id=p.id, api_id=a.id, user_id=member.id, body="自己的")
    other = Comment(
        project_id=p.id, api_id=a.id, user_id=member.id, body="owner 删")
    session.add_all([own, other])
    await session.commit()
    await session.refresh(own)
    await session.refresh(other)

    await delete_comment(comment_id=own.id, user=member, session=session)
    assert await session.get(Comment, own.id) is None

    await delete_comment(comment_id=other.id, user=owner, session=session)
    assert await session.get(Comment, other.id) is None


@pytest.mark.asyncio
async def test_concurrent_double_delete_same_comment_no_deadlock(
    session, tx_maker, monkeypatch,
):
    """C1（审计 Round 6 §7.2）：并发双删同一条评论不得 1213 死锁。

    两条请求都先取 Project S / User S，再取 Comment X。旧实现用 FOR SHARE
    当前读、随后 session.delete(c) 隐式升级为 X：双方都持 S 后互相等待升级，
    InnoDB 判 1213（未处理 → 500）。这里用 _is_member 门控让两条请求都越过
    Project/User 锁，再同时放行删除阶段；修复后一个成功、另一个 404。
    """
    owner = User(username="c-dd-owner", password_hash=hash_password("p"))
    member = User(username="c-dd-member", password_hash=hash_password("p"))
    session.add_all([owner, member])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(member)
    p = Project(code="c-dd", name="c-dd", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=member.id, role="member"))
    a = Api(project_id=p.id, method="GET", path="/dd")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    c = Comment(project_id=p.id, api_id=a.id, user_id=member.id, body="并发删除")
    session.add(c)
    await session.commit()
    await session.refresh(c)

    reached = 0
    both = asyncio.Event()
    gate = asyncio.Event()
    original = comments_module._is_member

    async def gated(session_, project, user_id, **kwargs):
        nonlocal reached
        result = await original(session_, project, user_id, **kwargs)
        reached += 1
        if reached == 2:
            both.set()
        await gate.wait()
        return result

    monkeypatch.setattr(comments_module, "_is_member", gated)

    async with tx_maker() as s1, tx_maker() as s2:
        u1 = await s1.get(User, member.id)
        u2 = await s2.get(User, member.id)
        t1 = asyncio.create_task(
            delete_comment(comment_id=c.id, user=u1, session=s1))
        t2 = asyncio.create_task(
            delete_comment(comment_id=c.id, user=u2, session=s2))
        try:
            await asyncio.wait_for(both.wait(), timeout=1.5)
        except asyncio.TimeoutError:
            # 修复后第二个请求停在 Comment 排他锁上，到不了成员判据。
            pass
        gate.set()
        results = await asyncio.gather(t1, t2, return_exceptions=True)

    errors = [item for item in results if isinstance(item, BaseException)]
    deadlocks = [
        item for item in errors
        if "1213" in str(item) or "Deadlock" in str(item)
    ]
    assert not deadlocks, f"并发双删触发死锁（旧 S→X 升级形态）：{deadlocks}"
    successes = [item for item in results if item is None]
    assert len(successes) == 1, f"应恰好一条删除成功：{results}"
    assert len(errors) == 1, f"另一条必须是明确的 404：{results}"
    assert isinstance(errors[0], AppError)
    assert errors[0].key == "errors.comment.notFound", errors[0]
    # 用 select 回库判定：session.get 会命中测试 session 的 identity map
    # （seed 时已加载该行），删没删都返回旧对象。
    remaining = (await session.execute(
        select(Comment).where(Comment.id == c.id))).scalar_one_or_none()
    assert remaining is None


@pytest.mark.asyncio
async def test_public_project_removed_member_cannot_see_can_delete(session):
    """C2（审计 Round 6 §7.2）：公开项目里被移出的成员不得看到 can_delete。

    公开项目对非成员放行读列表（require_member），但 DELETE 走成员判据 404。
    can_delete 必须与 DELETE 同口径，否则列表给按钮、点击却 404。
    """
    owner = User(username="c-pub-owner", password_hash=hash_password("p"))
    member = User(username="c-pub-member", password_hash=hash_password("p"))
    session.add_all([owner, member])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(member)
    p = Project(code="c-pub", name="c-pub", owner_id=owner.id, is_public=True)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=member.id, role="member"))
    a = Api(project_id=p.id, method="GET", path="/pub")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    c = Comment(project_id=p.id, api_id=a.id, user_id=member.id, body="公开项目评论")
    session.add(c)
    await session.commit()
    await session.refresh(c)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        # 正常成员：自己的评论 can_delete=True
        rows = (await client.get(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(member.username),
        )).json()
        mine = next(row for row in rows if row["id"] == c.id)
        assert mine["can_delete"] is True

        # 移出成员：公开项目仍可读列表，但 can_delete 必须 False
        await session.execute(delete(ProjectMember).where(
            ProjectMember.project_id == p.id,
            ProjectMember.user_id == member.id,
        ))
        await session.commit()

        rows = (await client.get(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(member.username),
        )).json()
        mine = next(row for row in rows if row["id"] == c.id)
        assert mine["can_delete"] is False, (
            "被移出的成员不得看到 can_delete=True（DELETE 会 404）")

        resp = await client.delete(
            f"/api/v1/comments/{c.id}", headers=_bearer(member.username))
        assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_concurrent_delete_comment_and_purge_user_no_deadlock(
    session, tx_maker, monkeypatch,
):
    """A2-1（审计 A）：删评论与删用户并发不得 1213 死锁。

    delete_comment 的锁序是 Project S → User S → ProjectMember S → Comment X；
    users._purge_user_references 先删 ProjectMember（X）再改 Comment（X）。
    旧实现把成员当前读放在 Comment X 之后：T1 持 Comment X 等 ProjectMember S，
    T2 持 ProjectMember X 等 Comment X → 环。这里用 _is_member 门控让 T1 停在
    成员读之前，T2 先完成 ProjectMember 删除，再放行 T1；断言无 1213。
    """
    admin = User(username="c-a2-admin", password_hash=hash_password("p"))
    member = User(username="c-a2-member", password_hash=hash_password("p"))
    session.add_all([admin, member])
    await session.commit()
    await session.refresh(admin)
    await session.refresh(member)
    p = Project(code="c-a2", name="c-a2", owner_id=admin.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=member.id, role="member"))
    a = Api(project_id=p.id, method="GET", path="/a2")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    c = Comment(project_id=p.id, api_id=a.id, user_id=member.id, body="待删用户评论")
    session.add(c)
    await session.commit()
    await session.refresh(c)

    entered = asyncio.Event()
    gate = asyncio.Event()
    original = comments_module._is_member

    async def gated(session_, project, user_id, **kwargs):
        entered.set()
        await gate.wait()
        return await original(session_, project, user_id, **kwargs)

    monkeypatch.setattr(comments_module, "_is_member", gated)

    from app.routers.users import _purge_user_references

    async with tx_maker() as s1, tx_maker() as s2:
        u1 = await s1.get(User, member.id)
        t1 = asyncio.create_task(
            delete_comment(comment_id=c.id, user=u1, session=s1))
        await asyncio.wait_for(entered.wait(), timeout=3)
        async def _purge_and_commit() -> None:
            # 真实删用户路由在同一事务里跑完 purge 再提交；不提交会让
            # 连接持续持有 ProjectMember X，T1 只能等到 1205。
            await _purge_user_references(
                s2, member.id, transfer_owner_to=admin.id)
            await s2.commit()

        t2 = asyncio.create_task(_purge_and_commit())
        # 给 purge 时间推进到 ProjectMember/Comment 行锁（旧顺序下会与 T1 成环）。
        await asyncio.sleep(0.2)
        gate.set()
        results = await asyncio.gather(t1, t2, return_exceptions=True)

    errors = [item for item in results if isinstance(item, BaseException)]
    deadlocks = [
        item for item in errors
        if "1213" in str(item) or "Deadlock" in str(item)
    ]
    assert not deadlocks, f"删评论与删用户并发触发死锁：{deadlocks}"
    assert results[1] is None, f"purge 用户失败：{results[1]}"
    # 成员行已被删且提交 → T1 的当前读判非成员 → 404（错误码口径不变）。
    assert isinstance(results[0], AppError), results[0]
    assert results[0].key == "errors.comment.notFound", results[0]
