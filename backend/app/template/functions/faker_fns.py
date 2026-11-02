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
import inspect
import logging
import random
import time
import uuid as _uuid_mod
from typing import Any, NoReturn

from faker import Faker

from app.template import faker_locales
from app.template.func_errors import FuncError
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

# ---------------------------------------------------------------------------
# text() 的参数边界
# ---------------------------------------------------------------------------
#
# Faker 原生 text() 的下界是 5：少于 5 个字符会抛
# `ValueError: text() can only generate text of at least 5 characters`。
# 原实现下界写的是 `max(1, ...)`，于是 `text(1)`/`text(2)` 必崩成模板渲染错误
# （实测）；`text(0)` 又因为 `int(max_length or 100)` 把 0 当 falsy，给出 87 字符。
# 既存缺陷，但开放到全集后用户更容易碰到，一并修掉。
#
# ⚠️ 必须是**模块级常量**而非类属性：类里定义了 `__getattribute__` 挡一切
# 下划线开头的东西，`self._TEXT_MIN_CHARS` 会被自己的拦截点挡掉
# （第一次就是这么写的，运行时 AttributeError 自己把自己锁死）。
_TEXT_MIN_CHARS = 5
# 上界：单模板分配 GB 级字符串会烧掉 worker（沿用 P1-3 的原始意图）。
_TEXT_MAX_CHARS = 10000

# binary() 的默认长度与上界。Faker 原生默认 1048576 字节 = **1MB**，
# 不写参数就撞渲染输出上限（实测），所以这里换成一个合理的默认值并钳上界。
_BINARY_DEFAULT_CHARS = 16
# binary() 的上界（Faker 原生默认 1048576 字节 = 1MB，不写参数就撞渲染输出上限）。
_BINARY_MAX_BYTES = 65536

#: **批量参数上界**：这些 faker 方法**按参数分配内存**，而成本在**一次调用内部**
#: （协作式渲染预算查不到）—— 2026-10-17 第 13/14 轮审计实测：
#:
#:     faker.pylist(nb_elements=1e7)     47.1 s / 801 MB
#:     faker.paragraphs(nb=1e7)          >90 s / 1033 MB
#:     faker.words(nb=1e8)               5.8 s / >1.5 GB（被杀）
#:     faker.csv(num_rows=1e6)           >25 s
#:     faker.zip(uncompressed_size=1e9)  4.0 s / 1.9 GB / **结果 2.87 GB**
#:     faker.password(length=1e8)        3.0 s / 910 MB
#:
#: 口径与已有的 `text()` / `binary()` **一致**：**钳上界**而不是报错 —— 随机内容的
#: 长度是"提示"不是契约。
#:
#: ⚠️ 判据是**按参数名模式发现**，不是手写名单（第 14 轮审计 P1-2）：手写名单必然漏 ——
#: 那一轮实测漏了 12 个方法（`csv`/`json`/`json_bytes`/`texts`/`fixed_width`/`zip`/`tar`/
#: `password`/`nic_handles`/`dga`/`random_choices`/`dsv`…），还有两条**死键**
#: （`pystruct` 的真参数名是 `count` 不是 `nb_elements`、`pyobject` 是 `object_type`）
#: → 钳制形同虚设。现在凡参数名命中下面这些词的，位置/关键字都钳。
#: ⚠️ 判据是**子串**匹配，不是精确相等（第 14 轮自查）：精确匹配时 `nb_texts`（texts 方法）
#: 与 `uncompressed_size`（zip/tar）都匹配不上 —— 实测那三个方法照样 5 s+ 超时。
_BULK_SIZE_HINTS = ("length", "size", "chars")
_BULK_COUNT_HINTS = ("nb", "count", "num_rows", "texts")
_BULK_COUNT_CAP = 1000
_BULK_SIZE_CAP = _TEXT_MAX_CHARS

# (d) **文档隐藏的名字**：面板里不列，模板里也**必须调不到**。
#
# ## 为什么单列一类（2026-10-16 实测）
#
# `faker_doc._HIDDEN` 一直自称这些成员"模板里也调不到"——**对 `items` 不成立**。
# 它当时只是个**只管文档面板**的集合，与真正生效的 `BLOCKED` **完全不相交**
# （实测 `_HIDDEN ∩ BLOCKED == ∅`），于是"隐藏"与"拦得住"是两件互不相干的事。
#
# `items` 是唯一一个**可调用且返回底层 Generator** 的名字，于是它成了直通后门：
#
#     ${faker.items}                        ->  <faker zh_CN.items>
#     ${faker.items()}                      ->  [["zh_CN", <Generator object>]]
#     ${faker.items()[0][1].seed_instance}  ->  <bound method Generator.seed_instance>   ← _SEEDING 点名要拦
#     ${faker.items()[0][1].add_provider}   ->  <bound method Generator.add_provider>    ← _MUTATING 点名要拦
#     ${faker.items()[0][1].providers}      ->  [25 个 Provider]                          ← _INTERNAL 点名要拦
#     ${faker.items()[0][1].random}         ->  <random.Random object>                    ← _SEEDING 点名要拦
#
# 后果闭环已实测：`${faker.items()[0][1].seed_instance(42)}` 会把**全进程共享**的
# Faker 单例钉死，同进程后续所有 `${faker.*}` 输出变成固定序列且不可回滚
# （独立进程重跑逐字相同）——正是 `_SEEDING` 那段注释说要防的事。
# ⚠️ 别以为"只有 items 可调用"——2026-10-16 对抗验证实测，`provider` 是**第二条
# **独立的 Generator 通道**（修复前的树上逐条复现过）：
#
#     ${faker.provider('faker.providers.person')}                -> <Provider object>
#     ${faker.provider('faker.providers.person').generator}      -> <Generator object>
#     ${faker.provider('faker.providers.person').generator.seed_instance}  -> <bound method …>
#     ${faker.provider('faker.providers.person').generator.random}         -> <random.Random …>
#
# 本集合里的 `provider` 就是为此加的。其余几个只在"当值"时可取（渲染成一个 repr），
# 没有下钻路径；一并拦掉是为了让这个集合与文档承诺**一一对应**，
# 不再留"看起来隐藏、其实可达"的缝。
#
# ⚠️ 但**不要**把这份注释当成安全证明：它描述的是 Faker 30.6.0 的现状。
# 上游若新增一个返回 Generator 的成员，这里的名单不会自动跟上 ——
# `tests/test_faker_doc.py` 有一条**硬编码的**危险名单钉子（不迭代 BLOCKED），
# 那是防"名单被删小"的；防"上游新增"仍需人工复核。
#
# ⚠️ `locale` **不在**这里：它是文档化的属性（`${faker.locale}` → 'zh_CN'），
# 由 `faker_locale_entries()` 单独出条目，拦掉会打断真实功能。
# 它由 `faker_doc._HIDDEN` 自己加回去（那边的 _HIDDEN 现在从本集合派生）。
_UNREACHABLE = frozenset({
    "cache_pattern", "enum", "items", "locales", "optional", "provider",
    "unique", "weights",
})

