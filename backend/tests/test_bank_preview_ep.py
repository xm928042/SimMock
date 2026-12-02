"""草稿试运行预览接口（bank-operations/preview）的端点级测试。

守卫次序是承重项：``bank.py`` 的 ``_require_binds`` docstring 明文写着
「位置承重：必须排在授权 403 / 写守卫 400 之后——未授权调用方不该从错误
文案里读出『这条 SQL 缺哪个占位』（信息泄露）」。本文件逐条钉住次序。

与 test_bank.py 同款 fixture 风格（_seed / _bearer / _client / session）。
"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text as _text

from app.db import engine
from app.main import app
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret

TBL = "pv_tgt"
# 重要 1 用的第二张表：与 TBL 同库不同表，用来证明「换数据源」确实换了写入对象
TBL_B = "pv_tgt_b"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str = "pvdemo", username: str = "alice"):
    u = User(username=username, password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


def _ds_target() -> dict:
    """自建源连接参数跟随 SIMMOCK_DB_URL。

    建表走 app.db.engine（即 SIMMOCK_DB_URL 指向的库），数据源若硬编码库名，
    两者会分叉 —— 表建在 A 库、数据源连 B 库，row_count 恒为 0。
    conftest 的 _init_db 只重建应用连接那张库的表，管不到这里连出去的库。
    """
    import os
    from urllib.parse import urlparse

    u = urlparse(os.environ.get("SIMMOCK_DB_URL", ""))
    return {
        "host": u.hostname or "127.0.0.1",
        "port": u.port or 13306,
        "database_name": (u.path or "/simmock").lstrip("/"),
        "username": u.username or "mockuser",
        "password": u.password or "mockpass",
    }


async def _mk_ds(session, project, user, name: str = "自建测库", **over) -> int:
    """建一个自建源，返回 ds_id。``over`` 可覆盖连接参数（换库 / 换端口）。"""
    payload = {"name": name, **_ds_target(), **over}
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/datasources",
            headers=_bearer("alice"),
            json=payload,
        )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _mk_table(rows=("u1", "u2", "u3"), tbl: str = TBL) -> None:
    async with engine.begin() as conn:
        await conn.execute(_text(f"DROP TABLE IF EXISTS `{tbl}`"))
        await conn.execute(_text(
            f"CREATE TABLE `{tbl}` (id INT PRIMARY KEY AUTO_INCREMENT, name VARCHAR(20))"))
        for r in rows:
            await conn.execute(_text(f"INSERT INTO `{tbl}` (name) VALUES ('{r}')"))


async def _count(name: str, tbl: str = TBL) -> int:
    async with engine.begin() as conn:
        res = await conn.execute(
            _text(f"SELECT COUNT(*) FROM `{tbl}` WHERE name = :n"), {"n": name})
        return int(res.scalar())


async def _names(tbl: str = TBL) -> list[str]:
    async with engine.begin() as conn:
        res = await conn.execute(_text(f"SELECT name FROM `{tbl}` ORDER BY id"))
        return [r[0] for r in res.fetchall()]


# 2026-10-13：此处原有 `needs_mysql` 守卫（判据 = engine 不是 MySQL）。测试基线
# 已是 MySQL 唯一方言，守卫恒真、等于整组不跑，故删掉让下面这些预览用例真跑。


# ---------------------------------------------------------------------------
# 只读预览
# ---------------------------------------------------------------------------

async def test_preview_readonly_returns_result(session):
    """草稿只读：能跑出结果，且**不落库**。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"SELECT name FROM `{TBL}` ORDER BY id",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 200, r.text
    rows = r.json()["result"]["rows"]
    assert [x["name"] for x in rows] == ["u1", "u2", "u3"]

    # 关键：草稿预览绝不创建操作记录
    ops = (await session.execute(select(BankOperation))).scalars().all()
    assert len(ops) == 0, "preview 竟然落库了操作记录"


