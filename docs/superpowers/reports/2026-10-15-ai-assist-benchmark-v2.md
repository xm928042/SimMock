# AI 助手生成质量闭环 —— 基准 v2 报告（2026-10-15）

Spec：`docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md`
Plan：`docs/superpowers/plans/2026-10-15-ai-assist-quality-loop-plan.md`
迭代日志：`docs/superpowers/reports/2026-10-15-ai-assist-iteration-log.md`

---

## 一、这份东西解决了什么问题

用户的原话：「AI 助手提示词感觉需要优化……复杂的试一试运行时可能会存在不符合系统现有语法，
比如 if 里面一段判断，判断又判断头部信息，可能会漏需求，或者说不符合需求，或者不符合系统写法规则」。

**实测结论：这三种失败都存在，而且此前完全不可见。**

v1 基准（2026-08-31）的致命缺陷（本次实测发现）：

| 缺陷 | 证据 |
|---|---|
| **只测「渲染是否报错」，不测「需求是否满足」** | `runner.py` 从不读取用例里的 `must_contain` 字段 |
| **`must_contain` 本身口径混用** | `"code": 0`（模板子串）与 `"order_no": "A20260831001"`（渲染结果值）混写在同一字段 |
| **用户痛点零覆盖** | 20 条用例里只有 1 条碰请求头，且是单层 `$if` |

所以 v1 判 `render_ok=True` 的模板，可能完全不符合需求——**v2 的探针化语义判定层一上线就抓到 3 条**：

| 用例 | v1 判定 | 实际缺陷 |
|---|---|---|
| `complex-05` | ✅ 通过 | 模板把 `$if` 与普通键并列 → 引擎只返回 `$then` 子树，**静默丢掉 `status`/`pay_time`/`channel` 三个字段**且不报错 |
| `simple-03` | ✅ 通过 | `random_str(10, '0-9')` 把 `'0-9'` 当字符集 → 手机号渲染成 `199-00090--` 这类垃圾值 |
| `multidim-04` | ✅ 通过 | 同上 |

这三条都是「渲染成功但结果错」——正是用户说的「不符合需求」。

---

## 二、建成了什么

### 2.1 探针化语义判定层（核心机制）

一条用例带 **N 个探针**，每个探针 = 一个请求上下文 + 对该上下文**渲染输出**的机械断言。

以用户举的场景为例（`nested-01`）：

| 探针 | 请求上下文 | 渲染输出期望 |
|---|---|---|
| `cn_vip` | `X-Region:cn`, `X-Vip:true` | `$.currency == "CNY"` 且 `$.discount == 0.8` |
| `cn_plain` | `X-Region:cn`, `X-Vip:false` | `$.currency == "CNY"` 且 `$.discount` **不存在** |
| `us_vip` | `X-Region:us`, `X-Vip:true` | `$.currency == "USD"` 且 `$.discount == 0.9` |
| `us_plain` | `X-Region:us`, `X-Vip:false` | `$.currency == "USD"` 且 `$.discount` **不存在** |

外加跨探针断言 `distinct($.currency over [cn_vip, us_vip])`。
模型若忽略请求头、漏掉内层分支、或把分支写反，**必有一个探针机械失败**。
「漏需求」由此从不可见变为可量化——**实测验证**：忽略头部的模板被判
`assert_fail:plain#0:eq`，归因精确指向出错的那个探针。

### 2.2 规模

| 项 | 数量 |
|---|---|
| 用例 | **36 条**（simple 4 / complex 6 / multidim 4 / adversarial 6 / **nested 10** / sql 6） |
| 断言算子 | 15 个（`eq`/`ne`/`type`/`exists`/`absent`/`len_*`/`contains`/`not_contains`/`regex`/`one_of`/`between`/`eq_path`/`num_offset` + 跨探针 `distinct`） |
| SQL 断言算子 | 10 个（含 `sql_regex`/`has_limit`/`columns_eq`/`rows_*`） |
| 参考模板 | 36 份（模型生成候选 + 机械校验，失败的少数手写） |
| 基准单测 | 146 条（零 token、零 DB） |
| 新 lint 规则 | 4 条（各配回归测试 + 变异验证） |
| 新知识条目 | 3 条（定向注入） |

### 2.3 判定层是**零 LLM token** 的

断言、归因、聚合、报告全部纯 Python。这带来两个好处：
判定可重复（同模板同探针必得同结论），且改断言/改归因逻辑时用 `--replay` **零调用重判**。

### 2.4 机械搜索（自迭代的载体）

