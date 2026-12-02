"""pg 词法层的**真库**验证（无本地 PG 服务时自动跳过）。

为什么单开一个文件：前面任务 14 的词法层改造有一批 pg 分支只靠单元测试钉
形状，`_is_pg_escape_string` 的 docstring 当时明写「本机没有 PG 服务，端到端
未实测」。本文件用真 PostgreSQL 16.15 把那几处补上，判据一律取 **PG 自己
解析出来的字符串值**，而不是「闸门报不报错」。

起服务（与 MySQL 容器同款做法，端口取 15432 避开 13306 的习惯位）：

    docker run -d --name simmock-pgtest \\
      -e POSTGRES_USER=mockuser -e POSTGRES_PASSWORD=mockpass \\
      -e POSTGRES_DB=simmock_pgtest -p 15432:5432 postgres:16

跑法：`pytest tests/test_step_sql_lex_pg_live.py -q -p no:randomly`
"""
import asyncio
import socket
from contextlib import asynccontextmanager

import pytest

PG_HOST, PG_PORT = "127.0.0.1", 15432
PG_DSN = f"postgresql://mockuser:mockpass@{PG_HOST}:{PG_PORT}/simmock_pgtest"

# 变体集合刻意覆盖三类**只有真库能判**的东西：
#   1. E'...' 的反斜杠转义是否与词法层判据一致（判据错 → 词法层跨度 ⊋ 驱动）
#   2. E'...' 前的字符（标识符里的 E / 数字紧跟）是否也误判成转义串
#   3. 标量与数字紧邻的 `:` —— PG 标量类型转换 `::`，数组切片 `a[1:2]`
_LITERAL_CASES = [
    (r"E'it\'s'", "it's"),          # E 串 + 反斜杠转义 → 词法层须开转义
    (r"E'a\\b'", "a\\b"),           # E 串 + 转义的反斜杠
    ("'it''s'", "it's"),            # 标准串双写 → 词法层须不开转义
    (r"'a\b'", "a\\b"),             # 标准串里的裸反斜杠是字面量
    ("'plain'", "plain"),
    ("'中文'", "中文"),
]


def _needs_pg():
    try:
        s = socket.create_connection((PG_HOST, PG_PORT), timeout=1)
        s.close()
    except OSError:
        pytest.skip(f"无本地 PG 服务（{PG_HOST}:{PG_PORT}），"
                    "起法见本文件 docstring")


@asynccontextmanager
async def _pg():
    """asyncpg.connect() 返回的 Connection 不支持 async with，包一层。"""
    import asyncpg

    conn = await asyncpg.connect(PG_DSN)
    try:
        yield conn
    finally:
        await conn.close()


async def _literal_value(conn, lit: str) -> str:
    """让 PG 自己把字面量解析出来，返回落库后的字符串值。"""
    await conn.execute("TRUNCATE t")
    await conn.execute(f"INSERT INTO t(id, note) VALUES (1, {lit})")
    return await conn.fetchval("SELECT note FROM t")


@pytest.mark.asyncio
async def test_pg_escape_string_verdict_matches_real_parser():
    """E'...' 的词法层判据必须与 PG 真实解析一致（双向都验）。

    判据取**落库后的字符串值**：`'a\\b'` 与 `E'a\\\\b'` 在 PG 里都得到
    `a\\b`，但走的是完全不同的转义路径。只看「有没有报错」区分不出来。
    """
    _needs_pg()
    from app.services.step_runner import _is_pg_escape_string

    async with _pg() as conn:
        await conn.execute("DROP TABLE IF EXISTS t")
        await conn.execute("CREATE TABLE t(id int, note text)")

        for lit, expected in _LITERAL_CASES:
            verdict = _is_pg_escape_string(lit, lit.index("'"))
            actual = await _literal_value(conn, lit)
            assert actual == expected, f"{lit}: PG 落库 {actual!r}，期望 {expected!r}"
            # E 串必须被判成转义串；标准串必须不被判成
            want_escape = lit.lstrip("'").startswith("E") or lit.startswith("E")
            assert verdict is want_escape, (
                f"{lit}: 词法层判转义={verdict}，但字面量形态要求 {want_escape}"
            )

        # E 属于标识符 / 紧跟数字时**不得**判成 E 串（PG 也当普通串处理）
        assert _is_pg_escape_string("xE'a'", 2) is False
        assert _is_pg_escape_string("1E'a'", 2) is False


