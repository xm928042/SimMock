"""faker 函数库的中文说明数据。

`manual.py` 用本模块生成函数库面板（`/template/functions`）里 faker 分类的
条目，以及手册里的「可用语言」表。

## 为什么单独拆一个模块

faker 的暴露面是 **Faker 全集**（实测 263 个上游方法 + 33 个自研方法），
逐条手写元数据有两个必然踩的坑：

1. **必然漂移**：Faker 升个版本加/删方法，手写清单就悄悄过期。
2. **签名必然写错**：296 个方法的参数名/默认值逐个手抄，出错率远高于
   随机内置函数（后者只有 40 来个，且改动有人盯）。

所以本模块只手写**机器推不出来的那一半**——中文名与补充说明；
签名、示例、方法全集都**从真实的 Faker 实例反射出来**，与实现同源。
`test_faker_doc.py` 守着「面板里每一条都能真调」和「实现有的都在面板里」。

## 与实现的关系

- 方法全集 = `faker_fns.FakerNamespace` 的 `__getattr__` 代理目标 ∩ 非黑名单
- 语言清单 = `faker_locales.ALL_LOCALES`（93 条，代码列表从 Faker 派生）
- 黑名单 `faker_fns.BLOCKED` 里的方法**故意不进面板**（模板里也调不到，
  文档教一个调不通的写法比不教更糟）
"""

from __future__ import annotations

import inspect
from typing import Any

from app.template import faker_locales
from app.template.faker_doc_en import DEP_NOTE_EN, LABELS_EN, NOTES_EN
from app.template.functions import faker_fns

# ---------------------------------------------------------------------------
# 1. 中文名：方法名 → 一句话说明
# ---------------------------------------------------------------------------
#
# 这是本模块唯一必须手写的东西。缺失的方法在 `_missing_label()` 里降级成
# 「faker 的 xxx 方法」，`test_faker_doc.py` 会把缺项列出来促使补齐。

