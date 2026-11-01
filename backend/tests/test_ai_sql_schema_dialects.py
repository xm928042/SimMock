"""C8 表结构探测的方言口径（2026-11-01 实测缺陷）。

真实链路：project 40 的唯一数据源是 SQLite，统一助手生成 SQL 时
`_fetch_schema_digest` 固定发 information_schema.COLUMNS → SQLite 报
"no such table: information_schema.COLUMNS"，用户只看到
「查询执行失败（详情见服务端日志）」。这些用例钉住：探测语句必须跟
datasource.db_type 走，且 mysql 存量口径不变。
"""
import app.services.ai_assist as ai_mod
import app.services.step_runner as sr


class _DS:
    def __init__(self, db_type, **kw):
        self.db_type = db_type
        self.__dict__.update(kw)


async def _capture(monkeypatch, rows):
    seen = {}

    async def _q(ds, sql, timeout_ms=None, max_rows=None):
        seen["sql"] = sql
        return {"rows": rows}

    monkeypatch.setattr(sr, "run_db_query", _q)
    return seen


async def test_sqlite_schema_digest_uses_table_list(monkeypatch):
    seen = await _capture(monkeypatch, [
        {"TABLE_NAME": "cf_corpus", "COLUMN_NAME": "id", "COLUMN_TYPE": "INTEGER"},
        {"TABLE_NAME": "cf_corpus", "COLUMN_NAME": "name", "COLUMN_TYPE": "TEXT"},
    ])
    out = await ai_mod._fetch_schema_digest(None, _DS("sqlite"))
    sql = seen["sql"].lower()
    assert "information_schema" not in sql
    assert "pragma_table_list" in sql and "pragma_table_info" in sql
    # 视图/虚拟表要收，影子表要排除（pragma_table_list 的 type 区分）
    assert "'table', 'view', 'virtual'" in sql
    # 保留前缀必须转义，否则 `_` 是 LIKE 通配符，sqliteX_* 会被误杀
    assert "escape" in sql
    assert "- cf_corpus(id INTEGER, name TEXT)" in out


async def test_postgres_schema_digest_uses_search_path_schemas(monkeypatch):
    seen = await _capture(monkeypatch, [
        {"TABLE_NAME": "t", "COLUMN_NAME": "id", "COLUMN_TYPE": "integer"},
    ])
    out = await ai_mod._fetch_schema_digest(None, _DS("postgres"))
    sql = seen["sql"]
    low = sql.lower()
    assert "database()" not in low
    assert "current_schemas(false)" in low
    # 别名必须带引号：asyncpg 按列标签取值，未引用会折成小写触发 KeyError
    assert 'AS "TABLE_NAME"' in sql
    assert 'AS "COLUMN_NAME"' in sql
    assert 'AS "COLUMN_TYPE"' in sql
    assert "- t(id integer)" in out


async def test_mysql_schema_digest_keeps_existing_query(monkeypatch):
    seen = await _capture(monkeypatch, [])
    out = await ai_mod._fetch_schema_digest(None, _DS("mysql"))
    sql = seen["sql"].lower()
    assert "information_schema.columns" in sql
    assert "database()" in sql
    assert "未读取到" in out


async def test_redis_schema_digest_does_not_query(monkeypatch):
    async def _boom(*a, **k):
        raise AssertionError("Redis 不应发 SQL 探测")

    monkeypatch.setattr(sr, "run_db_query", _boom)
    out = await ai_mod._fetch_schema_digest(None, _DS("redis"))
    assert "Redis" in out and "没有 SQL 表结构" in out


async def test_schema_digest_marks_row_cap(monkeypatch):
    rows = [
        {"TABLE_NAME": "t", "COLUMN_NAME": f"c{i}", "COLUMN_TYPE": "INT"}
        for i in range(500)
    ]
    await _capture(monkeypatch, rows)
    out = await ai_mod._fetch_schema_digest(None, _DS("mysql"))
    assert "500 行上限" in out


async def test_schema_digest_truncates_on_line_boundary(monkeypatch):
    rows = []
    for t in range(20):
        for _ in range(5):
            rows.append({
                "TABLE_NAME": f"t{t}", "COLUMN_NAME": "c" * 200,
                "COLUMN_TYPE": "INT",
            })
    await _capture(monkeypatch, rows)
    out = await ai_mod._fetch_schema_digest(None, _DS("mysql"))
    assert out.endswith("（表结构过长，已截断；未列出的表不代表不存在）")
    body = out.split("\n（表结构过长")[0]
    # 截断必须落在整行边界：每行都是完整的 "- 表(列 类型)" 形态
    lines = body.splitlines()
    assert len(lines) >= 2, "截断后应保留多张表的完整行"
    for line in lines:
        assert line.startswith("- t") and line.endswith(")")


async def test_sqlite_schema_digest_real_db_views_and_shadow_tables(tmp_path):
    """真实 SQLite：视图/虚拟表要收，FTS 影子表要排除，sqliteX_* 不能误杀。"""
    import sqlite3

    db = tmp_path / "probe.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE items(id INTEGER, name TEXT);"
        "CREATE VIEW v_items AS SELECT id, name FROM items;"
        "CREATE VIRTUAL TABLE docs USING fts5(title, body);"
        "CREATE TABLE sqliteX_user(a INT);"
        "CREATE TABLE typeless(x, y);"
    )
    con.close()
    ds = _DS(
        "sqlite", id=999, name="probe", project_id=40, host="localhost",
        database_name=str(db), username="-", password_enc="",
    )
    out = await ai_mod._fetch_schema_digest(None, ds)
    assert "- items(id INTEGER, name TEXT)" in out
    assert "- v_items(id INTEGER, name TEXT)" in out          # 视图
    assert "- docs(title, body)" in out                        # 虚拟表本身
    assert "docs_data" not in out and "docs_idx" not in out    # 影子表
    assert "- sqliteX_user(a INT)" in out                      # `_` 不能当通配符
    assert "- typeless(x, y)" in out                           # 空类型不留尾空格


async def test_schema_digest_omits_empty_column_type(monkeypatch):
    await _capture(monkeypatch, [
        {"TABLE_NAME": "typeless", "COLUMN_NAME": "x", "COLUMN_TYPE": None},
        {"TABLE_NAME": "typeless", "COLUMN_NAME": "y", "COLUMN_TYPE": ""},
    ])
    out = await ai_mod._fetch_schema_digest(None, _DS("sqlite"))
    assert "- typeless(x, y)" in out
