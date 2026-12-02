#!/usr/bin/env python3
"""调用日志诊断的变异验证（daily / top_ips / finalize / hourly / 不同 IP /
率与延迟 / 命名范围）。

用法：cd backend && .venv/bin/python scripts/mutation_call_log_diagnosis.py

每条变异：锚点唯一 -> 落盘校验 -> 跑目标测试（期望 rc=1 且是断言失败）->
finally 还原并校验 sha256。任何一条没有变红都视为验证失败。
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIAG = ROOT / "app/services/ai_assistant/log_diagnosis.py"
PROMPT = ROOT / "app/services/ai_assistant/prompt.py"
MOCK = ROOT / "app/routers/mock.py"
PROXY = ROOT / "app/services/fallback_proxy.py"
TESTFILE = "tests/test_ai_assistant_log_diagnosis.py"

T_HOURLY_WORD = "test_hourly_wording_is_detected"
T_HOURLY_BREAKDOWN = "test_hourly_breakdown_scopes_and_renders"
T_HOURLY_EMPTY = "test_hourly_empty_result_and_long_window_note"
T_HOURLY_PROMPT = "test_prompt_mentions_hourly_utc"
T_UNIQUE_WORD = "test_unique_ip_wording_is_detected"
T_UNIQUE_COUNT = "test_unique_ip_count_scopes_and_renders"
T_UNIQUE_BOUND = "test_unique_ip_count_is_bounded"
T_UNIQUE_PROMPT = "test_prompt_mentions_top_ips_and_spoofing"
T_RATE_WORD = "test_rate_and_latency_wording_is_detected"
T_RATE_ANSWER = "test_rate_and_latency_answer_uses_summary_basis"
T_PCT_ANSWER = "test_percentile_question_is_answered"
T_PCT_RANK = "test_percentile_uses_nearest_rank_and_skips_nulls"
T_PCT_SKIP = "test_percentile_not_computed_without_request"
T_PCT_EMPTY = "test_percentile_without_samples_is_stated"
T_PCT_PROMPT = "test_prompt_mentions_percentiles"
T_TIMEOUT_RULE = "test_proxy_timeout_logs_upstream_timeout_rule"
T_TIMEOUT_META = "test_upstream_timeout_kind_is_actionable_and_labeled"
T_TIMEOUT_EN = "test_timeout_kind_reason_in_english"
T_TIMEOUT_E2E = "test_mock_timeout_end_to_end"
T_TIMEOUT_PROXY = "test_forward_timeout_raises_proxy_timeout_error"
T_TIMEOUT_FAILURE_RULES = "test_failure_rules_does_not_absorb_timeout"
T_NAMED_PROJECT = "test_named_project_in_question_narrows_scope"
T_NAMED_API = "test_named_api_in_question_narrows_scope"
T_NAMED_AMBIG = "test_named_scope_ambiguity_and_invisible_projects"
T_GLOBAL_HINT = "test_global_hint_beats_named_project"
T_STATUS_WORD = "test_status_code_wording_is_detected"
T_STATUS_SCOPE = "test_status_code_scopes_summary_and_answers"
T_STATUS_PROMPT = "test_prompt_mentions_status_scope"
T_ANOMALY_CLASS = "test_anomaly_kinds_classify_by_evidence"
T_ANOMALY_EXPECTED = "test_expected_example_status_is_not_reported_as_platform_failure"
T_ANOMALY_EMPTY = "test_anomaly_kinds_empty_after_status_filter"
T_ANOMALY_CAP = "test_anomaly_kind_statuses_are_capped"
T_ANOMALY_PROMPT = "test_prompt_mentions_anomaly_kinds"
T_ANOMALY_FINALIZE = "test_finalize_drops_anomaly_kinds_last"
T_UNEXPLAINED = "test_unexplained_status_is_not_blamed_on_example_config"
T_FALLBACK_NULL = "test_fallback_upstream_without_status_is_log_integrity"
T_RULES_CAP = "test_anomaly_kind_rules_are_capped"
T_RECENT_COVER = "test_recent_anomalies_cover_slow_and_missing_status"
T_PAYLOAD_HEADER = "test_payload_limit_reserves_prompt_block_header"
T_TREND_COMPARE = "test_trend_compares_previous_equal_window"
T_TREND_BASELINE = "test_trend_without_previous_baseline_omits_ratio"
T_TREND_SCOPE = "test_trend_respects_status_filter_and_visibility"
T_TREND_CAP = "test_trend_lists_are_capped"
T_TREND_FINALIZE = "test_finalize_drops_trend_before_anomaly_kinds"
T_TREND_PROMPT = "test_prompt_mentions_trend"
T_TREND_EMPTY = "test_render_skips_trend_when_both_windows_empty"
T_KIND_TOP = "test_anomaly_kinds_include_top_apis"
T_KIND_TOP_CAP = "test_anomaly_kind_top_apis_are_capped"
T_KIND_TOP_SCOPE = "test_anomaly_kind_top_apis_respect_visibility"
T_KIND_TOP_FALLBACK = "test_kind_top_apis_skip_successful_fallback"
T_FINALIZE_TOP_APIS = "test_finalize_strips_kind_top_apis_before_daily_details"

MUTATIONS: list[dict] = [
    # ---------------- daily / top_ips / finalize ----------------
    # ---------------- daily ----------------
    {
        "id": "D1",
        "desc": "删掉 daily 意图分支",
        "file": DIAG,
        "old": """        if _wants_daily(clause):
            return True
""",
        "new": "",
        "test": "test_daily_wording_is_detected",
    },
    {
        "id": "D2",
        "desc": "parse_log_query_args 不再标记 daily",
        "file": DIAG,
        "old": '        "daily": _wants_daily(text),',
        "new": '        "daily": False,',
        "test": "test_daily_wording_is_detected",
    },
    {
        "id": "D3",
        "desc": "daily 判据退回「日粒度 + 接口」误吞配置问法",
        "file": DIAG,
        "old": """        if not _DAILY_RE.search(clause):
            continue
        if (_TRAFFIC_RE.search(clause) or _LOG_NOUN_RE.search(clause)
                or _ERROR_CODE_RE.search(clause)
                or ((_COUNT_RE.search(clause) or _ISSUE_RE.search(clause))
                    and _SURFACE_RE.search(clause))):
            return True""",
        "new": """        if not _DAILY_RE.search(clause):
            continue
        if _SURFACE_RE.search(clause):
            return True""",
        "test": "test_daily_wording_rejects_config_and_billing",
    },
    {
        "id": "D4",
        "desc": "daily 不说明 UTC 自然日口径",
        "file": DIAG,
        "old": """        notes.insert(
            0,
            "Daily dates use the server's UTC calendar day."
            if english else
            "按天日期按服务端 UTC 自然日划分。",
        )