原设计里「变异（改提示词）」100% 依赖人。实测改造后：

- `build_system_prompt` **段落化**（protocol / fn_details / knowledge / tail / mode_note），
  变体变成**声明式 JSON**（`{"disable": [...], "compact_fn_catalog": "hits"}`）
- 变异算子全部**零 LLM**：段落开关、函数目录三档压缩、尾部增删
- **只删减不换序**——前缀缓存实测命中 56%，重排会击穿缓存（原始 token 变短但账单更高）
- 选择判据用**逐用例帕累托**（赢的用例数 > 输的用例数），不用标量阈值
- 反思器（ProTeGi/GEPA-lite）兜底散文措辞，一轮 1 次廉价调用

---

## 三、token 效率（用户追加的一级目标）

### 3.1 提示词的最大单点：函数目录

**实测**：`build_system_prompt` 15,224 字符，其中 `function_names_line()` **13,214 字符 = 86%**
（407 个函数的签名挤在一行）。

### 3.2 `hits` 压缩档：21% 体量，不丢任何规则

| 变体 | 提示词长度 | 占全量 | 关键语法规则 |
|---|---|---|---|
| 全量 | 16,712 | 100% | 9/9 |
| `disable(knowledge)` | 15,224 | 91% | 9/9 |
| `disable(fn_details)` | 16,712 | 100% | 9/9 |
| **`compact_fn_catalog=hits`** | **3,560** | **21%** | **9/9** |

「关键语法规则」= 回复协议 / 语法速查 / `$if` 不包 `${}` / `$switch` 是数组 /
`$repeat` 放首元素 / 变量两个层级 / 可运行示例 / 绝对禁止写法 / mode 说明。
守卫测试钉住这条不变量，防止后续改动悄悄删规则。

### 3.3 前缀缓存已在生效，计划据此调整

实测 `cached_tokens / token_in = 56%`。因此：
- `token_in` **不是计费成本**，结果里同时上报 `effective_input = token_in - cached_tokens`
- **禁止重排稳定前缀**（变异算子已限定为尾部增删）

### 3.4 评测过程自身的 token

| 手段 | 效果 |
|---|---|
| 断言/归因/聚合/报告纯 Python | 零 token |
| `--replay` | 改断言/改归因时**零调用重判**（实测 30 条重判 0 次 LLM） |
| `--preflight` | 剔除坏模型，不为它们烧 token |
| `--budget-tokens` | 累计超预算硬停并写部分结果 |
| `--max-attempts 1` | 迭代轮省去回喂重试 |
| 迭代轮只用 3 模型 × 8 条判别性用例 | 对比全量省约 90% |

---

## 四、方法论上的重要修正（实测发现）

### 4.1 原计划的判据不可用，已按实测重设

| 原判据 | 问题 | 改成 |
|---|---|---|
| 「聚合口径」单一门 | 26 条 × 5 模型 = 130 样本，「三轮 100%」要求全过，与「弱模型不达标不算缺陷」自相矛盾 | 拆成 G1 强模型质量门 / G2 选型矩阵 / G3 能力地板 |
| 「连续两轮提升 < 1 个百分点即停」 | 1pp = 1.3 个用例，而 n_eff≈26 时 SE≈5.9pp——**比噪声底低 6 倍** | 配对净变化 ≤ 1 |
| 「token 降 20%（对比 2026-09-01 基线）」 | 基线提交无 `faker_doc.py`、`manual.py` 仅 109 行；现提示词 15K 字符——不可比也不可达 | 同 harness 当场重跑基线 |

### 4.2 单次采样下，任何差异都不可解读（实测暴露）

轮 0 → 轮 1 的配对比较出现 **4 修好 / 5 修坏**。逐条看归因码，5 条「修坏」都是
「模型这次没写对」（非法 JSON、分支写错），看不出系统性变化。

**根因**：每个 (模型, 用例) 只跑 1 次，温度 0.2（`mockplat_ai_configs` 表**没有**
temperature 列，不覆盖就是服务端默认 0.2）。

**对策（已实现）**：
- `--temperature`：基准比较固定温度（实测 `ai_assist.py:1925-1942` 确实会把
  `settings.temperature` 发到上游，override 可直接覆盖）
- `--repeat N`：每条用例跑 N 次取多数，summary 里直接给出**翻转用例数**，
  使「该配置下测量是否稳定」可读

---

## 五、模型选型矩阵

（数据见下节。）

