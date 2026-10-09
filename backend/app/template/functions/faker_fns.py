"""Faker 函数封装：多 locale（跟随项目设置）+ 中文业务包 + Faker 全集。

模板用法：
- `${faker.name()}`            **跟随项目设置的语言**（默认 zh_CN）
- `${faker_en.name()}`         带语言标记的快捷写法
- `${faker("ja_JP").name()}`   显式指定 locale

身份证 / 银行卡 / 车牌 / 统一信用代码均为真校验位算法实现，
与 Faker 原生 provider 互补（Faker zh_CN 没有可用的 bank_card，
ssn 生成的身份证也无真校验保证）。

## ⚠️ 为什么必须有黑名单（沙箱拦不住）

沙箱（`app/template/sandbox.py`）只做一件事：**属性名以 `_` 开头就拒绝**。
实测 jinja2 的 `SandboxedEnvironment.getattr` 是**先执行 `getattr(obj, attr)`、
再检查安全性** —— 也就是说：

    class P:
        def __getattr__(self, n): return "LEAKED"
    ${p.safe_thing}   → 放行（实测返回 "LEAKED"）
    ${p._private}     → 拒绝

所以一旦用 `__getattr__` 把 Faker 实例代理出去，**289 个方法全部对模板开放**，
其中包括能造成**进程级永久破坏**的成员（实测）：

| 成员 | 实测后果 |
|---|---|
| `set_formatter` | 把 `name` 换成非函数后，**后续所有 `${faker.name()}` 全挂** |
| `add_provider` | providers 25→26，**进程内所有后续请求都能看到**，不可回滚 |
| `seed_instance` | 固定随机序列，**整个进程的后续 `${faker.*}` 全部可复现** |
| `random` | 是 faker.generator.random 单例，`.seed()` **跨 locale 全局污染** |
| `factories` | 可下钻到 Generator，`.seed()` 同样全局污染 |
| `providers` | list 可直接 append，**永久污染单例** |

黑名单是**唯一防线**，不是「顺手加的保险」。放宽任何一个都要重新想清楚。
"""

from __future__ import annotations

import calendar
import logging
import random
import time
import uuid as _uuid_mod

from faker import Faker

from app.template import faker_locales
from app.template.faker_locales import DEFAULT_LOCALE, FakerLocale

logger = logging.getLogger(__name__)

# 回退目标：**不是** DEFAULT_LOCALE。
# 默认语言是 zh_CN，而回退要解决的是「当前 locale 缺这个方法」，若回退目标是
# zh_CN 自己，则 zh_CN 缺方法时会走进 `if locale == FALLBACK` 分支直接抛错 ——
# 回退机制对默认语言**完全失效**（实测：zh_CN 调 basic_phone_number 抛
# 「没有方法」，而 en_US 是有的）。回退目标必须是另一个真实 locale。
_FALLBACK_LOCALE = "en"

# ---------------------------------------------------------------------------
# 黑名单：模板**不可**访问的 Faker 成员（沙箱拦不住，见模块 docstring）
# ---------------------------------------------------------------------------
#
# 分三类，每条都写清「为什么」—— 只写名字的名单三个月后没人敢动。

# (a) 会**永久破坏进程状态**：一旦执行，后续所有请求都受影响且不可回滚
_MUTATING = frozenset({
    "set_formatter",   # 覆盖同名方法后 `${faker.name()}` 直接 TypeError
    "add_provider",    # providers.insert(0, x)，实测 25→26 且不回滚
    "set_arguments", "get_arguments", "del_arguments",  # 改 formatter 参数
})

# (b) 会**污染全局随机状态**：seed 类一旦生效，同进程后续输出全变可复现
_SEEDING = frozenset({
    "seed", "seed_instance", "seed_locale", "random",
})

# (c) 暴露内部对象：可下钻回上面两类，或泄露实现细节
_INTERNAL = frozenset({
    "providers", "factories", "generator_attrs", "get_providers",
    "factory_map", "get_formatter", "parse", "format",
})

