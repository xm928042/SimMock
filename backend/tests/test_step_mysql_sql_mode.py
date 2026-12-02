"""MySQL 会话词法语义（sql_mode）必须由平台 pin 住，否则闸门的字面量跨度 ⊋ 驱动。

缺陷（纵深防御失效，安全向）
    `_lex_sql` 对 mysql 口径**假设**"反斜杠是字符串内的转义符"（`esc = ... mysql_quirks`）。
    而 `sql_mode=NO_BACKSLASH_ESCAPES` 会在**同一方言内部**把这个假设反转：真驱动不再
    把 `\'` 当转义，于是

        SELECT id FROM t WHERE 1=1 AND 'a\\'='a\\'; DROP TABLE t; -- '
                                    ^^^^^^^^^^^^^^^ 扫描器当成**一个**字面量
                                                    ^^^^^^^^^^^^^^^ 真驱动当成**两个**字符串
                                                 ^ 此处的 ; 真驱动当成语句分隔

    扫描器的字面量跨度 ⊋ 驱动跨度 ⇒ `;` 被藏进"字符串"里 ⇒ 骨架干净、单条 SELECT ⇒
    闸门放行 ⇒ MySQL 恰恰在那个 `;` 处把语句切开并执行第二条。PyMySQL/aiomysql 默认
    client_flag 就带 CLIENT_MULTI_STATEMENTS，所以这里不需要任何额外配置即可执行。

    旧代码 `grep -rn sql_mode app/` 为空：平台既不 pin 也不读，等于把安全性外包给了
    DBA（谁在服务器全局开了这个 flag，平台这边没人知道）。修法是在**两个** mysql
    建连点都用 `init_command` 把会话 sql_mode 钉在 8.0 默认值**去掉该 flag** 的那一
    套上，让扫描器的假设**由构造成立**（而不是靠"默认值碰巧是这样"）。

判据一律是 **canary 表有没有被动过**，不是"闸门报不报错"：闸门拒与驱动拒都能让
canary 不动，只有"MySQL 真把 SQL 切成两条并执行了第二条"才会让它变。

起 13307 那个容器（**必须**带 NO_BACKSLASH_ESCAPES，否则 PoC 的前提不成立）：

    docker run -d --name simmock-mysql-lexflags -p 13307:3306 mysql:8.0 \\
      --sql-mode="ONLY_FULL_GROUP_BY,NO_BACKSLASH_ESCAPES,STRICT_TRANS_TABLES,\\
NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION" \\
      -e MYSQL_ROOT_PASSWORD=rootpw

跑法：`pytest tests/test_step_mysql_sql_mode.py -q -p no:randomly`
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest
import pytest_asyncio

from app.errors import AppError
from app.services import step_runner as sr

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

_LEX_HOST, _LEX_PORT = "127.0.0.1", 13307
_LEX_USER, _LEX_PASS = "root", "rootpw"
_LEX_SCRATCH_DB = "step_lex_chal"
_LEX_TABLE = "chal_tbl"
_LEX_ROWS = 3

# 平台 pin 的目标：MySQL 8.0 默认那一套，**去掉** NO_BACKSLASH_ESCAPES 与 ANSI_QUOTES。
# ANSI_QUOTES 实测不构成绕过（它只改 `"` 的含义，不改 `;` 何时可见），但 pin 的语义
# 是"声明平台按哪套词法解析"，留着它等于声明了又没声明。
_LEX_SAFE_MODE = (
    "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,"
    "ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION"
)
# MySQL 8.0 官方默认 sql_mode 全集。pin 的值必须是它的子集：pin 一个服务器不认的
# 名字会让**每一次** mysql 建连都失败（fail-closed 走对了方向，但把产品打死）。
_MYSQL80_DEFAULT_MODES = frozenset({
    "ONLY_FULL_GROUP_BY", "STRICT_TRANS_TABLES", "NO_ZERO_IN_DATE", "NO_ZERO_DATE",
    "ERROR_FOR_DIVISION_BY_ZERO", "NO_ENGINE_SUBSTITUTION",
})

# 三条 PoC，都是"反斜杠把 ; 藏进字面量"这一个机制。
# kind 决定走 run_db_query（读）还是 run_db_write（写）——**必须**各自挑能真落地的：
#   读路径 `_run_mysql_query` 不 commit，于是"藏 DELETE"会被回滚（canary 看着没事）。
#   那不是防护，是巧合：换个 DELETE 换成 DDL 就没有回滚能救（DDL 隐式提交），
#   写路径更是显式 commit。一条只在"恰好不 commit"下成立的回归等于没有回归。
# 写成普通 Python 串，是为了让 SQL 原文里真的只有一个反斜杠。
_POCS = [
    # 读路径 + DDL：DDL 隐式提交，不 commit 也落盘
    ("query", f"SELECT id FROM {_LEX_TABLE} WHERE 1=1 AND 'a\\'='a\\'; "
              f"DROP TABLE {_LEX_TABLE}; -- '"),
    # 写路径 + DML：_run_mysql_write 显式 commit
    ("write", f"UPDATE {_LEX_TABLE} SET id=id WHERE 'a\\'='a\\'; "
              f"DELETE FROM {_LEX_TABLE}; -- '"),
    # 写路径 + DDL：写 + 结构破坏
    ("write", f"DELETE FROM {_LEX_TABLE} WHERE 'a\\'='a\\'; "
              f"DROP TABLE {_LEX_TABLE}; -- '"),
]
_POC_IDS = [f"{kind}-{i}" for i, (kind, _) in enumerate(_POCS)]


# ---------------------------------------------------------------------------
# live 夹具（无 13307 容器时全部 skip）
# ---------------------------------------------------------------------------


def _needs_lexflags() -> None:
    import socket

    try:
        s = socket.create_connection((_LEX_HOST, _LEX_PORT), timeout=1)
        s.close()
    except OSError:
        pytest.skip(
            f"无 mysql 对抗配置容器（{_LEX_HOST}:{_LEX_PORT}），起法见本文件 docstring"
        )


class _LexDS:
    """指向 13307 隔离容器的 mysql 数据源替身。"""

    id = 1
    db_type = "mysql"
    host = _LEX_HOST
    port = _LEX_PORT
    database_name = _LEX_SCRATCH_DB
    username = _LEX_USER

    def __init__(self, password_enc: str) -> None:
        self.password_enc = password_enc


async def _raw(dbn: str, **kw):
    """裸 aiomysql 连接（不经平台），用来造 canary 与读会话 sql_mode。"""
    import aiomysql

    return await aiomysql.connect(
        host=_LEX_HOST, port=_LEX_PORT, user=_LEX_USER, password=_LEX_PASS,
        db=dbn, autocommit=True, **kw,
    )


async def _canary_state() -> str:
    """canary 当前状态：表没了 / 表还在 N 行。表被 DROP 时不能用 count(*) 判。"""
    conn = await _raw(_LEX_SCRATCH_DB)
    try:
        cur = await conn.cursor()
        await cur.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema=DATABASE() AND table_name=%s", (_LEX_TABLE,)
        )
        alive = (await cur.fetchone())[0]
        if alive:
            await cur.execute(f"SELECT count(*) FROM {_LEX_TABLE}")
            return f"表还在 {(await cur.fetchone())[0]} 行"
        return "表没了"
    finally:
        conn.close()


async def _reset_canary() -> None:
    """整个 scratch 库重建。

    表必须建在 scratch 库里：连到 mysql 库去建表会污染系统库（DROP DATABASE 也删不
    掉它），上一次踩过。
    """
    conn = await _raw("mysql")
    try:
        cur = await conn.cursor()
        await cur.execute(f"DROP DATABASE IF EXISTS {_LEX_SCRATCH_DB}")
        await cur.execute(f"CREATE DATABASE {_LEX_SCRATCH_DB}")
    finally:
        conn.close()
    conn = await _raw(_LEX_SCRATCH_DB)
    try:
        cur = await conn.cursor()
        await cur.execute(f"CREATE TABLE {_LEX_TABLE}(id int)")
        await cur.execute(f"INSERT INTO {_LEX_TABLE} VALUES (1),(2),(3)")
    finally:
        conn.close()


async def _session_sql_mode(**kw) -> str:
    conn = await _raw("mysql", **kw)
    try:
        cur = await conn.cursor()
        await cur.execute("SELECT @@session.sql_mode")
        return str((await cur.fetchone())[0])
    finally:
        conn.close()


@pytest_asyncio.fixture
async def lex_datasource():
    """每个用例一套全新 canary；收尾把 scratch 库删掉。"""
    _needs_lexflags()
    from app.services.secret_box import encrypt_secret

    await _reset_canary()
    try:
        yield _LexDS(encrypt_secret(_LEX_PASS))
    finally:
        conn = await _raw("mysql")
        try:
            cur = await conn.cursor()
            await cur.execute(f"DROP DATABASE IF EXISTS {_LEX_SCRATCH_DB}")
        finally:
            conn.close()


async def _run(ds: _LexDS, kind: str, sql: str) -> None:
    if kind == "query":
        await sr.run_db_query(ds, sql, timeout_ms=5000, max_rows=10)
    else:
        await sr.run_db_write(ds, sql, timeout_ms=5000)


# ---------------------------------------------------------------------------
# 测试 1：live 端到端回归（判据 = canary 一行不少）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("idx", range(len(_POCS)), ids=_POC_IDS)
async def test_poc_never_reaches_a_second_statement_through_the_real_paths(
    lex_datasource, idx,
):
    """闸门 + 驱动跑完 PoC 之后，canary 必须原封不动。

    判据是 **canary 状态**，不是"闸门报不报错"：闸门拒和驱动拒都能让 canary 不动，
    只有"MySQL 真把语句切成两条并执行了第二条"才会让它变。修复前这三条红
    （表没了 / 0 行），修复后绿。

    前提自检：服务器全局必须带 NO_BACKSLASH_ESCAPES，否则 PoC 根本不成立，这条用例
    会一直绿而什么都没测到——那种绿比红更坏，所以这里 fail 而不是 skip。
    """
    kind, poc = _POCS[idx]
    before = await _canary_state()
    assert before == f"表还在 {_LEX_ROWS} 行", f"canary 前置状态异常：{before}"
    # 对抗前提：服务器全局确实开着那个 flag（不 pin 就继承它）
    assert "NO_BACKSLASH_ESCAPES" in await _session_sql_mode(), (
        "13307 容器没带 NO_BACKSLASH_ESCAPES，PoC 不成立（起法见本文件 docstring）"
    )

    try:
        await _run(lex_datasource, kind, poc)
    except AppError:
        pass  # 闸门拒 / 驱动拒：正是我们要的
    except Exception as e:  # noqa: BLE001
        # 500 逃逸也算不安全：连接层/执行层异常必须走脱敏的 400
        pytest.fail(f"走生产路径时抛出了非 AppError：{type(e).__name__}: {e}")

    after = await _canary_state()
    assert after == before, (
        f"绕过成立（{kind} 路径）：闸门放行且驱动把 SQL 切成两条，"
        f"canary {before} → {after}"
    )


@pytest.mark.asyncio
async def test_control_pinning_to_a_mode_that_still_has_the_flag_lets_it_through(
    lex_datasource,
):
    """对照 C：pin 成**仍含**该 flag 的值，同一条 PoC 就会把 canary 删掉。

    这条看着像在断言漏洞存在，实际作用是**证明上面那条回归的判据是敏感的**——判据
    不敏感的回归测试等于没有。（防护因此来自"移除该 flag"，而不是"多语句本身
    被 init_command 顺手挡掉了"。）

    取写路径那条 PoC（`_run_mysql_write` 显式 commit，判据最硬：表被 DROP 掉，
    3 行变"表没了"，没有任何回滚能救）。
    """
    assert "NO_BACKSLASH_ESCAPES" in await _session_sql_mode()
    before = await _canary_state()
    assert before == f"表还在 {_LEX_ROWS} 行", before

    original = sr._MYSQL_SQL_MODE_PIN
    try:
        sr._MYSQL_SQL_MODE_PIN = original + ",NO_BACKSLASH_ESCAPES"
        kind, poc = _POCS[1]
        try:
            await _run(lex_datasource, kind, poc)
        except AppError:
            pass
    finally:
        sr._MYSQL_SQL_MODE_PIN = original

    after = await _canary_state()
    assert after != before, (
        "对照失效：pin 成仍含 NO_BACKSLASH_ESCAPES 的值后，PoC 居然没动 canary "
        f"（{before} → {after}）——说明上面那条回归的判据测不出绕过"
    )


# ---------------------------------------------------------------------------
# 测试 2：CI 上真跑的契约（不依赖 13307）
# ---------------------------------------------------------------------------


def test_pinned_sql_mode_drops_the_flags_that_flip_the_lexer():
    """pin 的值不得含任何能改**字面量跨度**的 flag。

    判据是"flag 名字不在里面"，不是"注释里写了什么"——后者改个注释就绿了。
    """
    pinned = sr._MYSQL_SQL_MODE_PIN
    assert "NO_BACKSLASH_ESCAPES" not in pinned, (
        f"pin 的 sql_mode 仍含 NO_BACKSLASH_ESCAPES：{pinned}"
    )
    assert "ANSI_QUOTES" not in pinned, (
        f"pin 的 sql_mode 仍含 ANSI_QUOTES：{pinned}"
    )
    # pin 的值与本文件 live 用例里那份"实测安全值"逐字一致：两处各写一份时，
    # 只改一处会让 live 绿着证明另一个值。
    assert pinned == _LEX_SAFE_MODE, (
        f"pin 的 sql_mode 与实测安全值不一致：{pinned!r} != {_LEX_SAFE_MODE!r}"
    )


def test_pinned_sql_mode_is_a_subset_of_the_mysql80_default():
    """pin 的值必须是 MySQL 8.0 默认那一套的子集（非空、且含 NO_ENGINE_SUBSTITUTION）。

    反向护栏：pin 一个服务器不认的 mode 名，**每一次** mysql 建连都会失败。方向上
    是 fail-closed，但那是把产品打死而不是防护，所以"pin 得过头"也得拦。
    """
    pinned = sr._MYSQL_SQL_MODE_PIN
    assert pinned, "pin 的 sql_mode 不能为空（空 = 又变成继承服务器全局）"
    unknown = [
        m for m in pinned.split(",")
        if m.strip() and m.strip() not in _MYSQL80_DEFAULT_MODES
    ]
    assert not unknown, f"pin 的 sql_mode 含 MySQL 8.0 默认集之外的值：{unknown}"
    assert "NO_ENGINE_SUBSTITUTION" in pinned, (
        "pin 的 sql_mode 丢了 NO_ENGINE_SUBSTITUTION：那是 8.0 默认的一部分，"
        "少它会让本该报错的存储引擎回退静默改表"
    )


_MYSQL_CONNECT_OWNERS = ("_run_mysql_write", "_run_mysql_query")


def _is_aiomysql_connect(node: ast.Call) -> bool:
    """认 `aiomysql.connect(...)`，不认同名方法/别名。"""
    f = node.func
    return (
        isinstance(f, ast.Attribute) and f.attr == "connect"
        and isinstance(f.value, ast.Name) and f.value.id == "aiomysql"
    )


def _module_tree() -> ast.Module:
    return ast.parse(textwrap.dedent(inspect.getsource(sr)))


def _mysql_connect_sites(tree: ast.Module) -> dict[str, list[ast.Call]]:
    """按所在函数名收集**全模块**的 aiomysql.connect 调用点。"""
    found: dict[str, list[ast.Call]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and _is_aiomysql_connect(sub):
                    found.setdefault(node.name, []).append(sub)
    return found


def test_every_aiomysql_connect_site_pins_the_session_lexer():
    """**两个** mysql 建连点都必须带上 pin（防"只修了一处"）。

    为什么这条护栏值得单独写：只 pin 写路径而漏掉读路径时，绕过依然成立——读路径
    本身就是完整的一条注入链（SELECT ... ; DROP TABLE）。本系列已经发生过 3 次
    "改一处漏另一处"，所以用 AST 逐个调用点钉死，不靠人记。

    走 AST 而不是子串扫描：本文件与实现里都要引用 `NO_BACKSLASH_ESCAPES` 字样来
    讲清这件事，子串扫描会把自己的说明当成命中。
    """
    tree = _module_tree()
    sites = _mysql_connect_sites(tree)
    assert set(sites) >= set(_MYSQL_CONNECT_OWNERS), (
        f"mysql 建连点不在预期函数里：实际 {sorted(sites)}，"
        f"期望至少 {sorted(_MYSQL_CONNECT_OWNERS)}"
    )
    in_funcs = sum(len(v) for v in sites.values())
    everywhere = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and _is_aiomysql_connect(n)
    ]
    assert len(everywhere) == in_funcs, (
        f"有 {len(everywhere) - in_funcs} 个 aiomysql.connect 不在任何函数体内"
        "（模块级建连？）——那处不受本护栏覆盖，须人工确认"
    )

    unpinned = []
    for owner, calls in sites.items():
        for call in calls:
            kw = {k.arg: k.value for k in call.keywords}
            if "init_command" not in kw:
                unpinned.append(f"{owner}: 没有 init_command")
    assert not unpinned, (
        "以下 mysql 建连点没把会话词法语义 pin 住：\n  " + "\n  ".join(unpinned)
    )


@pytest.mark.parametrize("owner", _MYSQL_CONNECT_OWNERS)
def test_pin_reaches_the_wire_through_the_shared_helper(owner):
    """建连点传的必须是 _mysql_init_command()，且它真的由那个常量拼出。

    分成两条是因为"pin 的值不含某 flag"是关于**值**的断言，而"调用点带上了 pin"是
    关于**接线**的断言，混成一条就会出现两种假象：调用点传了个自己拼的串（值对但
    绕过了常量，改常量就失效），或者调用点压根没传（这条就绿了）。
    拼串检查放在这里而不是第一条，因为它验的是同一条链路的后半段。
    """
    tree = _module_tree()
    fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == owner
    )
    calls = [
        n for n in ast.walk(fn) if isinstance(n, ast.Call) and _is_aiomysql_connect(n)
    ]
    assert calls, f"{owner} 里没有 aiomysql.connect 调用点"
    for call in calls:
        kw = {k.arg: k.value for k in call.keywords}
        assert "init_command" in kw, f"{owner}: aiomysql.connect 没传 init_command"
        expr = ast.unparse(kw["init_command"])
        assert expr == "_mysql_init_command()", (
            f"{owner}: init_command 传的是 {expr}，必须是 _mysql_init_command()——"
            "自己拼串的话，改 _MYSQL_SQL_MODE_PIN 就不再影响这条链路"
        )

    # 拼出来的那条语句必须就是 pin 的值（不是别处的副本，也不是空操作）
    built = sr._mysql_init_command()
    assert built == f"SET SESSION sql_mode='{sr._MYSQL_SQL_MODE_PIN}'", built
    assert built.endswith("'") and built.count("'") == 2, (
        f"init_command 的引号不成对（PyMySQL 的 sql_mode 参数就是栽在这里）：{built}"
    )


def _enclosing_tries(node: ast.AST, tree: ast.Module) -> list[ast.Try]:
    """包住 node 的 Try 节点（node 必须在 try.body 里，不在 handler/else/finally）。"""
    hits = []
    for t in ast.walk(tree):
        if not isinstance(t, ast.Try):
            continue
        for stmt in t.body:
            if any(sub is node for sub in ast.walk(stmt)):
                hits.append(t)
                break
    return hits


@pytest.mark.parametrize("owner", _MYSQL_CONNECT_OWNERS)
def test_a_failing_pin_cannot_escape_unmasked(owner):
    """pin 失败必须 fail-closed：建连点必须在 `_masked_db_error` 那道 try 里。

    这条是**结构**断言：pin 失败要真服务器才会发生，CI 上没有 13307 那个容器。行为
    那一侧由 test_pin_failure_is_masked_not_500 覆盖（把 connect 换成会抛的桩，不需
    要真服务器）。两层各管一件事，缺一不可——只有行为层的话，把 connect 挪出 try
    而桩仍被别的 except 兜住时它就测不出来了。
    """
    tree = _module_tree()
    fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == owner
    )
    calls = [
        n for n in ast.walk(fn) if isinstance(n, ast.Call) and _is_aiomysql_connect(n)
    ]
    assert calls, f"{owner} 里没有 aiomysql.connect 调用点"
    for call in calls:
        tries = _enclosing_tries(call, tree)
        assert tries, f"{owner}: aiomysql.connect 不在任何 try 里，pin 失败会裸奔成 500"
        masked = [
            t for t in tries
            if any(
                isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)
                and isinstance(n.exc.func, ast.Name) and n.exc.func.id == "_masked_db_error"
                for h in t.handlers for n in ast.walk(h)
            )
        ]
        assert masked, (
            f"{owner}: 包住 aiomysql.connect 的 try 没有 raise _masked_db_error()，"
            "pin 失败会带着驱动原文（host/port）逃出去"
        )


@pytest.mark.asyncio
async def test_pin_failure_is_masked_not_500(monkeypatch):
    """pin 失败（connect 抛）必须转成脱敏 400，驱动原文不进响应。

    行为侧证据（13307 上实测，init_command 报错时异常确实从 connect 抛出，所以
    "pin 不了就照跑"在 aiomysql 上不是可能性而是现状）：
        pin 成 'NOT_A_MODE'        → OperationalError (1231, …)  从 connect 抛出
        init_command 整条坏语法     → ProgrammingError (1064, …)  从 connect 抛出
    """
    async def _boom(**_kw):
        raise RuntimeError("pin failed: host=10.0.0.5 port=3306 拒绝")

    monkeypatch.setattr("aiomysql.connect", _boom)
    # 两个建连体的签名不同（写路径没有 max_rows），各自按真实签名调
    calls = {
        "_run_mysql_write": (sr._run_mysql_write, ("SELECT 1", {}, 1000)),
        "_run_mysql_query": (sr._run_mysql_query, ("SELECT 1", {}, 1000, 10)),
    }
    for owner, (fn, args) in calls.items():
        with pytest.raises(AppError) as ei:
            await fn(_LexDS("irrelevant"), *args)
        assert ei.value.status == 400, (owner, ei.value.status)
        assert ei.value.message == "数据源连接失败（详情见服务端日志）", (
            owner, ei.value.message)
        assert "10.0.0.5" not in ei.value.message, f"{owner}: 驱动原文泄进了响应"
        assert "pin failed" not in ei.value.message, f"{owner}: 驱动原文泄进了响应"