BLOCKED: dict[str, str] = {}
for _n in _UNREACHABLE:
    BLOCKED[_n] = "文档隐藏的内部成员：可取到 Faker 内部对象或可下钻到被禁操作"
for _n in _MUTATING:
    BLOCKED[_n] = "会永久修改 Faker 实例状态，导致同进程内其他模板一起失效"
for _n in _SEEDING:
    BLOCKED[_n] = "会固定全局随机序列，污染同进程内其他模板的输出"
for _n in _INTERNAL:
    BLOCKED[_n] = "内部对象，可下钻到被禁的操作或泄露实现细节"

#: `BLOCKED` 的英文版。**与上面同一批常量派生**（不是按中文原文字典查表）：
#: 按中文查表的话，改一句中文措辞就会在 import 期 KeyError，或者更糟 ——
#: 某条悄悄退回中文。四组一一对应，新增一组要两处都加。
BLOCKED_EN: dict[str, str] = {}
for _n in _UNREACHABLE:
    BLOCKED_EN[_n] = (
        "an internal member hidden from the docs: it exposes Faker internals "
        "or leads down to blocked operations"
    )
for _n in _MUTATING:
    BLOCKED_EN[_n] = (
        "it permanently mutates the Faker instance, breaking other templates "
        "in the same process"
    )
for _n in _SEEDING:
    BLOCKED_EN[_n] = (
        "it pins the global random sequence and pollutes the output of other "
        "templates in the same process"
    )
for _n in _INTERNAL:
    BLOCKED_EN[_n] = (
        "an internal object that leads to blocked operations or leaks "
        "implementation details"
    )

# ---------------------------------------------------------------------------
# 「该语言无此概念」的方法：回退会给**错国家的错数据**，必须报错而非猜
# ---------------------------------------------------------------------------
#
# ⚠️ **这张表是实测推导出来的，不是手写的**（手写版错了两轮，见下）。
#
# ## 走过的弯路（留着当反面教材）
#
# 第一版：「`state`/`zipcode`/`postalcode` 是美国特有概念，其余语言没有」。
#   实测 93 个 locale 逐一真调后：zipcode 有 35 个实现、state 58 个、
#   postalcode 37 个 —— 日语 `655-1009`、保加利亚 `1000` 都是**本地格式**。
#   那版把 ja_JP 的 zipcode 也判成「不可用」，是把好数据当错误拦掉。
#
# 第二版：改成「有本地实现就放行」，手工列允许集。仍然错：
#   漏了 `de_DE`（德语邮编 10435 Berlin 是合法的却被拦），
#   又把 `bg_BG` 放行（实测它的 state 返回 Delaware —— 那是 en 兜底漏出来的）。
#
# ## 关键机制：Faker 自己对缺失方法会向上回退
#
# 实测 bg_BG.state() → "Delaware"：bg_BG 没实现 state，Faker 沿 provider 链
# 找到 en 的实现并返回。所以「方法可调用」**不等于**「值是本地的」——
# 这是前两版都判断错的根本原因。
#
# ## 现在的判据：只拦**语义确定为美国独有**的
#
# 州名（Delaware/Texas）、美军 APO/AE/FPO 地址、EIN/ITIN 税号、
# 以及「故意造出的无效 SSN」—— 这些在任何非美语境下给出都是错的，
# 判定不依赖于「Faker 有没有本地实现」。
#
# 邮编类（zipcode / postalcode / city_prefix / secondary_address）**一律不拦**：
# 它们是通用概念，Faker 的兜底值格式合法、只是不代表当地。拦掉会让
# ja_JP 用户写不出「10471」这种正确邮编 —— 那是更糟的错。
# 代价是 zh_CN 下 zipcode() 会回退给美国邮编；这一点写进手册提醒用户，
# 中文场景请用 `postcode()`（zh_CN 有本地实现）或直接手写。
#
# 值 = 「允许使用该方法的 locale」。不在集合内 → 报错并列出可用值。
CONCEPT_SCOPED: dict[str, frozenset[str]] = {
    # 美国州名。实测真本地的只有 6 个 locale（pt_BR/it_IT/id_ID/ro_RO/vi_VN 及
    # 无碰撞的 es_MX、hy_AM…）+ 全部英语系；其余 29 个（bg_BG→Delaware、
    # lt_LT→Oregon…）都是 en 兜底漏出来的，一律拦。
    # 这份允许集只列**确认为英语系或确认本地实现**的（判据见 _probe_state_locales）。
    "state": frozenset(),          # ← 运行时填，见 _probe_state_locales()
    "state_abbr": frozenset(),     # ← 同上
    # 美军现役/退役单位专用地址（APO/AE/FPO）。33 个 locale 都返回同一套，
    # 因为它们来自同一个 en 兜底 provider、根本没按 locale 本地化。
    "military_apo": frozenset({"en_US"}),
    "military_dpo": frozenset({"en_US"}),
    "military_ship": frozenset({"en_US"}),
    "military_state": frozenset({"en_US"}),
    # 美国雇主识别号（EIN）/ 纳税人识别号（ITIN）。ITIN 以 9 开头格式固定。
    "ein": frozenset({"en_US"}),
    "itin": frozenset({"en_US"}),
    # 「故意造出的无效 SSN」，只对测试美国 SSN 校验逻辑有意义。
    # 中文语境要身份证请用 id_card_cn()（真 GB11643 校验位）。
    "invalid_ssn": frozenset({"en_US"}),
}