async def test_preview_never_persists_even_repeatedly(session):
    """连续预览 10 次后操作表仍为空。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        for _ in range(10):
            r = await c.post(
                f"/api/v1/projects/{p.id}/bank-operations/preview",
                headers=_bearer("alice"),
                json={"op_type": "db_query", "datasource_id": ds,
                      "sql_text": f"SELECT name FROM `{TBL}` LIMIT 1",
                      "timeout_ms": 5000, "max_rows": 10, "is_write": False},
            )
            assert r.status_code == 200, r.text
    ops = (await session.execute(select(BankOperation))).scalars().all()
    assert len(ops) == 0


async def test_preview_applies_capture_rules_with_regex(session):
    """试运行要用当前草稿的捕获规则（含 regex），否则验不出正则对不对。"""
    await _mk_table(("Bearer eyJabc.def",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={
                "op_type": "db_query", "datasource_id": ds,
                "sql_text": f"SELECT name FROM `{TBL}`",
                "timeout_ms": 5000, "max_rows": 10, "is_write": False,
                "capture_rules": [
                    {"var": "jwt", "path": "$.rows[0].name",
                     "regex": r"Bearer\s+(\S+)"},
                ],
            },
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture"] == {"jwt": "eyJabc.def"}


# ---------------------------------------------------------------------------
# 守卫次序（信息泄露回归）
# ---------------------------------------------------------------------------

async def test_preview_unauthorized_gets_403_not_placeholder_400(session):
    """未授权调用方拿到的必须是 403，不能是点名占位的 400。

    这是 bank.py:_require_binds docstring 里「位置承重」所防的那条泄露：
    未授权方不该从错误文案里读出「这条 SQL 缺哪个占位」。

    构造真正的未授权：数据源属于**别的项目**，用 A 项目的成员去 preview。
    跨项目的源先撞 _get_project_datasource 的 404（不泄露存在性）——
    关键是绝不能先撞点名占位的 400。
    """
    _, p_a = await _seed(session, "proja")
    ds = await _mk_ds(session, p_a, "alice")   # ds 属于 proja

    _, p_b = await _seed(session, "projb", username="bob")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p_b.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={
                "op_type": "db_query", "datasource_id": ds,
                # 含 :request.* 占位 —— 若占位检查排在归属/授权之前，这里会先撞 400
                "sql_text": "SELECT * FROM t WHERE id = :request.query.id",
                "timeout_ms": 5000, "max_rows": 10, "is_write": False,
            },
        )
    assert r.status_code in (403, 404), f"实际 {r.status_code}：{r.text}"
    assert "绑定占位" not in r.text, "占位检查排到了归属/授权前面 —— 信息泄露"


async def test_preview_bind_check_fires_for_authorized(session):
    """授权通过后占位检查必须照常触发（否则守卫被挪到前面了）。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": "SELECT * FROM t WHERE id = :request.query.id",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400
    assert "绑定占位" in r.text and "request.query.id" in r.text


