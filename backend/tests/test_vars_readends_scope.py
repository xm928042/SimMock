"""接口级行**不许**被项目级读端当成项目级（2026-10-14 一期返工 P0-A / P0-B）。

## 这条用例在守什么

`#1` 的后果链是一整条，缺任何一环用户都会踩到（审计 agent 端到端实测）：

    一次 mock 请求写入 ('itok', scope=interface, api_id=1)
      → ① `${vars.global.` 的补全名册里出现 itok（照补全写下的模板必报未定义）
      → ② 项目变量页把它列出来（用户以为自己建过这个项目变量，还改得动）
      → ③ bank-usage 里它是「0 次引用」的一行（会撒谎的统计）
      → ④ 新建同名**项目级**变量被假 409 挡住（冲突来自**别的接口**的接口级行）
      → ⑤ 实时预览把接口级值当全局值渲染（`${vars.global.itok}` 显示了，
           真跑取不到）；反过来正确的 `${vars.interface.itok}` 预览判未定义

所以本文件的用例**必须**走真实的 mock 请求造行（而不是手工 `session.add`）：
手工造行只能证明读端的 WHERE 写对了，证明不了「管线真的会写出这种行」——
而这一整条链的前提正是后者。

判别力自证（反向改动会让哪条红）：
- `_project_scope_clause()` 的三处调用点（`bank_usage` / `list_variables` /
  `list_variable_names`）任一去掉 → 对应的「不在清单里」断言先红
- `list_variable_names` 去掉谓词 → 第 ① 条红（名义端点）
- 预览去掉 `api_id IS NULL` / `api_id == api_id` 拆分 → preview 组红
- `create_variable` 的查重退回 (project_id, name) → 假 409 那条红
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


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


async def _seed_sqlite_op(session, project, sql: str, rules: list) -> BankOperation:
    """免外部服务的 sqlite 内存操作（与 test_vars_fallback_chain 同款夹具）。"""
    ds = DataSource(project_id=project.id, name="ds", db_type="sqlite",
                    host="localhost", port=None, database_name=":memory:",
                    username="", password_enc=encrypt_secret("pwd"))
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(project_id=project.id, name="op", op_type="db_query",
                       datasource_id=ds.id, sql_text=sql, capture_rules=rules)
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


async def _seed_api(session, project, path="/v", pre_steps=None) -> Api:
    api = Api(project_id=project.id, method="GET", path=path,
              match_type="exact", pre_steps=pre_steps)
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _seed_example(session, api, body: str) -> ApiExample:
    ex = ApiExample(api_id=api.id, name="默认", is_default=True,
                    response_format="json", response_body=body)
    session.add(ex)
    await session.commit()
    return ex


async def _rows(session) -> list[BankVariable]:
    return list((await session.execute(select(BankVariable))).scalars().all())


async def _api_bank_var(session, project, api, name: str, value: str) -> BankVariable:
    row = BankVariable(project_id=project.id, api_id=api.id, scope="interface",
                       name=name, value=value)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


# ---------------------------------------------------------------------------
# ① 真实 mock 请求造行 → 五个读端都不再把它当项目级
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_pipeline_interface_row_never_reads_as_project_level(session):
    """端到端：真跑一次写出接口级行，然后逐个读端验它**不**混进项目级。

    同时给**阳性对照**（`scope=interface&api_id` 查得到它）：没有对照的话，
    「查不到」也可能只是因为整行压根没落库、或读端整体坏了 —— 那条红方向相反
    但同样不合格。
    """
    u, p = await _seed(session, "readscope")
    # 规则**不写 scope** → 按缺省落 interface（split_captures 的缺省，spec §5.1）
    op = await _seed_sqlite_op(
        session, p, "SELECT 'iv' AS itok",
        rules=[{"var": "itok", "path": "$.rows[0].itok"}])
    api = await _seed_api(session, p, pre_steps=[{"op_id": op.id}])
    await _seed_example(session, api, '{"t": "${vars.interface.itok}"}')

    # ---- 真实 mock 请求：管线自己把 interface 行写进 bank_variables ----
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 200, r.text
    assert r.json() == {"t": "iv"}, r.text

    rows = await _rows(session)
    assert [(x.name, x.scope, x.api_id) for x in rows] == [("itok", "interface", api.id)], (
        "前提：这次请求必须落下一行 scope=interface + api_id 的 itok"
    )

    H = _bearer(u.username)
    async with _client() as c:
        # ① 补全名册（list_variable_names）
        names = await c.get(f"/api/v1/projects/{p.id}/bank-variables/names", headers=H)
        assert names.status_code == 200, names.text
        assert [i["name"] for i in names.json()["items"]] == [], (
            "接口级变量名漏进了 ${vars.global. 的补全名册 —— 用户照它写下的"
            " ${vars.global.itok} 在真实渲染里取不到值"
        )

        # ② 项目变量页列表（list_variables，**不传 scope**）
        lst = await c.get(f"/api/v1/projects/{p.id}/bank-variables", headers=H)
        assert lst.status_code == 200, lst.text
        assert lst.json() == {"items": [], "total": 0}, (
            f"接口级行被当成项目级变量列出来了：{lst.json()}"
        )

        # ③ bank-usage 的变量清单
        usage = await c.get(f"/api/v1/projects/{p.id}/bank-usage", headers=H)
        assert usage.status_code == 200, usage.text
        assert usage.json()["variables"] == [], (
            f"接口级行混进了 bank-usage（它会显示成 0 次引用的一行）：{usage.json()}"
        )

        # ---- 阳性对照：点名 api_id 时它**必须**查得到 ----
        iface = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=H, params={"scope": "interface", "api_id": api.id},
        )
        assert iface.status_code == 200, iface.text
        assert [(i["name"], i["api_id"]) for i in iface.json()["items"]] == [("itok", api.id)], (
            "阳性对照不成立：行没落库，或 scope=interface 的查询整条坏了"
        )


@pytest.mark.asyncio
async def test_scope_query_param_rules(session):
    """`scope` / `api_id` 三个 400（spec §6.2）。**答非所问比报错更坏**。"""
    u, p = await _seed(session, "scopeparam")
    api = await _seed_api(session, p)
    H = _bearer(u.username)
    url = f"/api/v1/projects/{p.id}/bank-variables"
    async with _client() as c:
        # ① interface 不带 api_id：返回空列表 = 在说"该接口没有"，返回全部接口的行
        #    = 把别人的值端出去。两种都是发明，一律拒。
        r1 = await c.get(url, headers=H, params={"scope": "interface"})
        assert r1.status_code == 400, r1.text
        assert "api_id" in r1.json()["message"], r1.text

        # ② api_id 配非 interface 的 scope：静默忽略一个筛选条件会让用户以为筛过了
        r2 = await c.get(url, headers=H, params={"api_id": api.id})
        assert r2.status_code == 400, r2.text

        # ③ 未知 scope 值：与 source 同款（不静默返回空列表）
        r3 = await c.get(url, headers=H, params={"scope": "project"})
        assert r3.status_code == 400, r3.text

        # 阴性对照：显式 scope=global 与不传，结果同一条口径
        a = await c.get(url, headers=H)
        b = await c.get(url, headers=H, params={"scope": "global"})
        assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
        assert a.json() == b.json(), "不传 scope 与 scope=global 必须是同一件事（硬契约）"


# ---------------------------------------------------------------------------
# ④ 假 409：接口级行不许挡住同名**项目级**变量的创建
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_interface_row_does_not_fake_409_on_global_create(session):
    """同名跨 scope **允许共存**（模型层唯一约束是 (project_id, api_key, name) 三元）。

    真冲突（同一槽位再来一条）仍须 409 —— 不然这条用例会把「查重整个删掉」
    也判成通过。
    """
    u, p = await _seed(session, "fake409")
    api = await _seed_api(session, p)
    await _api_bank_var(session, p, api, "itok", "iv")

    H = _bearer(u.username)
    async with _client() as c:
        r = await c.post(f"/api/v1/projects/{p.id}/bank-variables", headers=H,
                         json={"name": "itok", "value": "gv"})
        assert r.status_code == 201, (
            f"接口级行把同名项目级变量的创建挡住了（假 409）：{r.text[:200]}"
        )
        assert r.json()["scope"] == "global"

        # 阳性对照：**同一槽位**再来一条 → 真 409
        r2 = await c.post(f"/api/v1/projects/{p.id}/bank-variables", headers=H,
                          json={"name": "itok", "value": "gv2"})
        assert r2.status_code == 409, r2.text

        # 阳性对照：同接口的接口级同名 → 也是真 409
        r3 = await c.post(f"/api/v1/projects/{p.id}/bank-variables", headers=H,
                          json={"name": "itok", "value": "iv2",
                                "scope": "interface", "api_id": api.id})
        assert r3.status_code == 409, r3.text

    names = sorted((x.name, x.scope, x.api_id) for x in await _rows(session))
    assert names == [("itok", "global", None), ("itok", "interface", api.id)], names


@pytest.mark.asyncio
async def test_create_rejects_scope_api_id_mismatch(session):
    """scope 与 api_id 矛盾一律 400（spec §6.2）。

    `scope='interface' + api_id=None` 会掉进 `api_key=0` 的槽位：既和同名项目级
    变量撞唯一约束（报出来的还是那种看不懂的假 409），又会被项目级读端的并集
    判据当成项目变量端出去 —— 写入侧不拦，读端那四条修复就被绕过了。
    """
    u, p = await _seed(session, "scopemix")
    H = _bearer(u.username)
    async with _client() as c:
        r1 = await c.post(f"/api/v1/projects/{p.id}/bank-variables", headers=H,
                          json={"name": "a", "value": "v", "scope": "interface"})
        assert r1.status_code == 400, r1.text
        assert "api_id" in r1.json()["message"], r1.text

        r2 = await c.post(f"/api/v1/projects/{p.id}/bank-variables", headers=H,
                          json={"name": "b", "value": "v", "api_id": 7})
        assert r2.status_code == 400, r2.text
    assert await _rows(session) == [], "两条矛盾写入都不许落库"


# ---------------------------------------------------------------------------
# ⑤ 预览：两个命名空间**各读各的表**（P0-B 的一半）
# ---------------------------------------------------------------------------

async def _preview(project, api, template: str, user) -> dict:
    """跑一次真实预览端点（端到端，不直调 _build_ctx_with_snapshot）。"""
    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=_bearer(user.username),
            json={
                "template": template,
                "mode": "json",
                "request": {"method": "GET", "path": "/v"},
                "project_id": project.id,
                "api_id": api.id if api is not None else None,
            },
        )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_preview_reads_namespaces_from_separate_tables(session):
    """预览与真跑必须给**同一个结论**（改动前两个方向都反）。

    同一批数据两种渲染：
      - 全局桶里**只有一个同名项目级** gtok（没有接口级 itok），
        所以 `${vars.global.itok}` 必须报未定义、`${vars.global.gtok}` 必须有值；
      - 接口桶里只有接口级 itok，所以 `${vars.interface.itok}` 必须**有值**。

    改动前的两条谎：`${vars.global.itok}` 会显示成 `iv`（真跑取不到）；
    `${vars.interface.itok}` 恒判未定义（真跑却渲染得出来）—— 用户于是按预览
    去"修"一个本来正确的模板。
    """
    u, p = await _seed(session, "prevns")
    api = await _seed_api(session, p)
    await _api_bank_var(session, p, api, "itok", "iv")
    session.add(BankVariable(project_id=p.id, name="gtok", value="gv", scope="global"))
    await session.commit()

    ok = await _preview(p, api, '{"i": "${vars.interface.itok}"}', u)
    assert ok["ok"] is True, ok
    assert ok["output"] == '{"i": "iv"}', (
        f"${vars.interface.itok} 在预览里取不到该接口的持久值：{ok}"
    )

    g = await _preview(p, api, '{"g": "${vars.global.gtok}"}', u)
    assert g["ok"] is True and g["output"] == '{"g": "gv"}', g

    # 反向：接口级值**不得**被当成全局值渲染（这条是 ① 的第 ⑤ 环）
    leak = await _preview(p, api, '{"g": "${vars.global.itok}"}', u)
    assert leak["ok"] is False, (
        f"接口级值被当成全局值渲染出来了（真跑取不到这个值）：{leak}"
    )
    assert leak["error"]["code"] == "undefined_variable", leak

    # 没传 api_id：不读接口级 → 那条引用判未定义（**不能**去全表硬匹配）
    no_api = await _preview(p, None, '{"i": "${vars.interface.itok}"}', u)
    assert no_api["ok"] is False, no_api
    assert no_api["error"]["code"] == "undefined_variable", no_api


@pytest.mark.asyncio
async def test_preview_other_api_interface_var_not_visible(session):
    """另一个接口的同名接口级行，对本接口的预览不可见（跨接口隔离）。"""
    u, p = await _seed(session, "prevother")
    mine = await _seed_api(session, p, path="/v")
    other = await _seed_api(session, p, path="/other")
    await _api_bank_var(session, p, other, "itok", "other_v")

    r = await _preview(p, mine, '{"i": "${vars.interface.itok}"}', u)
    assert r["ok"] is False, f"别的接口的接口级值被渲染出来了：{r}"
    assert r["error"]["code"] == "undefined_variable", r
