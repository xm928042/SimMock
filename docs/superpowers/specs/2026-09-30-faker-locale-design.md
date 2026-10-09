# 假数据语言设置与函数库补全 — 设计规格

日期：2026-09-30
状态：待实现

## 1. 背景与目标

`backend/app/template/functions/faker_fns.py` 是 Faker 30.6.0 的自研薄封装，
当前只白名单暴露 30 个方法、支持 2 个 locale，而 Faker 原生有 **289 个方法 / 93 个 locale**。
本文要做两件事：

1. **补全函数库**：放开到 Faker 全集，同时保留现有中文业务包（真校验位算法）。
2. **语言可配置**：项目级设置假数据语言，默认 `zh_CN`（简体中文）。

## 2. 已确认决策

| 项 | 结论 |
|---|---|
| 函数库范围 | 放开到 Faker 全集（289 个）+ 保留中文业务包 |
| 语言设置位置 | **仅项目级**，不做系统级 |
| 语言默认值 | `zh_CN`（简体中文） |
| 可选语言 | Faker 全部 93 个 locale |
| 模板写法 | `${faker}` 跟随项目语言；`${faker_en}` 等带语言标记的写法保留并扩展 |
| 文档 | 每个带语言标记的写法都要写进帮助文档 |

## 3. 现状实测数据

```
Faker 30.6.0
可用 locale：93 个（全部可实例化并调用 name()）
zh_CN 实例方法：289 个
当前封装暴露：30 个方法 / 2 个 locale（zh_CN、en_US）
```

**locale 差异（实测）**

- `zh_CN` 独有：`province` `district` `city_name` `company_prefix` `romanized_name` `bank` `phonenumber_prefix`
- `en_US` 有而 `zh_CN` 无（19 个，当前会静默回退）：
  `state` `state_abbr` `zipcode` `zipcode_in_state` `postalcode` `postalcode_in_state`
  `postalcode_plus4` `zipcode_plus4` `secondary_address` `city_prefix` `basic_phone_number`
  `ein` `itin` `invalid_ssn` `military_apo` `military_dpo` `military_ship` `military_state`
  `state_abbr`

> **回退策略必须改**：中文语境下 `zipcode()` 回退到 en_US 会给出 `97005`（美国俄勒冈邮编）、
> `state()` 会给出 `Oregon` —— 这是**错数据**，不是近似数据。多语言后必须区分两种情况：
> 「该 locale 缺实现」（回退 + 记 warning）与「该语言无此概念」（报错并给出可执行的话）。

## 4. 架构

### 4.1 语言目录（唯一真源）

新增 `backend/app/template/faker_locales.py`。

**代码列表从 `faker.config.AVAILABLE_LOCALES` 派生**（不手抄，避免与 Faker 版本脱节）；
**中文名与自称用显式映射表**（Faker 不提供显示名元数据 —— 实测 `faker.config` 中
不存在任何 name/label/lang 字段）。

数据结构：

```python
@dataclass(frozen=True)
class FakerLocale:
    code: str        # "zh_CN"
    label: str       # "简体中文"（中文名，无地区后缀时只写语言名）
    native: str      # "简体中文"（该语言自称）
    deprecated: str  # "" 或替代建议，如 fr_QC → "请改用 fr_CA"
```

**API**

- `ALL_LOCALES: tuple[FakerLocale, ...]` — 93 条，已排序（§6.1 排序规则）
- `DEFAULT_LOCALE = "zh_CN"`
- `is_supported(code) -> bool`
- `get(code) -> FakerLocale` — 不支持时抛 `ValueError` 并列出可选项
- `resolve(code | None) -> FakerLocale` — 空/None → 默认；非法 → 回默认 + 记 warning
- `to_api() -> list[dict]` — 给前端下拉与手册用的序列化

### 4.2 放开到 Faker 全集

`_FakerNamespace` 从 30 个手写方法改为 `__getattr__` 动态代理。

**黑名单**（有副作用或会破坏实例，一律不对模板暴露）：

```
add_provider  seed  seed_instance  seed_locale  set_formatter
profile  get_providers  providers  factory_map  parse  format
random_elements  random_elements  generator_attrs
```