async def _mk_preset_follow_ds(c, session, H, p_id: int,
                              name: str = "跟随预设") -> int:
    """建预设 → 项目授权 → 系统行（``preset_id`` 非空 ⇒ 写入守卫会拒）。"""
    r = await c.post("/api/v1/datasource-presets", headers=H, json={
        "name": name, "db_type": "sqlite", "host": "127.0.0.1",
        "database_name": ":memory:", "username": "-"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = await c.post(f"/api/v1/datasource-presets/{pid}/grants", headers=H,
                     json={"project_ids": [p_id]})
    assert r.status_code == 201, r.text
    ds = (await session.execute(
        select(DataSource).where(
            DataSource.project_id == p_id,
            DataSource.preset_id == pid))).scalar_one_or_none()
    if ds is None:
        ds = DataSource(
            project_id=p_id, name=name, db_type="sqlite", host="127.0.0.1",
            port=None, database_name=":memory:", username="-",
            password_enc=encrypt_secret(""), preset_id=pid,
        )
        session.add(ds)
        await session.commit()
        await session.refresh(ds)
    return ds.id


async def test_preview_write_guard_precedes_placeholder_check(session):
    """**写路径**的次序：预设源写守卫 400 必须排在占位检查 400 之前。

    读路径已有 ``test_preview_unauthorized_gets_403_not_placeholder_400`` 钉住
    「授权在占位之前」，写路径原先**没有**对应的一格 —— 而写守卫同样会点名
    内部信息（这条 SQL 缺哪个占位），对不该写这个源的人没有价值。
    两处都指向 ``_require_binds`` docstring 里的「位置承重」。

    判别力：把 ``_require_binds`` 挪到写守卫之前，本用例立刻变红
    （会先撞「绑定占位」）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        H = _bearer("alice")
        ds = await _mk_preset_follow_ds(c, session, H, p.id)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=H,
            json={"op_type": "db_query", "datasource_id": ds, "is_write": True,
                  # 两个守卫都会触发的输入：预设源 + 未绑定的 :request.* 占位
                  "sql_text": "UPDATE t SET a = :request.query.a WHERE id = 1",
                  "timeout_ms": 5000, "max_rows": 10},
        )
    assert r.status_code == 400, r.text
    assert "写入操作仅允许自建源" in r.text, f"写守卫没排在占位检查前面：{r.text}"
    assert "绑定占位" not in r.text, "占位检查排到了写守卫前面 —— 信息泄露"


async def test_preview_write_with_bad_regex_422_and_zero_write(session):
    """**第一次请求**就 422，数据库零写入（不是「写入之后才报错」）。

    复核 I-1 的实测链路：只查 ReDoS 时，第一发 200（need_confirm、
    affected_rows=1、落库 0 行），第二发带票执行 400「正则非法」，
    而**库里 name='DONE' 已经 1 行**。用户心智是「试运行 = 不落库」，
    看到 400 会合理地认为什么都没发生、再点一次 —— 那就是第二次写入。

    这条用例把断言放在**第一发**上：只有 schema 层拦下坏正则才可能过。
    """
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'DONE' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        "capture_rules": [{"var": "tok", "path": "$.rows[0].name",
                           "regex": "[unclosed"}],
    }
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)
    assert r1.status_code == 422, f"第一发应当 422，实际 {r1.status_code}：{r1.text}"
    # 关键：数据库一个字节都没变
    assert await _count("DONE") == 0, "第一发就写进去了"
    assert await _names(TBL) == ["u1"], "表内容被改了"
    # 也不许漏出 re 引擎英文原文（规格 §8 vendor-neutral）
    assert "unterminated" not in r1.text, r1.text
    assert "语法有误" in r1.text, r1.text
    # 第 53 轮：422 也做 vendor-neutral —— pydantic 的 "Value error, " 前缀已去掉
    assert "Value error" not in r1.text, r1.text


async def test_preview_write_with_bad_jsonpath_400_and_zero_write(session):
    """上面那条 regex 用例的**孪生**：JSONPath 没有 schema 闸，preview 得自己拦。

    第 49 轮 P2：`_check_regex` 只管正则，`CaptureRule.path` 只有 max_length，
    保存期闸又只在 create/update —— 于是非法 JSONPath 的 400 落在
    `execute_operation` 提交**之后**，「数据已改、界面报错」，重试即二次写入。
    断言放在第一发：表里一个字节都不能变。
    """
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'DONE' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        "capture_rules": [{"var": "tok", "path": "$.[oops"}],
    }
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body,
        )
    assert r.status_code == 400, f"第一发就该拦下，实际 {r.status_code}：{r.text}"
    assert "JSONPath 非法" in r.text, r.text
    # ⚠️ 不再断言「表未变」：首发请求没有 confirm_write/confirm_token，而
    # `execute_operation` 只在 confirm 分支里跑 —— 那条断言**结构上恒真、不可证伪**
    # （审计 J 第 52 轮指出）。真正承重的是「首发就 400」：闸若被挪到 execute 之后
    # （confirm 分支内），首发会变成 200/need_confirm，下面这条必红（变异 M5 已验）。
    assert "need_confirm" not in r.text, r.text
    # 规格 §8 vendor-neutral：不许把解析器英文原文带进响应（第 50 轮 P3-4）
    assert "Parse error" not in r.text, r.text


async def test_preview_write_with_empty_capture_rule_400_and_zero_write(session):
    """「两者皆空」的孪生用例：闸必须在 execute 之前拦下（第 51 轮 P3-4）。

    第 50 轮修了「空白 path + 空 regex 走到运行期才 400」，但回归只做到单元级
    `validate_capture_rules`；preview 的 HTTP 零写入用例只覆盖 JSONPath 分支。
    两者皆空走同一调用点，属传递覆盖 —— 但「闸在 execute_operation 之前」这条
    承重性质没被单独钉住，这里补齐。
    """
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'DONE' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        "capture_rules": [{"var": "tok"}],
    }
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body,
        )
    assert r.status_code == 400, f"第一发就该拦下，实际 {r.status_code}：{r.text}"
    assert "路径和正则至少要填一个" in r.text, r.text
    # 同上：首发结构上不可能写入，改为断言「未进入 confirm 阶段」才可证伪。
    assert "need_confirm" not in r.text, r.text


async def test_preview_readonly_with_bad_regex_also_422(session):
    """只读路径同样在 schema 层就 422（capture_rules 是同一个 CaptureRule）。"""
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"SELECT name FROM `{TBL}`",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False,
                  "capture_rules": [{"var": "tok", "path": "$.rows[0].name",
                                     "regex": "a{2,1}"}]},
        )
    assert r.status_code == 422, r.text
    assert "语法有误" in r.text, r.text
    assert "Value error" not in r.text, r.text


# ---------------------------------------------------------------------------
# 权限：preview 跑的是调用方自拟的 SQL，必须 require_member_strict
# ---------------------------------------------------------------------------

async def test_preview_requires_member_strict(session):
    """非项目成员（含公开项目访客）不得预览。

    理由：run_operation 的权限模型建立在「只能跑别人已审核过的操作」上，
    而 preview 跑的是**调用方自拟的 SQL**；且 check_datasource_project_access 对
    自建源（preset_id is None）直接放行（step_runner.py 的 _load_gate_preset）。
    """
    owner = User(username="owner", password_hash=hash_password("p"), is_admin=False)
    outsider = User(username="outsider", password_hash=hash_password("p"), is_admin=False)
    session.add_all([owner, outsider])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(outsider)
    p = Project(code="priv", name="priv", owner_id=owner.id, is_public=True)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("outsider"),
            json={"op_type": "db_query", "datasource_id": 1,
                  "sql_text": "SELECT 1 AS ok",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 403, f"实际 {r.status_code}：{r.text}"


# ---------------------------------------------------------------------------
# 写操作：凭票执行，不是先问后做
# ---------------------------------------------------------------------------

async def test_write_needs_confirm_then_executes(session):
    """第一次只计数不执行，第二次带 token 才真写。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'x' WHERE name LIKE 'u%'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["need_confirm"] is True
    assert d1["affected_rows"] == 3
    assert d1["confirm_token"]
    # 关键：此刻数据库一个字节都没变
    assert await _count("x") == 0, "计数阶段竟然执行了写入"

    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={**body, "confirm_write": True, "confirm_token": d1["confirm_token"]})
    assert r2.status_code == 200, r2.text
    assert await _count("x") == 3


async def test_confirm_token_single_use_prevents_double_write(session):
    """同一个 token 重复提交 → 409，不产生第二次写入。"""
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'dup' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)).json()
    b2 = {**body, "confirm_write": True, "confirm_token": d1["confirm_token"]}
    async with _client() as c:
        r_ok = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=b2)
        r_again = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=b2)
    assert r_ok.status_code == 200
    assert r_again.status_code == 409, "同一 token 被接受了两次"
    assert await _count("dup") == 1