# 2026-10-16：`locales` / `unique` 的条目已删 —— 它们现在在 `faker_fns.BLOCKED` 里
# （见那边的 `_UNREACHABLE`：文档隐藏的名字必须**真的调不到**，`unique` 是持有裸
# Faker 实例的代理、`locales` 是内部语言表）。`_public_methods()` 会跳过 BLOCKED，
# 所以留着这些标签就是死数据 —— `test_labels_table_has_no_stale_entries` 会当场抓到。
_LABELS: dict[str, str] = {
    # ---------------- 自研：中文业务增强（模板里最常用，排最前）----------------
    "name": "随机姓名",
    "first_name": "随机名（不含姓）",
    "last_name": "随机姓",
    "phone": "随机电话（phone_number 的别名）",
    "phone_number": "随机电话号码",
    "mobile": "随机中国大陆手机号，可指定运营商",
    "address": "随机中文详细地址",
    "city": "随机中文城市名",
    "province": "随机中文省份名",
    "company": "随机中文公司名",
    "id_card": "随机中国大陆身份证号",
    "id_card_cn": "随机中国大陆身份证号（带 GB11643 校验位）",
    "bank_card": "随机银行卡号",
    "bank_card_cn": "随机中国大陆银行卡号（带 Luhn 校验位）",
    "plate_cn": "随机中国大陆车牌号",
    "uscc": "随机统一社会信用代码（18 位，带校验位）",
    "email": "随机邮箱",
    "ipv4": "随机 IPv4 地址",
    "ipv6": "随机 IPv6 地址",
    "user_agent": "随机浏览器 User-Agent",
    "text": "随机文本段落，可指定最大字符数",
    "sentence": "随机一句话",
    "paragraph": "随机一段话",
    "uuid4": "随机 UUID v4",
    "unix_timestamp": "当前 Unix 秒级时间戳",
    "latitude": "随机纬度",
    "longitude": "随机经度",
    "color_hex": "随机颜色十六进制值",
    "color_name": "随机颜色名",
    "file_ext": "随机文件扩展名（不含点）",
    "semver": "随机语义化版本号",
    "currency_code": "随机 ISO 4217 货币代码",
    "language_tag": "随机 BCP 47 语言标签",
    # ⚠️ `locale` 不在这里：它是「当前语言」属性而非造数据的函数，
    # 已由 faker_locale_entries() 单独出条目（否则两处同名撞 Vue 的 :key）。
    # ---------------- 人物 ----------------
    "name_female": "随机女性姓名",
    "name_male": "随机男性姓名",
    "name_nonbinary": "随机中性姓名",
    "first_name_female": "随机女性名",
    "first_name_male": "随机男性名",
    "first_name_nonbinary": "随机中性名",
    "last_name_female": "随机女性姓",
    "last_name_male": "随机男性姓",
    "last_name_nonbinary": "随机中性姓",
    "prefix": "随机称谓前缀（Mr./Dr. 等）",
    "prefix_female": "随机女性称谓前缀",
    "prefix_male": "随机男性称谓前缀",
    "prefix_nonbinary": "随机中性称谓前缀",
    "suffix": "随机称谓后缀（Jr./III 等）",
    "suffix_female": "随机女性称谓后缀",
    "suffix_male": "随机男性称谓后缀",
    "suffix_nonbinary": "随机中性称谓后缀",
    "job": "随机职业",
    "profile": "随机完整档案（dict）",
    "simple_profile": "随机精简档案（dict）",
    # ---------------- 地址与地理 ----------------
    "administrative_unit": "随机一级行政区",
    "building_number": "随机门牌号",
    "city_prefix": "随机城市前缀（North/South 等）",
    "city_suffix": "随机城市后缀（town/ville 等）",
    "country": "随机国家名",
    "current_country": "当前语言所属的国家名",
    "country_code": "随机国家二字码",
    "current_country_code": "当前语言所属的国家二字码",
    "country_calling_code": "随机国际电话区号",
    "postcode": "随机邮政编码",
    "postalcode": "随机邮政编码（美式拼写）",
    "zipcode": "随机邮编（美式 ZIP 写法）",
    "zipcode_plus4": "随机 ZIP+4 邮编（仅美国）",
    "postalcode_plus4": "随机 ZIP+4 邮编（仅美国）",
    "zipcode_in_state": "按州返回的随机 ZIP（仅美国）",
    "postalcode_in_state": "按州返回的随机邮编（仅美国）",
    "postcode_in_state": "按州返回的随机邮编（仅美国）",
    "state": "随机州/省名",
    "state_abbr": "随机州/省缩写",
    "street_address": "随机街道地址",
    "street_name": "随机街道名",
    "street_suffix": "随机街道后缀",
    "secondary_address": "随机公寓/套房号",
    "license_plate": "随机车牌号（按语言本地化）",
    "coordinate": "随机坐标元组",
    "latlng": "随机经纬度元组",
    "local_latlng": "本地随机经纬度元组",
    "location_on_land": "随机陆地点坐标",
    # ---------------- 联系方式 ----------------
    "basic_phone_number": "随机基础电话号码（不带格式修饰）",
    "msisdn": "随机 MSISDN（移动台国际号码）",
    # ---------------- 网络与账号 ----------------
    "ascii_company_email": "随机 ASCII 公司邮箱",
    "ascii_email": "随机 ASCII 邮箱",
    "ascii_free_email": "随机 ASCII 免费邮箱",
    "ascii_safe_email": "随机 ASCII 保守邮箱（不插中间名）",
    "company_email": "随机公司邮箱",
    "free_email": "随机免费邮箱",
    "safe_email": "随机保守邮箱（不插中间名）",
    "free_email_domain": "随机免费邮箱域名",
    "domain_name": "随机域名",
    "domain_word": "随机域名主体词",
    "safe_domain_name": "随机保守域名",
    "hostname": "随机主机名",
    "url": "随机 URL",
    "uri": "随机 URI",
    "uri_extension": "随机 URI 扩展名",
    "uri_page": "随机 URI 页码片段",
    "uri_path": "随机 URI 路径",
    "tld": "随机顶级域名",
    "user_name": "随机用户名",
    "slug": "随机 slug（URL 友好串）",
    "mac_address": "随机 MAC 地址",
    "ipv4_network_class": "随机 IPv4 网络类别",
    "ipv4_private": "随机私有网段 IPv4（10./192.168. 等）",
    "ipv4_public": "随机公网 IPv4",
    "http_method": "随机 HTTP 方法",
    "http_status_code": "随机 HTTP 状态码",
    "mime_type": "随机 MIME 类型",
    "iana_id": "随机 IANA 编号",
    "ripe_id": "随机 RIPE 网络编号",
    "nic_handle": "随机 NIC 句柄",
    "nic_handles": "随机 NIC 句柄列表",
    "password": "随机密码",
    # ---------------- 支付与商务 ----------------
    "bank_country": "随机银行所在国家代码",
    "bban": "随机 BBAN（基本银行账号）",
    "iban": "随机 IBAN",
    "swift": "随机 SWIFT/BIC 代码",
    "swift8": "随机 8 位 SWIFT 代码",
    "swift11": "随机 11 位 SWIFT 代码",
    "credit_card_expire": "随机信用卡到期时间",
    "credit_card_full": "随机完整卡号（含有效期与 CVV）",
    "credit_card_number": "随机信用卡号",
    "credit_card_provider": "随机信用卡品牌",
    "credit_card_security_code": "随机 CVV",
    "currency": "随机货币代码",
    "currency_name": "随机货币名",
    "currency_symbol": "随机货币符号",
    "pricetag": "随机价格标签",
    "company_suffix": "随机公司后缀（Inc./Ltd. 等）",
    "catch_phrase": "随机企业口号",
    "aba": "随机美国银行账号",
    # ---------------- 条码与识别码 ----------------
    "ean": "随机 EAN 条码",
    "ean8": "随机 8 位 EAN 条码",
    "ean13": "随机 13 位 EAN 条码",
    "localized_ean": "按语言本地化的 EAN 条码",
    "localized_ean8": "按语言本地化的 8 位 EAN 条码",
    "localized_ean13": "按语言本地化的 13 位 EAN 条码",
    "isbn10": "随机 ISBN-10",
    "isbn13": "随机 ISBN-13",
    "upc_a": "随机 UPC-A 条码",
    "upc_e": "随机 UPC-E 条码",
    "sbn9": "随机 SBN-9 图书号",
    "vin": "随机车辆识别代号",
    "ein": "随机美国雇主识别号（EIN）",
    "itin": "随机美国纳税人识别号（ITIN）",
    "ssn": "随机美国社会安全号",
    "invalid_ssn": "随机无效美国社会安全号（用于测校验逻辑）",
    "passport_dates": "随机护照签发/到期日期区间",
    "passport_dob": "随机护照上的出生日期",
    "passport_full": "随机完整护照记录（dict）",
    "passport_gender": "随机护照性别标记",
    "passport_number": "随机护照号",
    "passport_owner": "随机护照持有人姓名",
    "military_apo": "随机美军 APO 地址",
    "military_dpo": "随机美军 DPO 地址",
    "military_ship": "随机军舰地址",
    "military_state": "随机美军州代码",
    "psv": "随机冰岛个人身份号码",
    # ---------------- 时间与日期 ----------------
    "am_pm": "随机 AM/PM",
    "century": "随机世纪",
    "date": "随机日期",
    "date_between": "指定起止日期之间的随机日期",
    "date_between_dates": "两个日期之间的随机日期",
    "date_object": "随机 date 对象",
    "date_of_birth": "随机出生日期（默认 18–80 岁）",
    "date_this_century": "本世纪内的随机日期",
    "date_this_decade": "本十年内的随机日期",
    "date_this_month": "本月内的随机日期",
    "date_this_year": "本年内的随机日期",
    "date_time": "随机 datetime",
    "date_time_ad": "公元后的随机 datetime",
    "date_time_between": "指定起止之间的随机 datetime",
    "date_time_between_dates": "两个时刻之间的随机 datetime",
    "date_time_this_century": "本世纪内的随机 datetime",
    "date_time_this_decade": "本十年内的随机 datetime",
    "date_time_this_month": "本月内的随机 datetime",
    "date_time_this_year": "本年内的随机 datetime",
    "day_of_month": "随机几号",
    "day_of_week": "随机星期几",
    "future_date": "未来某天",
    "future_datetime": "未来某时刻",
    "past_date": "过去某天",
    "past_datetime": "过去某时刻",
    "iso8601": "随机 ISO-8601 时间串",
    "month": "随机月份数字",
    "month_name": "随机月份名",
    "time": "随机时间（字符串）",
    "time_delta": "随机时间间隔（timedelta）",
    "time_object": "随机 time 对象",
    "time_series": "随机时间序列",
    "timezone": "随机时区",
    "unix_time": "随机 Unix 时间（datetime）",
    "year": "随机年份",
    # ---------------- 文本与占位符 ----------------
    "bothify": "按模板生成随机串（# 换数字，? 换字母）",
    "hexify": "按模板生成随机十六进制串",
    "lexify": "按模板生成随机字母串",
    "numerify": "按模板生成随机数字串",
    "md5": "随机内容的 MD5 十六进制摘要",
    "sha1": "随机内容的 SHA1 十六进制摘要",
    "sha256": "随机内容的 SHA256 十六进制摘要",
    "sentences": "随机若干句话",
    "paragraphs": "随机若干段话",
    "texts": "随机若干段文本",
    "word": "随机一个单词",
    "words": "随机若干个单词",
    "get_words_list": "按词性返回词表",
    "emoji": "随机 emoji",
    "language_code": "随机 ISO 639-1 语言代码",
    "language_name": "随机语言名",
    # ---------------- 数据格式 ----------------
    "binary": "随机 0/1 串",
    "boolean": "随机布尔值",
    "null_boolean": "随机 True/False/None",
    "csv": "随机 CSV 文本",
    "tsv": "随机 TSV 文本",
    "dsv": "随机自定义分隔符文本",
    "fixed_width": "随机定宽文本",
    "json": "随机 JSON 文本",
    "json_bytes": "随机 JSON 字节串",
    "xml": "随机 XML 文本",
    "pystr_format": "格式化随机字符串",
    "pybool": "随机 Python 布尔值",
    "pydecimal": "随机 Decimal",
    "pydict": "随机 dict",
    "pyfloat": "随机 float",
    "pyint": "随机 int",
    "pyiterable": "随机可迭代对象",
    "pylist": "随机 list",
    "pyobject": "随机对象（可能为 None）",
    "pyset": "随机 set",
    "pystr": "随机 str",
    "pystruct": "随机命名元组",
    "pytimezone": "随机时区对象",
    "pytuple": "随机 tuple",
    # ---------------- 颜色 ----------------
    "color": "随机颜色名",
    "color_hsl": "随机 HSL 颜色",
    "color_hsv": "随机 HSV 颜色",
    "color_rgb": "随机 RGB 颜色",
    "color_rgb_float": "随机 RGB 浮点颜色",
    "hex_color": "随机十六进制颜色",
    "rgb_color": "随机 RGB 颜色字符串",
    "rgb_css_color": "随机 CSS 颜色",
    "safe_color_name": "随机保守颜色名",
    "safe_hex_color": "随机保守十六进制颜色",
    # ---------------- 平台与设备 ----------------
    "android_platform_token": "随机 Android 平台令牌",
    "ios_platform_token": "随机 iOS 平台令牌",
    "linux_platform_token": "随机 Linux 平台令牌",
    "mac_platform_token": "随机 macOS 平台令牌",
    "windows_platform_token": "随机 Windows 平台令牌",
    "chrome": "随机 Chrome 版本",
    "firefox": "随机 Firefox 版本",
    "safari": "随机 Safari 版本",
    "opera": "随机 Opera 版本",
    "internet_explorer": "随机 IE 版本",
    "linux_processor": "随机 Linux 处理器名",
    "mac_processor": "随机 Mac 处理器名",
    "port_number": "随机端口号",
    "unix_device": "随机 Unix 设备名",
    "unix_partition": "随机 Unix 分区名",
    # ---------------- Faker 自带的随机工具 ----------------
    "random_digit": "随机单个数字（0–9）",
    "random_digit_above_two": "随机 2–9 的数字",
    "random_digit_not_null": "随机 1–9 的数字",
    "random_digit_not_null_or_empty": "随机空串或 1–9 的数字",
    "random_digit_or_empty": "随机空串或 0–9 的数字",
    "random_element": "从给定序列随机取一个元素",
    "random_elements": "从给定序列取若干个元素（list）",
    "random_choices": "按权重随机取若干个元素",
    "random_letter": "随机单个字母",
    "random_letters": "随机若干个字母",
    "random_lowercase_letter": "随机小写字母",
    "random_uppercase_letter": "随机大写字母",
    "random_number": "随机数字（含小数）",
    "random_int": "随机整数",
    "random_sample": "不重复随机取样",
    "randomize_nb_elements": "随机打乱并截断元素",
    # ---------------- 其他 ----------------
    "cryptocurrency": "随机加密货币",
    "cryptocurrency_code": "随机加密货币代码",
    "cryptocurrency_name": "随机加密货币名",
    "dga": "随机恶意软件域名（用于验证你的拦截逻辑）",
    "file_extension": "随机文件扩展名（含点）",
    "file_name": "随机文件名",
    "file_path": "随机文件路径",
    "image": "随机占位图片（base64 data URI）",
    "image_url": "随机图片 URL",
    "bs": "随机 Base64 串",
    "tar": "随机 tar 压缩包（bytes）",
    "zip": "随机 zip 压缩包（bytes）",
}