""",
        "new": "",
        "test": "test_daily_breakdown_spans_window_and_scopes",
    },
    {
        "id": "D5",
        "desc": "daily 时间下界不夹到 14 天",
        "file": DIAG,
        "old": "    return max(start, floor), start < floor",
        "new": "    return start, False",
        "test": "test_daily_breakdown_is_bounded_to_14_days",
    },
    {
        "id": "D6",
        "desc": "daily 汇总不在 Python 侧保留 15 个桶",
        "file": DIAG,
        "old": "    ][-(DAILY_MAX_DAYS + 1):]",
        "new": "    ]",
        "test": "test_daily_summary_helper_keeps_at_most_15_buckets",
    },
    {
        "id": "D7",
        "desc": "daily 接口明细不做 top3 限制",
        "file": DIAG,
        "old": """            .order_by(func.count(RequestLog.id).desc(), RequestLog.api_id.asc())
            .limit(DAILY_TOP_ENTITIES)
        )
    ).all()""",
        "new": """            .order_by(func.count(RequestLog.id).desc(), RequestLog.api_id.asc())
        )
    ).all()""",
        "test": "test_daily_breakdown_is_bounded_to_14_days",
    },
    {
        "id": "D8",
        "desc": "daily 接口明细忽略 14 天下界",
        "file": DIAG,
        "old": """    base = (
        *conds,
        RequestLog.created_at >= cutoff,
        RequestLog.api_id.isnot(None),
    )""",
        "new": """    base = (
        *conds,
        RequestLog.api_id.isnot(None),
    )""",
        "test": "test_daily_breakdown_is_bounded_to_14_days",
    },
    {
        "id": "D8b",
        "desc": "daily 项目明细忽略 14 天下界",
        "file": DIAG,
        "old": """    base = (
        *conds,
        RequestLog.created_at >= cutoff,
        RequestLog.project_id.isnot(None),
    )""",
        "new": """    base = (
        *conds,
        RequestLog.project_id.isnot(None),
    )""",
        "test": "test_daily_breakdown_is_bounded_to_14_days",
    },
    {
        "id": "D9",
        "desc": "事实回答不渲染每日计数行",
        "file": DIAG,
        "old": "        for row in daily[: DAILY_MAX_DAYS + 1]:",
        "new": "        for row in []:",
        "test": "test_daily_breakdown_spans_window_and_scopes",
    },
    {
        "id": "D10",
        "desc": "daily 空结果不解释",
        "file": DIAG,
        "old": '    elif "daily" in payload and "daily" not in (payload.get("omitted") or []):',
        "new": "    elif False:",
        "test": "test_daily_empty_result_is_explained_and_keeps_truncation",
    },
    {
        "id": "D11",
        "desc": "daily 为空时丢掉 truncated 标记",
        "file": DIAG,
        "old": '    if not payload.get("daily") and not payload.get("daily_truncated"):',
        "new": '    if not payload.get("daily"):',
        "test": "test_daily_empty_result_is_explained_and_keeps_truncation",
    },
    {
        "id": "D12",
        "desc": "daily 回看窗口从 14 天改成 13 天",
        "file": DIAG,
        "old": "DAILY_MAX_DAYS = 14",
        "new": "DAILY_MAX_DAYS = 13",
        "test": "test_daily_breakdown_is_bounded_to_14_days",
    },
    # ---------------- top IPs ----------------
    {
        "id": "I1",
        "desc": "删掉 IP 意图分支",
        "file": DIAG,
        "old": """        if _wants_ip_ranking(clause):
            return True
""",
        "new": "",
        "test": "test_ip_wording_is_detected",
    },
    {
        "id": "I2",
        "desc": "IP 判据不认「访问」",
        "file": DIAG,
        "old": """                _IP_RANK_RE.search(clause)
                or _IP_ACTIVITY_RE.search(clause)""",
        "new": """                _IP_RANK_RE.search(clause)""",
        "test": "test_ip_access_wording_is_detected",
    },
    {
        "id": "I2b",
        "desc": "IP 判据不认 IPv6",
        "file": DIAG,
        "old": 'r"(?<![A-Za-z])(?:client\\s*ip|source\\s*ip|ipv[46]|ips?|"',
        "new": 'r"(?<![A-Za-z])(?:client\\s*ip|source\\s*ip|ips?|"',
        "test": "test_ip_wording_is_detected",
    },
    {
        "id": "I2c",
        "desc": "IP 判据不做 NFKC 归一化",
        "file": DIAG,
        "old": """    # 全角「ＩＰ」/「１.２.３.４」先归一化，判据与用户看到的字符无关。
    normalized = unicodedata.normalize("NFKC", text or "")""",
        "new": "    normalized = text or \"\"",
        "test": "test_daily_and_ip_reject_quota_and_failure_diagnosis",
    },
    {
        "id": "I3",
        "desc": "parse_log_query_args 不再标记 ips",
        "file": DIAG,
        "old": '        "ips": _wants_ip_ranking(text),',
        "new": '        "ips": False,',
        "test": "test_ip_wording_is_detected",
    },
    {
        "id": "I4",
        "desc": "IP 聚合丢掉项目可见性条件",
        "file": DIAG,
        "old": """            .where(
                *conds,
                RequestLog.client_ip.isnot(None),
                func.trim(RequestLog.client_ip) != "",
            )
            .group_by(RequestLog.client_ip)
            .order_by(
                func.count(RequestLog.id).desc(),
                RequestLog.client_ip.asc(),
            )""",
        "new": """            .where(
                RequestLog.client_ip.isnot(None),
                func.trim(RequestLog.client_ip) != "",
            )
            .group_by(RequestLog.client_ip)
            .order_by(
                func.count(RequestLog.id).desc(),
                RequestLog.client_ip.asc(),
            )""",
        "test": "test_top_ips_scopes_orders_and_excludes_null",
    },
    {
        "id": "I6",
        "desc": "IP 排行不截到 10 条",
        "file": DIAG,
        "old": "    )[:10]",
        "new": "    )",
        "test": "test_top_ips_bounded_and_sanitized",
    },
    {
        "id": "I7",
        "desc": "IP 查询只取 1 行（无法填满 10 条）",
        "file": DIAG,
        "old": "            .limit(50)",
        "new": "            .limit(1)",
        "test": "test_top_ips_bounded_and_sanitized",
    },
    {
        "id": "I8",
        "desc": "非法 IP 文本原样进入排行",
        "file": DIAG,
        "old": """    except ValueError:
        return None""",
        "new": """    except ValueError:
        return text""",
        "test": "test_top_ips_rejects_invalid_ip_text",
    },
    {
        "id": "I9",
        "desc": "IPv6 不归一化（等价写法不合并）",
        "file": DIAG,
        "old": "    return str(address)",
        "new": "    return text",
        "test": "test_top_ips_normalizes_ipv6",
    },
    {
        "id": "I10",
        "desc": "IP 查询不写 XFF 可伪造说明",
        "file": DIAG,
        "old": "        notes.append(_IP_CAVEAT_EN if english else _IP_CAVEAT_ZH)",
        "new": "        pass",
        "test": "test_top_ips_scopes_orders_and_excludes_null",
    },
    {
        "id": "I11",
        "desc": "IP 排行缺最近调用时间",
        "file": DIAG,
        "old": '                "last_at": last_at,',
        "new": '                "last_at": None,',
        "test": "test_top_ips_scopes_orders_and_excludes_null",
    },
    {
        "id": "I12",
        "desc": "等价 IPv6 不累加计数（只留最后一段）",
        "file": DIAG,
        "old": '            item["calls"] += int(r.calls or 0)',
        "new": '            item["calls"] = int(r.calls or 0)',
        "test": "test_top_ips_normalizes_ipv6",
    },
    {
        "id": "I13",
        "desc": "事实回答丢掉 IP 行",
        "file": DIAG,
        "old": """    ips = payload.get("top_ips") or []
    if "top_ips" in payload""",
        "new": """    ips = []
    if "top_ips" in payload""",
        "test": "test_fact_answer_lists_top_ips",
    },
    {
        "id": "I14",
        "desc": "IP 可伪造提示不紧贴排行",
        "file": DIAG,
        "old": "        lines.append(_IP_CAVEAT_EN if english else _IP_CAVEAT_ZH)",
        "new": "        pass",
        "test": "test_fact_answer_lists_top_ips",
    },
    {
        "id": "I15",
        "desc": "IP 空结果不解释",
        "file": DIAG,
        "old": """        if not ips:
            lines.append(
                "- No client IP was recorded in this window."
                if english else
                "- 该时间范围内没有记录到客户端 IP。"
            )""",
        "new": """        if not ips:
            pass""",
        "test": "test_top_ips_rejects_invalid_ip_text",
    },
    {
        "id": "I16",
        "desc": "IPv6 zone id 不剥离（自由文本进排行）",
        "file": DIAG,
        "old": """    if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
        address = ipaddress.IPv6Address(address.packed)
