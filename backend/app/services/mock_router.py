"""Mock 路由匹配引擎。

职责：给定 (project_code, method, sub_path, headers, query)，返回最佳匹配的
(Api, ApiExample, path_params)，或 None 表示未命中。

设计与 V1 文档 §3 对齐：

API 匹配：
  - exact：sub_path 严格等于 api.path
  - template：api.path 形如 /orders/{id}，匹配并提取命名参数
  - contains：api.path 作为子串出现在 sub_path 中即命中，不抽取参数
  - regex：用 re.fullmatch 测试，提取命名组

候选排序（决出唯一胜者）：
  1. match_type 优先级：exact > template > contains > regex
  2. priority 大的优先
  3. 同 priority：template 取参数多的；regex 取正则长的（粗略反映"更专一"）
  4. 仍并列：created_at 早的优先

Example 选择：
  1. 遍历 api 下非默认 example，逐个比对 match_headers / match_query /
     match_body / match_path_params
     - headers 比较按 key 大小写不敏感；query / path_params 的 key 敏感
     - 仅判断 example 声明的字段，未声明字段不参与
     - 路由模式 all（默认）：全部条件满足；any：任一条件满足（精确度只计命中项）
  2. 多个命中时按"条件精确度"排序取最优（不再取首个命中）：
     - 精确度 = (条件总数, equalTo/matches 强约束数, 命中值总长度)
     - 值越长越专一：contains "ZX" 优于 contains "X"（后者仅因 "X" 是子串而命中）
     - 精确度相同时回退 sort_order（拖拽顺序），再 created_at
  3. 无命中则按序考察 default：声明了条件的 default 必须全部满足才选中；
     条件全空的 default 才是纯兜底（直接选中）
  4. 无可用 default -> 返回 None（外层路由器将 404）

本模块为纯 async 函数，方便单元测试用内存 SQLite。
"""

from __future__ import annotations

import functools
import json
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import parse_qsl

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.errors import I18nValueError
from app.services import mock_cache, off_loop
from app.services.bank_vars import load_bank_vars
from app.services.match_conditions import (
    RenderedCond,
    cond_disabled,
    condition_key,
    example_needs_vars,
    headers_lower,
    parse_cond,
    render_conditions,
)
from app.services.match_diagnostics import (
    MATCH_DIAG_MAX_CONDITIONS,
    MAX_ALLOWED_METHODS as MATCH_DIAG_ALLOWED_METHODS,
    build_api_lookup_diagnostics,
    build_match_diagnostics,
)
from app.utils.datetimes import utc_epoch

_ORIG_LOAD_BANK_VARS = load_bank_vars

# 条件助手已搬到 match_conditions.py（单一真源）。这里保留私有名，既有调用点
# 与测试的模块级引用零改动；不在此处再写第二份实现。
_cond_disabled = cond_disabled
_parse_cond = parse_cond
_headers_lower = headers_lower

logger = logging.getLogger(__name__)

# {param} 占位识别正则
_TEMPLATE_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


@dataclass
class MatchResult:
    """匹配结果。

    example 可为 None：表示已命中接口（API）但该接口下没有可用的响应模板
    （example），外层路由器据此返回与「未命中接口」不同的响应。
    """

    project: Project
    api: Api
    example: ApiExample | None
    path_params: dict[str, str]
    matched_rule: str  # exact / template / regex / contains
    #: 匹配阶段已加载的变量桶（`{"global": {...}, "interface": {...}}`）。
    #: 仅当参与匹配的条件含 `${...}` 时加载；未加载为 None，由路由器按原逻辑补读。
    vars_ctx: dict | None = None
    #: ``example is None``（406 not_matched）时，逐模板的失败原因。
    #: 结构见 ``match_diagnostics``；只含键名与失败类别，**不含任何值**。
    match_diagnostics: dict | None = None


def _match_exact(api_path: str, sub_path: str) -> dict[str, str] | None:
    """exact 匹配：完全相等才命中，返回空 dict。"""
    return {} if api_path == sub_path else None


@functools.lru_cache(maxsize=2048)
def _template_to_regex(api_path: str) -> tuple[re.Pattern[str], int]:
    """把 /orders/{id}/items/{itemId} 编译成正则，并返回参数数量。

    参数会被注入命名组：(?P<id>[^/]+)。
    """
    pattern_parts: list[str] = []
    pos = 0
    param_count = 0
    for m in _TEMPLATE_PARAM_RE.finditer(api_path):
        # 把 {...} 之前的字面量做 re.escape
        pattern_parts.append(re.escape(api_path[pos : m.start()]))
        # 占位符匹配除 / 外的任意字符（至少 1 个）
        pattern_parts.append(f"(?P<{m.group(1)}>[^/]+)")
        param_count += 1
        pos = m.end()
    pattern_parts.append(re.escape(api_path[pos:]))
    pattern = re.compile("^" + "".join(pattern_parts) + "$")
    return pattern, param_count


def _match_template(api_path: str, sub_path: str) -> dict[str, str] | None:
    """template 匹配，命中返回参数 dict，否则 None。

        ⚠️ 求值也走**子进程**：相邻 `{param}{param}` 会让生成的
        正则指数回溯（8 个相邻参数 + 61 字符实测 **17.5s 事件循环冻结**，未认证可达）。
        生成的正则带命名组，`regex_eval` 的 `groups` 就是 path_params。
        编译失败（重复参数名等）由子进程逐条返回 error → 按不匹配处理（不裸 500）。
    """
    from app.services.regex_isolated import regex_eval

    try:
        pattern, _ = _template_to_regex(api_path)
    except re.error:
        logger.warning("template path 无法编译（可能是重复参数名），按不匹配处理")
        return None
    res = regex_eval([
        {"pattern": pattern.pattern, "text": sub_path, "kind": "fullmatch"}
    ])
    r = res[0] if res else {"error": "no result"}
    if r.get("error"):
        logger.warning("template path 求值失败（%s），按不匹配处理", r["error"])
        return None
    if not r.get("matched"):
        return None
    return r.get("groups") or {}


def _match_regex(api_path: str, sub_path: str) -> dict[str, str] | None:
    """regex 匹配；命中后命名组进入 path_params。

        静态 ReDoS 判据六版全被打穿，运行时安全只能靠求值层硬界。静态判据现在只在
        保存入口做快速反馈（可以误杀，不再承担安全职责）。
    """
    from app.services.regex_isolated import regex_eval

    res = regex_eval([{"pattern": api_path, "text": sub_path, "kind": "fullmatch"}])
    r = res[0] if res else {"error": "no result"}
    if r.get("error"):
        logger.warning("regex path 求值失败（%s），按不匹配处理", r["error"])
        return None
    if not r.get("matched"):
        return None
    groups = r.get("groups") or {}
    return groups if groups else {}


def _match_contains(api_path: str, sub_path: str) -> dict[str, str] | None:
    """contains 匹配：api_path 作为普通字符串子串出现在 sub_path 即命中。

    设计选择：
      - 不抽取路径参数（要抽参用 template / regex）。
      - 不做大小写归一：URL path 在 RFC3986 里是大小写敏感的，保持原样最少惊讶。
      - 命中返回空 dict，未命中返回 None。
    """
    if not api_path:
        return None
    return {} if api_path in sub_path else None


def _try_match(api: Api, sub_path: str) -> dict[str, str] | None:
    """根据 api.match_type 派发到具体匹配器。"""
    if api.match_type == "exact":
        return _match_exact(api.path, sub_path)
    if api.match_type == "template":
        return _match_template(api.path, sub_path)
    if api.match_type == "contains":
        return _match_contains(api.path, sub_path)
    if api.match_type == "regex":
        return _match_regex(api.path, sub_path)
    return None


# match_type 字面量 → 排序权重（越大越优先）
_MATCH_TYPE_WEIGHT = {"exact": 4, "template": 3, "contains": 2, "regex": 1}


def _rank_key(api: Api, path_params: dict[str, str]) -> tuple:
    """生成排序键，越大越优先。

    顺序：
      1. match_type 权重
      2. priority
      3. template 参数数量 / regex 表达式长度（粗略代表"更专一"）
      4. 负数 created_at 时间戳（早的优先，因此用负数让排序统一为"大者优先"）
    """
    specificity = 0
    if api.match_type == "template":
        specificity = len(path_params)
    elif api.match_type == "regex":
        specificity = len(api.path)
    elif api.match_type == "contains":
        # 包含匹配下：path 越长视为"越专一"，避免短前缀盖过长前缀
        specificity = len(api.path)
    return (
        _MATCH_TYPE_WEIGHT.get(api.match_type, 0),
        api.priority,
        specificity,
        # 负数：早创建的优先（本文件 docstring 的口径）。sort(reverse=True)
        # 是"大者优先"，早的 timestamp 小、取负后反而大。
        # ⚠️ 别把这个负号去掉 —— 换 utc_epoch 时掉过一次，
        # 同权重的两条路由静默从"先建优先"翻成"后建优先"。
        -utc_epoch(api.created_at),
    )


def _resolve_json_path(body_json: Any, path: str, raw_body: str | None = None) -> Any:
    """按 dot-path 从请求体里取值，如 I_ZLLDBH.LOW → body["I_ZLLDBH"]["LOW"]。

    - body_json 为解析后的结构（JSON / 表单 / XML 转成的 dict）。
    - path == "$raw" 时直接返回原文（供纯文本 contains/matches 整文匹配）。
    - 去掉 @. 或 $. 前缀；空 path 返回解析整体。
    """
    if path == "$raw":
        return raw_body
    # 去掉 @. 或 $. 前缀
    path = path.lstrip("@").lstrip("$").lstrip(".")
    if not path:
        return body_json
    cur = body_json
    for seg in path.split("."):
        # 支持 item[0] 这种数组下标
        m = re.match(r"^(\w+)\[(\d+)\]$", seg)
        if m:
            key, idx = m.group(1), int(m.group(2))
            if not isinstance(cur, dict) or key not in cur:
                return None
            cur = cur[key]
            if not isinstance(cur, list) or idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or seg not in cur:
                return None
            cur = cur[seg]
    return cur