async def test_confirm_token_rejects_changed_sql(session):
    """红框之后改了 SQL → 409。红框不能是假的。"""
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'a' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)).json()
    changed = {**body,
               "sql_text": f"UPDATE `{TBL}` SET name = 'b' WHERE name = 'u1'",
               "confirm_write": True, "confirm_token": d1["confirm_token"]}
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=changed)
    assert r.status_code == 409, f"实际 {r.status_code}：{r.text}"
    assert await _count("b") == 0, "改了 SQL 还执行了 —— 红框形同虚设"


async def test_insert_reports_count_unavailable(session):
    """INSERT 的 derive_count_sql 会 400 —— 不能因此让整个 preview 失败。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"INSERT INTO `{TBL}` (name) VALUES ('n1')",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True,
                  "confirm_write": True},
        )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["need_confirm"] is True
    assert d["count_unavailable"] is True
    assert d["affected_rows"] is None


async def test_confirm_token_rejects_swapped_datasource(session):
    """重要 1：红框在 dsA 计数 → 换 dsB 确认 → 409，且 dsB **零写入**。

    审计已实测复现：只绑 SQL 时票据**通过**，`execute_operation` 真的对
    库B 发了写 —— 计数对象与写入对象不是同一个库，这正是最常见的误操作
    形态（切错数据源）。票据存在的全部理由是「你确认的那个数字，就是会
    执行的那个数字」，所以必须由服务端把数据源绑进签名（调用方不可信）。
    """
    await _mk_table(("u1",), tbl=TBL)
    await _mk_table(("b1", "b2"), tbl=TBL_B)
    _, p = await _seed(session)
    ds_a = await _mk_ds(session, p, "alice", "源A")
    ds_b = await _mk_ds(session, p, "alice", "源B")
    sql_a = f"UPDATE `{TBL}` SET name = 'x' WHERE name = 'u1'"
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds_a, "sql_text": sql_a,
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True},
        )).json()
    assert d1["need_confirm"] is True and d1["affected_rows"] == 1
    assert await _count("x", TBL) == 0, "计数阶段竟然执行了写入"

    # 同一张票、同一句 SQL，只把 datasource_id 换成另一个源
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds_b, "sql_text": sql_a,
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True,
                  "confirm_write": True, "confirm_token": d1["confirm_token"]},
        )
    assert r.status_code == 409, f"实际 {r.status_code}：{r.text}"
    assert "数据源" in r.text
    # 关键：目标库一个字节都没动
    assert await _names(TBL_B) == ["b1", "b2"], "切错数据源还执行了写入"
    assert await _count("x", TBL) == 0


async def test_confirm_token_rejects_swapped_request_ctx(session):
    """重要 1 的另一半：换一批绑定值 = 换一条实际执行的 SQL，同样必须拦。"""
    await _mk_table(("u1", "u2", "u3"))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    sql = f"UPDATE `{TBL}` SET name = :request.query.v WHERE name = 'u1'"
    base = {"op_type": "db_query", "datasource_id": ds, "sql_text": sql,
            "timeout_ms": 5000, "max_rows": 10, "is_write": True,
            "request_ctx": {"query": {"v": "a"}}}
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=base)).json()
    assert d1["affected_rows"] == 1

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={**base, "request_ctx": {"query": {"v": "b"}},
                  "confirm_write": True, "confirm_token": d1["confirm_token"]},
        )
    assert r.status_code == 409, f"实际 {r.status_code}：{r.text}"
    assert "绑定参数" in r.text
    assert await _count("b") == 0, "换绑定值还执行了写入"


async def test_confirm_token_still_works_end_to_end_after_binding(session):
    """绑定变严之后，正常路径必须**一次就通**（不是把红框功能打死）。"""
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'ok' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        d1 = (await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)).json()
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={**body, "confirm_write": True, "confirm_token": d1["confirm_token"]},
        )
    assert r.status_code == 200, r.text
    assert await _count("ok") == 1


# ---------------------------------------------------------------------------
# 重要 3：计数阶段的真实错误不许被吞成「行数未知」
# ---------------------------------------------------------------------------

async def test_unreachable_datasource_write_draft_is_400_not_count_unavailable(session):
    """连接失败必须 400 且文案是连接类，不能是「行数未知」。

    旧的 try 把 ``derive_count_sql`` 与 ``run_db_query`` 一起包住，
    ``except AppError`` 把**一切** AppError 变成 ``count_unavailable: true``。
    实测（端口 59999 连不上）：status 200 + 「行数未知（该语句不支持行数
    预览，如 INSERT）」—— 真相是数据库连不上，排查方向被引到完全错误的地方。
    ``count_unavailable`` 规格上只该覆盖「这条语句计不了行数」。
    """
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice", "打不通的源", port=59999)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"UPDATE `{TBL}` SET name = 'x' WHERE id = 1",
                  "timeout_ms": 2000, "max_rows": 10, "is_write": True},
        )
    assert r.status_code == 400, f"实际 {r.status_code}：{r.text}"
    assert "连接" in r.text, f"文案不是连接类：{r.text}"
    assert "行数未知" not in r.text and "count_unavailable" not in r.text
    assert "Traceback" not in r.text and len(r.text) < 2000


async def test_unreachable_datasource_readonly_is_also_400(session):
    """只读分支的同类错误本来就是干净的 400 —— 写分支现在与它口径一致。"""
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice", "打不通的源", port=59999)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": "SELECT 1", "timeout_ms": 2000,
                  "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400, f"实际 {r.status_code}：{r.text}"
    assert "连接" in r.text


async def test_insert_still_reports_count_unavailable(session):
    """回归：收窄 try 之后，INSERT 的「计不了行数」必须照旧工作。

    这正是收窄 try 时最怕踩的坑：把 derive_count_sql 的 AppError 也
    放出去的话，草稿 INSERT 就永远试运行不了（功能回退）。
    """
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"INSERT INTO `{TBL}` (name) VALUES ('n1')",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True},
        )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["need_confirm"] is True
    assert d["count_unavailable"] is True
    assert d["affected_rows"] is None
    assert d["confirm_token"], "count_unavailable 分支也必须发票，否则 INSERT 永远确认不了"
    # 带票确认必须真的执行：签发与校验两侧都要带 "rows:unknown"，
    # 少一侧会让正常 INSERT 永远 409（审计 M8 变异全绿的缺口）。
    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"INSERT INTO `{TBL}` (name) VALUES ('n1')",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True,
                  "confirm_write": True, "confirm_token": d["confirm_token"]},
        )
    assert r2.status_code == 200, r2.text
    assert await _count("n1") == 1, "确认后 INSERT 未执行"


async def test_multi_table_update_still_reports_count_unavailable(session):
    """多表 UPDATE 同样计不了行数（derive_count_sql 400）→ 同一分支。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": (f"UPDATE `{TBL}` a JOIN `{TBL}` b "
                               "SET a.name = 'x' WHERE a.id = b.id"),
                  "timeout_ms": 5000, "max_rows": 10, "is_write": True},
        )
    assert r.status_code == 200, r.text
    assert r.json()["count_unavailable"] is True
    assert await _names() == ["u1", "u2", "u3"], "计数阶段竟然执行了写入"


