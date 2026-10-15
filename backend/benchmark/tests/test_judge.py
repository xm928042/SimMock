"""判定层单测（零 token、无 DB）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_case, render_probe


def _case(probes):
    return {"id": "t-01", "tier": "nested", "mode": "json", "probes": probes}


def test_render_probe_ok():
    ok, out, err = render_probe(
        '{"v": "${request.json.x}"}', "json",
        {"method": "POST", "path": "/", "body": {"x": 1}}, None,
    )
    assert ok is True and err is None
    assert out == {"v": 1}


def test_render_probe_reports_error():
    ok, out, err = render_probe("{not json", "json", {"method": "GET", "path": "/"}, None)
    assert ok is False and err


def test_judge_all_probes_pass():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
        {"name": "b", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
    ])
    r = judge_case('{"v": 1}', case)
    assert r["render_ok"] is True and r["semantic_ok"] is True
    assert r["attribution"] == "ok"


def test_judge_assert_fail_attribution():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 2}]},
    ])
    r = judge_case('{"v": 1}', case)
    assert r["render_ok"] is True and r["semantic_ok"] is False
    assert r["attribution"] == "assert_fail:a#0:eq"


def test_judge_render_fail_short_circuits():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
    ])
    r = judge_case("{broken", case)
    assert r["render_ok"] is False and r["semantic_ok"] is False
    assert r["attribution"].startswith("render_fail:")


def test_judge_cross_probe_distinct():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/a"}, "expect": []},
        {"name": "b", "context": {"method": "GET", "path": "/b"}, "expect": []},
    ])
    case["cross_probes"] = [{"op": "distinct", "probes": ["a", "b"], "path": "$.v"}]
    # 模板对两个探针产出相同值 → distinct 失败
    r = judge_case('{"v": 1}', case)
    assert r["semantic_ok"] is False
    assert r["attribution"].startswith("cross_fail:")


def test_judge_semantic_ok_when_probes_differ():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/a"}, "expect": []},
        {"name": "b", "context": {"method": "GET", "path": "/b"}, "expect": []},
    ])
    case["cross_probes"] = [{"op": "distinct", "probes": ["a", "b"], "path": "$.v"}]
    tpl = '{"v": "${request.path}"}'
    r = judge_case(tpl, case)
    assert r["semantic_ok"] is True


def test_judge_probe_context_actually_used():
    """同一模板在不同探针上下文下必须产出不同结果——否则探针机制是摆设。"""
    case = _case([
        {"name": "vip", "context": {"method": "GET", "path": "/", "headers": {"X-Vip": "true"}},
         "expect": [{"path": "$.tier", "op": "eq", "value": "vip"}]},
        {"name": "plain", "context": {"method": "GET", "path": "/", "headers": {"X-Vip": "false"}},
         "expect": [{"path": "$.tier", "op": "eq", "value": "normal"}]},
    ])
    tpl = ('{"$if": "request.headers[\'X-Vip\'] == \'true\'", '
           '"$then": {"tier": "vip"}, "$else": {"tier": "normal"}}')
    r = judge_case(tpl, case)
    assert r["semantic_ok"] is True, r["attribution"]
    # 忽略头部的模板必须在 plain 探针上挂掉
    r2 = judge_case('{"tier": "vip"}', case)
    assert r2["semantic_ok"] is False
    assert r2["attribution"] == "assert_fail:plain#0:eq"


# ---------- 对抗验证发现（2026-10-15 subagent 审计）新增的缺陷回归测试 ----------

def test_judge_empty_probes_is_not_semantic_ok():
    """P2-3：probes 为空/缺失时原先返回全绿——写坏用例会「真空通过」。"""
    for case in ({"id": "x", "probes": []}, {"id": "x"}, {"id": "x", "probes": [{"name": "a"}]}):
        r = judge_case('{"v": 1}', case)
        assert r["semantic_ok"] is False, f"{case} 不该判通过"
        assert r["attribution"] == "no_probes"


def test_judge_malformed_assert_becomes_attribution_not_exception():
    """P1-3：断言配置写错（between 缺 max）必须是归因码，不能抛异常。"""
    case = _case([{"name": "a", "context": {"method": "GET", "path": "/"},
                   "expect": [{"path": "$.v", "op": "between", "min": 0}]}])
    r = judge_case('{"v": 5}', case)
    assert r["semantic_ok"] is False
    assert r["attribution"] == "assert_fail:a#0:between"


def test_judge_text_mode_works():
    """P2-9：text 模式此前零测试。"""
    case = {"id": "t", "mode": "text",
            "probes": [{"name": "a", "context": {"method": "GET", "path": "/"},
                        "expect": [{"path": "$", "op": "contains", "value": "hello"}]}]}
    assert judge_case("say hello world", case)["semantic_ok"] is True
    assert judge_case("nothing here", case)["semantic_ok"] is False


def test_judge_sample_vars_are_used():
    """P2-9：sample_vars 此前零测试——探针变量必须真的注入渲染上下文。"""
    case = {"id": "t", "mode": "json",
            "probes": [{"name": "on", "context": {"method": "GET", "path": "/"},
                        "sample_vars": {"global": {"mode": "on"}},
                        "expect": [{"path": "$.v", "op": "eq", "value": "on"}]},
                       {"name": "off", "context": {"method": "GET", "path": "/"},
                        "sample_vars": {"global": {"mode": "off"}},
                        "expect": [{"path": "$.v", "op": "eq", "value": "off"}]}]}
    assert judge_case('{"v": "${vars.global.mode}"}', case)["semantic_ok"] is True


# ---------- judge_sql（P0-1：此前零测试覆盖） ----------

from benchmark.judge import judge_sql  # noqa: E402


def _sql_case(expect):
    return {"id": "sql-t", "tier": "sql", "surface": "sql", "intent": "x",
            "datasource_id": 4, "expect": expect}


def test_judge_sql_run_ok_and_columns_eq():
    result = {"sql": "SELECT id, name FROM mockplat_projects", "run_ok": True,
              "sample_rows": [{"id": 1, "name": "p"}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([
        {"op": "run_ok"}, {"op": "columns_eq", "value": ["id", "name"]}, {"op": "rows_eq", "value": 1}]))
    assert r["semantic_ok"] is True and r["attribution"] == "ok"


def test_judge_sql_fails_when_not_run():
    result = {"sql": "SELECT 1", "run_ok": False, "sample_rows": [], "row_count": 0,
              "capture_suggestions": [], "error": "boom"}
    r = judge_sql(result, _sql_case([{"op": "run_ok"}]))
    assert r["semantic_ok"] is False and r["attribution"] == "sql_fail:#0:run_ok"


def test_judge_sql_columns_eq_catches_extra_column():
    result = {"sql": "SELECT * FROM t", "run_ok": True,
              "sample_rows": [{"id": 1, "name": "p", "extra": 1}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_eq", "value": ["id", "name"]}]))
    assert r["semantic_ok"] is False and "extra" in r["asserts"][0]["detail"]


def test_judge_sql_columns_eq_requires_list_value():
    """P2-7：value 传字符串会被拆成字符集，必须判配置错误（干净失败，不抛）。"""
    result = {"sql": "SELECT id FROM t", "run_ok": True,
              "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_eq", "value": "id"}]))
    assert r["semantic_ok"] is False and "配置错误" in r["asserts"][0]["detail"]


def test_judge_sql_sql_regex_catches_missing_where():
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    no_where = dict(base, sql="SELECT id FROM mockplat_apis")
    assert judge_sql(no_where, _sql_case([{"op": "sql_regex", "value": r"\bWHERE\b"}]))["semantic_ok"] is False
    with_where = dict(base, sql="SELECT id FROM mockplat_apis WHERE project_id = 2")
    assert judge_sql(with_where, _sql_case([{"op": "sql_regex", "value": r"\bWHERE\b"}]))["semantic_ok"] is True


def test_judge_sql_has_limit_ignores_string_literal():
    """P0-2：LIMIT 出现在字符串字面量里不算有 LIMIT。"""
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    fake = dict(base, sql="SELECT id FROM t WHERE note = 'no limit'")
    assert judge_sql(fake, _sql_case([{"op": "has_limit"}]))["semantic_ok"] is False
    fake2 = dict(base, sql="SELECT id FROM t WHERE note = 'LIMIT 10'")
    assert judge_sql(fake2, _sql_case([{"op": "has_limit"}]))["semantic_ok"] is False


def test_judge_sql_has_limit_ignores_comment():
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    c1 = dict(base, sql="SELECT id FROM t -- 需要加 LIMIT")
    assert judge_sql(c1, _sql_case([{"op": "has_limit"}]))["semantic_ok"] is False
    c2 = dict(base, sql="SELECT id FROM t /* LIMIT 10 */")
    assert judge_sql(c2, _sql_case([{"op": "has_limit"}]))["semantic_ok"] is False
    real = dict(base, sql="SELECT id FROM t LIMIT 10")
    assert judge_sql(real, _sql_case([{"op": "has_limit"}]))["semantic_ok"] is True


def test_judge_sql_sql_regex_literal_option():
    """P0-2：literal=true 时 value 按字面匹配，元字符不被当通配。"""
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    # "1.0" 当正则能匹配 "150"（点号是通配），当字面量则不能——这条才具区分力
    a = dict(base, sql="SELECT 150")
    assert judge_sql(a, _sql_case([{"op": "sql_regex", "value": "1.0", "literal": True}]))["semantic_ok"] is False
    assert judge_sql(a, _sql_case([{"op": "sql_regex", "value": "1.0"}]))["semantic_ok"] is True
    b = dict(base, sql="SELECT 1.0")
    assert judge_sql(b, _sql_case([{"op": "sql_regex", "value": "1.0", "literal": True}]))["semantic_ok"] is True


def test_judge_sql_rows_assertion_inconclusive_at_cap():
    """P0-3：row_count 达到 max_rows 上限时行数断言无法判定，必须 fail-closed。"""
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "capture_suggestions": [],
            "sql": "SELECT id FROM t", "row_cap": 20}
    capped = dict(base, row_count=20)
    r = judge_sql(capped, _sql_case([{"op": "rows_eq", "value": 20}]))
    assert r["semantic_ok"] is False and r["asserts"][0].get("inconclusive") is True
    r2 = judge_sql(dict(base, row_count=20), _sql_case([{"op": "rows_lte", "value": 20}]))
    assert r2["semantic_ok"] is False
    # 未到上限时正常判定
    assert judge_sql(dict(base, row_count=5), _sql_case([{"op": "rows_eq", "value": 5}]))["semantic_ok"] is True


def test_judge_sql_capture_shape():
    result = {"sql": "SELECT id FROM t", "run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1,
              "capture_suggestions": [{"var": "v1", "path": "$.rows[0].id"}]}
    assert judge_sql(result, _sql_case([{"op": "capture_max", "value": 3},
                                        {"op": "capture_path_prefix", "value": "$.rows"}]))["semantic_ok"] is True
    bad = dict(result, capture_suggestions=[{"var": "v", "path": "rows[0].id"}])
    assert judge_sql(bad, _sql_case([{"op": "capture_path_prefix", "value": "$.rows"}]))["semantic_ok"] is False


def test_judge_sql_empty_rows_fails_closed_on_columns():
    """0 行时列断言必须 fail-closed。

    审计发现（2026-10-15）：原行为是「跳过、算通过」——于是「WHERE 值写错 →
    查不到任何行」反而能过。改为：0 行意味着结果为空，列断言无法证明正确性。
    """
    result = {"sql": "SELECT id FROM t WHERE 1=0", "run_ok": True, "sample_rows": [],
              "row_count": 0, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_eq", "value": ["id"]}]))
    assert r["semantic_ok"] is False
    assert r["asserts"][0]["skipped"] is True
    assert "fail-closed" in r["asserts"][0]["detail"]


def test_judge_sql_unknown_op_is_clean_failure():
    """未知 op 属配置错误：干净失败（M1），不冒泡中断校准。"""
    result = {"sql": "SELECT 1", "run_ok": True, "sample_rows": [], "row_count": 0,
              "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "nope"}]))
    assert r["semantic_ok"] is False and "配置错误" in r["asserts"][0]["detail"]


# ---------- 第二轮对抗验证发现（2026-10-15 subagent 复验） ----------

def test_judge_sql_empty_expect_is_not_semantic_ok():
    """H1：judge_sql 缺 no_expect 守卫，expect 写错键名会真空通过。"""
    result = {"sql": "SELECT 1", "run_ok": True, "sample_rows": [{"a": 1}],
              "row_count": 1, "capture_suggestions": []}
    for case in ({"id": "x", "expect": []}, {"id": "x"}, {"id": "x", "expects": [{"op": "run_ok"}]}):
        r = judge_sql(result, case)
        assert r["semantic_ok"] is False, f"{case} 不该判通过"
        assert r["attribution"] == "no_expect"


def test_judge_non_dict_probe_or_assert_is_attribution_not_exception():
    """H2：probes/expect 元素不是 dict 时必须是归因码，不能抛异常。"""
    # expect 元素是字符串 / None
    case = _case([{"name": "a", "context": {"method": "GET", "path": "/"}, "expect": ["eq"]}])
    r = judge_case('{"v": 1}', case)
    assert r["semantic_ok"] is False and r["attribution"].startswith("assert_fail:a#0")
    # probes 元素是字符串
    r2 = judge_case('{"v": 1}', {"id": "x", "probes": ["p"]})
    assert r2["semantic_ok"] is False


def test_judge_sql_non_dict_expect_is_attribution_not_exception():
    result = {"sql": "SELECT 1", "run_ok": True, "sample_rows": [], "row_count": 0,
              "capture_suggestions": []}
    r = judge_sql(result, {"id": "x", "expect": ["run_ok"]})
    assert r["semantic_ok"] is False and r["attribution"].startswith("sql_fail:#0")


def test_judge_sql_config_error_returns_clean_failure():
    """M1：judge_sql 的配置错误必须干净失败，不能抛异常（否则校准整轮中断）。"""
    base = {"sql": "SELECT id FROM t", "run_ok": True, "sample_rows": [{"id": 1}],
            "row_count": 1, "capture_suggestions": []}
    for spec in ({"op": "rows_eq", "value": "5"},
                 {"op": "rows_lte", "value": None},
                 {"op": "capture_max"},
                 {"op": "capture_path_prefix"},
                 {"op": "sql_regex"}):
        r = judge_sql(base, _sql_case([spec]))
        assert r["semantic_ok"] is False, f"{spec} 应干净失败"
        assert "配置错误" in r["asserts"][0]["detail"], spec


def test_judge_sql_regex_matches_raw_sql_by_default():
    """M2：sql_regex 默认匹配原始 SQL，否则反引号标识符会被系统性判失败。"""
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    bt = dict(base, sql="SELECT `id` FROM `mockplat_apis`")
    assert judge_sql(bt, _sql_case([{"op": "sql_regex", "value": r"\bFROM\b"}]))["semantic_ok"] is True
    assert judge_sql(bt, _sql_case([{"op": "sql_regex", "value": "mockplat_apis"}]))["semantic_ok"] is True
    # 字面量里的内容默认也能匹配（raw）
    lit = dict(base, sql="SELECT id FROM t WHERE status='active'")
    assert judge_sql(lit, _sql_case([{"op": "sql_regex", "value": "status='active'", "literal": True}]))["semantic_ok"] is True
    # 显式要骨架时，落在字符串字面量里的内容匹配不到
    assert judge_sql(lit, _sql_case([{"op": "sql_regex", "value": "active", "on": "skeleton"}]))["semantic_ok"] is False
    assert judge_sql(lit, _sql_case([{"op": "sql_regex", "value": "active"}]))["semantic_ok"] is True


def test_judge_sql_row_cap_comes_from_result():
    """M3：row_cap 必须能被 result 覆盖（否则与 ai_assist 的 max_rows 两处魔数会错位）。"""
    base = {"sql": "SELECT id FROM t", "run_ok": True, "sample_rows": [{"id": 1}],
            "capture_suggestions": []}
    # cap=50 时 row_count=20 属正常判定，不该 inconclusive
    r = judge_sql(dict(base, row_count=20, row_cap=50), _sql_case([{"op": "rows_eq", "value": 20}]))
    assert r["semantic_ok"] is True
    # cap=20 时同样输入应 inconclusive
    r2 = judge_sql(dict(base, row_count=20, row_cap=20), _sql_case([{"op": "rows_eq", "value": 20}]))
    assert r2["semantic_ok"] is False


def test_generate_sql_returns_row_cap_matching_max_rows():
    """M3：generate_sql 返回的 row_cap 必须与实际传给 run_db_query 的 max_rows 同源。"""
    import inspect

    from app.services import ai_assist
    src = inspect.getsource(ai_assist.generate_sql)
    assert "row_cap" in src, "generate_sql 必须返回 row_cap"
    # 关键不变量：传给 run_db_query 的 max_rows 与回传的 row_cap 必须**同源**
    assert "max_rows=_max_rows" in src and '"row_cap": _max_rows' in src, (
        "row_cap 必须与传给 run_db_query 的 max_rows 同源，不能各写一个魔数")


def test_judge_template_runs_lint_first():
    """judge_template 必须与生产链路一致：lint 先于渲染。

    否则「lint 拦下的错误」会被显示成「渲染错误」，归因分析误导。
    """
    from benchmark.judge import judge_template
    case = _case([{"name": "a", "context": {"method": "GET", "path": "/"},
                   "expect": [{"path": "$.v", "op": "eq", "value": 1}]}])
    # 这个模板能渲染（渲染层不报错），但 lint 会拦下（$if 与普通键并列）
    r = judge_template('{"status": 1, "$if": "1==1", "$then": {"v": 1}}', case)
    assert r["render_ok"] is False and r["lint_hit"] is True
    assert "lint_if_sibling_keys" in r["attribution"]
    # 干净模板照常判定
    assert judge_template('{"v": 1}', case)["semantic_ok"] is True