def _xml_elem_to_value(elem: ET.Element) -> Any:
    """XML 元素转 dict/标量：子元素按 tag 聚合（重复 tag 收成 list），
    属性收成 @attr 键，纯文本叶子的文本放 #text（无属性时直接返回文本）。"""
    children = list(elem)
    text = (elem.text or "").strip()
    if not children:
        if elem.attrib:
            d: dict[str, Any] = {f"@{k}": v for k, v in elem.attrib.items()}
            if text:
                d["#text"] = text
            return d
        return text
    d = {}
    for child in children:
        v = _xml_elem_to_value(child)
        if child.tag in d:
            if not isinstance(d[child.tag], list):
                d[child.tag] = [d[child.tag]]
            d[child.tag].append(v)
        else:
            d[child.tag] = v
    for k, v in elem.attrib.items():
        d[f"@{k}"] = v
    return d


_MULTIPART_NAME_RE = re.compile(r'(?:^|;)\s*name="([^"]*)"')


def _parse_multipart(body: str) -> dict[str, str] | None:
    """嗅探并解析 multipart/form-data **原始正文**，不是则返回 None。

        为什么必须有这一层：真跑时浏览器/HTTP 客户端把
        body 序列化成 ``--boundary\\r\\nContent-Disposition: form-data; name="k"…``。
        不识别它，``parse_qsl`` 会把整段切成
        ``{"--X\\r\\nContent-Disposition: form-data; name": '"status"…'}`` 这类垃圾
        键 —— body 条件于是永远判不中，而「试一试」预判（它拿到的是结构化行）说会
        命中。预判与真跑必须走同一结论，所以两条路都从这里解析。

        只收文本字段：有 ``filename=`` 的部件（文件）跳过。重复 key 后值覆盖
        （last-wins，与 ``_parse_body`` 的表单分支/前端 ``form_body_preview`` 一致）。
        保守判据：首行必须是 ``--boundary``，且正文必须以 ``--boundary--`` 收尾，
        否则当普通文本（误把 ``--`` 开头的正文当 multipart 会凭空造出字段）。
    """
    first_line, sep, _rest = body.partition("\r\n")
    if not sep or not first_line.startswith("--"):
        return None
    boundary = first_line[2:]
    if not boundary or len(boundary) > 200 or any(
        ch in boundary for ch in '"\'();, \t'
    ):
        return None
    delimiter = f"--{boundary}"
    if not body.rstrip().endswith(f"{delimiter}--"):
        return None
    form: dict[str, str] = {}
    for raw in body.split(delimiter):
        # 只去掉部件两侧各**一个**包裹 CRLF。不能用 strip("\r\n")：
        # 空值部件（name="a" 后紧跟空行与部件结束）被 strip 后连「头/体分隔空行」
        # 一起吃掉，partition 找不到分隔 → 整个字段被丢弃；预判 form_body_preview
        # 却保留 "a": ""，exists / absent / equalTo "" 在两条路上给出相反结论。
        part = raw
        if part.startswith("\r\n"):
            part = part[2:]
        if part.endswith("\r\n"):
            part = part[:-2:]
        if not part or part == "--":
            continue
        head, sep2, payload = part.partition("\r\n\r\n")
        if not sep2:
            continue
        name: str | None = None
        is_file = False
        for line in head.split("\r\n"):
            lower = line.lower()
            if not lower.startswith("content-disposition:"):
                continue
            matched = _MULTIPART_NAME_RE.search(line)
            if matched:
                name = matched.group(1)
            if "filename=" in lower:
                is_file = True
        if not name or is_file:
            continue
        form[name] = payload  # last-wins
    return form or None


def _parse_body(body: str | None) -> tuple[Any, str]:
    """解析请求体，返回 (结构化数据, 格式名）。

    依次尝试 JSON → XML（以 < 开头，无歧义先判，避免属性里的 = 被误判成表单）
    → multipart（浏览器发来的 form-data 原文）→ 表单（a=1&b=2）；都失败则
    (None, "text")，空 body 为 (None, "empty")。永不抛异常。XML 根节点保留一层
    包裹，如 <order><id>1</id></order> 取值路径为 order.id。
    """
    if not body:
        return None, "empty"
    try:
        return json.loads(body), "json"
    except (json.JSONDecodeError, TypeError, RecursionError):
        # 匿名请求可用 50KB 未闭合嵌套 JSON 触发 RecursionError；这里不兜住
        # 会从 match_request 逃逸成无调用日志的 500（与 mock.py 请求体同源）。
        pass
    if body.lstrip().startswith("<"):
        try:
            root = ET.fromstring(body)
            return {root.tag: _xml_elem_to_value(root)}, "xml"
        except ET.ParseError:
            pass
        except RecursionError:
            # 深嵌套 XML（3000 层）会让 `_xml_elem_to_value` 递归爆栈 ——
            # 它不是 ParseError，逃出去就是未认证 `/mock` 裸 500。
            logger.warning("XML 请求体嵌套过深，按文本处理（不参与 XML 条件匹配）")
            return None, "text"
    if body.startswith("--"):
        multipart = _parse_multipart(body)
        if multipart is not None:
            return multipart, "form"
    if "=" in body:
        try:
            pairs = parse_qsl(body, keep_blank_values=True)
            if pairs:
                form: dict[str, Any] = {}
                for k, v in pairs:
                    form[k] = v  # 重复 key 取最后一个，与 query 组装保持一致
                return form, "form"
        except (ValueError, TypeError):
            pass
    return None, "text"


#: 404 建议里参与比对的**路径长度上限**。建议文案不需要超长路径；而这是**免认证**
#: 404 路径上的同步计算。
_MAX_SUGGEST_PATH = 200
#: 参与比对的候选接口数上限（超出只取前 N 条）。
_MAX_SUGGEST_CANDIDATES = 1000


def suggest_apis(
    apis: list[Api], method: str, sub_path: str, limit: int = 3
) -> list[dict[str, Any]]:
    """404 时给出最疑似的接口（method 相同优先，其次路径相似度）。

        ⚠️ **必须限长/限候选**：这是**免认证**的 404 路径，
        `sub_path` 由请求方控制（8KB URL 在 uvicorn/h11 下可达），而
        `SequenceMatcher.ratio()` 是 O(len1×len2) —— 实测 1000 个接口 × 8KB 路径
        **3.4s**，全程在事件循环里同步跑（所有用户一起卡）。
        现在：路径与候选路径都截到 200 字符、候选最多 **1000** 条，然后**直接算精确
        `ratio()`**（限长后 1000 次实测 0.05s；成本在长度不在次数）。
    """
    sub_path = (sub_path or "")[:_MAX_SUGGEST_PATH]
    # ⚠️ **限长之后直接算精确 ratio**：
    # 只截长不够：实测"quick_ratio 上界与精确值混排"会让 500 组随机短路径里
    #   top-1 变 187 次；
    # - 但也不必做复杂的两段式：两边都截到 200 字符后，1000 次 `ratio()` 实测只要
    #   0.05s（未截长时 8KB×1000 是 3.4s —— 成本在**长度**，不在次数）。
    # 于是：候选 ≤1000、路径 ≤200，语义与旧实现逐条一致（300 候选 × 500 组实测 0 差异）。
    scored = []
    for a in apis[:_MAX_SUGGEST_CANDIDATES]:
        same = a.method == method
        target = (a.path or "")[:_MAX_SUGGEST_PATH]
        scored.append((
            same, SequenceMatcher(None, sub_path, target).ratio(), a,
        ))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    out = []
    for same, _ratio, a in scored[:limit]:
        out.append({
            "method": a.method,
            "path": a.path,
            "name": a.name,
            "hint": "method 相同，路径最接近" if same else "method 不同，仅路径相近",
        })
    return out


_SEGMENT_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _template_segment_hit(segment: str, actual: str) -> bool | None:
    """模板路径单段匹配：True 命中 / False 不命中 / None 无法线性确认。

    ``_template_to_regex`` 生成的相邻 ``(?P<a>[^/]+)(?P<b>[^/]+)`` 对 200 字
    输入存在组合级回溯，正是引擎用隔离子进程规避的 ReDoS 面；404 诊断在
    **未认证**路径上跑，不能复用。当前校验保证每段至多一个占位符，因此
    「前缀 + 非空捕获 + 后缀」可以线性判定；不满足该形状（相邻占位符、
    花括号异常）返回 None，由调用方保守处理，绝不在这里猜。
    """
    if segment == actual:
        return True
    if "{" not in segment and "}" not in segment:
        return False
    if segment.count("{") != 1 or segment.count("}") != 1:
        return None
    m = _SEGMENT_PARAM_RE.search(segment)
    if m is None:
        return None
    prefix, suffix = segment[:m.start()], segment[m.end():]
    if len(actual) < len(prefix) + len(suffix):
        return False
    if not actual.startswith(prefix):
        return False
    if suffix and not actual.endswith(suffix):
        return False
    middle_end = len(actual) - len(suffix) if suffix else len(actual)
    return bool(actual[len(prefix):middle_end])


def _template_path_hit(api_path: str, sub_path: str) -> bool | None:
    """模板路径是否匹配（线性分段）；任一段无法确认时返回 None。"""
    if not api_path:
        return False
    template_segments = api_path.split("/")
    sub_segments = sub_path.split("/")
    if len(template_segments) != len(sub_segments):
        return False
    unconfirmed = False
    for segment, actual in zip(template_segments, sub_segments):
        hit = _template_segment_hit(segment, actual)
        if hit is None:
            unconfirmed = True
            continue
        if not hit:
            return False
    return None if unconfirmed else True


