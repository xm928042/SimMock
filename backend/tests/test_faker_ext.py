"""任务A：fake 数据类型扩展（TDD 先行）。

覆盖：
- 多 locale：faker 默认 zh_CN，faker_en / faker("en_US") 切英文，
  方法×locale 缺失回退 en_US 并记 warning 日志
- 中文业务包：身份证 GB11643 / 银行卡 Luhn / 车牌 / 统一信用代码 GB32100 /
  手机号段——生成器输出用测试内独立实现的校验算法验证
- 通用基础：uuid4 / 时间戳 / 经纬度 / 颜色 / 文件扩展 / semver / 货币 / 语言 tag
"""

from __future__ import annotations

import logging
import re
import uuid

import pytest

from app.template.engine import render_text


# ---------- 测试内独立校验算法（不复用实现，保证"真算例"） ----------

_ID_W = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_MAP = "10X98765432"


def _id_card_valid(s: str) -> bool:
    if len(s) != 18:
        return False
    try:
        digits = [int(c) for c in s[:17]]
    except ValueError:
        return False
    return _ID_MAP[sum(d * w for d, w in zip(digits, _ID_W)) % 11] == s[17].upper()


def _luhn_valid(s: str) -> bool:
    if not s.isdigit() or len(s) < 13:
        return False
    ds = [int(c) for c in s]
    check, body = ds[-1], ds[-2::-1]
    total = 0
    for i, d in enumerate(body):
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (10 - total % 10) % 10 == check


_USCC_CHARS = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_W = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]


def _uscc_valid(s: str) -> bool:
    if len(s) != 18 or any(c not in _USCC_CHARS for c in s):
        return False
    total = sum(_USCC_CHARS.index(c) * w for c, w in zip(s[:17], _USCC_W))
    return _USCC_CHARS[(31 - total % 31) % 31] == s[17]


# ---------- 已知真值向量 ----------

KNOWN_ID = "11010519491231002X"  # 经典示例号（手算校验位 X 已验证）
KNOWN_LUHN = "4532015112830366"  # 标准测试卡号（Luhn 有效）
# 公开真实统一信用代码（外部锚定：腾讯 / 百度，校验位经实现独立验算通过）
KNOWN_USCC = ("91440300708461136T", "91110000802100433B")


def test_known_vectors_self_check():
    """测试内的校验算法自身必须先过已知真值，否则后续断言无意义。"""
    assert _id_card_valid(KNOWN_ID)
    assert _luhn_valid(KNOWN_LUHN)
    for code in KNOWN_USCC:
        assert _uscc_valid(code), code


# ---------- 多 locale ----------


def test_faker_default_zh():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    assert ns.locale == "zh_CN"
    assert isinstance(ns.name(), str) and ns.name()


def test_faker_en_namespace():
    from app.template.functions import faker_fns

    en = faker_fns.faker_en_namespace()
    # ⚠️ 断言 `en` 而**不是** `en_US`：短标记优先选无地区后缀的那个
    # （`en` 是合法 locale，代表中性英语）。落到 en_US 会让用户在不知情的
    # 情况下拿到美国格式的地址/电话/邮编。规则见 faker_locales.by_short。
    assert en.locale == "en"
    assert isinstance(en.name(), str) and en.name()


def test_faker_callable_locale_switch():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    en = ns("en_US")
    assert en.locale == "en_US"
    assert isinstance(en.name(), str) and en.name()


def test_template_renders_both_locales():
    from app.template.functions import build_function_namespace

    ctx = build_function_namespace()
    assert "faker_en" in ctx
    zh = render_text("${faker.name()}", ctx)
    en = render_text("${faker_en.name()}", ctx)
    en2 = render_text('${faker("en_US").name()}', ctx)
    assert zh and en and en2


