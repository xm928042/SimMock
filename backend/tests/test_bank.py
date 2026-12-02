"""数据银行 MVP 测试：数据源 / 操作 / 变量 / pre_steps 注入。

对抗性设计（2026-08-29）：
- 密码永不回显（任何读接口）
- 只读闸门：UPDATE/多语句/注释夹带全部拒绝
- SSRF：http_request 指向私网地址直接 400
- pre_steps 注入 ${vars.global.*}：真实 MySQL 数据源端到端验证（无 MySQL 时跳过）
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import decrypt_secret, encrypt_secret
from app.services.step_runner import capture_values, validate_readonly_sql
from app.errors import AppError


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, project_code: str = "bankdemo"):
    u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=project_code, name=project_code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _mk_system_ds(session, project_id: int, preset_id: int,
                        name: str = "跟随"):
    """直接落库一条系统数据源（preset_id 非空）。

    项目侧建源已不接受 preset_id（2026-11-16 凭据托管：系统行由预设授权
    物化），测试需要系统行时只能走 ORM。
    """
    from app.models.data_source import DataSource

    ds = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == project_id,
            DataSource.preset_id == preset_id))).scalar_one_or_none()
    if ds is not None:
        return ds
    ds = DataSource(
        project_id=project_id, name=name, db_type="sqlite", host="127.0.0.1",
        port=None, database_name=":memory:", username="-",
        password_enc=encrypt_secret(""), preset_id=preset_id,
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return ds


# ---------------------------------------------------------------------------
# secret_box / jsonpath 单元
# ---------------------------------------------------------------------------


def test_secret_box_roundtrip():
    ct = encrypt_secret("s3cret-pass")
    assert ct != "s3cret-pass"
    assert decrypt_secret(ct) == "s3cret-pass"


def test_capture_values_jsonpath():
    result = {"rows": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}], "row_count": 2}
    capture = capture_values(
        result,
        [
            {"var": "first_name", "path": "$.rows[0].name"},
            {"var": "names", "path": "$.rows[*].name"},
            {"var": "missing", "path": "$.rows[99].name"},
        ],
    )
    assert capture == {"first_name": "a", "names": ["a", "b"], "missing": None}


def test_capture_values_rejects_bad_var_and_path():
    with pytest.raises(AppError):
        capture_values({}, [{"var": "1bad", "path": "$.x"}])
    with pytest.raises(AppError):
        capture_values({}, [{"var": "ok", "path": "$.["}])


def test_readonly_sql_gate():
    assert validate_readonly_sql("  SELECT 1;  ") == "SELECT 1"
    for bad in [
        "UPDATE t SET a=1",
        "DELETE FROM t",
        "DROP TABLE t",
        "SELECT 1; DROP TABLE t",
        "/* x */ INSERT INTO t VALUES(1)",
        "INSERT /* hidden */ INTO t VALUES (1)",
    ]:
        with pytest.raises(AppError):
            validate_readonly_sql(bad)


# ---------------------------------------------------------------------------
# 数据源 API
# ---------------------------------------------------------------------------


async def test_datasource_crud_never_leaks_password(session):
    u, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"),
            json={
                "name": "主库",
                "host": "127.0.0.1",
                "port": 3306,
                "database_name": "simmock_test",
                "username": "mockuser",
                "password": "super-secret-pw",
            },
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_password"] is True
    assert "password" not in body
    assert "password_enc" not in body
    assert "super-secret-pw" not in r.text

    # 落库的是密文
    from app.models.data_source import DataSource

    ds = (await session.execute(select(DataSource))).scalar_one()
    assert ds.password_enc != "super-secret-pw"
    assert decrypt_secret(ds.password_enc) == "super-secret-pw"

    # 列表/详情同样不泄露
    async with _client() as c:
        r_list = await c.get(
            f"/api/v1/projects/{p.id}/datasources", headers=_bearer("alice")
        )
    assert "super-secret-pw" not in r_list.text


# ---------------------------------------------------------------------------
# 操作资产 API
# ---------------------------------------------------------------------------


async def test_operation_create_requires_select_and_datasource(session):
    u, p = await _seed(session, "bankops")
    async with _client() as c:
        r_bad_sql = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "写库",
                "op_type": "db_query",
                "datasource_id": 1,
                "sql_text": "DELETE FROM t",
            },
        )
        r_no_ds = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={"name": "无源", "op_type": "db_query", "sql_text": "SELECT 1"},
        )
    assert r_bad_sql.status_code == 400
    assert r_no_ds.status_code == 400


async def test_operation_run_blocks_private_http_target(session):
    """SSRF 对抗：http_request 指向私网元数据地址必须被拒。"""
    u, p = await _seed(session, "bankssrf")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "打内网",
                "op_type": "http_request",
                "http_method": "GET",
                "http_url": "http://169.254.169.254/latest/meta-data/",
            },
        )
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=_bearer("alice"),
        )
    assert r_run.status_code == 400
    assert "SSRF" in r_run.text or "内网" in r_run.text


# ---------------------------------------------------------------------------
# pre_steps 端到端（真实 MySQL 数据源；SQLite 环境跳过）
# ---------------------------------------------------------------------------


async def _seed_mock_chain(session, project: Project, op_id: int | None):
    api = Api(
        project_id=project.id, directory_id=0, method="GET", path="/v",
        match_type="exact", name="v",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id,
        name="默认",
        response_body='{"v": "${vars.interface.ok}"}',
        response_format="json",
        is_default=True,
        pre_steps=[{"op_id": op_id}] if op_id else None,
    )
    session.add(ex)
    await session.commit()
    return api, ex


async def test_pre_steps_real_mysql_injects_bank_vars(session):
    """数据银行端到端：数据源 → 查询操作 → pre_steps → ${vars.interface.*} 渲染。"""
    u, p = await _seed(session, "banke2e")
    async with _client() as c:
        # 1. 登记数据源（指向测试库自身）
        r_ds = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"),
            json={
                "name": "本机测试库",
                "host": "127.0.0.1",
                "port": 13306,
                "database_name": "simmock_test",
                "username": "mockuser",
                "password": "mockpass",
            },
        )
        assert r_ds.status_code == 201, r_ds.text
        ds_id = r_ds.json()["id"]

        # 2. 测试连接
        r_test = await c.post(
            f"/api/v1/projects/{p.id}/datasources/{ds_id}/test",
            headers=_bearer("alice"),
        )
        assert r_test.status_code == 200 and r_test.json()["ok"] is True, r_test.text

        # 3. 建查询操作 + JSONPath 捕获
        r_op = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "探活",
                "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT 1 AS ok, 'hello' AS greeting",
                # 不写 scope ⇒ 按缺省落**接口级**（CaptureRule.scope 缺省
                # interface），所以下面的模板读 ${vars.interface.*}。读
                # ${vars.global.*} 则必须显式 scope=global —— 那条路的值经
                # TEXT 落库往返会把 int 变成字符串（§4.1 的 coercion 不猜标量）。
                "capture_rules": [
                    {"var": "ok", "path": "$.rows[0].ok"},
                    {"var": "greeting", "path": "$.rows[0].greeting"},
                ],
            },
        )
        assert r_op.status_code == 201, r_op.text
        op_id = r_op.json()["id"]

        # 4. 试运行（前端调试 / AI 校验共用入口）
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=_bearer("alice"),
        )
        assert r_run.status_code == 200, r_run.text
        run_body = r_run.json()
        assert run_body["capture"] == {"ok": 1, "greeting": "hello"}

        # 5. mock 命中：pre_steps 先查库，模板引用 ${vars.interface.*}
        api, ex = await _seed_mock_chain(session, p, op_id)
        r_mock = await c.get(f"/mock/{p.code}/v")
        assert r_mock.status_code == 200, r_mock.text
        assert r_mock.json() == {"v": 1}

        # 6. 模板同时引用捕获变量与问候语
        ex.response_body = '{"ok": "${vars.interface.ok}", "g": "${vars.interface.greeting}"}'
        await session.commit()
        r_mock2 = await c.get(f"/mock/{p.code}/v")
        assert r_mock2.json() == {"ok": 1, "g": "hello"}


async def test_pre_steps_missing_operation_returns_pre_steps_failed(session):
    """对抗：pre_steps 引用不存在的操作 → 500 pre_steps_failed，不是别的不明错误。"""
    u, p = await _seed(session, "bankmissing")
    api, ex = await _seed_mock_chain(session, p, op_id=99999)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "pre_steps_failed"
    # 对外脱敏：message 不再泄露内部细节（如引用的操作 ID 是否存在）
    assert "前置步骤执行失败" in body["message"]
    assert "99999" not in body["message"]


async def test_project_vars_render(session):
    """数据银行手动变量 ${vars.global.*} 在 mock 模板中可用。"""
    from app.models.bank_variable import BankVariable

    u, p = await _seed(session, "bankvars")
    session.add(
        BankVariable(project_id=p.id, name="env_name", value="staging")
    )
    await session.commit()
    async with _client() as c:
        api = Api(
            project_id=p.id, directory_id=0, method="GET", path="/env",
            match_type="exact", name="env",
        )
        session.add(api)
        await session.commit()
        await session.refresh(api)
        session.add(
            ApiExample(
                api_id=api.id,
                name="默认",
                response_body='{"env": "${vars.global.env_name}"}',
                response_format="json",
                is_default=True,
            )
        )
        await session.commit()
        r = await c.get(f"/mock/{p.code}/env")
    assert r.status_code == 200, r.text
    assert r.json() == {"env": "staging"}


# ---------------------------------------------------------------------------
# 第四轮评审守卫：detail 分离 / 变量改名 409 / pre_steps POST 回读 / PRAGMA
# ---------------------------------------------------------------------------


async def test_pre_steps_failed_detail_not_in_response_but_in_log(session):
    """免认证 500 响应不含 detail（防泄露），调用日志含 detail（排障）。"""
    _, p = await _seed(session, "detailsep")
    api, ex = await _seed_mock_chain(session, p, op_id=99999)
    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "pre_steps_failed"
    assert "detail" not in body, "响应体不得泄露内部细节"
    # 日志含 detail（write_log 的 response_body 用的是含 detail 的日志体）
    from app.models.request_log import RequestLog
    from sqlalchemy import select as _select
    logs = (await session.execute(_select(RequestLog))).scalars().all()
    assert logs and "detail" in (logs[0].response_body or "")


async def test_bank_variable_put_rename_and_conflict_409(session):
    """PUT 改名真实可达；重名 409（对称于 create）。

    2026-10-12 加断言：PUT 出口也必须归一 source（`_variable_read` 的第三个出口）。
    少了它，将来有人把 `update_variable` 「简化」成 `return var`（指望
    `response_model` 的 from_attributes 自动序列化），一条 source='查用户' 的存量行
    经 PUT 后会原样泄露操作名，而没有任何测试会红 —— 于是同一行数据在列表里显示
    「自动写入」、在编辑弹窗里显示「查用户」。
    """
    from sqlalchemy import select as _sel

    from app.models.bank_variable import SOURCE_AUTO, BankVariable
    _, p = await _seed(session, "varput")
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer("alice"),
            json={"name": "alpha", "value": "v1"},
        )
        assert r1.status_code == 201
        var_id = r1.json()["id"]
        # 造一条 2026-10-12 之前的存量行：库里 source 存的是操作名
        row = (await session.execute(
            _sel(BankVariable).where(BankVariable.id == var_id))).scalar_one()
        row.source = "查用户"
        await session.commit()
        r2 = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var_id}",
            headers=_bearer("alice"),
            json={"name": "alpha2", "value": "v2"},
        )
        assert r2.status_code == 200 and r2.json()["name"] == "alpha2"
        assert r2.json()["source"] == SOURCE_AUTO, r2.text
        r3 = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer("alice"),
            json={"name": "beta", "value": "b"},
        )
        beta_id = r3.json()["id"]
        r4 = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{beta_id}",
            headers=_bearer("alice"),
            json={"name": "alpha2"},
        )
    assert r4.status_code == 409


async def test_create_example_persists_pre_steps(session):
    """POST 带 pre_steps 必须落库（评审实测曾静默丢弃）。"""
    _, p = await _seed(session, "pscreate")
    api = Api(
        project_id=p.id, directory_id=0, method="GET", path="/ps",
        match_type="exact", name="ps",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    steps = [{"op_id": 1}, {"op_id": 2}]
    async with _client() as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "带前置", "response_body": "{}", "response_format": "json",
                  "is_default": True, "pre_steps": steps},
        )
    assert r.status_code == 201, r.text
    assert r.json()["pre_steps"] == steps


@pytest.mark.asyncio
async def test_bank_usage_counts(session):
    """REQ-049：操作引用清单 + 变量引用计数。"""
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.bank_operation import BankOperation

    u, p = await _seed(session)
    op = BankOperation(project_id=p.id, name="查库", op_type="db_query",
                       sql_text="SELECT 1", capture_rules=[])
    session.add(op)
    await session.commit()
    await session.refresh(op)
    api = Api(project_id=p.id, method="GET", path="/u", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="e", is_default=True,
                           pre_steps=[{"op_id": op.id}, {"op_id": 999}],
                           response_body='{"t": "${vars.tk}", "x": "${vars.missing}"}'))
    await session.commit()
    from httpx import ASGITransport as _T, AsyncClient as _C
    from app.main import app as _app
    async with _C(transport=_T(app=_app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p.id}/bank-usage", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["operations"][0]["op_id"] == op.id
    assert len(body["operations"][0]["used_by"]) == 1


@pytest.mark.asyncio
async def test_bank_usage_counts_both_live_namespaces(session):
    """bank-usage 的变量计数必须同时认 ${vars.global.X} 与 ${vars.interface.X}。

    used_by_count 是**公开 API 字段**。历史上计数正则只认旧名，于是按规范名写的
    模板在此接口返回 0 次引用——一个会撒谎的契约。受支持的命名空间是两个**层级**：
    global（项目级落库变量）与 interface（接口级变量，2026-10-14 从 bank 改名），
    漏掉任何一个都会让该形态的引用被记 0 次。

    同时第二处正则的排除元组必须含 global/interface：模板里出现 ${vars.global.x}
    会被当成「名为 global 的变量的引用」计数。

    两个 example 分开写：同一模板里两个名字指向同一变量时 set() 会去重，合成一条
    只能证明「至少一个名字被认」，分两条才能分别钉住 global 与 interface。
    """
    _, p = await _seed(session, "usageglobal")
    from app.models.bank_variable import BankVariable

    session.add(BankVariable(project_id=p.id, name="env_name", value="staging"))
    # 陷阱变量：名字恰为命名空间本身，专抓排除元组漏项
    for nm in ("global", "interface"):
        session.add(BankVariable(project_id=p.id, name=nm, value="trap"))
    await session.commit()
    api = Api(project_id=p.id, method="GET", path="/g", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="项目级", is_default=True,
                           response_body='{"env": "${vars.global.env_name}"}'))
    session.add(ApiExample(api_id=api.id, name="接口级", is_default=False,
                           response_body='{"env": "${vars.interface.env_name}"}'))
    await session.commit()
    async with _client() as c:
        r = await c.get(f"/api/v1/projects/{p.id}/bank-usage", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    counts = {v["name"]: v["used_by_count"] for v in r.json()["variables"]}
    # 两个层级各记一次（漏 interface 或漏 global 时这里是 1）
    assert counts["env_name"] == 2, counts
    # 命名空间本身不是变量名：不能被第二处正则误计（漏加时这里是 1）
    assert counts["global"] == 0, counts
    assert counts["interface"] == 0, counts


async def test_bank_usage_does_not_count_legacy_namespaces(session):
    """已删除的旧命名空间不再计数：${vars.project.X}（2026-10-13）、
    ${vars.bank.X}（2026-10-14 改名 interface）。

    都是硬切、不做别名。计数正则只认 global/interface，所以旧写法既不增加
    env_name 的引用数——钉的是「旧写法不产生任何计数」这个用户可观察的结果
    （used_by_count 会撒谎正是这条用例家族存在的原因）。
    """
    _, p = await _seed(session, "usageprojectgone")
    from app.models.bank_variable import BankVariable

    session.add(BankVariable(project_id=p.id, name="env_name", value="staging"))
    await session.commit()
    api = Api(project_id=p.id, method="GET", path="/gp", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(api_id=api.id, name="旧写法", is_default=True,
                           response_body='{"env": "${vars.project.env_name}"}'))
    session.add(ApiExample(api_id=api.id, name="旧写法2", is_default=False,
                           response_body='{"env": "${vars.bank.env_name}"}'))
    await session.commit()
    async with _client() as c:
        r = await c.get(f"/api/v1/projects/{p.id}/bank-usage", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    counts = {v["name"]: v["used_by_count"] for v in r.json()["variables"]}
    assert counts.get("env_name", 0) == 0, f"旧写法不该计数：{counts}"


@pytest.mark.asyncio
async def test_jsonpath_test_endpoint(session):
    """REQ-050：JSONPath 即时求值（合法/非法样例/非法式）。"""
    u, p = await _seed(session)
    from httpx import ASGITransport as _T, AsyncClient as _C
    from app.main import app as _app
    async with _C(transport=_T(app=_app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            headers=_bearer("alice"),
            json={"sample": '{"rows": [{"id": 1}, {"id": 2}]}', "path": "$.rows[*].id"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["values"] == [1, 2]
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            headers=_bearer("alice"),
            json={"sample": "not-json", "path": "$.a"},
        )
        assert r2.status_code == 400
        r3 = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            headers=_bearer("alice"),
            json={"sample": '{"a": 1}', "path": "$..[?(@.x"},
        )
        assert r3.status_code == 400


async def test_capture_scope_interface_and_global(session):
    from app.services.step_runner import split_captures
    bank, iface, glob = split_captures([{"var": "uid", "path": "$.a", "scope": "interface"}, {"var": "token", "path": "$.a", "scope": "global"}], {"a": 1})
    assert bank == {"uid": 1} and iface == bank and glob == {"token": 1}


# ---------------------------------------------------------------------------
# 任务 5：写入安全 + COUNT 预览（TDD 先写失败测试，2026-09-26）
# ---------------------------------------------------------------------------


def test_validate_write_sql_gate():
    """写闸门：UPDATE/INSERT 放行；DDL/多语句/版本注释拒绝；空拒绝。"""
    from app.services.step_runner import validate_write_sql

    assert validate_write_sql("UPDATE t SET a=1 WHERE id=2").startswith("UPDATE")
    assert validate_write_sql("  INSERT INTO t (a) VALUES (1);  ").startswith("INSERT")
    for bad in [
        "",
        "DROP TABLE t",
        "CREATE TABLE t (a INT)",
        "ALTER TABLE t ADD COLUMN b INT",
        "TRUNCATE TABLE t",
        "GRANT SELECT ON t TO 'u'",
        "UPDATE t SET a=1; DELETE FROM t",
        "SELECT 1 INTO OUTFILE '/tmp/x'",
        "/*!50000 UPDATE t SET a=1 */",
    ]:
        with pytest.raises(AppError):
            validate_write_sql(bad)


def test_derive_count_sql_from_write():
    """写语句派生 COUNT：无 WHERE 返回全表计数 SQL；有 WHERE 带条件；INSERT 拒绝。"""
    from app.services.step_runner import derive_count_sql

    sql, clamp = derive_count_sql("UPDATE t SET a=1")
    assert sql == "SELECT COUNT(*) AS _cnt FROM t"
    assert clamp is None
    sql, _ = derive_count_sql("UPDATE t SET a=1 WHERE id=2")
    assert sql == "SELECT COUNT(*) AS _cnt FROM t WHERE id=2"
    sql, _ = derive_count_sql("DELETE FROM t WHERE id=2")
    assert sql == "SELECT COUNT(*) AS _cnt FROM t WHERE id=2"
    with pytest.raises(AppError):
        derive_count_sql("INSERT INTO t (a) VALUES (1)")
    # 多表更新（JOIN）不支持行数预览（UPDATE 为真实多表语法；
    # DELETE 以顶层 JOIN 守卫为准，预览期先于执行拒绝）
    with pytest.raises(AppError, match="多表更新不支持行数预览"):
        derive_count_sql("UPDATE t JOIN u ON t.id=u.id SET t.a=1 WHERE t.id=2")
    with pytest.raises(AppError, match="多表更新不支持行数预览"):
        derive_count_sql("DELETE FROM t JOIN u ON t.id=u.id WHERE t.id=2")
    # 子查询里的 JOIN 不在顶层，不误伤
    sql, _ = derive_count_sql(
        "UPDATE t SET a=1 WHERE id IN (SELECT id FROM u JOIN v ON u.id=v.id)")
    assert sql.startswith("SELECT COUNT(*) AS _cnt FROM t WHERE")


async def _mk_sqlite_file_db(tmp_path, name="w.db"):
    """建文件型 sqlite 库并灌 3 行，供写执行/COUNT 真实验证（:memory: 跨连接不共享）。

    不用 tmp_path：macOS 下其绝对路径超 database_name 100 字符上限，改用 /tmp 短名。
    """
    import aiosqlite
    import os

    dbf = f"/tmp/w5-{name}"
    if os.path.exists(dbf):
        os.remove(dbf)
    async with aiosqlite.connect(dbf) as db:
        await db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
        await db.executemany(
            "INSERT INTO t (name) VALUES (?)", [("a",), ("b",), ("c",)])
        await db.commit()
    return dbf


async def _mk_sqlite_ds(c, headers, project_id, dbf, name="文件库"):
    r = await c.post(
        f"/api/v1/projects/{project_id}/datasources",
        headers=headers,
        json={
            "name": name, "db_type": "sqlite", "host": "localhost",
            "database_name": dbf, "username": "", "password": "",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_write_op_update_allowed_on_selfbuilt(session, tmp_path):
    """is_write 开关：自建源 UPDATE 建操作 201，试运行真实落库且返回影响行数。"""
    import aiosqlite

    dbf = await _mk_sqlite_file_db(tmp_path)
    _, p = await _seed(session, "wselfbuilt")
    async with _client() as c:
        ds_id = await _mk_sqlite_ds(c, _bearer("alice"), p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "改名", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name='a'",
                "is_write": True,
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["is_write"] is True
        op_id = r.json()["id"]
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=_bearer("alice"),
        )
        assert r_run.status_code == 200, r_run.text
        assert r_run.json()["result"]["row_count"] == 1
    async with aiosqlite.connect(dbf) as db:
        n = (await (await db.execute(
            "SELECT COUNT(*) FROM t WHERE name='z'")).fetchone())[0]
    assert n == 1


async def test_write_gate_rejects_update_without_flag(session, tmp_path):
    """is_write 未开提交 UPDATE：建操作即 400（只读闸门）。"""
    dbf = await _mk_sqlite_file_db(tmp_path)
    _, p = await _seed(session, "wnoflag")
    async with _client() as c:
        ds_id = await _mk_sqlite_ds(c, _bearer("alice"), p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "偷写", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z'",
            },
        )
    assert r.status_code == 400, r.text


async def test_write_op_rejected_on_preset_source(session):
    """is_write 操作引用预设源（跟随行）→ 400 写入操作仅允许自建源。"""
    _, p = await _seed(session, "wpreset")
    async with _client() as c:
        H = _bearer("alice")
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "wpreset1", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                         headers=H, json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        ds = await _mk_system_ds(session, p.id, pid)
        ds_id = ds.id
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=H,
            json={
                "name": "写预设", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z'", "is_write": True,
            },
        )
    assert r.status_code == 400, r.text
    assert "写入操作仅允许自建源" in r.text


async def test_bank_op_count_no_where_returns_full_count(session, tmp_path):
    """COUNT 预览：无 WHERE 的 SELECT 返回全表行数。"""
    dbf = await _mk_sqlite_file_db(tmp_path)
    _, p = await _seed(session, "countdemo")
    async with _client() as c:
        ds_id = await _mk_sqlite_ds(c, _bearer("alice"), p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "全表", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT * FROM t",
            },
        )
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("alice"),
            json={"op_id": op_id},
        )
    assert r_count.status_code == 200, r_count.text
    assert r_count.json() == {"count": 3}


async def test_bank_op_count_write_where_and_multistmt(session, tmp_path):
    """COUNT 预览：写语句按 WHERE 计数；多语句 400。"""
    dbf = await _mk_sqlite_file_db(tmp_path)
    _, p = await _seed(session, "countwrite")
    async with _client() as c:
        ds_id = await _mk_sqlite_ds(c, _bearer("alice"), p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "写计数", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name='a'",
                "is_write": True,
            },
        )
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("alice"),
            json={"op_id": op_id},
        )
        assert r_count.status_code == 200, r_count.text
        assert r_count.json() == {"count": 1}
        # 写语句本身未被执行（COUNT 只是预览）
        import aiosqlite
        async with aiosqlite.connect(dbf) as db:
            n = (await (await db.execute(
                "SELECT COUNT(*) FROM t WHERE name='z'")).fetchone())[0]
        assert n == 0
        # 多语句操作建不出（建时即拦），直接改库塞多语句再 COUNT → 400
        from app.models.bank_operation import BankOperation
        op = await session.get(BankOperation, op_id)
        op.sql_text = "SELECT * FROM t; DELETE FROM t"
        await session.commit()
        r_bad = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("alice"),
            json={"op_id": op_id},
        )
    assert r_bad.status_code == 400, r_bad.text


async def test_write_op_in_mock_pre_steps_executes(session, tmp_path):
    """mock 前置挂写操作：开启全局开关 + 携带 write 项目 API Token 时真实执行写，响应 200。"""
    import aiosqlite
    from app.models.system_setting import SystemSetting

    dbf = await _mk_sqlite_file_db(tmp_path, name="wpre.db")
    _, p = await _seed(session, "wmockpre")
    session.add(SystemSetting(key="mock_allow_write_steps", value="true"))
    await session.commit()
    async with _client() as c:
        tok_r = await c.post(
            f"/api/v1/projects/{p.id}/tokens",
            headers=_bearer("alice"),
            json={"name": "mock-writer", "scopes": "write"},
        )
        assert tok_r.status_code == 200, tok_r.text
        raw_token = tok_r.json()["raw"]

        ds_id = await _mk_sqlite_ds(c, _bearer("alice"), p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "前置写", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='m' WHERE name='b'",
                "capture_rules": [{"var": "n", "path": "$.row_count"}],
                "is_write": True,
            },
        )
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        api = Api(
            project_id=p.id, directory_id=0, method="GET", path="/w",
            match_type="exact", name="w", pre_steps=[{"op_id": op_id}],
        )
        session.add(api)
        await session.commit()
        await session.refresh(api)
        session.add(ApiExample(
            api_id=api.id, name="默认", is_default=True,
            response_format="json",
            # capture_rules 没写 scope ⇒ 本次请求的接口级捕获，归 vars.interface
            response_body='{"n": "${vars.interface.n}"}',
        ))
        await session.commit()
        r_mock = await c.get(f"/mock/{p.code}/w", headers={"X-Mock-Token": raw_token})
    assert r_mock.status_code == 200, r_mock.text
    assert r_mock.json() == {"n": 1}
    async with aiosqlite.connect(dbf) as db:
        n = (await (await db.execute(
            "SELECT COUNT(*) FROM t WHERE name='m'")).fetchone())[0]
    assert n == 1


async def test_bank_op_count_rejects_http_missing_insert(session, tmp_path):
    """COUNT 边界三元：http 操作 400；不存在 404；INSERT 写操作 400。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="wedge.db")
    _, p = await _seed(session, "countedge")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "网", "op_type": "http_request",
                "http_method": "GET", "http_url": "https://example.com"})
        assert r.status_code == 201, r.text
        http_id = r.json()["id"]
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "插", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "INSERT INTO t (name) VALUES ('d')", "is_write": True})
        assert r.status_code == 201, r.text
        ins_id = r.json()["id"]
        r1 = await c.post(f"/api/v1/projects/{p.id}/bank-op-count",
                          headers=H, json={"op_id": http_id})
        r2 = await c.post(f"/api/v1/projects/{p.id}/bank-op-count",
                          headers=H, json={"op_id": 999999})
        r3 = await c.post(f"/api/v1/projects/{p.id}/bank-op-count",
                          headers=H, json={"op_id": ins_id})
    assert r1.status_code == 400, r1.text
    assert r2.status_code == 404, r2.text
    assert r3.status_code == 400, r3.text


