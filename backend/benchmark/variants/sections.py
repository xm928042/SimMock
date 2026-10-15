"""把 build_system_prompt 拆成命名有序段落（提示词即数据）。

段落是变异的单位：开关一段、压缩一段、尾部增删，都不需要 LLM。
`DEFAULT_ORDER` 拼接必须与段落化重构前的 build_system_prompt 逐字节一致
（由 `benchmark/tests/golden_prompts.json` 守卫）。

⚠️ **禁止对稳定前缀重排**：前缀缓存按前缀匹配，重排会击穿缓存，
原始 token 变短但实际账单更高（spec §8.4）。变异算子只在**尾部**增删。
"""

from __future__ import annotations

import re
from typing import Any

# 默认顺序（= 段落化重构前的拼接顺序）
# few_shot 默认返回空串（= 基线不变）；变体通过 spec["few_shot"] 注入示例
DEFAULT_ORDER = ["protocol", "fn_details", "knowledge", "few_shot", "tail", "mode_note"]

# 不可关闭的段落：protocol 是主体；mode_note 决定输出形态
NEVER_DISABLE = ("protocol", "mode_note")

# 函数目录在 protocol 段内的定位锚点
_CATALOG_START = "6. 可用函数（签名一览，用法见下方命中的函数详情）：\n"
_CATALOG_END = "\n\n## 可运行示例"

# 「仅函数名」档至少保留这些常用函数，避免目录被裁空
_CATALOG_KEEP = ("default", "repeat", "len", "random_int", "uuid_short", "now_iso", "faker.name")


def render_sections(intent: str = "", knowledge_text: str = "",
                    ui_lang: str = "zh", mode: str = "json") -> dict[str, str]:
    """渲染各命名段落。键与 DEFAULT_ORDER 对应；空段落返回空串。

    额外返回 `__scan__`（检索用的意图文本），供 `apply_variant` 的
    `compact_fn_catalog="hits"` 档做命中裁剪；它不在 DEFAULT_ORDER 里，
    拼接时会被忽略。
    """
    from app.services.ai_assist import (
        _fn_details_section,
        _knowledge_section,
        _mode_note_section,
        _protocol_section,
        _tail_section,
    )

    scan = intent + " " + knowledge_text
    mode = (mode or "json").strip().lower()
    if mode not in ("json", "text"):
        mode = "json"
    return {
        "protocol": _protocol_section(scan, ui_lang),
        "fn_details": _fn_details_section(scan),
        "knowledge": _knowledge_section(scan),
        "few_shot": _few_shot_section(spec=None),
        "tail": _tail_section(),
        "mode_note": _mode_note_section(mode),
        "__scan__": scan,
    }



# few-shot 示例池：从基线通过的用例里选（策略 v2 杠杆 G）。
# 关键：示例必须是**可运行的正确模板**，且覆盖模型最常犯的错（条件分支）。
_FEW_SHOT_POOL: dict[str, str] = {
    "conditional_header": (
        "需求：请求头 X-Vip 为 true 时返回 tier=vip，否则 tier=normal\n"
        '输出：{"$if": "request.headers[\'X-Vip\'] == \'true\'", '
        '"$then": {"tier": "vip"}, "$else": {"tier": "normal"}}'
    ),
    "conditional_field_removed": (
        "需求：query 的 channel 是 app 时每条多给 push_id，否则不给这个字段\n"
        "输出（注意：要保留的字段分别写进两个分支，$if 不能与普通键并列）：\n"
        '{"items": ["${repeat(default(request.query.count, 3))}", '
        '{"$if": "request.query.channel == \'app\'", '
        '"$then": {"seq": "${index1}", "push_id": "${uuid_short()}"}, '
        '"$else": {"seq": "${index1}"}}]}'
    ),
    "vars_conditional": (
        "需求：全局变量 service_mode 是 maintenance 时返回 status=down 与 message；\n"
        "否则 status=up，且当接口变量 feature_flag 是 on 时多给 new_feature\n"
        "输出（注意：vars.global 与 vars.interface 是**两个层级**，不要互相改写；\n"
        "每个分支都要写完整字段，$if 不能与普通键并列）：\n"
        '{"$if": "vars.global.service_mode == \'maintenance\'", '
        '"$then": {"status": "down", "message": "${vars.global.maintenance_msg}"}, '
        '"$else": {"$if": "vars.interface.feature_flag == \'on\'", '
        '"$then": {"status": "up", "new_feature": true}, "$else": {"status": "up"}}}'
    ),
    "missing_field_default": (
        "需求：query 的 keyword 缺失时用 all，sort 等于 price 时多给 sorted_by\n"
        "输出（可能缺失的字段一律 default() 兜底）：\n"
        '{"keyword": "${default(request.query.keyword, \'all\')}", '
        '"sorted_by": "${default(request.query.sort, \'\') == \'price\' and \'price\' or \'\'}"}'
    ),
}