> 注意 `random_element` / `random_elements` 是**有种子状态**的（消耗随机序列），
> 保留但记为「会消耗随机序列」；`seed*` 系列会**全局改随机状态**，必须挡住。

**保留不动**：现有中文业务包（`id_card_cn` / `bank_card_cn` / `plate_cn` / `uscc` /
`mobile`）与通用基础（`uuid4` / `unix_timestamp` / `latitude` / `longitude` /
`color_hex` / `color_name` / `file_ext` / `semver` / `currency_code` / `language_tag`）。
这些是真校验位实现（GB11643 身份证、Luhn 银行卡、GB32100 统一信用代码），
比 Faker 原生准，**不能被同名 Faker 方法覆盖**。

**新增别名**：`phone` / `phone_number` / `id_card` / `bank_card` 保持既有语义不变。

### 4.3 回退策略（三态）

调用 `${faker_xx.some_method()}` 时：

1. **该 locale 有此方法** → 直接调用
2. **该 locale 缺实现，但该语言有此概念** → 回退 `en_US`，记 `logger.warning`
3. **该语言无此概念** → 抛 `ValueError`，话术给出可执行出路

第 3 种的判定表（显式声明，不靠推断）：

| 方法 | 无此概念的语言 |
|---|---|
| `state` / `state_abbr` / `zipcode*` / `postalcode*` / `city_prefix` | 除 `en_*` 外全部 |
| `military_apo` / `military_dpo` / `military_ship` / `military_state` | 除 `en_US` 外全部 |
| `ssn` | 除 `en_US` / `en_CA` 外全部 |
| `ein` / `itin` | 除 `en_US` 外全部 |

> `id_card()` 是自研中文实现，不走这条规则。

### 4.4 项目级语言设置

**表结构**：`Project` 新增

```python
faker_locale = Column(String(10), nullable=False, default="zh_CN", server_default="zh_CN")
```

**三处同步**（AGENTS.md 强制要求）：模型 / alembic 迁移 / `mockapi_schema.sql`

**迁移**：编号排在当前 head 之后（并行会话已占用 `0044`，本项取 `0045`），
upgrade + downgrade 可逆，**临时库试跑**（绝不碰开发库）。

**校验**：`faker_locale` 必须是 93 个之一，且**必须属于 `AVAILABLE_LOCALES`**
（Faker 真能实例化）—— 双重校验，避免上游删 locale 后运行时炸。
非法值返回 422，与全仓 `Literal` 风格一致。

**API**：`ProjectUpdate` 加字段、`ProjectRead` 返回该字段。
`ProjectSettingsView.vue` 的「基本信息」页签加 `el-select`。

### 4.5 模板侧绑定

```
build_function_namespace(locale: str = "zh_CN") -> dict
```

`${faker}` 拿项目语言。`${faker_en}` / `${faker_ja}` 等是带语言标记的快捷写法。

**后缀派生规则**：`zh_CN` → 无后缀（就是 `faker`）；`en_US` → `en`；`ja_JP` → `ja`。

**冲突处理**：同一后缀下有多个 locale（`en_GB`/`en_US` 都派生 `en`）。
规则：**取该语言组中排序最前的可用 locale**（`en_US` 在 `en_GB` 前，故 `${faker_en}` 恒等于
`en_US`）。该规则必须写进手册与本规格，避免「以为 `${faker_en}` 是英式英语」。

**locale 实例池**：改为 `dict[str, Faker]` 惰性创建（93 个 locale 全量预建会让
import 变慢，且大部分用不上）。

## 5. 错误处理

| 场景 | 行为 |
|---|---|
| 项目 `faker_locale` 非法（脏数据/上游删 locale） | 回退 `zh_CN` + warning，**不抛** —— 数据服务不该因设置脏了而 500 |
| 模板写 `${faker_xx}` 且 `xx` 不是任何 locale | 模板渲染报错，话术列出可用标记 |
| 模板调用「该语言无此概念」的方法 | `ValueError` + 可执行话术（§4.3） |
| 模板调用黑名单方法 | 抛 `AttributeError`，话术说明不可用及原因 |

## 6. 语言下拉交互设计

### 6.1 排序规则

