"""兜底三层优先级 + 接口级/项目级隔离（spec §5.1/§3.1 的运行时守卫）。

mock 渲染管线里 ``vars.interface`` 的取值优先级（spec §5.1 步骤 3）：
  ① 本次捕获（前/后置步骤产出的值，内存合入 interface 桶）
  ② 上次持久值（bank_variables 里 scope=interface、api_id=本接口 的行）
  ③ Undefined（「变量未定义」，500 + code=undefined_variable）

「捕到但为空」（capture_values 零命中给 None）**不击穿**② —— 渲染出持久值，
而不是字符串 "None"；同理 NULL 也不落库。

另三条隔离（P0）：
  - 接口级行绝不出现在 ``vars.global``（初始装载与写完 global 后的重载两条路径）；
  - 别的接口的 interface 行对本接口不可见；
  - fallback 只进内存桶，永不落库。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import SOURCE_AUTO, BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _seed_api(session, project, path="/v", pre_steps=None):
    api = Api(project_id=project.id, method="GET", path=path,
              match_type="exact", pre_steps=pre_steps)
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _seed_example(session, api, body: str):
    ex = ApiExample(api_id=api.id, name="默认", is_default=True,
                    response_format="json", response_body=body)
    session.add(ex)
    await session.commit()
    return ex


async def _seed_iface_var(session, project, api, name: str, value):
    """接口级持久行：必须显式给 scope=interface + api_id（缺省是 global）。"""
    row = BankVariable(project_id=project.id, api_id=api.id, scope="interface",
                       name=name, value=value)
    session.add(row)
    await session.commit()
    return row


async def _seed_sqlite_op(session, project, sql: str, rules: list, name="捕获员"):
    """免外部服务的 sqlite 内存操作（SELECT 常量 / 故意写错的 SQL）。"""
    ds = DataSource(project_id=project.id, name=f"ds-{name}", db_type="sqlite",
                    host="localhost", port=None, database_name=":memory:",
                    username="", password_enc=encrypt_secret("pwd"))
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(project_id=project.id, name=name, op_type="db_query",
                       datasource_id=ds.id, sql_text=sql, capture_rules=rules)
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


async def _last_log(session) -> RequestLog:
    rows = (await session.execute(
        select(RequestLog).order_by(RequestLog.id.desc()))).scalars().all()
    assert rows, "应有一条调用日志"
    return rows[0]


async def _mock(session, project, path="/v"):
    async with _client() as c:
        return await c.get(f"/mock/{project.code}{path}")


def _bearer(username: str) -> dict:
    """与 test_bank_variable_names.py 同款：本文件不挂全局 auth fixture。"""
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _names(session, project, user, **params):
    """GET bank-variables/names（认证走仓库既有 create_access_token 口径）。"""
    async with _client() as c:
        return await c.get(
            f"/api/v1/projects/{project.id}/bank-variables/names",
            params=params,
            headers=_bearer(user.username),
        )


# ---------------------------------------------------------------------------
# 三层优先级：① 本次捕获 > ② 上次持久值 > ③ Undefined
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persisted_interface_value_is_fallback(session):
    """②上次持久值兜底：本次一个都没捕到 → 渲染出持久值（不是 undefined、"None"）。"""
    _, p = await _seed(session, "fallbackpersist")
    api = await _seed_api(session, p)
    await _seed_iface_var(session, p, api, "tok", "persisted")
    await _seed_example(session, api, '{"t": "${vars.interface.tok}"}')

    r = await _mock(session, p)
    assert r.status_code == 200, r.text
    assert r.json() == {"t": "persisted"}


@pytest.mark.asyncio
async def test_this_capture_overrides_persisted_value(session):
    """①本次捕获覆盖②：同一次请求里捕到 tok=now → 渲染 now（内存合并必须后写）。"""
    _, p = await _seed(session, "fallbackorder")
    op = await _seed_sqlite_op(
        session, p, "SELECT 'now' AS tok",
        rules=[{"var": "tok", "path": "$.rows[0].tok"}])   # 缺 scope ⇒ interface
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_iface_var(session, p, api, "tok", "persisted")
    await _seed_example(session, api, '{"t": "${vars.interface.tok}"}')

    r = await _mock(session, p)
    assert r.status_code == 200, r.text
    assert r.json() == {"t": "now"}


@pytest.mark.asyncio
async def test_none_capture_does_not_break_fallback(session):
    """捕到但为空（None）不击穿②：零命中不是值，不得把持久值冲掉、更不得渲染 "None"。"""
    _, p = await _seed(session, "fallbacknone")
    op = await _seed_sqlite_op(
        session, p, "SELECT 'now' AS tok",
        # 路径取不到 → capture_values 给 None（§3.1 的「捕到但为空」）
        rules=[{"var": "tok", "path": "$.rows[9].tok"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_iface_var(session, p, api, "tok", "persisted")
    await _seed_example(session, api, '{"t": "${vars.interface.tok}"}')

    r = await _mock(session, p)
    assert r.status_code == 200, r.text
    assert r.json() == {"t": "persisted"}
    assert "None" not in r.text
    # NULL 也不得落库（接口级行仍是那次持久值）
    rows = (await session.execute(select(BankVariable).where(
        BankVariable.project_id == p.id,
        BankVariable.name == "tok"))).scalars().all()
    assert [x.value for x in rows] == ["persisted"]


@pytest.mark.asyncio
async def test_persisted_values_structure_restored_in_both_namespaces(session):
    """两层持久值都过 coercion：库里存的是序列化文本，结构要还原（§4.1）。

    不还原的后果不是报错而是**静默取空**：``${vars.interface.obj.a}`` 对着一段
    JSON 字符串取字段。标量**不**猜类型（"1" 保持字符串），这条也在下面钉住。
    """
    _, p = await _seed(session, "fallbackcoerce")
    api = await _seed_api(session, p)
    await _seed_iface_var(session, p, api, "obj", json.dumps({"a": 1}))
    session.add(BankVariable(project_id=p.id, name="obj",
                             value=json.dumps({"b": 2})))   # global（api_id NULL）
    # 标量：库里是文本 "42"，还原时**不得**猜成数字（§4.1）
    session.add(BankVariable(project_id=p.id, name="num", value="42"))
    await session.commit()
    await _seed_example(
        session, api,
        '{"i": "${vars.interface.obj.a}", "g": "${vars.global.obj.b}", '
        '"s": "${vars.global.num}"}')

    r = await _mock(session, p)
    assert r.status_code == 200, r.text
    assert r.json() == {"i": 1, "g": 2, "s": "42"}


# ---------------------------------------------------------------------------
# P0：接口级行绝不进 vars.global
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_interface_var_not_in_global_namespace(session):
    """初始装载路径：接口级行只能被 vars.interface 读到，vars.global 必须取不到。

    漏过滤（少一个 ``api_id IS NULL``）就是把接口级变量泄进项目级命名空间 ——
    §1.1 那种「名单与真实运行不一致」bug 的又一种形式。
    """
    _, p = await _seed(session, "leakinitial")
    api = await _seed_api(session, p)
    await _seed_iface_var(session, p, api, "tok", "i_v")
    ex = await _seed_example(session, api, '{"g": "${vars.global.tok}"}')

    r = await _mock(session, p)
    assert r.status_code == 500, r.text
    assert r.json().get("code") == "undefined_variable", r.text

    # 阳性对照：同一个值在 vars.interface 下**必须**读得到（否则上面那条
    # 500 可能只是因为值压根不存在，红方向相反但同样不合格）
    ex.response_body = '{"i": "${vars.interface.tok}"}'
    await session.commit()
    r2 = await _mock(session, p)
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"i": "i_v"}


@pytest.mark.asyncio
async def test_interface_var_not_in_global_after_global_write_reload(session):
    """重载路径：前置写完 global 会重载项目级变量，那次重载同样不得带进接口级行。

    先证明重载**真的跑了**（同请求里 ${vars.global.gv} 可见），再证明它没顺手
    把接口级行一起捞出来。
    """
    _, p = await _seed(session, "leakreload")
    op = await _seed_sqlite_op(
        session, p, "SELECT 'g_v' AS gv",
        rules=[{"var": "gv", "path": "$.rows[0].gv", "scope": "global"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_iface_var(session, p, api, "tok", "i_v")
    ex = await _seed_example(session, api, '{"g": "${vars.global.gv}"}')

    r = await _mock(session, p)
    assert r.status_code == 200, r.text
    assert r.json() == {"g": "g_v"}, "重载没跑就不会有这条（前置写回同请求可见）"

    ex.response_body = '{"g": "${vars.global.gv}", "t": "${vars.global.tok}"}'
    await session.commit()
    r2 = await _mock(session, p)
    assert r2.status_code == 500, r2.text
    assert r2.json().get("code") == "undefined_variable", r2.text


@pytest.mark.asyncio
async def test_other_api_interface_var_not_visible(session):
    """跨接口隔离：别的接口的 interface 行，本接口的 vars.interface 读不到。"""
    _, p = await _seed(session, "leakcros")
    other = await _seed_api(session, p, path="/other")
    await _seed_iface_var(session, p, other, "tok", "other_v")
    api = await _seed_api(session, p)
    await _seed_example(session, api, '{"t": "${vars.interface.tok}"}')

    r = await _mock(session, p)
    assert r.status_code == 500, r.text
    assert r.json().get("code") == "undefined_variable", r.text


# ---------------------------------------------------------------------------
# 端到端核心往返：**管线自己写的**接口级行 → 下一次请求兜底
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pipeline_written_interface_value_falls_back_next_request(session):
    """捕获 → 落库（scope=interface + api_id）→ 关掉捕获后由持久值兜底。

    这条钉的是**本计划的核心价值**，也是唯一不靠夹具手工造行的用例：其它用例的
    持久行都是 `_seed_iface_var` 造的，于是「落库那一段被整段去掉」也能全绿
    （复审实测：去掉 `for _name, _value in iface_part.items():` 整段后，15 个走
    `/mock/` 的文件 636 passed、零红）。所以它必须走**真实两次请求**。
    """
    _, p = await _seed(session, "e2eroundtrip")
    op = await _seed_sqlite_op(
        session, p, "SELECT 'v1' AS tk",
        rules=[{"var": "tk", "path": "$.rows[0].tk"}])   # 缺 scope ⇒ interface
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_example(session, api, '{"t": "${vars.interface.tk}"}')

    r1 = await _mock(session, p)
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"t": "v1"}

    # ① 管线确实把这一行写进去了，且 scope/api_id 都对
    rows = (await session.execute(select(BankVariable).where(
        BankVariable.project_id == p.id))).scalars().all()
    assert [(x.name, x.value, x.scope, x.api_id) for x in rows] == [
        ("tk", "v1", "interface", api.id)], rows

    # ② 关掉前置步骤（本次不捕任何值）→ 渲染出的必须是**管线写的那一行**
    api.pre_steps = None
    await session.commit()
    r2 = await _mock(session, p)
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"t": "v1"}, "管线自己写出的持久值必须能兜住下一次请求"

    # ③ 再捕到新值：本次覆盖上次，且落库跟着更新（真实往返，不是内存里的假值）
    op.sql_text = "SELECT 'v2' AS tk"
    api.pre_steps = [{"op_id": op.id}]
    await session.commit()
    r3 = await _mock(session, p)
    assert r3.status_code == 200, r3.text
    assert r3.json() == {"t": "v2"}
    await session.refresh(rows[0])
    assert (rows[0].value, rows[0].scope, rows[0].api_id) == (
        "v2", "interface", api.id), "本次捕获要覆盖上次持久值（同槽位更新）"


@pytest.mark.asyncio
async def test_pipeline_written_interface_value_isolated_per_api(session):
    """同项目两个接口各自捕获同名变量：各写各的行，互不覆盖（api_id 分槽）。"""
    _, p = await _seed(session, "e2etwopis")
    op_a = await _seed_sqlite_op(
        session, p, "SELECT 'a_v' AS tk",
        rules=[{"var": "tk", "path": "$.rows[0].tk"}], name="捕A")
    op_b = await _seed_sqlite_op(
        session, p, "SELECT 'b_v' AS tk",
        rules=[{"var": "tk", "path": "$.rows[0].tk"}], name="捕B")
    api_a = await _seed_api(session, p, path="/a", pre_steps=[{"op_id": op_a.id}])
    api_b = await _seed_api(session, p, path="/b", pre_steps=[{"op_id": op_b.id}])
    await _seed_example(session, api_a, '{"t": "${vars.interface.tk}"}')
    await _seed_example(session, api_b, '{"t": "${vars.interface.tk}"}')

    for path, want in (("/a", "a_v"), ("/b", "b_v")):
        r = await _mock(session, p, path=path)
        assert r.status_code == 200, r.text
        assert r.json() == {"t": want}

    rows = {x.api_id: x.value for x in (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id))).scalars().all()}
    assert rows == {api_a.id: "a_v", api_b.id: "b_v"}, rows

    # 关掉两边捕获 → 各自兜住自己的那一行（同名不同槽，不串值）
    api_a.pre_steps = None
    api_b.pre_steps = None
    await session.commit()
    for path, want in (("/a", "a_v"), ("/b", "b_v")):
        r = await _mock(session, p, path=path)
        assert r.json() == {"t": want}, f"{path} 兜错了槽位"


# ---------------------------------------------------------------------------
# fallback：只进内存，结构性不落库
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fallback_never_persisted(session):
    """步骤失败降级：fallback 渲染得到，但变量表里**没有** 这一行（任何 scope）。"""
    _, p = await _seed(session, "fallbacknop")
    op = await _seed_sqlite_op(
        session, p, "SELECT 1 AS tk FROM no_such_table",
        rules=[{"var": "tk", "path": "$.rows[0].tk"}])
    api = await _seed_api(session, p, pre_steps=[
        {"op_id": op.id, "required": False, "fallback": {"tk": "fb"}}])
    await _seed_example(session, api, '{"t": "${vars.interface.tk}"}')

    r = await _mock(session, p)
    assert r.status_code == 200, r.text
    assert r.json() == {"t": "fb"}

    # 证明走的确实是 skipped + fallback 那条路（而不是恰好捕到了 fb）
    log = await _last_log(session)
    pre = (log.steps_detail or {}).get("pre") or []
    assert pre and pre[0]["status"] == "skipped", pre

    rows = (await session.execute(select(BankVariable).where(
        BankVariable.project_id == p.id,
        BankVariable.name == "tk"))).scalars().all()
    assert rows == [], "fallback 只进内存桶，绝不落库"


# ---------------------------------------------------------------------------
# 接口级名册（names?api_id=...）：持久接口变量 + **有效** pre_steps 的捕获名
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_names_endpoint_returns_interface_items(session):
    """接口名册 = 持久接口变量名 + 捕获规则名（scope!=global），不混项目级。"""
    u, p = await _seed(session, "namesiface")
    op = await _seed_sqlite_op(
        session, p, "SELECT 1 AS x",
        rules=[
            {"var": "cap_x", "path": "$.rows[0].x"},   # 缺 scope ⇒ interface
            {"var": "cap_g", "path": "$.rows[0].x", "scope": "global"},
            {"var": "itok", "path": "$.rows[0].x"},    # 与持久行同名：持久行优先
        ])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    row = await _seed_iface_var(session, p, api, "itok", "persisted")
    row.description = "持久接口变量"
    session.add(BankVariable(project_id=p.id, name="gvar", value="g"))
    await session.commit()

    r = await _names(session, p, u, api_id=api.id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "interface_items" in body, body
    items = {i["name"]: i for i in body["interface_items"]}
    # 持久行用真实元数据；捕获名用自动写入哨兵、无说明
    assert set(items) == {"itok", "cap_x"}, items
    assert items["itok"]["description"] == "持久接口变量"
    assert items["itok"]["source"] == "手动"
    assert items["cap_x"]["description"] is None
    assert items["cap_x"]["source"] == SOURCE_AUTO
    # scope=global 的捕获规则不属于接口命名空间，不得混进来
    assert "cap_g" not in items
    # 接口名册不混入项目级 items；项目级名册也不得出现接口名
    assert [i["name"] for i in body["items"]] == ["gvar"]
    assert all(i["name"] not in [g["name"] for g in body["items"]]
               for i in body["interface_items"])
    # 合并后按名排序
    assert [i["name"] for i in body["interface_items"]] == ["cap_x", "itok"]

    # 不带 api_id：接口名册为空（既有调用方语义不变，`items` 仍是项目级全集）
    body_global = (await _names(session, p, u)).json()
    assert body_global["interface_items"] == []
    assert [i["name"] for i in body_global["items"]] == ["gvar"]


@pytest.mark.asyncio
async def test_interface_names_follow_runtime_pre_steps_priority(session):
    """名册与运行时同口径：api.pre_steps 非空时忽略 example.pre_steps。

    ``mock.py`` 的运行期优先级是 ``api.pre_steps or example.pre_steps``。
    名册若把 example 级也合并进来，就会教用户写出一个运行时取不到的变量名
    （§1.1「名单与真实运行不一致」）。
    """
    u, p = await _seed(session, "namesprio")
    op_api = await _seed_sqlite_op(
        session, p, "SELECT 1 AS a",
        rules=[{"var": "api_cap", "path": "$.rows[0].a"}], name="api 捕获")
    op_ex = await _seed_sqlite_op(
        session, p, "SELECT 1 AS e",
        rules=[{"var": "ex_cap", "path": "$.rows[0].e"}], name="example 捕获")
    api = await _seed_api(session, p, pre_steps=[{"op_id": op_api.id}])
    ex = await _seed_example(session, api, '{"ok": true}')
    ex.pre_steps = [{"op_id": op_ex.id}]
    await session.commit()

    # Api 级非空 → 运行时只看 Api 级，名册也只能有 Api 级
    body = (await _names(session, p, u, api_id=api.id)).json()
    assert [i["name"] for i in body["interface_items"]] == ["api_cap"], body

    # Api 级为空 → 回落到每个 example 的有效配置（example 级）
    api.pre_steps = None
    await session.commit()
    body = (await _names(session, p, u, api_id=api.id)).json()
    assert [i["name"] for i in body["interface_items"]] == ["ex_cap"], body


@pytest.mark.asyncio
async def test_names_endpoint_rejects_api_from_other_project(session):
    """api_id 归属校验：跨项目接口按不存在处理（404，不泄露存在性）。"""
    u1, p1 = await _seed(session, "namesown")
    _, p2 = await _seed(session, "namesforeign")
    foreign_api = await _seed_api(session, p2, path="/foreign")

    r = await _names(session, p1, u1, api_id=foreign_api.id)
    assert r.status_code == 404, r.text
    assert r.json().get("message_key") == "errors.bankVar.apiForeign", r.text
