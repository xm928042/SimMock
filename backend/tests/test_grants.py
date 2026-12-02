"""授权模型测试（拍平后）：系统配置授权 CRUD + 统一列表 + 解析顺序 + 用户授权。"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    admin = User(username="root", password_hash="x", is_admin=True)
    member = User(username="bob", password_hash="x", is_admin=False)
    session.add_all([admin, member])
    await session.commit()
    p1 = Project(code="g1", name="g1", owner_id=admin.id)
    p2 = Project(code="g2", name="g2", owner_id=admin.id)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    return admin, member, p1, p2


async def test_ds_grants_crud_and_permissions(session):
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/datasource-presets", headers=_bearer("root"), json={
            "name": "dsp", "db_type": "mysql", "host": "127.0.0.1",
            "database_name": "d", "username": "u"})
        assert r.status_code == 201, r.text
        dsid = r.json()["id"]
        # 非管理员写 403
        r = await c.post(f"/api/v1/datasource-presets/{dsid}/grants",
                         headers=_bearer("bob"), json={"project_ids": [p1.id]})
        assert r.status_code == 403, r.text
        # 授权 + 列表
        r = await c.post(f"/api/v1/datasource-presets/{dsid}/grants",
                         headers=_bearer("root"), json={"project_ids": [p1.id]})
        assert r.status_code == 201 and len(r.json()) == 1, r.text
        r = await c.get(f"/api/v1/datasource-presets/{dsid}/grants",
                        headers=_bearer("root"))
        assert r.status_code == 200 and len(r.json()) == 1, r.text
        # 取消
        r = await c.delete(f"/api/v1/datasource-presets/{dsid}/grants/{p1.id}",
                           headers=_bearer("root"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["revoked"] is True and body["removed_rows"] == 1, body
        assert body["cleared_operations"] == 0, body




# ---- 任务 4：数据源三级授权 + 活读 + 只读收紧 + 变量掩码（TDD 先写失败测试） ----


async def _mk_ds_preset(c, H, name="dsp4", db_type="sqlite",
                        database_name=":memory:"):
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": name, "db_type": db_type, "host": "127.0.0.1",
        "database_name": database_name, "username": "-"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _grant_ds_project(c, H, preset_id, project_id):
    r = await c.post(f"/api/v1/datasource-presets/{preset_id}/grants",
                     headers=H, json={"project_ids": [project_id]})
    assert r.status_code == 201, r.text


async def _mk_system_ds(session, project_id, preset_id, name="跟随",
                        database_name=":memory:"):
    """取授权物化出的系统行并按测试需要改写行内存照。

    授权端点现在会物化系统行（唯一索引 project_id+preset_id），夹具不能再
    直接插入第二条；这里复用既有行，只覆盖测试关心的展示字段。
    """
    ds = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == project_id,
            DataSource.preset_id == preset_id,
        )
    )).scalars().first()
    if ds is None:
        ds = DataSource(
            project_id=project_id, name=name, db_type="sqlite",
            host="127.0.0.1", port=None, database_name=database_name,
            username="-", password_enc=encrypt_secret(""), preset_id=preset_id,
        )
        session.add(ds)
    else:
        ds.name = name
        ds.db_type = "sqlite"
        ds.host = "127.0.0.1"
        ds.port = None
        ds.database_name = database_name
        ds.username = "-"
    await session.commit()
    await session.refresh(ds)
    return ds


async def _mk_follow_ds_and_op(c, session, H, p, preset_id, sql="SELECT 1 AS one",
                               name="follow4"):
    ds = await _mk_system_ds(session, p.id, preset_id, name=name)
    dsid = ds.id
    r = await c.post(f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
        "name": "op4", "op_type": "db_query",
        "datasource_id": dsid, "sql_text": sql})
    assert r.status_code == 201, r.text
    return dsid, r.json()["id"]


async def test_ds_preset_test_and_user_grant_gate(session):
    """预设联通测试（Admin）+ 个人授权门：未测试预设授权个人 400；测通后放行。"""
    from app.models.project import ProjectMember

    _, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_ds_preset(c, H)
        # 非管理员联通测试 403
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=_bearer("bob"), json={})
        assert r.status_code == 403, r.text
        # 未测试：个人授权 400
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 400, r.text
        # 联通测试通过（sqlite :memory: 真实执行 SELECT 1）
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=H, json={})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        # 非管理员读写个人授权 403
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=_bearer("bob"),
                         json={"project_id": p1.id, "user_ids": [member.id]})
        assert r.status_code == 403, r.text
        r = await c.get(f"/api/v1/datasource-presets/{pid}/user-grants",
                        headers=_bearer("bob"))
        assert r.status_code == 403, r.text
        # 不存在项目/用户 404
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": 999999,
                                          "user_ids": [member.id]})
        assert r.status_code == 404, r.text
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [999999]})
        assert r.status_code == 404, r.text
        # 授权（含重复去重）+ 列表 + 过滤
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id, member.id]})
        assert r.status_code == 201 and len(r.json()) == 1, r.text
        g = r.json()[0]
        assert (g["preset_id"], g["project_id"], g["user_id"]) == (
            pid, p1.id, member.id)
        assert g["username"] == "bob"
        r = await c.get(f"/api/v1/datasource-presets/{pid}/user-grants",
                        headers=H)
        assert r.status_code == 200 and len(r.json()) == 1, r.text
        r = await c.get(
            f"/api/v1/datasource-presets/{pid}/user-grants?project_id={p1.id}",
            headers=H)
        assert r.status_code == 200 and len(r.json()) == 1, r.text
        # 取消 + 重复取消 404 + 跨预设 grant_id 404
        gid = r.json()[0]["id"]
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 404, r.text
        other = await _mk_ds_preset(c, H, name="dsp4-other")
        r = await c.delete(
            f"/api/v1/datasource-presets/{other}/user-grants/{gid}", headers=H)
        assert r.status_code == 404, r.text


async def test_ds_member_call_allowed_edit_gated_until_user_granted(session):
    """无个人授权的成员：**能调不能改**（用户规则 2026-09-30）。

    - 调用侧（试运行 / 联通测试）：项目授权有效即放行，**不查个人授权**。
    - 编辑侧（新建指向预设源的操作）：无个人授权 → 403；授权后放行；
      撤销后编辑又 403，但**调用侧照常 200**（调用侧不参与个人级判定）。
    最后那条"撤销后调用仍通"是规则的必然结果，已写进用户手册 20.3。
    """
    from app.models.project import ProjectMember

    _, member, p1, _ = await _seed(session)
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        B = _bearer("bob")
        pid = await _mk_ds_preset(c, H)
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=H, json={})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        await _grant_ds_project(c, H, pid, p1.id)
        dsid, opid = await _mk_follow_ds_and_op(c, session, H, p1, pid)
        # ---- 调用侧：无个人授权也放行（改前这里是 403）----
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=B)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"one": 1}], r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/datasources/{dsid}/test",
                         headers=B)
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        # ---- 编辑侧：无个人授权 403（本次要堵的洞）----
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations",
                         headers=B,
                         json={"name": "偷渡", "op_type": "db_query",
                               "datasource_id": dsid,
                               "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 403, r.text
        assert "个人授权" in r.text, r.text
        # ---- 授权个人后编辑放行 ----
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        gid = r.json()[0]["id"]
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations",
                         headers=B,
                         json={"name": "授权后建的", "op_type": "db_query",
                               "datasource_id": dsid,
                               "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 201, r.text
        # ---- 撤销个人授权：编辑又 403，但调用侧**仍然 200** ----
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations",
                         headers=B,
                         json={"name": "撤销后建的", "op_type": "db_query",
                               "datasource_id": dsid,
                               "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 403, r.text
        r = await c.put(f"/api/v1/projects/{p1.id}/bank-operations/{opid}",
                        headers=B, json={"sql_text": "SELECT 2 AS one"})
        assert r.status_code == 403, r.text
        # 调用侧纹丝不动 —— 这是"撤销个人授权不会让调用断服"的实证
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=B)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"one": 1}], r.text


async def test_ds_follow_liveread_after_preset_change(session):
    """活读：预设改库后跟随源执行连新地址（行内存照仍是旧值）。"""
    import os
    import sqlite3
    import tempfile

    _, _, p1, _ = await _seed(session)
    # tmp_path 在 macOS 下前缀过长（database_name 限 100 字符），用 /tmp 短目录
    d = tempfile.mkdtemp(prefix="t4", dir="/tmp")
    a_db = os.path.join(d, "a.db")
    b_db = os.path.join(d, "b.db")
    for path, tag in ((a_db, "A"), (b_db, "B")):
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE t(v TEXT)")
        conn.execute("INSERT INTO t(v) VALUES (?)", (tag,))
        conn.commit()
        conn.close()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_ds_preset(c, H, database_name=a_db)
        r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                         headers=H, json={})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        await _grant_ds_project(c, H, pid, p1.id)
        # 系统行落库时 database_name 故意写旧值：活读应以预设现行为准
        dsrow = await _mk_system_ds(session, p1.id, pid, name="follow-live",
                                    database_name=a_db)
        dsid = dsrow.id
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations", headers=H, json={
            "name": "op-live", "op_type": "db_query",
            "datasource_id": dsid, "sql_text": "SELECT v FROM t"})
        assert r.status_code == 201, r.text
        opid = r.json()["id"]
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "A"}], r.text
        # 预设改库 → 跟随源执行连新地址
        r = await c.put(f"/api/v1/datasource-presets/{pid}", headers=H,
                        json={"database_name": b_db})
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "B"}], r.text
        # 列表展示预设现行值（系统行不展示行内存照）
        r = await c.get(f"/api/v1/projects/{p1.id}/datasources", headers=H)
        assert r.status_code == 200, r.text
        row = next(d for d in r.json() if d["id"] == dsid)
        assert row["source"] == "system"
        assert row["database_name"] == b_db, r.text


async def test_ds_system_row_readonly_and_undeletable(session):
    """系统行：非 is_enabled 字段 400；项目侧删除 400（撤权走管理员）。"""
    _, _, p1, _ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid = await _mk_ds_preset(c, H)
        await _grant_ds_project(c, H, pid, p1.id)
        dsid, _ = await _mk_follow_ds_and_op(c, session, H, p1, pid)
        r = await c.put(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                        headers=H, json={"host": "10.0.0.9"})
        assert r.status_code == 400, r.text
        r = await c.delete(f"/api/v1/projects/{p1.id}/datasources/{dsid}",
                           headers=H)
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.datasource.systemManaged"
        r = await c.get(f"/api/v1/projects/{p1.id}/datasources", headers=H)
        assert any(d["id"] == dsid for d in r.json()), r.text


async def test_ds_variables_masked(session):
    """变量掩码：masked=true 返回前3+***；缺省/False 返回原文；非成员 403。"""
    from app.models.project import ProjectMember
    from app.models.user import User


    admin, member, p1, _ = await _seed(session)
    outsider = User(username="zed", password_hash="x", is_admin=False)
    session.add(outsider)
    await session.commit()
    session.add(ProjectMember(project_id=p1.id, user_id=member.id, role="member"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        B = _bearer("bob")
        Z = _bearer("zed")
        for name, value in (("tk", "secretvalue123"), ("short", "ab")):
            r = await c.post(f"/api/v1/projects/{p1.id}/bank-variables",
                             headers=H, json={"name": name, "value": value})
            assert r.status_code == 201, r.text
        # 非成员 403（掩码与原文同口径）
        for qs in ("?masked=true", ""):
            r = await c.get(f"/api/v1/projects/{p1.id}/bank-variables{qs}",
                            headers=Z)
            assert r.status_code == 403, r.text
        # 成员：缺省返回原文
        r = await c.get(f"/api/v1/projects/{p1.id}/bank-variables", headers=B)
        assert r.status_code == 200, r.text
        assert next(v for v in r.json()["items"] if v["name"] == "tk")["value"] == \
            "secretvalue123"
        # 掩码：前3+***；短值全掩码
        r = await c.get(f"/api/v1/projects/{p1.id}/bank-variables?masked=true",
                        headers=B)
        assert r.status_code == 200, r.text
        got = {v["name"]: v["value"] for v in r.json()["items"]}
        assert got["tk"] == "sec***", r.text
        assert got["short"] == "***", r.text


# ---- 第 1 轮修复（审查四发现）：mock 统一门；选项 A 下撤销即删行 ----


def _mk_file_db_pair():
    """建一对 sqlite 文件库（A/B 不同标记），返回 (a_db, b_db)。"""
    import os
    import sqlite3
    import tempfile

    d = tempfile.mkdtemp(prefix="t4r1", dir="/tmp")
    pair = []
    for name, tag in (("a.db", "A"), ("b.db", "B")):
        path = os.path.join(d, name)
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE t(v TEXT)")
        conn.execute("INSERT INTO t(v) VALUES (?)", (tag,))
        conn.commit()
        conn.close()
        pair.append(path)
    return pair[0], pair[1]


async def _mk_file_preset_follow(c, session, H, p, a_db, name="r1"):
    """预设（指 a 库）→ 测通 → 项目授权 → 系统行 + 查询操作。返回 (pid, dsid, opid)。"""
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": f"dsp-{name}", "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": a_db, "username": "-"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = await c.post(f"/api/v1/datasource-presets/{pid}/test",
                     headers=H, json={})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                     headers=H, json={"project_ids": [p.id]})
    assert r.status_code == 201, r.text
    ds = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == p.id,
            DataSource.preset_id == pid,
        )
    )).scalars().first()
    if ds is None:
        ds = DataSource(
            project_id=p.id, name=f"follow-{name}", db_type="sqlite",
            host="127.0.0.1", port=None, database_name=a_db, username="-",
            password_enc=encrypt_secret(""), preset_id=pid,
        )
        session.add(ds)
        await session.commit()
        await session.refresh(ds)
    dsid = ds.id
    r = await c.post(f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
        "name": f"op-{name}", "op_type": "db_query",
        "datasource_id": dsid, "sql_text": "SELECT v FROM t"})
    assert r.status_code == 201, r.text
    return pid, dsid, r.json()["id"]


async def test_r1_mock_render_project_gate_closes_on_revoke(session):
    """公开 mock 渲染：**项目级门**失败时 500 不泄露；撤销授权后门重新关闭。

    2026-09-30：门拆成项目级/个人级后，匿名公开渲染**只查项目级**（调用所有人
    都可调），所以"匿名 → 500"那条 fail-closed 改成"项目授权被停用 → 500"。
    项目级这道在所有路径上仍然 fail-closed，泄露防护不变。
    """
    import os
    import sqlite3
    import tempfile

    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.preset_grant import DataSourcePresetGrant
    from sqlalchemy import select

    _, _, p1, _ = await _seed(session)
    d = tempfile.mkdtemp(prefix="t4mock", dir="/tmp")
    m_db = os.path.join(d, "m.db")
    conn = sqlite3.connect(m_db)
    conn.execute("CREATE TABLE t(v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES ('MOCKSECRET')")
    conn.commit()
    conn.close()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, _, opid = await _mk_file_preset_follow(c, session, H, p1, m_db, name="r1mock")
        # 操作加捕获，模板消费银行变量
        session.add(Api(project_id=p1.id, method="GET", path="/v",
                        match_type="exact", pre_steps=[{"op_id": opid}]))
        await session.commit()
        api = (await session.execute(
            select(Api).where(Api.project_id == p1.id))).scalar_one()
        # 给操作挂捕获规则
        from app.models.bank_operation import BankOperation

        op = await session.get(BankOperation, opid)
        op.capture_rules = [{"var": "tk", "path": "$.rows[0].v"}]
        await session.commit()
        session.add(ApiExample(api_id=api.id, name="默认", is_default=True,
                               response_format="json",
                               # 规则不带 scope ⇒ 缺省**接口级**捕获，模板读
                               # ${vars.interface.tk}（读 vars.global 只会拿到
                               # undefined：那条路要走显式 scope=global 落库）
                               response_body='{"tk": "${vars.interface.tk}"}'))
        await session.commit()
        # 项目授权有效：匿名公开渲染照常 200 出数（调用对所有人开放）
        r = await c.get(f"/mock/{p1.code}/v")
        assert r.status_code == 200, r.text
        assert r.json() == {"tk": "MOCKSECRET"}, r.text
        # 停用**项目级**授权 → 500 且不泄露库内值（项目级仍 fail-closed）
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p1.id))).scalar_one()
        g.is_enabled = False
        await session.commit()
        r = await c.get(f"/mock/{p1.code}/v")
        assert r.status_code == 500, r.text
        assert r.json()["error"] == "pre_steps_failed", r.text
        assert "MOCKSECRET" not in r.text
        # 恢复项目授权 + 撤销：项目级门重新关闭 → 500 且不泄露
        g.is_enabled = True
        await session.commit()
        r = await c.delete(f"/api/v1/datasource-presets/{pid}/grants/{p1.id}",
                           headers=H)
        assert r.status_code == 200, r.text
        r = await c.get(f"/mock/{p1.code}/v")
        assert r.status_code == 500, r.text
        assert r.json()["error"] == "pre_steps_failed", r.text
        assert "MOCKSECRET" not in r.text


async def test_r1_personal_revoke_touches_no_rows(session):
    """个人 revoke 只删授权行，不碰 DataSource 行；系统行照常可用。"""
    from sqlalchemy import select

    from app.models.data_source import DataSource
    from app.models.datasource_user_grant import DataSourceUserGrant

    _, member, p1, _ = await _seed(session)
    a_db, _ = _mk_file_db_pair()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, dsid, opid = await _mk_file_preset_follow(c, session, H, p1, a_db, name="r1p")
        r = await c.post(f"/api/v1/datasource-presets/{pid}/user-grants",
                         headers=H, json={"project_id": p1.id,
                                          "user_ids": [member.id]})
        assert r.status_code == 201, r.text
        gid = r.json()[0]["id"]
        r = await c.delete(
            f"/api/v1/datasource-presets/{pid}/user-grants/{gid}", headers=H)
        assert r.status_code == 200 and r.json()["revoked"] is True, r.text
        # 授权行清零，数据源行原样（仍是系统行）
        assert (await session.execute(
            select(DataSourceUserGrant))).scalars().all() == []
        ds = (await session.execute(
            select(DataSource).where(DataSource.id == dsid))).scalar_one()
        assert ds.preset_id == pid
        r = await c.post(f"/api/v1/projects/{p1.id}/bank-operations/{opid}/run",
                         headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["rows"] == [{"v": "A"}], r.text


async def test_r1_mock_denied_optional_step_uses_fallback(session):
    """项目级门失败的可选步记 skipped，用 fallback 继续渲染 200。

    2026-09-30：门拆段后要制造"门失败"只能停用**项目级**授权 —— 个人级已不
    参与 mock 渲染链（匿名渲染本来就没有 user），拿它当失败条件测不到这条分支。
    """
    import os
    import sqlite3
    import tempfile

    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.preset_grant import DataSourcePresetGrant
    from sqlalchemy import select

    _, _, p1, _ = await _seed(session)
    d = tempfile.mkdtemp(prefix="t4fb", dir="/tmp")
    m_db = os.path.join(d, "m.db")
    conn = sqlite3.connect(m_db)
    conn.execute("CREATE TABLE t(v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES ('SHOULD_NOT_LEAK')")
    conn.commit()
    conn.close()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        H = _bearer("root")
        pid, _, opid = await _mk_file_preset_follow(c, session, H, p1, m_db, name="r1fb")
        from app.models.bank_operation import BankOperation

        op = await session.get(BankOperation, opid)
        op.capture_rules = [{"var": "tk", "path": "$.rows[0].v"}]
        await session.commit()
        # 停用项目级授权 → 门失败（个人级与本路径无关）
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p1.id))).scalar_one()
        g.is_enabled = False
        await session.commit()
        session.add(Api(project_id=p1.id, method="GET", path="/w",
                        match_type="exact",
                        pre_steps=[{"op_id": opid, "required": False,
                                    "fallback": {"tk": "FB"}}]))
        await session.commit()
        api = (await session.execute(
            select(Api).where(Api.project_id == p1.id,
                              Api.path == "/w"))).scalar_one()
        session.add(ApiExample(api_id=api.id, name="默认", is_default=True,
                               response_format="json",
                               # 同上：缺省接口级。这条**只能**读 interface ——
                               # fallback 结构性不落库（§3.1），resume 成 global
                               # 也只是把值写进项目级行，本次请求读不到它。
                               response_body='{"tk": "${vars.interface.tk}"}'))
        await session.commit()
        r = await c.get(f"/mock/{p1.code}/w")
        assert r.status_code == 200, r.text
        assert r.json() == {"tk": "FB"}, r.text
        assert "SHOULD_NOT_LEAK" not in r.text
