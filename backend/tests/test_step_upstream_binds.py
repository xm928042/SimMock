"""上游响应占位（`:upstream.*`）的 SQL 绑定与试运行拒绝（spec 2026-10-21 §2）。

设计真源：docs/superpowers/specs/2026-10-21-upstream-response-reference-design.md

本文件钉住四件事：

1. **绑定语义**：`:upstream.api.<id>.body[.path]` / `.status` /
   `:upstream.example.<id>.body[.path]`（外加 example_id / snapshot_id 等元信息）
   按 binds 里的快照取值，三方言的参数名形态与既有 request/response 一致。
2. **缺失/非标量 = 400 且点名完整占位符**：静默注入 NULL 会让 WHERE 变成
   `IS NULL` 语义（查出错行比报错难查得多），所以文案要给出两条出路。
3. **闸门协同**：残留占位闸门放行 `:upstream.*`（否则合法占位被误杀），
   但占位名里的写关键字（`:upstream.api.12.body.delete`）不能反过来误杀 SQL。
4. **数据银行试运行**：`:upstream.*` 在这里**永远** 400，且文案必须说明
   "只能在 Mock 真实调用时绑定 / 试运行没有上游上下文"——不能沿用
   ":request.* 缺 request_ctx" 那句（否则用户以为补个参数就能跑）。

binds 形态（services/upstream_snapshots.py::load_snapshots 的产物）：

    {"upstream": {"api": {12: {"status": 200, "body": {...},
                              "api_id": 12, "example_id": 9,
                              "snapshot_id": 5, "at": "..."}},
                   "example": {9: {...}}}}

id 段在 dict 里是 int key；跨进程/JSON 往返后会变 str key，两种都要认。
"""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.services.step_runner import (
    bind_sql_params,
    sql_bind_placeholders,
    sql_residual_placeholders,
    validate_readonly_sql,
    validate_write_sql,
)

# ---------------------------------------------------------------------------
# 固定的上游快照夹具（int key 是主形态；example 那条故意用 str key 钉兼容）
# ---------------------------------------------------------------------------
UPSTREAM_CTX = {
    "upstream": {
        "api": {
            12: {
                "status": 200,
                "body": {
                    "order_id": 7,
                    "nested": {"deep": {"value": "v"}},
                    "amount": 12.5,
                    "paid": True,
                    "arr": [1, 2],
                    "nil": None,
                    "obj": {"a": 1},
                },
                "api_id": 12,
                "example_id": 9,
                "snapshot_id": 5,
                "at": "2026-10-21T07:30:00+00:00",
            },
        },
        "example": {
            # str key：JSON 往返后的形态，必须与 int key 等价
            "9": {
                "status": 201,
                "body": {"k": "example-value"},
                "api_id": 3,
                "example_id": 9,
                "snapshot_id": 6,
                "at": "2026-10-21T07:31:00+00:00",
            },
        },
    },
}

# 与 request/response 共存时用（编号顺序的护栏）
MIXED_CTX = {
    **UPSTREAM_CTX,
    "query": {"a": 1},
    "path": "/u/42",
    "response": {"status": 500, "body": {"b": 2}},
}


def _err(fn, *args, **kwargs) -> AppError:
    """跑一个必然 400 的绑定，返回 AppError（顺带断言错误码是 bad_request）。"""
    with pytest.raises(AppError) as ei:
        fn(*args, **kwargs)
    e = ei.value
    assert e.code == "bad_request", e.message
    assert e.status == 400, e.message
    return e