# ---------------------------------------------------------------------------
# 2. 补充说明：只写「不写会踩坑」的那些
# ---------------------------------------------------------------------------

_NOTES: dict[str, str] = {
    "text": "字符数下限 5（Faker 原生限制），上限自动钳到 10000 防止单个模板撑爆内存。",
    "sentence": "自研版走 Faker 基础 provider，短句更贴近中文语感。",
    "paragraph": "自研版走 Faker 基础 provider。",
    "id_card": "等价于 id_card_cn()，保留是为了兼容旧模板。",
    "id_card_cn": "校验位按 GB11643 真实计算，不是随机 18 位数字。",
    "bank_card_cn": "校验位按 Luhn 真实计算。",
    "uscc": "校验位按 GB32100 真实计算。",
    "mobile": "operator 可传 'mobile'/'unicom'/'telecom'；不传则随机。",
    "phone_number": "自研版默认给出符合 locale 的号码；Faker 原生的 phone_number 已由它接管。",
    "ipv4": "自研版保证不与 ipv4_private() 冲突。",
    "uuid4": "与内置 uuid_v4() 等价，独立名只是模板里读起来更顺。",
    "md5": "与内置 md5() 等价；模板里直接写 ${md5(...)} 更短。",
    "sha1": "与内置 sha1() 等价。",
    "sha256": "与内置 sha256() 等价。",
    "email": "自研版；Faker 原生另有 ascii_email/free_email 等变体。",
    "texts": "参数为 text_count。",
    "sentences": "参数为 sentence_count。",
    "paragraphs": "参数为 paragraph_count。",
    "words": "参数 nb 为词数。",
    "random_element": "Faker 自带的随机抽取，与内置 random_choice() 等价。",
    "random_choices": "Faker 自带的按权重抽取，与内置 random_weighted() 等价。",
    "random_sample": "Faker 自带的不重复抽取，与内置 random_sample() 等价。",
    "random_int": "Faker 自带的随机整数，与内置 random_int() 等价。",
    "random_number": "Faker 自带的随机数字（含小数）。",
    "random_letters": "参数 letter_count 为字母个数。",
    "dga": "生成的是恶意软件域名样本，用于验证你的拦截逻辑。",
    "profile": "返回 dict，JSON 响应模板里可直接引用其中的键。",
    "passport_full": "返回 dict。",
    "color_rgb": "返回 RGBColor 对象，模板里会渲染成字符串。",
    "word": "单词表来自 locale 自带的 provider。",
    "state": "只有带本地行政区划实现的语言可用（如 de_DE/it_IT/pt_BR），中文与日文下会直接报错而不是给你一个美国州名。",
    "state_abbr": "同上，仅部分语言有本地实现。",
    "ein": "美国税号，仅美国可用。",
    "itin": "美国纳税人识别号，仅美国可用。",
    "invalid_ssn": "故意造出的无效 SSN，仅美国可用。",
    "military_apo": "美军 APO/FPO 地址格式，仅美国可用。",
    "military_dpo": "美军 DPO 地址格式，仅美国可用。",
    "military_ship": "军舰地址格式，仅美国可用。",
    "military_state": "美军州代码，仅美国可用。",
    "zipcode": "35 个语言有本地邮编格式（ja_JP 给 655-1009 这类）；中文下会回退到美国邮编，需要本地邮编请用 postcode()。",
    "postalcode": "有本地实现时按本地格式给；中文下回退到美国邮编。",
    "postcode": "通用邮编，中文下有本地实现。",
    "ssn": "美国社会安全号；中文场景要身份证请用 id_card_cn()。",
}

