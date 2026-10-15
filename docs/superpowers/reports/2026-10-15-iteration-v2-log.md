# AI 助手迭代 v2 —— 受控实验记录册

- 策略：`docs/superpowers/specs/2026-10-15-ai-strategy-v2-design.md`
- 口径：`JUDGE_VERSION=2.2`，温度 0，`--max-attempts 3`，`--repeat 3`，报 `semantic_ok_clean` / `one_shot`
- 判读规则（2026-10-15 修正）：**噪声底按各模型实测**（见「测量因子实测 M1」），
  固定常数 3pp 只作兜底；逐用例结论须 repeat 多数

## 记录格式（每轮必须填满，缺项即无效实验）

```
### 实验 N：<杠杆名>
- 假设：<可证伪的陈述，如「把失败探针的上下文喂回去，nested 档一次性通过率提升 ≥13pp」>
- 依据：<来自基线归因分布的哪个数据>
- 变体：<改了什么，文件路径>
- 结果：<配对比较 + one_shot/final 变化 + token 变化>
- 判读：<有信号 / 不可判定 / 退化>
- 结论：<假设被证实/证伪；下一轮假设>
```

---

## 阶段 1：正式可信基线（JUDGE_VERSION=2.2，温度 0，repeat 3，att3，双路由）

### 2.2 基线的模型进度

| 模型 | 主链路 | 一次性 `one_shot` | 最终 `final` | 困难档一次性 | 救回 | 有效样本 | 翻转用例 |
|---|---|---|---|---|---|---|---|
| GLM-5.3 | `cn:glm-5.3` | **70.0%** | **86.7%** | 65.4% | 5 | 30/30 | 7/30 |
| Kimi-K2.6 | `cn:kimi-k2.6` | **53.3%** | **70.0%** | 46.2% | 5 | 30/30 | 4/30 |
| Deepseek-V4.1-Flash | `cn:deepseek-v4.1-flash` | （跑到 15/30 时 93.3% / 100%） | | | 1 | 15/15 | 1/15 |
| GPT-5.6-Luna | `global:gpt-5.6-luna` | 待跑 | | | | | |
| GPT-5.5 | `global:gpt-5.5` | 待跑 | | | | | |

> ⚠️ 2.1 口径下的旧数字（GPT-5.6-Luna 一次性 87.5% / 最终 100%）**已作废**：
> `JUDGE_VERSION` 变了，跨版本数字不可比。上表全部是 2.2。

**两个环境观测（2.2 这轮）**：
- 上游故障剔除率 **0/30**（两条已完成的模型都是 `n_clean == n == 30`）。
  上一轮的 20% 是代理侧抖动，不是稳定特性。**注意**：`failover` 计数是 0——
  兜底链路一次都没触发，所以「上游故障变少」**不能**记作双路由的功劳（诚实标注）。
- 逐用例翻转率 **7/30（GLM）、4/30（Kimi）**——见「测量因子实测 M1」，
  这个数字直接决定了实验判读门槛。

### 基线重启的原因（诚实记录）

| 次 | 原因 | 性质 |
|---|---|---|
| 1→2 | `except Exception` 硬编码 `upstream:` → 虚高通过率 | 我的判定口径 bug |
| 2→3 | 改成按内容分类后过度 → 服务端抖动算成模型失败（一次性 0.96→0.67） | 我的判定口径 bug |
| 3→4 | 并发 4 打满代理队列 → 429 `queue.full` | 环境容量 |
| 4→5 | 并发 2 仍 429（代理侧该路由被别人占满）→ 把该模型挪到最后 | 环境容量 |
| 5→6 | 口径升到 2.2（`lint_unquoted_expression` 改了 `assist()` 行为）→ 基线必须重跑 | 口径变更（正确做法） |

**教训**：判定口径的问题应当**一次想清楚**（基础设施问题 / 模型写错 / 业务错 三类），
而不是改一次发现不对再改——这就是「想到啥做啥」的代价。分类表已写进因子表 §2。

---

## 阶段 2：实验

### 测量因子实测（实验前必做，2026-10-15）

**M1：噪声底不是常数——固定 ±3pp 会造假信号。**

基线自带 `--repeat 3`，这本身就是一份免费的噪声实验：同一配置、同一批用例、
同一时间窗内跑 3 次采样，每次算一个聚合通过率。实测（命令：读各基线结果里的
`repeat_semantic` 逐位聚合）：