# ===========================================================================
# 1) 绑定语义：api / example、body 嵌套路径、status、元信息、str key
# ===========================================================================
def test_upstream_api_and_example_bind_values():
    """api/example 两种引用、body 嵌套路径、status、元信息、str key 全都要能绑。"""
    cases = [
        # (SQL, 期望 params, 说明)
        (
            "SELECT * FROM t WHERE id = :upstream.api.12.body.order_id",
            {"rb0": 7}, "api body 一级字段",
        ),
        (
            "SELECT * FROM t WHERE x = :upstream.api.12.body.nested.deep.value",
            {"rb0": "v"}, "body 嵌套路径",
        ),
        (
            "SELECT * FROM t WHERE s = :upstream.api.12.status",
            {"rb0": 200}, "api status",
        ),
        (
            "SELECT * FROM t WHERE k = :upstream.example.9.body.k",
            {"rb0": "example-value"}, "example body（str key 快照）",
        ),
        (
            "SELECT * FROM t WHERE s = :upstream.example.9.status",
            {"rb0": 201}, "example status",
        ),
        (
            "SELECT * FROM t WHERE e = :upstream.api.12.example_id"
            " AND s = :upstream.api.12.snapshot_id AND a = :upstream.api.12.api_id",
            {"rb0": 9, "rb1": 5, "rb2": 12}, "元信息（example_id/snapshot_id/api_id）",
        ),
        (
            "SELECT * FROM t WHERE f = :upstream.api.12.body.amount",
            {"rb0": 12.5}, "浮点标量",
        ),
        (
            "SELECT * FROM t WHERE f = :upstream.api.12.body.paid",
            {"rb0": True}, "布尔标量（驱动按 1/0 处理，不在这里转）",
        ),
        (
            "SELECT * FROM t WHERE t = :upstream.api.12.body.order_id"
            " AND t2 = :upstream.api.12.body.order_id",
            {"rb0": 7, "rb1": 7}, "同一占位出现两次 → 两个参数（与既有口径一致）",
        ),
    ]
    for sql, expected, label in cases:
        out_sql, params = bind_sql_params(sql, UPSTREAM_CTX)
        assert params == expected, f"{label}：{params!r}"
        # 绑定值永不拼进 SQL 文本（驱动层转义），占位必须被替换掉
        assert ":upstream." not in out_sql, f"{label}：{out_sql}"
        assert "%(rb0)s" in out_sql, f"{label}：{out_sql}"


def test_upstream_dialect_param_names():
    """三方言的参数名形态与既有 request/response 逐字一致（不新造语法）。"""
    sql = "SELECT * FROM t WHERE id = :upstream.api.12.body.order_id"

    out_mysql, params_mysql = bind_sql_params(sql, UPSTREAM_CTX, "mysql")
    assert out_mysql == "SELECT * FROM t WHERE id = %(rb0)s"
    assert params_mysql == {"rb0": 7}

    out_sqlite, params_sqlite = bind_sql_params(sql, UPSTREAM_CTX, "sqlite")
    assert out_sqlite == "SELECT * FROM t WHERE id = :rb0"
    assert params_sqlite == {"rb0": 7}

    out_pg, params_pg = bind_sql_params(sql, UPSTREAM_CTX, "postgres")
    assert out_pg == "SELECT * FROM t WHERE id = $1"
    # asyncpg 只认位置 list（不认具名 dict）
    assert params_pg == [7]


def test_bind_order_is_request_then_response_then_upstream():
    """编号顺序护栏：upstream 排在最后，既有 request→response 的编号一位都不挪。

    为什么这条重要：sqlite/mysql 的参数名就是 rb0/rb1…，顺序一变，存量
    SQL 的绑定值就可能与参数名错位（比"多一种占位"严重得多）。
    口径（既有实现，别改）：替换是**按种类分遍**做的——先扫全部 request
    （组内按出现顺序），再全部 response，最后全部 upstream；不是按整条 SQL
    的字符位置交错编号。
    """
    sql = (
        "SELECT * FROM t WHERE a = :request.query.a"
        " AND b = :response.status"
        " AND c = :upstream.api.12.status"
        " AND d = :request.path"
        " AND e = :upstream.api.12.body.order_id"
    )
    out_mysql, params = bind_sql_params(sql, MIXED_CTX, "mysql")
    assert params == {"rb0": 1, "rb1": "/u/42", "rb2": 500, "rb3": 200, "rb4": 7}
    assert out_mysql.count("%(rb") == 5

    out_pg, values = bind_sql_params(sql, MIXED_CTX, "postgres")
    assert values == [1, "/u/42", 500, 200, 7]
    assert out_pg.count("$") == 5