# 邮编/地址前缀类**不在**上表：通用概念，拦掉会误伤 ja_JP/de_DE 的正确数据。
# 它们的回退值格式合法（只是不代表当地），代价由手册提醒承担。

# ---------------------------------------------------------------------------
# 「是不是 en 兜底漏出来的」判据用的两个值域集合
# ---------------------------------------------------------------------------
# 判据是「采到的值落在 **en provider 的完整值域** 里 → 可疑（可能就是 en 兜底）」。
# ⚠️ 所以这两个集合必须是 en provider 实际能产出的**全部**值 —— 少一个，真兜底的
# locale 就有概率被误判成「本地实现」。2026-10-14 复审实测出两处都不全
# （**Faker 30.6.0**，即 `pyproject.toml` 钉的版本 —— 换版本要重新核这两个集合）：
#
# 1. `_US_STATE_ABBR` 原先只有 50 州 + DC（51 个），**漏了 en 同样会产出的 8 个属地**
#    缩写（AS 美属萨摩亚 / FM 密克罗尼西亚 / GU 关岛 / MH 马绍尔群岛 / MP 北马里亚纳 /
#    PR 波多黎各 / PW 帕劳 / VI 美属维尔京）。en 的 state_abbr 值域实为 **59** 个，
#    于是 29 个真兜底 locale（bg_BG 等）每次采样有 8/59 ≈ 13.6% 概率落到属地值上
#    而被判「本地」。单次采样下这已经让允许集比正确值**多出**（实测 n=200：中位
#    +3、均值 +3.2、范围 −1~+11 个假项；理论期望 29×8/59 ≈ 3.9）；
#    **多采样会把它放大成 0.85^K 的必现错误**（实测 K=8 时允许集从 20 涨到 35~46 且每次不同）。
# 2. `_US_STATES` 原先写成 `"""...""".split()`，多词州名**被切成了词元**
#    （"New"/"Hampshire"/"District"/"of" 各自成项），于是 "New Hampshire"、"West Virginia"
#    这类**根本匹配不上** → 兜底 locale 每次采样有 10/50 = 20% 概率被判「本地」。这里改成逐项列出。
#
# 取值口径：对 `_faker_for("en")` 各实测 3 万次采样取全集（state_abbr 59 / state 50）。

#: en provider 的 `state()` 值域（50 个州名；注意它**不含** DC / 属地）。
#: 用来判断「这个 state 值是不是英语兜底漏出来的」。
_US_STATES = frozenset((
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
    "Connecticut", "Delaware", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois",
    "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana", "Maine", "Maryland",
    "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana",
    "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico", "New York",
    "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania",
    "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah",
    "Vermont", "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming",
))

#: en provider 的 `state_abbr()` 值域：50 州 + DC + 8 个属地 = **59** 个。
_US_STATE_ABBR = frozenset(
    "AK AL AR AS AZ CA CO CT DC DE FL FM GA GU HI IA ID IL IN KS KY LA MA MD ME MH "
    "MI MN MO MP MS MT NC ND NE NH NJ NM NV NY OH OK OR PA PR PW RI SC SD TN TX UT "
    "VA VI VT WA WI WV WY".split()
)

