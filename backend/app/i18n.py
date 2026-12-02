"""请求语言谈判与解析唯一入口。

设计原则：
1. 支持的界面语言：`zh-CN`、`en`；所有非中/非英语言与无信号请求一律兜底 `en`。
2. 遵循 BCP 47 语义归一化与分级匹配：
   - 归一化：去空白、下划线 `_` 转连字符 `-`、转小写（兼容 `zh_CN` / `en_GB` / `zh-Hans-CN`）。
   - L1 精确匹配：命中当前支持集即返回（未来扩展如 `zh-TW` 时不会被主标签截胡）。
   - L2 语族 / 脚本回落：`zh` / `yue`（含 `zh-TW`、`zh-HK`、`zh-Hans`、`zh-Hant` 等）→ `zh-CN`；
     `en`（含 `en-US`、`en-GB`、`en-AU` 等）→ `en`。
   - 其它语种（如 `ja`、`ko`、`de`、`fr`）：本轮跳过，继续查看后续候选；全未命中时兜底 `DEFAULT`（`en`）。
3. `Accept-Language` 按 q 值降序（同 q 值保持出现顺序），并尊重 `q=0` 明确拒绝语义。
4. 错误响应仍在前端按 `message_key` + `params` 翻译；后端仅在默认名、手册文件、新建项目默认
   `faker_locale` 等处需要决议请求语言，统一走本模块。
"""

from __future__ import annotations

import math
from collections.abc import Iterable

SUPPORTED: tuple[str, ...] = ("zh-CN", "en")
DEFAULT: str = "en"

# 语言主标签 → 受支持的 locale。
# 繁体中文/粤语在当前仅有简体目录时回落到 zh-CN（优于外语），待后续补充 zh-TW 目录时 L1 精确匹配会优先命中。
_PRIMARY = {
    "zh": "zh-CN",
    "yue": "zh-CN",
    "en": "en",
}

_SUPPORTED_BY_LOWER = {loc.lower(): loc for loc in SUPPORTED}


def normalize_locale_tag(tag: str | None) -> str:
    """把语言标签归一化为小写连字符形态（如 `zh_Hans_CN` → `zh-hans-cn`）。"""
    if not tag:
        return ""
    return tag.strip().replace("_", "-").lower()


def match_supported_locale(tag: str | None) -> str | None:
    """将单个 BCP 47 语言标签映射到受支持 locale；不命中返回 None。"""
    norm = normalize_locale_tag(tag)
    if not norm or norm == "*":
        return None
    # L1：精确匹配支持集
    exact = _SUPPORTED_BY_LOWER.get(norm)
    if exact is not None:
        return exact
    # L2：语族 / 脚本回落
    primary = norm.split("-")[0]
    return _PRIMARY.get(primary)


def parse_stored_locale(raw: str | None) -> str | None:
    """校验存库用的界面语言枚举；仅接受 `SUPPORTED` 精确值（非空非法返回 None）。"""
    if raw is None:
        return None
    val = raw.strip()
    if val in SUPPORTED:
        return val
    return None


def negotiate_locale(
    candidates: Iterable[str | None],
    *,
    rejected: set[str] | None = None,
    fallback: str = DEFAULT,
) -> str:
    """按候选顺序谈判出受支持的 locale。

    - 跳过 `rejected`（例如 `Accept-Language` 里被 `q=0` 明确拒绝的语言）。
    - 全未命中时回退 `fallback`；若 `fallback` 自身在 `rejected` 中，优先取未被拒绝的受支持语言。
    """
    denied = rejected or set()
    for tag in candidates:
        matched = match_supported_locale(tag)
        if matched is not None and matched not in denied:
            return matched
    if fallback not in denied:
        return fallback
    for loc in SUPPORTED:
        if loc not in denied:
            return loc
    return fallback


def parse_accept_language(header: str | None) -> str:
    """把 `Accept-Language` 头解析成受支持的 locale。

    - 按 q 值降序取最高；同级保持出现顺序。
    - `q=0` 视为"明确不要"：记录进 rejected，避免同语族次选或兜底踩中。
    - 无法识别、全部非中英、空头或畸形 q 值均安全处理，最终兜底 `DEFAULT`（`en`）。
    """
    if not header:
        return DEFAULT

    weighted: list[tuple[float, int, str]] = []
    rejected: set[str] = set()

    for idx, part in enumerate(header.split(",")):
        part = part.strip()
        if not part:
            continue
        segments = part.split(";")
        tag = segments[0].strip()
        if not tag:
            continue
        q = 1.0
        invalid_q = False
        for seg in segments[1:]:
            seg = seg.strip()
            if not seg.lower().startswith("q="):
                continue
            try:
                q = float(seg[2:])
            except ValueError:
                invalid_q = True
                break
        if invalid_q or not math.isfinite(q) or q < 0:
            continue
        if q > 1.0:
            q = 1.0
        if q == 0.0:
            matched = match_supported_locale(tag)
            if matched is not None:
                rejected.add(matched)
            continue
        weighted.append((-q, idx, tag))

    weighted.sort(key=lambda item: (item[0], item[1]))
    return negotiate_locale(
        (item[2] for item in weighted),
        rejected=rejected,
        fallback=DEFAULT,
    )


def resolve_request_locale(
    *,
    explicit: str | None = None,
    user_locale: str | None = None,
    accept_language: str | None = None,
) -> str:
    """统一请求语言决议优先级：

    1. 请求显式参数（如 `?lang=` / `body.locale`，命中支持集时优先）
    2. 已登录用户的账号设置（`user.locale`，非空且合法时优先）
    3. HTTP `Accept-Language` 谈判
    4. 全局兜底（`en`）
    """
    if explicit:
        matched = match_supported_locale(explicit)
        if matched is not None:
            return matched
    if user_locale:
        matched = match_supported_locale(user_locale)
        if matched is not None:
            return matched
    if accept_language:
        return parse_accept_language(accept_language)
    return DEFAULT


def default_faker_locale_for(ui_locale: str | None) -> str:
    """根据界面语言决定新建项目的默认 Faker locale：中文 → `zh_CN`，其余 → `en`。"""
    loc = match_supported_locale(ui_locale) if ui_locale else None
    return "zh_CN" if loc == "zh-CN" else "en"


def default_example_name(locale: str) -> str:
    """新建 Stub 的默认响应名（按创建时的语言写入，之后是用户数据，不再改）。"""
    loc = match_supported_locale(locale) or DEFAULT
    return "默认响应" if loc == "zh-CN" else "Untitled"