async def test_write_switch_toggle_guarded(session, tmp_path):
    """开关切换双向守卫：写→关且 SQL 仍是 UPDATE 则 400；跟随源开写 400 自建源文案。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="wtoggle.db")
    _, p = await _seed(session, "wtoggle")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "切", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name='a'", "is_write": True})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        # 关开关但 SQL 仍是 UPDATE → 只读闸门 400
        r_off = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=H, json={"is_write": False})
        assert r_off.status_code == 400, r_off.text
        # 读操作改绑跟随源后再开写 → 自建源文案 400
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "wtg", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                         headers=H, json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        ds = await _mk_system_ds(session, p.id, pid)
        fds = ds.id
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读", "op_type": "db_query", "datasource_id": fds,
                "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        r_on = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{rid}",
            headers=H, json={"is_write": True})
        assert r_on.status_code == 400, r_on.text
        assert "写入操作仅允许自建源" in r_on.text


def test_write_gate_scanner_edges():
    """扫描器边界：转义引号/双写引号/三类注释/反引号不干扰 WHERE 定位。"""
    from app.services.step_runner import derive_count_sql, validate_write_sql

    with __import__("pytest").raises(AppError):
        validate_write_sql("SELECT * FROM t FOR UPDATE")
    with __import__("pytest").raises(AppError):
        validate_write_sql("DROP TABLE t")
    s, _ = derive_count_sql("UPDATE t SET a='o\\'b' WHERE id=1")
    assert s == "SELECT COUNT(*) AS _cnt FROM t WHERE id=1"
    s, _ = derive_count_sql("UPDATE t SET a='o''b' WHERE id=2")
    assert s == "SELECT COUNT(*) AS _cnt FROM t WHERE id=2"
    s, _ = derive_count_sql("UPDATE t SET a=1 -- 尾注\nWHERE id=2")
    assert s == "SELECT COUNT(*) AS _cnt FROM t WHERE id=2"
    s, _ = derive_count_sql("UPDATE t SET a=1 # 尾注\nWHERE id=2")
    assert s == "SELECT COUNT(*) AS _cnt FROM t WHERE id=2"
    s, _ = derive_count_sql("UPDATE t SET a=/* c */1 WHERE id=2")
    assert s == "SELECT COUNT(*) AS _cnt FROM t WHERE id=2"
    s, _ = derive_count_sql("DELETE FROM `order` WHERE id=1")
    assert s == "SELECT COUNT(*) AS _cnt FROM `order` WHERE id=1"
    s, c = derive_count_sql("UPDATE t SET a=1 WHERE id>0 LIMIT 3")
    assert c == 3
    with __import__("pytest").raises(AppError):
        derive_count_sql("UPDATE")
    with __import__("pytest").raises(AppError):
        derive_count_sql("DELETE")


async def test_write_mysql_real_table(session):
    """MySQL 真实写路径：自建源 UPDATE 影响行数正确，数据真实落库。"""
    from sqlalchemy import text as _text

    from app.db import engine as _engine

    tbl = "w5_t5_write"
    async with _engine.begin() as conn:
        await conn.execute(_text(f"DROP TABLE IF EXISTS `{tbl}`"))
        await conn.execute(_text(
            f"CREATE TABLE `{tbl}` (id INT PRIMARY KEY, name VARCHAR(20))"))
        await conn.execute(_text(f"INSERT INTO `{tbl}` VALUES (1,'a'),(2,'b')"))
    try:
        _, p = await _seed(session, "wmysql")
        async with _client() as c:
            H = _bearer("alice")
            # 必须指向测试实际使用的库：写死 simmock_test 时，隔离库
            # （simmock_test_xxx）里建的表在另一库，UPDATE 会 1146。
            _u = _engine.url
            r = await c.post(
                f"/api/v1/projects/{p.id}/datasources", headers=H, json={
                    "name": "自建测库", "host": _u.host or "127.0.0.1",
                    "port": _u.port or 3306,
                    "database_name": _u.database, "username": _u.username,
                    "password": _u.password or ""})
            assert r.status_code == 201, r.text
            ds_id = r.json()["id"]
            r = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                    "name": "mysql写", "op_type": "db_query",
                    "datasource_id": ds_id,
                    "sql_text": f"UPDATE `{tbl}` SET name='z' WHERE id=1",
                    "is_write": True})
            assert r.status_code == 201, r.text
            op_id = r.json()["id"]
            r_run = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
                headers=H)
            assert r_run.status_code == 200, r_run.text
            assert r_run.json()["result"]["row_count"] == 1
        n = (await session.execute(
            _text(f"SELECT COUNT(*) FROM `{tbl}` WHERE name='z'"))).scalar()
        assert n == 1
        # 绑定参数写路径：占位走驱动转义，影响行数正确
        from app.models.data_source import DataSource as _DS
        from app.services import step_runner as _sr
        from app.services.secret_box import encrypt_secret as _enc

        _ds = _DS(project_id=p.id, name="直写", db_type="mysql",
                  host=_u.host or "127.0.0.1", port=_u.port or 3306,
                  database_name=_u.database, username=_u.username,
                  password_enc=_enc(_u.password or ""))
        _ds.id = ds_id
        r2 = await _sr.run_db_write(
            _ds, f"UPDATE `{tbl}` SET name=:request.query.n WHERE id=2", 5000,
            {"query": {"n": "y"}, "headers": {}, "body": None,
             "path": "/", "method": "GET"})
        assert r2 == {"rows": [], "row_count": 1}
    finally:
        async with _engine.begin() as conn:
            await conn.execute(_text(f"DROP TABLE IF EXISTS `{tbl}`"))


async def test_write_pg_path_via_fake_driver(monkeypatch):
    """pg 写路径单测：fake asyncpg 覆盖状态串解析与兜底（无 pg 服务时）。"""
    import sys as _sys

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    class _FakeConn:
        status = "UPDATE 3"

        async def execute(self, *a, **k):
            return self.status

        async def close(self):
            pass

    class _FakePg:
        @staticmethod
        async def connect(**kw):
            return _FakeConn()

    monkeypatch.setitem(_sys.modules, "asyncpg", _FakePg)
    # host 用公网字面量：出站守门会拦私网与不可解析的主机，而这组用例
    # 验的是 pg 写路径的状态串解析，守卫不该抢戏
    ds = DataSource(project_id=1, name="pg", db_type="postgres", host="8.8.8.8",
                    port=5432, database_name="d", username="u",
                    password_enc=encrypt_secret("p"))
    r = await _sr.run_db_write(ds, "UPDATE t SET a=1 WHERE id=1", 5000)
    assert r == {"rows": [], "row_count": 3}
    _FakeConn.status = "OK"
    r = await _sr.run_db_write(ds, "UPDATE t SET a=1", 5000)
    assert r["row_count"] == 0


async def test_write_redis_rejected():
    """redis 无写命令：写执行直接 400。"""
    import pytest as _pytest

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    ds = DataSource(project_id=1, name="r", db_type="redis", host="h",
                    port=6379, database_name="0", username="",
                    password_enc=encrypt_secret(""))
    with _pytest.raises(AppError):
        await _sr.run_db_write(ds, "UPDATE t SET a=1", 5000)


async def test_write_exec_and_count_rejected_on_preset_rows(session):
    """执行期背刺：直接落库的写操作挂预设源 → 试运行与 COUNT 同 400 自建源文案。"""
    from app.models.bank_operation import BankOperation

    _, p = await _seed(session, "wexecpreset")
    async with _client() as c:
        H = _bearer("alice")
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "wxp", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                         headers=H, json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        ds = await _mk_system_ds(session, p.id, pid)
        ds_id = ds.id
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT 1 AS one"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        # 绕过建时校验，直接置写（模拟存量脏数据/竞态），执行期必须拦
        op = await session.get(BankOperation, op_id)
        op.is_write = True
        op.sql_text = "UPDATE t SET a=1"
        await session.commit()
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H)
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=H, json={"op_id": op_id})
    assert r_run.status_code == 400, r_run.text
    assert "写入操作仅允许自建源" in r_run.text
    assert r_count.status_code == 400, r_count.text
    assert "写入操作仅允许自建源" in r_count.text


async def test_bank_op_count_limit_clamp(session, tmp_path):
    """COUNT 钳位：写语句顶层 LIMIT 生效，预览数不超过 LIMIT。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="wclamp.db")
    _, p = await _seed(session, "countclamp")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "钳", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE id>0 LIMIT 2",
                "is_write": True})
        assert r.status_code == 201, r.text
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=H, json={"op_id": r.json()["id"]})
    assert r_count.status_code == 200, r_count.text
    assert r_count.json() == {"count": 2}


