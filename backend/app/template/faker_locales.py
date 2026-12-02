"""假数据语言目录（Faker locale → 中文名 / 自称）。

模板用法：
- `${faker.name()}`            跟随**项目设置**的语言（默认 zh_CN）
- `${faker_en.name()}`         带语言标记的快捷写法
- `${faker("ja_JP").name()}`   显式指定 locale

## 为什么代码列表是「派生」而中文名是「手写映射表」

- **代码列表从 `faker.config.AVAILABLE_LOCALES` 派生**：手抄 93 个代码必然与
  Faker 版本脱节 —— 上游删/加一个 locale，静态列表就悄悄过期了。
  实测 Faker 30.6.0 有 93 个，且**全部可实例化并调用**（启动时自检，见
  `assert_all_locales_instantiable`）。
- **中文名与自称手写**：Faker **不提供**显示名元数据（实测 `faker.config`
  里不存在任何 name/label/lang 字段），只能我们自己维护。名称来源为
  FakerJS 中文网 + Wikipedia ISO 639-1 代码列表 + i18ns.com 语言代码表
  三方交叉。

## 命名规则（下游 UI 与手册都依赖它，别改）

1. **无地区后缀只写语言名**：`de` → 「德语」，不是「德语（）」。
2. **有地区后缀才加括号**：`de_DE` → 「德语（德国）」，`el_CY` →
   「希腊语（塞浦路斯）」。目的是让 4 条德语在列表里一眼看出是同族。
3. **标记语言的代码常显且右对齐**：`da_DK` 与 `dk_DK` 中文名都是「丹麦语」，
   只有代码能区分。

## 三个查证时发现的坑（已固化进数据）

1. **`fr_QC` 已被 Faker 标记废弃**：实例化即发
   `UserWarning: fr_QC locale is deprecated. Please use fr_CA.`。
   决策：**列出但打标记、仍可选** —— 禁掉反而是「明明支持却不给用」，
   静默替换成 `fr_CA` 又是用户不知道的改写。
2. **`dk_DK` 是丹麦语的旧代码**（ISO 639-1 的丹麦语是 `da`）。
3. **`tw_GH` 是汤加语（Tongan），不是「台湾」**：`tw` 是汤加语旧码、`GH` 是加纳；
   `zh_TW` 的 `TW` 才是台湾。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from faker.config import AVAILABLE_LOCALES

# 英文底表与这里的中文底表**逐键对应**（`faker_doc_en` 不 import 本模块，无环）。
from app.template.faker_doc_en import (
    BASE_LABELS_EN,
    OVERRIDE_DEPRECATED_EN,
    OVERRIDE_LABELS_EN,
    REGION_LABELS_EN,
)

logger = logging.getLogger(__name__)

# 每个语言标记下有几个 locale —— `_fold_redundant_en` 的判据。
# 必须在 `_build` 跑之前算好（ALL_LOCALES 就是一行行 _build 出来的）。
_LANG_LOCALE_COUNT: dict[str, int] = {}
for _c in AVAILABLE_LOCALES:
    _k = _c.split("_")[0]
    _LANG_LOCALE_COUNT[_k] = _LANG_LOCALE_COUNT.get(_k, 0) + 1

DEFAULT_LOCALE = "zh_CN"


@dataclass(frozen=True)
class FakerLocale:
    """一个可用 locale 的展示与元数据。"""

    code: str
    """Faker locale 代码，如 `zh_CN`。**存进 DB 的就是这个**。"""

    label: str
    """中文名（无地区后缀时只写语言名）。下拉与手册显示的就是它。"""

    native: str
    """该语言的自称。搜索要能匹配它 —— 用户可能只认 `Deutsch` 不认「德语」。"""

    deprecated: str = ""
    """非空时是替代建议，如 fr_QC 的「请改用 fr_CA」。仍可选。"""

    label_en: str = ""
    """英文名。**与 `label` 同一套命名规则**（有地区后缀才加括号、同义反复折叠），
    只是底表换成 `faker_doc_en.BASE_LABELS_EN` / `REGION_LABELS_EN`。

    空串等于没有英文：前端必须回落 `label`（与函数说明的 `description_en`
    同一条约定）。实测 93 条全部非空，空串只可能出现在新 locale 刚加进
    `AVAILABLE_LOCALES` 而上游还没给英文名的时候。
    """

    deprecated_en: str = ""
    """`deprecated` 的英文；空串时前端回落 `deprecated`。"""

    @property
    def short(self) -> str:
        """语言标记（`en_US` → `en`）。`${faker_en}` 用它。"""
        return self.code.split("_")[0]

    def to_api(self) -> dict[str, str]:
        return {"code": self.code, "label": self.label, "label_en": self.label_en,
                "native": self.native, "short": self.short,
                "deprecated": self.deprecated, "deprecated_en": self.deprecated_en}


# ---------------------------------------------------------------------------
# 基础语言名：语言代码（ISO 639-1）→ (中文名, 自称)
# ---------------------------------------------------------------------------

_BASE: dict[str, tuple[str, str]] = {
    "ar": ("阿拉伯语", "العربية"),
    "az": ("阿塞拜疆语", "Azərbaycan dili"),
    "bg": ("保加利亚语", "български език"),
    "bn": ("孟加拉语", "বাংলা"),
    "bs": ("波斯尼亚语", "bosanski jezik"),
    "cs": ("捷克语", "čeština"),
    "da": ("丹麦语", "Dansk"),
    "de": ("德语", "Deutsch"),
    "dk": ("丹麦语", "Dansk"),          # 旧代码，见文件头坑 2
    "el": ("希腊语", "Ελληνικά"),
    "en": ("英语", "English"),
    "es": ("西班牙语", "Español"),
    "et": ("爱沙尼亚语", "eesti"),
    "fa": ("波斯语", "فارسی"),
    "fi": ("芬兰语", "suomi"),
    "fil": ("菲律宾语", "Filipino"),
    "fr": ("法语", "Français"),
    "ga": ("爱尔兰语", "Gaeilge"),
    "he": ("希伯来语", "עברית"),
    "hi": ("印地语", "हिन्दी"),
    "hr": ("克罗地亚语", "hrvatski"),
    "hu": ("匈牙利语", "magyar"),
    "hy": ("亚美尼亚语", "Հայերէն"),
    "id": ("印度尼西亚语", "Bahasa Indonesia"),
    "it": ("意大利语", "Italiano"),
    "ja": ("日语", "日本語"),
    "ka": ("格鲁吉亚语", "ქართული"),
    "ko": ("韩语", "한국어"),
    "la": ("拉丁语", "Latina"),
    "lb": ("卢森堡语", "Lëtzebuergesch"),
    "lt": ("立陶宛语", "lietuvių kalba"),
    "lv": ("拉脱维亚语", "latviešu valoda"),
    "mt": ("马耳他语", "Malti"),
    "ne": ("尼泊尔语", "नेपाली"),
    "nl": ("荷兰语", "Nederlands"),
    "no": ("挪威语", "Norsk"),
    "or": ("奥里亚语", "ଓଡ଼ିଆ"),
    "pl": ("波兰语", "Polski"),
    "pt": ("葡萄牙语", "Português"),
    "ro": ("罗马尼亚语", "Română"),
    "ru": ("俄语", "Русский"),
    "sk": ("斯洛伐克语", "Slovenčina"),
    "sl": ("斯洛文尼亚语", "Slovenski"),
    "sq": ("阿尔巴尼亚语", "Shqip"),
    "sv": ("瑞典语", "Svenska"),
    "sw": ("斯瓦希里语", "Kiswahili"),
    "ta": ("泰米尔语", "தமிழ்"),
    "th": ("泰语", "ไทย"),
    "tl": ("塔加洛语", "Tagalog"),
    "tr": ("土耳其语", "Türkçe"),
    "tw": ("汤加语", "Lea faka-Tonga"),   # 见文件头坑 3：不是「台湾」
    "uk": ("乌克兰语", "Українська"),
    "vi": ("越南语", "Tiếng Việt"),
    "yo": ("约鲁巴语", "Yorùbá"),
    "zh": ("中文", "中文"),
    "zu": ("祖鲁语", "isiZulu"),
}

# ---------------------------------------------------------------------------
# 地区名：ISO 3166-1 国家代码 → 中文
# ---------------------------------------------------------------------------

_REGION: dict[str, str] = {
    "AA": "阿拉伯", "AE": "阿联酋", "AL": "阿尔巴尼亚", "AM": "亚美尼亚",
    "AR": "阿根廷", "AT": "奥地利", "AU": "澳大利亚", "AZ": "阿塞拜疆",
    "BA": "波黑", "BD": "孟加拉国", "BE": "比利时", "BG": "保加利亚",
    "BH": "巴林", "BR": "巴西", "CA": "加拿大", "CH": "瑞士",
    "CL": "智利", "CN": "中国", "CO": "哥伦比亚", "CZ": "捷克",
    "CY": "塞浦路斯", "DE": "德国", "DK": "丹麦", "EE": "爱沙尼亚",
    "EG": "埃及", "ES": "西班牙", "FI": "芬兰", "FR": "法国",
    "GB": "英国", "GE": "格鲁吉亚", "GH": "加纳", "GR": "希腊",
    "HR": "克罗地亚", "HU": "匈牙利", "ID": "印度尼西亚", "IE": "爱尔兰",
    "IL": "以色列", "IN": "印度", "IR": "伊朗", "IT": "意大利",
    "JO": "约旦", "JP": "日本", "KR": "韩国", "LT": "立陶宛",
    "LU": "卢森堡", "LV": "拉脱维亚", "MT": "马耳他", "MX": "墨西哥",
    "MS": "马来西亚", "MY": "马来西亚", "NG": "尼日利亚",
    "NL": "荷兰", "NO": "挪威",
    "NP": "尼泊尔", "NZ": "新西兰", "PH": "菲律宾", "PK": "巴基斯坦",
    "PL": "波兰", "PS": "巴勒斯坦", "PT": "葡萄牙", "QC": "魁北克",
    "RO": "罗马尼亚", "RU": "俄罗斯", "SA": "沙特阿拉伯", "SE": "瑞典",
    "SI": "斯洛文尼亚", "SK": "斯洛伐克", "TH": "泰国", "TR": "土耳其",
    "TW": "台湾", "UA": "乌克兰", "US": "美国", "VN": "越南",
    "ZA": "南非",
}

# ---------------------------------------------------------------------------
# 逐条覆写：只列「不能由上面两条推导出来」的
# ---------------------------------------------------------------------------

_OVERRIDE: dict[str, dict[str, str]] = {
    # ── 中文：默认项 ────────────────────────────────────────────────
    # label 用「简体中文/繁体中文」而不是「中文（中国）」——
    # 用户找语言时找的是「简体中文」，不是「中文（中国）」。
    # zh_CN / zh_TW 的语言代码是 zh，不参与推导（见 _sort_key 的置顶分支）。
    "zh_CN": {"label": "简体中文", "native": "简体中文"},
    "zh_TW": {"label": "繁体中文", "native": "繁體中文"},

    # ── 推导结果不自然的，逐条覆写 ──────────────────────────────────
    # AA = 泛阿拉伯（"Arab countries"），不是某个国家：写「阿拉伯语（阿拉伯）」
    # 是同义反复。Faker 的 ar_AA 就是泛阿拉伯兜底 locale。
    "ar_AA": {"label": "阿拉伯语"},
    # 日语/韩语/越南语等，用户找的就是「日语」，加「（日本）」是噪音。
    "ja_JP": {"label": "日语"},
    "ko_KR": {"label": "韩语"},
    # ⚠️ tw_GH：`tw` 是**汤加语**（Tongan）旧码，`GH` 是加纳 —— 两者无关。
    #   按 ISO 拼地区会得到误导性的「汤加语（加纳）」。这里只写语言名。
    #   见文件头坑 3。
    "tw_GH": {"label": "汤加语"},
    # 同理：泰语 th / 泰语（泰国）th_TH 并存，后者是区域变体；
    # 阿拉伯语系除泛阿拉伯外都带真实国家名，保留括号（那是格式差异，有意义）。
    "th": {"label": "泰语"},
    # ⚠️ **这两条必须显式覆写，不能靠折叠规则**：`es_ES`（西班牙）和
    #   `fr_FR`（法国）在 es/fr 组里都有**无后缀的同名兄弟**（`es`、`fr`）。
    #   折叠规则看到「西班牙语」含「西班牙」就砍掉括号，于是 es_ES 变成
    #   「西班牙语」—— 与 es 撞名，下拉里两行一模一样。
    #   判据不是「语言名是否含国名」，而是「**折叠后是否与同组无后缀项撞名**」。
    "es_ES": {"label": "西班牙语（西班牙）"},
    "fr_FR": {"label": "法语（法国）"},
    # it_CH / pt_BR / nl_BE / el_CY 等同理：语言名不含国名，折叠规则碰不到，
    # 但这里列出来是为了让「哪些必须带括号」有据可查：
    #   it_CH 意大利语（瑞士） / it_IT 意大利语        ← it_IT 撞名，已折叠
    #   nl_BE 荷兰语（比利时）   / nl_NL 荷兰语        ← nl_NL 撞名，已折叠
    #   pt_BR 葡萄牙语（巴西）   / pt_PT 葡萄牙语      ← pt_PT 撞名，已折叠
    #   el_CY 希腊语（塞浦路斯） / el_GR 希腊语         ← el_GR 撞名，已折叠
    # 旧代码：ISO 639-1 的丹麦语是 da，dk 是历史码。中文名必须标出来，
    # 否则 `da_DK` 与 `dk_DK` 在下拉里长得一模一样、只有代码能区分。
    "dk_DK": {"label": "丹麦语（旧代码）"},
    # 废弃：Faker 实例化时自己发 UserWarning，仍可选但打标记（文件头坑 1）
    "fr_QC": {"label": "法语（魁北克）", "deprecated": "已废弃，建议改用 fr_CA"},
}


def _fold_redundant(label: str, base_zh: str, region_zh: str) -> str:
    """把「语言名（该语言所属国）」折叠成「语言名」。

    为什么需要这一步：`az_AZ` 推导出来是「阿塞拜疆语（阿塞拜疆）」、
    `fi_FI` 是「芬兰语（芬兰）」、`hr_HR` 是「克罗地亚语（克罗地亚）」…—
    全仓实测 **33 条**是这种同义反复。对**单一 locale 的语言**，
    括号里的国名没有任何信息量，纯噪音。

    但**不能一刀切**：多 locale 的语言必须保留括号，否则
    `de` / `de_DE` / `de_AT` 都叫「德语」就分不出来了。所以判定条件是
    「语言名与国名实为同一词」—— 用双向包含判断，中英缩写差异也能覆盖
    （如「印度尼西亚语」vs「印度尼西亚」、「马耳他语」vs「马耳他」）。
    """
    if not region_zh:
        return base_zh
    # 正向或反向包含其一即视为同义；相等是最常见的情形
    if region_zh in base_zh or base_zh in region_zh:
        return base_zh
    return f"{base_zh}（{region_zh}）"


def _fold_redundant_en(base_en: str, region_en: str, lang: str) -> str:
    """`_fold_redundant` 的英文版：单一 locale 的语言只留语言名，其余保留括号。

        ⚠️ **判据不能照搬中文的子串包含**：
        中文靠「德国 ⊄ 德语」自然避开了折叠，英文 `"german" in "germany"` 却是
        **真** —— 于是 `de_DE` 折成 "German"，与 `de` 撞名，下拉里两条一模一样。
        那正是 `_fold_redundant` 文档里点名要防的情形。

        所以这里直接按那条规则的**原意**判：只有该语言全仓只有一个 locale 时，
        括号里的国名才是纯噪音。这个计数在模块加载时算一次（`_LANG_LOCALE_COUNT`）。
    """
    if not region_en:
        return base_en
    if _LANG_LOCALE_COUNT.get(lang, 0) <= 1:
        return base_en
    return f"{base_en} ({region_en})"


def _build(code: str) -> FakerLocale:
    parts = code.split("_")
    lang = parts[0]
    base_zh, native = _BASE[lang]
    region = parts[1] if len(parts) > 1 else ""
    label = _fold_redundant(code, base_zh, _REGION[region] if region else "")
    rec = _OVERRIDE.get(code, {})

    # 英文：与中文同一套规则，但**底表与折叠都独立算**（见 _fold_redundant_en）。
    # OVERRIDE 优先 —— 那些是人工裁定的名字（`tw_GH` 是汤加语不是台湾）。
    base_en = BASE_LABELS_EN.get(lang, "")
    region_en = REGION_LABELS_EN.get(region, "") if region else ""
    label_en = OVERRIDE_LABELS_EN.get(code) or (
        _fold_redundant_en(base_en, region_en, lang) if base_en else ""
    )
    deprecated = rec.get("deprecated", "")
    return FakerLocale(
        code=code,
        label=rec.get("label", label),
        native=rec.get("native", native),
        deprecated=deprecated,
        label_en=label_en,
        deprecated_en=OVERRIDE_DEPRECATED_EN.get(code, "") if deprecated else "",
    )


def _sort_key(code: str) -> tuple[int, str, int, str]:
    """排序：zh_CN 钉首位；其余按语言字母序，**同语言前缀必须连续**。

    为什么要连续：平铺 93 项时，英语 13 条 / 德语 4 条 / 阿拉伯语 7 条。
    若按整串字母序，`de_DE` 与 `en_AU` 之间会夹进 `dk`/`el`，用户滚到一半
    就丢了「我在看德语」这个参照。

    ⚠️ **不要用「同 key 时靠 sorted 稳定」来实现「无后缀排第一个」**：
    Python 的 `sorted` 是稳定排序，key 完全相同时保持**输入顺序**，而
    `AVAILABLE_LOCALES` 里 `en` 排在 `en_AU` **之后**（上游按 provider 目录
    顺序给的，不是字母序）。曾用 `"\x00"` 想把它顶到组首，结果同 key 项
    原样保留 → `en` 反而掉到 `en_US` 后面。所以这里把「有无地区后缀」
    做成**显式的整数位**参与比较，不依赖稳定性。
    """
    if code == DEFAULT_LOCALE:
        return (0, "", 0, "")
    # zh_TW 也提到首位区：它是「简体中文」之外用户最可能选的第二个中文项，
    # 钉在 zh_CN 旁边符合「默认项都在一起」的直觉。放在字母序末尾会让
    # 简繁两个选项相隔 90 项，实际不可达。
    if code == "zh_TW":
        return (1, "", 0, "")
    lang, _, region = code.partition("_")
    # 第 3 位：无地区后缀 = 0（排组首），有后缀 = 1
    return (1, lang, 1 if region else 0, region)


#: 全部可用 locale，已按 §排序规则排好。**这是 UI 与手册的唯一数据源**。
ALL_LOCALES: tuple[FakerLocale, ...] = tuple(
    _build(code)
    for code in sorted(AVAILABLE_LOCALES, key=_sort_key)
)

_BY_CODE: dict[str, FakerLocale] = {loc.code: loc for loc in ALL_LOCALES}

#: 语言标记 → 该标记下的**第一个** locale。`${faker_en}` 用它。
#: `en` / `en_GB` / `en_US` 都派生 `en`。规则是**优先选无地区后缀的那个**
#: （`en`），没有才取排序最前的地区变体。
#:
#: ⚠️ 初版设计写的是「恒等于 en_US」，实测后改了：`en` 本身就是合法的
#: Faker locale，且它代表**中性英语**而不是「美国英语」。让 `${faker_en}`
#: 落到 en_US 会让用户在不知情的情况下拿到美国格式的地址/电话。
_BY_SHORT: dict[str, FakerLocale] = {}
for _loc in ALL_LOCALES:
    # 无地区后缀的直接定案，不走 setdefault 的「首个」逻辑
    if "_" not in _loc.code:
        _BY_SHORT[_loc.short] = _loc
for _loc in ALL_LOCALES:
    _BY_SHORT.setdefault(_loc.short, _loc)


def is_supported(code: str | None) -> bool:
    return bool(code) and code in _BY_CODE


def all_codes() -> tuple[str, ...]:
    return tuple(loc.code for loc in ALL_LOCALES)


def get(code: str) -> FakerLocale:
    """按代码取。**不支持时抛 ValueError** —— 调用方多是需要区分「没配」与「配错」。"""
    loc = _BY_CODE.get(code)
    if loc is None:
        raise ValueError(
            f"不支持的假数据语言 {code!r}；可用：{', '.join(all_codes())}"
        )
    return loc


def resolve(code: str | None) -> FakerLocale:
    """把 DB 里的值解析成 locale。**非法值回退默认 + 记 warning，不抛**。

    为什么不抛：这是数据服务，DB 里一个脏值不该让整次请求 500。
    静默换语言也不对（用户以为看到的是日语），所以记 warning 让日志能查到。
    """
    if not code:
        return _BY_CODE[DEFAULT_LOCALE]
    loc = _BY_CODE.get(code)
    if loc is None:
        logger.warning(
            "项目 faker_locale=%r 不在可用列表，回退 %s"
            "（上游 Faker 若已删除该 locale 也会走到这里）",
            code, DEFAULT_LOCALE,
        )
        return _BY_CODE[DEFAULT_LOCALE]
    return loc


def by_short(short: str) -> FakerLocale:
    """语言标记 → locale。给 `${faker_en}` 这类写法用。"""
    loc = _BY_SHORT.get(short)
    if loc is None:
        raise ValueError(
            f"没有语言标记 {short!r}；可用标记：{', '.join(sorted(_BY_SHORT))}"
        )
    return loc


def to_api() -> list[dict[str, str]]:
    """给前端下拉与手册用的序列化（§6.2 的显示规则已体现在 label 里）。"""
    return [loc.to_api() for loc in ALL_LOCALES]