#: 判定「本地实现」时每个 locale 的**最大**采样次数（早退，本地实现通常 1 次就退出）。
#:
#: ## 为什么不能只采样一次（2026-10-14 复审定性的用户可见缺陷）
#:
#: `it_IT.state_abbr()` 是**真本地实现**（110 个意大利省代码），其中 20 个
#: —— AL AR CA CO CT FM ME MI MN MO MS MT OR PA PR RI TN VA VI VT —— **与 en 的缩写同名**
#: （前 17 个与 50 州+DC 同名，另 3 个是意大利省份与属地撞名：FM=Fermo、PR=Parma、
#: VI=Vicenza）。单次采样下 it_IT 有 20/110 = **18.2%** 概率恰好吃到同名值 →
#: 被判成「en 兜底」而踢出允许集。而手册面板里 state_abbr 的示例正是写死的
#: `${faker("it_IT").state_abbr()}`（`faker_doc._EXAMPLES`）→ **每个进程**有
#: 12~15% 概率这一条渲染报「it_IT 没有这个概念」。任何 it_IT 项目里这个写法
#: 都会随机报错，不只是测试噪声。
#:
#: ## 为什么是 12
#:
#: 采样 K 次、「只要出现过一次值域外的值就判本地」，误判率降到 p^K（p = 该 locale
#: 本地值的同名碰撞率）。按 `_faker_for("en")` 的完整值域实测（Faker 30.6.0，
#: 各 locale 采样 4000 次），93 个 locale 分四类：
#:   - 13 个英语系：无条件放行，不参与采样；
#:   - 29 个真兜底 locale：p = 1.0 —— 每次采样都落在 en 值域里，K 次如实否掉，
#:     对 K 不敏感（**这正是补全集合换来的确定性**）；
#:   - 7 个真本地 locale（p<1）：pt_BR 0.255 / it_IT 0.184 / id_ID 0.151 /
#:     ro_RO 0.119 / vi_VN 0.043 / es_MX 0 / hy_AM 0；
#:   - 44 个 locale：`state_abbr` 属性根本不存在，走 AttributeError 分支直接跳过。
#: K=12 时最坏一个（pt_BR）的误判率 0.255^12 = **7.6e-8**，it_IT 只有 1.5e-9。
#:
#: ## 成本（实测，别照抄成"几十毫秒"）
#:
#: - **热探测**（93 个 Faker 实例已建好）：**0.5ms** —— 早退把本地实现压回约 1 次采样，
#:   只有 29 个真兜底 locale 走满 K 次；
#: - **冷启动整轮 ≈ 0.9s**，其中 **936ms 是 93 个 `Faker()` 实例的构建**，与采样次数
#:   无关（改动前后一样）。所以"多采几次"几乎不加成本，真正贵的是建实例。
#: 惰性求值 + 进程内缓存，不在 import 期跑（见 `_state_scopes`）。
_PROBE_SAMPLES = 12


def _has_local_sample(sample, foreign: frozenset[str], k: int = _PROBE_SAMPLES) -> bool:
    """采样 ``sample`` 至多 k 次：出现过任一非 ``foreign`` 值 → 判「本地」（早退）。

    k 次全是 ``foreign`` 里的值 → 判「是 en 兜底漏出来的」，返回 False。

    ⚠️ **不要试图用 `seed_instance()` 把它变成确定性**：`_faker_for()` 返回的是
    **全进程共享**的渲染实例，seed 会把整个进程后续所有 `${faker.*}` 的输出钉死
    ——正是模块 docstring 黑名单里点名要拦的进程级破坏。这里只多采几次、
    不碰任何 RNG 状态。
    """
    for _ in range(k):
        if sample() not in foreign:
            return True
    return False


def _probe_state_locales() -> tuple[frozenset[str], frozenset[str]]:
    """实测哪些 locale 的 state 是**本地**的，返回 (state, state_abbr) 允许集。

    ## 为什么必须实测，不能手写

    Faker 对缺失方法会**沿 provider 链向上回退**：bg_BG 没实现 state，
    于是它返回 en 的实现 → "Nevada"。所以「方法可调用」不等于「值是本地的」。

    手写名单错过多轮：
    - 只按「英语系」写 → 漏掉 de_DE/it_IT/pt_BR/hi_IN 的**真本地**实现
      （Nordrhein-Westfalen、Benevento…被误伤）
    - 补上后 → 又漏掉边缘 locale（bg_BG 仍返回 Nevada）
    - 改成 import 时同步探测 → 93 locale × 多次采样超过 30s 超时，
      退化��「只信英语系」，把上面那些真本地值又误伤了（这一版踩过）

    ## 判据与代价

    每个 locale 采样至多 `_PROBE_SAMPLES` 次，**只要出现过一次落在 en 值域之外的值
    就判为本地**（早退）；K 次全落在值域内 → 判为 en 兜底。只采样一次不够：
    it_IT 有 18.2% 概率被同名值误伤（见 `_PROBE_SAMPLES`）。

    ⚠️ **判据成立的前提是两个值域集合必须完整**（en 实际能产出的每一个值都在里面）。
    漏一个，真兜底的 locale 就有概率采到"域外值"而被判成本地 —— 多采样会把这种
    漏判放大到必现。集合的补全记录见 `_US_STATES` / `_US_STATE_ABBR` 处的注释。

    早退是为了压成本：本地实现的 locale 通常第 1 次采样就退出，只有真兜底的
    locale 才会走满 K 次（它们 p=1.0，无论如何都要走满）。

    仍然会漏判的一种：某个 locale 的本地值**恒定**是同一个值、且恰好落在 en 值域里
    （比如某个 locale 只有一个省份缩写 "CA"）—— 多采样救不了「只有一个取值」的
    provider，会被误判为兜底。相比「手工维护 93 项名单必然过期」，这个代价可接受，
    且真出现时表现为「该 locale 下 state 报错」，不是给出错数据。
    """
    ok_state: set[str] = set()
    ok_abbr: set[str] = set()
    for loc in faker_locales.all_codes():
        # ⚠️ **英语系 locale 无条件放行**：它们本来就是这套数据的**源头**，
        # `en_US.state()` 返回 "Montana" 是完全正确的。若按「值不在美国州名集合」
        # 去判，en_US 自己会被判成「非本地」而报错 —— 实测踩到过。
        if loc == "en" or loc.startswith("en_"):
            ok_state.add(loc)
            ok_abbr.add(loc)
            continue
        try:
            inst = _faker_for(loc)
            if _has_local_sample(inst.state, _US_STATES):
                ok_state.add(loc)
            if _has_local_sample(inst.state_abbr, _US_STATE_ABBR):
                ok_abbr.add(loc)
        except Exception:  # noqa: BLE001 — 探测失败视为「不真实本地」
            continue
    return (
        frozenset(ok_state) or frozenset({"en", "en_US"}),
        frozenset(ok_abbr) or frozenset({"en", "en_US"}),
    )