# ===========================================================================
# 2) 缺失 / 非标量 → 400 点名完整占位符，文案可操作
# ===========================================================================
def test_upstream_missing_snapshot_400_names_full_placeholder():
    """快照缺失（TTL 内没有成功响应）→ 400 点名完整占位符 + 两条出路。"""
    e = _err(
        bind_sql_params,
        "SELECT * FROM t WHERE id = :upstream.api.99.body.order_id",
        UPSTREAM_CTX,
    )
    msg = e.message
    # 点名**完整**占位符（不是截断成 :upstream.api.99 或 :upstream）
    assert ":upstream.api.99.body.order_id" in msg, msg
    assert "30 分钟" in msg, msg
    assert "required:false" in msg and "fallback" in msg, msg
    assert "不存在" in msg, msg
    # 不能是驱动语法错/空泛 500 文案
    assert "语法" not in msg and "执行失败" not in msg, msg

    # 完全没给 upstream 上下文（ctx 为 None / 空 dict / upstream 空 map）同一句
    for ctx in (None, {}, {"upstream": {}}, {"upstream": {"api": {}, "example": {}}}):
        e2 = _err(
            bind_sql_params,
            "SELECT * FROM t WHERE id = :upstream.api.12.body.order_id",
            ctx,
        )
        assert ":upstream.api.12.body.order_id" in e2.message, e2.message


def test_upstream_non_scalar_400():
    """dict/list/None 一律 400：静默注入 NULL 会变成 `IS NULL` 语义。"""
    cases = [
        (
            "SELECT * FROM t WHERE x = :upstream.api.12.body.obj",
            ":upstream.api.12.body.obj", "对象",
        ),
        (
            "SELECT * FROM t WHERE x = :upstream.api.12.body.arr",
            ":upstream.api.12.body.arr", "数组",
        ),
        (
            # body 本身是对象：没指定到具体字段
            "SELECT * FROM t WHERE x = :upstream.api.12.body",
            ":upstream.api.12.body", "整个 body",
        ),
        (
            # 显式 null：既不是"缺失"也不是标量，单独一句
            "SELECT * FROM t WHERE x = :upstream.api.12.body.nil",
            ":upstream.api.12.body.nil", "null",
        ),
    ]
    for sql, placeholder, label in cases:
        e = _err(bind_sql_params, sql, UPSTREAM_CTX)
        assert placeholder in e.message, f"{label}：{e.message}"
        if label == "null":
            assert "null" in e.message, e.message
        else:
            assert "是对象/数组" in e.message, f"{label}：{e.message}"
            assert "无法注入 SQL" in e.message, f"{label}：{e.message}"


def test_upstream_path_missing_and_non_json_body_400():
    """有快照但取不到字段 → 400，且排查方向是"检查字段名"而不是"先调接口"。"""
    e = _err(
        bind_sql_params,
        "SELECT * FROM t WHERE x = :upstream.api.12.body.no_such_field",
        UPSTREAM_CTX,
    )
    assert ":upstream.api.12.body.no_such_field" in e.message, e.message
    assert "没有该字段" in e.message, e.message
    assert "字段名" in e.message, e.message

    # 非 JSON 响应体（截断文本）：不能按字段取，文案说明原因
    text_ctx = {"upstream": {"api": {12: {"status": 200, "body": "not-json-text"}}}}
    e2 = _err(
        bind_sql_params,
        "SELECT * FROM t WHERE x = :upstream.api.12.body.any",
        text_ctx,
    )
    assert ":upstream.api.12.body.any" in e2.message, e2.message
    assert "不是 JSON" in e2.message, e2.message


def test_upstream_unsupported_shapes_400():
    """结构错误的占位形态也 400 点名（绝不部分替换、绝不留给驱动）。"""
    cases = [
        ("SELECT * FROM t WHERE x = :upstream.api.abc.body.y", "id 必须是数字"),
        ("SELECT * FROM t WHERE x = :upstream.api.12", "缺少字段"),
        ("SELECT * FROM t WHERE x = :upstream.api.12.cookie", "不支持的绑定占位"),
        ("SELECT * FROM t WHERE x = :upstream.other.12.body.y", "不支持的绑定占位"),
        ("SELECT * FROM t WHERE x = :upstream.api.12.status.x", "标量"),
        ("SELECT * FROM t WHERE x = :upstream.api.12.snapshot_id.x", "标量"),
    ]
    for sql, needle in cases:
        e = _err(bind_sql_params, sql, UPSTREAM_CTX)
        assert ":upstream." in e.message, e.message
        assert needle in e.message, f"{needle} not in {e.message}"
        # 必须点名完整占位符（能拿去原文搜索定位）
        dotted = sql.split(":upstream.")[1].split()[0]
        assert f":upstream.{dotted}" in e.message, (dotted, e.message)


