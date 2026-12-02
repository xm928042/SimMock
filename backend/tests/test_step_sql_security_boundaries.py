"""前置/后置步骤 SQL 安全边界、AI 内部探测通道与 Mock 写步骤双重门测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
import tempfile

import aiosqlite
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.errors import AppError
from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.project_token import ProjectApiToken
from app.models.request_log import RequestLog
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret
import app.services.step_runner as sr
from app.services.step_runner import (
    derive_count_sql,
    run_db_query,
    run_internal_schema_digest_query,
    validate_readonly_sql,
    validate_write_sql,
)


def _bearer(username: str, *, sv: int = 0) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username, session_version=sv)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# 1. 系统库 / 系统表 / 系统变量 / 高危函数拦截（只读 + 写闸门）
# ---------------------------------------------------------------------------

FORBIDDEN_SQL_VECTORS = [
    # MySQL 系统库与系统变量
    ("SELECT * FROM mysql.user", "mysql", "mydb", "mysql.user"),
    ("SELECT * FROM `mysql`.`user`", "mysql", "mydb", "反引号 mysql.user"),
    ("SELECT * FROM mysql/**/./**/user", "mysql", "mydb", "注释拆词 mysql.user"),
    ("SELECT * FROM information_schema.tables", "mysql", "mydb", "mysql information_schema"),
    ("SELECT * FROM `INFORMATION_SCHEMA`.`COLUMNS`", "mysql", "mydb", "大写反引号 information_schema"),
    ("SELECT * FROM performance_schema.threads", "mysql", "mydb", "performance_schema"),
    ("SELECT * FROM sys.session", "mysql", "mydb", "mysql sys schema"),
    ("SELECT @@version", "mysql", "mydb", "mysql @@version"),
    ("SELECT @@global.secure_file_priv", "mysql", "mydb", "mysql @@global"),
    ("SELECT @@datadir", None, None, "无方言 @@datadir"),
    ("SELECT 1 UNION TABLE mysql.user", "mysql", "mydb", "UNION TABLE mysql.user"),
    ("SELECT sys_eval('id')", "mysql", "mydb", "mysql sys_eval UDF"),
    # PostgreSQL 系统目录、隐式系统表、高危函数与 COPY
    ("SELECT * FROM pg_catalog.pg_settings", "postgres", "appdb", "pg_catalog.pg_settings"),
    ('SELECT * FROM "pg_catalog"."pg_roles"', "postgres", "appdb", "引号 pg_catalog.pg_roles"),
    ("SELECT * FROM pg_shadow", "postgres", "appdb", "pg_shadow 无前缀"),
    ("SELECT * FROM pg_settings", "postgres", "appdb", "pg_settings 无前缀"),
    ("SELECT * FROM pg_roles", "postgres", "appdb", "pg_roles 无前缀"),
    ("SELECT * FROM pg_authid", "postgres", "appdb", "pg_authid 无前缀"),
    ("SELECT * FROM information_schema.columns", "postgres", "appdb", "pg information_schema"),
    ("SELECT current_setting('data_directory')", "postgres", "appdb", "current_setting"),
    ("SELECT set_config('log_statement', 'all', false)", "postgres", "appdb", "set_config"),
    ("SELECT pg_read_file('/etc/passwd')", "postgres", "appdb", "pg_read_file"),
    ("SELECT pg_read_file/**/('/etc/passwd')", "postgres", "appdb", "注释拆词 pg_read_file"),
    ("SELECT pg_ls_dir('.')", "postgres", "appdb", "pg_ls_dir"),
    ("SELECT lo_export(1234, '/tmp/x')", "postgres", "appdb", "lo_export"),
    ("SELECT * FROM dblink('host=127.0.0.1', 'SELECT 1') AS t(a int)", "postgres", "appdb", "dblink"),
    ("COPY users TO '/tmp/u.csv'", "postgres", "appdb", "COPY TO"),
    # SQLite 元数据表、表值 pragma 与文件函数
    ("SELECT * FROM sqlite_master", "sqlite", ":memory:", "sqlite_master"),
    ("SELECT * FROM sqlite_schema", "sqlite", ":memory:", "sqlite_schema"),
    ("SELECT * FROM [sqlite_master]", "sqlite", ":memory:", "方括号 sqlite_master"),
    ('SELECT * FROM "sqlite_temp_master"', "sqlite", ":memory:", "双引号 sqlite_temp_master"),
    ("SELECT * FROM sqlite_custom_internal", "sqlite", ":memory:", "sqlite_ 保留前缀"),
    ("SELECT * FROM pragma_database_list", "sqlite", ":memory:", "pragma_database_list 无括号"),
    ("SELECT * FROM pragma_table_info('users')", "sqlite", ":memory:", "pragma_table_info 函数"),
    ("SELECT readfile('/etc/passwd')", "sqlite", ":memory:", "sqlite readfile"),
    ("SELECT load_extension('/tmp/evil.so')", "sqlite", ":memory:", "sqlite load_extension"),
    # 跨库访问
    ("SELECT * FROM other_db.users", "mysql", "mydb", "MySQL 显式跨库"),
    ("SELECT * FROM `other_db`.`users`", "mysql", "mydb", "MySQL 反引号跨库"),
    ("SELECT * FROM users u, other_db.orders o", "mysql", "mydb", "MySQL 逗号多表跨库"),
    ("SELECT * FROM users u JOIN other_db.orders o ON u.id = o.uid", "mysql", "mydb", "MySQL JOIN 跨库"),
    ("SELECT * FROM (other_db.orders)", "mysql", "mydb", "MySQL 括号表因子跨库"),
    ("SELECT other_db.orders.id FROM users", "mysql", "mydb", "MySQL 三段式列引用跨库"),
    ("SELECT * FROM other_db.public.orders", "postgres", "appdb", "PG 三段异库"),
    ("SELECT * FROM other_db.users", "sqlite", "/data/app.db", "SQLite 显式跨库"),
    ("SELECT * FROM [other_db].[users]", "sqlite", "/data/app.db", "SQLite 方括号跨库"),
    ("SELECT * FROM other_db.users", "mysql", "", "MySQL allowed_db 为空拒绝 2 段跨库"),
    ("SELECT * FROM other_db.users", "mysql", None, "MySQL allowed_db 为 None 拒绝 2 段跨库"),
    ("SELECT other_db.users.id FROM users", "mysql", "", "MySQL allowed_db 为空拒绝 3 段列引用"),
]


@pytest.mark.parametrize(
    "sql,db_type,allowed_db,label",
    FORBIDDEN_SQL_VECTORS,
    ids=[v[3] for v in FORBIDDEN_SQL_VECTORS],
)
def test_readonly_gate_rejects_security_boundaries(sql, db_type, allowed_db, label):
    with pytest.raises(AppError):
        validate_readonly_sql(sql, db_type, allowed_db=allowed_db)


FORBIDDEN_WRITE_VECTORS = [
    ("INSERT INTO t SELECT user FROM mysql.user", "mysql", "mydb", "写路径夹带 mysql.user"),
    ("UPDATE other_db.users SET a=1", "mysql", "mydb", "写路径 MySQL 跨库"),
    ("DELETE FROM other_db.users WHERE id=1", "sqlite", "/data/app.db", "写路径 SQLite 跨库"),
    ("UPDATE users SET bio = pg_read_file('/etc/passwd')", "postgres", "appdb", "写路径 PG 读文件函数"),
    ("UPDATE users SET bio = @@version", "mysql", "mydb", "写路径 MySQL 系统变量"),
    ("UPDATE other_db.users SET a=1", "mysql", "", "写路径 MySQL allowed_db 为空拒绝"),
]


@pytest.mark.parametrize(
    "sql,db_type,allowed_db,label",
    FORBIDDEN_WRITE_VECTORS,
    ids=[v[3] for v in FORBIDDEN_WRITE_VECTORS],
)
def test_write_gate_rejects_security_boundaries(sql, db_type, allowed_db, label):
    with pytest.raises(AppError):
        validate_write_sql(sql, db_type, allowed_db=allowed_db)


ALLOWED_SQL_VECTORS = [
    ("SELECT * FROM mydb.users", "mysql", "mydb", "MySQL 同库显式限定"),
    ("SELECT mydb.users.id FROM mydb.users", "mysql", "mydb", "MySQL 同库三段式列引用"),
    ("SELECT u.id FROM users u WHERE u.id = :request.query.mysql", "mysql", "mydb", "占位名含 mysql 不误杀"),
    ("SELECT sys.id FROM sys_config sys WHERE sys.id = 1", "mysql", "mydb", "表别名恰好叫 sys"),
    ("SELECT EXTRACT(YEAR FROM u.created_at), TRIM(BOTH 'x' FROM u.name) FROM users u", "mysql", "mydb", "EXTRACT/TRIM 含 FROM 不误杀"),
    ("SELECT 'mysql.user' AS s, '@@version' AS v, 'pg_read_file()' AS f", "mysql", "mydb", "字符串字面量不误杀"),
    ("SELECT 1 -- FROM mysql.user", "mysql", "mydb", "行注释不误杀"),
    ("SELECT * FROM main.users", "sqlite", "/data/app.db", "SQLite main 放行"),
    ("SELECT * FROM temp.tmp_items", "sqlite", "/data/app.db", "SQLite temp 放行"),
    ("SELECT * FROM public.orders", "postgres", "appdb", "PG public schema 放行"),
    ("SELECT public.orders.id FROM tenant_a.orders", "postgres", "appdb", "PG 业务 schema 三段列引用放行"),
    ("SELECT * FROM docs WHERE body_tsv @@ to_tsquery('english', 'mock')", "postgres", "appdb", "PG @@ 全文检索放行"),
    ("SELECT arr[1:3] FROM items", "postgres", "appdb", "PG 数组切片放行"),
    ("SELECT arr[1:3] FROM items", None, None, "无方言数组切片不误判为方括号标识符"),
    ("SELECT * FROM users", "mysql", "", "MySQL allowed_db 为空时单段表名放行"),
]


@pytest.mark.parametrize(
    "sql,db_type,allowed_db,label",
    ALLOWED_SQL_VECTORS,
    ids=[v[3] for v in ALLOWED_SQL_VECTORS],
)
def test_readonly_gate_allows_legitimate_queries(sql, db_type, allowed_db, label):
    assert validate_readonly_sql(sql, db_type, allowed_db=allowed_db), f"误杀合法查询：{label}"


# ---------------------------------------------------------------------------
# 2. AI 内部通道实跑 + 用户路径仍拒绝系统表
# ---------------------------------------------------------------------------


async def test_internal_schema_digest_channel_works_while_user_query_blocked(tmp_path):
    dbf = str(tmp_path / "digest.db")
    async with aiosqlite.connect(dbf) as db:
        await db.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount REAL)")
        await db.commit()
    ds = DataSource(
        project_id=1, name="sq", db_type="sqlite", host="localhost",
        database_name=dbf, username="-", password_enc=encrypt_secret(""),
    )
    res = await run_internal_schema_digest_query(ds)
    cols = {(r["TABLE_NAME"], r["COLUMN_NAME"]) for r in res["rows"]}
    assert ("orders", "id") in cols and ("orders", "amount") in cols

    # 用户侧同一条 SQL 或查 sqlite_master 仍被闸门拒绝
    with pytest.raises(AppError):
        await run_db_query(ds, "SELECT * FROM sqlite_master", 5000, 10)
    with pytest.raises(AppError):
        await run_db_query(
            ds, "SELECT * FROM pragma_table_list", 5000, 10,
        )


# ---------------------------------------------------------------------------
# 3. Mock 前后置写入双重门（全局开关 + API Token / 成员 JWT）
# ---------------------------------------------------------------------------


async def _seed_mock_write_fixture(session, db_dir: str, *, phase: str = "pre"):
    dbf = os.path.join(db_dir, f"mw_{phase}.db")
    async with aiosqlite.connect(dbf) as db:
        await db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
        await db.execute("INSERT INTO t (name) VALUES ('init')")
        await db.commit()

    owner = User(username=f"own_{phase}", password_hash=hash_password("p"), session_version=2)
    writer = User(username=f"wrt_{phase}", password_hash=hash_password("p"), session_version=0)
    viewer = User(username=f"vwr_{phase}", password_hash=hash_password("p"), session_version=0)
    outsider = User(username=f"out_{phase}", password_hash=hash_password("p"), session_version=0)
    session.add_all([owner, writer, viewer, outsider])
    await session.flush()

    proj = Project(code=f"mw_{phase}", name=f"mw_{phase}", owner_id=owner.id, is_public=True)
    session.add(proj)
    await session.flush()
    session.add_all([
        ProjectMember(project_id=proj.id, user_id=writer.id, role="member"),
        ProjectMember(project_id=proj.id, user_id=viewer.id, role="viewer"),
    ])

    ds = DataSource(
        project_id=proj.id, name="sq", db_type="sqlite", host="localhost",
        database_name=dbf, username="-", password_enc=encrypt_secret(""),
    )
    session.add(ds)
    await session.flush()

    op = BankOperation(
        project_id=proj.id, name="写库操作", op_type="db_query", datasource_id=ds.id,
        sql_text="UPDATE t SET name='written' WHERE id=1",
        capture_rules=[{"var": "cnt", "path": "$.row_count"}],
        is_write=True,
    )
    session.add(op)
    await session.flush()

    step_cfg = [{"op_id": op.id}]
    api = Api(
        project_id=proj.id, directory_id=0, method="GET", path="/hit",
        match_type="exact", name="hit",
        pre_steps=step_cfg if phase == "pre" else None,
        post_steps=step_cfg if phase == "post" else None,
    )
    session.add(api)
    await session.flush()
    session.add(ApiExample(
        api_id=api.id, name="默认", is_default=True,
        response_format="json", response_body='{"ok": true}',
    ))
    await session.commit()
    return dbf, proj, op, api, owner, writer, viewer, outsider


async def _db_name(dbf: str) -> str:
    async with aiosqlite.connect(dbf) as db:
        row = await (await db.execute("SELECT name FROM t WHERE id=1")).fetchone()
    return row[0]


async def test_mock_write_steps_dual_gate_pre_and_post(session):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="sm_") as db_dir:
        dbf, proj, op, api, owner, writer, viewer, outsider = await _seed_mock_write_fixture(
            session, db_dir, phase="pre"
        )
        # 预置各类项目 Token
        raw_write = "smp_test_write_token_valid_123456"
        raw_read = "smp_test_read_token_valid_123456"
        raw_revoked = "smp_test_revoked_token_123456"
        raw_expired = "smp_test_expired_token_123456"
        session.add_all([
            ProjectApiToken(
                project_id=proj.id, name="w",
                token_hash=hashlib.sha256(raw_write.encode()).hexdigest(), scopes="write",
            ),
            ProjectApiToken(
                project_id=proj.id, name="r",
                token_hash=hashlib.sha256(raw_read.encode()).hexdigest(), scopes="read",
            ),
            ProjectApiToken(
                project_id=proj.id, name="rev",
                token_hash=hashlib.sha256(raw_revoked.encode()).hexdigest(), scopes="write",
                revoked=True,
            ),
            ProjectApiToken(
                project_id=proj.id, name="exp",
                token_hash=hashlib.sha256(raw_expired.encode()).hexdigest(), scopes="write",
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            ),
        ])
        await session.commit()

        async with _client() as c:
            # 1. 全局开关默认关闭：即便带有效 write token 也拒绝，DB 0 变更
            r = await c.get(f"/mock/{proj.code}/hit", headers={"X-Mock-Token": raw_write})
            assert r.status_code == 500 and r.json()["error"] == "pre_steps_failed"
            assert r.json()["code"] == "forbidden"
            assert await _db_name(dbf) == "init"

            # 开启全局开关
            session.add(SystemSetting(key="mock_allow_write_steps", value="true"))
            await session.commit()

            # 2. 匿名 / read token / 吊销 / 过期 / viewer / outsider / 过期 session_version JWT 全拒
            bad_headers = [
                {},
                {"X-Mock-Token": raw_read},
                {"X-Mock-Token": raw_revoked},
                {"X-Mock-Token": raw_expired},
                {"Authorization": f"Bearer {raw_read}"},
                _bearer(viewer.username),
                _bearer(outsider.username),
                _bearer(owner.username, sv=1),  # 单点登录旧 session_version
            ]
            for hdr in bad_headers:
                r_bad = await c.get(f"/mock/{proj.code}/hit", headers=hdr)
                assert r_bad.status_code == 500 and r_bad.json()["error"] == "pre_steps_failed", hdr
                assert r_bad.json()["code"] == "forbidden", hdr
                assert await _db_name(dbf) == "init"

            # 3. X-Mock-Token 放行并脱敏不入日志
            r_ok = await c.get(f"/mock/{proj.code}/hit", headers={"X-Mock-Token": raw_write})
            assert r_ok.status_code == 200, r_ok.text
            assert await _db_name(dbf) == "written"

            # 复位并测 Authorization: Bearer write token 与写成员 JWT
            async with aiosqlite.connect(dbf) as db:
                await db.execute("UPDATE t SET name='init' WHERE id=1")
                await db.commit()
            r_ok2 = await c.get(f"/mock/{proj.code}/hit", headers={"Authorization": f"Bearer {raw_write}"})
            assert r_ok2.status_code == 200
            assert await _db_name(dbf) == "written"

            async with aiosqlite.connect(dbf) as db:
                await db.execute("UPDATE t SET name='init' WHERE id=1")
                await db.commit()
            r_ok3 = await c.get(f"/mock/{proj.code}/hit", headers=_bearer(writer.username))
            assert r_ok3.status_code == 200
            assert await _db_name(dbf) == "written"

            # 日志中 X-Mock-Token 必须脱敏
            logs = (await session.execute(
                select(RequestLog).where(RequestLog.project_id == proj.id)
            )).scalars().all()
            assert logs
            for lg in logs:
                hdrs = lg.request_headers or {}
                for k, v in hdrs.items():
                    if str(k).lower() == "x-mock-token":
                        assert v == "***"
                assert raw_write not in str(hdrs)


async def test_mock_post_write_optional_skipped_and_required_blocked(session):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="sm_") as db_dir:
        dbf, proj, op, api, owner, writer, viewer, outsider = await _seed_mock_write_fixture(
            session, db_dir, phase="post"
        )
        session.add(SystemSetting(key="mock_allow_write_steps", value="true"))
        await session.commit()

        async with _client() as c:
            # 后置必填写步匿名 → post_steps_failed + DB 未改
            r = await c.get(f"/mock/{proj.code}/hit")
            assert r.status_code == 500 and r.json()["error"] == "post_steps_failed"
            assert await _db_name(dbf) == "init"

            # 后置可选写步匿名 → 200 + skipped + DB 未改
            api.post_steps = [{"op_id": op.id, "required": False, "fallback": {"cnt": -1}}]
            await session.commit()
            r_opt = await c.get(f"/mock/{proj.code}/hit")
            assert r_opt.status_code == 200, r_opt.text
            assert await _db_name(dbf) == "init"

            # 带 owner JWT（sv=2） → 真实执行后置写
            r_ok = await c.get(f"/mock/{proj.code}/hit", headers=_bearer(owner.username, sv=2))
            assert r_ok.status_code == 200
            assert await _db_name(dbf) == "written"


def test_derive_count_sql_forwards_dialect_and_allowed_db():
    cnt_sql, clamp = derive_count_sql(
        "UPDATE docs SET x=1 WHERE body_tsv @@ to_tsquery('english', 'a')",
        "postgres",
        allowed_db="appdb",
    )
    assert cnt_sql.startswith("SELECT COUNT(*) AS _cnt FROM docs WHERE ")
    assert clamp is None
    with pytest.raises(AppError):
        derive_count_sql("UPDATE other_db.users SET a=1 WHERE id=1", "mysql", allowed_db="mydb")


def test_write_gate_allows_on_duplicate_key_and_do_update_qualified_columns():
    assert validate_write_sql(
        "INSERT INTO users (id, name) VALUES (1, 'a') ON DUPLICATE KEY UPDATE users.name = 'b'",
        "mysql",
        allowed_db="mydb",
    )
    assert validate_write_sql(
        "INSERT INTO public.users (id, name) VALUES (1, 'a') ON CONFLICT (id) DO UPDATE SET name = 'b'",
        "postgres",
        allowed_db="appdb",
    )
    with pytest.raises(AppError):
        validate_write_sql(
            "INSERT INTO users (id, name) VALUES (1, 'a') ON DUPLICATE KEY UPDATE other_db.users.name = 'b'",
            "mysql",
            allowed_db="mydb",
        )