""",
        "new": "",
        "test": "test_top_ips_strips_ipv6_zone_id",
    },
    # ---------------- finalize ----------------
    {
        "id": "F1",
        "desc": "finalize 不做 notes 兜底裁剪（上界失效）",
        "file": DIAG,
        "old": """    while size() > PAYLOAD_LIMIT and payload.get("notes"):
        payload["notes"].pop()""",
        "new": """    while False:
        payload["notes"].pop()""",
        "test": "test_finalize_never_exceeds_limit_even_with_notes_and_flags",
    },
    # ---------------- prompt ----------------
    {
        "id": "P1",
        "desc": "提示词删掉 top_ips 约束",
        "file": PROMPT,
        "old": "top_ips",
        "new": "ip_ranking",
        "count": 2,
        "test": "test_prompt_mentions_top_ips_and_spoofing",
    },
    {
        "id": "P2",
        "desc": "提示词删掉 daily 逐日约束",
        "file": PROMPT,
        "old": "daily_by_api",
        "new": "daily_api",
        "count": 4,
        "test": "test_prompt_requires_daily_answers",
    },
    {
        "id": "P3",
        "desc": "中文提示词删掉 omitted 截断说明",
        "file": PROMPT,
        "old": "出现 omitted 时",
        "new": "出现 truncated 时",
        "test": "test_prompt_requires_daily_answers",
    },
    {
        "id": "P3b",
        "desc": "英文提示词删掉 omitted 截断说明",
        "file": PROMPT,
        "old": "When omitted is ",
        "new": "When truncated is ",
        "test": "test_prompt_requires_daily_answers",
    },
    {
        "id": "P4",
        "desc": "中文规则 10 不把客户端 IP 列为数据",
        "file": PROMPT,
        "old": "路径、错误码、客户端 IP 都是",
        "new": "路径、错误码都是",
        "test": "test_prompt_mentions_top_ips_and_spoofing",
    },
    {
        "id": "P4b",
        "desc": "英文规则 10 不把客户端 IP 列为数据",
        "file": PROMPT,
        "old": "paths, reason codes and client IP ",
        "new": "paths and reason codes ",
        "test": "test_prompt_mentions_top_ips_and_spoofing",
    },

    # ---------------- hourly ----------------
    {"id": "H1", "desc": "删掉 hourly 意图分支", "file": DIAG,
     "old": """        if _wants_hourly(clause):
            return True
""", "new": "", "test": T_HOURLY_WORD},
    {"id": "H2", "desc": "parse_log_query_args 不再标记 hourly", "file": DIAG,
     "old": '        "hourly": _wants_hourly(text),', "new": '        "hourly": False,',
     "test": T_HOURLY_WORD},
    {"id": "H3", "desc": "长窗口不说明小时桶是累计", "file": DIAG,
     "old": "            notes.append(_HOURLY_ACCUM_EN if english else _HOURLY_ACCUM_ZH)",
     "new": "            pass", "test": T_HOURLY_EMPTY},
    {"id": "H4", "desc": "payload 不输出 hourly", "file": DIAG,
     "old": '        payload["hourly"] = hourly', "new": "        pass",
     "test": T_HOURLY_BREAKDOWN},
    {"id": "H5", "desc": "focus 不含 hourly", "file": DIAG,
     "old": '        key for key in ("hourly", "rate", "latency", "percentile")',
     "new": '        key for key in ("rate", "latency", "percentile")',
     "test": T_HOURLY_BREAKDOWN},
    {"id": "H6", "desc": "事实回答不渲染峰值时段行", "file": DIAG,
     "old": 'f"- 调用最多时段：{peak_hour:02d}:00–{peak_hour + 1:02d}:00（UTC），"',
     "new": 'f"- 时段：{peak_hour:02d}:00–{peak_hour + 1:02d}:00（UTC），"',
     "test": T_HOURLY_BREAKDOWN},
    {"id": "H7", "desc": "hourly 空结果不解释", "file": DIAG,
     "old": """                "- 该时间范围内没有调用记录。"
            )
        else:""", "new": """                "- 空。"
            )
        else:""", "test": T_HOURLY_EMPTY},
    {"id": "H8", "desc": "小时桶丢掉服务端错误计数", "file": DIAG,
     "old": "            \"hour\": int(r.hour),\n            \"calls\": int(r.calls or 0),\n            \"server_errors\": int(r.errors or 0),",
     "new": "            \"hour\": int(r.hour),\n            \"calls\": int(r.calls or 0),\n            \"server_errors\": 0,", "test": T_HOURLY_BREAKDOWN},
    {"id": "H9", "desc": "中文提示词不写 hourly UTC 口径", "file": PROMPT,
     "old": "出现 hourly 时，按 UTC 小时回答；查询窗口超过 24 小时时说明各小时桶是",
     "new": "出现按小时结果时，查询窗口超过 24 小时时说明各小时桶是",
     "test": T_HOURLY_PROMPT},
    {"id": "H10", "desc": "英文提示词不写累计口径", "file": PROMPT,
     "old": "its buckets accumulate within the window, not a single day's profile. ",
     "new": "its buckets are counted in the window. ", "test": T_HOURLY_PROMPT},

    # ---------------- unique IPs ----------------
    {"id": "U1", "desc": "去掉「不同 IP + 数量词」判据", "file": DIAG,
     "old": '''                or (_IP_DISTINCT_RE.search(clause)
                    and _IP_COUNT_RE.search(clause))):
            return True
''', "new": """):
            return True