def test_locale_fallback_logs_warning(caplog):
    """zh_CN 缺方法 → 回退 en + warning 日志。

    用**真实**的 zh_CN/en 差异（`basic_phone_number`）而不是 monkeypatch：
    namespace 现在用 `__getattribute__` 挡掉了 `_faker` 这类私有 API，
    monkeypatch 路线走不通（实测 AttributeError）。
    顺带钉住「回退目标不是 zh_CN 自己」—— 默认语言就是 zh_CN，
    回退目标若也是它，回退机制对默认语言会**完全失效**。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    assert ns.locale == "zh_CN"
    # 前置：zh_CN 确实没有、en 确实有（否则本用例测不到回退路径）
    assert not hasattr(faker_fns._faker_for("zh_CN"), "basic_phone_number")
    assert hasattr(faker_fns._faker_for("en"), "basic_phone_number")

    with caplog.at_level(logging.WARNING, logger="app.template.functions.faker_fns"):
        val = ns.basic_phone_number()
    assert isinstance(val, str) and val
    assert any("回退" in r.message or "fallback" in r.message.lower() for r in caplog.records)


def test_unknown_method_does_not_log_fallback(caplog):
    """拼错方法名 → 直接报「没有此方法」，**且不打回退日志**。

    顺序反了的话每个拼写错误都会产生一条 warning，日志被噪声刷满
    （实测踩到：先 warning 再抛错）。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    with caplog.at_level(logging.WARNING, logger="app.template.functions.faker_fns"):
        with pytest.raises(AttributeError):
            ns.definitely_not_a_faker_method()
    assert not any("回退" in r.message for r in caplog.records), caplog.records


def test_concept_scoped_method_raises_actionable_error():
    """「该语言无此概念」→ 报可执行错误，而不是回退给错国家的数据。

    这是本轮改造的核心修正：原实现对 zh_CN 调 `military_apo()` 会静默
    回退 en，给出 `APO AE 12345` —— 那是美国军邮，对中文业务是错数据。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    with pytest.raises(ValueError) as ei:
        ns.military_apo()
    assert "en_US" in str(ei.value), "话术必须给出可用的 locale"


def test_blacklist_blocks_state_mutating_members():
    """黑名单必须挡住能**永久破坏进程状态**的成员。

    ⚠️ 这不是顺手加的保险：实测 jinja2 的安全检查在 `getattr()` **之后**
    才做（沙箱只拦下划线属性），所以 `__getattr__` 代理出去的 289 个方法
    全部对模板开放 —— 黑名单是唯一防线。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    for name in ("set_formatter", "add_provider", "seed_instance", "seed_locale",
                 "providers", "factories", "random"):
        with pytest.raises(AttributeError):
            getattr(ns, name)


def test_underscore_attributes_are_not_reachable():
    """下划线属性不可达 —— 包括 `_call` / `_locale` 这种**真实存在**的。

    ⚠️ 只有 `__getattr__` 拦不住：它只在常规查找失败后触发，而 `_locale`
    是实例属性、`_call` 是类方法，常规查找就命中 → `__getattr__` 压根不执行。
    必须靠 `__getattribute__`。这个洞是实测出来的（第一版只写 `__getattr__`，
    探针打出 `_call -> 放行`）。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    for name in ("_call", "_faker", "_locale", "__class__"):
        with pytest.raises(AttributeError):
            getattr(ns, name)


def test_locale_property_is_not_proxied_to_faker():
    """`locale` 必须仍是 str。

    ⚠️ Faker 实例上有个同名的 `locale` **方法**，一旦被 `__getattr__` 接管，
    返回值会从 str 变成 bound method，依赖它的逻辑一起崩。
    property 走常规查找、优先于 `__getattr__`，天然安全 —— 但要有测试钉住。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    assert isinstance(ns.locale, str)
    assert ns.locale == "zh_CN"


def test_explicit_locale_switch_supports_all_locales():
    """`${faker("<locale>")}` 对全部 locale 都能出本地格式姓名。"""
    from app.template import faker_locales
    from app.template.functions import faker_fns

    for loc in faker_locales.ALL_LOCALES:
        ns = faker_fns.namespace_for(loc.code)
        assert ns.locale == loc.code
        got = ns.name()
        assert isinstance(got, str) and got.strip(), f"{loc.code} 没出姓名"


