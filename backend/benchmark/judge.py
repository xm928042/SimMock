"""探针判定 + 归因（基准 v2）。

渲染模板 → 逐探针断言 → 跨探针断言 → 用例级判定与归因码。
渲染用平台真实引擎（与生产同源）；断言用 asserts.py（纯机械）。

2026-10-15 对抗验证修复（subagent 审计发现，逐条有回归测试）：
- P2-3 空/缺失 probes 不再「真空通过」，归因 no_probes
- P1-3 断言配置写错转为归因码，不抛异常（原先校准测试会变 ERROR）
- P0-2 has_limit 先剥字符串字面量与注释；sql_regex 支持 literal
- P0-3 行数断言在 row_count 触顶时 fail-closed（inconclusive）
- P2-7 columns_* 的 value 必须是列表
"""

from __future__ import annotations

import json
import re
from typing import Any

from benchmark.asserts import PathError, check_assert, check_cross_probe

# SQL 里「不是可执行骨架」的部分：字符串字面量、标识符引号、三种注释
_SQL_NOISE_RE = re.compile(
    r"'(?:[^'\\]|\\.|'')*'"
    r'|"(?:[^"\\]|\\.|"")*"'
    r"|`[^`]*`"
    r"|--[^\n]*"
    r"|#[^\n]*"
    r"|/\*.*?\*/",
    re.S,
)


def _strip_sql_noise(sql: str) -> str:
    """剥掉字符串字面量与注释，只留可执行骨架。

    P0-2：不剥的话，`WHERE note = 'no limit'` 或 `-- 需要加 LIMIT` 会被
    has_limit 误判成「有 LIMIT」。
    """
    return _SQL_NOISE_RE.sub(" ", sql or "")


def render_probe(
    template: str, mode: str, context: dict | None, sample_vars: dict | None
) -> tuple[bool, Any, str | None]:
    """按探针上下文渲染模板，返回 (ok, output, error)。

    json 模式：解析为 Python 对象（断言在对象上做，不受空白/键序影响）。
    text 模式：返回字符串。
    """
    from app.services.ai_assist import _build_validation_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    ctx = _build_validation_context(context, sample_vars)
    try:
        if mode == "json":
            return True, json.loads(render_json(template, ctx)), None
        return True, render_text(template, ctx), None
    except TemplateRenderError as e:
        return False, None, f"[{e.code}] {e}"
    except Exception as e:  # noqa: BLE001 —— 判定层把一切异常转为可归因的失败
        return False, None, f"{type(e).__name__}: {e}"


def judge_case(template: str, case: dict) -> dict:
    """对一条用例执行全部探针，返回判定结果。

    attribution 取值：
      no_probes                       —— 用例没写断言（写坏用例，fail-closed）
      ok
      render_fail:<detail>            —— 某探针渲染失败
      assert_fail:<probe>#<idx>:<op>  —— 某探针的第 idx 条断言不匹配
      cross_fail:<detail>             —— 跨探针断言失败
    """
    mode = case.get("mode", "json")
    probes = case.get("probes") or []
    cross = case.get("cross_probes") or []
    # P2-3：没有可执行断言的用例必须 fail-closed，否则键名写错会静默全绿
    if not probes or not any(p.get("expect") for p in probes) and not cross:
        return {
            "case_id": case.get("id"),
            "render_ok": False,
            "semantic_ok": False,
            "attribution": "no_probes",
            "probes": [],
        }

    probes_out: list[dict] = []
    outputs: dict[str, Any] = {}
    render_ok = True
    semantic_ok = True
    attribution = "ok"

    for probe in probes:
        name = probe.get("name")
        if name is None:
            semantic_ok = False
            if attribution == "ok":
                attribution = "no_probes"
            continue
        ok, out, err = render_probe(
            template, mode, probe.get("context"), probe.get("sample_vars")
        )
        entry: dict[str, Any] = {"name": name, "render_ok": ok, "asserts": []}
        if not ok:
            entry["error"] = err
            probes_out.append(entry)
            render_ok = False
            semantic_ok = False
            if attribution == "ok":
                attribution = f"render_fail:{err}"
            continue
        outputs[name] = out
        for idx, spec in enumerate(probe.get("expect") or []):
            try:
                a_ok, detail = check_assert(out, spec)
            except Exception as e:  # noqa: BLE001 —— P1-3：配置错误转归因，不抛
                a_ok, detail = False, f"断言配置错误：{type(e).__name__}: {e}"
            entry["asserts"].append(
                {"index": idx, "op": spec.get("op"), "ok": a_ok, "detail": detail}
            )
            if not a_ok:
                semantic_ok = False
                if attribution == "ok":
                    attribution = f"assert_fail:{name}#{idx}:{spec.get('op')}"
        probes_out.append(entry)

    if semantic_ok:
        for spec in cross:
            try:
                c_ok, detail = check_cross_probe(outputs, spec)
            except Exception as e:  # noqa: BLE001 —— P1-3
                c_ok, detail = False, f"跨探针断言配置错误：{type(e).__name__}: {e}"
            if not c_ok:
                semantic_ok = False
                attribution = f"cross_fail:{detail}"
                break

    return {
        "case_id": case.get("id"),
        "render_ok": render_ok,
        "semantic_ok": semantic_ok,
        "attribution": attribution,
        "probes": probes_out,
    }


