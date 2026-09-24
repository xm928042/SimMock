"""数据银行 MVP 测试：数据源 / 操作 / 变量 / pre_steps 注入。

对抗性设计（2026-08-29）：
- 密码永不回显（任何读接口）
- 只读闸门：UPDATE/多语句/注释夹带全部拒绝
- SSRF：http_request 指向私网地址直接 400
- pre_steps 注入 ${vars.bank.*}：真实 MySQL 数据源端到端验证（无 MySQL 时跳过）
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db import engine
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
                "database_name": "mockapi_test",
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
    assert "SSRF" in r_run.text or "私网" in r_run.text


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
        response_body='{"v": "${vars.bank.ok}"}',
        response_format="json",
        is_default=True,
        pre_steps=[{"op_id": op_id}] if op_id else None,
    )
    session.add(ex)
    await session.commit()
    return api, ex


@pytest.mark.skipif(
    engine.dialect.name != "mysql",
    reason="端到端真查库需要 MySQL（本地 docker 13306）",
)
async def test_pre_steps_real_mysql_injects_bank_vars(session):
    """数据银行端到端：数据源 → 查询操作 → pre_steps → ${vars.bank.*} 渲染。"""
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
                "database_name": "mockapi_test",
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

        # 5. mock 命中：pre_steps 先查库，模板引用 ${vars.bank.*}
        api, ex = await _seed_mock_chain(session, p, op_id)
        r_mock = await c.get(f"/mock/{p.code}/v")
        assert r_mock.status_code == 200, r_mock.text
        assert r_mock.json() == {"v": 1}

        # 6. 模板同时引用捕获变量与问候语
        ex.response_body = '{"ok": "${vars.bank.ok}", "g": "${vars.bank.greeting}"}'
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
    """数据银行手动变量 ${vars.project.*} 在 mock 模板中可用。"""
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
                response_body='{"env": "${vars.project.env_name}"}',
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
    """PUT 改名真实可达；重名 409（对称于 create）。"""
    _, p = await _seed(session, "varput")
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer("alice"),
            json={"name": "alpha", "value": "v1"},
        )
        assert r1.status_code == 201
        var_id = r1.json()["id"]
        r2 = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var_id}",
            headers=_bearer("alice"),
            json={"name": "alpha2", "value": "v2"},
        )
        assert r2.status_code == 200 and r2.json()["name"] == "alpha2"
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


async def test_sqlite_pragma_foreign_keys_on():
    """生产 SQLite engine 新连接必须开启外键（SET NULL/级联语义依赖）。"""
    from sqlalchemy import text as _text

    from app.db import engine

    if engine.dialect.name != "sqlite":
        return  # MySQL 环境跳过（InnoDB 外键本就生效）
    # db.py 的 connect 事件监听应对每个新连接执行 PRAGMA foreign_keys=ON
    async with engine.connect() as conn:
        state = (await conn.execute(_text("PRAGMA foreign_keys"))).scalar()
    assert state == 1, f"生产 SQLite 连接 foreign_keys={state}，应为 1"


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


async def test_capture_scope_project(session):
    from app.services.step_runner import split_captures
    bank, proj = split_captures([{"var": "uid", "path": "$.a", "scope": "bank"}, {"var": "token", "path": "$.a", "scope": "project"}], {"a": 1})
    assert bank == {"uid": 1} and proj == {"token": 1}