# ---------------------------------------------------------------------------
# 3. 示例覆盖
# ---------------------------------------------------------------------------
#
# 默认示例是 `${faker.<方法>()}`，只有下面这些需要单独写：
# - 美国专有方法：默认语言（中文）下调不通，示例必须显式切语言
# - `unique` / `optional`：**从来不是模板可达的代理**（2026-10-16 对抗验证实测：
#   `_BoundMethod` 从不暴露代理对象的属性，`${faker.unique()}` / `${faker.unique.name()}`
#   在两个版本上都报错）。原来这里写的「得写成 `faker.unique.name()`」是**错的**，已删。

_EXAMPLES: dict[str, str] = {
    "ein": '${faker("en_US").ein()}',
    "itin": '${faker("en_US").itin()}',
    "invalid_ssn": '${faker("en_US").invalid_ssn()}',
    "military_apo": '${faker("en_US").military_apo()}',
    "military_dpo": '${faker("en_US").military_dpo()}',
    "military_ship": '${faker("en_US").military_ship()}',
    "military_state": '${faker("en_US").military_state()}',
    "state": '${faker("de_DE").state()}',
    # state_abbr 的允许集与 state **不同**：补全 en 值域后（Faker 30.6.0）实测
    # **共 20 个** locale 可用 —— 13 个英语系 + 7 个真本地
    # （es_MX / hy_AM / id_ID / it_IT / pt_BR / ro_RO / vi_VN）。
    # ⚠️ de_DE **不在其中**，但原因**不是**「德国州缩写恰好两字母且与美国重合，
    # 单次采样判不出来」—— de_DE 压根**没有 state_abbr 这个方法**
    # （`hasattr` 为 False，调用抛 AttributeError，探测走异常分支直接跳过）。
    # 它只有本地化的 `state()`（实测返回 "Bremen"）。
    "state_abbr": '${faker("it_IT").state_abbr()}',
    "text": "${faker.text(50)}",
    "binary": "${faker.binary(8)}",
    # ---- 显式切语言才能拿到值的 ----
    # zh_CN 的 person provider 没有称谓数据，prefix()/suffix() 在中文下**返回空串**
    # （实测）。这不是 bug —— 中文没有 Mr./Dr.，Faker 如实反映。但空串当示例
    # 会让用户以为「这函数坏了」，所以示例显式切到英语。
    "prefix": '${faker("en_US").prefix()}',
    "prefix_female": '${faker("en_US").prefix_female()}',
    "prefix_male": '${faker("en_US").prefix_male()}',
    "prefix_nonbinary": '${faker("en_US").prefix_nonbinary()}',
    "suffix": '${faker("en_US").suffix()}',
    "suffix_female": '${faker("en_US").suffix_female()}',
    "suffix_male": '${faker("en_US").suffix_male()}',
    "suffix_nonbinary": '${faker("en_US").suffix_nonbinary()}',
    # ---- 返回 bytes，文本模式会显示成 repr ----
    # ⚠️ `uncompressed_size` 必须 ≥ `min_file_size`（默认 4096），写 1024 会报
    # "`uncompressed_size` is smaller than the `min_file_size`"（实测）。
    # 65536 是 Faker 默认值，给它省掉踩坑的机会。
    "tar": "${faker.tar(65536)}",
    "zip": "${faker.zip(65536)}",
}