# ---------------------------------------------------------------------------
# 错误路径不许 500 逃逸
# ---------------------------------------------------------------------------

async def test_preview_bad_sql_reports_400_not_500(session):
    """SQL 语法错 → 400 留在框内，不许整页倾倒堆栈。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": "SELECT * FROM no_such_table_xyz",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400, f"实际 {r.status_code}：{r.text}"
    assert "Traceback" not in r.text
    assert len(r.text) < 2000, "错误响应过长"


async def test_preview_http_missing_url_is_400(session):
    """URL 缺失 → 400，且文案面向用户而非内部字段名（规格 §8 硬性条款）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "http_request", "http_method": "GET",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400
    assert "请先填写 URL" in r.text
    # 不许把内部字段名抛给用户
    assert "http_url" not in r.text


async def test_preview_sql_gate_rejects_write_without_switch(session):
    """is_write=false 时 UPDATE 必须被只读闸门拒绝（草稿也不能绕过）。"""
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "datasource_id": ds,
                  "sql_text": f"UPDATE `{TBL}` SET name = 'z' WHERE id = 1",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400
    assert await _names() == ["u1", "u2", "u3"], "只读闸门被绕过了"


async def test_preview_write_with_dangerous_regex_400_before_execute(session):
    """第 53 轮：preview 也接正则试跑闸。

    此前草稿可带「静态放行、试跑拒绝」的灾难性回溯正则（如 `a*aa*b`）直达
    `regex_eval`，只靠子进程 250ms 硬超时兜底（实测首次 ~459ms、之后黑名单
    9–14ms）。接闸后首发即 400，且发生在 `execute_operation` 之前。
    """
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'DONE' WHERE name = 'u1'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
        "capture_rules": [{"var": "tok", "path": "$.rows[0].name", "regex": "a*aa*b"}],
    }
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body,
        )
    assert r.status_code == 400, f"首发就该拦下，实际 {r.status_code}：{r.text}"
    assert "灾难性回溯" in r.text, r.text
    assert "安全试跑超时" in r.text, r.text

    assert "need_confirm" not in r.text, r.text


