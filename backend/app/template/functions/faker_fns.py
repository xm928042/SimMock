"""Faker 函数封装：多 locale + 中文业务包 + 通用基础。

模板用法：
- `${faker.name()}`            默认 zh_CN
- `${faker_en.name()}`         英文
- `${faker("en_US").name()}`   可调用切换 locale

方法×locale 不可用时回退 en_US 并记 warning 日志。
身份证 / 银行卡 / 车牌 / 统一信用代码均为真校验位算法实现，
与 Faker 原生 provider 互补（Faker zh_CN 没有可用的 bank_card，
ssn 生成的身份证也无真校验保证）。
"""

from __future__ import annotations

import calendar
import logging
import random
import time
import uuid as _uuid_mod

from faker import Faker

logger = logging.getLogger(__name__)

SUPPORTED_LOCALES = ("zh_CN", "en_US")
_FALLBACK_LOCALE = "en_US"

# 实例池：locale → Faker 单例，模板调用共享，速度快
_FAKERS: dict[str, Faker] = {loc: Faker(loc) for loc in SUPPORTED_LOCALES}


def _faker_for(locale: str) -> Faker:
    return _FAKERS[locale]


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


class _FakerNamespace:
    """暴露给模板的 Faker 接口（按 locale 实例化）。

    Faker 原生方法走白名单代理；中文业务包与通用基础是自研实现，
    与 locale 无关。沙箱只允许访问非下划线属性/调用，`_call` 等
    内部方法以下划线开头，模板侧不可见。
    """

    def __init__(self, locale: str = "zh_CN") -> None:
        self._locale = locale

    @property
    def locale(self) -> str:
        return self._locale

    def _faker(self, locale: str) -> Faker:
        return _FAKERS[locale]

    def __call__(self, locale: str = _FALLBACK_LOCALE) -> _FakerNamespace:
        """模板写法 `${faker("en_US").name()}` 的切换入口。"""
        if locale not in _FAKERS:
            logger.warning("faker locale %s 不支持，回退 %s", locale, _FALLBACK_LOCALE)
            locale = _FALLBACK_LOCALE
        return _NS_CACHE[locale]

    def _call(self, method: str, *args, **kwargs):
        """调当前 locale 的 Faker 方法；缺失则回退 en_US + 记日志。"""
        faker = _FAKERS[self._locale]
        try:
            return getattr(faker, method)(*args, **kwargs)
        except AttributeError:
            if self._locale == _FALLBACK_LOCALE:
                raise
            logger.warning(
                "faker 方法 %s 在 locale %s 不可用，回退 %s",
                method, self._locale, _FALLBACK_LOCALE,
            )
            return getattr(_FAKERS[_FALLBACK_LOCALE], method)(*args, **kwargs)

    # ----- Faker 原生代理（白名单） -----

    def name(self) -> str:
        return self._call("name")

    def first_name(self) -> str:
        return self._call("first_name")

    def last_name(self) -> str:
        return self._call("last_name")

    def phone(self) -> str:
        return self._call("phone_number")

    def phone_number(self) -> str:
        return self.phone()

    def email(self) -> str:
        return self._call("email")

    def address(self) -> str:
        return self._call("address")

    def city(self) -> str:
        return self._call("city")

    def province(self) -> str:
        return self._call("province")

    def company(self) -> str:
        return self._call("company")

    def id_card(self) -> str:
        return self._call("ssn")

    def bank_card(self) -> str:
        # Faker zh_CN 没有 bank_card；用 credit_card_number 替代
        return self._call("credit_card_number")

    def ipv4(self) -> str:
        return self._call("ipv4")

    def ipv6(self) -> str:
        return self._call("ipv6")

    def user_agent(self) -> str:
        return self._call("user_agent")

    def text(self, max_length: int = 100) -> str:
        # P1-3：钳制上界，防单模板分配 GB 级字符串烧 worker
        n = max(1, min(int(max_length or 100), 10000))
        return self._call("text", max_nb_chars=n)

    def sentence(self) -> str:
        return self._call("sentence")

    def paragraph(self) -> str:
        return self._call("paragraph")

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


_NS_CACHE: dict[str, _FakerNamespace] = {
    loc: _FakerNamespace(loc) for loc in SUPPORTED_LOCALES
}


def faker_namespace() -> _FakerNamespace:
    """build_function_namespace 的入口：默认 zh_CN 单例。"""
    return _NS_CACHE["zh_CN"]


def faker_en_namespace() -> _FakerNamespace:
    """英文 namespace 单例，供 `${faker_en.*}` 使用。"""
    return _NS_CACHE["en_US"]


_FAKER_NS = _NS_CACHE["zh_CN"]