#: 需要**可选第三方库**才能跑的方法 → 缺哪个包。
#:
#: 这些方法在当前部署里必然报错（实测 `image()` 抛 ``image` requires the `Pillow`
#: python library.`，`xml()` 抛 `requires the `xmltodict` Python library.`，两者
#: 都没装）。三条路：删掉文档、换个示例、或者如实标注。
#:
#: 选**如实标注**：它们是 Faker 官方能力，装了包就能用，藏起来等于「明明支持
#: 却不给用」。描述里写清缺什么包，`test_every_documented_example_renders`
#: 按这张表豁免渲染检查（而不是把断言改松）。
#:
#: ⚠️ 装上包之后要把对应条目从这张表里删掉，否则渲染守卫就名存实亡了。
_NEEDS_OPTIONAL_DEP: dict[str, str] = {
    "xml": "xmltodict",
}

#: 返回类型不是 string 的方法。前端把 `returns` 显示在卡片上，写错会误导
#: 用户在 JSON 模板里直接用它（`${faker.profile()}` 是 dict，不能当字符串拼）。
_RETURNS: dict[str, str] = {
    "profile": "object",
    "simple_profile": "object",
    "passport_full": "object",
    "pydict": "object",
    "pylist": "list",
    "pytuple": "tuple",
    "pyset": "set",
    "pyiterable": "object",
    "pyobject": "any",
    "pystruct": "tuple",
    "pyfloat": "float",
    "pyint": "int",
    "pybool": "bool",
    "pydecimal": "string",
    "binary": "bytes",
    "tar": "bytes",
    "zip": "bytes",
    "pytimezone": "object",
    "coordinate": "tuple",
    "latlng": "tuple",
    "local_latlng": "tuple",
    "location_on_land": "tuple",
    "get_words_list": "list",
    "nic_handles": "list",
    "random_elements": "list",
    "randomize_nb_elements": "list",
    "time_delta": "number",
    "time_series": "iterator",
    "date_object": "date",
    "date_time": "datetime",
    "date_time_ad": "datetime",
    "date_time_between": "datetime",
    "date_time_between_dates": "datetime",
    "date_time_this_century": "datetime",
    "date_time_this_decade": "datetime",
    "date_time_this_month": "datetime",
    "date_time_this_year": "datetime",
    "future_datetime": "datetime",
    "past_datetime": "datetime",
    "time_object": "time",
    "unix_time": "datetime",
    "passport_dob": "date",
    "latitude": "float",
    "longitude": "float",
    "color_hsl": "tuple",
    "color_hsv": "tuple",
    "color_rgb": "tuple",
    "color_rgb_float": "tuple",
    "image": "string",
}