| 模型 | rep1 | rep2 | rep3 | 极差 | sd | 逐用例翻转数 |
|---|---|---|---|---|---|---|
| GLM-5.3 | 86.7% | 83.3% | 86.7% | **3.4pp** | 1.6 | 7/30 |
| Kimi-K2.6 | 73.3% | 73.3% | 63.3% | **10.0pp** | 4.7 | 4/30 |
| Deepseek-V4.1-Flash（跑到 15/30） | 93.3% | 100% | 100% | 6.7pp | 3.2 | 1/15 |

后果：用 ±3pp 判 Kimi，**纯抖动就会被读成「实验有效」**（假阳）；反过来在 GLM 上
可能把真效应当噪声（假阴）。已修：`runner.repeat_noise_pp()` 从基线自带的
repeat 结构实测极差/sd，`iterate.judge_result()` 取 `max(3pp, 实测极差)` 并把
`noise` / `noise_floor_pp` 写进实验报告。守卫做了变异验证（退回常数 → 目标测试红）。

**M2：翻转的「原因」原先没被记录。**

原实现只保留多数那条的 `attribution`，翻转那次的归因被丢掉——于是
「上游抖动」和「模型不稳定」在记录里长得一样，而两者对结论的影响完全相反。
已修：`runner.aggregate_repeats()` 保留 `repeat_attributions`。
⚠️ **本基线（改动前跑的）没有这个字段**，所以下表实验只能用「逐位聚合率」近似，
不能逐条归因；从下一轮起才可归因。

**M3：`one_shot` 的逐次采样值也没存。** 存的是多数那条的 `first_pass`（单布尔），
所以上面测的是**最终通过率**的抖动，`one_shot` 的真实抖动可能更大（首轮容错为零）。
已列入下一轮补测项，不假装已测。

### 代码审计发现（读代码 + 基线数据，2026-10-15）

**F1：协议段「教」与 lint「拦」不对称。**
`app/services/ai_assist.py:753` 教了 `$if` 的值是表达式本身、不要包 `${}`，
但**没有**教「`$if` 不能与普通键并列」（引擎只返回 `$then`，兄弟键被静默丢掉）。
后者只在 `lint_if_sibling_keys`（同文件 1511–1524）事后拦。
证据：Kimi-K2.6 的 `nested-01` 三轮全部写成兄弟键形态（`att=3`，
`render_fail:[lint_if_sibling_keys] ...（currency）`）——lint 消息两度回喂仍未修正。
**含义**：这类错误靠「报错回喂」救不回来，必须在**提示词里前置教**（杠杆 A）
或给示例（杠杆 G）。实验 1 的第 1、3 个示例正含「`$if` 不能与普通键并列」的显式提示。

**F2：`generate_sql` 的 `prompt_variant` 是死参数。**
`app/services/ai_assist.py:1233` 声明 `prompt_variant: str = "current"`，
但 `generate_sql` 函数体（行 1226–1402，176 行）内**零次使用**——
`prompt_variant` 在模板面（`assist`，默认 `"enhanced"`）用来开关知识映射回喂，
SQL 面则完全没有这个开关。后果：给 `generate_sql` 传 `"enhanced"` 会**静默无效**，
SQL 面也无法做提示词变体 A/B。
**含义**：SQL 面的杠杆 A/C 在动手前必须先补这个开关，否则实验无从下手。

---

### 实验 1：few-shot 池（杠杆 G）—— **预注册（数据到达前写死）**

- **假设**：给系统提示注入 4 条 few-shot 示例（条件头 / 条件字段移除 / 缺省值 /
  **vars 层级条件**）后，两条**稳定**失败消失：GLM-5.3 的 `nested-08`
  （`assert_fail:maintenance#0:eq`，`vars.global.service_mode` 分支）与
  Kimi-K2.6 的 `nested-01`（`render_fail:[lint_if_sibling_keys]`）；
  且**整体一次性通过率提升 ≥ 该模型实测噪声底**。
- **依据**：GLM-5.3 在 30 条里只有 **1 条稳定失败**，就是 `nested-08` 的 vars 层级
  条件——而原有 3 条示例都不覆盖这个形态（第 4 条 `vars_conditional` 正是为此加的）。
  Kimi 的稳定失败 6 条里，`nested-01` 的 `$if` 兄弟键已被 `conditional_header` 覆盖。
