"""数据源授权闸按「谁能调 / 谁能改」拆分（用户规则 2026-09-30）。

规则原话：**「试运行和调用所有人都可以调，只编辑和保存等功能需要授权。」**

这组用例把六个方向各钉一遍，全部用**没有个人授权**的普通成员 bob 驱动：

  ===========================  ========  ==================================
  动作                          期望      改前
  ===========================  ========  ==================================
  mock 调用（前置步骤打预设源）  200       403「需要个人授权」
  试运行已保存操作               200       403
  草稿试运行                     200       403
  测试数据源连接                 200       403
  操作计数                       200       403
  编辑/保存操作                  **403**   **200（放行 —— 本次堵的洞）**
  ===========================  ========  ==================================

外加两条不可回退的护栏：
  · 项目级（预设启用 + 项目授权启用）在**所有**路径上仍然生效 ——
    去掉个人级不等于连项目级一起放开。
  · 自建源两段都放行（改前行为，必须一致）。

判别力：把 create/update 上的 check_datasource_configure_access 去掉 → 最后
一条立刻变红；把调用侧的 check_datasource_project_access 换回带个人级的版本
→ 前五条立刻变红。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed_admin_project(session, code: str):
    """admin alice 建项目（admin 对个人级短路，建预设源操作要靠她）。"""
    u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _seed_plain_member(session, project, username: str):
    """**没有个人授权**的普通成员 —— 本组所有用例的驱动者。"""
    m = User(username=username, password_hash=hash_password("p"), is_admin=False)
    session.add(m)
    await session.commit()
    await session.refresh(m)
    session.add(ProjectMember(
        project_id=project.id, user_id=m.id, role="member"))
    await session.commit()
    return m


async def _mk_follow_read_op(c, session, H, project_id, preset_name,
                            sql="SELECT 1 AS one"):
    """预设 → 项目授权 → 跟随源 → 只读操作。返回 (op_id, preset_id, ds_id)。

    建这些的人必须是 admin/owner（个人级短路），这正是规则的分界：admin 配好
    的东西，普通成员**能调不能改**。
    """
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": preset_name, "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": ":memory:", "username": "-"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                     headers=H, json={"project_ids": [project_id]})
    assert r.status_code == 201, r.text
    # 系统行由预设授权物化（2026-11-16 凭据托管设计）；这里复用那一行，
    # 再插一条会撞 (project_id, preset_id) 唯一键。
    ds = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == project_id,
            DataSource.preset_id == pid))).scalar_one()
    ds_id = ds.id
    r = await c.post(
        f"/api/v1/projects/{project_id}/bank-operations", headers=H, json={
            "name": "读", "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": sql})
    assert r.status_code == 201, r.text
    return r.json()["id"], pid, ds_id


async def _set_project_grant_enabled(session, pid, project_id, enabled: bool):
    g = (await session.execute(
        select(DataSourcePresetGrant).where(
            DataSourcePresetGrant.preset_id == pid,
            DataSourcePresetGrant.project_id == project_id))).scalar_one()
    g.is_enabled = enabled
    await session.commit()


async def _seed_mock_with_prestep(session, project, op_id):
    """建一个公开 Api，前置步骤引用该操作；返回该 Api。"""
    api = Api(project_id=project.id, method="GET", path="/v",
              match_type="exact", pre_steps=[{"op_id": op_id, "required": True}])
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="默认", is_default=True,
                    response_format="json",
                    response_body='{"tk": "${vars.global.tk}"}')
    session.add(ex)
    await session.commit()
    return api


async def _set_capture(session, op_id, sql, var="tk", path="$.rows[0].tk"):
    """给操作补捕获规则，让前置步骤真产出一个变量。

    scope 显式给 global：本文件的模板读的是 ${vars.global.tk}，而规则缺 scope
    按新缺省落**接口级**（CaptureRule.scope 缺省 interface）→ 模板 undefined、
    500 pre_steps_failed（2026-10-14 修，非产品 bug）。
    """
    from app.models.bank_operation import BankOperation

    op = await session.get(BankOperation, op_id)
    op.sql_text = sql
    op.capture_rules = [{"var": var, "path": path, "scope": "global"}]
    await session.commit()


# ---------------------------------------------------------------------------
# 1) mock 调用：无个人授权的调用链不再撞 403
# ---------------------------------------------------------------------------


async def test_mock_call_preset_follow_row_allowed_without_user_grant(session):
    """方向①：mock 调用命中预设源前置步骤 → **200**（改前 403）。

    注意 mock 渲染链**根本不传 user**（routers/mock.py 两处调用都走
    `user: Any = None` 缺省），改前那句 `user is None → 403 需要个人授权`
    等于「预设源的前置步骤谁都跑不了」。改后只查项目级，公开匿名渲染照常放行。
    """
    _, p = await _seed_admin_project(session, "authzmock")
    async with _client() as c:
        H = _bearer("alice")
        op_id, _, _ = await _mk_follow_read_op(
            c, session, H, p.id, "am", sql="SELECT 1 AS one")
    await _seed_mock_with_prestep(session, p, op_id)
    await _set_capture(session, op_id, "SELECT 'v1' AS tk")
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    # 真跑到了库里（而不是 fallback / 空渲染）
    assert r.json()["tk"] == "v1", r.text


async def test_mock_call_preset_follow_row_403_when_project_grant_disabled(session):
    """护栏：mock 调用**项目级**那道仍在（个人级不参与，但项目级没被松掉）。"""
    _, p = await _seed_admin_project(session, "authzmock2")
    async with _client() as c:
        H = _bearer("alice")
        op_id, pid, _ = await _mk_follow_read_op(
            c, session, H, p.id, "am2", sql="SELECT 1 AS one")
    await _seed_mock_with_prestep(session, p, op_id)
    await _set_capture(session, op_id, "SELECT 'v1' AS tk")
    await _set_project_grant_enabled(session, pid, p.id, False)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500, r.text
    body = r.json()
    assert body["code"] == "forbidden", body
    assert body["error"] == "pre_steps_failed", body
    # 前置步骤失败的对外文案是包一层的通用句（真实原因进调用日志），所以这里
    # 只钉住 500 + forbidden；「项目级」这道由 test_bank.py 的 count/run 次序
    # 用例逐字断言文案。
    assert "个人授权" not in body["message"], body


# ---------------------------------------------------------------------------
# 2) 试运行已保存操作
# ---------------------------------------------------------------------------


async def test_run_operation_allowed_without_user_grant(session):
    """方向②：试运行已保存操作 → **200**（改前 403 需要个人授权）。"""
    _, p = await _seed_admin_project(session, "authzrun")
    async with _client() as c:
        H = _bearer("alice")
        op_id, _, _ = await _mk_follow_read_op(c, session, H, p.id, "ar")
        await _seed_plain_member(session, p, "bobrun")
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=_bearer("bobrun"))
    assert r.status_code == 200, r.text
    assert r.json()["result"]["rows"] == [{"one": 1}], r.text


# ---------------------------------------------------------------------------
# 3) 草稿试运行
# ---------------------------------------------------------------------------


async def test_preview_draft_allowed_without_user_grant(session):
    """方向③：草稿试运行（未保存的 SQL）→ **200**（改前 403）。"""
    _, p = await _seed_admin_project(session, "authzprev")
    async with _client() as c:
        H = _bearer("alice")
        _, _, ds_id = await _mk_follow_read_op(c, session, H, p.id, "ap")
        await _seed_plain_member(session, p, "bobprev")
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("bobprev"),
            json={"op_type": "db_query", "datasource_id": ds_id,
                  "sql_text": "SELECT 1 AS one"})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["rows"] == [{"one": 1}], r.text


# ---------------------------------------------------------------------------
# 4) 测试数据源连接
# ---------------------------------------------------------------------------


async def test_test_datasource_allowed_without_user_grant(session):
    """方向④：联通测试 → **200**（改前 403）。"""
    _, p = await _seed_admin_project(session, "authztest")
    async with _client() as c:
        H = _bearer("alice")
        _, _, ds_id = await _mk_follow_read_op(c, session, H, p.id, "at")
        await _seed_plain_member(session, p, "bobtest")
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}/test",
            headers=_bearer("bobtest"))
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# 5) 操作计数
# ---------------------------------------------------------------------------


async def test_bank_op_count_allowed_without_user_grant(session):
    """方向⑤：行数预览 → **200**（改前 403）。"""
    _, p = await _seed_admin_project(session, "authzcount")
    async with _client() as c:
        H = _bearer("alice")
        op_id, _, _ = await _mk_follow_read_op(c, session, H, p.id, "ac")
        await _seed_plain_member(session, p, "bobcount")
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("bobcount"), json={"op_id": op_id})
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 1, r.text


# ---------------------------------------------------------------------------
# 6) 编辑 / 保存 —— 本次真正堵上的洞
# ---------------------------------------------------------------------------


async def test_create_operation_on_preset_source_403_without_user_grant(session):
    """方向⑥：把操作**指向预设** → **403 需要个人授权**（改前是 201 放行）。

    这条是整件事的落点：调用侧按规则对所有人开放之后，「谁有权改这个项目的
    配置」只剩这一问。没它，一个无个人授权的普通成员就能建一条指向预设的操作，
    再借对所有人开放的 mock 调用把预设数据整库拖出去。
    """
    _, p = await _seed_admin_project(session, "authzcreate")
    async with _client() as c:
        H = _bearer("alice")
        _, _, ds_id = await _mk_follow_read_op(c, session, H, p.id, "ack")
        await _seed_plain_member(session, p, "bobcreate")
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("bobcreate"),
            json={"name": "偷渡", "op_type": "db_query",
                  "datasource_id": ds_id,
                  "sql_text": "SELECT 1 AS one"})
    assert r.status_code == 403, r.text
    assert "需要个人授权" in r.text, r.text
    # 逐字点名"个人"，别拿项目级那句混淆过去
    assert "未授权或已禁用" not in r.text, r.text


async def test_update_operation_on_preset_source_403_without_user_grant(session):
    """方向⑥（改）：把一条自有源操作**改到**预设源 → **403**（改前 200）。"""
    _, p = await _seed_admin_project(session, "authzupdate")
    async with _client() as c:
        H = _bearer("alice")
        own_op_id = await _mk_sqlite_ds_op(c, H, p.id)
        _, _, ds_id = await _mk_follow_read_op(c, session, H, p.id, "auk")
        await _seed_plain_member(session, p, "bobupdate")
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{own_op_id}",
            headers=_bearer("bobupdate"),
            json={"datasource_id": ds_id})
    assert r.status_code == 403, r.text
    assert "需要个人授权" in r.text, r.text


async def test_update_existing_preset_op_sql_403_without_user_grant(session):
    """方向⑥的**变体，也是最容易漏的一条**：改 SQL 也算改配置。

    如果编辑闸只在「本次 patch 改了 datasource_id」时才触发，那么无个人授权的
    成员可以对着一条**已经**指向预设的操作改 SQL —— 把
    `SELECT id FROM t` 换成 `SELECT password FROM users` —— 再经对所有人开放的
    mock 调用把预设数据拖出去，等于闸形同虚设。所以闸按**生效后**的数据源判。
    """
    _, p = await _seed_admin_project(session, "authzsql")
    async with _client() as c:
        H = _bearer("alice")
        op_id, _, _ = await _mk_follow_read_op(c, session, H, p.id, "aus")
        await _seed_plain_member(session, p, "bobsql")
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("bobsql"),
            json={"sql_text": "SELECT 'x' AS one"})
    assert r.status_code == 403, r.text
    assert "需要个人授权" in r.text, r.text


async def test_update_renaming_own_op_on_self_built_source_allowed(session):
    """反向：自建源（preset_id 为空）两段都放行，改名照常成功。

    钉住「不要顺手把闸做成全局的」——绝大多数项目根本没有预设源。
    """
    _, p = await _seed_admin_project(session, "authzplain")
    async with _client() as c:
        H = _bearer("alice")
        op_id = await _mk_sqlite_ds_op(c, H, p.id)
        await _seed_plain_member(session, p, "bobplain")
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("bobplain"), json={"name": "改个名"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "改个名", r.text


async def _mk_sqlite_ds_op(c, H, project_id, name="自有"):
    """自建源 + 只读操作（preset_id 为空）—— 两段授权闸都放行的形态。"""
    r = await c.post(
        f"/api/v1/projects/{project_id}/datasources", headers=H, json={
            "name": f"ds-{name}", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-", "password": ""})
    assert r.status_code == 201, r.text
    ds_id = r.json()["id"]
    r = await c.post(
        f"/api/v1/projects/{project_id}/bank-operations", headers=H, json={
            "name": name, "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": "SELECT 1 AS one"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---------------------------------------------------------------------------
# 护栏 A：项目级在所有路径上仍然生效（去掉个人级 ≠ 连项目级一起放开）
# ---------------------------------------------------------------------------


async def test_project_grant_disabled_still_403_all_five_call_paths(session):
    """把项目对预设的授权停用 → 前五个方向**全部仍然失败**。

    这是本次最容易犯的错：把闸"调松"时顺手把两道一起松了。这里显式证明两道
    是独立的——个人级放行不牵连项目级。
    """
    _, p = await _seed_admin_project(session, "authzproj")
    async with _client() as c:
        H = _bearer("alice")
        op_id, pid, ds_id = await _mk_follow_read_op(c, session, H, p.id, "apj")
        await _seed_plain_member(session, p, "bobj")
        await _set_project_grant_enabled(session, pid, p.id, False)
        HB = _bearer("bobj")
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=HB)
        r_prev = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=HB,
            json={"op_type": "db_query", "datasource_id": ds_id,
                  "sql_text": "SELECT 1 AS one"})
        r_test = await c.post(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}/test", headers=HB)
        r_cnt = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=HB, json={"op_id": op_id})
        r_edit = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=HB,
            json={"name": "偷渡", "op_type": "db_query",
                  "datasource_id": ds_id, "sql_text": "SELECT 1 AS one"})
    for r, what in ((r_run, "run"), (r_prev, "preview"), (r_test, "test"),
                    (r_cnt, "count"), (r_edit, "create")):
        assert r.status_code == 403, f"{what} 期望 403，实际 {r.status_code}: {r.text}"
        # 点名是**项目级**那道（"未授权或已禁用"），不是个人级
        assert "未授权或已禁用" in r.text, f"{what}: {r.text}"
        assert "个人授权" not in r.text, f"{what}: {r.text}"


async def test_gate_branch_matrix_unit(session):
    """`_load_gate_preset` 的三个分支逐个钉住（判定与文案都在这一层）。

    「预设不存在或已删除」这道在**路由层造不出来**：有外键的库里
    `DataSource.preset_id` 声明 `ondelete="SET NULL"`，删预设会把引用置空、
    写悬空 id 则被 1452 拒（实测已确认）；而 `simmock_schema.sql` 建的库
    **没有外键约束**，preset_id 会真的悬空 —— 真正会撞上这道的就是那种库。
    既然本次把判定搬进了 `_load_gate_preset`，就直接打这一层：不落库的游离对象
    不受 FK 约束，能精确复现悬空状态。路由层只是转发，不用重复验。
    """
    from app.errors import AppError
    from app.models.data_source import DataSource
    from app.services.step_runner import (
        _load_gate_preset,
        check_datasource_configure_access,
        check_datasource_project_access,
    )

    base = dict(project_id=1, name="ds", db_type="mysql", host="127.0.0.1",
                database_name="d", username="u")
    # ① 自建源 → 无需任何判断
    assert await _load_gate_preset(session, DataSource(**base)) is None
    # ② 系统行 + 悬空引用 → 403「不存在或已删除」
    dangling = DataSource(preset_id=424242, **base)
    with pytest.raises(AppError) as ei:
        await _load_gate_preset(session, dangling)
    assert "不存在或已删除" in str(ei.value), ei.value
    # 同一状态下两道闸都先撞这一句（个人级还没轮到）
    with pytest.raises(AppError) as ei2:
        await check_datasource_project_access(session, None, dangling)
    assert "不存在或已删除" in str(ei2.value), ei2.value
    with pytest.raises(AppError) as ei3:
        await check_datasource_configure_access(session, None, dangling, None)
    assert "不存在或已删除" in str(ei3.value), ei3.value


# ---------------------------------------------------------------------------
# 护栏 B：自建源 / 快照行两段都放行（改前行为）
# ---------------------------------------------------------------------------


async def test_self_built_source_all_six_allowed(session):
    """自建源（preset_id 为空）：六个方向**全部**放行。"""
    from app.models.bank_operation import BankOperation

    _, p = await _seed_admin_project(session, "authzself")
    async with _client() as c:
        H = _bearer("alice")
        op_id = await _mk_sqlite_ds_op(c, H, p.id)
        ds_id = (await session.get(BankOperation, op_id)).datasource_id
        await _seed_plain_member(session, p, "bobself")
        HB = _bearer("bobself")
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=HB)
        r_prev = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview", headers=HB,
            json={"op_type": "db_query", "datasource_id": ds_id,
                  "sql_text": "SELECT 1 AS one"})
        r_test = await c.post(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}/test", headers=HB)
        r_cnt = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=HB, json={"op_id": op_id})
        r_edit = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=HB,
            json={"name": "自有新增", "op_type": "db_query",
                  "datasource_id": ds_id, "sql_text": "SELECT 2 AS one"})
        r_edit2 = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=HB, json={"name": "自有改名"})
    for r, what in ((r_run, "run"), (r_prev, "preview"), (r_test, "test"),
                    (r_cnt, "count"), (r_edit, "create"), (r_edit2, "update")):
        assert r.status_code in (200, 201), f"{what}: {r.status_code} {r.text}"


# ---------------------------------------------------------------------------
# 护栏 C：短路规则与 fail-closed 未变
# ---------------------------------------------------------------------------


async def test_owner_and_admin_bypass_edit_gate(session):
    """短路规则照旧：admin 与**非 admin 的项目 owner** 改预设源操作不必逐人授权。

    预设的建与项目级授权是管理员专属，所以这里让 admin 先把预设配好、授权给
    owner 的项目，再由 owner 本人去建操作 —— 这才是 owner 短路真正会发生的场景。
    """
    _, p = await _seed_admin_project(session, "authzshort")
    own = User(username="owner2", password_hash=hash_password("p"),
               is_admin=False)
    session.add(own)
    await session.commit()
    await session.refresh(own)
    p2 = Project(code="authzshort2", name="authzshort2", owner_id=own.id)
    session.add(p2)
    await session.commit()
    await session.refresh(p2)
    async with _client() as c:
        H = _bearer("alice")
        # ---- admin 侧：预设 → 授权给 owner 的项目 → 跟随源 ----
        _, _, ds_admin = await _mk_follow_read_op(c, session, H, p.id, "ash")
        r_p = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "osh", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-"})
        assert r_p.status_code == 201, r_p.text
        pid2 = r_p.json()["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid2}/grants",
                         headers=H, json={"project_ids": [p2.id]})
        assert r.status_code == 201, r.text
        ds2row = (await session.execute(
            select(DataSource).where(
                DataSource.project_id == p2.id,
                DataSource.preset_id == pid2))).scalar_one()
        ds2 = ds2row.id
        r_admin = await c.post(f"/api/v1/projects/{p.id}/bank-operations",
                               headers=H, json={
                                   "name": "管理员建的", "op_type": "db_query",
                                   "datasource_id": ds_admin,
                                   "sql_text": "SELECT 1 AS one"})
        # ---- 非 admin 的 owner ----
        r_owner = await c.post(f"/api/v1/projects/{p2.id}/bank-operations",
                               headers=_bearer("owner2"), json={
                                   "name": "owner建的", "op_type": "db_query",
                                   "datasource_id": ds2,
                                   "sql_text": "SELECT 1 AS one"})
    assert r_admin.status_code == 201, r_admin.text
    assert r_owner.status_code == 201, r_owner.text


@pytest.mark.parametrize("field", ["datasource_id", "sql_text"])
async def test_write_guard_on_preset_source_still_400_not_403(session, field):
    """`_reject_write_on_preset_source` 一字未动：预设源写操作仍是 400。

    顺带证明顺序没被搞坏 —— 这条走的是 admin/owner（短路个人级），所以 400
    来自写守卫而不是授权闸。
    """
    _, p = await _seed_admin_project(session, "authzwg")
    async with _client() as c:
        H = _bearer("alice")
        op_id, _, ds_id = await _mk_follow_read_op(c, session, H, p.id, "awg")
        body = ({"is_write": True} if field == "datasource_id"
                else {"sql_text": "DELETE FROM t WHERE 1=1", "is_write": True})
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=H, json=body)
    assert r.status_code == 400, r.text
    assert "写入操作仅允许自建源" in r.text, r.text
    assert ds_id

async def test_system_row_disabled_403_count_and_test(session):
    """系统行 is_enabled=false 必须让调用侧闸返回 403（不只是前端置灰）。"""
    _, p = await _seed_admin_project(session, "rowdisabled")
    async with _client() as c:
        H = _bearer("alice")
        op_id, _, ds_id = await _mk_follow_read_op(
            c, session, H, p.id, "rowdisabled")
        r = await c.put(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}",
            headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        await _seed_plain_member(session, p, "bobrowdisabled")
        Hb = _bearer("bobrowdisabled")

        r = await c.post(f"/api/v1/projects/{p.id}/bank-op-count",
                         headers=Hb, json={"op_id": op_id})
        assert r.status_code == 403, r.text
        assert "errors.datasource.disabled" in r.text
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}/test", headers=Hb)
        assert r.status_code == 403, r.text


async def test_project_row_disabled_403_all_call_paths(session):
    """项目自建行停用后，调用/测试闸同样 403（设计：行停用判据不分来源）。"""
    _, p = await _seed_admin_project(session, "projdisabled")
    async with _client() as c:
        H = _bearer("alice")
        r = await c.post(f"/api/v1/projects/{p.id}/datasources", headers=H, json={
            "name": "自建", "db_type": "sqlite", "host": "localhost",
            "database_name": "/tmp/e2e-projdisabled.db", "username": "-",
            "password": ""})
        assert r.status_code == 201, r.text
        ds_id = r.json()["id"]
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r = await c.put(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}",
            headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        await _seed_plain_member(session, p, "bobprojdisabled")
        Hb = _bearer("bobprojdisabled")

        r = await c.post(f"/api/v1/projects/{p.id}/bank-op-count",
                         headers=Hb, json={"op_id": op_id})
        assert r.status_code == 403, r.text
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}/test", headers=Hb)
        assert r.status_code == 403, r.text