#: 合法地返回**空串**的方法：它们的语义就是「可能不给值」。
#:
#: - `random_digit_or_empty` / `random_digit_not_null_or_empty`：Faker 文档明确
#:   写的就是「随机空串或数字」（实测中文下 4 次里有 2 次给空）。
#: - `pyobject`：随机对象，**可能就是 None**，此时渲染成 `null` 而非空串。
#:
#: 文档守卫 `test_every_documented_example_renders` 断言示例渲染出非空串，
#: 这几个方法必须用带参数的示例来绕开（见 `_EXAMPLES`），否则每次跑测试
#: 都要靠随机数决定红不红 —— 那样的测试等于没有。
_ALLOW_EMPTY_EXAMPLE: frozenset[str] = frozenset({
    "random_digit_or_empty", "random_digit_not_null_or_empty",
})

#: 不进函数库面板的方法（模板里也调不到，教了反而误导）。
#:
#: - `enum` 要求传一个 Python Enum 类，模板语法里构造不出来
#: - `provider` 是 Faker 的类方法，用名字查 provider 对象，模板里没意义
#: - `cache_pattern` / `weights` / `optional` 是 Faker 内部辅助对象
#:   （`weights` 甚至是 None，`optional`/`cache_pattern` 不可调用）
#: - `items` 返回 (值, 权重) 元组，对 mock 数据没有意义
#: 不进函数库面板的方法（模板里也调不到，教了反而误导）。
#:
#: **要必填参数、模板语法构造不出来**：`enum`（要一个 Python Enum 类）、
#: `provider`（要 provider 名字，返回内部对象）。
#:
#: **Faker 的非方法成员**（实测 `en` 下就这 5 个非可调用）：它们在
#: `_FakerNamespace` 里被统一包成 `_BoundMethod`，只能调用不能取值，所以
#: `${faker.locales()}` 必然报错：
#: - `weights` → None，`cache_pattern` → 编译好的正则：对假数据没意义
#: - `items` → 返回 (值, 权重) 元组列表
#: - `unique` / `optional` → UniqueProxy / OptionalProxy **代理对象**。
#:   它们内部直接持有一个裸 Faker 实例，若原样放出去，`${faker.unique.state()}`
#:   会**绕过 `_call_` 的概念校验**给出美国州名（zh_CN 下实测 `state` 的本地
#:   实现不存在，Faker 沿 provider 链回退到 en）。为了不把刚堵上的
#:   「错国家数据」漏洞从后门放回来，这两个不进文档。
#:
#: `locale` 由 `faker_locale_entries()` 单独出条目（同一属性不能出两次）。
#: ⚠️ **单一真源**：拦截集合在 `faker_fns._UNREACHABLE`，这里只**派生**。
#:
#: 2026-10-16 之前这里是一份手写的独立名单，自称"模板里也调不到"——**对 `items` 不成立**
#: （实测 `_HIDDEN ∩ BLOCKED == ∅`，`items` 可调用且返回底层 Generator，
#: 从它能下钻到 `seed_instance` / `add_provider`）。两份名单各自维护必然漂移，
#: 所以改成派生：想隐藏一个名字，就得先在 `faker_fns` 里把它拦住。
#: `tests/test_faker_doc.py` 有一条守卫钉住"文档隐藏的必须真的调不到"。
#:
#: `locale` 是唯一**只属于文档**的例外：它是文档化的属性（`${faker.locale}` → 'zh_CN'），
#: 由 `faker_locale_entries()` 单独出条目（同一属性不能出两次），模板里必须可用。
_HIDDEN: frozenset[str] = faker_fns._UNREACHABLE | {"locale"}

# ---------------------------------------------------------------------------
# 4. 反射：拿到真实的方法全集与签名
# ---------------------------------------------------------------------------


def _public_methods() -> dict[str, Any]:
    """模板里实际能调用的方法名 → 底层可调用对象。

    数据源是 `en` 这个**中性英语** locale：Faker 各 locale 的方法集是它的子集，
    用全集求交集会把「只在某些语言有」的方法误删（如 `military_apo` 只在 33 个
    locale 下有，中文项目仍然可以写 `${faker("en_US").military_apo()}`）。
    """
    import faker

    probe = faker.Faker(faker_fns._FALLBACK_LOCALE)
    own = set(vars(type(faker_fns.faker_namespace())).keys())
    out: dict[str, Any] = {}
    for name in dir(probe):
        if name.startswith("_") or name in own or name in faker_fns.BLOCKED:
            continue
        out[name] = getattr(probe, name)
    # 自研方法（含 property `locale`）
    ns_cls = type(faker_fns.faker_namespace())
    for name, member in vars(ns_cls).items():
        if name.startswith("_") or name in ("unsafe_callable", "alters_data"):
            continue
        out[name] = member
    return out


def _render_signature(name: str, fn: Any) -> str:
    """把真实签名渲染成面板上的一行文本。

    只带**简单字面量**的默认值（str/int/float/bool/None）；复杂默认值
    （词表、元组、类）一律省略，否则签名会长到没法看。
    """
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return f"faker.{name}()"
    parts: list[str] = []
    for pname, param in sig.parameters.items():
        if pname in ("self", "cls", "args", "kwargs"):
            continue
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if param.default is inspect.Parameter.empty:
            parts.append(pname)
            continue
        default = param.default
        if isinstance(default, str) and len(default) <= 24 and "\n" not in default:
            parts.append(f"{pname}={default!r}")
        elif isinstance(default, bool) or default is None:
            parts.append(f"{pname}={default!r}")
        elif isinstance(default, int) and not isinstance(default, bool):
            parts.append(f"{pname}={default}")
        elif isinstance(default, float):
            parts.append(f"{pname}={default}")
        else:
            parts.append(f"{pname}=...")
    return f"faker.{name}({', '.join(parts)})"