# ===========================================================================
# 3) 字面量/注释感知 + 残留闸门放行 + 骨架掩码
# ===========================================================================
def test_upstream_in_literal_and_comment_is_not_a_placeholder():
    """字面量/注释里的 `:upstream.` 不是占位：不列、不替换、不被闸门误杀。"""
    sql = (
        "SELECT ':upstream.api.12.body.order_id' AS lit, id FROM t"
        " -- :upstream.api.1.body.x\n"
        " WHERE id = :upstream.api.12.body.order_id"
    )
    assert sql_bind_placeholders(sql) == [":upstream.api.12.body.order_id"]
    out, params = bind_sql_params(sql, UPSTREAM_CTX)
    assert params == {"rb0": 7}
    # 字面量与注释逐字保留（缺陷 B 的修法，不能被新占位类型绕回去）
    assert "':upstream.api.12.body.order_id'" in out, out
    assert "-- :upstream.api.1.body.x" in out, out
    # 只读闸门照常放行
    assert validate_readonly_sql(sql) == sql.strip()

    # 只有字面量里出现时：一条占位都不该列出来（否则会逼用户提供上下文）
    lit_only = "SELECT ':upstream.api.12.body.order_id' AS lit FROM t"
    assert sql_bind_placeholders(lit_only) == []
    assert bind_sql_params(lit_only, None) == (lit_only, {})


def test_upstream_placeholders_listed_for_bank_require_binds():
    """sql_bind_placeholders 必须列出 :upstream.*（bank 的 _require_binds 靠它）。

    列清单的用途是"要不要拒绝/要不要问参数"，漏报会让占位原样进驱动。
    顺序口径沿用既有实现：按 request → response → upstream 分组保序去重。
    """
    sql = (
        "SELECT :upstream.api.12.body.order_id, :request.query.a,"
        " :response.status, :upstream.example.9.body.k, :upstream.api.12.body.order_id"
    )
    assert sql_bind_placeholders(sql) == [
        ":request.query.a",
        ":response.status",
        ":upstream.api.12.body.order_id",
        ":upstream.example.9.body.k",
    ]


def test_upstream_residual_gate_allows_and_gates_pass():
    """残留闸门放行 upstream（否则合法占位被当"没人绑的冒号占位"拒掉）。"""
    sql = (
        "SELECT * FROM t WHERE id = :upstream.api.12.body.order_id"
        " AND s = :upstream.api.12.status"
    )
    # 放行 = 残留清单里一个都没有
    assert sql_residual_placeholders(sql) == []
    # 只读/写两道闸门都要放行（写闸门用于前置步骤写库的同一套绑定）
    assert validate_readonly_sql(sql) == sql
    write_sql = "UPDATE t SET a = :upstream.api.12.body.order_id WHERE id = 1"
    assert validate_write_sql(write_sql) == write_sql

    # 反面对照：真正没人支持的占位仍要被残留闸门拒（放行不能放宽过头）
    e = _err(validate_readonly_sql, "SELECT * FROM t WHERE x = :Vars.foo")
    assert ":Vars.foo" in e.message, e.message


def test_upstream_field_named_write_keyword_not_killed_by_gate():
    """占位名里的写关键字只是字段名：骨架掩码必须覆盖 upstream。

    `:upstream.api.12.body.delete` 若没被掩掉，只读闸门会因 DELETE 关键字
    误杀一条完全合法的查询（既有 :request.query.delete 的同一类缺陷）。
    """
    for field in ("delete", "update", "drop", "where", "limit"):
        sql = f"SELECT * FROM t WHERE x = :upstream.api.12.body.{field}"
        assert validate_readonly_sql(sql) == sql, field
        # 绑定这一步同样不受影响（字段名是普通 key）
        ctx = {"upstream": {"api": {12: {"status": 200, "body": {field: 42}}}}}
        _, params = bind_sql_params(sql, ctx)
        assert params == {"rb0": 42}, field

    # 写闸门同理（前置步骤写库用的就是它）
    sql_w = "UPDATE t SET a = :upstream.api.12.body.delete WHERE id = 1"
    assert validate_write_sql(sql_w) == sql_w