1. `zh_CN`（简体中文）**钉在第一位** —— 默认值，绝大多数用户不需要滚动
2. 其余按语言代码字母序，但**同一语言前缀的 locale 必须连续**
   （`de` `de_AT` `de_CH` `de_DE` 挨在一起；`en` `en_AU` … `en_US` 连续）
3. 无地区后缀的放该语言组**第一个**

> **否决了 el-select 多层分组**：多层分组 + 虚拟滚动会让上下键语义含糊
> （跳组头还是组内首项？）。而这个下拉 90% 的用法是「输几个字母筛到 2~3 项再点」，
> 平铺 + 搜索更直接。

### 6.2 每行显示

```
简体中文                              zh_CN
德语（德国）                          de_DE
希腊语（塞浦路斯）                    el_CY
```

- 左侧中文名：**无地区后缀只写语言名**（`德语`），有后缀才加括号（`德语（德国）`）
  —— 避免 4 条德语都叫「德语（）」的废话
- 右侧 locale 代码：灰色等宽，**右对齐成列**（与全站 `asset:<id>` 同一套字体）。
  常显的三个理由：`da_DK`/`dk_DK` 中文名相同只有代码能区分；用户可能从别处看到
  `ja_JP`；扫读时可快速比对
- `deprecated` 非空 → 灰色 + 尾部小字 `⚠ 已废弃，建议改用 fr_CA`，**仍可选**
  （Faker 还能用；静默替换成 `fr_CA` 是用户不知道的改写）

### 6.3 搜索：三字段匹配 + 命中高亮

| 输入 | 命中 |
|---|---|
| `德` / `德语` | 4 条德语（中文名） |
| `de` / `de_` | 4 条德语（代码） |
| `Deutsch` | 4 条德语（自称） |
| `日本` / `ja` / `日本語` | `ja_JP` |

**中文名、locale 代码、native name 任一命中即保留，且命中的字段高亮** ——
高亮是必须的，否则搜 `de` 却看到「德语」会怀疑自己输错。

**排序**：命中的**更短**的排前面（搜 `de` 时 `de` 应在 `de_AT` 前）。

### 6.4 键盘与空态

- 上/下键、Enter、Esc、输入即筛 —— `el-select filterable` 原生能力，不重写
- **空态给出出路**，不是干巴巴一句「无匹配结果」：
  > 没有匹配「xxx」的语言
  > 可试试：中文名（如「德语」）、代码（如 `de`）或语言自称（如 `Deutsch`）
- 搜索无结果时**不清空当前已选项**（误清一次要重选）

### 6.5 已选项回显

收起状态**也要带代码**：`丹麦语 · dk_DK`。
否则选中 `dk_DK` 与 `da_DK` 时，界面上两字完全一样、无法分辨。

### 6.6 放置位置

「基本信息」页签，`Base Path` 之后、`可见性` 之前。
理由：与编码/Base Path 同属**项目级标识性设置**，而「可见性/日志保留」是**管控类**，
分组上不混。

控件下方说明文字：

> 假数据语言：决定 `${faker.*}` 生成的姓名、地址等用什么语言。默认简体中文。
> 单个模板可用 `${faker("ja_JP").name()}` 显式指定其它语言。

## 7. 93 个 locale 的中文名表

来源：FakerJS 中文网 + Wikipedia ISO 639-1 代码列表 + i18ns.com 语言代码表（三方交叉）。

### 7.1 阿拉伯语系（7）

| code | 中文名 | 自称 |
|---|---|---|
| ar_AA | 阿拉伯语 | العربية |
| ar_AE | 阿拉伯语（阿联酋） | العربية |
| ar_BH | 阿拉伯语（巴林） | العربية |
| ar_EG | 阿拉伯语（埃及） | العربية |
| ar_JO | 阿拉伯语（约旦） | العربية |
| ar_PS | 阿拉伯语（巴勒斯坦） | العربية |
| ar_SA | 阿拉伯语（沙特阿拉伯） | العربية |

### 7.2 欧洲（33）