def _missing_label(name: str) -> str:
    """没有手写中文名时的降级文案。

    不返回空串也不抛错：Faker 上游加方法时本模块不会立刻过期，
    `test_faker_doc.py` 会在 CI 里把缺项列出来提醒补。
    """
    return f"faker 的 {name} 方法（暂缺中文说明）"


def _missing_label_en(name: str) -> str:
    """`_missing_label` 的英文版。判据与它一致：上游新增方法时先降级，不抛错。"""
    return f"faker's {name} method (no description yet)"


def faker_method_entries() -> list[dict[str, str]]:
    """生成 faker 方法条目，供 `manual.py` 拼进函数库面板。

    排序：自研中文方法在前（模板里最常用），其余按方法名字母序。
    """
    methods = _public_methods()
    own = _own_method_names()
    entries: list[dict[str, str]] = []
    for name in sorted(methods):
        if name in _HIDDEN:
            continue
        label = _LABELS.get(name, _missing_label(name))
        desc = label if _missing_label(name) == label else f"{label}。"
        note = _NOTES.get(name)
        if note:
            desc = f"{desc}{note}"
        dep = _NEEDS_OPTIONAL_DEP.get(name)
        if dep:
            desc = (
                f"{desc}**需要安装 {dep}**才能运行，未安装时调用会直接报错；"
                "不需要图片/ XML 的话用相邻方法代替。"
            )
        # 英文与中文**同构拼接**（label → 句号 → note → 依赖说明），只是底表不同。
        # ⚠️ 中英的句号/空格约定不同：中文 `label` + `。` + note 直接相连，
        # 英文要 `label` + `.` + 空格 + note —— 漏掉空格会拼成 "format.35 locales"。
        label_en = LABELS_EN.get(name)
        desc_en = (f"{label_en}." if label_en else _missing_label_en(name))
        note_en = NOTES_EN.get(name)
        if note_en:
            desc_en = f"{desc_en} {note_en}"
        if dep:
            desc_en = f"{desc_en} {DEP_NOTE_EN.format(dep=dep)}"
        entries.append({
            "name": f"faker.{name}",
            "category": "faker",
            "signature": _render_signature(name, methods[name]),
            "description": desc,
            "description_en": desc_en,
            "example": _EXAMPLES.get(name, f"${{faker.{name}()}}"),
            "returns": _RETURNS.get(name, "string"),
        })
    entries.sort(key=lambda e: (0 if e["name"][len("faker."):] in own else 1, e["name"]))
    return entries


# ---------------------------------------------------------------------------
# 5. 语言条目：`${faker(...)}` 与每个 `${faker_xx}`
# ---------------------------------------------------------------------------


def faker_locale_entries() -> list[dict[str, str]]:
    """生成「假数据语言」分类的条目。

    三类：
    1. `faker.locale` —— 查看当前生效的语言
    2. `faker("xx_XX")` —— 单条说明「可临时切换语言」，示例用日语
    3. 每个**语言标记**一条 `${faker_xx}`

    ⚠️ 第 3 类是**按标记**而不是按 locale 展开：93 个 locale 只有 56 个唯一
    语言标记（`en` 一个标记下有 en/en_US/en_GB/en_AU…共 13 个）。模板里
    `${faker_en}` 只有一个，它固定解析到某个 locale（见 `faker_locales.by_short`）；
    按 locale 展开会产出 13 条**同名**的 `faker_en`，前端 `v-for :key` 直接撞键。
    93 条 locale 明细属于「有哪些语言可选」，放手册全表（`locale_markdown_table`），
    不占函数库面板。

    全部由 `faker_locales.ALL_LOCALES` 程序化生成，不手抄：手抄 93 条必然与
    上游 `AVAILABLE_LOCALES` 脱节。
    """
    out: list[dict[str, str]] = [{
        "name": "faker.locale",
        "category": "faker_lang",
        "signature": "faker.locale",
        "description": (
            "当前生效的假数据语言代码。在项目设置的「假数据语言」里改，"
            f"默认 {faker_locales.DEFAULT_LOCALE}。"
        ),
        "description_en": (
            "Code of the fake-data locale currently in effect. Change it under "
            f"Project Settings → Fake data locale; defaults to {faker_locales.DEFAULT_LOCALE}."
        ),
        "example": "${faker.locale}",
        "returns": "string",
    }, {
        "name": 'faker("xx_XX")',
        "category": "faker_lang",
        "signature": 'faker("xx_XX")',
        "description": (
            "临时切换语言，只影响这一处调用，不改项目设置。"
            f"可用 locale 共 {len(faker_locales.ALL_LOCALES)} 个，"
            "见用户手册的「可用假数据语言」全表。"
        ),
        "description_en": (
            "Temporarily switch the locale for this call only; project settings are "
            f"unchanged. {len(faker_locales.ALL_LOCALES)} locales are available; see the full "
            "\"Available fake data locales\" table in the user manual."
        ),
        "example": '${faker("ja_JP").name()}',
        "returns": "namespace",
    }]

    by_short: dict[str, list[faker_locales.FakerLocale]] = {}
    for loc in faker_locales.ALL_LOCALES:
        by_short.setdefault(loc.short, []).append(loc)

    for short in sorted(by_short):
        group = by_short[short]
        picked = faker_locales.by_short(short)
        others = "、".join(f"`{g.code}`" for g in group if g.code != picked.code)
        en_others = ", ".join(f"`{g.code}`" for g in group if g.code != picked.code)
        tail = (
            f"同一标记下还有 {others}，写 `{picked.code}` 可精确指定其中之一。"
            if others else "该标记下只有这一个语言。"
        )
        deprecated = f"（{picked.deprecated}）" if picked.deprecated else ""
        # 英文：`label_en` 缺失时回落中文名（与前端同一条回落规则），其余逐一对应。
        en_label = picked.label_en or picked.label
        en_dep = f" ({picked.deprecated_en})" if picked.deprecated_en else deprecated
        en_tail = (
            f"Other locales under the same marker: {en_others}; "
            f"write `{picked.code}` to select one of them exactly."
            if others
            else "This marker has exactly one locale."
        )
        out.append({
            "name": f"faker_{short}",
            "category": "faker_lang",
            "signature": f"faker_{short}",
            "description": (
                f"{picked.label}（自称 {picked.native}，locale "
                f"`{picked.code}`）{deprecated}。{tail}"
            ),
            "description_en": (
                f"{en_label} (native {picked.native}, locale "
                f"`{picked.code}`){en_dep}. {en_tail}"
            ),
            "example": f"${{faker_{short}.name()}}",
            "returns": "namespace",
        })
    return out


