"""用户手册的分节索引与关键词检索（设计 M7：第一版不上向量）。

锚点规则必须与前端 ``ManualDrawer.slugify()`` 逐字一致，否则助手给出的
链接点不到小节：
- 标题里第一处「括号包住的 ASCII 串」优先（如 ``## 5. 匹配条件（match-conditions）``
  → ``match-conditions``）；
- 没有则按前端规则 slug 化（小写、空白转 ``-``、去非单词/中文、合并 ``-``）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
_MANUAL_FILES = {"en": "user-manual.en.md", "zh-CN": "user-manual.md"}

_HEADING_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*#*\s*$")
_SLUG_RE = re.compile(r"[\(（]([a-zA-Z0-9_-]+)[\)）]")
_TOKEN_SPLIT = re.compile(r"[\s,，。;；:：、!！?？/\\()（）\[\]【】`\"'“”‘’]+")
_NON_SLUG_RE = re.compile(r"[^\w一-龥-]", re.UNICODE)
_CJK_RE = re.compile(r"[一-龥]")


@dataclass(frozen=True)
class ManualSection:
    anchor: str
    title: str
    body: str
    level: int


def manual_path(locale: str) -> Path:
    """按界面语言取手册文件；英文文件缺失时回落中文手册。"""
    name = _MANUAL_FILES["en"] if (locale or "").lower().startswith("en") else _MANUAL_FILES["zh-CN"]
    path = _REPO_ROOT / "docs" / name
    if not path.exists():
        path = _REPO_ROOT / "docs" / _MANUAL_FILES["zh-CN"]
    return path


def _slugify(text: str) -> str:
    lowered = text.strip().lower()
    lowered = re.sub(r"\s+", "-", lowered)
    lowered = _NON_SLUG_RE.sub("", lowered)
    return re.sub(r"-{2,}", "-", lowered).strip("-")


def _anchor(title: str) -> str:
    match = _SLUG_RE.search(title)
    if match:
        return match.group(1).lower()
    return _slugify(title)


def parse_sections(markdown: str) -> list[ManualSection]:
    lines = markdown.splitlines()
    heads: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if match:
            heads.append((idx, len(match.group(1)), match.group(2).strip()))

    sections: list[ManualSection] = []
    for pos, (start, level, title) in enumerate(heads):
        end = len(lines)
        for next_start, next_level, _ in heads[pos + 1:]:
            if next_level <= level:
                end = next_start
                break
        sections.append(ManualSection(
            anchor=_anchor(title),
            title=title,
            body="\n".join(lines[start + 1:end]).strip(),
            level=level,
        ))
    return sections


_cache: dict[tuple[str, float], list[ManualSection]] = {}

# 一次请求最多参与打分的 token 数。
# 不设上限时，一条 8000 字英文消息会切出 4000 个不同 token，每个都要对每节
# 正文做一次扫描（ASCII 分支还现编正则）——实测 23s。用户粘一段长文提问就会
# 踩到，而这期间事件循环被占死，所有人的接口一起卡。
MAX_TOKENS = 64


def _sections(locale: str) -> list[ManualSection]:
    path = manual_path(locale)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    key = (str(path), mtime)
    cached = _cache.get(key)
    if cached is None:
        cached = parse_sections(path.read_text(encoding="utf-8"))
        _cache.clear()  # 只留当前版本，手册改动后旧索引自然淘汰
        _cache[key] = cached
    return cached


def _count(haystack: str, token: str) -> int:
    """数出现次数。

    ASCII token 按**词边界**数：直接 ``count`` 会让 "ai" 命中 detail / email /
    maintain 里的子串，于是问「AI 助手」时语法总览靠英文单词噪声排到第一。
    中文没有词边界，仍按子串数。
    """
    if token.isascii():
        return len(re.findall(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", haystack))
    return haystack.count(token)


def _tokens(text: str) -> list[str]:
    """切词，去重保序，并截到 ``MAX_TOKENS``。

    去重与上限是两种不同的放大，缺一不可：
    - ``"前置步骤 " * 2000`` 切出 2000 个**相同** token，每个都扫一遍全部
      正文（实测 2.2s）——去重解决；
    - 8000 字英文切出 4000 个**不同** token（实测 23s）——上限解决。

    取前 N 个而不是按长度挑：用户的问题在开头，粘进来的长文后半段是噪声。
    """
    seen: dict[str, None] = {}
    for token in _TOKEN_SPLIT.split(text.lower()):
        if not token or token in seen:
            continue
        seen[token] = None
        if len(seen) >= MAX_TOKENS:
            break
    return list(seen)


def search_manual(query: str, locale: str = "zh-CN", limit: int = 3) -> list[ManualSection]:
    """按关键词打分取前 N 节；空查询返回空列表（不返回全量）。

    这是纯 CPU 的同步函数：调用方必须放进线程池（见 ``runner._manual_sections``），
    直接 await 前的同步调用会占住事件循环。
    """
    text = (query or "").strip()
    if not text:
        return []
    tokens = _tokens(text)
    if not tokens:
        return []
    phrase = text.lower()

    scored: list[tuple[int, int, ManualSection]] = []
    for idx, section in enumerate(_sections(locale)):
        title = section.title.lower()
        body = section.body.lower()
        score = 0
        for token in tokens:
            # 中文没有空格：整句会被切成一个长 token（「前置步骤怎么配」），
            # 直接 count 永远命中不了。含中文的长 token 改用二元组累计。
            if len(token) > 2 and _CJK_RE.search(token):
                grams = {token[i:i + 2] for i in range(len(token) - 1)}
                score += sum(_count(title, g) * 2 + _count(body, g) for g in grams)
            else:
                score += _count(title, token) * 3 + _count(body, token)
        if phrase in title:
            # 标题命中整句 = 「这一节讲的就是你问的」，必须压过正文里的顺带提及：
            # 否则问「AI 助手」会被语法总览靠 body.count("ai") 的英文单词噪声
            # （detail / email / maintain…）顶到前面，真正的助手章节排到第 5。
            score += 100
        elif phrase in body:
            score += 10
        if score > 0:
            scored.append((score, idx, section))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [section for _, _, section in scored[:limit]]