| code | 中文名 | 自称 |
|---|---|---|
| az_AZ | 阿塞拜疆语 | Azərbaycan dili |
| bg_BG | 保加利亚语 | български език |
| bs_BA | 波斯尼亚语 | bosanski jezik |
| cs_CZ | 捷克语 | čeština |
| da_DK | 丹麦语 | Dansk |
| de | 德语 | Deutsch |
| de_AT | 德语（奥地利） | Deutsch |
| de_CH | 德语（瑞士） | Deutsch |
| de_DE | 德语（德国） | Deutsch |
| dk_DK | 丹麦语（旧代码） | Dansk |
| el_CY | 希腊语（塞浦路斯） | Ελληνικά |
| el_GR | 希腊语 | Ελληνικά |
| et_EE | 爱沙尼亚语 | eesti |
| fi_FI | 芬兰语 | suomi |
| fr_BE | 法语（比利时） | Français |
| fr_CA | 法语（加拿大） | Français |
| fr_CH | 法语（瑞士） | Français |
| fr_FR | 法语 | Français |
| fr_QC | 法语（魁北克）**⚠ 已废弃 → fr_CA** | Français |
| ga_IE | 爱尔兰语 | Gaeilge |
| hr_HR | 克罗地亚语 | hrvatski |
| hu_HU | 匈牙利语 | magyar |
| hy_AM | 亚美尼亚语 | Հայերէն |
| it_CH | 意大利语（瑞士） | Italiano |
| it_IT | 意大利语 | Italiano |
| ka_GE | 格鲁吉亚语 | ქართული |
| lb_LU | 卢森堡语 | Lëtzebuergesch |
| lt_LT | 立陶宛语 | lietuvių kalba |
| lv_LV | 拉脱维亚语 | latviešu valoda |
| mt_MT | 马耳他语 | Malti |
| nl_BE | 荷兰语（比利时） | Nederlands |
| nl_NL | 荷兰语 | Nederlands |
| no_NO | 挪威语 | Norsk |
| pl_PL | 波兰语 | Polski |
| pt_BR | 葡萄牙语（巴西） | Português |
| pt_PT | 葡萄牙语 | Português |
| ro_RO | 罗马尼亚语 | Română |
| ru_RU | 俄语 | Русский |
| sk_SK | 斯洛伐克语 | Slovenčina |
| sl_SI | 斯洛文尼亚语 | Slovenski |
| sq_AL | 阿尔巴尼亚语 | Shqip |
| sv_SE | 瑞典语 | Svenska |

### 7.3 英语（13）

| code | 中文名 | 自称 |
|---|---|---|
| en | 英语 | English |
| en_AU | 英语（澳大利亚） | English |
| en_BD | 英语（孟加拉国） | English |
| en_CA | 英语（加拿大） | English |
| en_GB | 英语（英国） | English |
| en_IE | 英语（爱尔兰） | English |
| en_IN | 英语（印度） | English |
| en_MS | 英语（马来西亚） | English |
| en_NZ | 英语（新西兰） | English |
| en_PH | 英语（菲律宾） | English |
| en_PK | 英语（巴基斯坦） | English |
| en_TH | 英语（泰国） | English |
| en_US | 英语（美国） | English |

### 7.4 西班牙语（7）

| code | 中文名 | 自称 |
|---|---|---|
| es | 西班牙语 | Español |
| es_AR | 西班牙语（阿根廷） | Español |
| es_CA | 西班牙语（加拿大） | Español |
| es_CL | 西班牙语（智利） | Español |
| es_CO | 西班牙语（哥伦比亚） | Español |
| es_ES | 西班牙语（西班牙） | Español |
| es_MX | 西班牙语（墨西哥） | Español |

### 7.5 亚洲与其他（33）