# ---------------------------------------------------------------------------
# 6. 手册用的语言总表（markdown）
# ---------------------------------------------------------------------------


def locale_markdown_table() -> str:
    """「可用假数据语言」全表，供 `docs/user-manual.md` 内联。

    由 `ALL_LOCALES` 生成，与函数库面板、下拉框同源 —— 改一处三处同步。

    ## ★ 列

    93 个 locale 只有 56 个唯一语言标记，同一标记下常有多个 locale
    （`en` 下面挂着 13 个）。`${faker_xx}` 只能解析到**其中一个**，就是
    `by_short()` 判定的那一个。表格每行都写「模板写法」（同一标记的 13 行
    写的是同一个写法，方便复制），★ 额外标出**哪个 locale 才是真的**。

    没有 ★ 的话，`en_US` 那行写着 `${faker_en.name()}` 会让用户以为
    `${faker_en}` 就是美国英语 —— 它其实是中性英语 `en`。
    """
    lines = [
        "| 代码 | 中文名 | 自称 | 语言标记 | 模板写法 | ★ 默认 | 备注 |",
        "|------|--------|------|----------|----------|--------|------|",
    ]
    for loc in faker_locales.ALL_LOCALES:
        note = loc.deprecated or ""
        picked = faker_locales.by_short(loc.short)
        star = "★" if picked.code == loc.code else ""
        lines.append(
            f"| `{loc.code}` | {loc.label} | {loc.native} | `{loc.short}` | "
            f"`${{faker_{loc.short}.name()}}` | {star} | {note} |"
        )
    return "\n".join(lines)


def _own_method_names() -> set[str]:
    """自研方法名集合（`faker_namespace` 上定义的，不来自 Faker 上游）。

    `faker_method_entries()` 的排序也用它，两处必须同一份 —— 否则手册里
    「常用」那一段和函数库面板置顶的那一批会对不上。
    """
    ns_cls = type(faker_fns.faker_namespace())
    return {
        name for name, member in vars(ns_cls).items()
        if not name.startswith("_") and (callable(member) or name == "locale")
    }


def _method_markdown_table(entries: list[dict[str, str]]) -> list[str]:
    """把函数条目渲染成 markdown 表格行（不含表头）。

    三列：函数（带真实签名）/ 说明 / 示例调用。

    **没有「输出示例」列**：这些方法的输出是随机值，288 条手写必然与实现
    漂移 —— 这正是 `gen_manual_locales.py` 存在的理由，不能在注入区块里
    偷偷手抄。
    """
    lines = []
    for e in entries:
        lines.append(
            f"| `{e['signature']}` | {e['description']} | `{e['example']}` |"
        )
    return lines


def faker_method_markdown_tables() -> tuple[list[str], list[str]]:
    """faker 方法全表，供手册 §8.5 内联。返回 `(常用段, 折叠段)`。

    两段都是完整的 markdown 表格（含各自的表头与分隔线），调用方负责
    把折叠段包进 `<details>`。

    分段依据是 `_own_method_names()` —— 自研中文方法（身份证、手机号、
    统一社会信用代码这些模板里最常用的）在前，其余 254 条 Faker 官方方法
    按字母序折在 `<details>` 里。不这么排的话手册会多出 250 多行首屏看不到
    的东西，把「常用方法」这一节的存在意义全毁了。

    数据源复用 `faker_method_entries()`，不重复反射。
    """
    entries = faker_method_entries()
    own = _own_method_names()
    common = [e for e in entries if e["name"][len("faker."):] in own]
    rest = [e for e in entries if e["name"][len("faker."):] not in own]
    header = [
        "| 函数 | 说明 | 示例调用 |",
        "|------|------|---------|",
    ]
    return (
        header + _method_markdown_table(common),
        header + _method_markdown_table(rest),
    )