def api_lookup_failure(
    apis: list[Api], method: str, sub_path: str,
    *, candidate_truncated: bool = False,
) -> dict[str, Any]:
    """404 时判断「项目存在但接口没命中」的具体原因。

    与匹配引擎同口径使用 exact / contains / template 三档路径匹配（template
    走 :func:`_template_path_hit` 的线性分段比较，不在这里编译/执行正则）；
    **regex 档不在这里重跑**：那是用户在接口里写的正则，在未认证的 404
    路径上再求值一遍等于给攻击者一个 ReDoS 入口（引擎侧走隔离子进程，
    这里不重复）。

    无法确认时绝不冒充 ``path_not_matched``：正则接口存在、模板段无法线性
    比较（相邻占位符）、候选可能被 LIMIT 截断，都返回
    ``path_not_evaluated``，让用户去查接口配置而不是以为路径写错。
    """
    sub = (sub_path or "")[:_MAX_SUGGEST_PATH]
    upper = (method or "").upper()
    allowed: list[str] = []
    same_method_path = False
    unconfirmed = False
    has_regex = False
    for api in apis[:_MAX_SUGGEST_CANDIDATES]:
        match_type = getattr(api, "match_type", None) or "exact"
        api_path = getattr(api, "path", None) or ""
        if match_type == "exact":
            hit: bool | None = api_path == sub
        elif match_type == "contains":
            hit = bool(api_path) and api_path in sub
        elif match_type == "template":
            hit = _template_path_hit(api_path, sub)
        else:
            # regex / 未知类型：见 docstring，不在未认证路径上二次求值
            has_regex = True
            continue
        if hit is None:
            unconfirmed = True
            continue
        if not hit:
            continue
        configured = (getattr(api, "method", None) or "").upper()[:10]
        if configured == upper:
            same_method_path = True
            continue
        if (
            configured and configured.isascii() and configured.isalpha()
            and configured not in allowed
        ):
            allowed.append(configured)
            if len(allowed) >= MATCH_DIAG_ALLOWED_METHODS:
                break
    if allowed:
        return build_api_lookup_diagnostics(
            "method_not_matched", allowed_methods=allowed,
        )
    if same_method_path:
        # 同方法路径存在却没被引擎选中（候选上限/非法正则等）：不能反过来
        return build_api_lookup_diagnostics("path_match_failed")
    if unconfirmed or has_regex or candidate_truncated:
        return build_api_lookup_diagnostics("path_not_evaluated")
    return build_api_lookup_diagnostics("path_not_matched")


def missing_condition_keys(
    examples: list[ApiExample],
    headers: dict[str, str],
    query: dict[str, str],
    limit: int = 8,
) -> list[str]:
    """406 时收集各模板 equalTo 条件里请求缺失的键（去重保序）。

        只看最严格的 equalTo（contains/regex 缺失也可能命中，不提示避免误导）。
        被禁用（`enabled: false`）的条件不参与匹配，也不该出现在「缺什么」里
        否则 406 诊断会指着一个用户已经关掉的开关说「缺少请求头 X」。
    """
    req_h = _headers_lower(headers)
    missing: list[str] = []

    def _add(label: str) -> None:
        if label not in missing and len(missing) < limit:
            missing.append(label)

    for ex in examples:
        for k, cond in _headers_lower(ex.match_headers or {}).items():
            if _cond_disabled(cond):
                continue
            op, _exp = _parse_cond(cond)
            if op == "equalTo" and req_h.get(k) is None:
                _add(f"请求头 {k}")
        for k, cond in (ex.match_query or {}).items():
            if _cond_disabled(cond):
                continue
            op, _exp = _parse_cond(cond)
            if op == "equalTo" and query.get(k) is None:
                _add(f"query 参数 {k}")
    return missing


def _condition_actual_text(actual: Any) -> str | None:
    """把请求里的实际值转成与 ``_check_condition`` 完全相同的比较文本。

    bool 必须先于 str() 小写化；缺值保持 ``None``，不冒充空字符串。
    ``build_condition_results`` 与 ``_check_condition`` 共用这一份口径。
    """
    if actual is None:
        return None
    boolean = "true" if actual else "false"
    return boolean if isinstance(actual, bool) else str(actual)


def _check_condition(actual: Any, operator: str, expected: str, case_insensitive: bool = False) -> bool:
    """统一条件判断：Header / Query / Body 共用同一套算子。

    算子：
      - equalTo:   完全相等
      - notEqual:   不等于
      - contains:   子串包含
      - notContains: 子串不包含
      - matches:    正则匹配
      - absent:     字段不存在（actual is None）
      - exists:     字段存在（actual is not None）

    case_insensitive 为 True 时，equalTo/notEqual/contains/notContains/matches
    比较前统一转小写（absent/exists 是存在性判断，不受影响）。
    """
    if operator == "absent":
        return actual is None
    if operator == "exists":
        return actual is not None
    if actual is None:
        return False
    actual_str = _condition_actual_text(actual)
    assert actual_str is not None  # actual is None 已在上面返回
    expected_str = str(expected)
    if case_insensitive and operator != "matches":
        actual_str = actual_str.lower()
        expected_str = expected_str.lower()
    if operator == "equalTo":
        return actual_str == expected_str
    if operator == "notEqual":
        return actual_str != expected_str
    if operator == "contains":
        return expected_str in actual_str
    if operator == "notContains":
        return expected_str not in actual_str
    if operator == "matches":
        # 纵深防线：matches 只看输入前 64KB（主防线在落库校验；匿名请求可用
        # 存量/直写模式命中漏网表达式时，把超线性回溯的上界钉在输入规模上）。
        # 另有慢匹配告警（>200ms 记 warning）：存量灾难模式在落库校验前入库的，
        # 靠这条在运行时被发现（只记录，不改判定）。
        window = actual_str[:_MATCH_INPUT_MAX]
        t0 = time.monotonic()
        try:
            from app.services.regex_isolated import regex_eval

            flags = re.IGNORECASE if case_insensitive else 0
            res = regex_eval([
                {"pattern": expected_str, "text": window, "kind": "search", "flags": flags}
            ])
            r = res[0] if res else {"error": "no result"}
            if r.get("error"):
                logger.warning(
                    "matches 求值失败（%s），按不匹配处理（模式 %.60s）",
                    r["error"], expected_str,
                )
                return False
            return bool(r.get("matched"))
        finally:
            dt = (time.monotonic() - t0) * 1000
            if dt > _MATCH_SLOW_WARN_MS:
                logger.warning("matches 慢匹配：%.0fms（模式 %.60s）", dt, expected_str)
    return actual_str == expected_str


def _group_has_enabled_cond(group: Any) -> bool:
    """一组条件（header/query/body/path）里是否至少有一条**生效**条件。"""
    if not isinstance(group, dict):
        return False
    return any(not _cond_disabled(cond) for cond in group.values())


def has_enabled_conditions(example: "ApiExample") -> bool:
    """该模板是否存在**生效**（未被禁用）的匹配条件。

    全部条件被禁用 ⇒ 等价于「没有任何条件」，与空条件同口径：非 default
    模板因此不参选（否则一个「全部取消勾选」的模板会变成吞掉 default 兜底的
    万能模板 —— 与 select_example 里克隆副本的既有规则一致）。
    """
    return any(
        _group_has_enabled_cond(g)
        for g in (
            example.match_headers,
            example.match_query,
            example.match_body,
            example.match_path_params,
        )
    )


# ---- matches 正则落库校验（R2 红队 D1）：灾难性回溯可在免认证 mock 请求里
# 冻结 worker 事件循环。保存入口（examples 创建/更新、port 导入）必须调用
# validate_match_regexes；调用方把 ValueError 转 422（路由层 AppError）。
_REGEX_MAX_LEN = 500
#: 单次保存里参与试跑的 matches 条件上限（试跑 ~0.4s/条）。
_MATCH_TRIAL_MAX = 10
#: capture 规则**参与试跑**的上限：一个操作抓十几个字段是
#: 正常用法；超过 32 条时**超出部分只做静态检查**并打 warning，而不是拒绝保存 ——
#: 前端每次保存都发全量规则，硬上限会让"已有 33 条规则的操作连改名都存不了"。
#: 试跑只是快速反馈，真正的安全边界是运行时子进程硬超时。
_CAPTURE_TRIAL_MAX = 32
#: 单个 API 下参与 example 选择的响应模板上限：每个 example
#: 的 matches 求值最坏 250ms，导入接口不限制 examples 条数。
#: 例外：无显式 default 且虚拟默认（最小 id）被截断时，补查后实际评估 201 条
#: 追加而不是替换，避免挤掉第 200 位的唯一命中模板。
_MAX_MATCH_EXAMPLES = 200
#: 单个 method 下参与匹配的候选接口上限：
#: 正则求值走子进程，N 个候选 = N 次 IPC；且 `.all()` 全量加载在几千条 API
#: 的项目里是每次请求的内存放大。下推 SQL LIMIT。
_MAX_MATCH_CANDIDATES = 200
_REGEX_TRIAL_TIMEOUT_S = 2.0
_MATCH_INPUT_MAX = 65536
# 单次 matches 求值超此时长记 warning（存量灾难模式的运行时探针，只记录不改判定）
_MATCH_SLOW_WARN_MS = 200
#: 截断告警的限流表：key -> monotonic 上次告警。
#: 未认证热路径，不能每个请求打一行。
_truncate_warn_at: dict[tuple, float] = {}


def _warn_throttled(key: tuple, message: tuple, interval: float = 60.0) -> None:
    """同 key 每 `interval` 秒最多打一行 WARNING。

        `message` 是 `logger.warning` 的 `(fmt, *args)`；放在调用点构造，避免
        限流命中时也付出字符串格式化的成本。
    """
    now = time.monotonic()
    if now - _truncate_warn_at.get(key, 0.0) < interval:
        return
    _truncate_warn_at[key] = now
    if len(_truncate_warn_at) > 256:
        # 淘汰最旧的一条，不要 clear()（会把刚写入的 key 也清掉）。
        del _truncate_warn_at[min(_truncate_warn_at, key=_truncate_warn_at.get)]
    logger.warning(*message)


