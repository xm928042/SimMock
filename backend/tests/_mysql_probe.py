"""MySQL 测试脚手架（tests/ 内部共用，不进产品代码）。

为什么单独一个文件：建库/授权/导入建表脚本这段逻辑由多个 MySQL 实跑测试共用
（``test_schema_sql_guards.py`` / ``test_bank_variable_cascade.py`` /
``test_cascade_zero_fk.py`` / ``test_comment_cascade.py`` / ``test_fk_orphans.py``
等）。抽到这里之后，各测试模块统一复用，不彼此耦合。

这里只放「建/删临时库 + 连接串 + 导入 simmock_schema.sql + 临时切换 db_url」
这类机械件（含 CI mysql service 不带 ``MYSQL_USER`` 时显式自建账号并授权，
避免裸 GRANT 撞 1410）。

账号口径：连服务用 **root**（建库需要 CREATE DATABASE，mockuser 没有），
连库用 **mockuser/mockpass**（与 ``dev-start.sh`` 的 ``MYSQL_USER``/
``MYSQL_PASSWORD`` 约定一致）。``_recreate_mysql_db`` 会**幂等自建**
mockuser 再授权，所以不再要求「容器启动时带了 mockuser」。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlparse

# 与 dev-start.sh / conftest 的默认约定一致；环境变量可覆盖（换端口/密码时用）。
MYSQL_HOST = os.environ.get("SIMMOCK_MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.environ.get("SIMMOCK_MYSQL_PORT", "13306"))
MYSQL_ROOT_PASSWORD = os.environ.get("SIMMOCK_MYSQL_ROOT_PASSWORD", "root")

# 连库账号：容器没带 MYSQL_USER 时由 _recreate_mysql_db 现建。
MYSQL_TEST_USER = os.environ.get("SIMMOCK_MYSQL_USER", "mockuser")
MYSQL_TEST_PASSWORD = os.environ.get("SIMMOCK_MYSQL_PASSWORD", "mockpass")

# 建 mockuser 的三条语句。必须逐条执行、且 ALTER USER 不能省：
# - CREATE USER IF NOT EXISTS：账号已存在时是 no-op（幂等）
# - ALTER USER ... IDENTIFIED BY：账号存在但密码不同（别人建的）时对齐密码，
#   否则下面连库会 1045 Access denied，且报错离根因很远
# - GRANT：最后才授权（先建号再授权，避免 1410）
_CREATE_USER_SQL = (
    f"CREATE USER IF NOT EXISTS '{MYSQL_TEST_USER}'@'%' "
    f"IDENTIFIED BY '{MYSQL_TEST_PASSWORD}'",
    f"ALTER USER '{MYSQL_TEST_USER}'@'%' "
    f"IDENTIFIED BY '{MYSQL_TEST_PASSWORD}'",
)

# 库名白名单：这些库名会被拼进 DDL 语句，必须是测试自己造的临时库名。
# 形如 simmock_<字母数字下划线>（真实用到的有 simmock_0037tmp_h、simmock_reqlogtmp、
# simmock_cascade_nofk、simmock_test_gw0 …）。不匹配就炸在入口处，而不是让一个
# 手滑的库名拼进 DROP/CREATE/GRANT。
_DB_NAME_RE = re.compile(r"^simmock_[A-Za-z0-9_]+$")


def _check_db_name(db: str) -> str:
    """校验库名（拼进 DDL 的字符串，宁可在入口处就炸）。"""
    if not _DB_NAME_RE.match(db):
        raise ValueError(
            f"库名 {db!r} 不合法：必须匹配 {_DB_NAME_RE.pattern}"
            "（该名字会被拼进 DROP/CREATE/GRANT 语句）")
    return db


def _root_connect_kwargs() -> dict:
    """root 连接参数（建库/删库/授权用）。"""
    return {"host": MYSQL_HOST, "port": MYSQL_PORT, "user": "root",
            "password": MYSQL_ROOT_PASSWORD, "autocommit": True}


def _describe(exc: BaseException) -> str:
    """把驱动异常压成一行可读文本（含错误号，便于对上 MySQL 文档）。

    ``args`` 为空元组时（``TimeoutError()`` / ``Exception()`` 这类无参构造）
    不能直接下标 —— helper 的承诺就是"失败给可读错误"，这里抛 IndexError
    会让调用方的 ``raise RuntimeError(...) from exc`` 永远到不了，
    用户看到的恰好是本 helper 想消灭的那种读不出「该做什么」的报错。
    """
    code = (getattr(exc, "args", ()) or (None,))[0]
    if isinstance(code, int):
        return f"MySQL 错误 {code}: {exc}"
    return f"{exc.__class__.__name__}: {exc}"


async def _recreate_mysql_db(db: str) -> None:
    """root 重建临时库 `db` 并授权 mockuser（幂等自建该账号）。

    原本这里是裸 ``GRANT ALL PRIVILEGES ON `db`.* TO 'mockuser'@'%'``，
    隐含前提「容器启动时带了 mockuser」。CI 的 mysql service 只设
    ``MYSQL_ROOT_PASSWORD`` + ``MYSQL_DATABASE``，没有 ``MYSQL_USER``，
    于是 GRANT 撞 1410（root 不能靠 GRANT 隐式建号）—— 迁移/级联脚手架
    三个文件在 CI 上全红，而本地因 ``dev-start.sh`` 带 ``MYSQL_USER``
    永远看不出。现在按 CREATE USER IF NOT EXISTS + ALTER USER + GRANT
    显式自建，CI 侧也补了 MYSQL_USER/MYSQL_PASSWORD 双保险。

    失败时抛 ``RuntimeError`` 并带上能照做的上下文（host/port/db/账号），
    不吞异常 —— 这个 helper 正被「删用户 / 干净环境」场景调用，静默失败
    会让后面的用例以「库不存在」这种离根因很远的形态红。
    """
    _check_db_name(db)
    import aiomysql

    try:
        conn = await aiomysql.connect(**_root_connect_kwargs())
    except Exception as exc:
        raise RuntimeError(
            f"连不上 MySQL {MYSQL_HOST}:{MYSQL_PORT}（root，{_describe(exc)}）"
            f"——无法建临时库 `{db}`。测试脚手架要用 root 建库"
            "（mockuser 没有 CREATE DATABASE 权限）；本地起容器："
            "docker start simmock-mysql"
        ) from exc
    try:
        async with conn.cursor() as cur:
            await cur.execute(f"DROP DATABASE IF EXISTS `{db}`")
            await cur.execute(
                f"CREATE DATABASE `{db}` CHARACTER SET utf8mb4 "
                "COLLATE utf8mb4_unicode_ci")
            for stmt in _CREATE_USER_SQL:
                await cur.execute(stmt)
            await cur.execute(
                f"GRANT ALL PRIVILEGES ON `{db}`.* TO "
                f"'{MYSQL_TEST_USER}'@'%'")
    except Exception as exc:
        raise RuntimeError(
            f"建临时库 `{db}` 失败（{MYSQL_HOST}:{MYSQL_PORT}，root，"
            f"{_describe(exc)}）—— scaffold 无法继续。若报 1410/1045，"
            "检查 root 密码（SIMMOCK_MYSQL_ROOT_PASSWORD）与账号口令"
            "（SIMMOCK_MYSQL_USER / SIMMOCK_MYSQL_PASSWORD）。"
        ) from exc
    finally:
        conn.close()


async def _drop_mysql_db(db: str) -> None:
    """root 删临时库 `db`（失败同样给出可读上下文，不吞）。"""
    _check_db_name(db)
    import aiomysql

    try:
        conn = await aiomysql.connect(**_root_connect_kwargs())
    except Exception as exc:
        raise RuntimeError(
            f"连不上 MySQL {MYSQL_HOST}:{MYSQL_PORT}（root，{_describe(exc)}）"
            f"——临时库 `{db}` 没能回收，请手动 DROP，别让它越积越多。"
        ) from exc
    try:
        async with conn.cursor() as cur:
            await cur.execute(f"DROP DATABASE IF EXISTS `{db}`")
    except Exception as exc:
        raise RuntimeError(
            f"删临时库 `{db}` 失败（{MYSQL_HOST}:{MYSQL_PORT}，root，"
            f"{_describe(exc)}）——请手动 DROP DATABASE `{db}`。"
        ) from exc
    finally:
        conn.close()


def _mysql_urls(db: str) -> tuple[str, str]:
    """临时库的 (async, sync) 连接串 —— 走 mockuser，不直接用 root。"""
    _check_db_name(db)
    async_url = (f"mysql+aiomysql://{MYSQL_TEST_USER}:{MYSQL_TEST_PASSWORD}@"
                 f"{MYSQL_HOST}:{MYSQL_PORT}/{db}")
    sync_url = (f"mysql+pymysql://{MYSQL_TEST_USER}:{MYSQL_TEST_PASSWORD}@"
                f"{MYSQL_HOST}:{MYSQL_PORT}/{db}")
    return async_url, sync_url


def mysql_reachable() -> bool:
    """TCP 探活：只问「MySQL 服务在不在」，不建连接、不账号认证。

    给 ``_skip_if_no_mysql`` 用：端口不通时 skip 而不是 fail ——「本机没起
    MySQL」不是代码回归，混在同一个红色信号里会掩盖真问题。
    """
    import socket

    try:
        with socket.create_connection((MYSQL_HOST, MYSQL_PORT), timeout=3):
            return True
    except OSError:
        return False


def _set_async_db_url(async_url: str) -> str | None:
    """临时切换全局 SIMMOCK_DB_URL 并清 settings 缓存，返回旧值用于还原。"""
    from app.config import get_settings

    old = os.environ.get("SIMMOCK_DB_URL")
    os.environ["SIMMOCK_DB_URL"] = async_url
    get_settings.cache_clear()
    return old


def _restore_db_url(old: str | None) -> None:
    """还原 SIMMOCK_DB_URL 并清 settings 缓存。"""
    from app.config import get_settings

    if old is None:
        os.environ.pop("SIMMOCK_DB_URL", None)
    else:
        os.environ["SIMMOCK_DB_URL"] = old
    get_settings.cache_clear()


def _apply_schema_sql(sync_url: str, schema_path: Path | None = None) -> None:
    """用 pymysql 多语句模式把 simmock_schema.sql 导入给定 MySQL 测试库。"""
    import pymysql
    from pymysql.constants import CLIENT

    path = schema_path or (Path(__file__).resolve().parents[2] / "simmock_schema.sql")
    sql = path.read_text(encoding="utf-8")
    parsed = urlparse(sync_url)
    db_name = parsed.path.lstrip("/")
    _check_db_name(db_name)

    conn = pymysql.connect(
        host=parsed.hostname or MYSQL_HOST,
        port=parsed.port or MYSQL_PORT,
        user=parsed.username or MYSQL_TEST_USER,
        password=parsed.password if parsed.password is not None else MYSQL_TEST_PASSWORD,
        database=db_name,
        charset="utf8mb4",
        autocommit=True,
        client_flag=CLIENT.MULTI_STATEMENTS,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            while cur.nextset():
                pass
    finally:
        conn.close()
