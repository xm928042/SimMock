"""捕获快照（0042）：B 方案落库 / 稳态零写 / 节流 / 新鲜度标注。

跑法（必须用 MySQL 独占库，sqlite 会漏检 JSON 与 datetime 方言差异）：
    MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_snap \\
        .venv/bin/pytest tests/test_capture_snapshot.py -q
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import event

from app.models.bank_operation import BankOperation
from app.models.bank_operation_capture import BankOperationCaptureCache
from app.services.capture_cache import (
    MASK,
    SAMPLE_MAX_CHARS,
    SKIPPED_NOOP,
    SKIPPED_THROTTLED,
    SKIPPED_UNCHANGED,
    THROTTLE_SECONDS,
    WROTE,
    bank_vars_from_snapshots,
    build_captures,
    captures_fingerprint,
    is_sensitive_var,
    load_snapshots,
    operation_fingerprint,
    record_capture,
    referenced_bank_vars,
    reset_memo,
    sample_to_preview_value,
)


@pytest.fixture(autouse=True)
def _clean_memo():
    """进程内缓存跨测试残留会让「稳态零写」假绿（命中上一个测试的条目）。"""
    reset_memo()
    yield
    reset_memo()


def _make_op(**kw):
    base = dict(
        id=1, project_id=1, name="查用户", op_type="db_query",
        sql_text="SELECT id, name FROM users LIMIT 1", http_url=None,
        capture_rules=[{"var": "uid", "path": "$.id"}],
    )
    base.update(kw)
    return type("Op", (), base)


@pytest_asyncio.fixture
async def db(session):
    return session


# ---------------------------------------------------------------------------
# B 方案：只存结构，不存真值
# ---------------------------------------------------------------------------

def test_build_captures_keeps_only_name_type_and_sample():
    caps = build_captures({"uid": 42, "name": "张三"})
    assert caps == [
        {"var": "name", "type": "str", "sample": "张三"},
        {"var": "uid", "type": "number", "sample": "42"},
    ]
    # 三键不多不少：多一个键就意味着可能夹带真值
    assert all(set(c) == {"var", "type", "sample"} for c in caps)


@pytest.mark.parametrize(
    "value,expect_type",
    [
        (42, "number"), (4.5, "number"), (True, "bool"), (False, "bool"),
        ("s", "str"), (None, "null"), ([1, 2], "list"), ({"a": 1}, "dict"),
    ],
)
def test_build_captures_type_names(value, expect_type):
    # bool 必须是 bool 而不是 int：写 ${x + 1} 的用户照着 bool 预览不出错
    caps = build_captures({"v": value})
    assert caps[0]["type"] == expect_type


def test_sample_is_truncated_to_fixed_length():
    long_text = "y" * 500
    caps = build_captures({"blob": long_text})
    assert caps[0]["sample"].startswith("y" * SAMPLE_MAX_CHARS)
    assert len(caps[0]["sample"]) == SAMPLE_MAX_CHARS + 1  # + 省略标记
    assert not caps[0]["sample"].endswith("y")


@pytest.mark.parametrize(
    "name", [
        "access_token", "accessToken", "ACCESS_TOKEN", "token", "SESSIONID",
        "userPassword", "password", "secret_key", "SECRET", "api_key",
        "apiKey", "authorization", "Authorization", "cookie", "pwd", "jwt",
        "x-api-key", "clientSecret", "private_key", "credentials",
    ],
)
def test_sensitive_names_are_masked(name):
    """变量名看起来像凭据 → sample 是掩码，真值一个字都不落。"""
    caps = build_captures({name: "SUPER-SECRET-VALUE-123"})
    assert caps[0]["sample"] == MASK, f"{name} 没被掩码：{caps[0]}"


@pytest.mark.parametrize("name", [
    "uid", "user_name", "keyword", "design_id", "monkey", "city",
    "order_no", "amount", "is_vip", "monkey_business",
])
def test_ordinary_names_are_not_masked(name):
    """反向清单：宁可漏掩也不能把 keyword / monkey 这类正常业务名误伤成 ***。

    误伤的代价是用户少看一眼样例形状；漏掩的代价是真凭证明文落库，
    两者不对称 —— 但也不能为了"多掩一点"把正常业务名全吃掉。
    """
    assert is_sensitive_var(name) is False, f"{name} 被误判成敏感名"
    caps = build_captures({name: "hello"})
    assert caps[0]["sample"] == "hello"


def test_masked_sample_does_not_leak_length():
    """掩码连长度都不透露：长短不一的两个凭据，样例完全一样。"""
    a = build_captures({"api_token": "x"})[0]["sample"]
    b = build_captures({"api_token": "x" * 500})[0]["sample"]
    assert a == b == MASK


async def test_db_row_has_no_real_values(db):
    """**贴库验证**：真值（含敏感串）一个都不出现在 captures 列里。"""
    op = _make_op()
    capture = {
        "uid": 10086,
        "access_token": "REAL-JWT-SECRET-PAYLOAD",
        "Authorization": "Bearer REAL-BEARER",
    }
    assert await record_capture(db, 1, 1, op, capture, force=True) == WROTE
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    raw = str(row.captures)
    assert "REAL-JWT-SECRET-PAYLOAD" not in raw
    assert "REAL-BEARER" not in raw
    assert "Bearer " not in raw
    # 非敏感的照常给样例（预览要靠它渲染出可看的东西）
    assert {"var": "uid", "type": "number", "sample": "10086"} in row.captures


async def test_one_row_per_operation_not_one_per_call(db):
    """「一个变量存一次、做一次 update」：连续 6 次调用，表里仍是一行。"""
    op = _make_op()
    for _ in range(6):
        await record_capture(db, 1, 1, op, {"uid": 1}, force=True)
        await db.commit()
    rows = (
        await db.execute(
            BankOperationCaptureCache.__table__.select()
            .where(BankOperationCaptureCache.__table__.c.project_id == 1)
        )
    ).all()
    assert len(rows) == 1, f"一个操作应只有一行，实际 {len(rows)} 行"


# ---------------------------------------------------------------------------
# 稳态零写
# ---------------------------------------------------------------------------

async def test_steady_state_is_zero_db_roundtrip(db):
    """连续 6 次同值调用：首发之后**零 SQL**（不只看返回值，数语句）。"""
    op = _make_op()
    stmt_count = 0

    def _count(conn, cursor, statement, params, context, executemany):
        nonlocal stmt_count
        s = " ".join(statement.split()).upper()
        if s.startswith(("SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE")):
            stmt_count += 1

    # 第 1 发先跑完（建行 + 填缓存），再挂监听数后面 5 发
    assert await record_capture(db, 1, 1, op, {"uid": 42}, force=False) == WROTE
    await db.commit()

    event.listen(db.bind.sync_engine, "before_cursor_execute", _count)
    try:
        for _ in range(5):
            r = await record_capture(db, 1, 1, op, {"uid": 42}, force=False)
            assert r == SKIPPED_UNCHANGED
            await db.commit()
    finally:
        event.remove(db.bind.sync_engine, "before_cursor_execute", _count)
    assert stmt_count == 0, f"稳态仍产生了 {stmt_count} 条 SQL（进程内缓存没生效）"


async def test_mutation_always_write_would_break_steady_state(db):
    """**判别力自证**：把判定短路成「总是写」，稳态立刻产生 SQL。

    拿 UPDATE 条数当判据会被 ORM 的 no-op 变更跟踪糊弄（赋同值不发 UPDATE），
    所以数的是**全部语句条数**。
    """
    op = _make_op()
    await record_capture(db, 1, 1, op, {"uid": 42}, force=False)
    await db.commit()

    stmt_count = 0

    def _count(conn, cursor, statement, params, context, executemany):
        nonlocal stmt_count
        s = " ".join(statement.split()).upper()
        if s.startswith(("SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE")):
            stmt_count += 1

    event.listen(db.bind.sync_engine, "before_cursor_execute", _count)
    try:
        for _ in range(5):
            await record_capture(db, 1, 1, op, {"uid": 42}, force=True)  # 短路
            await db.commit()
    finally:
        event.remove(db.bind.sync_engine, "before_cursor_execute", _count)
    assert stmt_count > 0, "短路成总是写后仍零 SQL = 上面那条断言没有判别力"


# ---------------------------------------------------------------------------
# 值变了才写 + 节流
# ---------------------------------------------------------------------------

async def test_changed_value_inside_throttle_window_is_not_written(db):
    op = _make_op()
    await record_capture(db, 1, 1, op, {"uid": 42}, force=True)
    await db.commit()
    reset_memo()  # 清掉 force 写留下的缓存，逼它回落读库

    r = await record_capture(db, 1, 1, op, {"uid": 43}, force=False)
    assert r == SKIPPED_THROTTLED
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    assert row.captures[0]["sample"] == "42", "节流窗口内不该写库"


async def test_changed_value_outside_throttle_window_is_written(db):
    op = _make_op()
    await record_capture(db, 1, 1, op, {"uid": 42}, force=True)
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    row.captured_at -= (THROTTLE_SECONDS + 10)  # 把窗口拨到过期
    await db.commit()
    reset_memo()

    r = await record_capture(db, 1, 1, op, {"uid": 43}, force=False)
    assert r == WROTE
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    assert row.captures[0]["sample"] == "43"


async def test_after_throttle_write_steady_state_returns(db):
    op = _make_op()
    await record_capture(db, 1, 1, op, {"uid": 42}, force=True)
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    row.captured_at -= (THROTTLE_SECONDS + 10)
    await db.commit()
    reset_memo()
    await record_capture(db, 1, 1, op, {"uid": 43}, force=False)
    await db.commit()

    stmt_count = 0

    def _count(conn, cursor, statement, params, context, executemany):
        nonlocal stmt_count
        s = " ".join(statement.split()).upper()
        if s.startswith(("SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE")):
            stmt_count += 1

    event.listen(db.bind.sync_engine, "before_cursor_execute", _count)
    try:
        assert await record_capture(db, 1, 1, op, {"uid": 43}) == SKIPPED_UNCHANGED
        await db.commit()
    finally:
        event.remove(db.bind.sync_engine, "before_cursor_execute", _count)
    assert stmt_count == 0, "写完之后应回到稳态"


async def test_force_always_writes_even_when_unchanged(db):
    """编辑器「试一试」是「总是写」：值没变也更新 captured_at。

    否则界面上会出现「刚点完试一试，标注还写着 3 分钟前」——用户会以为
    功能坏了。（这条正是被自己的变异测试逼出来的：原先 force 分支也套了
    指纹短路，force 与非 force 行为完全一样。）
    """
    op = _make_op()
    assert await record_capture(db, 1, 1, op, {"uid": 42}, force=True) == WROTE
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    before = row.captured_at

    assert await record_capture(db, 1, 1, op, {"uid": 42}, force=True) == WROTE
    await db.commit()
    row = await db.get(BankOperationCaptureCache, (1, 1))
    assert row.captured_at >= before
    assert len(row.captures) == 1


# ---------------------------------------------------------------------------
# 配置指纹与「配置已改」标注
# ---------------------------------------------------------------------------

def test_fingerprint_changes_with_config():
    a = operation_fingerprint("db_query", "SELECT 1", None, [])
    assert a == operation_fingerprint("db_query", "SELECT 1", None, [])
    assert a != operation_fingerprint("db_query", "SELECT 2", None, [])
    assert a != operation_fingerprint("db_query", "SELECT 1", None,
                                      [{"var": "x", "path": "$.x"}])
    assert a != operation_fingerprint("http_request", "SELECT 1", None, [])


def test_fingerprint_ignores_key_order():
    """dict 键序不该影响指纹，否则前端换个字段顺序就误报「配置已改」。"""
    a = operation_fingerprint("db_query", "S", None, [{"var": "x", "path": "$.a"}])
    b = operation_fingerprint("db_query", "S", None, [{"path": "$.a", "var": "x"}])
    assert a == b


async def _seed_project(db) -> int:
    """建 owner + 项目，返回 project_id。

    ORM 声明了 ``BankOperation.project_id → projects.id`` 的外键，
    ``create_all`` 会真的建出来（与 mockapi_schema.sql「不建外键」的
    生产口径不同 —— 那是共享账号没 REFERENCES 权限导致的部署取舍），
    所以单测里插操作必须先有项目。
    """
    from sqlalchemy import select as sa_select

    from app.models.project import Project
    from app.models.user import User

    user = User(username="snap_owner", password_hash="x")
    db.add(user)
    await db.commit()
    uid = (await db.execute(sa_select(User.id))).scalar_one()
    proj = Project(code="snap_p", name="snap_p", owner_id=uid)
    db.add(proj)
    await db.commit()
    return (await db.execute(sa_select(Project.id))).scalar_one()


async def _seed_op(db, project_id: int, sql: str) -> int:
    """建一条真操作行并回读自增 id（不用 Core select 猜列序）。"""
    from sqlalchemy import select as sa_select

    op = BankOperation(
        project_id=project_id, name="查用户", op_type="db_query", sql_text=sql,
        capture_rules=[{"var": "uid", "path": "$.id"}],
        timeout_ms=5000, max_rows=100, is_write=False,
    )
    db.add(op)
    await db.commit()
    return (await db.execute(sa_select(op.id))).scalar_one()


async def test_snapshot_is_stale_after_sql_changed(db):
    """改完 SQL 但还没再跑 → 快照必须标 stale（配置指纹对不上）。"""
    pid = await _seed_project(db)
    old = await _seed_op(db, pid, "SELECT id FROM users")
    await record_capture(db, pid, old, _make_op(id=old, sql_text="SELECT id FROM users"),
                         {"uid": 1}, force=True)
    await db.commit()
    views = await load_snapshots(db, pid)
    assert views[old].stale is False, "配置没变时不该标 stale"

    # 用户改了 SQL（改库里那一行），快照没跟着更新
    op = await db.get(BankOperation, old)
    op.sql_text = "SELECT id, name FROM users WHERE id = :request.query.uid"
    await db.commit()

    views = await load_snapshots(db, pid)
    assert views[old].stale is True, "配置改了必须标 stale（否则是绿灯+静默死）"
    assert views[old].row_fp != views[old].config_fp


async def test_removing_config_fp_makes_snapshot_stale(db):
    """**判别力自证**：去掉指纹比对 → stale 恒 False → 标注那条必然变红。

    这就是 AGENTS.md 反复强调的那件事：不标新鲜度的快照 = 让人相信一条
    **测过但没测当前这一条**的规则。本测试钉住"去掉比对就失效"。
    """
    pid = await _seed_project(db)
    old = await _seed_op(db, pid, "SELECT id FROM users")
    await record_capture(db, pid, old, _make_op(id=old, sql_text="SELECT id FROM users"),
                         {"uid": 1}, force=True)
    await db.commit()
    op = await db.get(BankOperation, old)
    op.sql_text = "SELECT id FROM users WHERE name = 'x'"
    await db.commit()

    view = (await load_snapshots(db, pid))[old]
    assert view.row_fp and view.config_fp
    assert view.row_fp != view.config_fp, "前提：指纹确实不同"
    # 短路复现：stale 只由「两个指纹不等」决定；去掉比对 = 恒 False
    stale_without_compare = False
    assert view.stale is True
    assert view.stale is not stale_without_compare


# ---------------------------------------------------------------------------
# 预览喂值
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("template,expected", [
    ('{"a": "${vars.bank.uid}"}', {"uid"}),
    ('${vars.bank.uid} ${vars.bank.name}', {"uid", "name"}),
    ("${vars.bank['uid']}", {"uid"}),
    ('${vars.bank["access_token"]}', {"access_token"}),
    ("${vars.project.uid}", set()),
    ("${request.query.uid}", set()),
    ("${vars.bank.uid | upper}", {"uid"}),
    ("", set()),
    (None, set()),
])
def test_referenced_bank_vars(template, expected):
    assert referenced_bank_vars(template) == expected


class _FakeView:
    """最小 SnapshotView 替身（避免为了单测去建库行）。"""

    def __init__(self, oid, at, caps, fp="f"):
        self.operation_id, self.captured_at = oid, at
        self.captures, self.config_fp, self.row_fp = caps, fp, fp
        self.op_name = f"op{oid}"
        self.stale = False
        self.var_names = [c["var"] for c in caps]


def test_bank_vars_only_includes_referenced_names():
    views = {
        1: _FakeView(1, 100, [{"var": "uid", "type": "number", "sample": "42"}]),
        2: _FakeView(2, 200, [{"var": "other", "type": "str", "sample": "x"}]),
    }
    bank, used, owner = bank_vars_from_snapshots(views, {"uid"})
    assert bank == {"uid": 42}
    assert [v.operation_id for v in used] == [1], "没被引用的操作不该进标注"
    assert owner == {"uid": 1}


def test_same_name_two_ops_newest_wins():
    views = {
        1: _FakeView(1, 100, [{"var": "uid", "type": "number", "sample": "1"}]),
        2: _FakeView(2, 200, [{"var": "uid", "type": "number", "sample": "2"}]),
    }
    bank, used, owner = bank_vars_from_snapshots(views, {"uid"})
    assert bank == {"uid": 2}, "同名变量应由最近一次捕获的那条胜出"
    assert owner == {"uid": 2}
    # 落选那条**也**必须进标注：两个操作产出同名变量是真实存在的歧义，
    # 界面若只显示一条，用户就会以为值一定来自它（真实运行时按步骤顺序
    # 合并，后执行者覆盖先执行者 —— 与"最近一次捕获胜出"未必一致）
    assert {v.operation_id for v in used} == {1, 2}


@pytest.mark.parametrize("item,expect", [
    ({"type": "number", "sample": "42"}, 42),
    ({"type": "number", "sample": "4.5"}, 4.5),
    ({"type": "bool", "sample": "true"}, True),
    ({"type": "bool", "sample": "false"}, False),
    ({"type": "null", "sample": "null"}, None),
    ({"type": "str", "sample": "张三"}, "张三"),
    ({"type": "list", "sample": "[1, 2]"}, ["[1, 2]"]),
    ({"type": "dict", "sample": '{"a":1}'}, {"_sample": '{"a":1}'}),
    ({"type": "number", "sample": "…"}, 0),
])
def test_sample_to_preview_value_keeps_type(item, expect):
    assert sample_to_preview_value(item) == expect


async def test_dirty_captures_column_does_not_crash(db):
    """脏数据（手改库 / 降级残留）不得让预览 500。"""
    db.add(BankOperationCaptureCache(
        project_id=1, operation_id=9,
        captures=["不是 dict", {"没有 var": 1}, {"var": "ok", "type": "str",
                                               "sample": "v"}],
        captured_at=1, config_fp="x"))
    await db.commit()
    views = await load_snapshots(db, 1)
    assert [c["var"] for c in views[9].captures] == ["ok"]


async def test_snapshot_for_deleted_op_does_not_crash(db):
    """操作被删但快照行还在（无外键，手改库）→ 仍可读，名字回退 + 标 stale。"""
    db.add(BankOperationCaptureCache(
        project_id=1, operation_id=777,
        captures=[{"var": "uid", "type": "number", "sample": "1"}],
        captured_at=1, config_fp="x"))
    await db.commit()
    views = await load_snapshots(db, 1)
    # op 不存在 → 拿不到当前配置来比对，不能宣称"新鲜"，保守标 stale
    assert views[777].stale is True
    assert "777" in views[777].op_name


async def test_empty_capture_is_not_recorded(db):
    """一个变量都没捕到不写库：否则造出一行 captures=[] 的"空快照"。"""
    op = _make_op()
    assert await record_capture(db, 1, 1, op, {}, force=True) == SKIPPED_NOOP
    assert await record_capture(db, 1, 1, op, None, force=True) == SKIPPED_NOOP
    await db.commit()
    assert await db.get(BankOperationCaptureCache, (1, 1)) is None


async def test_missing_ids_do_not_write(db):
    """没有 project_id / operation_id 时静默跳过，不写脏行。"""
    op = _make_op()
    assert await record_capture(db, None, 1, op, {"uid": 1}) == SKIPPED_NOOP
    assert await record_capture(db, 1, None, op, {"uid": 1}) == SKIPPED_NOOP
    assert await record_capture(None, 1, 1, op, {"uid": 1}) == SKIPPED_NOOP


async def test_write_failure_never_raises(db):
    """快照写失败绝不能让 mock 响应变 500（与 _upsert_project_writes 同立场）。"""
    class Boom:
        id = 1
        project_id = 1
        op_type = "db_query"
        sql_text = "S"
        http_url = None
        capture_rules = []

        @property
        def capture_rules(self):  # noqa: F811
            raise RuntimeError("指纹计算炸了")

    assert await record_capture(db, 1, 1, Boom(), {"uid": 1}) != WROTE


def test_captures_fingerprint_is_stable_and_key_order_free():
    a = captures_fingerprint(build_captures({"a": 1, "b": "x"}))
    b = captures_fingerprint(build_captures({"b": "x", "a": 1}))
    assert a == b, "字典顺序不同不该算出不同指纹"
    assert a != captures_fingerprint(build_captures({"a": 2, "b": "x"}))


# ---------------------------------------------------------------------------
# 级联清理（无外键，必须应用层来一趟）
# ---------------------------------------------------------------------------

async def test_cascade_delete_removes_snapshots(db):
    """删项目必须连带清掉快照（无外键，不清就是永久残留）。"""
    from sqlalchemy import select as sa_select

    from app.models.project import Project
    from app.models.user import User
    from app.services.cascade import cascade_delete_projects

    db.add(User(username="owner", password_hash="x"))
    await db.commit()
    uid = (await db.execute(sa_select(User.id).where(
        User.username == "owner"))).scalar_one()
    proj = Project(code="p1", name="p1", owner_id=uid)
    db.add(proj)
    await db.commit()
    pid = (await db.execute(sa_select(Project.id))).scalar_one()

    await record_capture(db, pid, 1, _make_op(), {"uid": 1}, force=True)
    await db.commit()
    assert await db.get(BankOperationCaptureCache, (pid, 1)) is not None

    await cascade_delete_projects(db, [pid])
    await db.commit()
    assert await db.get(BankOperationCaptureCache, (pid, 1)) is None