BLOCKED: dict[str, str] = {}
for _n in _MUTATING:
    BLOCKED[_n] = "会永久修改 Faker 实例状态，导致同进程内其他模板一起失效"
for _n in _SEEDING:
    BLOCKED[_n] = "会固定全局随机序列，污染同进程内其他模板的输出"
for _n in _INTERNAL:
    BLOCKED[_n] = "内部对象，可下钻到被禁的操作或泄露实现细节"

# ---------------------------------------------------------------------------
# 「该语言无此概念」的方法：回退会给**错国家的错数据**，必须报错而非猜
# ---------------------------------------------------------------------------
#
# ⚠️ **这张表是实测推导出来的，不是手写的**（手写版全错，见下）。
#
# 原判断是「`state`/`zipcode`/`postalcode` 是美国特有概念，其余语言没有」。
# 实测 93 个 locale 逐一实例化并真调一次后：
#     zipcode          有 35 个 locale 实现（bg_BG / ja_JP / dk_DK …）
#     state            有 58 个
#     postalcode       有 37 个
#     secondary_address 有 51 个
# 它们是**各国真实的行政区划/邮编格式**（日本 `655-1009`、保加利亚 `1000`），
# 不是「美国数据泄漏到中国」。手写那张表会把 ja_JP 的 zipcode 也判成
# 「不可用」，那是把好数据当错误拦掉了。
#
# 真正「美国专有」的只有军事地址系列 —— 它们在 33 个 locale 下都返回
# `APO AE 12345` 这类格式（因为它们来自同一个 en_US 兜底 provider，
# 并没有按 locale 本地化）。这类才需要拦。
_CONCEPT_SCOPED: dict[str, frozenset[str]] = {
    # 美军现役/退役单位专用地址格式。非 en 语境下给这个是错的。
    "military_apo": frozenset({"en_US"}),
    "military_dpo": frozenset({"en_US"}),
    "military_ship": frozenset({"en_US"}),
    "military_state": frozenset({"en_US"}),
    # 美国雇主识别号（EIN）/ 纳税人识别号（ITIN）。ITIN 以 9 开头且格式固定，
    # 各国没有对应物。
    "ein": frozenset({"en_US"}),
    "itin": frozenset({"en_US"}),
}


def _concept_error(method: str, locale: str) -> str:
    """「该语言无此概念」的报错话术，必须给可执行出路。"""
    supported = sorted(_CONCEPT_SCOPED[method])
    return (
        f"faker.{method}() 在 {locale} 下不可用："
        f"{locale} 没有这个概念（这是美国特有的数据）。"
        f"目前仅这些 locale 支持：{', '.join(supported)}。"
    )


# 实例池：locale → Faker 单例。**惰性创建** —— 93 个 locale 全量预建会让
# import 时间显著变长（每个都要加载该语言的 provider 数据），而实际用到的
# 通常只有一两个。
_FAKERS: dict[str, Faker] = {}


def _faker_for(locale: str) -> Faker:
    inst = _FAKERS.get(locale)
    if inst is None:
        inst = Faker(locale)
        _FAKERS[locale] = inst
    return inst


# ---------- 真校验位算法 ----------

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_MAP = "10X98765432"
# 真实行政区划前 6 位抽样（省市县齐全即可，校验只看前 17 位 + 校验码）
_ID_AREAS = (
    "110105", "110108", "120116", "310115", "320508", "330106",
    "370202", "420106", "440305", "500112", "510107", "610112",
)


def _id_card_checksum(body17: str) -> str:
    total = sum(int(c) * w for c, w in zip(body17, _ID_WEIGHTS))
    return _ID_CHECK_MAP[total % 11]


def _luhn_check_digit(body: str) -> str:
    """给定无校验位数字串，算出 Luhn 校验位。"""
    ds = [int(c) for c in body][::-1]
    total = 0
    for i, d in enumerate(ds):
        # 最终号码中该位从右起位置 = i+2（+1 是校验位本身）；奇数位加倍
        if (i + 1) % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