async def test_bank_op_count_direct_call(session, tmp_path):
    """COUNT 直调（非 HTTP）：同一读路径的函数级对照。"""
    from app.models.user import User as _User
    from app.routers.bank import OpCountRequest, bank_op_count

    dbf = await _mk_sqlite_file_db(tmp_path, name="wdirect.db")
    u, p = await _seed(session, "countdirect")
    async with _client() as c:
        ds_id = await _mk_sqlite_ds(c, _bearer("alice"), p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "直", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT * FROM t WHERE name != 'zzz'",
            },
        )
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
    user = await session.get(_User, u.id)
    proj = await session.get(Project, p.id)
    out = await bank_op_count(proj, session, OpCountRequest(op_id=op_id), user)
    assert out.count == 3


def test_write_gate_ddl_keyword_with_valid_verb():
    """动词头合法但含裸 DDL 关键字 → 写闸门禁区拒绝。"""
    import pytest as _pt

    from app.services.step_runner import derive_count_sql, validate_write_sql

    with _pt.raises(AppError):
        validate_write_sql("SELECT * FROM t WHERE revoke = 1")
    with _pt.raises(AppError):
        derive_count_sql("INSERT INTO t (a) VALUES (1)")


async def test_write_select_delegates_to_read_path(tmp_path):
    """写执行遇 SELECT → 委托只读路径，结果同形。"""
    import aiosqlite

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    dbf = await _mk_sqlite_file_db(tmp_path, name="wdeleg.db")
    ds = DataSource(project_id=1, name="f", db_type="sqlite", host="localhost",
                    port=None, database_name=dbf, username="",
                    password_enc=encrypt_secret(""))
    r = await _sr.run_db_write(ds, "SELECT * FROM t WHERE name='a'", 5000)
    assert r["row_count"] == 1
    assert r["rows"][0]["name"] == "a"


async def test_write_sqlite_missing_file_masked():
    """sqlite 写路径打不开文件 → 400 脱敏（不泄路径细节）。"""
    import pytest as _pt

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    ds = DataSource(project_id=1, name="f", db_type="sqlite", host="localhost",
                    port=None, database_name="/nonexistent_dir_xyz/w.db",
                    username="", password_enc=encrypt_secret(""))
    with _pt.raises(AppError):
        await _sr.run_db_write(ds, "UPDATE t SET a=1", 5000)