def _few_shot_section(spec: dict | None = None) -> str:
    """few-shot 示例段。spec 未指定时返回空串（基线不变）。"""
    if not spec:
        return ""
    keys = spec if isinstance(spec, list) else spec.get("few_shot") or []
    if not keys:
        return ""
    picked = [_FEW_SHOT_POOL[k] for k in keys if k in _FEW_SHOT_POOL]
    if not picked:
        return ""
    return "## 参考示例（同类需求的标准写法）\n" + "\n\n".join(picked) + "\n\n"

def apply_variant(sections: dict[str, str], spec: dict[str, Any]) -> str:
    """按变体 spec 组装提示词。

    spec = {"order": [...], "disable": [...], "compact_fn_catalog": "names"|"hits"}
    - order：段落顺序（缺省 DEFAULT_ORDER）。**只允许尾部增删**——
      重排稳定前缀会击穿前缀缓存（spec §8.4）。
    - disable：要关掉的段落名（protocol / mode_note 关不掉）
    - compact_fn_catalog：函数目录降级（全量签名 → 仅命中 → 仅函数名）
    """
    parts = dict(sections)
    disable = set(spec.get("disable") or []) - set(NEVER_DISABLE)
    if spec.get("few_shot"):
        parts["few_shot"] = _few_shot_section(spec)
    if spec.get("compact_fn_catalog"):
        parts["protocol"] = _compact_catalog(
            parts.get("protocol", ""), spec["compact_fn_catalog"], parts.get("__scan__", ""))
    order = spec.get("order") or DEFAULT_ORDER
    return "".join(parts.get(k, "") for k in order if k not in disable)


def _catalog_names(signature: str) -> str:
    """从签名取函数名：`random_int(min, max)` → `random_int`。"""
    return signature.split("(", 1)[0].strip()


def _compact_catalog(protocol: str, level: str, scan: str = "") -> str:
    """函数目录三档降级。

    level="names"：全量签名 → 仅函数名（函数目录占提示词 86%，这是最大的降 token 单点）
    level="hits" ：再按 intent 命中裁剪，未命中但属常用集的保留
    """
    i = protocol.find(_CATALOG_START)
    if i < 0:
        return protocol
    j = protocol.find(_CATALOG_END, i)
    if j < 0:
        return protocol
    body_start = i + len(_CATALOG_START)
    signatures = [s.strip() for s in protocol[body_start:j].split("|") if s.strip()]
    if level == "hits" and scan:
        # 用与「函数用法详情」同一套检索选出命中函数——直接拿意图文本匹配
        # 英文函数名对中文意图几乎不命中，必须复用检索器（2026-10-15 实跑发现）
        from app.services.ai_knowledge import select_functions

        detail = select_functions(scan)
        hit_names = set(re.findall(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(", detail))
        hit_names |= set(_CATALOG_KEEP)
        hit = [s for s in signatures if _catalog_names(s) in hit_names]
        signatures = hit or signatures
    compact = " | ".join(_catalog_names(s) for s in signatures)
    return protocol[:body_start] + compact + protocol[j:]


def is_stable_prefix_ordered(base_order: list[str], order: list[str]) -> bool:
    """order 是否是 base_order 的子序列（即只删减、未换序）。

    变异算子必须满足这个约束——换序会击穿前缀缓存（spec §8.4）。
    """
    it = iter(base_order)
    return all(k in it for k in order)