_SQL_OPS = {"run_ok", "columns_include", "columns_eq", "rows_eq", "rows_lte", "rows_gte",
            "sql_regex", "has_limit", "capture_max", "capture_path_prefix"}

# generate_sql 调 run_db_query 时传的 max_rows（app/services/ai_assist.py）
_DEFAULT_ROW_CAP = 20


def judge_sql(result: dict, case: dict) -> dict:
    """判定 SQL 生成结果（S2）。断言对象是 generate_sql 的执行结果形态。

    attribution: ok | sql_fail:#<idx>:<op>
    无返回行时列断言记 skipped（不算失败）——空结果集无法判定列。
    行数断言在 row_count 触顶（== max_rows）时 fail-closed（P0-3）。
    """
    asserts: list[dict] = []
    semantic_ok = True
    attribution = "ok"
    cap = result.get("row_cap") or _DEFAULT_ROW_CAP
    for idx, spec in enumerate(case.get("expect") or []):
        op = spec.get("op")
        if op not in _SQL_OPS:
            raise ValueError(f"未知 SQL 断言 op：{op!r}")
        value = spec.get("value")
        entry: dict[str, Any] = {"index": idx, "op": op, "ok": True, "detail": ""}
        if op == "run_ok":
            entry["ok"] = bool(result.get("run_ok"))
            entry["detail"] = "" if entry["ok"] else f"未跑通：{result.get('error')}"
        elif op in ("columns_include", "columns_eq"):
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"{op} 的 value 必须是列表（配置错误）：{value!r}")
            rows = result.get("sample_rows") or []
            if not rows:
                entry["ok"] = True
                entry["skipped"] = True
                entry["detail"] = "无返回行，列断言跳过"
            else:
                cols = set(rows[0].keys())
                if op == "columns_include":
                    missing = [c for c in value if c not in cols]
                    entry["ok"] = not missing
                    entry["detail"] = "" if entry["ok"] else f"缺列：{missing}（实际 {sorted(cols)}）"
                else:
                    entry["ok"] = cols == set(value)
                    entry["detail"] = "" if entry["ok"] else (
                        f"列集不等：期望 {sorted(value)}，实际 {sorted(cols)}")
        elif op in ("rows_eq", "rows_lte", "rows_gte"):
            n = result.get("row_count")
            if not isinstance(n, int) or isinstance(n, bool):
                entry["ok"] = False
                entry["detail"] = f"row_count 不是整数（{n!r}）"
            elif n >= cap:
                # P0-3：触顶说明真实行数未知。只有 rows_gte 且阈值已被满足时可确认。
                if op == "rows_gte" and isinstance(value, int) and value <= n:
                    entry["ok"] = True
                    entry["detail"] = ""
                else:
                    entry["ok"] = False
                    entry["inconclusive"] = True
                    entry["detail"] = (
                        f"行数达到 max_rows 上限 {cap}，真实行数未知，无法判定 {op} {value}")
            else:
                entry["ok"] = {"rows_eq": n == value, "rows_lte": n <= value,
                               "rows_gte": n >= value}[op]
                entry["detail"] = "" if entry["ok"] else f"行数 {n} 不满足 {op} {value}"
        elif op == "sql_regex":
            # 断言落在 SQL 文本上：绕开 row_count 被 max_rows 截断的假信号
            sql = _strip_sql_noise(result.get("sql") or "")
            pattern = re.escape(value) if spec.get("literal") else value
            try:
                hit = re.search(pattern, sql, flags=re.I) is not None
            except re.error as e:
                entry["ok"] = False
                entry["detail"] = f"sql_regex 的 value 不是合法正则（配置错误）：{value!r}（{e}）"
                hit = None
            if hit is not None:
                entry["ok"] = hit
                entry["detail"] = "" if hit else f"SQL 未匹配 {value!r}：{sql[:200]}"
        elif op == "has_limit":
            # P0-2：先剥字符串字面量与注释，避免 'no limit' / -- LIMIT 误判
            sql = _strip_sql_noise(result.get("sql") or "")
            entry["ok"] = re.search(r"\bLIMIT\b", sql, flags=re.I) is not None
            entry["detail"] = "" if entry["ok"] else f"SQL 缺 LIMIT：{sql[:200]}"
        elif op == "capture_max":
            n = len(result.get("capture_suggestions") or [])
            entry["ok"] = n <= value
            entry["detail"] = "" if entry["ok"] else f"捕获建议 {n} 条超过上限 {value}"
        elif op == "capture_path_prefix":
            bad = [s for s in (result.get("capture_suggestions") or [])
                   if not str(s.get("path", "")).startswith(value)]
            entry["ok"] = not bad
            entry["detail"] = "" if entry["ok"] else f"path 前缀不是 {value}：{bad}"
        asserts.append(entry)
        if not entry["ok"] and semantic_ok:
            semantic_ok = False
            attribution = f"sql_fail:#{idx}:{op}"
    return {
        "case_id": case.get("id"),
        "run_ok": bool(result.get("run_ok")),
        "semantic_ok": semantic_ok,
        "attribution": attribution,
        "asserts": asserts,
    }