async def test_write_driver_error_branches(monkeypatch):
    """驱动错误分支：连接超时/连接失败脱敏/执行超时一律 400。"""
    import asyncio as _aio
    import sys as _sys

    import pytest as _pt

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    def _ds(dbtype):
        # 同上：host 必须是公网字面量，否则出站守门先拦下，测不到驱动分支
        return DataSource(project_id=1, name="x", db_type=dbtype, host="8.8.8.8",
                          port=1, database_name="d", username="u",
                          password_enc=encrypt_secret("p"))

    class _TimeoutConnect:
        @staticmethod
        async def connect(**kw):
            raise _aio.TimeoutError()

    class _FailConnect:
        @staticmethod
        async def connect(**kw):
            raise RuntimeError("boom")

    class _TimeoutCursor:
        async def execute(self, *a, **k):
            raise _aio.TimeoutError()

    class _TimeoutConn:
        async def cursor(self):
            return _TimeoutCursor()

        def close(self):
            pass

    class _QueryTimeout:
        @staticmethod
        async def connect(**kw):
            return _TimeoutConn()

    monkeypatch.setitem(_sys.modules, "aiomysql", _TimeoutConnect)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("mysql"), "UPDATE t SET a=1", 5000)
    monkeypatch.setitem(_sys.modules, "aiomysql", _FailConnect)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("mysql"), "UPDATE t SET a=1", 5000)
    monkeypatch.setitem(_sys.modules, "aiomysql", _QueryTimeout)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("mysql"), "UPDATE t SET a=1", 5000)

    class _FailCursor:
        async def execute(self, *a, **k):
            raise RuntimeError("deadlock")

    class _FailExecConn:
        async def cursor(self):
            return _FailCursor()

        def close(self):
            pass

    class _FailExec:
        @staticmethod
        async def connect(**kw):
            return _FailExecConn()

    monkeypatch.setitem(_sys.modules, "aiomysql", _FailExec)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("mysql"), "UPDATE t SET a=1", 5000)

    class _AppErrCursor:
        async def execute(self, *a, **k):
            from app.errors import ErrorCode as _EC

            raise AppError(_EC.BAD_REQUEST, "boom-app")

    class _AppErrConn:
        async def cursor(self):
            return _AppErrCursor()

        async def commit(self):
            pass

        def close(self):
            pass

    class _AppErrMysql:
        @staticmethod
        async def connect(**kw):
            return _AppErrConn()

    monkeypatch.setitem(_sys.modules, "aiomysql", _AppErrMysql)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("mysql"), "UPDATE t SET a=1", 5000)

    class _BadCloseConn:
        status = "UPDATE 0"

        async def execute(self, *a, **k):
            return self.status

        async def close(self):
            raise RuntimeError("gone")

    class _BadClosePg:
        @staticmethod
        async def connect(**kw):
            return _BadCloseConn()

    class _BadCloseMysqlConn:
        async def cursor(self):
            class _C:
                async def execute(self, *a, **k):
                    return 0

            return _C()

        async def commit(self):
            pass

        def close(self):
            raise RuntimeError("gone")

    class _BadCloseMysql:
        @staticmethod
        async def connect(**kw):
            return _BadCloseMysqlConn()

    monkeypatch.setitem(_sys.modules, "aiomysql", _BadCloseMysql)
    r = await _sr.run_db_write(_ds("mysql"), "UPDATE t SET a=1", 5000)
    assert r == {"rows": [], "row_count": 0}
    monkeypatch.setitem(_sys.modules, "asyncpg", _BadClosePg)
    r = await _sr.run_db_write(_ds("postgres"), "UPDATE t SET a=1", 5000)
    assert r == {"rows": [], "row_count": 0}

    class _PgTimeoutConn:
        async def execute(self, *a, **k):
            raise _aio.TimeoutError()

        async def close(self):
            pass

    class _PgTimeout:
        @staticmethod
        async def connect(**kw):
            return _PgTimeoutConn()

    class _PgConnTimeout:
        @staticmethod
        async def connect(**kw):
            raise _aio.TimeoutError()

    monkeypatch.setitem(_sys.modules, "asyncpg", _PgConnTimeout)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("postgres"), "UPDATE t SET a=1", 5000)
    monkeypatch.setitem(_sys.modules, "asyncpg", _PgTimeout)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("postgres"), "UPDATE t SET a=1", 5000)

    class _PgFailConnect:
        @staticmethod
        async def connect(**kw):
            raise RuntimeError("refused")

    class _PgFailExecConn:
        async def execute(self, *a, **k):
            raise RuntimeError("syntax")

        async def close(self):
            pass

    class _PgFailExec:
        @staticmethod
        async def connect(**kw):
            return _PgFailExecConn()

    monkeypatch.setitem(_sys.modules, "asyncpg", _PgFailConnect)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("postgres"), "UPDATE t SET a=1", 5000)
    monkeypatch.setitem(_sys.modules, "asyncpg", _PgFailExec)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds("postgres"), "UPDATE t SET a=1", 5000)


async def test_write_pg_missing_driver_and_app_error(monkeypatch):
    """pg 写缺口：驱动缺失 ImportError 分支；连接期 AppError 原样上抛。"""
    import sys as _sys

    import pytest as _pt

    from app.errors import ErrorCode as _EC
    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    def _ds():
        # host 用公网字面量：出站守门会拦私网与不可解析的主机，而这组用例
        # 验的是"驱动分支"，守卫放行后不该抢戏。用字面量也免掉 DNS 解析。
        return DataSource(project_id=1, name="x", db_type="postgres", host="8.8.8.8",
                          port=5432, database_name="d", username="u",
                          password_enc=encrypt_secret("p"))

    monkeypatch.setitem(_sys.modules, "asyncpg", None)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds(), "UPDATE t SET a=1", 5000)

    class _AppErrPg:
        @staticmethod
        async def connect(**kw):
            raise AppError(_EC.BAD_REQUEST, "connect-app")

    monkeypatch.setitem(_sys.modules, "asyncpg", _AppErrPg)
    with _pt.raises(AppError):
        await _sr.run_db_write(_ds(), "UPDATE t SET a=1", 5000)


async def test_write_sqlite_with_binds(tmp_path):
    """sqlite 写绑定分支：占位走驱动转义，影响行数正确。"""
    import aiosqlite

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    dbf = await _mk_sqlite_file_db(tmp_path, name="wbinds.db")
    ds = DataSource(project_id=1, name="f", db_type="sqlite", host="localhost",
                    port=None, database_name=dbf, username="",
                    password_enc=encrypt_secret(""))
    r = await _sr.run_db_write(
        ds, "UPDATE t SET name=:request.query.n WHERE name='a'", 5000,
        {"query": {"n": "q"}, "headers": {}, "body": None,
         "path": "/", "method": "GET"})
    assert r == {"rows": [], "row_count": 1}
    async with aiosqlite.connect(dbf) as db:
        n = (await (await db.execute(
            "SELECT COUNT(*) FROM t WHERE name='q'")).fetchone())[0]
    assert n == 1


async def test_write_sqlite_timeout_masked(monkeypatch):
    """sqlite 写超时分支：执行挂起按超时 400，不泄驱动细节。"""
    import asyncio as _aio
    import sys as _sys

    import pytest as _pt

    from app.models.data_source import DataSource
    from app.services import step_runner as _sr
    from app.services.secret_box import encrypt_secret

    class _HangDB:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *a, **k):
            raise _aio.TimeoutError()

    class _FakeLite:
        Row = object

        @staticmethod
        def connect(*a, **k):
            return _HangDB()

    monkeypatch.setitem(_sys.modules, "aiosqlite", _FakeLite)
    ds = DataSource(project_id=1, name="f", db_type="sqlite", host="localhost",
                    port=None, database_name="/tmp/wtimeout.db", username="",
                    password_enc=encrypt_secret(""))
    with _pt.raises(AppError):
        await _sr.run_db_write(ds, "UPDATE t SET a=1", 5000)


async def test_write_switch_null_rejected_400(session, tmp_path):
    """开关显式 null：更新直接 400，不落非空列（防 500 逃逸）。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="wnull.db")
    _, p = await _seed(session, "wnull")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "空", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT * FROM t"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_null = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=H, json={"is_write": None})
    assert r_null.status_code == 400, r_null.text
    assert "true" in r_null.text


async def _mk_follow_read_op(c, session, H, project_id, preset_name,
                          sql="SELECT 1 AS one"):
    """建预设 → 项目授权 → 跟随源 → 只读操作，返回 op_id 与 preset_id。

    sql 可覆盖，用于造"授权门之前就该 bail、根本轮不到碰 SQL"的操作
    （如带 :request.* 占位的读操作，见 test_count_preview_guards_precede_placeholder_400）。
    """
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": preset_name, "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": ":memory:", "username": "-"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                     headers=H, json={"project_ids": [project_id]})
    assert r.status_code == 201, r.text
    ds = await _mk_system_ds(session, project_id, pid)
    ds_id = ds.id
    r = await c.post(
        f"/api/v1/projects/{project_id}/bank-operations", headers=H, json={
            "name": "读", "op_type": "db_query", "datasource_id": ds_id,
            "sql_text": sql})
    assert r.status_code == 201, r.text
    return r.json()["id"], pid


async def test_bank_op_count_member_without_user_grant_allowed(session):
    """行数预览：**无个人授权的普通成员照样放行**（用户规则 2026-09-30）。

    改的是闸的**位置**，不是把闸拆没了：调用/试运行对所有人开放，所以个人级
    这道对调用方不增加任何保护。这里从"403 需要个人授权"翻成"200 出数"，
    是这次规则的正面断言；项目级那一道由
    `test_bank_op_count_project_grant_disabled_403` 单独钉住。
    """
    from app.models.project import ProjectMember
    from app.models.user import User
    from app.security import hash_password as _hp

    _, p = await _seed(session, "count403")
    async with _client() as c:
        H = _bearer("alice")
        bob = User(username="bob403", password_hash=_hp("p"), is_admin=False)
        session.add(bob)
        await session.commit()
        session.add(ProjectMember(
            project_id=p.id, user_id=bob.id, role="member"))
        await session.commit()
        op_id, _ = await _mk_follow_read_op(c, session, H, p.id, "c403")
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("bob403"),
            json={"op_id": op_id})
    assert r_count.status_code == 200, r_count.text
    assert r_count.json()["count"] == 1, r_count.text
    # 落实"个人级不参与调用链"：把 bob 的个人授权行补上也不改变任何东西，
    # 反过来撤掉也不会让这条变红 —— 调用侧根本不看它。
    assert "个人授权" not in r_count.text


async def test_bank_op_count_project_grant_disabled_403(session):
    """项目级那一道**仍在**调用链上：项目授权被停用 → 403（非 400/404）。"""
    from app.models.preset_grant import DataSourcePresetGrant
    from app.models.project import ProjectMember
    from app.models.user import User
    from app.security import hash_password as _hp
    from sqlalchemy import select

    _, p = await _seed(session, "countoff")
    async with _client() as c:
        H = _bearer("alice")
        bob = User(username="boboff", password_hash=_hp("p"), is_admin=False)
        session.add(bob)
        await session.commit()
        session.add(ProjectMember(
            project_id=p.id, user_id=bob.id, role="member"))
        await session.commit()
        op_id, pid = await _mk_follow_read_op(c, session, H, p.id, "coff")
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p.id))).scalar_one()
        g.is_enabled = False          # ← 只停**项目级**，个人级不动
        await session.commit()
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("boboff"),
            json={"op_id": op_id})
    assert r_count.status_code == 403, r_count.text
    assert "未授权或已禁用" in r_count.text, r_count.text
    # 点名是项目级那道，别和个人授权混为一谈
    assert "个人授权" not in r_count.text, r_count.text


async def test_bank_op_count_preset_disabled_403(session):
    """COUNT 授权门：预设禁用后跟随源预览 → 403（门全分支覆盖）。"""
    _, p = await _seed(session, "countdis")
    async with _client() as c:
        H = _bearer("alice")
        op_id, pid = await _mk_follow_read_op(c, session, H, p.id, "cdis")
        r = await c.put(f"/api/v1/datasource-presets/{pid}",
                        headers=H, json={"is_enabled": False})
        assert r.status_code == 200, r.text
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=H, json={"op_id": op_id})
    assert r_count.status_code == 403, r_count.text
    assert "未授权或已禁用" in r_count.text


async def test_write_switch_null_on_create_rejected_400(session, tmp_path):
    """创建显式 null：直接 400（与更新路径同文案），不落非空列。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="wnullc.db")
    _, p = await _seed(session, "wnullc")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "空建", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT * FROM t", "is_write": None})
    assert r.status_code == 400, r.text
    assert "true" in r.text