# 真实银联 BIN 头抽样（借记/贷记常见卡头）
_BANK_BINS = (
    "621226", "622202",  # 工商
    "622848", "622845",  # 农业
    "621661", "621212",  # 中行
    "622700", "621700",  # 建设
    "621485", "622588",  # 招商
    "623058", "623078",  # 建设/农行新卡段
)

_PROVINCES = "京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼"
_PLATE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # 去 I/O
_PLATE_ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"  # 去 I/O

_USCC_CHARS = "0123456789ABCDEFGHJKLMNPQRTUWXY"  # GB32100：去 I/O/S/V/Z
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


def _uscc_checksum(body17: str) -> str:
    total = sum(_USCC_CHARS.index(c) * w for c, w in zip(body17, _USCC_WEIGHTS))
    return _USCC_CHARS[(31 - total % 31) % 31]


# 三大运营商真实号段
_MOBILE_SEGMENTS: dict[str, tuple[str, ...]] = {
    "移动": ("134", "135", "136", "137", "138", "139", "147", "150", "151",
             "152", "157", "158", "159", "172", "178", "182", "183", "184",
             "187", "188", "195", "197", "198"),
    "联通": ("130", "131", "132", "145", "155", "156", "166", "175", "176",
             "185", "186", "196"),
    "电信": ("133", "149", "153", "173", "174", "177", "180", "181", "189",
             "191", "193", "199"),
}
_MOBILE_ALIAS = {
    "mobile": "移动", "cmcc": "移动",
    "unicom": "联通", "cucc": "联通",
    "telecom": "电信", "ctcc": "电信", "chinatelecom": "电信",
}

_COLOR_NAMES = ("红色", "橙色", "黄色", "绿色", "青色", "蓝色", "紫色",
                "粉色", "棕色", "灰色", "黑色", "白色", "金色", "银色")
_FILE_EXTS = ("txt", "pdf", "doc", "docx", "xls", "xlsx", "jpg", "png",
              "gif", "mp4", "mp3", "zip", "json", "csv", "xml", "log")
_CURRENCIES = ("CNY", "USD", "EUR", "JPY", "GBP", "HKD")
_LANG_TAGS = ("zh-CN", "en-US", "zh", "en", "ja-JP", "ko-KR",
              "fr-FR", "de-DE", "es-ES")


class _BoundMethod:
    """把 `__getattr__` 拿到的成员包装成可调用对象。

    为什么需要这一层：Faker 实例上的成员**不全是方法**——有的是 property
    （`f.random` 是 Random 实例）、有的是 list（`f.providers`，已在黑名单）。
    直接 `return getattr(faker, name)` 会让 `${faker.random}` 拿到 Random
    对象而不是函数；包一层后，属性访问统一转成调用，并在**调用时**才做
    三态判定（概念缺失 / 回退 / 不存在）。

    代价是 `${faker.foo}` 这种「取方法本身」的写法会得到包装对象而非原方法，
    对假数据场景无影响（模板里没人会拿 faker 的方法再传给别人）。
    """

    __slots__ = ("_ns", "_name", "_attr")

    def __init__(self, ns: "_FakerNamespace", name: str) -> None:
        self._ns = ns
        self._name = name
        try:
            self._attr = getattr(_faker_for(ns.locale), name, None)
        except Exception:  # noqa: BLE001 — Faker 内部属性抛错时按「无此方法」处理
            self._attr = None

    def __call__(self, *args, **kwargs):
        # 走模块级助手绕开 namespace 的下划线拦截（它先于常规查找执行）
        return _call_(self._ns, self._name, *args, **kwargs)

    def __repr__(self) -> str:
        return f"<faker {_loc(self._ns)}.{self._name}>"


def _loc(ns: "_FakerNamespace") -> str:
    """读 namespace 的 locale，绕过 `__getattribute__` 的下划线拦截。"""
    return object.__getattribute__(ns, "_locale")


def _call_(ns: "_FakerNamespace", method: str, *args, **kwargs):
    """调 namespace 的 `_call`，同样绕过拦截。"""
    return object.__getattribute__(ns, "_call")(method, *args, **kwargs)