# ⚠️ **惰性求值，不能在模块加载时算**：`faker_fns` 被 import 时
# `faker_locales` 可能尚未完成加载（循环 import 的加载顺序问题），
# 此时 `all_codes()` 返回空 → 探测结果退化��「只信 en/en_US」，
# 把 de_DE/it_IT/pt_BR 等真实本地实现全误伤成「不可用」。
# 实测踩到：模块级那行拿到 frozenset()，而直接调函数返回 30 个 locale。
_STATE_PROBE: dict[str, frozenset[str]] | None = None


def _state_scopes() -> tuple[frozenset[str], frozenset[str]]:
    global _STATE_PROBE
    if _STATE_PROBE is None:
        _STATE_PROBE = _probe_state_locales()   # type: ignore[assignment]
        CONCEPT_SCOPED["state"] = _STATE_PROBE[0]
        CONCEPT_SCOPED["state_abbr"] = _STATE_PROBE[1]
    return _STATE_PROBE  # type: ignore[return-value]


def _concept_error(method: str, locale: str) -> str:
    """「该语言无此概念」的报错话术，必须给可执行出路。"""
    # state/state_abbr 的允许集是惰性算出来的，这里必须确保已初始化
    if method in ("state", "state_abbr"):
        _state_scopes()
    supported = sorted(CONCEPT_SCOPED[method])
    return (
        f"faker.{method}() 在 {locale} 下不可用："
        f"{locale} 没有这个概念（这是美国特有的数据）。"
        f"目前仅这些 locale 支持：{', '.join(supported)}。"
    )