async def test_bank_variable_read_exposes_source_and_updated_at(session):
    """VariableRead 暴露 source/updated_at（全局变量页来源/更新时间列的数据源）。"""
    from app.models.bank_variable import SOURCE_AUTO, BankVariable

    _, p = await _seed(session, "varsrc")
    async with _client() as c:
        H = _bearer("alice")
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=H,
            json={"name": "tk", "value": "secretvalue123"},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["source"] == "手动", body
        assert body["updated_at"], "更新时间不得为空"
        # 模拟 2026-10-12 之前的存量行：source 存的是操作名（读取层应归一成
        # 「自动写入」，这正是 normalize_source 存在的理由）
        row = (await session.execute(
            select(BankVariable).where(BankVariable.id == body["id"])
        )).scalar_one()
        row.source = "查用户"
        await session.commit()
        for qs in ("", "?masked=true"):
            rl = await c.get(
                f"/api/v1/projects/{p.id}/bank-variables{qs}",
                headers=H,
            )
            assert rl.status_code == 200, rl.text
            got = {v["name"]: v for v in rl.json()["items"]}
            assert got["tk"]["source"] == SOURCE_AUTO, rl.text
            assert got["tk"]["updated_at"], "更新时间不得为空"
        # 掩码只改写 value，不碰来源字段
        rm = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?masked=true", headers=H)
        gotm = {v["name"]: v for v in rm.json()["items"]}
        assert gotm["tk"]["value"] == "sec***", rm.text
        assert gotm["tk"]["source"] == SOURCE_AUTO, rm.text


# ---------------------------------------------------------------------------
# 行数预览 × :request.* 绑定（2026-09-27 遗留缺陷 5）
#
# 红框（行数预览）是防误删的最后一道闸，而"按用户传来的参数筛选"这种形态
# 恰恰是预览唯一失效的形态：count 预览调 run_db_query 时不传 binds，
# 占位符原样送进驱动，数据库报未绑定参数 → 预览 500。
# ---------------------------------------------------------------------------


async def test_write_count_preview_with_request_bind(session, tmp_path):
    """写入操作 + :request.query 绑定的行数预览必须真的数出影响行数。"""
    import aiosqlite

    dbf = await _mk_sqlite_file_db(tmp_path, name="wbind.db")
    _, p = await _seed(session, "countbind")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "参数化写", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name = :request.query.name",
                "is_write": True})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"name": "b"}, "headers": {},
                                  "path": "/p", "method": "GET"}})
    assert r_count.status_code == 200, r_count.text
    # 断言"拿到的是真实影响行数"（只有 b 一行命中），不是"没报错"
    assert r_count.json() == {"count": 1}
    # 预览只读不改库：name='z' 一行都没落下
    async with aiosqlite.connect(dbf) as db:
        names = [row[0] for row in (await (await db.execute(
            "SELECT name FROM t ORDER BY id")).fetchall())]
    assert names == ["a", "b", "c"], names


async def test_read_count_preview_with_request_bind(session, tmp_path):
    """只读分支同样吃绑定：SELECT + :request.query 预览按参数筛出的真实行数。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="rbind.db")
    _, p = await _seed(session, "countrbind")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "参数化读", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :request.query.name"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        # 同一个操作、两个不同参数 → 两个不同的真实行数（证明值真的绑进去了）
        r_b = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"name": "b"}, "method": "GET"}})
        r_z = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"name": "zzz"}, "method": "GET"}})
    assert r_b.status_code == 200, r_b.text
    assert r_b.json() == {"count": 1}
    assert r_z.status_code == 200, r_z.text
    assert r_z.json() == {"count": 0}


async def test_count_preview_bind_without_ctx_400(session, tmp_path):
    """含绑定占位却没给请求上下文 → 400 可操作文案，不得 500「查询执行失败」。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="noctx.db")
    _, p = await _seed(session, "countnoctx")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "无上下文", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "DELETE FROM t WHERE name = :request.query.name",
                "is_write": True})
        assert r.status_code == 201, r.text
        write_op = r.json()["id"]
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读无上下文", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :request.query.name"})
        assert r.status_code == 201, r.text
        read_op = r.json()["id"]
        # 两条分支都给明确的 400
        r_w = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": write_op})
        r_r = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": read_op})
    for rr in (r_w, r_r):
        assert rr.status_code == 400, rr.text
        assert "绑定" in rr.text and "上下文" in rr.text, rr.text
        assert "查询执行失败" not in rr.text, rr.text


async def test_count_preview_bind_escaped_and_gate_intact(session, tmp_path):
    """占位名含写关键字不被误杀；绑定值走驱动转义，注入串换不出额外行。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="gatebind.db")
    _, p = await _seed(session, "countgate")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "关键字占位", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :request.query.delete"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        # 占位名 delete 含写关键字：闸门先剥离占位，仍放行
        r_ok = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"delete": "b"}, "method": "GET"}})
        # 注入串必须被转义成"一个字面量"，不得把 3 行全捞出来
        r_inj = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"delete": "b' OR '1'='1"},
                                  "method": "GET"}})
        # ctx 里缺该占位 → 400「缺失或非标量」，不是 500
        r_miss = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"other": "b"}, "method": "GET"}})
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json() == {"count": 1}
    assert r_inj.status_code == 200, r_inj.text
    assert r_inj.json() == {"count": 0}
    assert r_miss.status_code == 400, r_miss.text
    assert "缺失或非标量" in r_miss.text, r_miss.text


async def test_count_preview_response_placeholder_400(session, tmp_path):
    """:response.* 占位在预览期没有可绑的响应 → 明确 400，不 500。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="resp.db")
    _, p = await _seed(session, "countresp")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "响应占位", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :response.body.name"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": op_id,
                  "request_ctx": {"query": {"name": "b"}, "method": "GET"}})
    assert r_count.status_code == 400, r_count.text
    assert "查询执行失败" not in r_count.text, r_count.text
    # 文案必须点名具体占位：否则这个 400 可能来自别的原因（如被写闸门先拦），
    # 用例仍绿，缺的却是"缺哪个占位"这个信息
    assert "response.body.name" in r_count.text, r_count.text


async def test_count_preview_guards_precede_placeholder_400(session):
    """次序保证：授权 403 / 写守卫 400 必须先于占位 400 触发。

    守卫生效前就把"这条 SQL 缺 :request.query.x"回给调用方，等于给未授权
    的人泄露操作内容；守卫之后才谈占位。这条次序一被上移，本用例立刻变红。
    两条路径都在碰数据库之前 bail，所以不需要真实 sqlite 文件。

    2026-09-30：授权闸拆成项目级/个人级后，**项目级**那一道仍在调用链上，
    所以这里用「停用项目授权」当未授权调用方（个人级已不再参与调用链，
    拿 bob 无个人授权当"未授权"会得到 200）。
    """
    from app.models.bank_operation import BankOperation
    from app.models.preset_grant import DataSourcePresetGrant
    from app.models.project import ProjectMember
    from app.models.user import User
    from app.security import hash_password as _hp

    _, p = await _seed(session, "countord")
    async with _client() as c:
        H = _bearer("alice")
        # ---- 1) 项目授权被停用 + 参数化只读 op → 403，文案不得提占位 ----
        op_id, pid = await _mk_follow_read_op(
            c, session, H, p.id, "cord",
            sql="SELECT 1 AS one WHERE one = :request.query.id")
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p.id))).scalar_one()
        g.is_enabled = False
        bob = User(username="bobord", password_hash=_hp("p"), is_admin=False)
        session.add(bob)
        await session.commit()
        session.add(ProjectMember(
            project_id=p.id, user_id=bob.id, role="member"))
        await session.commit()
        r_403 = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=_bearer("bobord"), json={"op_id": op_id})
        # ---- 2) 预设源写操作 + 参数化 SQL → 400 写入操作仅允许自建源 ----
        # is_write 配预设源在**建/改**时就被拒（既存用例覆盖），所以这里按
        # 存量脏数据处理：先建只读操作，再直接改库翻 is_write + 参数化 SQL。
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "cordw", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                         headers=H, json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        ds = await _mk_system_ds(session, p.id, pid)
        ds_id = ds.id
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "参数化写预设", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT 1 AS one WHERE one = :request.query.id"})
        assert r.status_code == 201, r.text
        dirty_op_id = r.json()["id"]
        dirty = await session.get(BankOperation, dirty_op_id)
        dirty.is_write = True
        dirty.sql_text = "DELETE FROM t WHERE name = :request.query.name"
        await session.commit()
        r_write_guard = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count",
            headers=H, json={"op_id": dirty_op_id})
    assert r_403.status_code == 403, r_403.text
    assert "未授权或已禁用" in r_403.text, r_403.text
    assert "占位" not in r_403.text and "request_ctx" not in r_403.text, r_403.text
    assert r_write_guard.status_code == 400, r_write_guard.text
    assert "写入操作仅允许自建源" in r_write_guard.text, r_write_guard.text
    assert "占位" not in r_write_guard.text, r_write_guard.text


# ---------------------------------------------------------------------------
# 试运行 × :request.* 绑定（2026-09-27 遗留缺陷：run 端从来没有 body）
#
# count 端接了 request_ctx，run 端至今没有 body、也不传 binds —— 于是
# "按用户传来的参数筛选"这种形态恰恰是唯一没法试运行的：红框预览 400、
# 执行也 400，而界面里没有一处能填参数。本节钉住 run 端与 count 端的
# 对称性：同一份 ctx、同样真的绑上、同样的 400 文案、同样的守卫次序。
# ---------------------------------------------------------------------------


async def test_run_write_op_with_request_ctx_binds_and_commits(session, tmp_path):
    """参数化写入 + request_ctx：试运行真绑参数、真落库，且只落该参数那一行。"""
    import aiosqlite

    dbf = await _mk_sqlite_file_db(tmp_path, name="runbind.db")
    _, p = await _seed(session, "runbind")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "参数化写", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name = :request.query.name",
                "is_write": True})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"query": {"name": "b"}, "headers": {},
                                  "path": "/p", "method": "GET"}})
    assert r_run.status_code == 200, r_run.text
    # 断言"绑上了"而不是"没报错"：只该命中 name='b' 那一行，不是全表 3 行
    assert r_run.json()["result"]["row_count"] == 1, r_run.text
    async with aiosqlite.connect(dbf) as db:
        names = [row[0] for row in (await (await db.execute(
            "SELECT name FROM t ORDER BY id")).fetchall())]
    assert names == ["a", "z", "c"], names