class _FakerNamespace:
    """暴露给模板的 Faker 接口（按 locale 实例化）。

    Faker 原生方法走白名单代理；中文业务包与通用基础是自研实现，
    与 locale 无关。沙箱只允许访问非下划线属性/调用，`_call` 等
    内部方法以下划线开头，模板侧不可见。
    """

    #: 声明「本对象可安全调用」。jinja2 的 `is_safe_callable` 实现是
    #: `not (getattr(obj, "unsafe_callable", False) or getattr(obj, "alters_data", False))`。
    #: 一旦本类定义了 `__getattribute__`，那两个查询也会被下划线规则拦成
    #: AttributeError → jinja2 认为对象不安全 → `${faker("en_US")}` 直接
    #: SecurityError（实测踩到）。写成**类属性**而不是 property，让常规查找
    #: 命中、不经过 `__getattribute__`，jinja2 才能读到 False。
    unsafe_callable = False
    alters_data = False

    def __getattribute__(self, name: str):
        """拦下一切「下划线开头」的属性访问。

        ⚠️ **必须有这一层，只有 `__getattr__` 是不够的**（实测踩出来的）：
        `__getattr__` 只在**常规查找失败后**才被调用，而 `_locale`（实例
        属性）、`_call` / `_faker`（类方法）在常规查找里就命中了 ——
        `__getattr__` 压根不会被触发，于是 `${faker._call}` 能拿到可调用的
        方法、`${faker._locale}` 能读到当前 locale。
        `__getattribute__` 先于所有查找执行，才是唯一可靠的拦截点。

        内部代码要访问 `_locale` / `_call` 时走 `object.__getattribute__`
        绕过（见下方各方法），否则自己把自己锁死。
        """
        if name.startswith("_"):
            raise AttributeError(
                f"faker 的内部属性 {name!r} 不对模板开放"
            )
        return object.__getattribute__(self, name)

    def __init__(self, locale: str = DEFAULT_LOCALE) -> None:
        # 赋值走 __setattr__（不受上面的 __getattribute__ 拦截影响），原样即可
        self._locale = locale

    @property
    def locale(self) -> str:
        """当前 locale。

        ⚠️ 这个 property **必须保留**：Faker 实例上有个同名的 `locale`
        **方法**，一旦被 `__getattr__` 代理接管，这里返回的就会从 str 变成
        bound method，`${faker.locale}` 与所有依赖它的逻辑一起崩。
        property 走常规查找、优先于 `__getattr__`，所以天然安全。
        """
        return _loc(self)

    def _faker(self, locale: str) -> Faker:
        return _faker_for(locale)

    def __call__(self, locale: str = _FALLBACK_LOCALE) -> _FakerNamespace:
        """模板写法 `${faker("ja_JP").name()}` 的切换入口。"""
        return namespace_for(locale)

    def _call(self, method: str, *args, **kwargs):
        """调当前 locale 的 Faker 方法。

        三态处理（顺序不能换）：
        1. **该 locale 缺实现，但该语言有此概念** → 回退 en_US + 记 warning。
        2. **该语言无此概念** → 抛 ValueError 并说明哪些 locale 支持。
           绝不能静默回退：实测 `zipcode()` 在 zh_CN 下回退会给 `97005`
           （美国俄勒冈邮编），那是**错数据**而不是近似数据。
        3. locale 确实没这个方法 → 冒泡 AttributeError，由 __getattr__ 转成
           「方法不存在」。
        """
        faker = _faker_for(_loc(self))
        try:
            attr = getattr(faker, method)
        except AttributeError:
            attr = None

        if attr is None or not callable(attr):
            # **先问回退目标有没有** —— 两者都没有就是「方法不存在」，不该回退。
            # 顺序反了的话 `${faker.no_such_xyz()}`（打错字）会先打一条
            # 「回退 en」的 warning 再抛错，日志被拼写错误刷满（实测踩到）。
            fb = _faker_for(_FALLBACK_LOCALE)
            fb_attr = getattr(fb, method, None)
            if not callable(fb_attr):
                raise AttributeError(
                    f"faker 没有方法 {method}"
                    f"（{_loc(self)} 与回退 locale {_FALLBACK_LOCALE} 均无）"
                ) from None
            scope = _CONCEPT_SCOPED.get(method)
            if scope is not None and _loc(self) not in scope:
                raise ValueError(_concept_error(method, _loc(self))) from None
            logger.warning(
                "faker 方法 %s 在 locale %s 不可用，回退 %s",
                method, _loc(self), _FALLBACK_LOCALE,
            )
            return fb_attr(*args, **kwargs)
        return attr(*args, **kwargs)

    def __getattr__(self, name: str):
        """代理到 Faker 实例 —— 这是「放开到全集」的入口。

        Python 的属性查找顺序：`__getattr__` **只在常规查找失败后**才被调用，
        所以下面这些照旧优先、不会被 Faker 同名方法覆盖：
        - 本类定义的自研方法（`id_card_cn` / `uuid4` / `text` …）
        - `locale` property（⚠️ Faker 有个 `locale` **方法**，
          若被代理到会把这个 str 变成 bound method，直接崩）
        - `_call` / `_faker` 等下划线私有（下面显式拒掉）
        """
        # 下划线一律拒。沙箱那层会拦，但**这里也要拦**：
        # 沙箱的检查在 getattr **之后**才做，`__getattr__` 内部仍会被执行。
        if name.startswith("_"):
            raise AttributeError(name)
        if name in BLOCKED:
            raise AttributeError(
                f"faker.{name} 不可用于模板：{BLOCKED[name]}"
            )
        return _BoundMethod(self, name)

    # ----- Faker 原生代理（白名单） -----

    def name(self) -> str:
        return _call_(self, "name")

    def first_name(self) -> str:
        return _call_(self, "first_name")

    def last_name(self) -> str:
        return _call_(self, "last_name")

    def phone(self) -> str:
        return _call_(self, "phone_number")

    def phone_number(self) -> str:
        return self.phone()

    def email(self) -> str:
        return _call_(self, "email")

    def address(self) -> str:
        return _call_(self, "address")

    def city(self) -> str:
        return _call_(self, "city")

    def province(self) -> str:
        return _call_(self, "province")

    def company(self) -> str:
        return _call_(self, "company")

    def id_card(self) -> str:
        return _call_(self, "ssn")

    def bank_card(self) -> str:
        # Faker zh_CN 没有 bank_card；用 credit_card_number 替代
        return _call_(self, "credit_card_number")

    def ipv4(self) -> str:
        return _call_(self, "ipv4")

    def ipv6(self) -> str:
        return _call_(self, "ipv6")

    def user_agent(self) -> str:
        return _call_(self, "user_agent")

    def text(self, max_length: int = 100) -> str:
        # P1-3：钳制上界，防单模板分配 GB 级字符串烧 worker
        n = max(1, min(int(max_length or 100), 10000))
        return _call_(self, "text", max_nb_chars=n)

    def sentence(self) -> str:
        return _call_(self, "sentence")

    def paragraph(self) -> str:
        return _call_(self, "paragraph")

    # ----- 中文业务包（真校验位） -----

    def id_card_cn(self) -> str:
        """18 位身份证 GB11643：真校验码。"""
        area = random.choice(_ID_AREAS)
        year = random.randint(1950, 2005)
        month = random.randint(1, 12)
        day = random.randint(1, calendar.monthrange(year, month)[1])
        seq = f"{random.randint(0, 999):03d}"
        body = f"{area}{year:04d}{month:02d}{day:02d}{seq}"
        return body + _id_card_checksum(body)

    def bank_card_cn(self, length: int | None = None) -> str:
        """银联卡号：真实 BIN + Luhn 校验位，默认 16/19 位随机。"""
        if length is None:
            length = random.choice((16, 19))
        if length not in (16, 17, 18, 19):
            length = 19
        bin_code = random.choice(_BANK_BINS)
        rest = length - 1 - len(bin_code)
        body = bin_code + "".join(str(random.randint(0, 9)) for _ in range(rest))
        return body + _luhn_check_digit(body)

    def plate_cn(self) -> str:
        """车牌：燃油（7 位）/ 新能源（8 位，D/F 规则），去 I/O。"""
        head = random.choice(_PROVINCES) + random.choice(_PLATE_LETTERS)
        if random.random() < 0.3:
            tail = "".join(random.choice(_PLATE_ALNUM) for _ in range(5))
            mark = random.choice("DF")
            if random.random() < 0.5:
                return head + mark + tail
            return head + tail + mark
        return head + "".join(random.choice(_PLATE_ALNUM) for _ in range(5))

    def uscc(self) -> str:
        """统一社会信用代码 GB32100：18 位 + 真校验码。"""
        head = (
            random.choice("159Y")
            + random.choice("1239")
            + f"{random.randint(110000, 659999):06d}"
        )
        org = "".join(random.choice(_USCC_CHARS) for _ in range(9))
        body = head + org
        return body + _uscc_checksum(body)

    def mobile(self, operator: str | None = None) -> str:
        """手机号：三大运营商真实号段，可按运营商定向。"""
        if operator is None:
            pool = tuple(p for segs in _MOBILE_SEGMENTS.values() for p in segs)
        else:
            key = _MOBILE_ALIAS.get(operator, operator)
            pool = _MOBILE_SEGMENTS.get(key)
            if not pool:
                raise ValueError(
                    f"未知运营商 {operator!r}，可选：移动/联通/电信"
                )
            pool = tuple(pool)
        prefix = random.choice(pool)
        return prefix + "".join(str(random.randint(0, 9)) for _ in range(8))

    # ----- 通用基础补齐 -----

    def uuid4(self) -> str:
        return str(_uuid_mod.uuid4())

    def unix_timestamp(self) -> int:
        return int(time.time())

    def latitude(self) -> float:
        return random.uniform(-90.0, 90.0)

    def longitude(self) -> float:
        return random.uniform(-180.0, 180.0)

    def color_hex(self) -> str:
        return f"#{random.randint(0, 0xFFFFFF):06x}"

    def color_name(self) -> str:
        return random.choice(_COLOR_NAMES)

    def file_ext(self) -> str:
        return random.choice(_FILE_EXTS)

    def semver(self) -> str:
        return f"{random.randint(0, 9)}.{random.randint(0, 20)}.{random.randint(0, 50)}"

    def currency_code(self) -> str:
        return random.choice(_CURRENCIES)

    def language_tag(self) -> str:
        return random.choice(_LANG_TAGS)