async def test_preview_readonly_with_bomb_regex_still_200(session):
    """第 53 轮 P2-2 回归：只读预览**不**接试跑闸，存量炸弹规则仍可试运行。

    写预览必须拦（execute 已提交、capture 才报错）；只读没有落库风险，运行期本就有
    250ms 子进程硬超时兜底。对只读也拦会让迁移前的存量炸弹规则永久无法预览。
    """
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={
                "op_type": "db_query", "datasource_id": ds,
                "sql_text": f"SELECT name FROM `{TBL}`",
                "timeout_ms": 5000, "max_rows": 10, "is_write": False,
                "capture_rules": [
                    {"var": "tok", "path": "$.rows[0].name", "regex": "a*aa*b"}
                ],
            },
        )
    assert r.status_code == 200, r.text
    assert r.json()["need_confirm"] is False, r.text


async def test_preview_readonly_reports_capture_skipped(session, monkeypatch):
    """第 54 轮 P3-6：preview 也要断言 `capture_skipped`。

    没有这条，把 `bank.py` 里 preview 的取数挪到 `with request_budget()` 块外
    （无外层预算时恒 0）现有测试全绿 —— 可观测性等于没有回归保护。
    """
    from app.services import regex_isolated as ri

    monkeypatch.setattr(ri, "_REQUEST_BUDGET_S", 1e-9)
    await _mk_table(("u1",))
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={
                "op_type": "db_query", "datasource_id": ds,
                "sql_text": f"SELECT name FROM `{TBL}`",
                "timeout_ms": 5000, "max_rows": 10, "is_write": False,
                "capture_rules": [
                    {"var": "a", "path": "$.rows[0].name"},
                    {"var": "b", "path": "$.rows[0].name"},
                ],
            },
        )
    assert r.status_code == 200, r.text
    assert r.json()["capture_skipped"] == 2, r.text


