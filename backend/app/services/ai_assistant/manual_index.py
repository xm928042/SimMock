"""用户手册的分节索引与关键词检索（设计 M7：第一版不上向量）。

锚点规则必须与前端 ``ManualDrawer.slugify()`` 逐字一致，否则助手给出的
链接点不到小节：
标题里第一处「括号包住的 ASCII 串」优先（如 ``## 5. 匹配条件（match-conditions）``
  → ``match-conditions``）；
没有则按前端规则 slug 化（小写、空白转 ``-``、去非单词/中文、合并 ``-``）。

检索口径：
过去用未归一化的原始词频累加整棵子树正文（H2 吞并全部 H3/H4），导致 47KB 的
  「7. 模板语法」、40KB 的「8. 内置函数库」、17KB 的「7.10 预览区」和 10KB 的
  「23. AI 助手」靠纯长度压过真正的目标小节，几乎所有提问都弹出固定三节。
现在按「本节直属正文（own_body）」预建倒排/词频 BM25 + IDF 索引：
  1. 保留 ``ManualSection.body`` 为整棵子树正文（不破坏 ``section_by_anchor`` 与
     ``prompt._section_window`` 契约），打分只看本节标题、本节加粗小标题与本节
     直属正文（不含下级标题正文）；
  2. 索引构建期预计算 ASCII 词与中文二元组的各节词频与全局 DF（只读、线程安全、
     查询期零正则扫描，单次查询 < 2ms，彻底消除 ReDoS/CPU 放大）；
  3. 独立提取 ASCII 词（含连字符/点号复合词与子词）与中文连续块，支持无空格
     中英混写（如 ``OpenAPI导入``、``CLI工具``），并仅按多字口语虚词切分（不劈
     开单字以防撕裂 ``过滤``/``过期``/``转让``/``在线`` 等技术词）；
  4. 置信门槛按 DF 区分低频专词（放行，不误杀 ``限流``/``regex``/``redis``/``csv``）
     与高频泛词（单泛词噪声句如「还有哪些功能」「10 个接口呢？」返回空）；
  5. 祖先/子孙去重 + 同锚点去重 + 相对尾部截断（不再强行凑满 3 条无关引用）。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
from pathlib import Path
import re
import threading

_MANUAL_FILES = {"en": "user-manual.en.md", "zh-CN": "user-manual.md"}

_HEADING_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*#*\s*$")
_SLUG_RE = re.compile(r"[\(（]([a-zA-Z0-9_-]+)[\)）]")
_SLUG_STRIP_RE = re.compile(r"\s*[\(（][a-zA-Z0-9_-]+[\)）]")
_BOLD_RE = re.compile(r"\*\*([^*]{2,40})\*\*")
_NON_SLUG_RE = re.compile(r"[^\w一-龥-]", re.UNICODE)
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*")
_ASCII_PART_SPLIT_RE = re.compile(r"[-_.]+")
_CJK_RUN_RE = re.compile(r"[一-龥]+")
# 数量词前缀（如「10 个接口」「3 条规则」里的「个」）：仅在数字后剥离，不伤「个人配置」
_COUNT_QUANTIFIER_RE = re.compile(r"(?<=\d)\s*个(?=[一-龥]{2,})")

# 仅切分多字疑问/口语虚词；严禁放单字（否则撕裂 过滤/过期/转让/在线/个人 等词）。
_ZH_SPLIT_FILLERS: tuple[str, ...] = (
    "为什么", "怎么样", "怎么用", "怎么办", "能不能", "可不可以", "有没有", "有哪些", "还有哪些",
    "什么时候", "什么意思", "有什么区别", "区别是什么", "怎么配", "如何配",
    "怎么", "如何", "什么", "哪些", "还有", "可以", "能否", "可否", "是否",
    "为何", "一个", "几个", "这个", "那个", "这些", "那些", "一下", "一些",
    "帮我", "请问", "告诉我", "好的", "谢谢",
    "不能", "不要", "没有", "不是", "还是", "或者", "以及", "关于", "对于",
)
_ZH_FILLER_RE = re.compile(
    "|".join(re.escape(w) for w in sorted(_ZH_SPLIT_FILLERS, key=len, reverse=True))
)
_ZH_EDGE_PARTICLES = "吗呢啊吧呀的了"

# 整句纯寒暄/确认/泛能力追问：直接返回空，不误伤「删除确认」「二次确认」等组合查询。
_CONVERSATIONAL_ONLY: frozenset[str] = frozenset({
    "确认", "好的", "好", "好的谢谢", "谢谢", "感谢", "明白", "知道了", "收到", "行", "可以",
    "还有哪些功能", "有哪些功能", "还有什么功能", "什么功能",
    "ok", "okay", "yes", "no", "thanks", "thank you", "confirm", "confirmed", "got it", "sure",
})

# 英文虚词（保留 get/set 等技术关键词，高频词由 IDF 自动降权）。
_EN_STOP: frozenset[str] = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "can", "could", "should", "would", "will", "may", "might",
    "how", "what", "why", "when", "where", "which", "who", "whom",
    "i", "me", "my", "we", "our", "you", "your", "it", "its", "this", "that", "these", "those",
    "to", "of", "in", "on", "at", "for", "with", "from", "by", "about", "as", "into",
    "or", "and", "not", "no", "yes", "use", "using", "make", "tell",
    "explain", "help", "please", "ok", "okay", "thanks",
})

_BM25_K1 = 1.5
_BM25_B = 0.35
_MIN_DL = 120

# 防 DoS 上界：输入截断 + 词项/短语数上限，确保最坏查询 < 5ms。
MAX_QUERY_CHARS = 512
MAX_TOKENS = 64
MAX_TERMS = 64
MAX_PHRASES = 16


@dataclass(frozen=True)
class ManualSection:
    anchor: str
    title: str
    body: str
    level: int


@dataclass(frozen=True)
class _ManualIndex:
    sections: list[ManualSection]
    clean_titles: list[str]
    own_bodies: list[str]
    bold_heads: list[str]
    title_tfs: list[Counter[str]]
    anchor_tfs: list[Counter[str]]
    body_tfs: list[Counter[str]]
    bold_tfs: list[Counter[str]]
    df: dict[str, int]
    parent_idxs: list[int | None]
    dls: list[int]
    avgdl: float


def _manual_candidates(name: str, *, here: Path | None = None) -> list[Path]:
    """手册位置，兼容源码仓库与容器 /app/docs 两种目录深度。"""
    anchor = here if here is not None else Path(__file__).resolve()
    return [
        anchor.parents[4] / "docs" / name,
        anchor.parents[3] / "docs" / name,
    ]


def _resolve_manual(name: str, *, here: Path | None = None) -> Path:
    """按候选路径取第一个存在的文件；英文缺失时回落中文。"""
    candidates = _manual_candidates(name, here=here)
    for path in candidates:
        if path.is_file():
            return path
    for path in _manual_candidates(_MANUAL_FILES["zh-CN"], here=here):
        if path.is_file():
            return path
    return candidates[0]


def manual_path(locale: str) -> Path:
    """按界面语言取手册文件；英文文件缺失时回落中文手册。"""
    name = _MANUAL_FILES["en"] if (locale or "").lower().startswith("en") else _MANUAL_FILES["zh-CN"]
    return _resolve_manual(name)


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


def strip_slug_marker(title: str) -> str:
    """去掉标题中首个用于锚点的 ASCII 括号标记，与前端 ``manualSlug.stripSlugMarker`` 同口径。"""
    return _SLUG_STRIP_RE.sub("", title, count=1).strip()


def _index_terms_counter(text: str) -> Counter[str]:
    """为单段文本构建词频表（ASCII 词含复合词+子词；中文连续段二元组）。"""
    counts: Counter[str] = Counter()
    if not text:
        return counts
    for match in _ASCII_WORD_RE.finditer(text):
        word = match.group(0)
        if len(word) < 2 or len(word) > 64:
            continue
        counts[word] += 1
        if "-" in word or "_" in word or "." in word:
            for part in _ASCII_PART_SPLIT_RE.split(word):
                if len(part) >= 2 and part != word:
                    counts[part] += 1
    for match in _CJK_RUN_RE.finditer(text):
        run = match.group(0)
        n = len(run)
        if n < 2:
            continue
        for i in range(n - 1):
            counts[run[i:i + 2]] += 1
    return counts


def parse_sections(markdown: str) -> list[ManualSection]:
    return _build_index(markdown).sections


def _build_index(markdown: str) -> _ManualIndex:
    lines = markdown.splitlines()
    heads: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if match:
            heads.append((idx, len(match.group(1)), match.group(2).strip()))

    sections: list[ManualSection] = []
    clean_titles: list[str] = []
    own_bodies: list[str] = []
    bold_heads: list[str] = []
    title_tfs: list[Counter[str]] = []
    anchor_tfs: list[Counter[str]] = []
    body_tfs: list[Counter[str]] = []
    bold_tfs: list[Counter[str]] = []
    df_counter: Counter[str] = Counter()
    parent_idxs: list[int | None] = []
    stack: list[tuple[int, int]] = []  # (level, section_idx)

    for pos, (start, level, title) in enumerate(heads):
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent_idxs.append(stack[-1][1] if stack else None)
        stack.append((level, pos))

        end = len(lines)
        for next_start, next_level, _ in heads[pos + 1:]:
            if next_level <= level:
                end = next_start
                break
        own_end = heads[pos + 1][0] if pos + 1 < len(heads) else len(lines)

        full_body = "\n".join(lines[start + 1:end]).strip()
        direct_body = "\n".join(lines[start + 1:own_end]).strip()
        anchor = _anchor(title)
        clean_title = strip_slug_marker(title).lower()
        own_lower = direct_body.lower()
        bold_lower = " ".join(_BOLD_RE.findall(direct_body)).lower()

        sections.append(ManualSection(
            anchor=anchor,
            title=title,
            body=full_body,
            level=level,
        ))
        clean_titles.append(clean_title)
        own_bodies.append(own_lower)
        bold_heads.append(bold_lower)

        t_tf = _index_terms_counter(clean_title)
        a_tf = _index_terms_counter(anchor)
        b_tf = _index_terms_counter(own_lower)
        bo_tf = _index_terms_counter(bold_lower)
        title_tfs.append(t_tf)
        anchor_tfs.append(a_tf)
        body_tfs.append(b_tf)
        bold_tfs.append(bo_tf)
        for term in (set(t_tf) | set(a_tf) | set(b_tf)):
            df_counter[term] += 1

    dls = [max(len(b), _MIN_DL) for b in own_bodies]
    avgdl = sum(dls) / max(len(dls), 1)
    return _ManualIndex(
        sections=sections,
        clean_titles=clean_titles,
        own_bodies=own_bodies,
        bold_heads=bold_heads,
        title_tfs=title_tfs,
        anchor_tfs=anchor_tfs,
        body_tfs=body_tfs,
        bold_tfs=bold_tfs,
        df=dict(df_counter),
        parent_idxs=parent_idxs,
        dls=dls,
        avgdl=avgdl,
    )


_cache_lock = threading.Lock()
_cache: dict[tuple[str, float], _ManualIndex] = {}


def _index(locale: str) -> _ManualIndex | None:
    path = manual_path(locale)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = (str(path), mtime)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached
    built = _build_index(path.read_text(encoding="utf-8"))
    with _cache_lock:
        if len(_cache) >= 4:
            _cache.clear()
        _cache[key] = built
    return built


def _sections(locale: str) -> list[ManualSection]:
    idx = _index(locale)
    return idx.sections if idx is not None else []


def _extract_terms(text: str) -> tuple[list[str], list[str]]:
    """独立提取 ASCII 词与中文词项/短语：支持中英无空格混写，不劈开合法中文技术词。"""
    normalized = _COUNT_QUANTIFIER_RE.sub(" ", text.lower())
    terms: list[str] = []
    seen_terms: set[str] = set()
    phrases: list[str] = []
    seen_phrases: set[str] = set()

    def _add_term(term: str) -> None:
        if len(terms) < MAX_TERMS and term not in seen_terms:
            seen_terms.add(term)
            terms.append(term)

    # 1. ASCII 词（含 X-Forwarded-For / pre-step / request.body 复合词及子词）
    for match in _ASCII_WORD_RE.finditer(normalized):
        if len(terms) >= MAX_TERMS:
            break
        word = match.group(0)
        if len(word) <= 1 or len(word) > 64 or word in _EN_STOP:
            continue
        # 过滤 1-2 位计数数字（如「10 个接口」中的 10），保留 3 位 HTTP 状态码（如 504/404）
        if word.isdigit() and len(word) < 3:
            continue
        _add_term(word)
        if ("-" in word or "_" in word or "." in word) and len(phrases) < MAX_PHRASES:
            if word not in seen_phrases:
                seen_phrases.add(word)
                phrases.append(word)

    # 2. 中文连续段：先按多字疑问/口语虚词切分，再剥首尾语气助词，保留完整技术词
    for match in _CJK_RUN_RE.finditer(normalized):
        if len(terms) >= MAX_TERMS:
            break
        run = match.group(0)
        for chunk in _ZH_FILLER_RE.split(run):
            chunk = chunk.strip(_ZH_EDGE_PARTICLES)
            if len(chunk) < 2:
                continue
            if len(chunk) >= 3 and chunk not in seen_phrases and len(phrases) < MAX_PHRASES:
                seen_phrases.add(chunk)
                phrases.append(chunk)
            if len(chunk) == 2:
                _add_term(chunk)
            else:
                for i in range(len(chunk) - 1):
                    _add_term(chunk[i:i + 2])
    return terms, phrases


def _is_ancestor_or_descendant(parent_idxs: list[int | None], a: int, b: int) -> bool:
    cur = parent_idxs[a]
    while cur is not None:
        if cur == b:
            return True
        cur = parent_idxs[cur]
    cur = parent_idxs[b]
    while cur is not None:
        if cur == a:
            return True
        cur = parent_idxs[cur]
    return False


def section_by_anchor(anchor: str, locale: str = "zh-CN") -> ManualSection | None:
    """按锚点取单节，供固定回答引用手册唯一真源；找不到返回 None。"""
    for section in _sections(locale):
        if section.anchor == anchor:
            return section
    return None


def search_manual(query: str, locale: str = "zh-CN", limit: int = 3) -> list[ManualSection]:
    """按预建 BM25 + IDF 索引对本节直属正文与标题打分，返回最相关的前 N 节。

    低置信度/纯寒暄/单泛词噪声句返回空列表；同路径父子节与同锚点节自动去重。
    这是纯 CPU 的同步函数：调用方必须放进线程池（见 ``runner._manual_sections``）。
    """
    text = (query or "").strip()[:MAX_QUERY_CHARS]
    if not text or limit <= 0:
        return []
    phrase_raw = strip_slug_marker(text).lower().strip("?？!！。.,， ")
    if not phrase_raw or phrase_raw in _CONVERSATIONAL_ONLY:
        return []
    idx = _index(locale)
    if idx is None or not idx.sections:
        return []
    terms, phrases = _extract_terms(text)
    if not terms:
        return []

    total = len(idx.sections)
    dfs = {t: idx.df.get(t, 0) for t in terms}
    # 全部词项在手册中均零出现 → 直接早退
    if all(d == 0 for d in dfs.values()):
        return []
    idfs = {
        t: math.log(1.0 + (total - dfs[t] + 0.5) / (dfs[t] + 0.5))
        for t in terms
    }

    scored: list[tuple[float, int, int, int]] = []
    for i in range(total):
        t_tf_map = idx.title_tfs[i]
        a_tf_map = idx.anchor_tfs[i]
        b_tf_map = idx.body_tfs[i]
        bo_tf_map = idx.bold_tfs[i]
        title = idx.clean_titles[i]
        body = idx.own_bodies[i]
        bold = idx.bold_heads[i]
        denom_norm = _BM25_K1 * (1.0 - _BM25_B + _BM25_B * idx.dls[i] / idx.avgdl)

        score = 0.0
        title_hits = 0
        bold_hits = 0
        for t in terms:
            w = idfs[t]
            tf_t = t_tf_map.get(t, 0)
            tf_a = a_tf_map.get(t, 0)
            tf_b = b_tf_map.get(t, 0)
            tf_bo = bo_tf_map.get(t, 0)
            if tf_t > 0:
                title_hits += 1
                score += w * 5.0 * (tf_t * (_BM25_K1 + 1.0)) / (tf_t + _BM25_K1)
            elif tf_a > 0:
                # 语义锚点（如 cli-openapi / try-runner）补充跨语种缩写命中
                title_hits += 1
                score += w * 3.0 * (tf_a * (_BM25_K1 + 1.0)) / (tf_a + _BM25_K1)
            if tf_bo > 0:
                bold_hits += 1
                score += w * 1.0 * (tf_bo * (_BM25_K1 + 1.0)) / (tf_bo + _BM25_K1)
            if tf_b > 0:
                score += w * (tf_b * (_BM25_K1 + 1.0)) / (tf_b + denom_norm)

        if len(phrase_raw) >= 2 and phrase_raw in title:
            score += 25.0
            title_hits += 1
        for p in phrases:
            if p in title:
                score += 12.0
                title_hits += 1
            elif p in bold:
                score += 7.0
                bold_hits += 1
            elif p in body:
                tf_p = body.count(p)
                score += 3.5 * (tf_p * (_BM25_K1 + 1.0)) / (tf_p + denom_norm)

        parent_idx = idx.parent_idxs[i]
        if parent_idx is not None and score > 0.0:
            parent_t_tf = idx.title_tfs[parent_idx]
            for t in terms:
                if parent_t_tf.get(t, 0) > 0:
                    score += idfs[t] * 0.4

        if score > 0.0:
            scored.append((score, title_hits, bold_hits, i))

    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], item[3]))
    best, best_th, best_bh, _ = scored[0]

    # 置信门：区分「单高频泛词噪声句」与「低频专词 / 显式主题词」。
    # - 单词查询：
    #   * 极泛词（df > 25%，如 接口 45% / 配置 55%）：仅直搜该词且命中标题才放行
    #     （拦截「10 个接口呢？」这类口语追问）；
    #   * 次泛词（12% < df <= 25%，如 执行 16% / try 13%）：必须命中标题/锚点才放行
    #     （拦截无标题命中的「为什么不能执行」，放行命中 9. Try It drawer 的「how to use Try It」）；
    #   * 罕见专词（df <= 12%，如 限流/regex/redis/csv/yaml/proxy/X-Forwarded-For/password）：
    #     只要 BM25 >= 1.5 即放行，绝不误杀专词。
    # - 多词查询：要求有标题/加粗命中或有效 BM25 分数 >= 2.5。
    if len(terms) == 1:
        sole = terms[0]
        sole_df = dfs[sole]
        if sole_df > total * 0.25:
            if phrase_raw != sole or best_th == 0:
                return []
        elif sole_df > total * 0.12:
            if best_th == 0:
                return []
        elif best < 1.5:
            return []
    elif best_th == 0 and best_bh == 0 and best < 2.5:
        return []

    picked: list[ManualSection] = []
    picked_idxs: list[int] = []
    picked_anchors: set[str] = set()
    tail_floor = max(best * 0.35, 1.5)
    for sc, _th, _bh, sec_idx in scored:
        if len(picked) >= limit:
            break
        if picked and sc < tail_floor:
            break
        sec = idx.sections[sec_idx]
        if sec.anchor in picked_anchors:
            continue
        if any(_is_ancestor_or_descendant(idx.parent_idxs, sec_idx, pi) for pi in picked_idxs):
            continue
        picked.append(sec)
        picked_idxs.append(sec_idx)
        picked_anchors.add(sec.anchor)
    return picked
