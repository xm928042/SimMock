"""请求语言的唯一解析入口。

设计（见 docs/superpowers/specs/2026-10-28-i18n-design.md §5.8）：

- **不**在后端按语言翻译错误文案 —— 错误响应只带 `message_key` + `params`，
  由前端 locale 目录翻译（一份翻译源）。中文 `message` 永远保留。
- 后端真正需要"选语言"的只有两类：**创建时的默认名**（`默认响应` / `Untitled`）
  与**手册文件选择**（`docs/user-manual.md` / `docs/user-manual.en.md`）。
  两处都必须走这里，避免"手册按前缀判断、默认名按另一套判断"两套口径。

`Accept-Language` 只做保守解析：支持 `zh*` / `en*`（带不带地区都行），
其余语言、格式错误、空值一律回退中文 —— 中文是默认语言（§1）。
"""

from __future__ import annotations

SUPPORTED: tuple[str, ...] = ("zh-CN", "en")
DEFAULT: str = "zh-CN"

# 语言主标签 → 我们支持的 locale。zh 的变体（zh-Hans / zh-TW）统一落到 zh-CN：
# 我们只有一份简体目录，把 zh-TW 判成"不支持"再去猜更糟。
_PRIMARY = {"zh": "zh-CN", "en": "en"}


def parse_accept_language(header: str | None) -> str:
    """把 `Accept-Language` 头解析成受支持的 locale。

    - 按 q 值取最高；q=0 视为"明确不要"，跳过。
    - 同级时取**先出现**的（浏览器按偏好排序，`en-US,en;q=0.9,zh;q=0.8` 应得 en）。
    - 无法识别 → `DEFAULT`。
    """
    if not header:
        return DEFAULT
    best: str | None = None
    best_q = -1.0
    for part in header.split(","):
        part = part.strip()
        if not part:
            continue
        segments = part.split(";")
        tag = segments[0].strip().lower()
        if not tag:
            continue
        q = 1.0
        for seg in segments[1:]:
            seg = seg.strip()
            if not seg.lower().startswith("q="):
                continue
            try:
                q = float(seg[2:])
            except ValueError:
                q = 0.0
        if q <= 0:
            continue
        locale = _PRIMARY.get(tag.split("-")[0])
        if locale is None:
            continue
        if q > best_q:
            best, best_q = locale, q
    return best or DEFAULT


def default_example_name(locale: str) -> str:
    """新建 Stub 的默认响应名（按创建时的语言写入，之后是用户数据，不再改）。"""
    return "Untitled" if locale == "en" else "默认响应"