async def test_confirm_token_rejects_rows_added_after_preview(session):
    """预览后新增匹配行 → 确认 409 且零写入（审计 P0-2）。

    确认卡写的是「影响 3 行」，执行前表里已经有 4 行匹配；只绑 SQL 文本
    时这张票仍然有效，第 4 行会被静默更新掉。票据必须同时绑住
    「基于什么改」——affected_rows 进上下文摘要。
    """
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'x' WHERE name LIKE 'u%'",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["need_confirm"] is True
    assert d1["affected_rows"] == 3

    # 预览与确认之间，表里多了一行同样会被这条 SQL 命中的数据
    async with engine.begin() as conn:
        await conn.execute(_text(f"INSERT INTO `{TBL}` (name) VALUES ('u4')"))

    async with _client() as c:
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={**body, "confirm_write": True,
                  "confirm_token": d1["confirm_token"]})
    assert r2.status_code == 409, f"实际 {r2.status_code}：{r2.text}"
    # 拒绝原因必须是「行数变了」，不能是泛化的上下文文案（审计 P2-A）：
    # 否则用户会去查数据源，而真正变化的是影响行数。
    assert "影响行数" in r2.text, r2.text
    assert await _count("x") == 0, "确认失效后仍执行了写入"
    assert await _count("u4") == 1, "第 4 行不应被静默更新"