def test_upstream_dash_overlap_rejected_not_partially_replaced():
    """占位名紧贴 `--`：点名 400，绝不部分替换（把尾巴留给驱动）。"""
    e = _err(
        bind_sql_params,
        "SELECT * FROM t WHERE id = :upstream.api.12.body.x-- ; DROP TABLE t --",
        UPSTREAM_CTX,
    )
    assert ":upstream." in e.message, e.message
    assert "紧贴着注释起始符" in e.message, e.message


# ===========================================================================
# 4) 数据银行试运行：_require_binds 的文案与"永远拒绝"语义
# ===========================================================================
def test_bank_require_binds_upstream_message():
    """:upstream.* 在试运行链路里永远 400，且文案与 request_ctx 那句分开。"""
    from app.routers.bank import _require_binds

    sql_up = "SELECT id FROM t WHERE id = :upstream.api.12.body.order_id"

    # ① 只含 upstream：文案必须点明"只能在 Mock 真实调用时绑定 / 试运行没有上游上下文"
    e = _err(_require_binds, sql_up, None)
    assert ":upstream.api.12.body.order_id" in e.message, e.message
    assert "上游响应占位" in e.message, e.message
    assert "只能在 Mock 真实调用时绑定" in e.message, e.message
    assert "试运行没有上游上下文" in e.message, e.message
    # 关键：不能沿用 request_ctx 那句（否则用户以为补参数就能跑）
    assert "需在 request_ctx 中提供请求上下文" not in e.message, e.message

    # ② 给了 request_ctx 也拒（试运行没有、也不该有上游快照）
    e2 = _err(_require_binds, sql_up, {"query": {"x": 1}, "method": "GET"})
    assert "只能在 Mock 真实调用时绑定" in e2.message, e2.message

    # ③ 混合形态：两句出路都要说清，不能只报其中一种
    mixed = (
        "SELECT * FROM t WHERE a = :request.query.a"
        " AND b = :upstream.api.12.body.order_id"
    )
    e3 = _err(_require_binds, mixed, None)
    assert ":upstream.api.12.body.order_id" in e3.message, e3.message
    assert ":request.query.a" in e3.message, e3.message
    assert "request_ctx 中提供请求上下文" in e3.message, e3.message

    # ④ 既有契约零回归：只含 request/response 时文案逐字不变
    e4 = _err(
        _require_binds,
        "SELECT * FROM t WHERE a = :request.query.a AND b = :response.status",
        None,
    )
    assert e4.message == (
        "SQL 含绑定占位（:request.query.a、:response.status），"
        "需在 request_ctx 中提供请求上下文"
    ), e4.message

    # ⑤ 没有占位 / 有占位且给了 binds：都不抛（既有行为）
    _require_binds("SELECT 1", None)
    _require_binds(sql_up.replace(":upstream.api.12.body.order_id", "1"), None)
    _require_binds(
        "SELECT * FROM t WHERE a = :request.query.a", {"query": {"a": 1}},
    )


def test_count_preview_derived_sql_still_rejects_upstream():
    """count_sql 是**派生**的：UPDATE/DELETE 丢 SET 子句，原 SQL 的占位会消失。

    bank_op_count 因此对**原 SQL** 补了一道 upstream 检查（见 bank.py 里那段
    注释）。这里把"派生确实会丢占位"这个前提钉住——否则补的那道检查会被
    后人当成多余代码删掉，而它删掉的后果是"预览给行数、确认才 400"。
    """
    from app.routers.bank import _require_binds
    from app.services.step_runner import derive_count_sql

    sql = "UPDATE t SET a = :upstream.api.12.body.order_id WHERE id = 1"
    count_sql, _clamp = derive_count_sql(sql)
    assert ":upstream." not in count_sql, count_sql
    # 派生 SQL 上检查不到（所以需要补检）—— 不抛
    _require_binds(count_sql, None)
    # 原 SQL 上检查 → 400（bank_op_count 里新增的那道）
    e = _err(_require_binds, sql, None)
    assert "只能在 Mock 真实调用时绑定" in e.message, e.message