_NS_CACHE: dict[str, _FakerNamespace] = {}


def namespace_for(locale: str | None) -> _FakerNamespace:
    """按 locale 取 namespace 单例。**非法值回退默认 + warning，不抛**。

    为什么不抛：DB 里一个脏值不该让整次 mock 请求 500。
    为什么记 warning：静默换语言等于用户以为看到的是日语，实际是中文。
    """
    loc = faker_locales.resolve(locale)
    ns = _NS_CACHE.get(loc.code)
    if ns is None:
        ns = _FakerNamespace(loc.code)
        _NS_CACHE[loc.code] = ns
    return ns


def supported_locales() -> tuple[FakerLocale, ...]:
    return faker_locales.ALL_LOCALES


def faker_namespace(locale: str | None = None) -> _FakerNamespace:
    """build_function_namespace 的入口。`locale` 为空则用默认（zh_CN）。"""
    return namespace_for(locale)


def faker_en_namespace() -> _FakerNamespace:
    """`${faker_en.*}` 的入口。

    ⚠️ 落到 `en`（中性英语）而**不是 `en_US`**：`en` 本身是合法 Faker locale，
    代表中性英语。让它落到 en_US 会让用户在不知情的情况下拿到美国格式的
    地址/电话/邮编。规则见 `faker_locales.by_short`。
    """
    return namespace_for(faker_locales.by_short("en").code)


_FAKER_NS = _FakerNamespace(DEFAULT_LOCALE)