async def test_confirm_token_honors_update_limit_clamp(session):
    """UPDATE ... LIMIT 的确认要按夹逼后的行数比对（审计 M7 缺口）。

    预览把 affected_rows 夹到 LIMIT（2），确认时重数得到 3；不夹逼就会
    把正常确认误判成「行数变了」→ 409。计数两侧必须同口径。
    """
    await _mk_table()
    _, p = await _seed(session)
    ds = await _mk_ds(session, p, "alice")
    body = {
        "op_type": "db_query", "datasource_id": ds,
        "sql_text": f"UPDATE `{TBL}` SET name = 'x' WHERE name LIKE 'u%' LIMIT 2",
        "timeout_ms": 5000, "max_rows": 10, "is_write": True,
    }
    async with _client() as c:
        r1 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"), json=body)
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["affected_rows"] == 2, d1
        r2 = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={**body, "confirm_write": True,
                  "confirm_token": d1["confirm_token"]})
    assert r2.status_code == 200, r2.text
    assert await _count("x") == 2


# ---------------------------------------------------------------------------
# 审计 P1-1（Task 6 fix）：preview 装载点在数据源/URL 校验**之后**
# 归属 404 不抢「请先选择数据源 / 请先填写 URL」的可操作 400。
# ---------------------------------------------------------------------------

async def test_preview_invalid_api_id_does_not_preempt_datasource_error(session):
    """db 分支：无效 api_id + 缺数据源 → 400 请先选择数据源（非 404）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "db_query", "api_id": 999999,
                  "sql_text": "SELECT 1",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400, r.text
    assert "数据源" in r.text, r.text
    assert r.json().get("error") == "bad_request", r.text


async def test_preview_invalid_api_id_does_not_preempt_url_error(session):
    """http 分支：无效 api_id + 空 URL → 400 请先填写 URL（非 404）。
    审计实测（旧实现）：装载在 URL 检查前，404 归属错误抢占。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "http_request", "api_id": 999999,
                  "http_url": "",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    assert r.status_code == 400, r.text
    assert "URL" in r.text, r.text
    assert r.json().get("error") == "bad_request", r.text


async def test_preview_http_with_global_var_renders(session):
    """http 分支装载后：合法 ${vars.global.*} 预览渲染成功（原缺陷是
    http 分支不装载 → 400 undefined）。本机保留地址会被 SSRF 闸拦，
    所以值落在可出站的公网示例 IP 上，只验证渲染不真发。"""
    from app.models.bank_variable import BankVariable
    _, p = await _seed(session)
    row = BankVariable(project_id=p.id, api_id=None, scope="global",
                       name="path", value="a/b")
    session.add(row)
    await session.commit()
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview",
            headers=_bearer("alice"),
            json={"op_type": "http_request",
                  "http_url": "https://93.184.216.34/${vars.global.path}",
                  "timeout_ms": 5000, "max_rows": 10, "is_write": False},
        )
    # 渲染成功后真实外呼被测试环境断网/超时终止也无妨：不是 400 undefined
    # 即证明装载生效（渲染值进 _safe_url 之前的链路）。
    body = r.text
    assert "varRefs.undefined" not in body, body[:300]