async def test_run_read_op_with_request_ctx_binds(session, tmp_path):
    """只读分支同样吃 ctx：两个参数 → 两组不同的真实行（证明值真绑进去了）。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="runrbind.db")
    _, p = await _seed(session, "runrbind")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "参数化读", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :request.query.name"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_b = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"query": {"name": "b"}, "method": "GET"}})
        r_z = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"query": {"name": "zzz"}, "method": "GET"}})
    assert r_b.status_code == 200, r_b.text
    assert r_b.json()["result"]["row_count"] == 1, r_b.text
    assert r_z.status_code == 200, r_z.text
    assert r_z.json()["result"]["row_count"] == 0, r_z.text


async def test_run_placeholder_400_identical_to_count(session, tmp_path):
    """缺 ctx 时 run 与 count 说法逐字一致，且点名缺哪个占位。

    同一句 SQL 先过红框预览再执行：两端说辞一旦漂移，用户会以为红框里的
    行数结论不适用于执行。逐字相等这条断言就是防漂移的钉子。
    缺省 body / 空 body / 空 request_ctx / 空对象 ctx 四种形态都必须 400
    （前两者是"老调用方不带 body"，不能被当成放行）。
    """
    dbf = await _mk_sqlite_file_db(tmp_path, name="runnoctx.db")
    _, p = await _seed(session, "runnoctx")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "写无上下文", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "DELETE FROM t WHERE name = :request.query.name",
                "is_write": True})
        assert r.status_code == 201, r.text
        write_op = r.json()["id"]
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读无上下文", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :request.query.name"})
        assert r.status_code == 201, r.text
        read_op = r.json()["id"]
        results = {}
        for op in (write_op, read_op):
            # 老调用方形态：完全不带 body
            no_body = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/{op}/run", headers=H)
            empty_body = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/{op}/run",
                headers=H, json={})
            null_ctx = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/{op}/run",
                headers=H, json={"request_ctx": None})
            empty_ctx = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/{op}/run",
                headers=H, json={"request_ctx": {}})
            r_count = await c.post(
                f"/api/v1/projects/{p.id}/bank-op-count",
                headers=H, json={"op_id": op})
            results[op] = (no_body, empty_body, null_ctx, empty_ctx, r_count)
    for op, (no_body, empty_body, null_ctx, empty_ctx, r_count) in results.items():
        for rr in (no_body, empty_body, null_ctx, empty_ctx, r_count):
            assert rr.status_code == 400, (op, rr.text)
            # 不得退化成 500「执行失败」——那正是本缺陷最初的样子
            assert "执行失败" not in rr.text and "查询执行失败" not in rr.text, rr.text
            assert ":request.query.name" in rr.json()["message"], rr.text
        # 逐字一致：run（任一缺省形态）与 count 说同一句话
        assert no_body.json()["message"] == r_count.json()["message"], (
            op, no_body.json()["message"], r_count.json()["message"])
        for rr in (empty_body, null_ctx, empty_ctx):
            assert rr.json()["message"] == r_count.json()["message"], rr.text


async def test_run_guards_precede_placeholder_400(session):
    """次序保证（run 端同 count 端）：授权 403 / 写守卫 400 先于占位 400。

    守卫之前就把"这条 SQL 缺 :request.query.x"回给调用方，等于给未授权的人
    泄露操作内容。占位检查一旦被上移到守卫之前，本用例立刻变红。
    两条路径都在碰数据库之前 bail，所以不需要真实 sqlite 文件。

    2026-09-30：同 count 端，未授权调用方改用「停用项目授权」——个人级已不
    参与调用链（用户规则：调用所有人都可以调）。
    """
    from app.models.bank_operation import BankOperation
    from app.models.preset_grant import DataSourcePresetGrant
    from app.models.project import ProjectMember
    from app.models.user import User
    from app.security import hash_password as _hp

    _, p = await _seed(session, "runord")
    async with _client() as c:
        H = _bearer("alice")
        # ---- 1) 项目授权被停用 + 参数化只读 op → 403，文案不得提占位 ----
        op_id, pid = await _mk_follow_read_op(
            c, session, H, p.id, "runord",
            sql="SELECT 1 AS one WHERE one = :request.query.id")
        g = (await session.execute(
            select(DataSourcePresetGrant).where(
                DataSourcePresetGrant.preset_id == pid,
                DataSourcePresetGrant.project_id == p.id))).scalar_one()
        g.is_enabled = False
        bob = User(username="bobrun", password_hash=_hp("p"), is_admin=False)
        session.add(bob)
        await session.commit()
        session.add(ProjectMember(
            project_id=p.id, user_id=bob.id, role="member"))
        await session.commit()
        r_403 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=_bearer("bobrun"))
        # ---- 2) 预设源写操作 + 参数化 SQL → 400 写入操作仅允许自建源 ----
        # is_write 配预设源在**建/改**时就被拒，故按存量脏数据处理
        r = await c.post("/api/v1/datasource-presets", headers=H, json={
            "name": "runordw", "db_type": "sqlite", "host": "127.0.0.1",
            "database_name": ":memory:", "username": "-"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        r = await c.post(f"/api/v1/datasource-presets/{pid}/grants",
                         headers=H, json={"project_ids": [p.id]})
        assert r.status_code == 201, r.text
        ds = await _mk_system_ds(session, p.id, pid)
        ds_id = ds.id
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "参数化写预设", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT 1 AS one WHERE one = :request.query.id"})
        assert r.status_code == 201, r.text
        dirty_op_id = r.json()["id"]
        dirty = await session.get(BankOperation, dirty_op_id)
        dirty.is_write = True
        dirty.sql_text = "DELETE FROM t WHERE name = :request.query.name"
        await session.commit()
        r_write_guard = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{dirty_op_id}/run",
            headers=H)
    assert r_403.status_code == 403, r_403.text
    assert "未授权或已禁用" in r_403.text, r_403.text
    assert "占位" not in r_403.text and "request_ctx" not in r_403.text, r_403.text
    assert r_write_guard.status_code == 400, r_write_guard.text
    assert "写入操作仅允许自建源" in r_write_guard.text, r_write_guard.text
    assert "占位" not in r_write_guard.text, r_write_guard.text


async def test_run_without_body_unchanged_for_plain_sql(session, tmp_path):
    """可选 body 的兼容性：不带 body 的老调用方（无占位 SQL）行为与 HEAD 一致。"""
    import aiosqlite

    dbf = await _mk_sqlite_file_db(tmp_path, name="runplain.db")
    _, p = await _seed(session, "runplain")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "普通写", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name='a'",
                "is_write": True,
                "capture_rules": [{"var": "hit", "path": "$.row_count"}]})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H)
    assert r_run.status_code == 200, r_run.text
    assert r_run.json()["result"]["row_count"] == 1, r_run.text
    # 捕获规则照旧工作（body 改成可选后没把 capture 链路碰坏）
    assert r_run.json()["capture"] == {"hit": 1}, r_run.text
    async with aiosqlite.connect(dbf) as db:
        n = (await (await db.execute(
            "SELECT COUNT(*) FROM t WHERE name='z'")).fetchone())[0]
    assert n == 1


async def test_run_ctx_value_escaped_not_injected(session, tmp_path):
    """ctx 值走驱动转义：注入串换不出额外行（run 端同样不许拼进 SQL）。"""
    dbf = await _mk_sqlite_file_db(tmp_path, name="runinj.db")
    _, p = await _seed(session, "runinj")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "注入串", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "UPDATE t SET name='z' WHERE name = :request.query.name",
                "is_write": True})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_inj = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"query": {"name": "a' OR '1'='1"},
                                  "method": "GET"}})
        # ctx 形状非法（query 不是 dict）：400 而不是 500
        r_bad = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"query": {"name": {"nested": 1}}}})
    assert r_inj.status_code == 200, r_inj.text
    # 3 行都必须没被改：注入串被转义成一个字面量，匹配不到任何行
    assert r_inj.json()["result"]["row_count"] == 0, r_inj.text
    assert r_bad.status_code == 400, r_bad.text
    assert "非标量" in r_bad.json()["message"], r_bad.text


async def test_run_response_placeholder_bound_or_400(session, tmp_path):
    """:response.* 占位：ctx 里给了就绑，没给就点名 400，不 500。

    试运行没有真实 HTTP 请求/响应，所以 :response.* 的值只能由调用方在
    request_ctx.response 里显式给出——这正是前端那个 JSON 输入框的用途之一。
    """
    dbf = await _mk_sqlite_file_db(tmp_path, name="runresp.db")
    _, p = await _seed(session, "runresp")
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "响应占位", "op_type": "db_query",
                "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE name = :response.body.name"})
        assert r.status_code == 201, r.text
        op_id = r.json()["id"]
        r_only_req = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"query": {"name": "b"}, "method": "GET"}})
        r_ok = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run", headers=H,
            json={"request_ctx": {"response": {"body": {"name": "b"}}}})
    assert r_only_req.status_code == 400, r_only_req.text
    assert "response.body.name" in r_only_req.json()["message"], r_only_req.text
    assert "执行失败" not in r_only_req.text, r_only_req.text
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["result"]["row_count"] == 1, r_ok.text


# ---------------------------------------------------------------------------
# 全局变量列表：服务端筛选 + 分页（2026-10-10，规格 §5.1）
#
# 响应形状从 `list[VariableRead]` 换成 `VariablePage{items,total}`。下面 10 条
# 与规格 §5.1 一一对应，每条都标了「反向改动会让它变红」—— 没有判别力的断言
# 在本仓被反复点名为「看起来在验某条不变量、实际什么都没验」。
# ---------------------------------------------------------------------------

_VAR_URL = "/api/v1/projects/{pid}/bank-variables"


async def _seed_vars(c: AsyncClient, pid: int, names: list[str]) -> list[dict]:
    """按 `names` 顺序建变量，返回建完后的列表（顺序即 id 升序）。"""
    out = []
    for n in names:
        r = await c.post(
            f"/api/v1/projects/{pid}/bank-variables",
            headers=_bearer("alice"),
            json={"name": n, "value": f"v-{n}"},
        )
        assert r.status_code == 201, r.text
        out.append(r.json())
    return out


# 1


@pytest.mark.asyncio
async def test_list_variables_returns_envelope_not_bare_array(session):
    """#1 响应是 `{items,total}` 信封，**不是**裸数组。

    破坏性变更守门：改回 `list[VariableRead]` 时前端 `rows.value = data.data`
    拿到的是对象、表格整个空掉且**不报错**（`for...of` 迭代对象得空数组）。
    这里钉住两个键都在，且 items 仍是 VariableRead 的形状。
    """
    _, p = await _seed(session, "varenv")
    async with _client() as c:
        await _seed_vars(c, p.id, ["tk"])
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, dict), f"信封应是对象，实得 {type(body).__name__}"
    assert set(body) == {"items", "total"}, body
    assert isinstance(body["items"], list), body
    assert isinstance(body["total"], int), body
    # items 里仍是一条 VariableRead（字段没被信封层吃掉）
    assert {"id", "name", "value", "source", "updated_at"} <= set(body["items"][0])


# 2


@pytest.mark.asyncio
async def test_list_variables_default_page_size_20_and_total_is_full_count(session):
    """#2 默认 20 条/页，且不带筛选时 `total` 是**全量**数（不是当页条数）。

    判别力来自两个数不同：建 25 条 → items 必须**恰好** 20 条、total 必须是 25。
    一个「total 写成 len(items)」的改动会让 total=20 而红。
    ⚠ 不能用「items 长度 < 建的数量」这种弱判据：那条被
    「page_size 默认值被改成 5」骗得过（本项目反复吃过的亏）。
    """
    _, p = await _seed(session, "varpage")
    async with _client() as c:
        await _seed_vars(c, p.id, [f"v{i:02d}" for i in range(25)])
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 25, f"total 应是未分页的全量 25，实得 {body['total']}"
    assert len(body["items"]) == 20, (
        f"默认每页必须 20 条，实得 {len(body['items'])} —— "
        "改动 page_size 默认值会让它红"
    )


# 3


@pytest.mark.asyncio
async def test_list_variables_keyword_matches_name_substring(session):
    """#3 keyword 命中**变量名里含该子串**的条目，且只命中它们。

    刻意搜中间子串（`base`）而不是全名：搜全名时「等于匹配」与「包含匹配」
    观察到的结果完全一样，这条用例就白写了。
    """
    _, p = await _seed(session, "varkw")
    async with _client() as c:
        await _seed_vars(c, p.id, ["api_base_url", "web_base_url", "db_host"])
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables?keyword=base",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2, body
    assert {v["name"] for v in body["items"]} == {"api_base_url", "web_base_url"}


# 4


@pytest.mark.asyncio
async def test_list_variables_keyword_no_match_is_empty_not_everything(session):
    """#4 无命中 → `items=[]` **且 `total=0`**：不是 404，也不是把全量吐回来。

    `total` 这半边才是判别力所在：只断言 `items == []` 的话，一个
    「total 恒等于项目全量数」的改动照样绿 —— 而那正是前端分页器被喂
    「共 25 条」却显示空列表的形态（规格 §3.1 说的「翻页漏项」）。
    """
    _, p = await _seed(session, "varnone")
    async with _client() as c:
        await _seed_vars(c, p.id, ["alpha", "beta"])
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables?keyword=zzzz",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == [], f"无命中不该返回条目：{body}"
    assert body["total"] == 0, f"无命中时 total 必须为 0，实得 {body['total']}"


# 5


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_page", ["0", "-1", "-999"])
async def test_list_variables_page_below_one_is_422(session, bad_page):
    """#5 `page=0` / `page=-1` → **422**，不是静默回第一页。

    反向改动（`max(page-1, 0)`）会让这里全绿通过 200 —— 那正是「答非所问」：
    用户问第 0 页，系统回第 1 页，他以为翻页坏了。

    ⚠ 断言必须写 `422`：写成「不是 500」的话，一个把页码原样送进 SQL 的
    改动也可能通过 —— 400/404 都得排除掉。
    """
    _, p = await _seed(session, "varp0")
    async with _client() as c:
        await _seed_vars(c, p.id, ["a"])
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables?page={bad_page}",
                        headers=_bearer("alice"))
    assert r.status_code == 422, (
        f"page={bad_page} 应 422，实得 {r.status_code}；"
        f"200 说明被静默夹成第一页，500 说明 offset 越界成了未捕获异常"
    )


# 6


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_page", ["1000001", "92233720368547760", str(2**64)])
async def test_list_variables_page_over_max_is_422_not_500(session, bad_page):
    """#6 `page` 超 `MAX_PAGE` → **422**，不是 500。

    ⚠ `MAX_PAGE = 1_000_000`，所以**刚好**用 `page=10**7` 抓 `le=MAX_PAGE`。
    而 `page=2**64` 是另一个量级：它抓的是 offset 是否过了 `page_offset()`
    的夹逼（`(page-1)*page_size` 越过 MySQL `LIMIT` offset 的无符号上界
    `2**64-1` → 1064 语法错 → 未捕获 → 500）。**两个数守的是两道不同的防线**，
    少一个就有一层没人守 —— 见 `app/utils/pagination.py` 的模块 docstring。
    """
    _, p = await _seed(session, "varpmax")
    async with _client() as c:
        await _seed_vars(c, p.id, ["a"])
        r = await c.get(f"/api/v1/projects/{p.id}/bank-variables?page={bad_page}",
                        headers=_bearer("alice"))
    assert r.status_code == 422, (
        f"page={bad_page} 应 422（入参上界拦下），实得 {r.status_code}；"
        f"500 说明 offset 越界成了未捕获异常"
    )
    assert "detail" in r.json(), r.text


# 7


@pytest.mark.asyncio
async def test_list_variables_page_size_over_200_is_422(session):
    """#7 `page_size=201` → 422（`le=200` 是接口契约的一部分）。

    `le=200` 由本端点自己负责，不由 `pagination.py` 替它决定 ——
    那个模块的 docstring 明确写了它只管 offset 不管 limit。
    反向改动（去掉 `le=200`）会让这条变红。
    """
    _, p = await _seed(session, "varpsize")
    async with _client() as c:
        await _seed_vars(c, p.id, ["a"])
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?page_size=201",
            headers=_bearer("alice"))
    assert r.status_code == 422, (
        f"page_size=201 应 422，实得 {r.status_code} —— 上界被摘掉了")


# 8


@pytest.mark.asyncio
@pytest.mark.parametrize("wild,decoded", [("%25", "%"), ("_", "_")])
async def test_list_variables_keyword_like_wildcards_are_literal(session, wild, decoded):
    """#8 keyword 里的 `%` / `_` 按**字面量**匹配，不命中全部。

    这是本组判别力最强的一条：未转义时 `keyword=%` 展开成 `LIKE '%%%'` =
    匹配全部行（2 条全中），转义后是 0 条。**项目里建了变量而返回空**，
    正是用户搜了「%」却以为「没有叫 % 的变量」时该看到的。

    ⚠ URL 里 `%` 要写成 `%25`，而 httpx **不会**自动编码 query 里的 `%`
    （实测：传 `keyword=%25` 时 MySQL 收到的是 `%`）。这里显式写 `%25`，
    不是笔误 —— 直接写 `%` 会被 httpx 当成非法转义序列。
    `_` 那条不需编码，直接原样传。
    """
    _, p = await _seed(session, "varlike")
    async with _client() as c:
        await _seed_vars(c, p.id, ["alpha", "beta"])
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?keyword={wild}",
            headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == [], (
        f"keyword={decoded!r}（通配符）返回了 {len(body['items'])} 条："
        f"{[v['name'] for v in body['items']]} —— LIKE 未转义"
    )
    assert body["total"] == 0, body


# 8b：反向对照，证明上面那条不是「项目本来就没数据 / 参数没送到」而恒绿


@pytest.mark.asyncio
async def test_list_variables_keyword_matching_literal_underscore_hits(session):
    """对照组：变量名白名单 `^[a-zA-Z_][a-zA-Z0-9_]*$` **允许** `_`，
    所以「确实存在名字里带下划线的变量」是能构造出来的 —— 而它必须能被搜到。

    没有这一条的话，上面那条可能是因为「URL 里根本没把参数送到位」而恒绿
    —— 那正是本仓点名的「判据自己先坏」形态。这里断言同一个 `_` 参数在
    **确实存在**字面 `_` 的行时只返回那一条（未转义时会返回全部），
    于是这条同时证明：转义没把通配符当字面量（#8），也没把字面量当通配符（本条）。

    ⚠ `%` 没法做这个对照：`VariableBase.name` 的白名单**不接受** `%`
    （实测 POST `name="rate%_x"` → 422 `string_pattern_mismatch`），
    所以「存在名字里带 % 的变量」这个状态不可达，硬造会得到一条恒绿用例。
    宁可只留 `_` 这一半并在注释里写明为什么没有 `%` 那一半。
    """
    _, p = await _seed(session, "varlike2")
    async with _client() as c:
        await _seed_vars(c, p.id, ["a_b", "ab", "cd"])
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?keyword=_",
            headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, (
        f"keyword='_'（转义后是字面量）应只命中 a_b 一条，实得 {body['total']} 条 —— "
        f"{[v['name'] for v in body['items']]}；3 条说明 LIKE 未转义"
    )
    assert [v["name"] for v in body["items"]] == ["a_b"], body


# 9


@pytest.mark.asyncio
async def test_list_variables_masked_composes_with_pagination(session):
    """#9 `masked=true` 与分页**叠加**仍生效。

    掩码口径照旧复用 `mask_step_value`（前 3 字符 + `***`，短值全掩码），
    断言语义的深度不因加了分页而放松：既验掩码值，也验**跨页**都掩码
    （只验第 1 页的话，「掩码只作用于当页」的改动能混过去）。
    """
    _, p = await _seed(session, "varmask")
    async with _client() as c:
        await _seed_vars(c, p.id, [f"k{i}" for i in range(25)])
        r1 = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?masked=true&page=1",
            headers=_bearer("alice"))
        r2 = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?masked=true&page=2",
            headers=_bearer("alice"))
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert len(r1.json()["items"]) == 20, r1.text
    assert len(r2.json()["items"]) == 5, r2.text
    for page_no, r in ((1, r1), (2, r2)):
        body = r.json()
        assert body["total"] == 25, (
            f"第 {page_no} 页 total 应仍是筛选后的全量 25，实得 {body['total']}")
        for v in body["items"]:
            # 掩码口径复用 mask_step_value：值 "v-kNN" → 前 3 字符 "v-k" + "***"
            assert v["value"] == "v-k***", (
                f"第 {page_no} 页 {v['name']} 未被掩码：{v['value']!r}")
            # 掩码不许动其他字段（与 test_bank_variable_read_exposes_source 一致）
            assert v["source"] and v["updated_at"], v


# 10


@pytest.mark.asyncio
async def test_list_variables_still_ordered_by_id_asc(session):
    """#10 排序仍按 id **升序**（分页下顺序错了就是「翻页时条目在动」）。

    跨页验：第 1 页最后一条的 id 必须小于第 2 页第一条。只验单页升序的话，
    一个「每页各自排序、页间不连续」的改动（典型是加了 id 兜底降序）能混过去。
    """
    _, p = await _seed(session, "varorder")
    async with _client() as c:
        # ⚠️ 名字必须与 id **反序**：原夹具 `v00…v24` 的字典序恰好等于 id 升序，
        # 于是 `ORDER BY name` 能混过「按 id 升序」这条断言 —— 实测删掉 order_by
        # 或改成 order_by(name) 都是 17 passed，零判别力（对抗审计 S1）。
        # 反序后「按 name 排」与「按 id 排」在断言里可区分。
        await _seed_vars(c, p.id, [f"v{24 - i:02d}" for i in range(25)])
        r1 = await c.get(f"/api/v1/projects/{p.id}/bank-variables?page=1",
                         headers=_bearer("alice"))
        r2 = await c.get(f"/api/v1/projects/{p.id}/bank-variables?page=2",
                         headers=_bearer("alice"))
    assert r1.status_code == 200 and r2.status_code == 200
    items1 = r1.json()["items"]
    ids1 = [v["id"] for v in items1]
    ids2 = [v["id"] for v in r2.json()["items"]]
    # 前置自证：第 1 页的**名字**是降序的。只有夹具与排序键反向时，
    # 「按 id 升序」与「按 name 排」才是两个可区分的答案 —— 少了这条，
    # 夹具被改回同序时下面那条断言会静默变成恒真（对抗审计 S1 的根因）。
    names1 = [v["name"] for v in items1]
    assert names1 == sorted(names1, reverse=True), (
        f"前置失效：第 1 页名字不是降序 {names1[:5]}…，"
        "说明夹具与 id 同序，本用例已失去判别力"
    )
    assert ids1 == sorted(ids1), f"第 1 页未按 id 升序：{ids1}"
    assert ids2 == sorted(ids2), f"第 2 页未按 id 升序：{ids2}"
    assert max(ids1) < min(ids2), (
        f"跨页不连续（第 1 页末 {max(ids1)} >= 第 2 页首 {min(ids2)}）—— "
        "翻页时条目会重复或漏掉")


# 附加：page 越界到夹逼区间仍应是合法空页，不是 500
# （`page=MAX_PAGE` 在 le 之内，必须照常 200 —— 只测 422 那一侧的话，
#   一个「所有 page 都 422」的改动也能全绿）


@pytest.mark.asyncio
async def test_list_variables_max_page_still_returns_200(session):
    """反向对照：`page=MAX_PAGE`（上界之内）必须照常 200 + 空 items。

    夹逼 `MAX_OFFSET = MAX_PAGE × 200 = 2e8`，所以任何通过 `le=MAX_PAGE` 的
    请求 offset 都**不会被夹**（夹逼只对「本来就不该到达」的输入生效）。
    """
    from app.utils.pagination import MAX_PAGE

    _, p = await _seed(session, "varmaxpage")
    async with _client() as c:
        await _seed_vars(c, p.id, ["a"])
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables?page={MAX_PAGE}",
            headers=_bearer("alice"))
    assert r.status_code == 200, (
        f"page=MAX_PAGE（合法）应 200，实得 {r.status_code} —— "
        f"上界收得太紧，把正常翻页也堵了")
    body = r.json()
    assert body["items"] == [] and body["total"] == 1, body


# ---------------------------------------------------------------------------
# 0047：正文格式端到端（create → run，假 httpx 抓真实入参）
#
# 为什么要端到端：格式分支散在 schema → 路由 → build_http_body_plan →
# apply_body_kwargs → httpx.request 四层，任何一层漏传都会静默退化成 raw。
# 单测每一层都绿、拼起来仍错，是本仓反复吃过的那类亏（见 run_operation_fields
# 的 docstring）。所以这里假掉最外面那层（httpx.Client），其余全真。
# ---------------------------------------------------------------------------

class _Recorder:
    """假 httpx.Client：记录 request 的入参，回一个可解析的响应。"""

    def __init__(self, *a, **kw):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def request(self, **kw):
        self.calls.append(kw)
        import httpx as _httpx
        return _httpx.Response(
            200, json={"code": 0, "data": {"token": "t"}},
            request=_httpx.Request(kw.get("method", "POST"), kw["url"]))


async def _mk_http_op(session, p, **kw):
    """建一条接口请求操作，返回 op_id。kw 直接进请求体。"""
    # 公网 IP 字面量：example.com 在沙箱里解析到 127.0.0.1，会被 SSRF 闸挡下，
    # 那样测到的就不是格式分支了（与 test_post_steps 的 http 用例同一手法）
    body = {"name": "接口操作", "op_type": "http_request",
            "http_method": "POST", "http_url": "https://93.184.216.34/api"}
    body.update(kw)
    async with _client() as c:
        r = await c.post(f"/api/v1/projects/{p.id}/bank-operations",
                         headers=_bearer("alice"), json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _run_op(p, op_id, monkeypatch):
    """跑一次操作，返回假 httpx 收到的那一次调用入参。"""
    import app.services.step_runner as _sr
    rec = _Recorder()
    monkeypatch.setattr(_sr.httpx, "Client", lambda *a, **kw: rec)
    async with _client() as c:
        r = await c.post(f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
                         headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert len(rec.calls) == 1, f"应只发一次，实际 {len(rec.calls)}"
    return rec.calls[0]


@pytest.mark.parametrize("fmt,extra,expect", [
    # 存量形态：整串 raw，且 Content-Type 由执行端补（改造前什么都不补）
    (None, {"http_body": '{"a":1}'}, {"content": '{"a":1}'}),
    ("raw", {"http_body": '{"a":1}', "http_raw_type": "json"},
     {"content": '{"a":1}', "Content-Type": "application/json"}),
    ("urlencoded", {"http_urlencoded": [{"key": "a", "value": "1"}]},
     {"data": {"a": ["1"]}}),
    ("none", {"http_body": '{"a":1}'}, {}),
])
async def test_run_sends_each_format(session, monkeypatch, fmt, extra, expect):
    """三种「不需要资产」的格式，run 之后 httpx 收到的入参。

    data 是 list of tuple：同名字段不能丢（dict 会静默只剩最后一个）。
    """
    u, p = await _seed(session, "bankfmt")
    op_id = await _mk_http_op(session, p, http_body_format=fmt, **extra)
    call = await _run_op(p, op_id, monkeypatch)
    for k, v in expect.items():
        if k == "Content-Type":
            assert call["headers"].get("Content-Type") == v, call["headers"]
        else:
            assert call.get(k) == v, f"{k}: {call.get(k)!r} != {v!r}"
    # 三种形态互斥：发了 content 就不该有 data/files
    present = [k for k in ("content", "data", "files") if k in call]
    if "content" in expect:
        assert present == ["content"], present
    elif "data" in expect:
        assert present == ["data"], present
    else:
        assert present == [], present


async def test_run_raw_fills_content_type_but_respects_user_header(session, monkeypatch):
    """raw 缺 CT 时补，用户显式写了就照他的。"""
    u, p = await _seed(session, "bankct")
    op_id = await _mk_http_op(session, p, http_body_format="raw",
                              http_body='{"a":1}',
                              http_headers={"Content-Type": "application/vnd.x+json"})
    call = await _run_op(p, op_id, monkeypatch)
    assert call["headers"]["Content-Type"] == "application/vnd.x+json"


async def test_run_form_data_strips_leftover_content_type(session, monkeypatch):
    """用户头里残留的 application/json 必须被剥掉。

    不剥就会盖掉 httpx 自己带的 multipart boundary，服务端收到不可解析的请求。
    """
    u, p = await _seed(session, "bankfd")
    op_id = await _mk_http_op(
        session, p, http_body_format="form_data",
        http_headers={"Content-Type": "application/json"},
        http_form_data=[{"key": "a", "value": "b"}])
    call = await _run_op(p, op_id, monkeypatch)
    assert not any(k.lower() == "content-type" for k in call["headers"]), call["headers"]
    assert call["data"] == {"a": ["b"]}


async def test_run_get_with_form_data_sends_no_body(session, monkeypatch):
    """GET + form-data：body 被抑制，不发空 multipart。"""
    u, p = await _seed(session, "bankget")
    op_id = await _mk_http_op(session, p, http_method="GET",
                              http_body_format="form_data",
                              http_form_data=[{"key": "a", "value": "b"}])
    call = await _run_op(p, op_id, monkeypatch)
    assert not any(k in call for k in ("content", "data", "files")), call




# ---------------------------------------------------------------------------
# 编辑用读接口（0047 顺带修）：Header 回读不再被掩码值覆盖
#
# 背景（这个 bug 从 2026-08-29 躺到现在，无任何测试覆盖）：
# OperationRead 把 http_headers 的每个值掩码成 "***"（P1-1：公开项目里任何
# 登录用户都能读列表），而列表是唯一读出口、编辑器直接拿列表行回填 ——
# 结果是「打开一个带 Authorization 的接口请求操作，保存后所有 Header 值被
# 静默写成 ***」，操作从此 401，而用户以为自己只是改了个名字。
#
# 修法：读列表仍掩码，编辑另开 GET .../bank-operations/{id}，返回不脱敏的
# OperationEditRead，并提到写权限（require_member_strict）。
# ---------------------------------------------------------------------------

async def test_list_masks_header_values_but_edit_endpoint_returns_them(session):
    """列表掩码、编辑接口出原文 —— 两个出口口径分开。"""
    u, p = await _seed(session, "bankmask")
    op_id = await _mk_http_op(session, p, http_method="POST",
                              http_headers={"Authorization": "Bearer s3cret",
                                            "X-Trace": "abc"})
    async with _client() as c:
        # ⚠️ 读 .items：2026-10-12 起 list_operations 返回分页信封 {items,total}，
        #    不再是裸数组。直接把 .json() 当列表遍历会 TypeError（遍历到的是键名）。
        listed = (await c.get(f"/api/v1/projects/{p.id}/bank-operations",
                              headers=_bearer("alice"))).json()["items"]
        one = await c.get(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("alice"))
    item = next(i for i in listed if i["id"] == op_id)
    assert item["http_headers"] == {"Authorization": "***", "X-Trace": "***"}, \
        f"列表必须仍掩码：{item['http_headers']}"
    assert one.status_code == 200, one.text
    assert one.json()["http_headers"] == {"Authorization": "Bearer s3cret",
                                          "X-Trace": "abc"}, \
        f"编辑接口必须出原文：{one.json()['http_headers']}"


async def test_edit_then_save_preserves_secret_header(session):
    """**本次修的那个 bug**：读编辑接口 → 原样存回 → 密钥不能变成 ***。

    只断「读出来是原文」不够 —— 真正坏掉的是「读出来什么就存回什么」这条链。
    所以这里走完整往返：GET 编辑接口拿到的 headers 原样 PUT 回去，再读一次。
    """
    u, p = await _seed(session, "bankrt")
    op_id = await _mk_http_op(session, p, http_method="POST",
                              http_headers={"Authorization": "Bearer s3cret"})
    async with _client() as c:
        got = (await c.get(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("alice"))).json()
        # 用户在编辑器里只改了名字，Headers 一行没动
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("alice"),
            json={"name": "改了个名", "http_headers": got["http_headers"]})
        assert r.status_code == 200, r.text
        again = (await c.get(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("alice"))).json()
    assert again["http_headers"] == {"Authorization": "Bearer s3cret"}, \
        f"密钥被写坏了：{again['http_headers']}"


async def test_edit_endpoint_requires_write_permission(session):
    """公开项目：陌生人读不到操作列表/详情（列表含 SQL/HTTP 明文）。"""
    u, p = await _seed(session, "bankperm")
    p.is_public = True
    await session.commit()
    session.add(User(username="stranger", password_hash=hash_password("p")))
    await session.commit()
    op_id = await _mk_http_op(session, p, http_method="POST",
                              http_headers={"Authorization": "Bearer s3cret"})
    async with _client() as c:
        listed = await c.get(f"/api/v1/projects/{p.id}/bank-operations",
                             headers=_bearer("stranger"))
        one = await c.get(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("stranger"))
    assert listed.status_code == 403, listed.text
    assert one.status_code == 403, one.text
    assert "s3cret" not in one.text


async def test_viewer_list_masks_http_body_sql_and_signed_url(session):
    """R6 P2-1：列表对 viewer 开放，但不能把 body/SQL/签名 query 原文带出。"""
    from app.models.project import ProjectMember
    from app.models.user import User

    u, p = await _seed(session, "bankmask")
    viewer = User(username="bankviewer", password_hash=hash_password("p"))
    session.add(viewer)
    await session.commit()
    session.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    await _mk_http_op(
        session, p,
        http_url="https://93.184.216.34/api?sign=SIGNED_SECRET&x_sign=XS_LEAK&hash=H_LEAK",
        http_body='{"username":"svc","data":{"password":"BODY_SECRET"},"x_sign":"BODY_XSIGN","hash":"BODY_HASH"}',
    )
    await _mk_http_op(
        session, p, http_body_format="raw", http_raw_type="xml",
        http_body="<req><sign>XML_LEAK</sign><password>XML_PWD</password></req>",
    )
    await _mk_http_op(
        session, p, http_body_format="form_data",
        http_body='--b\r\nContent-Disposition: form-data; name="password"\r\n\r\nMP_LEAK\r\n--b--',
    )
    await _mk_http_op(
        session, p, http_body_format="form_data",
        http_body=(
            'preamble\n-- note\n--b\r\nContent-Disposition: form-data; '
            'name="password"\r\n\r\nMP_PRE_LEAK\r\n--b--'
        ),
    )
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("bankviewer"))
    assert r.status_code == 200, r.text
    assert "BODY_SECRET" not in r.text
    assert "SIGNED_SECRET" not in r.text
    assert "XS_LEAK" not in r.text
    assert "H_LEAK" not in r.text
    assert "BODY_XSIGN" not in r.text
    assert "BODY_HASH" not in r.text
    assert "XML_LEAK" not in r.text
    assert "XML_PWD" not in r.text
    assert "MP_LEAK" not in r.text
    assert "MP_PRE_LEAK" not in r.text
    item = r.json()["items"][0]
    assert item["http_body"] != '{"username":"svc","password":"BODY_SECRET"}'


async def test_edit_endpoint_cross_project_is_404(session):
    """跨项目与不存在同返 404，不区分 —— 区分开就是存在性探测口。"""
    # 只调一次 _seed：它每次都建同一个 alice，第二次会撞 username 唯一约束
    u, p1 = await _seed(session, "bankx1")
    p2 = Project(code="bankx2", name="bankx2", owner_id=u.id)
    session.add(p2)
    await session.commit()
    await session.refresh(p2)
    op_id = await _mk_http_op(session, p1, http_method="POST",
                              http_headers={"Authorization": "Bearer s3cret"})
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p2.id}/bank-operations/{op_id}",
            headers=_bearer("alice"))
    assert r.status_code == 404, r.text
    assert "s3cret" not in r.text


# ---------------------------------------------------------------------------
# 0047 补漏（对抗审计召回）：preview 路由要传 session / 列表侧要掩码表单值
#
# S1：草稿试运行走的是 preview 端点，而它原先调 execute_operation 时**没带**
#     session —— form-data 的文件字段取不到资产字节，AttributeError
#     逃成 500「服务器内部错误」。编辑器里点「试运行」永远跑不了这两种格式，
#     而报的是句废话。/run 那条路当初改了，这条漏了。
# S2：OperationRead 只掩码 http_headers；urlencoded / form-data 的文本行同样是
#     口令/token 的常见落点，公开项目里任何登录用户读列表就能看到。
# ---------------------------------------------------------------------------


async def test_list_masks_form_values_but_edit_returns_them(session):
    """列表掩码表单文本值；编辑接口出原文（与 Header 同一套口径）。"""
    u, p = await _seed(session, "bankfm")
    op_id = await _mk_http_op(
        session, p,
        http_urlencoded=[{"key": "user", "value": "alice"},
                         {"key": "pwd", "value": "s3cret"}],
        http_form_data=[{"key": "f", "type": "file", "asset_id": None},
                        {"key": "pwd", "value": "s3cret"}],
    )
    async with _client() as c:
        # 同上：信封化后要读 .items（见上一个测试的同款注释）
        listed = (await c.get(f"/api/v1/projects/{p.id}/bank-operations",
                              headers=_bearer("alice"))).json()["items"]
        one = await c.get(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}",
            headers=_bearer("alice"))
    item = next(i for i in listed if i["id"] == op_id)
    assert [r["value"] for r in item["http_urlencoded"]] == ["***", "***"], \
        f"列表必须掩码表单文本值：{item['http_urlencoded']}"
    # 文件行没有文本秘密，不该被掩码（掩了会让人以为配错了）
    assert item["http_form_data"][0]["type"] == "file"
    assert item["http_form_data"][1]["value"] == "***"
    assert one.json()["http_urlencoded"][1]["value"] == "s3cret", \
        "编辑接口必须出原文"


async def test_viewer_bank_variables_always_masked(session):
    """R23 P1：viewer 省略 masked 也不能读到变量明文。"""
    from app.models.bank_variable import BankVariable
    from app.models.project import ProjectMember

    _, p = await _seed(session, "varviewer")
    viewer = User(username="varviewer23", password_hash=hash_password("p"))
    session.add(viewer)
    await session.flush()
    session.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer("alice"),
            json={"name": "tok", "value": "hunter2-secret"},
        )
        assert r.status_code == 201, r.text
        for qs in ("", "?masked=false"):
            rl = await c.get(
                f"/api/v1/projects/{p.id}/bank-variables{qs}",
                headers=_bearer("varviewer23"),
            )
            assert rl.status_code == 200, rl.text
            got = {v["name"]: v["value"] for v in rl.json()["items"]}
            assert got["tok"] == "hun***", rl.text
        # owner 仍可看原文
        ro = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer("alice"),
        )
        assert {v["name"]: v["value"] for v in ro.json()["items"]}["tok"] == "hunter2-secret"


# ---------------------------------------------------------------------------
# 数据源权限矩阵（2026-11-13 项目设置权限收口）
# ---------------------------------------------------------------------------


async def test_datasource_write_requires_project_admin(session):
    """数据源增删改 = owner + 项目管理员；普通成员/viewer 只读。
    连通测试是只读诊断：真实成员（含 viewer）可调，访客 403。"""
    from app.models.project import ProjectMember
    _, p = await _seed(session, "dsperm")
    for name, role in [("mem", "member"), ("view", "viewer"), ("padm", "admin")]:
        u = User(username=name, password_hash=hash_password("p"))
        session.add(u)
        await session.commit()
        await session.refresh(u)
        session.add(ProjectMember(project_id=p.id, user_id=u.id, role=role))
        await session.commit()

    ds_payload = {"name": "ds", "host": "127.0.0.1", "port": 13306,
                  "database_name": "simmock_test",
                  "username": "mockuser", "password": "mockpass"}
    async with _client() as c:
        owner_created = await c.post(
            f"/api/v1/projects/{p.id}/datasources",
            headers=_bearer("alice"), json=ds_payload)
        assert owner_created.status_code == 201, owner_created.text
        ds_id = owner_created.json()["id"]

        for name in ("mem", "view"):
            r_post = await c.post(f"/api/v1/projects/{p.id}/datasources",
                                  headers=_bearer(name), json=ds_payload)
            r_put = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds_id}",
                                headers=_bearer(name), json={"is_enabled": False})
            r_del = await c.delete(f"/api/v1/projects/{p.id}/datasources/{ds_id}",
                                   headers=_bearer(name))
            assert r_post.status_code == 403, (name, r_post.text)
            assert r_put.status_code == 403, (name, r_put.text)
            assert r_del.status_code == 403, (name, r_del.text)

        # 连通测试：member/viewer 可调（200）
        for name in ("mem", "view"):
            r_test = await c.post(
                f"/api/v1/projects/{p.id}/datasources/{ds_id}/test",
                headers=_bearer(name))
            assert r_test.status_code == 200, (name, r_test.text)
            assert r_test.json()["ok"] is True

        # 项目管理员：可增改删
        r_post = await c.post(f"/api/v1/projects/{p.id}/datasources",
                              headers=_bearer("padm"), json={**ds_payload, "name": "ds2"})
        assert r_post.status_code == 201, r_post.text
        ds2 = r_post.json()["id"]
        r_put = await c.put(f"/api/v1/projects/{p.id}/datasources/{ds2}",
                            headers=_bearer("padm"), json={"is_enabled": False})
        assert r_put.status_code == 200, r_put.text
        r_del = await c.delete(f"/api/v1/projects/{p.id}/datasources/{ds2}",
                               headers=_bearer("padm"))
        assert r_del.status_code == 204, r_del.text


async def test_datasource_test_endpoint_denies_guest(session):
    _, p = await _seed(session, "dsguest")
    p.is_public = True
    await session.commit()
    session.add(User(username="g", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        r_ds = await c.post(f"/api/v1/projects/{p.id}/datasources",
                            headers=_bearer("alice"),
                            json={"name": "ds", "host": "127.0.0.1", "port": 13306,
                                  "database_name": "simmock_test",
                                  "username": "mockuser", "password": "mockpass"})
        ds_id = r_ds.json()["id"]
        r = await c.post(f"/api/v1/projects/{p.id}/datasources/{ds_id}/test",
                         headers=_bearer("g"))
    assert r.status_code == 403, r.text
    assert "仅项目成员可查看数据银行" in r.text