def _concept_error_en(method: str, locale: str) -> str:
    """`_concept_error` 的英文孪生。**同一判据**（同一份 allowed set，不另算一遍）。"""
    supported = sorted(CONCEPT_SCOPED[method])
    return (
        f"faker.{method}() is unavailable for {locale}: "
        f"{locale} has no such concept (it is US-specific data). "
        f"Only these locales support it: {', '.join(supported)}."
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

    def __eq__(self, other: Any) -> Any:
        """比较语义与**裸 bound method** 一致（`${faker.aba == faker.aba}` → true）。

        ⚠️ 只给 `_MethodNeedsCall` 补 `__eq__` 是"只关了一半"：289 个 Faker 原生方法
        走的是这条 `__getattr__` 路径（2026-10-17 审计实测
        `${faker.aba == faker.aba}` → `false`，`${[faker.aba, faker.aba]|unique|length}` → 2）。
        """
        if isinstance(other, _BoundMethod):
            return (self._ns, self._name) == (other._ns, other._name)
        return self._attr == other

    def __hash__(self) -> int:
        return hash((id(self._ns), self._name))

    def _refuse(self) -> "NoReturn":  # type: ignore[name-defined]
        """取值/字符串化时报错 —— 与 `_MethodNeedsCall` 同一口径。

        ⚠️ 原来这里返回 `<faker zh_CN.aba>`（安全但没有信息量）。而"漏括号"与"名字拼错"
        只有两种正确动作：**加括号** 或 **改名**。给一个 repr 让人对着猜，是静默错值。
        （2026-10-17 审计：`b949f29` 只包了 34 个手写方法，这条 `__getattr__` 路径
        ——289 个 Faker 原生方法走这里—— 仍是静默的，等于只关了一半。）
        """
        from app.template.errors import TemplateRenderError

        if self._attr is not None:
            raise TemplateRenderError(
                "method_not_called",
                f"faker.{self._name} 是**方法**，要加括号调用：${{faker.{self._name}()}}。",
                message_en=(
                    f"faker.{self._name} is a **method** and must be called with "
                    f"parentheses: ${{faker.{self._name}()}}."
                ),
            )
        raise TemplateRenderError(
            "unknown_faker_member",
            f"faker 没有成员 {self._name}（{_loc(self._ns)} 与回退 locale 均无）。"
            "请检查拼写，或到函数库面板查可用方法。",
            message_en=(
                f"faker has no member {self._name} (it is absent from both "
                f"{_loc(self._ns)} and the fallback locale). Check the spelling, or "
                "look up the available methods in the function library panel."
            ),
        )

    def __str__(self) -> str:
        self._refuse()

    def __repr__(self) -> str:
        self._refuse()

    def __bool__(self) -> bool:
        """真值也要大声（2026-10-17 审计）。

        ⚠️ `$if` 的**条件位置**是裸表达式（没有 `${}`、也不经 `_to_string`），所以
        `{"$if": "faker.name", ...}` 走的是 `bool(包装对象)` —— 默认恒为 True，于是
        **条件静默为真**、走 `$then` 分支。实测连拼错的名字
        （`faker.nosuchmember_zzz`）也静默为真。两个包装类都要补（手写方法 +
        `__getattr__` 那条路径）。
        """
        self._refuse()


class _MethodNeedsCall:
    """`${faker.name}`（漏括号）的返回值：**调用照常，取值/字符串化报错**。

    ## 为什么需要（2026-10-16 全局审计实测）

    `_BoundMethod` 只包住走 `__getattr__` 的名字，而类里**手写定义**的 **34 个**方法
    （`name` / `email` / `phone` / `address` / `city` / …，恰好是最常用的那批）
    走**常规查找**，`__getattr__` 压根不被触发 —— 于是：

        ${faker.name}   ->  <bound method _FakerNamespace.name of
                             <app.template.functions.faker_fns._FakerNamespace object at 0x...>>

    渲染出的是**带堆地址的 bound method repr**：ASLR 基址随**响应体**与**响应头**出网，
    而 mock 端点是免认证公开的；`lint_template` 与 `/template/validate` 对这条**全放行**。
    对照组 `${faker.aba}`（走 `_BoundMethod`）渲染成 `<faker zh_CN.aba>`，干净。

    ## 为什么取值要**报错**而不是给个安全 repr

    给 `<faker zh_CN.name>` 这种 repr 仍然是"静默给一个没用的值"，而漏括号只有一种
    正确动作：**加括号**。报错直接把这句话说出来，比让用户对着一个 repr 猜强。

    ⚠️ 只在**取值**时报错，调用完全透明 —— `phone_number()` 内部就调 `self.phone()`，
    内部互调也必须照常工作。
    """

    __slots__ = ("_ns", "_name", "_fn")

    def __init__(self, ns: "_FakerNamespace", name: str, fn: Any) -> None:
        self._ns = ns
        self._name = name
        self._fn = fn

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._fn(*args, **kwargs)

    def __eq__(self, other: Any) -> Any:
        """比较语义与**裸 bound method** 一致。

        ⚠️ 不实现的话 `${faker.name == faker.name}` 会从 `true` 翻成 `false`
        （两次取值是两个包装对象，默认按 identity 比）—— 值翻转且不报错
        （2026-10-17 审计实测）。
        """
        if isinstance(other, _MethodNeedsCall):
            return self._fn == other._fn
        return self._fn == other

    def __hash__(self) -> int:
        return hash(self._fn)

    def _refuse(self) -> "NoReturn":  # type: ignore[name-defined]
        from app.template.errors import TemplateRenderError

        raise TemplateRenderError(
            "method_not_called",
            f"faker.{self._name} 是**方法**，要加括号调用：${{faker.{self._name}()}}。"
            "（漏括号时渲染出的是方法对象本身，会带上服务端的内存地址。）",
            message_en=(
                f"faker.{self._name} is a **method** and must be called with "
                f"parentheses: ${{faker.{self._name}()}}. (Without the parentheses the "
                "method object itself is rendered, which leaks a server memory address.)"
            ),
        )

    def __str__(self) -> str:
        self._refuse()

    def __repr__(self) -> str:
        self._refuse()

    def __bool__(self) -> bool:
        """真值也要大声 —— 同 `_BoundMethod.__bool__` 的说明（`$if` 条件位置是裸表达式）。"""
        self._refuse()


def find_bare_member_use(expr: str) -> str | None:
    """表达式里若把 `faker.<成员>` **当值用**（后面没跟 `(` 或 `.`），返回那个成员名。

    供**静态校验**用（`lint_template` / `_walk_validate`）：这种写法在引擎里会抛
    `method_not_called`（漏了调用）或 `unknown_faker_member`（名字不存在）——
    `faker.locale` 这类**属性**除外（它本来就不该加括号）。

    ⚠️ 必须覆盖**任意值位置**，不能只匹配整串 `${faker.X}`：
    `${faker.name|default('x')}` / `${[faker.name]}` / `${faker.name or 'x'}` 在引擎里
    都会报错，而只匹配整串的写法一条都不覆盖（2026-10-17 审计实测）。

    ⚠️ 两处**必须排除**，否则静态判定对引擎不 sound（把能跑的模板判成错）：
    - **字符串字面量里**的 `faker.`：`${"faker.name"}` 只是个字符串常量，引擎正常返回；
    - **比较位置**：`${faker.aba == faker.aba}` 走 `__eq__`（比较的是底层 bound method），
      引擎返回 `true`，不报错 —— 静态拦它就和引擎对不上（第 5 轮审计实测 FP-5）。
      `==` / `!=` / `is` / `in` 都只用 `__eq__`/identity，不触发 `__str__`/`__bool__`，
      与裸 bound method 的语义一致；而取值/字符串化（过滤器、算术、真值）才报错。
    """
    import re as _re

    for m in _re.finditer(r"\bfaker\.([A-Za-z_][A-Za-z0-9_]*)", _outside_strings(expr)):
        member = m.group(1)
        tail = expr[m.end() :]
        if tail[:1] in ("(", "."):
            continue                      # 调用 / 继续取属性 —— 交引擎自己判
        # 尾侧：成员是**左操作数**。`__eq__`/identity 生效；`in` 在这里也安全
        # （`faker.name in [1]` → 容器在右 → 逐个 `==`）。
        # `[)\]}\s]*` 先跳过闭括号：`[faker.name] == 1` / `(faker.name) == 1`
        # 引擎也正常（列表比较不碰元素）—— 第 6 轮审计 ⑥ 报的存量误伤。
        if _re.match(r"[)\]},\s]*(?:==|!=|is\b|in\b|not\s+in\b)", tail):
            continue
        # 前侧：成员是**右操作数**。只认 `==` / `!=` / `is`。
        # ⚠️ `in` **不能**在这一侧豁免（2026-10-17 第 6 轮审计 ④）：`in` 是不对称的，
        # `1 in faker.name` 的成员是**容器**，Python 走 `__contains__`/迭代 →
        # 引擎报 `argument of type '_MethodNeedsCall' is not iterable`，
        # 而静态曾放行（我上一轮把 `in` 当成和 `==` 同类的"不触发取值"位置）。
        # 同理 `not in` 也不能在这一侧豁免（成员仍是容器）。
        # ⚠️ 前侧要补**开括号**镜像（2026-10-17 第 7 轮审计 C2）：尾侧第 6 轮加了
        # `[)\]}\s]*` 修 `(faker.name) == 1`，前侧没加对应项 → `1 == (faker.name)` /
        # `1 == [faker.name]` 引擎正常（列表/元组比较不碰元素）却被静态拦下。
        if _re.search(r"(?:==|!=|\bis\b)\s*[\[(\{]?\s*$", expr[: m.start()]):
            continue
        if is_property_member(member):
            continue                      # `faker.locale` 是文档化属性
        return member
    return None


def _outside_strings(expr: str) -> str:
    """把字符串字面量的**内容**抹成空格（长度与下标不变），供正则扫描用。

    `_outside_strings('"faker.name" == x')` → `'"          " == x'`
    """
    out = list(expr)
    i, n = 0, len(expr)
    while i < n:
        if expr[i] in "\"'":
            quote = expr[i]
            i += 1
            while i < n:
                if expr[i] == "\\":
                    out[i] = " "
                    i += 1
                    if i < n:
                        out[i] = " "
                        i += 1
                    continue
                if expr[i] == quote:
                    break
                out[i] = " "
                i += 1
        i += 1
    return "".join(out)


_MISSING = object()


def is_property_member(name: str) -> bool:
    """这个名字在 faker 命名空间上是**非方法的属性**（如 `locale`）吗？

    ⚠️ 静态校验必须问这一句：`${faker.locale}` 是**文档化的属性**
    （`faker_doc.faker_locale_entries()` 单独出条目、手册 §8.5 教它），引擎正常返回
    `'zh_CN'`；而"`${faker.X}` 没跟调用"这条规则会把它当"漏括号"拦下
    （2026-10-17 审计实测：289 个公开成员里**唯一**一条"引擎正常但静态报错"就是它）。

    判据**从类上派生**（`property` / 非 callable 的类属性），不手写名单 ——
    免得下次再加属性时两处漂移。实测除 `locale` 外还有 Jinja 约定的两个**布尔类属性**
    `alters_data` / `unsafe_callable`（第 5 轮审计实测 N-5：`${faker.alters_data}`
    引擎正常返回 `false`，静态却按"漏括号"拦下）。

    ⚠️ 用哨兵区分「不存在」与「存在且值为 None」：`getattr(..., None)` 会让不存在的
    名字也落进"非方法"那一支，等于把整条规则废掉。
    """
    # ⚠️ 下划线名一律**不算**属性（2026-10-17 第 6 轮审计 ⑤）：放宽成"任意非 callable
    # 类属性"是为了接住 `alters_data` / `unsafe_callable`，但类上还有
    # `__doc__` / `__module__` / `__dict__` / `__weakref__` / `__firstlineno__` ——
    # 它们该由 `_FakerNamespace.__getattribute__` 的下划线规则拦成错
    # （引擎实测 `${faker.__doc__}` → `undefined_variable`），静态侧不能放行。
    if name.startswith("_"):
        return False
    val = getattr(_FakerNamespace, name, _MISSING)
    if val is _MISSING:
        return False
    if isinstance(val, property):
        return True
    return not callable(val)


def bare_member_name(expr: str) -> str | None:
    """`${...}` 内层表达式若形如 `faker.<name>`（**后面没跟调用/下标/属性**），返回 name。

    供**静态校验**用（`lint_template` / `_walk_validate`）：这种写法在引擎里会抛
    `method_not_called`（是方法漏了括号）或 `unknown_faker_member`（名字不存在）
    —— 静态侧必须同口径，否则就是「lint 说 OK、真跑 500」那种不 sound 的判定
    （2026-10-17 审计实测：引擎变严后两个静态检查点都没跟上）。
    """
    import re as _re

    m = _re.fullmatch(r"faker\.([A-Za-z_][A-Za-z0-9_]*)", expr.strip())
    return m.group(1) if m else None


def _loc(ns: "_FakerNamespace") -> str:
    """读 namespace 的 locale，绕过 `__getattribute__` 的下划线拦截。"""
    return object.__getattribute__(ns, "_locale")


def _clamp_value(value, cap):
    """把一个参数值钳到 `cap` 以下（转不成整数就原样返回）。"""
    try:
        want = int(value)
    except (TypeError, ValueError):
        return value
    return cap if want > cap else value


def _bulk_cap(param_name: str) -> int | None:
    """这个参数名是不是"批量参数"？是则返回上界（第 14 轮审计 P1-2 的**模式发现**）。

    子串匹配（先判"尺寸类"再判"数量类"，因为 `uncompressed_size` 同时含 `size`）。
    """
    low = param_name.lower()
    if any(hint in low for hint in _BULK_SIZE_HINTS):
        return _BULK_SIZE_CAP
    if any(hint in low for hint in _BULK_COUNT_HINTS):
        return _BULK_COUNT_CAP
    return None


def _clamp_bulk_args(fn, args, kwargs):
    """按**签名**发现并钳制批量参数，**位置参数与关键字参数都要钳**。

    ⚠️ 位置参数那半是 2026-10-17 第 13 轮自查补的（第一版只处理 `kwargs`，
    `faker.pylist(10000000)` 照样 5 s+）；**模式发现**那半是第 14 轮审计 P1-2 补的
    （手写名单漏了 12 个方法 + 2 条死键）。拿不到签名就原样返回。
    """
    try:
        params = list(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return args, kwargs
    fixed_args = list(args)
    for i, value in enumerate(fixed_args):
        cap = _bulk_cap(params[i]) if i < len(params) else None
        if cap is not None:
            fixed_args[i] = _clamp_value(value, cap)
    fixed_kwargs = {
        k: (_clamp_value(v, cap) if (cap := _bulk_cap(k)) is not None else v)
        for k, v in kwargs.items()
    }
    return tuple(fixed_args), fixed_kwargs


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
        attr = object.__getattribute__(self, name)
        # 手写方法包一层：`${faker.name}`（漏括号）要**大声**，而不是渲染出
        # 带堆地址的 bound method repr。理由见 `_MethodNeedsCall` 的 docstring。
        # ⚠️ property（`locale`）在这里已经是它的值（str），不可调用、不会进这一支。
        if callable(attr):
            return _MethodNeedsCall(self, name, attr)
        return attr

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

        # ⚠️ **批量参数钳制必须按签名映射位置参数**（2026-10-17 第 13 轮自查）：
        # 第一版只处理 `kwargs`，于是 `faker.pylist(10000000)`（**位置参数**）实测 5 s+、
        # `faker.pystr(1e8, 1e8)` / `faker.random_elements("abc", 1e8)` 同样绕过。
        if (args or kwargs) and attr is not None:
            args, kwargs = _clamp_bulk_args(attr, args, kwargs)

        # ---- 概念校验（必须在方法存在性判断**之前**）----
        #
        # ⚠️ 顺序反了会漏掉一整类错误：Faker 对缺失方法会**沿 provider 链向上
        # 回退**，所以 bg_BG.state() 方法是**存在的**（attr 非 None），只是它
        # 内部返回 en 的实现 → "Montana"。若只在「attr 为 None」分支里查概念，
        # 这类「方法存在但值是别国兜底」就会直接放行（实测 lt_LT/bg_BG 给美国州名）。
        scope = CONCEPT_SCOPED.get(method)
        if method in ("state", "state_abbr") and not scope:
            scope, _ = _state_scopes()
        if scope is not None and _loc(self) not in scope:
            raise FuncError(
                _concept_error(method, _loc(self)),
                _concept_error_en(method, _loc(self)),
            ) from None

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

    def time_series(self, *args, **kwargs):
        """返回**列表**（原生 faker 是生成器）。

        ⚠️ 生成器在模板里只能渲染成 `<generator object ... at 0x...>` —— 内存地址进
        响应体，而且 `validate_template` 判它"通过"（第 24 轮并行会话实测）。
        物化成 list 后是正常的 JSON 数组（元素是 `[datetime, value]`）。
        """
        return list(_call_(self, "time_series", *args, **kwargs))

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
        try:
            want = int(max_length)
        except (TypeError, ValueError):
            want = 100
        # ⚠️ 0 / None / 负数都要收敛到合理值：`int(max_length or 100)` 会把 0
        # 当 falsy 换成 100（于是 text(0) 给出 87 字符，用户要的是空串或极短串），
        # 负数则会一路传到 Faker 触发同样的 ValueError。
        n = max(_TEXT_MIN_CHARS, min(want if want > 0 else 100, _TEXT_MAX_CHARS))
        return _call_(self, "text", max_nb_chars=n)

    def sentence(self) -> str:
        return _call_(self, "sentence")

    def paragraph(self) -> str:
        return _call_(self, "paragraph")

    def binary(self, length: int | None = None) -> bytes:
        """随机字节串。

        ⚠️ **必须钳上界**：Faker 原生 `binary(length=1048576)` 的默认值是 **1 MB**
        （不是 16），不写参数就是一次 1 MB 分配。实测 `${faker.binary()}` 直接撞
        `output_too_large`（渲染输出上限 1MB 字符）—— 用户点一下函数库面板的
        「试运行」就报错。

        另：返回的是 `bytes` 而不是 str。文本模式下会渲染成 `b'\\x16\\x9a'` 这种
        Python repr，JSON 模式经 `engine._json_default` 解码成 UTF-8 文本
        （二进制数据解码后大概率是乱码，这是方法本身的性质，不是 bug）。
        想要「一串随机字符」请用 `random_str()` 或 `pystr()`。
        """
        try:
            want = int(length) if length is not None else _BINARY_DEFAULT_CHARS
        except (TypeError, ValueError):
            want = _BINARY_DEFAULT_CHARS
        want = max(1, min(want, _BINARY_MAX_BYTES))
        return _call_(self, "binary", length=want)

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
                raise FuncError(
                    f"未知运营商 {operator!r}，可选：移动/联通/电信",
                    f"Unknown carrier {operator!r}; "
                    "choose from China Mobile / China Unicom / China Telecom",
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


def marked_namespaces() -> dict[str, _FakerNamespace]:
    """`${faker_xx.*}` 全集：`{标记: namespace}`。

    ## 为什么 93 个 locale 只出 56 个标记

    标记取 locale 代码的**语言段**（`en_US` → `en`）。而 `en` 一个标记下就有
    13 个 locale（en/en_US/en_GB/en_AU/en_CA/en_PH/en_IN/en_IE/en_NZ/en_ZA/
    en_MS/en_PK/en_TH），`ar`/`de`/`es`/`fr` 也各有多个。
    `${faker_en}` 只能有一个指向（规则见 `faker_locales.by_short`：优先选
    无地区后缀的那个，否则取排序最前的地区变体），要精确到某国请写
    `${faker("en_GB").name()}`。

    ## 为什么不能只注册 `faker_en`

    用户在手册里看到 `${faker_ja}` 却调不到，就是「文档教了一个调不通的写法」。
    一次性把 56 个标记全注册，文档才能诚实地列全。开销是每次构建命名空间
    多 56 个 dict 键 —— 相对于 290 个 faker 方法的元数据可以忽略。
    """
    out: dict[str, _FakerNamespace] = {}
    for short in marked_codes():
        out[f"faker_{short}"] = namespace_for(faker_locales.by_short(short).code)
    return out


def marked_codes() -> tuple[str, ...]:
    """全部语言标记（去重、字母序），供 `marked_namespaces` 与文档使用。"""
    return tuple(sorted({loc.short for loc in faker_locales.ALL_LOCALES}))


_FAKER_NS = _FakerNamespace(DEFAULT_LOCALE)