async def test_bank_endpoints_reject_upstream_placeholders(session, tmp_path):
    """试运行三入口（count / preview / run）对 :upstream.* 都是同一句 400。

    走真实 HTTP 栈而不是只测 _require_binds：守卫次序（授权 → 写守卫 → 占位）
    与"三个入口都接了这道检查"是接线层面的性质，单测函数本身证明不了。
    """
    from tests.test_bank import (
        _bearer, _client, _mk_sqlite_ds, _mk_sqlite_file_db, _seed,
    )

    dbf = await _mk_sqlite_file_db(tmp_path, name="upbind.db")
    _, p = await _seed(session, "upbind")
    read_sql = "SELECT id FROM t WHERE id = :upstream.api.12.body.order_id"
    write_sql = "UPDATE t SET name = :upstream.api.12.body.name WHERE id = 1"
    async with _client() as c:
        H = _bearer("alice")
        ds_id = await _mk_sqlite_ds(c, H, p.id, dbf)
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读上游", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": read_sql})
        assert r.status_code == 201, r.text
        read_op = r.json()["id"]
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "写上游", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": write_sql, "is_write": True})
        assert r.status_code == 201, r.text
        write_op = r.json()["id"]

        # ① 行数预览（读操作）：400，文案说明只能在 Mock 真实调用时绑定
        r_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": read_op})
        # ② 行数预览（写操作）：占位在 SET 里、count 派生会丢掉它 —— 仍须 400
        r_count_w = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": write_op, "request_ctx": {"query": {"x": 1}}})
        # ③ 草稿试运行（preview）：同一句 400
        r_prev = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/preview", headers=H, json={
                "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": read_sql})
        # ④ 已保存操作试运行（run）：给了 request_ctx 也拒
        r_run = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{read_op}/run",
            headers=H, json={"request_ctx": {"query": {"x": 1}}})
        # ⑤ 对照：只含 :request.* 时仍是既有那句（零回归）
        r_req = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations", headers=H, json={
                "name": "读请求", "op_type": "db_query", "datasource_id": ds_id,
                "sql_text": "SELECT id FROM t WHERE id = :request.query.id"})
        assert r_req.status_code == 201, r_req.text
        r_req_count = await c.post(
            f"/api/v1/projects/{p.id}/bank-op-count", headers=H,
            json={"op_id": r_req.json()["id"]})

    for rr in (r_count, r_count_w, r_prev, r_run):
        assert rr.status_code == 400, rr.text
        msg = rr.json()["message"]
        assert "上游响应占位" in msg, msg
        assert "只能在 Mock 真实调用时绑定" in msg, msg
        assert "试运行没有上游上下文" in msg, msg
        assert ":upstream." in msg, msg
        # 不能是驱动语法错，也不能沿用 request_ctx 那句
        assert "需在 request_ctx 中提供请求上下文" not in msg, msg
        assert "查询执行失败" not in msg, msg

    assert r_req_count.status_code == 400, r_req_count.text
    req_msg = r_req_count.json()["message"]
    assert "需在 request_ctx 中提供请求上下文" in req_msg, req_msg
    assert "上游响应占位" not in req_msg, req_msg