""", "test": T_UNIQUE_WORD},
    {"id": "U2", "desc": "去重不做 IP 归一化（脏文本与等价写法分别计数）", "file": DIAG,
     "old": "        ip = _valid_ip(raw)", "new": "        ip = raw.strip()",
     "test": T_UNIQUE_COUNT},
    {"id": "U3", "desc": "截断标记永远为假", "file": DIAG,
     "old": "    truncated = len(rows) > UNIQUE_IPS_LIMIT",
     "new": "    truncated = False", "test": T_UNIQUE_BOUND},
    {"id": "U4", "desc": "不多取一行就判截断", "file": DIAG,
     "old": "            .limit(UNIQUE_IPS_LIMIT + 1)",
     "new": "            .limit(UNIQUE_IPS_LIMIT)", "test": T_UNIQUE_BOUND},
    {"id": "U5", "desc": "payload 不输出 unique_ips", "file": DIAG,
     "old": '        payload["unique_ips"] = unique_ips\n', "new": "",
     "test": T_UNIQUE_COUNT},
    {"id": "U6", "desc": "事实回答不渲染不同 IP 数", "file": DIAG,
     "old": '                    f"- 共有 {count} 个不同的客户端 IP。"',
     "new": '                    f"- {count}。"', "test": T_UNIQUE_COUNT},
    {"id": "U7", "desc": "截断时不标注下限", "file": DIAG,
     "old": '                    f"- 至少有 {count} 个不同的客户端 IP"',
     "new": '                    f"- 共有 {count} 个不同的客户端 IP"',
     "test": T_UNIQUE_BOUND},
    {"id": "U8", "desc": "去重查询丢掉可见性条件", "file": DIAG,
     "old": """            .where(
                *conds,
                RequestLog.client_ip.isnot(None),
                func.trim(RequestLog.client_ip) != "",
            )
            .group_by(RequestLog.client_ip)
            .order_by(RequestLog.client_ip.asc())
            .limit(UNIQUE_IPS_LIMIT + 1)""",
     "new": """            .where(
                RequestLog.client_ip.isnot(None),
                func.trim(RequestLog.client_ip) != "",
            )
            .group_by(RequestLog.client_ip)
            .order_by(RequestLog.client_ip.asc())
            .limit(UNIQUE_IPS_LIMIT + 1)""",
     "test": T_UNIQUE_COUNT},
    {"id": "U9", "desc": "中文提示词不写 unique_ips 下限口径", "file": PROMPT,
     "old": "出现 unique_ips 时直接给出不同客户端 IP 数；unique_ips_truncated 为真时",
     "new": "出现去重结果时直接给出不同客户端 IP 数；被截断时",
     "test": T_UNIQUE_PROMPT},
    {"id": "U10", "desc": "英文提示词不写 lower bound", "file": PROMPT,
     "old": "unique_ips_truncated is true, say it is only a lower bound. ",
     "new": "unique_ips_truncated is true, say it is approximate. ",
     "test": T_UNIQUE_PROMPT},

    # ---------------- status codes ----------------
    {
        "id": "S1",
        "desc": "500 次 / 500ms 也被当成状态码",
        "file": DIAG,
        "old": '    r"(?<!\\d)([45]\\d\\d)(?!\\d)(?!\\s*(?:次|个|条|万|千|百|多|ms|毫秒))", re.I,',
        "new": '    r"(?<!\\d)([45]\\d\\d)(?!\\d)", re.I,',
        "test": T_STATUS_WORD,
    },
    {
        "id": "S2",
        "desc": "状态码解析不排除配置问法",
        "file": DIAG,
        "old": """        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            continue
        for match in _STATUS_CLASS_RE.finditer(clause):""",
        "new": """        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            pass
        for match in _STATUS_CLASS_RE.finditer(clause):""",
        "test": T_STATUS_WORD,
    },
    {
        "id": "S3",
        "desc": "args 不携带状态码",
        "file": DIAG,
        "old": '        "status_codes": parse_status_codes(text),',
        "new": '        "status_codes": [],',
        "test": T_STATUS_SCOPE,
    },
    {
        "id": "S4",
        "desc": "SQL 条件不套状态码过滤",
        "file": DIAG,
        "old": """    if status_cond is not None:
        scope_conds.append(status_cond)""",
        "new": """    if False:
        scope_conds.append(status_cond)""",
        "test": T_STATUS_SCOPE,
    },
    {
        "id": "S5",
        "desc": "4xx / 5xx 通配不展开",
        "file": DIAG,
        "old": '        elif code in ("4xx", "5xx"):',
        "new": "        elif False:",
        "test": T_STATUS_SCOPE,
    },
    {
        "id": "S6",
        "desc": "结论不写状态码范围",
        "file": DIAG,
        "old": '        f"{window}，状态码 {status_label} 共有 {total} 次接口调用"',
        "new": '        f"{window}共有 {total} 次接口调用"',
        "test": T_STATUS_SCOPE,
    },
    {
        "id": "S7",
        "desc": "零结果不点名状态码",
        "file": DIAG,
        "old": '                f"{window}没有状态码 {status_label} 的接口调用记录。"',
        "new": '                f"{window}没有找到接口调用记录。"',
        "test": T_STATUS_SCOPE,
    },
    {
        "id": "S8",
        "desc": "中文提示词不写 scope.status_codes",
        "file": PROMPT,
        "old": "出现 scope.status_codes 时，total 与各排行已按这些状态码",
        "new": "出现状态码筛选时，total 与各排行已按这些状态码",
        "test": T_STATUS_PROMPT,
    },
    {
        "id": "S9",
        "desc": "英文提示词不写 scope.status_codes",
        "file": PROMPT,
        "old": '"scope.status_codes is present, total and all rankings are already "',
        "new": '"a status filter is present, total and all rankings are already "',
        "test": T_STATUS_PROMPT,
    },
    {
        "id": "S10",
        "desc": "状态码 + 报错不再进诊断",
        "file": DIAG,
        "old": """        if ((_STATUS_CODE_RE.search(clause) or _STATUS_CLASS_RE.search(clause))
                and _ISSUE_RE.search(clause)):
            return True""",
        "new": """        if False:
            return True""",
        "test": T_STATUS_WORD,
    },
    # ---------------- rate / latency / named scope ----------------
    {"id": "R1", "desc": "率/延迟问法不进诊断", "file": DIAG,
     "old": """        if _RATE_RE.search(clause) or _LATENCY_RE.search(clause):
            return True
""", "new": """        if False:
            return True