def test_illegal_project_locale_falls_back_without_raising():
    """DB 里的脏值不能让请求 500 —— 回退默认。"""
    from app.template.functions import faker_fns

    ns = faker_fns.namespace_for("zz_ZZ")
    assert ns.locale == "zh_CN"
    assert ns.name()


def test_self_implemented_methods_not_overridden_by_faker():
    """自研中文业务包不能被 Faker 同名方法覆盖。

    这些是真校验位实现（GB11643 身份证 / Luhn 银行卡 / GB32100 统一信用代码），
    比 Faker 原生准。`__getattr__` 只在常规查找失败时触发，所以类里定义的
    方法天然优先 —— 但这条不变量很脆（改个名字就失效），要有测试钉住。
    """
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    assert len(ns.id_card_cn()) == 18
    assert 16 <= len(ns.bank_card_cn()) <= 19
    assert len(ns.plate_cn()) in (7, 8)
    assert len(ns.uscc()) == 18
    assert ns.mobile().startswith("1") and len(ns.mobile()) == 11
    assert len(ns.text(30)) <= 40      # 自研 text 不是 Faker 的 text


# ---------- 中文业务包 ----------


def test_id_card_cn_checksum():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    assert _id_card_valid(ns.id_card_cn())
    for _ in range(50):
        v = ns.id_card_cn()
        assert re.fullmatch(r"\d{17}[\dX]", v), v
        assert _id_card_valid(v)


def test_bank_card_cn_luhn():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    for _ in range(50):
        v = ns.bank_card_cn()
        assert 16 <= len(v) <= 19 and v.isdigit(), v
        assert _luhn_valid(v)


_FUEL = re.compile(r"^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][A-HJ-NP-Z0-9]{5}$")
_NEV = re.compile(
    r"^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z]([DF][A-HJ-NP-Z0-9]{5}|[A-HJ-NP-Z0-9]{5}[DF])$"
)


def test_plate_cn_rules():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    seen_fuel = seen_nev = False
    for _ in range(300):
        v = ns.plate_cn()
        if _FUEL.match(v):
            seen_fuel = True
        elif _NEV.match(v):
            seen_nev = True
        else:
            pytest.fail(f"车牌规则不匹配: {v}")
        assert "I" not in v and "O" not in v
    assert seen_fuel and seen_nev


def test_uscc_checksum():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    for _ in range(50):
        v = ns.uscc()
        assert len(v) == 18, v
        assert _uscc_valid(v), v


_MOBILE_PREFIX = {
    "移动": {"134", "135", "136", "137", "138", "139", "147", "150", "151", "152",
             "157", "158", "159", "172", "178", "182", "183", "184", "187", "188",
             "195", "197", "198"},
    "联通": {"130", "131", "132", "145", "155", "156", "166", "175", "176",
             "185", "186", "196"},
    "电信": {"133", "149", "153", "173", "174", "177", "180", "181", "189",
             "191", "193", "199"},
}
_ALL_PREFIX = set().union(*_MOBILE_PREFIX.values())


def test_mobile_cn_segments():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    for _ in range(50):
        v = ns.mobile()
        assert re.fullmatch(r"1\d{10}", v), v
        assert v[:3] in _ALL_PREFIX, v
    for op, prefixes in _MOBILE_PREFIX.items():
        for _ in range(10):
            v = ns.mobile(op)
            assert v[:3] in prefixes, (op, v)


# ---------- 通用基础补齐 ----------


def test_generic_basics():
    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace()
    uuid.UUID(ns.uuid4())  # 非法则抛
    ts = ns.unix_timestamp()
    assert isinstance(ts, int) and 1_000_000_000 <= ts <= 9_999_999_999
    assert -90.0 <= ns.latitude() <= 90.0
    assert -180.0 <= ns.longitude() <= 180.0
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", ns.color_hex())
    assert isinstance(ns.color_name(), str) and ns.color_name()
    ext = ns.file_ext()
    assert re.fullmatch(r"[a-z0-9]{1,5}", ext), ext
    assert re.fullmatch(r"\d+\.\d+\.\d+", ns.semver())
    assert ns.currency_code() in {"CNY", "USD", "EUR", "JPY", "GBP", "HKD"}
    assert re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", ns.language_tag())