async def load_match_examples(session, api_id: int) -> tuple[list, bool]:
    """取参与 example 选择的响应模板：**按选择语义排序 + SQL LIMIT**。

        B1/B2/B4：
        截断顺序必须与 `select_example` 的优先级同口径（default 优先保留，
          再按 sort_order/创建时间）—— 原来按 id 截断会把第 201 位的 default
          或唯一命中模板静默丢掉，`/mock` 直接 406 或选错模板。
        `.limit(N+1)` 下推到 SQL：原来 `.all()` 后再切片，5000 条 examples 时
          单请求 peak 21.3MB / 379ms（10MB 导入包可造约 30 万条）。

        返回 `(examples, truncated)`；多取一条，`truncated` 是**精确判定**。
    """
    rows = list(
        (
            await session.execute(
                select(ApiExample)
                .where(ApiExample.api_id == api_id)
                .order_by(
                    ApiExample.is_default.desc(),
                    # ⚠️ 必须 `coalesce`：MySQL 的 ASC 把 NULL 排在最前，而
                    # `_build_candidates` 把 `sort_order or 0` 当 0 —— 直接用
                    # 实测：高优先级命中模板仍被截断）。
                    func.coalesce(ApiExample.sort_order, 0).asc(),
                    ApiExample.created_at.asc(),
                    ApiExample.id.asc(),
                )
                # 多取一条：取满 200 不等于"还有第 201 条"，不能误报截断
                .limit(_MAX_MATCH_EXAMPLES + 1)
            )
        ).scalars().all()
    )
    truncated = len(rows) > _MAX_MATCH_EXAMPLES
    rows = rows[:_MAX_MATCH_EXAMPLES]
    if truncated and not any(ex.is_default for ex in rows):
        # 无显式默认时，id 最小的模板是"虚拟默认"（见 effective_default）。
        # 它可能因 sort_order 靠后被上限截掉 —— 那样用户按新规则期待的兜底
        # 仍会变成 406。只在截断分支补一条 LIMIT 1（不是热路径的常规开销）。
        virtual_default = (
            await session.execute(
                select(ApiExample)
                .where(ApiExample.api_id == api_id)
                .order_by(ApiExample.id.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if virtual_default is not None and all(
            ex.id != virtual_default.id for ex in rows
        ):
            # ⚠️ 必须**追加**而不是替换 rows[-1]：第 200 位可能正好是唯一命中
            # 的精确模板，挤掉它会让 `/mock` 返回虚拟默认（错响应）而不是精确
            # 命中。多评估 1 条（201）换取"兜底不丢 + 命中不
            # 丢"，上限的语义是保护单请求成本，1 条溢出可忽略。
            rows = rows + [virtual_default]
    return rows, truncated
# 试跑电池：刻意选取易触发回溯的长输入；合法模式毫秒级通过，灾难模式超时。
#: ⚠️ 固定电池可被"输入形状"绕过：`(?:(?:q?){16}){2}$` 用
#: `q` 构造输入就爆炸，而电池里只有 a/0/空格/ab → 试跑全绿。所以再按**模式自身的
#: 字母表**派生一批输入（见 `_trial_inputs`）。
_REGEX_TRIAL_INPUTS = (
    "a" * 5000,
    "a" * 5000 + "!",
    "a " * 3000,
    "0" * 5000 + "x",
    "0" * 5000 + "!",          # 数字的**失败后缀**（原来只有成功匹配的 "x"）
    ("ab" * 3000) + "c",
)


def _pattern_alphabet(pattern: str, limit: int = 4) -> list[str]:
    """从模式里提取**代表性字符**（字面量 / 字符类 / 区间的首字符）。

    只用于试跑输入派生；解析失败返回空列表（退回固定电池）。
    """
    try:
        from re import _constants as consts
        from re import _parser as parser

        tree = parser.parse(pattern, 0)
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []

    def _cat_char(cat) -> str:
        r"""CATEGORY 的**正向**代表字符。

                `\W`（非词字符）原来走 `.get(..., "a")` 默认分支 → 派生 "a"，
                而 "a" 根本不在 `\W` 里，试跑输入完全不触发该类。
        """
        return {
            consts.CATEGORY_DIGIT: "0",
            consts.CATEGORY_WORD: "a",
            consts.CATEGORY_SPACE: " ",
            consts.CATEGORY_NOT_DIGIT: "a",
            consts.CATEGORY_NOT_WORD: "!",
            consts.CATEGORY_NOT_SPACE: "a",
        }.get(cat, "a")

    def _cat_excluded(cat) -> set[str]:
        r"""CATEGORY 在**取反类**里的排除集。

                `[^\S]` 的语义是"匹配空白"，排除集必须是**非空白**；原来把
                NOT_DIGIT/NOT_SPACE 合并成同一个串（里面还含空格）→ 候选全被排除，
                回退后派生出 '!'（非空白），`(?:(?:[^\S]?){16}){2}$` 就通过了试跑。
        """
        if cat == consts.CATEGORY_WORD:
            return set(
                "abcdefghijklmnopqrstuvwxyz"
                "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
            )
        if cat == consts.CATEGORY_DIGIT:
            return set("0123456789")
        if cat == consts.CATEGORY_SPACE:
            return set(" \t\n\r\f\v")
        # 取反类里"排除集"= 该类**匹配不到**的字符。用可打印 ASCII 全集做
        # 候选顺序里 `/` 先于空格命中 → `[^\S]` 仍派生出非空白字符）。
        printable = {chr(c) for c in range(0x21, 0x7F)}
        if cat == consts.CATEGORY_NOT_WORD:
            word = set(
                "abcdefghijklmnopqrstuvwxyz"
                "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
            )
            return (printable - word) | {" ", "\t", "\n", "\r", "\f", "\v"}
        if cat == consts.CATEGORY_NOT_DIGIT:
            return (printable - set("0123456789")) | {" ", "\t", "\n", "\r", "\f", "\v"}
        if cat == consts.CATEGORY_NOT_SPACE:
            # `[^\S]` 只匹配空白 → 排除所有**非空白**；空格必须留着。
            return printable
        return set()

    def walk(item) -> None:
        if len(out) >= limit:
            return
        if isinstance(item, tuple) and len(item) == 2:
            op, avo = item
            if op == consts.LITERAL and isinstance(avo, int):
                out.append(chr(avo))
            elif op == consts.RANGE and isinstance(avo, tuple) and len(avo) == 2:
                # 原来 `avo[0][0]` 必然抛 TypeError，被外层吞掉后返回 []，
                # 导致"按模式字母表派生试跑输入"对字符类/`\d` 整体静默失效。
                out.append(chr(avo[0]))
            elif op == consts.NOT_LITERAL and isinstance(avo, int):
                # 单字符取反类（`[^/]`）在 3.13 里解析成 `NOT_LITERAL`，不是 `IN/NEGATE`。
                excluded_ch = chr(avo)
                for cand in ("a", "b", "0", "/", " ", "_"):
                    if cand != excluded_ch:
                        out.append(cand)
                        break
            elif op == consts.CATEGORY:
                out.append(_cat_char(avo))
            elif op == consts.IN:
                # ⚠️ 取反类（`[^/]`）要挑一个**不在排除集里**的代表字符
                has_negate = any(
                    isinstance(it, tuple) and it and it[0] == consts.NEGATE
                    for it in avo
                )
                if has_negate:
                    excluded: set[str] = set()
                    for it in avo:
                        if not (isinstance(it, tuple) and len(it) == 2):
                            continue
                        if it[0] == consts.LITERAL and isinstance(it[1], int):
                            excluded.add(chr(it[1]))
                        elif it[0] == consts.RANGE and isinstance(it[1], tuple):
                            lo, hi = it[1]
                            if hi - lo <= 200:
                                excluded.update(chr(c) for c in range(lo, hi + 1))
                        elif it[0] == consts.CATEGORY:
                            # 不是 LITERAL/RANGE —— 不认它就会把类外字符当成
                            # 合法代表，`[^\w]` / `[^\S]` 的炸弹能通过试跑。
                            excluded.update(_cat_excluded(it[1]))
                    for cand in ("a", "b", "0", "/", " ", "_"):
                        if cand not in excluded:
                            out.append(cand)
                            break
                    else:
                        # G2：六个候选**全被排除**时（`[^ab0/ _]`）不能
                        # 返回 [] —— 那会让 `_trial_inputs` 退回固定电池，构造的
                        # 灾难模式能通过保存期试跑（实测 `(?:(?:[^ab0/ _]?){16}){2}$`
                        # 放行后真实输入 >15s）。扫可打印 ASCII，再退非 ASCII。
                        for code in range(0x21, 0x7F):
                            if chr(code) not in excluded:
                                out.append(chr(code))
                                break
                        else:
                            for code in (0x00A1, 0x4E00, 0x1F600):
                                if chr(code) not in excluded:
                                    out.append(chr(code))
                                    break
                    # **别再递归进 avo** —— 那会把被排除的字符
                    # （`[^abc]` 的 a/b/c）也加进字母表，挤掉真正的代表字符。
                    return
                else:
                    for it in avo:
                        if not (isinstance(it, tuple) and len(it) == 2):
                            continue
                        if it[0] == consts.LITERAL and isinstance(it[1], int):
                            out.append(chr(it[1]))
                            break
                        if it[0] == consts.RANGE and isinstance(it[1], tuple):
                            out.append(chr(it[1][0]))
                            break
                        if it[0] == consts.CATEGORY:
                            out.append(_cat_char(it[1]))
                            break
            walk(avo)
            return
        data = getattr(item, "data", item)
        if isinstance(data, (list, tuple)):
            for child in data:
                walk(child)

    try:
        walk(tree)
    except Exception:  # noqa: BLE001
        return []
    # 去重保序
    seen: list[str] = []
    for c in out:
        if c.isprintable() and c not in seen:
            seen.append(c)
    return seen[:limit]


def _trial_inputs(pattern: str) -> list[str]:
    """固定电池 + 按模式字母表派生的对抗输入。"""
    inputs = list(_REGEX_TRIAL_INPUTS)
    for c in _pattern_alphabet(pattern):
        inputs.extend([c * 5000, c * 5000 + "!"])
    return inputs[:16]


def _regex_trial_worker(pattern: str, inputs: list, queue) -> None:
    """试跑子进程入口（模块级可 pickle，供 spawn 调用）：battery 全过置 True。"""
    try:
        for s in inputs:
            re.search(pattern, s)
        queue.put(True)
    except Exception:
        queue.put(False)


#: 试跑结果缓存：pattern → (结论, 过期时刻)。
#: 每条正则 spawn 一次子进程，L 实测安全模式 251–295ms/条、
#: 10 条 2632ms、炸弹打满 2.0s；同一规则重复保存/试运行会反复付这笔钱。
#:
#: 第 54/55 轮：**确定性结论永久缓存；瞬态结论（超时/队列失败）
#: 只留 `_TRIAL_TRANSIENT_TTL_S`**。两个方向的教训都踩过：
#:   - 永久缓存瞬态 → 一次机器抖动让合法正则永远报"灾难性回溯"（N）；
#:   - 完全缓存瞬态 → 炸弹的"危险"结论**只可能来自超时**（worker 只有
#:     re.search 抛异常才给 False，语法错早被前置拦截），于是炸弹永不缓存、
#:     每次保存都烧满 2s（P 实测 2005ms/次）。TTL 让炸弹每 60s 才重付一次。
#: 注意：**实际炸弹全部落在"瞬态"分支**（超时），worker 给 False 的情形极罕见
#: （re.search 自己抛异常）。所以"确定性永久"主要对 True 有意义。
_TRIAL_CACHE: dict[str, tuple[bool, float]] = {}
_TRIAL_CACHE_MAX = 256
_TRIAL_TRANSIENT_TTL_S = 60.0
_trial_cache_lock = threading.Lock()


def _regex_trial_safe(pattern: str) -> bool:
    """试跑 battery 的 **bool 包装**（三态见 _regex_trial_verdict）。

        True = worker 跑完且判定安全；
        False = worker 跑完判定危险，**或**瞬态（超时/队列失败）被 fail-closed 折叠；
        瞬态原始三态由 _regex_trial_verdict 返回 None，需要区分文案时用它。
        spawn 环境故障（子进程起不来）会**抛 ValueError**，不返回 False。

        设计（线程试跑曾把测试进程自己拖死，见 R2 修复记录）：
        spawn 子进程试跑，超时 terminate + join，绝无流浪线程烧 CPU。
        spawn 全平台一致行为（Linux 不用 fork，避开 fork+锁死锁面）。
        **开销 251–295ms/条（mac 实测），炸弹打满 `_REGEX_TRIAL_TIMEOUT_S=2.0s`**
          。调用点：matches
          保存期（create/update）与 capture 的 create/update/**preview 写分支**。
        结果按 pattern 缓存：重复保存/试运行降到 ~0ms。**键只有 pattern**
          当前 capture/matches 规则都不带 flags（恒 0），`_trial_inputs` 也是 pattern
          的确定函数；若将来支持独立 flags，键必须改成 `(pattern, flags)`。
          异常路径不缓存 —— spawn 环境故障是瞬时的，缓存它会让后续请求永远失败。
    """
    verdict = _regex_trial_verdict(pattern)
    return bool(verdict)


def _regex_trial_verdict(pattern: str) -> bool | None:
    """试跑三态结论：True=安全 / False=危险 / None=瞬态（超时或队列失败）。

        瞬态结果**也缓存**（短 TTL）：炸弹的"危险"只能由超时体现，不缓存就等于
        每次保存都重新烧满 2s。
    """
    now = time.monotonic()
    with _trial_cache_lock:
        hit = _TRIAL_CACHE.get(pattern)
        if hit is not None and hit[1] > now:
            return hit[0]

    result = _regex_trial_safe_uncached(pattern)   # bool | None
    # 试跑本身可能花 2s，用**试跑后**的时钟算过期与清理，
    # 否则实际 TTL 会被试跑时长吃掉，且这 2s 内到期的键清不掉。
    now = time.monotonic()
    if result is None:
        expires = now + _TRIAL_TRANSIENT_TTL_S
    else:
        expires = float("inf")
    with _trial_cache_lock:
        if len(_TRIAL_CACHE) >= _TRIAL_CACHE_MAX:
            # 先清过期项，仍然满就全清
            expired = [k for k, (_, exp) in _TRIAL_CACHE.items() if exp <= now]
            for k in expired:
                _TRIAL_CACHE.pop(k, None)
            if len(_TRIAL_CACHE) >= _TRIAL_CACHE_MAX:
                _TRIAL_CACHE.clear()
        _TRIAL_CACHE[pattern] = (bool(result), expires)
    return result


def _regex_trial_safe_uncached(pattern: str) -> bool | None:
    """真正 spawn 子进程试跑（无缓存）。"""

    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(
        target=_regex_trial_worker,
        args=(pattern, _trial_inputs(pattern), q),
        daemon=True,
    )
    try:
        try:
            p.start()
        except Exception as e:  # noqa: BLE001
            # spawn 失败可能是 OSError（资源耗尽）或 RuntimeError（引导脚本无
            # `__main__` 守卫等）—— 一律转中文 ValueError，别裸逃成 500
            logger.warning("正则试跑子进程无法启动（%s）", type(e).__name__)
            raise ValueError("正则安全试跑环境异常，请稍后重试") from None
        p.join(_REGEX_TRIAL_TIMEOUT_S)
        if p.is_alive():
            p.terminate()
            p.join(2)
            # 瞬态：负载导致的超时，不代表这条正则危险
            return None
        if p.exitcode != 0:
            # 子进程非正常退出（非试跑超时，而是 spawn 环境故障，如直接脚本调用缺
            # __main__ 守卫）：fail-closed，但给诚实报错，不冒充“回溯风险”。
            logger.warning("正则试跑子进程异常退出：exitcode=%s", p.exitcode)
            raise ValueError("正则安全试跑环境异常，请稍后重试")
        try:
            # exitcode 0 保证 worker 已 put； feeder 线程投递有微小滞后，用短超时等它
            return bool(q.get(timeout=5))
        except Exception:
            # 队列读取失败同样是瞬态，不缓存（否则一次抖动永久拒绝）
            return None
    finally:
        if p.is_alive():
            try:
                p.kill()
                p.join(1)
            except Exception:  # noqa: BLE001
                pass
        for closer in (
            p.close,
            q.close,
            q.cancel_join_thread,
        ):
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass


def validate_capture_regexes(rules: Any, where: str = "") -> None:
    """保存期给 capture 规则的 regex 补**试跑**。

        静态判据对 `a*aa*b` 放行（实测），而试跑拒绝 —— 当前成员可以直接存这种规则，
        每次 `/run` 冻 ~0.9s。与 `validate_match_regexes` 同一道试跑闸。
    """
    prefix = f"{where} " if where else ""
    checked = 0
    for r in rules or []:
        # 兼容 dict：DB 里的 `capture_rules` 就是 dict 列表，
        # 只支持属性访问会让"以后从 DB 读出来再校验"的调用点**静默全跳过**。
        is_dict = isinstance(r, dict)
        if is_dict:
            regex, var = r.get("regex"), r.get("var", "?")
        else:
            regex, var = getattr(r, "regex", None), getattr(r, "var", "?")
        if not regex:
            continue
        if is_dict:
            # Pydantic 路径的静态检查在 `CaptureRule._check_regex`；
            # dict（DB 读出来的形态）没有那层，这里补上 —— 否则第 33 条之后
            # 既无试跑也无静态检查，而日志还宣称"其余只做静态检查"。
            from app.services.regex_guard import (
                RegexRejected,
                ensure_compilable_regex,
                ensure_safe_regex,
            )

            try:
                ensure_compilable_regex(str(regex))
                ensure_safe_regex(str(regex))
            except RegexRejected as e:
                raise I18nValueError(
                    "errors.capture.ruleRegexRejected",
                    f"{prefix}捕获规则 {var} 的正则不合法：{e}",
                    p1=str(var), p2=str(e),
                ) from e
        checked += 1
        if checked > _CAPTURE_TRIAL_MAX:
            logger.warning(
                "捕获规则 %d 条超过试跑上限 %d（%s），其余只做静态检查",
                len(rules), _CAPTURE_TRIAL_MAX, where or "保存",
            )
            return
        if not _regex_trial_safe(str(regex)):
            # 炸弹与"机器抖动"在实现上**不可区分**：worker 只有 re.search 抛异常
            # 才给 False，语法错早被前置拦截，所以超时既可能是灾难性回溯，也可能
            # 是试跑环境繁忙。文案同时覆盖两种可能，不把用户往"你的正则有毒"上带
            raise I18nValueError(
                "errors.capture.ruleRegexBacktrack",
                f"{prefix}捕获规则 {var} 的正则存在灾难性回溯风险（或安全试跑超时），"
                "已拒绝（换等价写法、减小重复次数；若是环境抖动，约 1 分钟后重试）",
                p1=str(var),
            )


def validate_capture_rules(rules: Any, where: str = "") -> None:
    """保存期给 capture 规则做两道体检：**形状** + **JSONPath 语法**。

        ## 1. 形状：路径与正则至少要填一个
        运行期 `capture_values` 会报 400「路径和正则至少要填一个」，但 preview 的写
        分支是 `execute_operation`（**已提交**）之后才捕获 —— 放行到运行期就是
        「数据已改、界面报错」，用户重试 `UPDATE ... SET n = n + 1` 即二次写入。
        实测：preview 第一发 200（need_confirm）、第二发 400，而表里 DONE 行已是 1。
        文案**逐字复用运行期那句**（含不加 where 前缀），避免两套说法。

        ## 2. JSONPath 语法
        正则有 `CaptureRule._check_regex`（schema）+ `validate_capture_regexes`
        （静态 + 试跑）两道防线，JSONPath 此前一路没有 —— 唯一拦截点在运行期，而
        把解析移到预算短路**之后**，"路径写错"退化成条件性 400。

        **解析走运行期同一个 `lru_cache` 包装**：否则 200 条规则每次试运行多 ~400ms，
        且同一请求里闸解析一遍、运行期缓存未热再解析一遍。共享缓存后首次也只解析一遍。

        空串/纯空白与 None 同义（运行期 `has_path = bool(path and str(path).strip())`、
        `has_regex = bool(pattern and str(pattern).strip())`）："空白 path + 空 regex"
        按两者皆空拒绝；"空白 path + 有 regex"走正则路。

        刻意**不**做成 pydantic `field_validator`：`OperationRead.capture_rules` 是
        `list[Any]`（库内允许脏数据），编辑存量操作时前端整包回传，放 schema 层会把
        老用户锁死在"改不动这条操作"。注：`_check_regex` 在 schema 层是既有事实
        （正则 422 / JSONPath 400 因此不对称），那条不改 —— 改它要动存量编辑路径。
    """
    from app.services.step_runner import _cached_jsonpath_parse
    from jsonpath_ng.exceptions import JsonPathLexerError, JsonPathParserError

    prefix = f"{where} " if where else ""
    for r in rules or []:
        is_dict = isinstance(r, dict)
        if is_dict:
            path, regex, var = r.get("path"), r.get("regex"), r.get("var", "?")
        else:
            path = getattr(r, "path", None)
            regex = getattr(r, "regex", None)
            var = getattr(r, "var", "?")
        has_path = bool(path and str(path).strip())
        has_regex = bool(regex and str(regex).strip())
        if not has_path and not has_regex:
            raise I18nValueError(
                "errors.capture.emptyRule",
                f"capture_rules[{var}] 的路径和正则至少要填一个",
                p1=str(var),
            )
        if not has_path:
            continue
        try:
            _cached_jsonpath_parse(str(path))
        except (JsonPathLexerError, JsonPathParserError) as e:
            # vendor-neutral（规格 §8）：响应里不回解析器英文原文，原文只进服务端日志。
            # path 用 %r + 截断：原文含换行可伪造日志行，
            # 且 2000 字符的 path 全量落日志没有诊断价值。
            logger.warning(
                "capture JSONPath 解析失败（%s）var=%r path=%r: %s",
                where or "保存", var, str(path)[:200], str(e)[:200],
            )
            raise I18nValueError(
                "errors.capture.badJsonPath",
                f"{prefix}捕获规则 {var} 的 JSONPath 非法：{path}"
                "（请检查括号、引号、点号与下标写法）",
                # 键模板里的 p1/p2 与 var/path 对应；prefix 不进模板（它是
                # 调用方给的「操作」之类的定位词，中英都要，塞进键会双真相）
                p1=str(var), p2=str(path),
            ) from None
        except RecursionError:
            raise I18nValueError(
                "errors.capture.jsonPathTooNested",
                f"{prefix}捕获规则 {var} 的 JSONPath 嵌套过深，无法解析，请简化",
                p1=str(var),
            ) from None


def validate_match_regexes(*match_dicts: Any, where: str = "") -> int:
    """校验若干 match 字典里的 matches 正则，不合法抛 ValueError。

    - 非 matches 算子不看；空字典/None 跳过（部分更新场景）。
    - 非法正则 / 超长（>500）/ 试跑超时（灾难性回溯）一律拒绝。
    - 被禁用（`enabled: false`）的条件**不试跑也不校验**：运行时永不求值，
      用户把一条写坏的正则关掉后应当仍能保存；重新勾选（enabled 变回 true）
      时保存入口会再走一遍本校验，安全边界不丢。
    - 返回**实际试跑**的条数，供调用方扣总量预算（port.py 的导入路径）。
    """
    prefix = f"{where} " if where else ""
    checked = 0
    for d in match_dicts:
        for k, cond in (d or {}).items():
            if _cond_disabled(cond):
                continue
            op, val = _parse_cond(cond)
            if op != "matches":
                continue
            # ⚠️ 条数上限：试跑是同步 spawn，约 0.4s/条
            # 一次保存带 100 条 matches 会把事件循环冻 40s。
            checked += 1
            if checked > _MATCH_TRIAL_MAX:
                raise I18nValueError(
                    "errors.validate.matchTooMany",
                    f"{prefix}单个响应模板的 matches 条件过多（{checked} 条，"
                    f"上限 {_MATCH_TRIAL_MAX}）；请拆成多个响应模板"
                    f"（再导入一次也过不了同一上限）",
                    n=checked, limit=_MATCH_TRIAL_MAX,
                )
            v = str(val or "")
            if len(v) > _REGEX_MAX_LEN:
                raise I18nValueError(
                    "errors.validate.matchRegexTooLong",
                    f"{prefix}匹配条件 {k} 正则超长（>{_REGEX_MAX_LEN} 字符）",
                    field=k, limit=_REGEX_MAX_LEN,
                )
            try:
                re.compile(v)
            except re.error as e:
                # vendor-neutral（规格 §8）：re 的英文原文只进日志，不进响应体。
                # （实测用户可见 `unterminated character set at position 1`）。
                logger.warning(
                    "matches 正则编译失败 k=%r pattern=%r: %s", k, v[:200], e
                )
                raise I18nValueError(
                    "errors.validate.matchRegexInvalid",
                    f"{prefix}匹配条件 {k} 正则非法：请检查括号、方括号、量词、分组名与反斜杠转义（如 \\d、\\w）；后顾断言需定长",
                    field=k,
                ) from None
            if not _regex_trial_safe(v):
                # 同 capture：超时可能是回溯风险，也可能是环境繁忙，文案两者都提。
                raise I18nValueError(
                    "errors.validate.matchRegexBacktrack",
                    f"{prefix}匹配条件 {k} 的正则存在灾难性回溯风险（或安全试跑超时），"
                    "已拒绝（换等价写法，如用 contains 或收紧量词；若是环境抖动，约 1 分钟后重试）",
                    field=k,
                )
    return checked


def _match_failure_kind(operator: str, actual: Any, error: str | None) -> str:
    """把一次条件失败归成 406 诊断里的类别（只描述类别，不携带值）。"""
    if error == "variable_undefined":
        return "variable_undefined"
    if error:
        return "bad_expr"
    if operator == "absent":
        # absent 失败 = 字段存在（渲染错误已在上方返回）
        return "unexpected"
    if actual is None:
        return "missing"
    return "mismatch"


def _match_failure_row(
    group: str, key: Any, operator: str, actual: Any,
    error: str | None, missing: tuple[str, ...],
) -> dict[str, Any]:
    """采集一条失败条件。**刻意不含 expected/actual 的值**：

    406 是未认证路径，诊断还会落进调用日志；期望值可能是 ``${vars...}``
    渲染出的密钥，实际值可能是调用方凭据。键名 + 类别足以定位配置问题。
    """
    row: dict[str, Any] = {
        "group": group,
        "key": str(key),
        "operator": operator,
        "kind": _match_failure_kind(operator, actual, error),
    }
    if missing:
        row["missing_vars"] = list(missing)
    return row


def _example_match_score(
    example: ApiExample,
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
    path_params: dict[str, str] | None = None,
    *,
    rendered: dict[tuple[str, str], RenderedCond] | None = None,
    failed: list[dict[str, Any]] | None = None,
) -> tuple[int, int, int] | None:
    """返回 example 的精确度键，或 None 表示不命中。

    路由模式（example.match_mode）：
      - all（默认）：每个**生效**的声明条件都必须满足；
      - any：至少一个**生效**的声明条件满足即可，精确度只统计命中的条件。

    「保留但不生效」（`enabled: false`）的条件在两组模式下都**整条跳过**：
      - all：不参与「必须满足」；
      - any：不计入命中数、不计入精确度；
      - 精确度里的「条件总数」也只数生效条件，否则「条件多但都禁用」的模板
        会仅凭条数挤掉真正精确的模板。

    ``rendered``：``render_conditions`` 的产物 ``{(group, key): RenderedCond}``。
    提供时按条件取渲染值参与比较与精确度计算；条件渲染失败（未定义变量 /
    非法表达式）一律判不满足。``None`` 时行为与改动前逐字一致（按 raw 比较）。

    ``failed``：传入列表时，把本次评估中**不满足**的条件追加进去（供 406
    诊断复用同一次求值，避免对 matches 条件再跑一遍子进程）。采集内容只有
    分组 / 键名 / 算子 / 失败类别，不含任何值；调用方负责上界。

    精确度设计（越大越优先）：
      - 条件总数：生效条件声明越多越窄（all 语义）；any 下为命中数
      - 强约束数：equalTo / matches 计 1（约束具体值形态）
      - 值总长度：equalTo / contains / matches 的 value/pattern 长度之和；
        值越长越专一--contains "ZX" 应优于 contains "X"（后者仅因子串而命中）
    """
    mode_any = (getattr(example, "match_mode", None) or "all") == "any"
    # (是否命中, 是否强约束, 值长度) —— 只装**生效**条件
    results: list[tuple[bool, bool, int]] = []
    # 声明条件数（含被禁用的）：用于区分「全部被禁用」与「本来就没条件」
    declared = 0

    def _collect(row: dict[str, Any]) -> None:
        """单模板最多留 MAX+1 条失败条件，多出的那条只用于标记截断。

        成功路径也会先采集再丢弃（any 模式下命中一条、其余全失败）；
        不设上限时，一个上千条件的模板会在**未认证热路径**上为每次 200
        请求分配上千个 dict，随后全部被 GC。
        """
        if failed is not None and len(failed) <= MATCH_DIAG_MAX_CONDITIONS:
            failed.append(row)

    def _one(actual: Any, cond: Any, group: str, key: Any) -> None:
        nonlocal declared
        declared += 1
        if _cond_disabled(cond):
            # 保留但不生效：整条跳过（不判命中、不计精确度）
            return
        operator, expected = _parse_cond(cond)
        strong = operator in ("equalTo", "matches")
        rc = (
            rendered.get(condition_key(group, key))
            if rendered is not None else None
        )
        if rc is not None and rc.error:
            # 变量未定义 / 表达式非法：条件不满足，值长度贡献归零。
            results.append((False, strong, 0))
            if failed is not None:
                _collect(_match_failure_row(
                    group, key, operator, actual, rc.error, rc.missing,
                ))
            return
        if rc is not None and rc.rendered is not None:
            expected = rc.rendered
        ci = isinstance(cond, dict) and cond.get("caseInsensitive", False)
        ok = _check_condition(actual, operator, expected, ci)
        vlen = len(str(expected)) if operator in ("equalTo", "contains", "matches") else 0
        results.append((ok, strong, vlen))
        if failed is not None and not ok:
            _collect(_match_failure_row(
                group, key, operator, actual, None, (),
            ))

    if example.match_headers:
        req_h = _headers_lower(headers)
        for k, cond in _headers_lower(example.match_headers).items():
            _one(req_h.get(k), cond, "headers", k)

    if example.match_query:
        for k, cond in example.match_query.items():
            _one(query.get(k), cond, "query", k)

    if example.match_body:
        # JSON / 表单 / XML 依次解析；纯文本下只有 $raw（原文）可比，
        # 普通字段路径解出来是 None（absent 能过，equalTo 等判负）。
        body_json, _body_fmt = _parse_body(body)
        for field_path, cond in example.match_body.items():
            _one(
                _resolve_json_path(body_json, field_path, raw_body=body),
                cond, "body", field_path,
            )

    if example.match_path_params:
        # 路径参数 key 大小写敏感（与 query 一致）；仅 template/regex 接口
        # 能提取到 path_params，其它接口下实际值恒为 None。
        req_p = path_params or {}
        for k, cond in example.match_path_params.items():
            _one(req_p.get(k), cond, "path", k)

    if mode_any:
        hits = [r for r in results if r[0]]
        if not hits:
            # 声明了条件但**全被禁用** ⇒ 等价于「没有这组条件」，按 (0,0,0)
            # 兜底参与排序；不能返回 None（那会变成永不命中，与「保留只是
            # 不生效」相反）。真正的空条件（一条都没声明）保持历史语义 None。
            if declared and not results:
                return (0, 0, 0)
            return None
        return (
            len(hits),
            sum(1 for r in hits if r[1]),
            sum(r[2] for r in hits),
        )
    for ok, _, _ in results:
        if not ok:
            return None
    # results 为空有两种情况：本来就没条件 / 条件全被禁用 —— 都等价于「无条件」，
    # 返回 (0,0,0) 作纯兜底候选（精确度自然垫底），不会变成永不命中。
    return (
        len(results),
        sum(1 for r in results if r[1]),
        sum(r[2] for r in results),
    )



def build_condition_results(
    example: ApiExample,
    headers: dict[str, str] | None,
    query: dict[str, str] | None,
    body: str | None,
    path_params: dict[str, str] | None,
    vars_ctx: dict[str, dict[str, Any]] | None = None,
    *,
    rendered: dict[tuple[str, str], RenderedCond] | None = None,
) -> list[dict[str, Any]]:
    """逐条返回目标模板的匹配结果，供 match-test/试一试直接消费。

    复用 ``render_conditions`` 与 ``condition_key``，不写第二份条件解析器。
    禁用条件整条省略（它们不参与匹配，展示成失败会误导用户）；``exists`` /
    ``absent`` 只判断字段是否存在，不渲染也不比对 value。``rendered`` 可由
    调用方传入，以便与 ``_example_matches`` / 打分共用一份渲染结果。

    ``raw`` 固定是条件模板文本（非字符串 value 先 ``str()``），只用于展示与
    诊断；``ok`` 使用成功渲染值，若无渲染结果则使用 ``_parse_cond`` 的**原生**
    value（int/bool/None 保持既有 ``_check_condition`` 语义）。
    """
    if rendered is None and vars_ctx is not None:
        rendered = render_conditions(example, vars_ctx)
    rows: list[dict[str, Any]] = []

    def _add(group: str, key: str, cond: Any, actual: Any) -> None:
        if _cond_disabled(cond):
            return
        operator, expected = _parse_cond(cond)
        raw = expected if isinstance(expected, str) else str(expected)
        rc = (
            rendered.get(condition_key(group, key))
            if rendered is not None else None
        )
        error = rc.error if rc is not None else None
        missing = list(rc.missing) if rc is not None else []
        shown_rendered = rc.rendered if rc is not None else None
        if error is not None:
            shown_rendered = None
            ok = False
        else:
            if rc is not None and rc.rendered is not None:
                expected = rc.rendered
            ci = isinstance(cond, dict) and cond.get("caseInsensitive", False)
            ok = _check_condition(actual, operator, expected, ci)
        rows.append({
            "group": group,
            "key": key,
            "operator": operator,
            "raw": raw,
            "rendered": shown_rendered,
            "actual": _condition_actual_text(actual),
            "ok": ok,
            "error": error,
            "missing": missing,
        })

    req_h = _headers_lower(headers)
    for k, cond in _headers_lower(getattr(example, "match_headers", None)).items():
        _add("headers", k, cond, req_h.get(k))
    for k, cond in (getattr(example, "match_query", None) or {}).items():
        _add("query", k, cond, (query or {}).get(k))
    match_body = getattr(example, "match_body", None)
    if match_body:
        body_json, _fmt = _parse_body(body)
        for field_path, cond in match_body.items():
            _add(
                "body", field_path, cond,
                _resolve_json_path(body_json, field_path, raw_body=body),
            )
    req_p = path_params or {}
    for k, cond in (getattr(example, "match_path_params", None) or {}).items():
        _add("path", k, cond, req_p.get(k))
    return rows


def _example_matches(
    example: ApiExample,
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
    path_params: dict[str, str] | None = None,
    *,
    rendered: dict[tuple[str, str], RenderedCond] | None = None,
) -> bool:
    """判断 example 的 match_headers / match_query / match_body /
    match_path_params 条件是否被请求满足。

    语义：all 模式下声明的每个**生效**条件都必须满足；any 模式下满足任一
    **生效**条件即可。被禁用（`enabled: false`）的条件整条不参与判定。
    委托 _example_match_score（命中即非 None）。
    - headers 比较 key 大小写不敏感，支持 equalTo / contains / matches / notEqual / absent / exists
    - query / path_params 的 key 大小写敏感，算子同上
    - body 支持 JSON / 表单 / XML 解析，纯文本用 $raw 整文匹配
    - ``rendered`` 为 ``render_conditions`` 的产物，用于按变量渲染值比较。
    """
    return _example_match_score(
        example, headers, query, body, path_params, rendered=rendered,
    ) is not None



def effective_default(examples: list[ApiExample]) -> ApiExample | None:
    """没有显式默认时，id 最小的响应模板承担默认。

        只在**读取时**虚拟化，不写库物化：删除当前默认后不需要额外 UPDATE，
        下一次读取自然由剩余模板里 id 最小者接替；显式默认始终优先。
        返回 None 表示"没有可接替的模板"（列表为空，或已有显式默认）。

        id 为 None 的对象只在单测里出现（未 flush 的纯逻辑对象）；把它们排除在
        接替候选之外，行为与"没有模板"一致，避免 min() 比较 None 崩溃。
    """
    if not examples or any(ex.is_default for ex in examples):
        return None
    with_id = [ex for ex in examples if ex.id is not None]
    if not with_id:
        return None
    return min(with_id, key=lambda ex: ex.id)


#: 406 诊断最多采集多少个失败模板（比最终展示上限多 1，用于判断截断）。
#: 采集无额外求值成本：失败条件由 ``_example_match_score`` 顺带返回。
_MATCH_DIAG_SAMPLES = 6


def select_example(
    examples: list[ApiExample],
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
    path_params: dict[str, str] | None = None,
    *,
    vars_ctx: dict | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
) -> ApiExample | None:
    """从 examples 里挑选最合适的样本。

        优先级：
          全部候选（含 default）统一按"条件精确度"取最优：
             精确度 = (条件总数, equalTo/matches 强约束数, 命中值总长度)，越大越优先。
             值越长越专一：contains "JX" 优于 contains "X"（后者仅因子串而命中）。
          精确度相同时：非 default 优先于 default；再回退 sort_order（拖拽顺序），
          再 created_at。条件全空的 default 是纯兜底（精确度 (0,0,0) 自然垫底）。
          旧逻辑分两档（非 default 档命中即返回，default 档取首个命中）导致：
          输入 JX 时 contains-X 的 default/先排模板盖过更精确的 contains-JX。

        没有显式 default 时，id 最小的模板**视同 default**参与选择
        （资格判定/精确度并列规则/条件不满足时不兜底，全部与真实 default 一致）。

        ``vars_ctx``：非 None 时对每个模板先 ``render_conditions``，按渲染后的
        条件值比较；非字符串 value 的原生语义由该渲染函数保留。None 时行为与
        改动前逐字一致（按字面值比较）。渲染是纯同步 CPU 逻辑，可由调用方
        丢进线程池执行。

        ``diagnostics``：传入列表时，逐个模板记录**为什么没被选中**（结构见
        ``match_diagnostics``），供 406 响应与调用日志解释「具体哪个条件没
        匹配上」。不改变选择结果；最多采集 ``_MATCH_DIAG_SAMPLES`` 个失败模板，
        条件明细由 ``_example_match_score`` 顺带返回，不额外求值。
    """
    # 先按 (sort_order, created_at) 升序预排：声明顺序靠前者优先，作精确度并列时的兜底
    # created_at 统一转时间戳再比：直接 `or 0` 会在 None 与 datetime 混用时
    # TypeError（py3 不允许 datetime 与 int 比较），曾是 mock 热路径 500 隐患
    ordered = sorted(
        examples,
        key=lambda e: (
            e.sort_order or 0,
            utc_epoch(e.created_at),
        ),
    )
    fallback = effective_default(examples)
    scored: list[tuple[tuple[int, int, int], int, ApiExample]] = []
    for ex in ordered:
        # 无显式默认时，最小 id 的模板就是"默认"：资格/并列/兜底口径与真实
        # default 完全相同（它自带条件且不满足时也不返回，见 test_combo_default_matrix）。
        is_default = ex.is_default or ex is fallback
        mode = (
            "any"
            if (getattr(ex, "match_mode", None) or "all") == "any"
            else "all"
        )
        # ---- 关键修复 ----
        # 非 default 且条件全空的是克隆副本：必须跳过，否则它会因为
        # _example_match_score 对空条件返回 (0,0,0) 而"贪心命中"，把真正的
        # default 顶掉（前端切了响应格式后 curl 仍拿到副本 json 的旧坑）。
        # default 的空条件是合法纯兜底，保留参选（(0,0,0) 垫底）。
        # 「条件全被禁用」等价于空条件（has_enabled_conditions 判生效条件数），
        # 同口径跳过 —— 否则取消所有勾选会把这个模板变成吞掉兜底的万能模板。
        if not is_default:
            if not has_enabled_conditions(ex):
                # 406 诊断：这个模板根本没参与匹配——用户最常踩的坑之一
                # （取消全部条件勾选又没设默认 = 永远不会被选中）。
                if diagnostics is not None and len(diagnostics) < _MATCH_DIAG_SAMPLES:
                    diagnostics.append({
                        "example_id": getattr(ex, "id", None),
                        "name": getattr(ex, "name", None),
                        "is_default": False,
                        "mode": mode,
                        "reason": "no_enabled_conditions",
                        "failed": [],
                        "failed_truncated": False,
                    })
                continue
        rendered = render_conditions(ex, vars_ctx) if vars_ctx is not None else None
        # 只在还缺诊断样本时才采集失败条件：诊断采集不改变求值路径，
        # 只复用 _example_match_score 已经算出的 ok。
        failed_rows: list[dict[str, Any]] | None = (
            []
            if diagnostics is not None and len(diagnostics) < _MATCH_DIAG_SAMPLES
            else None
        )
        score = _example_match_score(
            ex, headers, query, body, path_params, rendered=rendered,
            failed=failed_rows,
        )
        if score is not None:
            # 第二维：非 default=1 优先于 default=0（精确度并列时才生效）
            scored.append((score, 0 if is_default else 1, ex))
        elif failed_rows is not None:
            diagnostics.append({
                "example_id": getattr(ex, "id", None),
                "name": getattr(ex, "name", None),
                "is_default": is_default,
                "mode": mode,
                "reason": "conditions_failed",
                "failed": failed_rows,
                "failed_truncated": len(failed_rows) > MATCH_DIAG_MAX_CONDITIONS,
            })
    if scored:
        # 精确度高的优先；精确度并列则非 default 优先；仍并列保持预排顺序
        # （sort_order 升序）--稳定排序
        scored.sort(key=lambda trio: (trio[0], trio[1]), reverse=True)
        return scored[0][2]
    return None

async def match_request(
    session: AsyncSession,
    project_code: str,
    method: str,
    sub_path: str,
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
) -> MatchResult | None:
    """Mock 路由的核心入口。

    返回 None 表示「未命中接口」（project_code 不存在 / 项目下没有 method 匹配
    的 API / 候选 API 全部不匹配 path）。
    命中接口但该接口下没有可用 example 时返回 MatchResult(example=None)，
    外层路由器据此返回与「未命中接口」不同的响应（详见 app/routers/mock.py）。
    """
    method = method.upper()

    project = await mock_cache.get_project(session, project_code)
    if project is None:
        return None

    # 项目下 method 匹配的全部 API（一次查清，避免在循环里 N 次查询）
    # ⚠️ **显式 ORDER BY**：没有它时"截断到前 200 条"截的是
    # 数据库返回顺序 —— 同一份数据在两种索引/两种 MySQL 版本下可能不同，用户会
    # 看到"昨天能命中的接口今天 404"。按 id 升序 = 早建的先参与匹配，与
    # `_rank_key` 的"早创建优先"口径一致。
    # 候选 API 走进程内短 TTL 缓存；写事务 after_flush 立即失效。
    raw_candidates = await mock_cache.get_candidates(session, project.id, method)

    # ⚠️ 候选上限：正则求值走子进程，N 个候选 = N 次 IPC；
    # 极端情况（成员建几千条 API）会把一次请求放大成 N × 250ms。LIMIT 下推
    # 到 SQL：取满即视为可能截断。
    if len(raw_candidates) > _MAX_MATCH_CANDIDATES:
        # 告警限流：这是**未认证**热路径，几千条候选的项目每个
        # 请求都打一行 WARNING 会把日志刷爆（还会被当成攻击面）。同 (project, method)
        # 每 60s 最多一行；被丢掉的那部分靠这个计数仍可。
        _key = (project.code, method)
        _now = time.monotonic()
        if _now - _truncate_warn_at.get(_key, 0.0) >= 60.0:
            _truncate_warn_at[_key] = _now
            if len(_truncate_warn_at) > 256:
                # 淘汰**最旧**的一条，不要 `clear()` —— 那会把刚写进去的 key
                # 一起清掉，下一次同 key 立即又打一行。
                del _truncate_warn_at[
                    min(_truncate_warn_at, key=_truncate_warn_at.get)
                ]
            logger.warning(
                # #6：LIMIT(N+1) 之后拿不到真实总数，不能把 201
                # 说成"候选接口 201"（用户会以为是准确计数）。
                "候选接口超过上限 %d，只匹配前 %d 条（project=%s method=%s）",
                _MAX_MATCH_CANDIDATES, _MAX_MATCH_CANDIDATES,
                project.code, method,
            )
        candidates = raw_candidates[:_MAX_MATCH_CANDIDATES]
    else:
        candidates = raw_candidates

    def _match_all() -> list[tuple[Api, dict[str, str]]]:
        """匹配全部候选：exact/contains 本地算，template/regex **合并成一次 IPC**。

                原来每个 regex/template 候选各调一次 `regex_eval` —— 200 个
                候选 = 200 次 pool get/put + IPC。合并成一批后只有一次往返；子进程内部
                仍是逐条求值；但**整批 deadline 会截断炸弹之后的条目**——`regex_eval`
                在超时后对未完成项逐条重试，所以"一条病态只死它自己"
                由重试保证，不是由逐条回传保证。
        """
        from app.services.regex_isolated import regex_eval

        out: list[tuple[Api, dict[str, str]]] = []
        jobs: list[dict] = []
        planned: list[Api] = []
        for api in candidates:
            if api.match_type == "exact":
                params = _match_exact(api.path, sub_path)
            elif api.match_type == "contains":
                params = _match_contains(api.path, sub_path)
            elif api.match_type == "template":
                try:
                    pattern, _ = _template_to_regex(api.path)
                except re.error:
                    logger.warning(
                        "template path 无法编译（可能是重复参数名），按不匹配处理"
                    )
                    continue
                jobs.append({
                    "pattern": pattern.pattern, "text": sub_path,
                    "kind": "fullmatch",
                })
                planned.append(api)
                continue
            elif api.match_type == "regex":
                jobs.append({
                    "pattern": api.path, "text": sub_path, "kind": "fullmatch",
                })
                planned.append(api)
                continue
            else:
                continue
            if params is not None:
                out.append((api, params))

        if jobs:
            results = regex_eval(jobs)
            for api, r in zip(planned, results):
                if r.get("error"):
                    logger.warning(
                        "path 求值失败（%s），按不匹配处理", r["error"]
                    )
                    continue
                if r.get("matched"):
                    out.append((api, r.get("groups") or {}))
        return out

    # ⚠️ 丢线程：正则求值在子进程里，但 `conn.poll` 是**同步**的
    # 直接在事件循环里调，一次超时就把整个 loop 冻 250ms+。丢线程后只占一个 worker。
    #   · `_match_all` 内部合并成 **1 次**（有自带上界）；
    #   · `select_example` 对每个 example 的每个 matches 条件各 **1 次**（N 无显式
    #     上限，只受 `_MAX_MATCH_EXAMPLES=200` 约束）—— 实测 N=80 时 11.7s，
    #     理论最坏 ~50s，且是**未认证**路径。
    # 生产路径实测与未加预算逐点等价）。
    # 先对 exact 候选做 O(1) 查表短路：_MATCH_TYPE_WEIGHT["exact"]==4 严格最高，
    # 命中时无需再为 template/contains/regex 扫描或走子进程 regex_eval IPC。
    exact_map = mock_cache.get_exact_index(
        session, project.id, method, raw_candidates, _MAX_MATCH_CANDIDATES
    )
    exact_hits = exact_map.get(sub_path)

    from app.services.regex_isolated import request_budget

    with request_budget():
        if exact_hits:
            matched = [(api, {}) for api in exact_hits]
        else:
            matched = await off_loop.run(_match_all)
        if not matched:
            return None

        # 按排序键取最佳
        matched.sort(key=lambda pair: _rank_key(pair[0], pair[1]), reverse=True)
        best_api, path_params = matched[0]

        examples, examples_truncated = await mock_cache.get_examples(
            session, best_api.id
        )
        if examples_truncated:
            # B5：这是未认证热路径，告警必须限流（同候选截断）。
            # 条数用 len(examples) 而不是上限常量：无显式默认时
            # `load_match_examples` 会追加一条虚拟默认，实际评估可能 201 条。
            _warn_throttled(("examples", str(best_api.id)), (
                "响应模板超过上限 %d（api=%s），本次评估 %d 条（按 default 优先、"
                "sort_order/创建时间排序；实际条数未统计）",
                _MAX_MATCH_EXAMPLES, best_api.id, len(examples),
            ))
        # 变量装载必须在**丢线程之前** await（session 不能跨线程用）；只有
        # 生效条件里真的出现 `${...}` 时才查一次 bank_variables，常规请求零开销。
        vars_ctx: dict | None = None
        if any(example_needs_vars(ex) for ex in examples):
            if load_bank_vars is _ORIG_LOAD_BANK_VARS:
                g, i = await mock_cache.get_bank_vars(session, project.id, best_api.id)
            else:
                g, i = await load_bank_vars(session, project.id, best_api.id)
            vars_ctx = {"global": g, "interface": i}
        # ⚠️ 丢线程：`select_example` 会对每个 example 的
        # `matches` 条件求值（子进程，但 `conn.poll` 同步）。
        diagnostics: list[dict[str, Any]] = []
        chosen = await off_loop.run(
            select_example, examples, headers, query, body, path_params,
            vars_ctx=vars_ctx, diagnostics=diagnostics,
        )
        if chosen is None:
            # 命中了接口但没有可用 example：返回 example=None 的结果，
            # 让路由器区分「未命中接口」与「未命中响应模板」两种场景。
            # 同时带回逐模板的失败原因（406 响应与调用日志据此给出
            # 「具体哪个请求头 / query / body 字段没匹配上」）。
            return MatchResult(
                project=project,
                api=best_api,
                example=None,
                path_params=path_params,
                matched_rule=best_api.match_type,
                vars_ctx=vars_ctx,
                match_diagnostics=build_match_diagnostics(diagnostics),
            )

        return MatchResult(
            project=project,
            api=best_api,
            example=chosen,
            path_params=path_params,
            matched_rule=best_api.match_type,
            vars_ctx=vars_ctx,
        )
