"""Wave 5B 第二轮高危扫描（Angle E：E-1~E-7）回归测试。"""
from __future__ import annotations

import struct
import time
import uuid
import zlib

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.routers.users as users_router
from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.routers.port import _load_dir_path_map
from app.routers.users import UserBatchRequest, batch_operate_users
from app.security import create_access_token, hash_password
from app.services.asset_store import load_asset_payload, make_thumbnail, read_asset_bytes
from app.services.recycle import restore_project_from_snapshot
from app.services.storage import save_object


def _make_minimal_png(width: int, height: int) -> bytes:
    """构造仅含 IHDR+小图像块的合法小体积 PNG，用于像素炸弹测试。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00")
    return sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


async def _seed_user_project(session, prefix: str):
    u = User(username=f"{prefix}_{uuid.uuid4().hex[:8]}", password_hash=hash_password("Pass1234"))
    session.add(u)
    await session.flush()
    p = Project(code=f"{prefix}-{uuid.uuid4().hex[:6]}", name=prefix, owner_id=u.id)
    session.add(p)
    await session.commit()
    token = create_access_token(u.username)
    return u, p, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_e1_load_asset_payload_reads_storage_object_backed_asset(session):
    """E-1 (P1)：object_id 存储的新资产可通过 load_asset_payload 读取，无 object_id 旧缺失行为不变。"""
    u, p, _hdrs = await _seed_user_project(session, "e1")
    payload = b"hello-asset-bytes"
    obj = await save_object(
        session,
        data=payload,
        mime="text/plain",
        kind="asset",
        created_by=u.id,
    )
    asset = Asset(
        project_id=p.id,
        kind="upload",
        name="cfg",
        mime="text/plain",
        filename="cfg.txt",
        size_bytes=len(payload),
        content_b64=None,
        object_id=obj.id,
        created_by=u.id,
    )
    legacy_empty = Asset(
        project_id=p.id,
        kind="upload",
        name="empty_legacy",
        mime="text/plain",
        filename="empty.txt",
        size_bytes=0,
        content_b64=None,
        object_id=None,
        created_by=u.id,
    )
    session.add_all([asset, legacy_empty])
    await session.commit()

    raw, mime, fn = await load_asset_payload(session, p.id, asset.id)
    assert raw == payload and mime == "text/plain" and fn == "cfg.txt"

    from app.errors import AppError

    with pytest.raises(AppError) as exc:
        await load_asset_payload(session, p.id, legacy_empty.id)
    assert exc.value.key == "errors.asset.noBytes"


@pytest.mark.asyncio
async def test_e2_overwrite_import_tree_and_api_delete_purge_example_versions(session):
    """E-2 (P1)：port 覆盖导入、tree 批量删与 DELETE /apis/{id} 必须同步清 simmock_example_versions。"""
    u, p, hdrs = await _seed_user_project(session, "e2")

    async def _make_api_with_ver(path: str) -> int:
        api = Api(project_id=p.id, method="GET", path=path, match_type="exact")
        session.add(api)
        await session.flush()
        ex = ApiExample(api_id=api.id, name="d", response_body='{"ok":1}', status_code=200)
        session.add(ex)
        await session.flush()
        ver = ExampleVersion(
            example_id=ex.id,
            version_no=1,
            snapshot={"response_body": '{"ok":1}'},
            source="create",
            created_by=u.id,
        )
        session.add(ver)
        await session.commit()
        return ver.id, api.id

    v_over, _ = await _make_api_with_ver("/e2-overwrite")
    v_tree, api_tree = await _make_api_with_ver("/e2-tree")
    v_del, api_del = await _make_api_with_ver("/e2-del")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_over = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={
                "conflict_strategy": "overwrite",
                "data": {
                    "schema_version": 1,
                    "directories": [],
                    "apis": [
                        {
                            "method": "GET",
                            "path": "/e2-overwrite",
                            "examples": [{"name": "new", "status_code": 200, "is_default": True, "response_body": "{}"}],
                        }
                    ],
                },
            },
        )
        assert r_over.status_code == 200, r_over.text

        r_tree = await client.post(
            f"/api/v1/projects/{p.id}/batch-delete",
            headers=hdrs,
            json={"api_ids": [api_tree], "directory_ids": []},
        )
        assert r_tree.status_code == 204, r_tree.text

        r_del = await client.delete(f"/api/v1/apis/{api_del}", headers=hdrs)
        assert r_del.status_code == 204, r_del.text

    rem = (
        await session.execute(
            select(ExampleVersion.id).where(ExampleVersion.id.in_([v_over, v_tree, v_del]))
        )
    ).scalars().all()
    assert rem == []


@pytest.mark.asyncio
async def test_e3_reorder_and_audit_restore_block_cycles_and_export_survives_cycle(session):
    """E-3 (P1)：reorder/审计还原阻止成环与重名 500，port 导出遇历史成环不 RecursionError。"""
    u, p, hdrs = await _seed_user_project(session, "e3")
    d_a = Directory(project_id=p.id, parent_id=0, name="A")
    d_b = Directory(project_id=p.id, parent_id=0, name="B")
    session.add_all([d_a, d_b])
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1) 自环拒绝 400
        r_self = await client.post(
            f"/api/v1/projects/{p.id}/reorder",
            headers=hdrs,
            json={"items": [{"type": "dir", "id": d_a.id, "sort_order": 0, "parent_id": d_a.id}]},
        )
        assert r_self.status_code == 400

        # 2) 两节点互换成环 A->B & B->A 拒绝 400
        r_cyc = await client.post(
            f"/api/v1/projects/{p.id}/reorder",
            headers=hdrs,
            json={
                "items": [
                    {"type": "dir", "id": d_a.id, "sort_order": 0, "parent_id": d_b.id},
                    {"type": "dir", "id": d_b.id, "sort_order": 0, "parent_id": d_a.id},
                ]
            },
        )
        assert r_cyc.status_code == 400

        # 3) 同父重名移入冲突返回 409 而非 500
        d_sub = Directory(project_id=p.id, parent_id=d_a.id, name="B")
        session.add(d_sub)
        await session.commit()
        r_dup = await client.post(
            f"/api/v1/projects/{p.id}/reorder",
            headers=hdrs,
            json={"items": [{"type": "dir", "id": d_b.id, "sort_order": 0, "parent_id": d_a.id}]},
        )
        assert r_dup.status_code == 409

        # 4) 审计还原目录 update 若会成环必须拒绝 400：把 d_a 设为 d_b 的后代，但日志要将 d_b 还原为 d_a
        d_a.parent_id = d_b.id
        await session.flush()
        log = AuditLog(
            project_id=p.id,
            user_id=u.id,
            username=u.username,
            action="update",
            resource_type="directory",
            resource_id=d_b.id,
            resource_name="B",
            snapshot_before={"id": d_b.id, "name": "B", "parent_id": d_a.id},
            snapshot_after={"id": d_b.id, "name": "B", "parent_id": 0},
        )
        session.add(log)
        await session.commit()
        r_rest = await client.post(f"/api/v1/audit-logs/{log.id}/restore", headers=hdrs)
        assert r_rest.status_code == 400

    # 5) 历史成环目录调用 _load_dir_path_map 不抛 RecursionError
    await session.delete(d_sub)
    await session.flush()
    d_b.parent_id = d_a.id
    await session.commit()
    cache, dir_paths = await _load_dir_path_map(session, p.id)
    assert isinstance(cache, dict) and isinstance(dir_paths, list)


@pytest.mark.asyncio
async def test_e4_import_validates_priority_lengths_and_malformed_openapi(session):
    """E-4 (P1)：import 校验 priority/长度，OpenAPI 非字典 responses/content 与超长 summary 不 500。"""
    _u, p, hdrs = await _seed_user_project(session, "e4")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1) 非整数 priority -> 400
        r_pri = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={"data": {"schema_version": 1, "apis": [{"method": "GET", "path": "/a", "priority": "bad"}]}},
        )
        assert r_pri.status_code == 400

        # 1b) bool 与 int32 溢出 priority -> 400
        for bad_pri in (True, 3_000_000_000, -3_000_000_000):
            r_bad_pri = await client.post(
                f"/api/v1/projects/{p.id}/import",
                headers=hdrs,
                json={"data": {"schema_version": 1, "apis": [{"method": "GET", "path": "/a", "priority": bad_pri}]}},
            )
            assert r_bad_pri.status_code == 400

        # 2) 超长 method (>10) -> 400
        r_m = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={"data": {"schema_version": 1, "apis": [{"method": "M" * 15, "path": "/a"}]}},
        )
        assert r_m.status_code == 400

        # 3) 超长 api name (>100) / 非数组 examples / 非字符串 directory_path -> 400
        r_n = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={"data": {"schema_version": 1, "apis": [{"method": "GET", "path": "/a", "name": "N" * 101}]}},
        )
        assert r_n.status_code == 400
        r_ex_type = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={"data": {"schema_version": 1, "apis": [{"method": "GET", "path": "/a", "examples": 123}]}},
        )
        assert r_ex_type.status_code == 400
        r_dp_type = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={"data": {"schema_version": 1, "apis": [{"method": "GET", "path": "/a", "directory_path": 123}]}},
        )
        assert r_dp_type.status_code == 400

        # 4) 超长目录段 (>100) -> 400
        r_d = await client.post(
            f"/api/v1/projects/{p.id}/import",
            headers=hdrs,
            json={"data": {"schema_version": 1, "directories": ["/" + "D" * 101], "apis": []}},
        )
        assert r_d.status_code == 400

        # 5) 畸形 OpenAPI：responses 为 list，另一接口 content 为 list + 150 字符 summary -> 不 500
        r_oa = await client.post(
            f"/api/v1/projects/{p.id}/import-openapi",
            headers=hdrs,
            json={
                "spec": {
                    "openapi": "3.0.3",
                    "paths": {
                        "/bad-list": {"get": {"responses": ["invalid"], "summary": "S" * 150}},
                        "/bad-content": {"post": {"responses": {"200": {"content": ["not-dict"]}}, "description": 123}},
                    },
                }
            },
        )
        assert r_oa.status_code == 200, r_oa.text
        assert r_oa.json()["apis_created"] == 2


@pytest.mark.asyncio
async def test_e5_restore_long_project_code_and_example_single_default(session):
    """E-5 (P2)：恢复 50 字符冲突项目 code 不超长 500；审计还原默认模板保持单默认。"""
    u, _p0, hdrs = await _seed_user_project(session, "e5")
    long_code = "c" * 50
    existing = Project(code=long_code, name="taken", owner_id=u.id)
    session.add(existing)
    await session.commit()

    restored = await restore_project_from_snapshot(
        session,
        {"code": long_code, "name": "rest", "owner_id": u.id},
        fallback_owner_id=u.id,
    )
    assert len(restored.code) <= 50 and restored.code.endswith("-restored")

    # 审计还原 example update(is_default=True) 后不能留双默认
    api = Api(project_id=existing.id, method="GET", path="/e5-def", match_type="exact")
    session.add(api)
    await session.flush()
    ex1 = ApiExample(api_id=api.id, name="ex1", is_default=False, response_body='{"v":1}', status_code=200)
    ex2 = ApiExample(api_id=api.id, name="ex2", is_default=True, response_body='{"v":2}', status_code=200)
    session.add_all([ex1, ex2])
    await session.flush()
    log = AuditLog(
        project_id=existing.id,
        user_id=u.id,
        username=u.username,
        action="update",
        resource_type="example",
        resource_id=ex1.id,
        resource_name="ex1",
        snapshot_before={"id": ex1.id, "name": "ex1", "is_default": True, "response_body": '{"v":0}'},
        snapshot_after={"id": ex1.id, "name": "ex1", "is_default": False, "response_body": '{"v":1}'},
    )
    session.add(log)
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post(f"/api/v1/audit-logs/{log.id}/restore", headers=hdrs)
    assert r.status_code == 200, r.text
    await session.refresh(ex1)
    await session.refresh(ex2)
    assert ex1.is_default is True and ex2.is_default is False


@pytest.mark.asyncio
async def test_e6_delete_user_clears_transferee_member_row_and_batch_locks_sorted_union(session, monkeypatch):
    """E-6 (P2)：批删用户清除接管者在转入项目中的成员行，且全批项目锁一次性升序取在 User 锁前。"""
    suf = uuid.uuid4().hex[:6]
    admin = User(username=f"e6adm_{suf}", password_hash=hash_password("p"), is_admin=True)
    u1 = User(username=f"e6u1_{suf}", password_hash=hash_password("p"))
    u2 = User(username=f"e6u2_{suf}", password_hash=hash_password("p"))
    session.add_all([admin, u1, u2])
    await session.commit()

    p_low = Project(code=f"e6low-{suf}", name="low", owner_id=u2.id)
    session.add(p_low)
    await session.flush()
    p_high = Project(code=f"e6hi-{suf}", name="hi", owner_id=u1.id)
    session.add(p_high)
    await session.flush()
    # admin 已是 p_high 成员，u2 也是 p_high 成员
    session.add_all([
        ProjectMember(project_id=p_high.id, user_id=admin.id, role="member"),
        ProjectMember(project_id=p_high.id, user_id=u2.id, role="member"),
    ])
    await session.commit()

    lock_events: list[tuple[str, object]] = []
    real_lock_projects = users_router._lock_projects_for_user_delete
    real_lock_user = users_router._lock_user_for_delete

    async def _trace_lock_projects(sess, pids):
        lock_events.append(("projects", list(pids)))
        return await real_lock_projects(sess, pids)

    async def _trace_lock_user(sess, uid):
        lock_events.append(("user", uid))
        return await real_lock_user(sess, uid)

    monkeypatch.setattr(users_router, "_lock_projects_for_user_delete", _trace_lock_projects)
    monkeypatch.setattr(users_router, "_lock_user_for_delete", _trace_lock_user)

    res = await batch_operate_users(
        body=UserBatchRequest(action="delete", user_ids=[u1.id, u2.id]),
        session=session,
        current_user=admin,
    )
    assert res.success == 2 and res.failed == []

    # 第一事件必须是一次性升序锁定 [p_low.id, p_high.id]，之后才锁 user
    assert lock_events[0] == ("projects", sorted([p_low.id, p_high.id]))
    assert all(ev[0] == "user" for ev in lock_events[1:])

    # admin 接管 p_high 后，其在 simmock_project_members 的残留成员行必须已被删除
    await session.refresh(p_high)
    assert p_high.owner_id == admin.id
    rem_pm = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == p_high.id,
                ProjectMember.user_id == admin.id,
            )
        )
    ).scalar_one_or_none()
    assert rem_pm is None

    # 单删接口 DELETE /api/v1/users/{id} 同样清理接管者残留成员行
    u3 = User(username=f"e6u3_{suf}", password_hash=hash_password("p"))
    u4 = User(username=f"e6u4_{suf}", password_hash=hash_password("p"))
    u_gone = User(username=f"e6gone_{suf}", password_hash=hash_password("p"))
    session.add_all([u3, u4, u_gone])
    await session.flush()
    p3 = Project(code=f"e6p3-{suf}", name="p3", owner_id=u3.id)
    p_gone = Project(code=f"e6pgone-{suf}", name="pgone", owner_id=u_gone.id)
    session.add_all([p3, p_gone])
    await session.flush()
    session.add(ProjectMember(project_id=p3.id, user_id=admin.id, role="member"))
    await session.commit()

    adm_hdrs = {"Authorization": f"Bearer {create_access_token(admin.username)}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_single = await client.delete(f"/api/v1/users/{u3.id}", headers=adm_hdrs)
    assert r_single.status_code == 204, r_single.text
    await session.refresh(p3)
    assert p3.owner_id == admin.id
    assert (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == p3.id,
                ProjectMember.user_id == admin.id,
            )
        )
    ).scalar_one_or_none() is None

    # 批删中若某用户锁定期间已并发消失（locked is None），首轮即成功且记录为「用户不存在」，不触发 409 重试耗尽
    async def _gone_user_lock(sess, uid):
        if uid == u_gone.id:
            return None
        return await real_lock_user(sess, uid)

    monkeypatch.setattr(users_router, "_lock_user_for_delete", _gone_user_lock)
    res_gone = await batch_operate_users(
        body=UserBatchRequest(action="delete", user_ids=[u4.id, u_gone.id]),
        session=session,
        current_user=admin,
    )
    assert res_gone.success == 1
    assert len(res_gone.failed) == 1
    assert res_gone.failed[0].user_id == u_gone.id and res_gone.failed[0].message == "用户不存在"


@pytest.mark.asyncio
async def test_e7_thumbnail_pixel_bomb_skipped_and_conflict_upload_leaves_no_orphan_file(
    session, monkeypatch, tmp_path
):
    """E-7 (P2)：超像素位图不解压直接跳过缩略图；上传撞名 409 回滚不遗留物理文件。"""
    bomb_png = _make_minimal_png(9400, 9400)
    t0 = time.perf_counter()
    assert make_thumbnail(bomb_png, "image/png") is None
    assert (time.perf_counter() - t0) < 0.5

    u, p, hdrs = await _seed_user_project(session, "e7")
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "ai_image_local_dir", str(tmp_path))

    async def _local_backend(_kind, _sess):
        return "local"

    monkeypatch.setattr("app.routers.assets.effective_backend", _local_backend)
    monkeypatch.setattr("app.services.storage.effective_backend", _local_backend)

    # 先占一个资源名 dup
    session.add(
        Asset(
            project_id=p.id,
            kind="upload",
            name="dup",
            mime="image/png",
            filename="dup.png",
            size_bytes=10,
            created_by=u.id,
        )
    )
    await session.commit()

    valid_png = _make_minimal_png(16, 16)
    valid_png_2 = _make_minimal_png(20, 20)
    valid_png_3 = _make_minimal_png(24, 24)
    import hashlib
    sha1 = hashlib.sha256(valid_png).hexdigest()
    sha2 = hashlib.sha256(valid_png_2).hexdigest()
    sha3 = hashlib.sha256(valid_png_3).hexdigest()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1) 正常重名预检即拦截 409，零写盘
        r1 = await client.post(
            f"/api/v1/projects/{p.id}/assets",
            headers=hdrs,
            files={"files": ("dup.png", valid_png, "image/png")},
        )
        assert r1.status_code == 409
        assert list(tmp_path.rglob("*")) == []

        # 2) 先成功上传 ok_name.png (sha1)，再以重名 dup.png 上传同字节 -> 409 且不损坏 ok_name 物理文件
        r_ok = await client.post(
            f"/api/v1/projects/{p.id}/assets",
            headers=hdrs,
            files={"files": ("ok_name.png", valid_png, "image/png")},
        )
        assert r_ok.status_code in (200, 201), r_ok.text
        ok_id = r_ok.json()[0]["id"]

        r_dup_same_sha = await client.post(
            f"/api/v1/projects/{p.id}/assets",
            headers=hdrs,
            files={"files": ("dup.png", valid_png, "image/png")},
        )
        assert r_dup_same_sha.status_code == 409

        # 3) save_object 之后若发生非 IntegrityError（RuntimeError）或 IntegrityError，均清除本次新建文件，不影响 sha1
        import app.routers.assets as assets_router

        async def _boom_runtime(*a, **kw):
            raise RuntimeError("audit-boom")

        monkeypatch.setattr(assets_router, "write_audit", _boom_runtime)
        r_err = await client.post(
            f"/api/v1/projects/{p.id}/assets",
            headers=hdrs,
            files={"files": ("fresh_err.png", valid_png_2, "image/png")},
        )
        assert r_err.status_code == 500

        async def _race_integrity(*a, **kw):
            from sqlalchemy.exc import IntegrityError as _IE
            raise _IE("dup", {}, Exception("Duplicate entry"))

        monkeypatch.setattr(assets_router, "write_audit", _race_integrity)
        r2 = await client.post(
            f"/api/v1/projects/{p.id}/assets",
            headers=hdrs,
            files={"files": ("fresh.png", valid_png_3, "image/png")},
        )
        assert r2.status_code == 409

    ok_asset = await session.get(Asset, ok_id)
    assert ok_asset is not None
    assert await read_asset_bytes(session, ok_asset) == valid_png
    disk_files = [f.name for f in tmp_path.rglob("*") if f.is_file()]
    assert any(sha1 in fn for fn in disk_files)
    assert not any(sha2 in fn or sha3 in fn for fn in disk_files)