async def test_pre_step_sql_binds_upstream_end_to_end(session):
    """端到端：A 的真实响应 → B 的前置 SQL 用 `:upstream.api.<A>.body.*` 绑定。

    这条钉的是"接线"而不是函数：mock.py 的 `_request_binds()` 必须把
    `upstream` 放进 binds、`collect_step_refs` 必须先于步骤执行加载快照、
    step_runner 必须能从 binds 里取值。三者任一断了，这里会红。
    """
    import json
    import os

    import aiosqlite

    from app.models.bank_operation import BankOperation
    from app.models.data_source import DataSource
    from app.services.secret_box import encrypt_secret
    from tests.test_upstream_snapshots import (
        _get, _seed_api, _seed_example, _seed_project,
    )

    code = "upbindsql"
    p = await _seed_project(session, code)
    a = await _seed_api(session, p, "/a")
    await _seed_example(session, a, json.dumps({"order_id": 1}))

    dbf = "/tmp/w5-upbind-sql.db"
    if os.path.exists(dbf):
        os.remove(dbf)
    async with aiosqlite.connect(dbf) as db:
        await db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
        await db.executemany(
            "INSERT INTO t (id, name) VALUES (?, ?)", [(1, "one"), (2, "two")])
        await db.commit()

    ds = DataSource(
        project_id=p.id, name="上游库", db_type="sqlite", host="localhost",
        port=None, database_name=dbf, username="",
        password_enc=encrypt_secret(""),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)

    async def _mk_op(upstream_api_id: int, name: str) -> BankOperation:
        op = BankOperation(
            project_id=p.id, name=name, op_type="db_query",
            datasource_id=ds.id,
            sql_text=(
                "SELECT name FROM t WHERE id = "
                f":upstream.api.{upstream_api_id}.body.order_id"
            ),
            capture_rules=[{"var": "order_name", "path": "$.rows[0].name"}],
            timeout_ms=5000, max_rows=10, is_write=False,
        )
        session.add(op)
        await session.commit()
        await session.refresh(op)
        return op

    async def _mk_api_with_pre(path: str, op: BankOperation, body: dict):
        api = await _seed_api(session, p, path)
        api.pre_steps = [{"op_id": op.id}]
        await session.commit()
        await _seed_example(session, api, json.dumps(body))
        return api

    op_ok = await _mk_op(a.id, "按上游查")
    await _mk_api_with_pre("/b", op_ok, {"got": "${vars.interface.order_name}"})

    # A 先被真实调用一次（成功响应才会留快照），B 再引用
    ra = await _get(None, f"/mock/{code}/a")
    assert ra.status_code == 200, ra.text
    rb = await _get(None, f"/mock/{code}/b")
    assert rb.status_code == 200, rb.text
    assert rb.json() == {"got": "one"}, rb.text
    # 响应头如实暴露"这次用了哪条 A 快照"
    assert f"api:{a.id}#" in rb.headers.get("x-mock-upstream", ""), rb.headers

    # 从未调用过的 api id：前置步骤失败。
    # ⚠️ 对外是 **500 + 脱敏文案**（mock.py 既有契约：pre_steps_failed 只给通用
    # message，细节留在调用日志，见 mock.py 的 error_payload 注释）；点名完整
    # 占位符的可操作文案落在 steps_detail 里。spec §2 写的"400 点名"在
    # step_runner/数据银行试运行那一层成立，mock 端点这层被既有脱敏契约覆盖
    # —— 这是"规格与现有代码冲突"的一处，已按现有契约实现并汇报。
    from app.models.request_log import RequestLog
    from sqlalchemy import select

    a_never = await _seed_api(session, p, "/a-never")
    op_missing = await _mk_op(a_never.id, "缺上游")
    b_missing = await _mk_api_with_pre(
        "/b-missing", op_missing, {"got": "unreachable"})
    r_missing = await _get(None, f"/mock/{code}/b-missing")
    placeholder = f":upstream.api.{a_never.id}.body.order_id"
    # 无条件断言 500（审计 G-4：原先的 if/else 双分支把 400 与 500 都放过，
    # 等于没钉）。mock 端点沿用既有脱敏契约：对外 500 + 通用文案，点名完整
    # 占位符的可操作细节只进调用日志的 steps_detail。
    assert r_missing.status_code == 500, r_missing.text
    body_missing = r_missing.json()
    assert body_missing["error"] == "pre_steps_failed", body_missing
    # 对外不泄露 SQL/占位细节（脱敏契约不能被本次改动破掉）
    assert ":upstream." not in body_missing["message"], body_missing
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.api_id == b_missing.id)
            .order_by(RequestLog.id.desc()).limit(1)
        )
    ).scalar_one()
    detail = json.dumps(log.steps_detail, ensure_ascii=False)
    assert placeholder in detail, detail
    assert "30 分钟" in detail, detail
    assert "required:false" in detail, detail