""", "test": T_RATE_WORD},
    {"id": "R2", "desc": "args.rate 不置位", "file": DIAG,
     "old": '        "rate": bool(_RATE_RE.search(text or "")),',
     "new": '        "rate": False,', "test": T_RATE_ANSWER},
    {"id": "R3", "desc": "错误率分母多加 1", "file": DIAG,
     "old": "        total_n = max(total, 1)", "new": "        total_n = max(total + 1, 1)",
     "test": T_RATE_ANSWER},
    {"id": "R4", "desc": "中文错误率不写 5xx 口径", "file": DIAG,
     "old": '            f"（{server}/{total}，按 5xx 计）；4xx 占比 "',
     "new": '            f"（{server}/{total}）；4xx 占比 "', "test": T_RATE_ANSWER},
    {"id": "L1", "desc": "args.latency 不置位", "file": DIAG,
     "old": '        "latency": bool(\n            _LATENCY_RE.search(text or "")',
     "new": '        "latency": bool(\n            False and _LATENCY_RE.search(text or "")',
     "test": T_RATE_ANSWER},
    {"id": "L2", "desc": "结论不写平均/最大延迟", "file": DIAG,
     "old": '                f"平均延迟 {avg} ms，最大延迟 {peak} ms。"',
     "new": '                f"延迟均值 {avg} ms，峰值 {peak} ms。"', "test": T_RATE_ANSWER},
    {"id": "L3", "desc": "分位值样本数不写进结论", "file": DIAG,
     "old": '                    f"({samples} samples, nearest-rank)."',
     "new": '                    f"({samples} samples)."', "test": T_PCT_ANSWER},
    {"id": "L4", "desc": "args.percentile 不置位", "file": DIAG,
     "old": '        "percentile": bool(_PERCENTILE_RE.search(text or "")),',
     "new": '        "percentile": False,', "test": T_PCT_ANSWER},
    {"id": "N1", "desc": "关闭命名范围解析", "file": DIAG,
     "old": """    if (project_filter is None and api_filter is None
            and not args.get("global_scope")):""",
     "new": """    if (project_filter is None and api_filter is None
            and not args.get("global_scope") and False):""",
     "test": T_NAMED_PROJECT},
    {"id": "N2", "desc": "通用词项目名参与匹配", "file": DIAG,
     "old": "        and name not in _NAMED_SCOPE_STOPWORDS\n", "new": "",
     "test": T_NAMED_AMBIG},
    {"id": "N3", "desc": "重名项目直接取第一个", "file": DIAG,
     "old": "    if len(project_rows) > 1:", "new": "    if False:",
     "test": T_NAMED_AMBIG},
    {"id": "N4", "desc": "项目匹配不限可见范围", "file": DIAG,
     "old": """    stmt = select(Project.id, Project.code, Project.name).where(project_cond)
    if visible is not None:
        stmt = stmt.where(Project.id.in_(visible))""",
     "new": """    stmt = select(Project.id, Project.code, Project.name).where(project_cond)""",
     "test": T_NAMED_AMBIG},
    {"id": "N5", "desc": "全局提示不阻止命名收窄", "file": DIAG,
     "old": '            and not args.get("global_scope")):',
     "new": '            and True):', "test": T_GLOBAL_HINT},
    {"id": "N6", "desc": "全局接口匹配不认", "file": DIAG,
     "old": """        return None, None, None, None, None, None, notes
    if api_rows:
        api = api_rows[0]""",
     "new": """        return None, None, None, None, None, None, notes
    if False:
        api = api_rows[0]""", "test": T_NAMED_API},

    # ---------------- 异常类型聚合（P0 通用分类，证据优先） ----------------
    {"id": "K1", "desc": "安全拦截规则不再归入 security_reject", "file": DIAG,
     "old": '"route_reject": "security_reject",\n',
     "new": '', "test": T_ANOMALY_CLASS},
    {"id": "K2", "desc": "上游兜底 4xx/5xx 不再算 upstream_failure", "file": DIAG,
     "old": '        return "upstream_failure" if status >= 400 else None\n',
     "new": '        return None\n', "test": T_ANOMALY_CLASS},
    {"id": "K3", "desc": "上游兜底成功（<400）也归入异常", "file": DIAG,
     "old": '        return "upstream_failure" if status >= 400 else None\n',
     "new": '        return "upstream_failure"\n', "test": T_ANOMALY_CLASS},
    {"id": "K4", "desc": "聚合忽略 api_id 归属（孤儿日志被当示例状态）", "file": DIAG,
     "old": '        kind = classify_anomaly(\n            rule=rule, status=status,\n            api_id=None if r.orphan else -1,',
     "new": '        kind = classify_anomaly(\n            rule=rule, status=status,\n            api_id=-1,', "test": T_ANOMALY_CLASS},
    {"id": "K5", "desc": "占比分母多加 1", "file": DIAG,
     "old": '            "share": (\n                min(1.0, round(entry["count"] / total, 4)) if total else 0.0\n            ),',
     "new": '            "share": (\n                round(entry["count"] / (total + 1), 4) if total else 0.0\n            ),', "test": T_ANOMALY_CLASS},
    {"id": "K6", "desc": "单个类型的状态码列表不截断", "file": DIAG,
     "old": '            "statuses": statuses[:MAX_KIND_STATUSES],',
     "new": '            "statuses": statuses,', "test": T_ANOMALY_CAP},
    {"id": "K7", "desc": "状态码截断标记永远为假", "file": DIAG,
     "old": '            "statuses_truncated": len(statuses) > MAX_KIND_STATUSES,',
     "new": '            "statuses_truncated": False,', "test": T_ANOMALY_CAP},
    {"id": "K8", "desc": "示例状态备注不再说明「可能是有意」", "file": DIAG,
     "old": '        "接口示例自己配置的状态码，可能是有意的（例如鉴权失败 401），"\n        "不代表平台故障。",',
     "new": '        "接口示例自己配置的状态码。",', "test": T_ANOMALY_EXPECTED},
    {"id": "K9", "desc": "最近异常记录不带异常类型", "file": DIAG,
     "old": '            "rule": rule,\n            "kind": kind,',
     "new": '            "rule": rule,\n            "kind": None,', "test": T_ANOMALY_EXPECTED},
    {"id": "K10", "desc": "无规则异常的原因退回空", "file": DIAG,
     "old": '            "reason": (\n                _reason(rule, english) if rule in FAILURE_RULES\n                else _anomaly_kind_label(kind, english)\n            ),',
     "new": '            "reason": (\n                _reason(rule, english) if rule in FAILURE_RULES\n                else None\n            ),', "test": T_ANOMALY_EXPECTED},
    {"id": "K11", "desc": "结论不写异常类型摘要", "file": DIAG,
     "old": '    if not rows or total <= 0:\n        return ""',
     "new": '    if True:\n        return ""', "test": T_ANOMALY_CLASS},
    {"id": "K12", "desc": "事实回答不渲染异常类型标题", "file": DIAG,
     "old": '        lines.append("### Anomaly kinds" if english else "### 异常类型")',
     "new": '        lines.append("### Anomalies")', "test": T_ANOMALY_EXPECTED},
    {"id": "K13", "desc": "中文提示词不写 anomaly_kinds 口径", "file": PROMPT,
     "old": '    "出现 anomaly_kinds 时，按「异常类型」归类回答；anomaly_total 是各类型"\n    "计数之和（每条记录只归一类），不是全窗口调用数。expected_example_status "\n    "是有示例证据、可能有意配置的状态码（如 401/402），不得说成平台故障；"\n    "unexplained_status 是有状态码但没有失败规则或示例证据，按待排查处理，"\n    "不要断言有意或平台故障。source 为 platform / upstream 的类型按平台问题"\n    "排查，log 类型是日志质量问题，performance 是性能问题。"\n',
     "new": '    ""\n', "test": T_ANOMALY_PROMPT},
    {"id": "K14", "desc": "英文提示词不写 anomaly_kinds 口径", "file": PROMPT,
     "old": '    "When anomaly_kinds is present, answer by anomaly kind; anomaly_total is the "\n    "sum of the kind counts (each record is classified once), not the whole-window "\n    "call count. expected_example_status means a status with example evidence that "\n    "may be intentional (for example 401/402) — never report it as a platform "\n    "failure. unexplained_status means a status with no failure rule or example "\n    "evidence; treat it as needing investigation and do not assert it is "\n    "intentional or a platform failure. Kinds whose source is platform / upstream "\n    "are platform issues to troubleshoot; source log is a log quality issue and "\n    "performance is a performance issue. When statuses_truncated / "\n',
     "new": '    "When statuses_truncated / "\n', "test": T_ANOMALY_PROMPT},
    {"id": "K15", "desc": "finalize 不裁剪 anomaly_kinds", "file": DIAG,
     "old": '        "top_ips", "anomaly_kinds",',
     "new": '        "top_ips",', "test": T_ANOMALY_FINALIZE},
    {"id": "K16", "desc": "裁剪 anomaly_kinds 后留下悬空 anomaly_total", "file": DIAG,
     "old": '                payload.pop("anomaly_total", None)',
     "new": '                pass', "test": T_ANOMALY_FINALIZE},
    {"id": "K17", "desc": "异常类型按计数升序（主类型沉底）", "file": DIAG,
     "old": '    ordered = sorted(merged.items(), key=lambda item: (-item[1]["count"], item[0]))',
     "new": '    ordered = sorted(merged.items(), key=lambda item: (item[1]["count"], item[0]))', "test": T_ANOMALY_CLASS},
    {"id": "K18", "desc": "有示例的 4xx/5xx 不再归入示例状态", "file": DIAG,
     "old": '        return (\n            "expected_example_status" if has_example else "unexplained_status"\n        )',
     "new": '        return "unexplained_status"', "test": T_ANOMALY_CLASS},
    {"id": "K19", "desc": "孤儿日志的归类被替换成示例状态", "file": DIAG,
     "old": '        return "log_integrity" if status is None else "unmatched_or_orphan"',
     "new": '        return "expected_example_status"', "test": T_ANOMALY_CLASS},
    {"id": "K20", "desc": "慢请求不再归入 latency_anomaly", "file": DIAG,
     "old": '    if latency_ms is not None and latency_ms >= SLOW_MS:',
     "new": '    if False:', "test": T_ANOMALY_CLASS},
    {"id": "K21", "desc": "归属接口但缺状态码不再归入 log_integrity", "file": DIAG,
     "old": '    if status is None:\n        return "log_integrity"',
     "new": '    if status is None:\n        return "expected_example_status"', "test": T_ANOMALY_CLASS},
    {"id": "K22", "desc": "异常聚合预过滤只看 4xx/5xx（漏规则/孤儿/慢请求）", "file": DIAG,
     "old": '    anomaly = or_(\n        RequestLog.matched_rule.in_(\n            tuple(RULE_ANOMALY_KIND) + ("fallback_upstream",),\n        ),\n        RequestLog.response_status >= 400,\n        RequestLog.response_status.is_(None),\n        RequestLog.api_id.is_(None),\n        RequestLog.latency_ms >= SLOW_MS,\n    )',
     "new": '    anomaly = RequestLog.response_status >= 400', "test": T_ANOMALY_CLASS},
    {"id": "K23", "desc": "没有示例证据也归入示例配置状态", "file": DIAG,
     "old": '        return (\n            "expected_example_status" if has_example else "unexplained_status"\n        )',
     "new": '        return "expected_example_status"', "test": T_UNEXPLAINED},
    {"id": "K24", "desc": "兜底缺状态不再归入日志字段缺失", "file": DIAG,
     "old": '        if status is None:\n            # 兜底成功的判据依赖 status；缺状态时是日志完整性问题，\n            # 不能返回 None 让「最近异常」出现无 kind 的行（审计 P1-2）。\n            return "log_integrity"',
     "new": '        if status is None:\n            return "unexplained_status"', "test": T_FALLBACK_NULL},
    {"id": "K25", "desc": "规则名集合不做上界", "file": DIAG,
     "old": '            if len(entry["rules"]) < MAX_KIND_RULES:',
     "new": '            if True:', "test": T_RULES_CAP},
    {"id": "K26", "desc": "规则截断标记永远为假", "file": DIAG,
     "old": '            "rules_truncated": bool(entry["rules_overflow"]),',
     "new": '            "rules_truncated": False,', "test": T_RULES_CAP},
    {"id": "K27", "desc": "最近异常不覆盖慢请求与缺状态码", "file": DIAG,
     "old": '        RequestLog.api_id.is_(None),\n        # 与 anomaly_kinds 的覆盖面保持一致：缺状态码与慢请求也是异常类型，\n        # 明细里必须能找到，否则「总览有、明细永远没有」。\n        RequestLog.response_status.is_(None),\n        RequestLog.latency_ms >= SLOW_MS,\n    )',
     "new": '        RequestLog.api_id.is_(None),\n    )', "test": T_RECENT_COVER},
    {"id": "K28", "desc": "最近异常截断标记永远为假", "file": DIAG,
     "old": '    truncated = len(rows_all) > 10',
     "new": '    truncated = False', "test": T_RECENT_COVER},
    {"id": "K29", "desc": "事实回答不提示状态码截断", "file": DIAG,
     "old": '                    if row.get("statuses_truncated"):\n                        status_bit += f"（仅列前 {MAX_KIND_STATUSES} 个）"',
     "new": '                    if False:\n                        status_bit += f"（仅列前 {MAX_KIND_STATUSES} 个）"', "test": T_ANOMALY_CAP},
    {"id": "K30", "desc": "事实回答不提示最近异常截断", "file": DIAG,
     "old": '        if payload.get("anomalies_truncated"):',
     "new": '        if False:', "test": T_RECENT_COVER},
    {"id": "K31", "desc": "诊断载荷上界不留 prompt 块头余量", "file": DIAG,
     "old": 'PAYLOAD_LIMIT = 6800',
     "new": 'PAYLOAD_LIMIT = 7000', "test": T_PAYLOAD_HEADER},

    # ---------------- 趋势对比（上一等长窗口） ----------------
    {"id": "T1", "desc": "上一窗口起点退化成当前窗口起点", "file": DIAG,
     "old": '    prev_start = start - (end - start)',
     "new": '    prev_start = start', "test": T_TREND_COMPARE},
    {"id": "T2", "desc": "上一窗口为 0 时用 1 做分母冒充倍数", "file": DIAG,
     "old": '        "total_ratio": (\n            round(total / prev_total, 4) if prev_total > 0 else None\n        ),',
     "new": '        "total_ratio": (\n            round(total / max(prev_total, 1), 4)\n        ),', "test": T_TREND_BASELINE},
    {"id": "T3", "desc": "新增状态码不减去上一窗口", "file": DIAG,
     "old": '    new_statuses = sorted(current_statuses - prev_statuses)',
     "new": '    new_statuses = sorted(current_statuses)', "test": T_TREND_COMPARE},
    {"id": "T4", "desc": "新增规则不减去上一窗口", "file": DIAG,
     "old": '    new_rules = sorted(\n        (rule for rule in current_rule_counts if rule not in prev_rules),',
     "new": '    new_rules = sorted(\n        current_rule_counts,', "test": T_TREND_COMPARE},
    {"id": "T5", "desc": "新增异常类型不减去上一窗口", "file": DIAG,
     "old": '        if row.get("kind") not in prev_kind_counts',
     "new": '        if True', "test": T_TREND_COMPARE},
    {"id": "T6", "desc": "新增状态码列表不截断", "file": DIAG,
     "old": '        "new_statuses": new_statuses[:MAX_KIND_STATUSES],',
     "new": '        "new_statuses": new_statuses,', "test": T_TREND_CAP},
    {"id": "T7", "desc": "新增状态码截断标记永远为假", "file": DIAG,
     "old": '        "new_statuses_truncated": len(new_statuses) > MAX_KIND_STATUSES,',
     "new": '        "new_statuses_truncated": False,', "test": T_TREND_CAP},
    {"id": "T8", "desc": "新增规则列表不截断", "file": DIAG,
     "old": '        "new_rules": new_rules[:MAX_KIND_RULES],',
     "new": '        "new_rules": new_rules,', "test": T_TREND_CAP},
    {"id": "T9", "desc": "新增规则截断标记永远为假", "file": DIAG,
     "old": '        "new_rules_truncated": len(new_rules) > MAX_KIND_RULES,',
     "new": '        "new_rules_truncated": False,', "test": T_TREND_CAP},
    {"id": "T10", "desc": "诊断载荷不携带趋势", "file": DIAG,
     "old": '        "trend": trend,',
     "new": '        "trend": None,', "test": T_TREND_COMPARE},
    {"id": "T11", "desc": "趋势查询丢掉可见性/状态码过滤", "file": DIAG,
     "old": '                RequestLog.created_at <= _naive_utc(end),\n                *scope_conds,\n',
     "new": '                RequestLog.created_at <= _naive_utc(end),\n', "test": T_TREND_SCOPE},
    {"id": "T12", "desc": "上一窗口判据方向写反", "file": DIAG,
     "old": '    is_prev = case((RequestLog.created_at < _naive_utc(start), 1), else_=0)',
     "new": '    is_prev = case((RequestLog.created_at > _naive_utc(start), 1), else_=0)', "test": T_TREND_COMPARE},
    {"id": "T13", "desc": "结论不写趋势句", "file": DIAG,
     "old": '    if not isinstance(trend, dict):',
     "new": '    if True:', "test": T_TREND_COMPARE},
    {"id": "T14", "desc": "事实回答不渲染趋势段", "file": DIAG,
     "old": '    if (\n        isinstance(trend, dict)\n        and "trend" not in (payload.get("omitted") or [])\n        and (total_n > 0 or prev_total > 0)\n    ):',
     "new": '    if False:', "test": T_TREND_COMPARE},
    {"id": "T15", "desc": "无基线也走倍数分支", "file": DIAG,
     "old": '        if prev_total > 0:\n            ratio = trend.get("total_ratio")',
     "new": '        if True:\n            ratio = trend.get("total_ratio")', "test": T_TREND_BASELINE},
    {"id": "T16", "desc": "事实回答不提示新增状态码截断", "file": DIAG,
     "old": '            if trend.get("new_statuses_truncated"):',
     "new": '            if False:', "test": T_TREND_CAP},
    {"id": "T17", "desc": "事实回答不提示新增规则截断", "file": DIAG,
     "old": '            if trend.get("new_rules_truncated"):',
     "new": '            if False:', "test": T_TREND_CAP},
    {"id": "T18", "desc": "裁剪顺序不包含趋势", "file": DIAG,
     "old": '        "trend", "daily_by_project", "daily_by_api", "daily", "hourly",',
     "new": '        "daily_by_project", "daily_by_api", "daily", "hourly",', "test": T_TREND_FINALIZE},
    {"id": "T19", "desc": "裁掉趋势后留下空对象", "file": DIAG,
     "old": '                payload["trend"] = None',
     "new": '                pass', "test": T_TREND_FINALIZE},
    {"id": "T20", "desc": "中文提示词不写 trend 口径", "file": PROMPT,
     "old": '    "出现 trend 时，它是紧邻的上一等长窗口（不是昨天同一时段）：total_delta / "\n    "total_ratio 是调用量变化，prev_total=0 时不计算倍数，必须说明无基线；"\n    "new_statuses / new_rules / new_kinds 是两窗口的集合差，只表示本次新出现，"\n    "不代表增长倍数；anomaly_delta 是各异常类型计数之和的变化，不是调用量差。"\n',
     "new": '    ""\n', "test": T_TREND_PROMPT},
    {"id": "T21", "desc": "英文提示词不写 trend 口径", "file": PROMPT,
     "old": '    "When trend is present, it compares the adjacent equal-length previous "\n    "window (not the same time yesterday): total_delta / total_ratio describe "\n    "the call-volume change; when prev_total=0 there is no ratio and you must "\n    "say there is no baseline. new_statuses / new_rules / new_kinds are set "\n    "differences between the two windows, meaning newly seen this window — not "\n    "growth multiples. anomaly_delta is the change in the summed anomaly-kind "\n    "counts, not the call-volume delta. "\n',
     "new": '    ""\n', "test": T_TREND_PROMPT},
    {"id": "T22", "desc": "异常类型增量方向写反", "file": DIAG,
     "old": '        "anomaly_delta": anomaly_total - prev_anomaly_total,',
     "new": '        "anomaly_delta": prev_anomaly_total - anomaly_total,', "test": T_TREND_COMPARE},
    {"id": "T23", "desc": "上一窗口分桶吞掉两个窗口", "file": DIAG,
     "old": '        if r.is_prev:',
     "new": '        if True:', "test": T_TREND_COMPARE},
    {"id": "T24", "desc": "上一窗口总数只保留最后一组", "file": DIAG,
     "old": '            prev_total += count',
     "new": '            prev_total = count', "test": T_TREND_COMPARE},
    {"id": "T25", "desc": "两窗口都为空也渲染趋势段", "file": DIAG,
     "old": '        and (total_n > 0 or prev_total > 0)',
     "new": '        and True', "test": T_TREND_EMPTY},
    # ---------------- 类型内 Top 接口 ----------------
    {"id": "U1", "desc": "类型 Top 接口查询丢掉可见性/时间/状态码过滤", "file": DIAG,
     "old": '            .where(\n                *conds,\n                RequestLog.matched_rule.in_(rules),',
     "new": '            .where(\n                RequestLog.matched_rule.in_(rules),', "test": T_KIND_TOP_SCOPE},
    {"id": "U2", "desc": "兜底成功也算进上游失败 Top 接口", "file": DIAG,
     "old": '                or_(\n                    RequestLog.matched_rule != "fallback_upstream",\n                    RequestLog.response_status >= 400,\n                ),',
     "new": '                or_(\n                    RequestLog.matched_rule != "fallback_upstream",\n                    RequestLog.response_status >= 0,\n                ),', "test": T_KIND_TOP_FALLBACK},
    {"id": "U3", "desc": "类型 Top 接口不截断", "file": DIAG,
     "old": '            item["top_apis"] = kind_apis[:MAX_KIND_APIS]',
     "new": '            item["top_apis"] = kind_apis', "test": T_KIND_TOP_CAP},
    {"id": "U4", "desc": "类型 Top 接口截断标记永远为假", "file": DIAG,
     "old": '            item["top_apis_truncated"] = len(kind_apis) > MAX_KIND_APIS',
     "new": '            item["top_apis_truncated"] = False', "test": T_KIND_TOP_CAP},
    {"id": "U5", "desc": "事实回答不渲染类型 Top 接口", "file": DIAG,
     "old": '                if apis:',
     "new": '                if False:', "test": T_KIND_TOP, "count": 2},
    {"id": "U6", "desc": "类型 Top 接口按次数升序（主接口沉底）", "file": DIAG,
     "old": '        items.sort(key=lambda item: (-item["count"], item["api"]))',
     "new": '        items.sort(key=lambda item: (item["count"], item["api"]))', "test": T_KIND_TOP},
    {"id": "U7", "desc": "兜底规则不再映射到上游失败类型", "file": DIAG,
     "old": '            kind = "upstream_failure"',
     "new": '            continue', "test": T_KIND_TOP_FALLBACK},
    {"id": "U8", "desc": "类型行不附带 Top 接口", "file": DIAG,
     "old": '        kind_apis = top_apis.get(kind) or []',
     "new": '        kind_apis = []', "test": T_KIND_TOP},
    {"id": "U9", "desc": "裁剪时不清理类型 Top 接口", "file": DIAG,
     "old": '                if row.get("top_apis"):',
     "new": '                if False:', "test": T_FINALIZE_TOP_APIS},
    {"id": "U10", "desc": "中文提示词不写 top_apis 口径", "file": PROMPT,
     "old": '    "列表只列了前几个；anomaly_kinds 的 top_apis 是该类型内按次数排序的"\n    "接口（最多 3 个），用于回答「集中在哪个接口」；"',
     "new": '    "列表只列了前几个；"', "test": T_ANOMALY_PROMPT},
    {"id": "U11", "desc": "英文提示词不写 top_apis 口径", "file": PROMPT,
     "old": '    "listed; top_apis inside anomaly_kinds ranks the APIs of that kind (at "\n    "most 3) and answers which API concentrates the failures; when "',
     "new": '    "listed; when "', "test": T_ANOMALY_PROMPT},
    # ---------------- P95/P99 分位值 ----------------
    {"id": "L5", "desc": "分位值按平均值冒充（取 avg）", "file": DIAG,
     "old": '        p95_ms, p99_ms, latency_samples = await _latency_percentiles(\n            session, conds,\n        )',
     "new": '        avg = summary.get("avg_latency_ms")\n        p95_ms = p99_ms = int(avg) if avg is not None else None\n        latency_samples = 0', "test": T_PCT_ANSWER},
    {"id": "L6", "desc": "最近秩取整错误（floor）", "file": DIAG,
     "old": '    rank = max(1, math.ceil(percentile / 100 * len(values)))',
     "new": '    rank = max(1, int(percentile / 100 * len(values)))', "test": T_PCT_RANK},
    {"id": "L7", "desc": "缺延迟的日志也参与分母", "file": DIAG,
     "old": '                *conds,\n                RequestLog.latency_ms.isnot(None),',
     "new": '                *conds,', "test": T_PCT_RANK},
    {"id": "L8", "desc": "p95/p99 从 summary 消失", "file": DIAG,
     "old": '        summary["p95_latency_ms"] = p95_ms\n        summary["p99_latency_ms"] = p99_ms\n        summary["latency_samples"] = latency_samples',
     "new": '        pass', "test": T_PCT_ANSWER},
    {"id": "L9", "desc": "无样本时编造 0 ms", "file": DIAG,
     "old": '            if p95 is None:\n                extras.append(\n                    "No latency samples in this window; P95/P99 cannot be "\n                    "computed."\n                    if english else\n                    "该时间范围内没有可用的延迟样本，无法计算 P95/P99。"\n                )',
     "new": '            if p95 is None:\n                p95 = p99 = 0\n                samples = 0', "test": T_PCT_EMPTY},
    {"id": "L10", "desc": "中文提示词不写分位值口径", "file": PROMPT,
     "old": '    "出现 summary.p95_latency_ms / p99_latency_ms 时，按最近秩法给出的 "\n    "P95/P99 延迟回答，并带上样本数（latency_samples）；没有延迟样本时"\n    "如实说无法计算，不得拿平均值或 0 冒充分位值。"',
     "new": '    ""\n', "test": T_PCT_PROMPT},
    {"id": "L11", "desc": "英文提示词不写分位值口径", "file": PROMPT,
     "old": '    "When summary.p95_latency_ms / p99_latency_ms are present, answer with "\n    "the nearest-rank P95/P99 latency and the sample count (latency_samples); "\n    "with no latency samples, say so honestly — never fake a percentile from "\n    "the average or zero. "',
     "new": '    ""\n', "test": T_PCT_PROMPT},
    # ---------------- 上游超时独立类型 ----------------
    {"id": "W1", "desc": "fallback_timeout 不再映射 upstream_timeout", "file": DIAG,
     "old": '    "fallback_timeout": "upstream_timeout",',
     "new": '', "test": T_TIMEOUT_RULE},
    {"id": "W2", "desc": "超时规则被 FAILURE_RULES 吸收（错归失败规则族）", "file": DIAG,
     "old": '# fallback_timeout 是超时专用规则，不属于通用失败规则表（它会进\n# RULE_ANOMALY_KIND 单独归 upstream_timeout）；这里刻意不收录。\nFAILURE_RULES: dict[str, tuple[str, str]] = {',
     "new": 'FAILURE_RULES: dict[str, tuple[str, str]] = {\n    "fallback_timeout": ("上游请求超时", "upstream request timeout"),', "test": T_TIMEOUT_FAILURE_RULES},
    {"id": "W3", "desc": "超时原因退回原文", "file": DIAG,
     "old": '    if rule == "fallback_timeout":\n        # 超时不进 FAILURE_RULES（它是独立类型，不是通用失败），但\n        # 原因文案与其它规则同一条出口，避免「原因」字段各处漂移。\n        return "upstream request timeout" if english else "上游请求超时"',
     "new": '    if rule == "fallback_timeout":\n        pass', "test": T_TIMEOUT_EN},
    {"id": "W4", "desc": "类型原因不再拼 timeout 规则", "file": DIAG,
     "old": '            if rule in FAILURE_RULES or rule == "fallback_timeout"',
     "new": '            if rule in FAILURE_RULES', "test": T_TIMEOUT_EN},
    {"id": "W5", "desc": "超时类型来源/可操作性错标", "file": DIAG,
     "old": '    "upstream_timeout": ("上游请求超时", "upstream timeout", "upstream", True),',
     "new": '    "upstream_timeout": ("上游请求超时", "upstream timeout", "platform", False),', "test": T_TIMEOUT_META},
    {"id": "W6", "desc": "mock 路由不再区分超时（吞成普通 ProxyError）", "file": MOCK,
     "old": '        except ProxyTimeoutError:',
     "new": '        except ProxyTimeoutError as exc:\n            raise ProxyError(str(exc))', "test": T_TIMEOUT_E2E},
    {"id": "W7", "desc": "fallback_proxy 不再抛 ProxyTimeoutError", "file": PROXY,
     "old": '    except httpx.TimeoutException as e:\n        # 超时必须单独归类：调用日志诊断要能回答「有多少次是上游超时」，\n        # 不能混进 fallback_error 的连接失败里。\n        raise ProxyTimeoutError(\n            f"上游请求超时：{type(e).__name__}",\n        ) from e',
     "new": '    except httpx.TimeoutException as e:\n        raise ProxyError(f"上游请求失败：{type(e).__name__}") from e',
     "test": T_TIMEOUT_PROXY, "test_file": "tests/test_fallback_proxy.py"},
    {"id": "W8", "desc": "超时状态码 504 退回 502", "file": MOCK,
     "old": '                response_status=504,',
     "new": '                response_status=502,', "test": T_TIMEOUT_E2E},
    {"id": "W9", "desc": "超时响应头不再标 X-Mock-Fallback: timeout", "file": MOCK,
     "old": '                "X-Mock-Fallback": "timeout",',
     "new": '                "X-Mock-Fallback": "error",', "test": T_TIMEOUT_E2E},
    {"id": "W10", "desc": "mock 路由超时日志规则改成 fallback_error", "file": MOCK,
     "old": '                matched_rule="fallback_timeout",',
     "new": '                matched_rule="fallback_error",', "test": T_TIMEOUT_E2E},
]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    originals = {p: p.read_text(encoding="utf-8") for p in {m["file"] for m in MUTATIONS}}
    shas = {p: sha(p) for p in originals}
    failures: list[str] = []
    for m in MUTATIONS:
        text = originals[m["file"]]
        expected = m.get("count", 1)
        actual = text.count(m["old"])
        if actual != expected:
            print(f"✗ {m['id']} 锚点出现 {actual} 次（期望 {expected}）：{m['desc']}")
            failures.append(m["id"])
            continue
        try:
            mutated = text.replace(m["old"], m["new"])
            m["file"].write_text(mutated, encoding="utf-8")
            if m["file"].read_text(encoding="utf-8") == text:
                print(f"✗ {m['id']} 变异未落盘：{m['desc']}")
                failures.append(m["id"])
                continue
            test_file = m.get("test_file", TESTFILE)
            node = f"{test_file}::{m['test']}"
            def run_node():
                return subprocess.run(
                    [str(ROOT / ".venv/bin/pytest"), node, "-q"],
                    cwd=ROOT, capture_output=True, text=True, timeout=180,
                )

            proc = run_node()
            out = proc.stdout + proc.stderr
            # 夹具 / 连接偶发 ERROR 不是断言结果；重跑一次再判定，避免把
            # 基础设施抖动当成「变异没变红」。
            if proc.returncode == 1 and "ERROR " in out and "FAILED " not in out:
                print(f"… {m['id']} 夹具 ERROR，重跑一次")
                proc = run_node()
                out = proc.stdout + proc.stderr
            red = proc.returncode == 1 and f"FAILED {node}" in out
            print(f"{'✓' if red else '✗'} {m['id']} {m['desc']}: "
                  f"{'RED-OK' if red else f'NOT-RED(rc={proc.returncode})'}")
            if not red:
                print("\n".join(out.strip().splitlines()[-6:]))
                failures.append(m["id"])
        finally:
            m["file"].write_text(originals[m["file"]], encoding="utf-8")
            if sha(m["file"]) != shas[m["file"]]:
                print(f"✗ {m['id']} 还原校验失败：{m['file']}")
                print("需要人工恢复！")
                sys.exit(2)
    print(f"\n{len(MUTATIONS) - len(failures)}/{len(MUTATIONS)} 变红")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