- **变体**：`benchmark/variants/fewshot.json` → `{"few_shot": [...]}`；
  示例池在 `benchmark/variants/sections.py::_FEW_SHOT_POOL`。
- **判读门槛（预先写死，不许事后调整）**：
  - 提升 < 实测噪声底（GLM 3.4pp / Kimi 10.0pp）→ **不可判定**，不得宣称有效
  - 必须同时报 `token_in` 变化：few-shot 给**每次调用**加前缀 token，
    若通过率提升不超噪声底而 token 上升，则该变体**净亏**
- **结果**：（待填）
- **判读**：（待填）
- **结论**：（待填）

---

## 阶段 1 遗留

---

## 过程中的自查 bug（诚实记录）

| 时间 | bug | 影响 | 修复 |
|---|---|---|---|
| 阶段 1 中 | `except Exception` 分支硬编码 `upstream:` | 任何异常都剔出分母，**虚高 clean 通过率**（GPT-5.6-Luna 3 条「响应缺少文本」被误剔） | 改走 `_error_class` 按内容分类；基线用新代码重跑 |
| 阶段 1 中（基线运行时） | 故障切换只接了**模板面**，SQL 面走 else 分支裸跑 | SQL 用例在主链路被限流时直接记成模型失败——用户可见的生成面少了一半可用性保证 | 抽 `run_case_with_failover()` 统一两个面 |
| 阶段 1 中（基线运行时） | 切换链路后 `spent += r["effective_input"]`，而 `r` 已被换成备用链路结果 | 主链路那次调用的 token 被静默丢弃 → 预算/token 对比偏乐观 | 加 `effective_tokens()`，`failover_tokens` 记两条腿 |
| 阶段 1 中（基线运行时） | `test_runner_has_failover_on_upstream_failure` 只 grep 源码里有没有 `"fallback"` 字样 | **形状守卫跟着实现烂掉**：SQL 面完全没接 failover 时该测试照样通过，给出假保证 | 换成 `test_failover.py`：注入假 runner 断**调用序列**；两个变异（摘掉 SQL 切换、token 只算一条腿）都只被目标测试抓到 |

> ⚠️ 诚实标注：后三行的修复发生在**基线运行期间**。改动都在 `benchmark/runner.py`
> （评测**执行器**）而非 `app/services/ai_assist.py` / `benchmark/judge.py`（**口径**），
> 且基线进程启动时已把旧模块载入内存，改动对在跑的这一轮**无影响**；新增的 SQL
> 切换路径在模板面基线上不参与计算。口径版本仍是 2.2，未变。

---

## 环境适配：双路由故障转移（用户要求，2026-10-15）

**问题**：`cn:` 路由被网关限流（连续直测 6 次全 `429 queue.full.title`），
而 `global:` 路由正常。一度误判为「我的并发压满队列」（还把并发从 4 降到 2），
实测证明是**路由级**限流。

**做法**（用户要求「cn 和 global 都配上，异常时切另一条链路」）：

```python
route_variants("cn:glm-5.3")    → ["cn:glm-5.3", "global:glm-5.3"]
route_variants("global:gpt-5.5") → ["global:gpt-5.5", "cn:gpt-5.5"]
```

主链路出现 **upstream 类失败**（429 / 超时 / 响应无文本）时，自动用另一条链路重跑同一用例；
结果里记 `failover=True` 与 `primary_attribution`，便于事后区分「本来就能过」与「靠兜底才过」。

**实测可用性**：`global:` 前缀互换对多数模型有效（glm-5.3 / kimi-k2.6 / deepseek-v4.1-flash /
minimax-m3 均通）；`global:deepseek-v4-pro` 无此路由（切换会失败，属正常）。

**基线配置**（双路由）：

| 模型 | 主链路 | 兜底 |
|---|---|---|
| GLM-5.3 | `cn:glm-5.3` | `global:glm-5.3` |
| Kimi-K2.6 | `cn:kimi-k2.6` | `global:kimi-k2.6` |
| Deepseek-V4.1-Flash | `cn:deepseek-v4.1-flash` | `global:deepseek-v4.1-flash` |
| GPT-5.6-Luna | `global:gpt-5.6-luna` | `cn:gpt-5.6-luna` |
| GPT-5.5 | `global:gpt-5.5` | `cn:gpt-5.5` |