| code | 中文名 | 自称 |
|---|---|---|
| bn_BD | 孟加拉语 | বাংলা |
| fa_IR | 波斯语 | فارسی |
| fil_PH | 菲律宾语 | Filipino |
| he_IL | 希伯来语 | עברית |
| hi_IN | 印地语 | हिन्दी |
| id_ID | 印度尼西亚语 | Bahasa Indonesia |
| ja_JP | 日语 | 日本語 |
| ko_KR | 韩语 | 한국어 |
| la | 拉丁语 | Latina |
| ne_NP | 尼泊尔语 | नेपाली |
| or_IN | 奥里亚语 | ଓଡ଼ିଆ |
| ta_IN | 泰米尔语 | தமிழ் |
| th | 泰语 | ไทย |
| th_TH | 泰语（泰国） | ไทย |
| tl_PH | 塔加洛语 | Tagalog |
| tr_TR | 土耳其语 | Türkçe |
| tw_GH | 汤加语 | Lea faka-Tonga |
| uk_UA | 乌克兰语 | Українська |
| vi_VN | 越南语 | Tiếng Việt |
| yo_NG | 约鲁巴语 | Yorùbá |
| zh_CN | **简体中文** | 简体中文 |
| zh_TW | **繁体中文** | 繁體中文 |
| zu_ZA | 祖鲁语 | isiZulu |

（表按 code 排列，完整 93 条以 `faker_locales.py` 为准）

### 7.6 三个查证时发现的坑（已写入 §6 / §7.2）

1. **`fr_QC` 已被 Faker 标记废弃** —— 实例化即发
   `UserWarning: fr_QC locale is deprecated. Please use fr_CA.`。
   列出但打标记，仍可选。
2. **`dk_DK` 是丹麦语旧代码**（ISO 639-1 是 `da`）。中文名同为「丹麦语」，
   必须靠代码区分，`dk_DK` 标「旧代码」。
3. **`tw_GH` 是汤加语（Tongan），不是「台湾」** —— `tw` 是汤加语旧码，`GH` 是加纳；
   `zh_TW` 的 `TW` 才是台湾。中文名统一写「汤加语」。

## 8. 帮助文档要求

`app/template/manual.py` 的 faker 分类从 7 条扩到完整清单，且新增：

- `faker.locale` 条目：说明「跟随项目设置」
- **每个带语言标记的写法都要有独立条目**：93 个 locale → 93 条 `${faker_xx}` 说明，
  `description` 写「XX 语言（Faker locale `xx_XX`）；同一 `xx` 标记取该语言组
  排序最前的 locale，如 `${faker_en}` 恒为 `en_US`」
- 一条列出**可用 locale 全表**（中文名 + 代码），与 §7 同源生成

手册一致性门禁（`test_manual_consistency.py`）必须仍然通过。

## 9. 测试要求

**后端**

- `faker_locales.py`：93 条齐全、中文名非空、`zh_CN` 第一、
  `get` 对非法 code 抛错且话术含可选项、`resolve` 对脏数据回退不抛
- 全集代理：抽查 ≥ 20 个跨 locale 方法可调用；黑名单方法全部抛 `AttributeError`
- 回退三态：`zipcode()` 在 zh_CN 下抛可执行错误（不是给美国邮编）；
  `name()` 在任意 locale 正常
- 中文业务包未被覆盖：`id_card_cn()` 校验位正确、`bank_card_cn()` Luhn 正确
- `build_function_namespace(locale)` 产出的 `${faker}` 用该 locale、
  `${faker_en}` 恒为 `en_US`
- 项目设置：合法值可存可读；非法值 422；默认 `zh_CN`；迁移 upgrade/downgrade 可逆

**前端**：语言下拉 93 项、排序规则、搜索三字段、废弃标记、已选项带代码

**活体**：项目设 `ja_JP` → `${faker.name()}` 出日文名；设 `zh_CN` → 出中文名；
`${faker_en.name()}` 恒为英文；只读用户能看到但改不了

## 10. 风险

| 风险 | 缓解 |
|---|---|
| 动态代理破坏沙箱（模板侧只允许非下划线属性） | 黑名单 + `__getattr__` 只处理非下划线开头 |
| `build_function_namespace` 改签名牵动 mock 运行时链路 | 显式传参 + 默认值 `zh_CN`，漏传时行为等同现状 |
| 迁移号与并行会话冲突 | 实现前先查 head，占号后立即提交 |
| 93 项中文名与 Faker 版本脱节 | 代码列表从 `AVAILABLE_LOCALES` 派生，中文名映射表加一致性测试 |
| 手册 93 条让手册体积膨胀 | 由 `ALL_LOCALES` **程序化生成**而非手写 93 条 |