> ⚠️ **一处更正**：本报告早期版本写着「`cn:deepseek-v4-pro` 是纯推理模型不可用」——**那是错的**。
> 我用「max_tokens=32 的探针」判断的，推理还没结束就被截断，于是 `content` 为空。
> 完整跑 30 条用例，它拿到 **0.867**，是全部模型里第二好的。
> **教训：不能用探针结论替代真实跑。**

---

## 六、既有测试失败（与本次改动无关，已复跑确认）

`tests/test_ai_cov_boost.py` 2 条 + `tests/test_ai_multiprotocol.py` 3 条，共 **5 条既有失败**，
全部在 `_call_llm` 的协议适配（max_tokens bump / anthropic / responses）上：

```
FAILED test_ai_cov_boost.py::test_call_llm_bump_still_fails_and_truncated
FAILED test_ai_cov_boost.py::test_call_llm_responses_bump
FAILED test_ai_multiprotocol.py::test_call_llm_anthropic
FAILED test_ai_multiprotocol.py::test_call_llm_responses
FAILED test_ai_multiprotocol.py::test_call_llm_bump_retry_non_json_no_500
```

**确认方式**：把 `backend/app/services/ai_assist.py` 换回本次工作起点（提交 `8459fff`）的版本，
复跑这 5 条——**结果完全一样（5 failed）**。所以它们是既有问题，不是本次引入的。

其余全部通过：**372 passed, 1 xfailed**（含 `test_ai_assist.py` 70 条、`benchmark/tests/` 148 条、
手册一致性/审计/去废话 41 条）。

---

## 七、残余失败与诚实记录

（待填）

---

## 七、我自己犯的错（诚实记录）

| 错误 | 发现方式 | 修正 |
|---|---|---|
| **3 条用例的断言假定了需求没说的响应形状**（complex-01 的 `$.items`、simple-03 的顶层、nested-07 的顶层 badge） | 实跑基线时看到模型「合理地」写成别的形状 | 把形状补进需求文本（审计 I5 早就警告过「校准证明不了需求读对了」，实跑才把它打出来） |
| **搜索的 `run_variant` 从未应用变体** —— 8 个变体会用同一份提示词，搜索结果全是噪声 | 准备跑搜索时自查发现 | 抽出 `apply_spec()` 并在每次 run 前调用；加测试钉住 |
| **`--replay` 没有真重判** —— 只是跳过无历史的 provider 后照常调 LLM | 写「零调用重判」的验证时发现 | 实现 `replay_provider`；实测 30 条零调用重判 |
| **`nested-08` 探针只给了部分变量命名空间** —— 模板一旦引用 `vars.interface` 就在别的探针上渲染失败，考的是「有没有碰这个命名空间」而不是需求 | 实跑基线 | 每个探针都提供完整命名空间 |
| **runner 只在整轮结束才写盘** —— 一次 5 模型基线在第 3 个模型上静默死掉，该轮部分结果全丢 | 那次死掉 | 改为逐条落盘 + 单 provider 崩溃隔离 |
| 断言层/判定层自身有 17 处缺陷（两轮 subagent 对抗验证发现） | 用户要求的「每轮派 subagent 对抗验证」 | 逐条修 + 回归测试，见 §8 |

---

## 八、对抗验证记录（用户硬约束：每轮改动都要派 subagent）

| 轮次 | 验证对象 | 发现 | 处理 |
|---|---|---|---|
| A | Task 1/2 断言层+判定层 | 8 类缺陷（P0×3/P1×5）：`judge_sql` 零测试覆盖（8 种变异全部存活）、`has_limit`/`sql_regex` 假通过、行数断言被 `max_rows=20` 双向欺骗、`eq` 布尔护栏只护顶层、`distinct` 用 `repr` 导致键序不同被误判、配置错误抛异常、`absent` 遇畸形路径静默永真、JSONPath 取不到含 `]` 的键 | 全部修 + 回归测试（先红后绿） |
| B | 复验上述修复 | 9 项（H1/H2/M1-M3/L1-L3）：`judge_sql` 缺 `no_expect` 守卫（真空通过）、非 dict 元素抛异常、配置错误抛异常、`sql_regex` 跑在剥噪骨架上、`row_cap` 两处魔数、空串 value 恒真、text 模式 `absent` 恒真、索引 `int()` 太宽松 | 全部修 + 回归测试 |
| C | Task 11 引擎侧护栏 | （见迭代日志） | — |

**这些验证都是独立 subagent 做的**（用户要求：避免我自己的结论污染复核），
且每轮报告都给了实际执行的命令与输出，不是推测。