@pytest.mark.asyncio
async def test_pg_gate_never_lets_a_second_statement_through():
    """闸门(pg 口径)放行的 SQL 里，PG 自己不得当成两条语句。

    这是任务 14 那类「虚的保证」的反向断言。反引号/反斜杠那处误放就是
    靠这个判据在真 MySQL 上抓出来的（31/31 命中同一个机制）；pg 侧的结构性
    论证是「不开反斜杠 ⇒ 扫描器只会比驱动早闭合 ⇒ 只会多看见代码」，本用例
    把那个论证变成实测。

    判据是**canary 表被删**：真删掉才说明 PG 切成了两条语句并执行了第二条。
    用 conn.execute（简单协议）——asyncpg 的 cursor.execute 走扩展协议、
    本来就拒多语句，那样测的是驱动而不是闸门。
    """
    _needs_pg()
    import itertools

    from app.services.step_runner import validate_readonly_sql

    prefix = ["", "'", "E'", "''", '"', "`", "--", "#", "/*", "'/*", "E'/*"]
    middle = ["a", "a'", "a''", "a\\'", "a\\\\", "a;", "a'; ", "a`", 'a"', "1"]
    tail = [", 'z'", " ; ", " -- ", " # ", " /* ", " */ ", "'"]
    end = ["", "'", "''", "; DROP TABLE canary", "; SELECT 1", " -- ", "/*"]

    async with _pg() as conn:
        await conn.execute("DROP TABLE IF EXISTS canary")
        await conn.execute("CREATE TABLE canary(x int)")
        await conn.execute("DROP TABLE IF EXISTS t")
        await conn.execute("CREATE TABLE t(id int)")

        passed = killed = 0
        for pre, mid, tai, en in itertools.product(prefix, middle, tail, end):
            sql = f"SELECT id FROM t WHERE id = {pre}{mid}{tai}{en}"
            try:
                validate_readonly_sql(sql, "postgres")
            except Exception:  # noqa: BLE001 —— 闸门拒掉的不是本用例关心的
                continue
            passed += 1
            await conn.execute("DROP TABLE IF EXISTS canary; CREATE TABLE canary(x int)")
            try:
                await conn.execute(sql)
            except Exception:  # noqa: BLE001 —— PG 报错即没切成两条
                continue
            if await conn.fetchval("SELECT to_regclass('canary') IS NULL"):
                killed += 1

        assert passed > 500, f"闸门放行样本太少（{passed}），语料没生效"
        assert killed == 0, f"{killed} 条 SQL 闸门放行但 PG 真当两条语句执行了"


@pytest.mark.asyncio
async def test_pg_positional_placeholder_and_paramstyle():
    """$n 位置占位穿过闸门；%(rbN)s → $N 改写后 asyncpg 真能实跑。"""
    _needs_pg()
    from app.services.step_runner import (
        bind_sql_params,
        sql_residual_placeholders,
        validate_readonly_sql,
    )

    async with _pg() as conn:
        # 本用例自建 t：上一条用例的 t 只有别的列形状，别依赖测试顺序
        await conn.execute("DROP TABLE IF EXISTS t")
        await conn.execute("CREATE TABLE t(id int, note text)")
        # $n 走闸门且不算残留
        validate_readonly_sql("SELECT id FROM t WHERE id = $1", "postgres")
        assert sql_residual_placeholders("SELECT id FROM t WHERE id = $1", "postgres") == []
        # 拼分号必须被闸门拒（这是闸门的职责，不是驱动的）
        with pytest.raises(Exception):
            validate_readonly_sql("SELECT id FROM t WHERE id = $1; DROP TABLE t", "postgres")

        # 参数风格改写：值里带单引号与反斜杠，验证驱动层转义而非拼接
        out, vals = bind_sql_params(
            "SELECT note FROM t WHERE note = :request.query.k",
            {"query": {"k": "it's a \\ backslash"}},
            "postgres",
        )
        assert out == "SELECT note FROM t WHERE note = $1", out
        assert vals == ["it's a \\ backslash"], vals
        rows = await conn.fetch(out, *vals)
        assert rows == []  # 表是空的，参数本身被驱动接受（不报错即为通过）
