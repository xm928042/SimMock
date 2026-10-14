# AI 助手生成质量闭环设计（基准 v2）

- 日期：2026-10-15
- 状态：待评审
- 继承：`docs/superpowers/specs/2026-08-31-ai-benchmark-design.md`（v1 保留为历史，不删）
- 相关代码：`backend/benchmark/`、`backend/app/services/ai_assist.py`、
  `backend/app/services/ai_knowledge.py`、`backend/app/services/thinking_probe.py`

---

## 1. 背景与问题定性

### 1.1 平台里的 AI 生成面（用户 2026-10-15 明确：不止 SQL）

| 代号 | 面 | 入口 | 系统提示词 | 现有校验 |
|---|---|---|---|---|
| **S1** | 响应模板生成 | `POST /projects/{id}/ai/template-assist` → `assist()` | `build_system_prompt()` | `lint_template` + 真实渲染 + 回喂（≤5 轮） |
| **S2** | SQL 生成 | `POST /projects/{id}/ai/sql-assist` → `generate_sql()` | `build_sql_system_prompt()` | 只读校验 + 在数据源真实试运行 + 回喂 |
| **S3** | 思考开关探测 | `POST /ai-configs/{id}/probe-thinking` → `thinking_probe.py` | 内联 system 串 | JSON 解析 + 探测矩阵 |

三面共用 `resolve_ai_settings()` 与 `_call_llm()`；S1/S2 是用户可见的生成面，S3 是内部能力探测。
v1 基准**只覆盖 S1**，且只覆盖 S1 的一半（见 1.2）。

### 1.2 v1 基准的实证缺陷

证据来自 `backend/benchmark/results/production_mt4000_enhanced__full.json`（2026-09-01 全量）。

**缺陷一：语义层从未被执行。** 用例 schema 定义了 `must_contain`，20 条用例全都写了，
但 `runner.py` 从头到尾没有读取该字段——它只记录 `render_ok`（模板能否渲染）。
即「模板渲染成功」被当成了「需求被满足」，两者并不等价。

**缺陷二：断言口径自相矛盾。** 手动执行这 20 组断言后可见两类混用：

| 用例 | must_contain 条目 | 实际含义 |
|---|---|---|
| `simple-01` | `"code": 0` | 模板子串（且对空格敏感，模型写 `"code":0` 即误判） |
| `simple-02` | `"order_no": "A20260831001"` | **渲染结果值**，模板里根本不会出现 |
| `complex-04` | `"headcount": 2` | **渲染结果值**（模板是 `${len(dept.members)}`） |

两类口径混在同一字段里，即使把断言接进 runner 也判不准。

**缺陷三：用户痛点零覆盖。** 现有 20 条中仅 `adversarial-01` 一条使用请求头，
且是单层 `$if`。用户反馈的「`$if` 里再判断头部信息」这类**嵌套条件组合没有任何用例**。

**缺陷四：基线水平（2026-09-01）。** `render_ok` 18/20、首轮 15/20；
两条失败为 `adversarial-05`（100 条 × 8 字段，`max_tokens` 截断）与 `multidim-03`（路径参数）。

### 1.3 结论

用户描述的「漏需求 / 不符合需求 / 不符合系统写法规则」在当前基准下**原理上不可见**：
没有语义判定，也没有覆盖该类场景的用例。本设计要补的正是这两层。

---

## 2. 目标

### 2.1 目标

1. **让「需求是否被满足」可机械判定**：渲染输出经断言层判定，零 LLM token。
2. **让嵌套条件 / 头部判断类场景可量化**：新增探针化用例，直接测「分支是否真的分叉」。
3. **提升 S1 提示词质量**，并在迭代中同步加固引擎侧护栏（lint / 回喂 / 知识条目）。
4. **覆盖 S2（SQL）**：建立 SQL 面的用例与判定，纳入同一闭环。
5. **降低 token 消耗**（用户 2026-10-15 追加，与质量并列为一级目标，见 §7）。

### 2.2 验收线（用户 2026-10-15 选定）

口径先明确，避免歧义：

- **困难档（S1 模板面）** = `complex`(6) + `multidim`(4) + `adversarial`(6) + `nested`(10) = 26 条
- **简单档（S1 模板面）** = `simple`(4)
- **S2 SQL 面** = `sql`(6)（单独统计，不与 S1 混算）

**2026-10-15 审计修订**：原设计用「聚合口径」设单一门，经审计发现自相矛盾且不可达——
26 条 × 5 模型 = 130 个样本，「三轮内 100%」要求 130/130 全过，
连最弱模型都必须解出 `nested-04`（三层嵌套），这与「弱模型不达标是选型信息」直接冲突。
故拆成**五个互不冲突的门**：

| 门 | 口径 | 目标 | 作用 |
|---|---|---|---|
| **G1 提示词质量门** | 强模型组 × 困难档，首轮语义通过率 | ≥ 90% | 衡量提示词本身 |
| **G1' 提示词稳定门** | 强模型组 × 困难档，三轮内语义通过率 | 100% | 衡量回喂/护栏能否兜住 |
| **G2 选型矩阵** | 全部参与模型 × 全档 | **不设门**，照实输出 | 回答「哪个模型适合接 AI 助手」 |
| **G3 能力地板** | 「≥80% 参与模型都失败」的用例清单 | 应为空 | 与模型强弱无关的**真缺口** |
| **G4 token 门** | 同 harness 重跑基线的 token/用例 | 下降 ≥ 20% | 见 §8.2 |
| **G5 CI 门** | 断言层/判定层单测 | 全绿 | 防回归 |

- **强模型组** = 迭代轮代表模型里最强的 2–3 个，选定后写死进结果 JSON 的 `config` 字段
  （否则分母随 `--preflight` 漂移，门不可复现）。
- **G1' 只在终评测一次**（`--max-attempts 3`）。迭代轮用 `--max-attempts 1` 只测 G1。
  原因：`assist()` 的重试只由 lint/渲染失败触发，断言失败对它不可见——
  G1' 实际由**引擎侧护栏**（§9）决定，不是提示词，故其优化归属护栏任务而非提示词任务。

### 2.3 非目标（YAGNI）

- 不改前端、不改 S1/S2 的接口契约与返回结构
- 不引入新依赖
- 不做在线 A/B（离线基准足够）
- 不改 `_call_llm` 的协议适配层
- 不为 S3 建基准（内部探测面，收益低；仅在提示词评审时顺带看一眼）

---

## 3. 总体架构（三层）

```
用例层 (cases/*.json)          判定层 (assert layer)           迭代层 (loop)
  用例 = 需求 + N 个探针   →    渲染 → 逐探针断言 → 归因   →   变体 → 跑 → 归因 → 改 → 复跑
  每个探针 = 上下文 + 期望      纯机械，零 LLM token            收敛判据见 §7.3
```

三层解耦：换用例不改判定，换判定不改用例，换提示词只动变体。

---

## 4. 用例层：schema v2（探针化）

### 4.1 探针模型（治「漏需求」的核心机制）

一条用例带 **N 个探针**；每个探针 = 一个请求上下文 + 对该上下文**渲染输出**的机械断言。

以用户举的场景为例，新增用例 `nested-01`：

> 需求：请求头 `X-Vip` 为 `true` 时返回 `tier=vip`、`discount=0.8`；
> 且当 body 里 `level` 为 `gold` 时额外给 `gold_only=true`；其余情况返回 `tier=normal`。

| 探针 | 请求上下文 | 渲染输出期望 |
|---|---|---|
| `vip-gold` | `X-Vip:true`, `body.level=gold` | `$.tier=="vip"` 且 `$.gold_only==true` |
| `vip-silver` | `X-Vip:true`, `body.level=silver` | `$.tier=="vip"` 且 `$.gold_only` **不存在** |
| `anon` | 无 `X-Vip` | `$.tier=="normal"` |

外加跨探针断言：`distinct($.tier over [vip-gold, anon])`。

模型若忽略头部、漏掉内层 `gold` 分支、或分支写反，必有一个探针机械失败。
**「漏需求」由此从不可见变为可量化**——这是整个方案的地基。

### 4.2 用例 schema v2

```json
{
  "version": 2,
  "tier": "nested",
  "cases": [
    {
      "id": "nested-01",
      "tier": "nested",
      "surface": "template",
      "mode": "json",
      "intent": "……（原样自然语言需求）",
      "probes": [
        {
          "name": "vip-gold",
          "context": {
            "method": "POST", "path": "/orders",
            "headers": {"X-Vip": "true"},
            "body": {"level": "gold"}
          },
          "sample_vars": {},
          "expect": [
            {"path": "$.tier", "op": "eq", "value": "vip"},
            {"path": "$.gold_only", "op": "eq", "value": true},
            {"path": "$.discount", "op": "type", "value": "number"}
          ]
        }
      ],
      "cross_probes": [
        {"op": "distinct", "probes": ["vip-gold", "anon"], "path": "$.tier"}
      ],
      "notes": "为什么这么设计、这条用例在考什么"
    }
  ]
}
```

- `surface`: `template`（S1）| `sql`（S2）
- v1 的 `must_contain` 字段**废弃**，由 `expect` 取代；v1 用例文件保留为历史，
  v2 用例写在新目录 `cases/v2/`，runner 只读 v2（避免新旧混跑）。
- `probes[].sample_vars` 供 S1 引用数据银行变量的场景使用。

### 4.3 断言 DSL（确定性，零 LLM token）

对**渲染输出**（json 模式解析为对象；text 模式为字符串）执行：

| op | 语义 | 适用 |
|---|---|---|
| `eq` / `ne` | 值相等 / 不等（JSON 类型严格，`0 != "0"`） | 两者 |
| `type` | JSON 类型名（`string`/`number`/`boolean`/`object`/`array`/`null`） | json |
| `exists` / `absent` | 路径存在 / 不存在 | json |
| `len_eq` / `len_gte` / `len_lte` | 长度比较 | json(数组/对象/字符串) |
| `contains` / `not_contains` | 子串包含 | text / json 字符串值 |
| `regex` | 正则 `search` 命中 | 两者 |
| `one_of` | 值属于给定集合 | 两者 |
| `distinct` | **跨探针**：指定路径的值两两不同（专测「分支确实分叉」） | json |

`path` 用 JSONPath 子集（`$.a.b[0].c`）；**不引入 jsonpath-ng 依赖**
（记忆：本地曾缺该库），用约 40 行纯 Python 实现，仅支持点号/方括号/索引。

### 4.4 用例集构成

| 档 | 条数 | 来源 | 说明 |
|---|---|---|---|
| `simple` | 4 | v1 迁移 | 全部改写为 `expect` 断言 |
| `complex` | 6 | v1 迁移 | 同上；修正 `complex-04` 的错误口径 |
| `multidim` | 4 | v1 迁移 | 同上 |
| `adversarial` | 6 | v1 迁移 | 同上 |
| **`nested`** | **10** | **新增** | 嵌套条件组合（清单见 4.4.1） |
| **S2 SQL** | **6** | **新增** | 见 4.5 |
| 合计 | **36** | | S1 困难档 26 条 + S2 6 条（统计口径见 §2.2） |

`nested` 档 10 条全部探针化，每条 ≥2 探针（一条覆盖「条件成立」，一条覆盖「条件不成立」）。

#### 4.4.1 `nested` 档 10 条场景清单（用户 2026-10-15 确认：1+2+3 全要）

| # | 场景 | 考察点 |
|---|---|---|
| N1 | `$if` 内再判请求头（`$if` 嵌套 `$if`，两层都读 `request.headers`） | 用户主诉场景：条件里再判头部 |
| N2 | `$switch` 嵌 `$repeat`（分支体是重复数组） | 指令嵌套位置正确性 |
| N3 | `$repeat` 内 `$if`（每个元素按条件给不同字段） | 循环体内分支 |
| N4 | 三层条件嵌套（`$if` → `$switch` → `$if`） | 深层嵌套 |
| N5 | 条件 + 头部 + query 三源混合判定 | 多来源条件组合 |
| N6 | `$set` 变量 + 嵌套 `$if` 组合（变量参与内层条件） | 变量与分支交互 |
| N7 | **faker 函数 + 嵌套 `$if`**（如 `faker.name()` 生成的值按条件改写） | 用户补充：faker 混入嵌套 |
| N8 | **数据银行变量 + 嵌套条件**（`vars.global.*` / `vars.interface.*` 参与内层判定） | 用户补充：其余变量混入 |
| N9 | **faker + `$repeat` + `$switch` + `$set` 综合复杂场景**（多机制叠加） | 用户补充：混个复杂场景 |
| N10 | 嵌套条件 + `default()` 兜底 + 字段缺失分支 | 缺失值下的分支正确性 |

N7/N8/N9 需在用例里给出 `sample_vars`，保证变量有确定值、断言可机械判定。

### 4.5 S2（SQL）用例

SQL 面的判定与 S1 不同：不渲染模板，而是**在真实数据源上执行**并断言结果形态。

- 数据源：`mockplat_data_sources.id=4`「开发库 (mockapi)」（MySQL 127.0.0.1:13306），
  表结构已知且稳定。
- 探针：`{"intent": "...", "datasource_id": 4, "expect": [...]}`，断言对象为**查询结果**：
  - `run_ok`：必须真实跑通（隐含只读闸门已过）
  - `columns_eq`：返回列名集合**等于**期望（不是 include）
  - `rows_eq` / `rows_lte` / `rows_gte`：行数
  - `has_limit`：语句含 LIMIT（分页类用例）
  - `capture_max` / `capture_path_prefix`：建议条数 ≤3 且 `path` 以 `$.rows` 开头

⚠️ **`row_count` 是被截断的（审计实测）**：`step_runner.py:1847` 是
`row_count = len(sliced)`，而 `sliced = list(records)[:max_rows]`，
`generate_sql` 调用时传 `max_rows=20`。所以 `rows_lte: 20` 这类断言**恒真**，
抓不到「漏 WHERE」。行数断言必须改用：
① `rows_eq` 对小结果集断精确值；或
② 另开一条不带上限的计数查询取真实行数。

- 6 条覆盖：单表查询 / 条件过滤 / 聚合 / JOIN / 排序分页 / COUNT。
- **SQL 参考必须真在 id=4 上跑一次**并校验断言通过——
  S1 享有的「防过严」校准守卫在 S2 不能缺失。
- **不做**：SQL 结果值精确断言（数据会变），只断形态、行数与只读性。

---

## 5. 判定层

### 5.1 判定流程

```
模板字符串 ──lint──> 渲染(逐探针) ──断言(逐探针) ──> 判定结果
                │                        │
                └─ 失败即归因              └─ 失败即归因
```

- 逐探针独立渲染（同一模板，不同 `context`）。
- 探针内断言**全过**才算该探针通过；**全部探针通过**才算该用例语义通过。
- 语义通过率与渲染通过率**分开统计**（渲染过但断言挂 = 正是要抓的「不符合需求」）。

### 5.2 归因码（机械，零 token）

| 归因码 | 触发 |
|---|---|
| `render_fail:lint:<code>` | `lint_template` 命中 |
| `render_fail:<TemplateRenderError.code>` | 引擎渲染异常 |
| `assert_fail:<probe>#<idx>:<op>` | 断言不匹配（含 `distinct` 跨探针失败） |
| `parse_fail:<kind>` | 信封解析失败 |
| `upstream:<...>` | 上游错误 |
| `timeout` | 超时 |
| `ok` | 全过 |

归因码是迭代的输入：`assert_fail` 分布直接告诉我们「哪类需求最常被漏」。

### 5.3 语义通过率口径

- **首轮语义通过率** = 首轮生成即全探针通过的用例数 / 用例总数
- **N 轮内语义通过率** = 第 N 轮内任一轮全探针通过的用例数 / 用例总数
- 两者都按 §2.2 的聚合口径统计

---

## 6. 执行器 runner v2

### 6.1 模型选择（v1 缺失的能力）

v1 写死 `project_id=None`，只能走公共配置/env，**无法选模型**。v2：

- `--provider <name|id>`：从 `mockplat_ai_configs` 读行，
  用 `secret_box.decrypt_secret` 解出 Key，组装 `override={base_url,api_key,model,api_format,timeout_s}`
  传给 `assist(override=...)` / `generate_sql(override=...)`。
- `--provider all`：遍历全部 `is_enabled=1` 的行（预筛后跑可用的）。
- 模型名与 id 都可匹配；结果文件名用配置名（含中文时转拼音/序号，避免路径问题）。

### 6.2 并发与限流

- `--concurrency N`（默认 4）：`asyncio.Semaphore` 控制并发。
- 429 / 5xx 指数退避（1s→2s→4s，最多 3 次），复用 `_call_llm` 已有的可重试判定。
- **上游是本地代理 127.0.0.1:7863，会限流**（记忆：并行会话曾撞 429），
  故默认并发保守，且失败不拖垮整轮。

### 6.3 可用性预筛

`--preflight`：先用 1 条最便宜用例（`simple-01`）探每个模型。
坏模型（超时 / 上游无此模型 / 无文本内容）标 `N/A` 并写入结果，不进入全量。
理由：池中已知有若干不可用模型（如 `global:gpt-6-sol` 纯思考无文本、`global:deep-model` 上游无此模型），
预筛避免为它们白烧 token。

### 6.4 结果 schema v2

```json
{
  "config": "glm-5.3",
  "stage": "full",
  "surface": "template",
  "results": [
    {
      "case_id": "nested-01",
      "tier": "nested",
      "render_ok": true,
      "semantic_ok": false,
      "first_pass": false,
      "attempts": 2,
      "probes": [
        {"name": "vip-gold", "render_ok": true,
         "asserts": [{"index": 0, "ok": true}, {"index": 1, "ok": false}]}
      ],
      "attribution": "assert_fail:vip-gold#1:eq",
      "elapsed_s": 12.3,
      "token_in": 3120, "token_out": 180,
      "rounds": [ ... ]
    }
  ]
}
```

### 6.5 CLI

```
runner.py --stage screen|full            # 粗筛 5 条 / 全量
          --provider <name|id|all>       # 模型选择（v2 新增）
          --surface template|sql|all     # 生成面（v2 新增）
          --concurrency 4                # 并发（v2 新增）
          --preflight                    # 可用性预筛（v2 新增）
          --max-attempts 1|3             # 迭代轮用 1（省 token），终评用 3
          --variant <name>               # 提示词变体（v2 新增）
          --replay                       # 只重判已有模板，不调 LLM（v2 新增，见 §7.4）
          --tier <csv>
```

---

## 7. 迭代层

### 7.1 提示词段落化：把提示词从「函数」变成「数据」（审计后新增）

现状 `build_system_prompt` 是**命名段落的顺序拼接**：
回复协议 → 语法速查 → `function_names_line()` → `select_functions()` →
`select_knowledge()` → 补充说明 → mode 块。这意味着一件关键的事：
**变异可以零 LLM 机械枚举**。

- 新增 `backend/benchmark/variants/sections.py`：把上述段落拆成**命名有序段落**。
- 变体 = `variants/<name>.json`：`{"sections": [...], "order": [...]}`，
  **声明式**，不写 Python，于是变异可机械生成。
- 变异算子（全部零 LLM）：
  1. **段落开关**——关掉某段（如示例段）
  2. **段落压缩**——函数目录三档降级：全量签名 → 仅本次 intent 命中的函数 → 仅函数名
  3. **段落顺序**——**只允许在尾部追加或裁剪整段，禁止对稳定前缀重排**（见 §8.4）

> 为什么这是关键改动：业界方法（DSPy / OPRO / APE）用 LLM 生成候选，
> 是因为它们的评测信号是**主观的**，必须靠 LLM 裁判。本场景的评测信号
> **完全机械可判定**（渲染 + 断言 + 归因），用 LLM 去生成候选，
> 等于把钱花在本可零成本枚举的维度上。

### 7.2 机械搜索（Hyperband / successive halving，审计后新增）

```
轮 1：K=8 个机械变体 × 3 模型 × 8 条判别性用例   ≈ 192 次调用
轮 2：Top 4         × 5 模型 × 26 条困难用例     ≈ 520 次调用（可选）
轮 3：冠军          × 5 模型 × 36 条全量         ≈ 180 次调用
```

对照原设计（5 模型 × 36 用例 = 180 次调用，**只探索 1 个配置**）：
**同样的成本，探索 8 个配置**。

- **8 条判别性用例**由基线归因机械选出：优先取「部分模型过、部分模型挂」的用例
  （区分度最高）；全挂或全过的用例判别力低。
- 选择判据用**逐用例帕累托**，不用标量阈值：比较两个变体时逐用例比 pass/fail，
  只有「赢的用例数 > 输的用例数」才算改进。这同时解决聚合掩盖与阈值低于噪声两个问题。

### 7.3 反思器（ProTeGi / GEPA-lite，审计后新增）

段落消融改不了**散文措辞**（例如「`$if` 里不要包 `${}`」这句该怎么写才让弱模型记住）。
交给一次廉价模型调用：

- 输入 = 失败探针列表 + 归因码直方图 + 当前段落文本
- 输出 = 修改后的段落文本
- 一轮 1 次调用，成本可忽略；结果落成一个新变体，进下一轮搜索。

### 7.4 收敛判据（审计后修订）

满足以下全部即停：

1. **G1**：强模型组困难档首轮语义通过率 ≥ 90%（§2.2）
2. **G3**：能力地板清单为空（没有「≥80% 模型都失败」的用例）
3. **配对净变化**：连续两轮「fail→pass 的用例数 − pass→fail 的用例数」≤ 1
4. **G4**：token/用例相对**同 harness 重跑的基线**下降 ≥ 20%

**为什么不用「提升 < 1 个百分点」**：130 个样本里 1pp = 1.3 个用例，
但样本**不独立**（弱模型会成片挂同一档），有效样本量接近用例数（26），
SE ≈ 5.9pp——**1pp 比噪声底低约 6 倍**，会在纯噪声上必然触发，
是「提前停止生成器」而非噪声护栏。配对比较对同样样本量的灵敏度远高于聚合率差。

**为什么 G1'（三轮 100%）不在这里**：见 §2.2——迭代轮用 `--max-attempts 1`，
而 `assist()` 的重试只由 lint/渲染失败触发，断言失败对它不可见；
G1' 实际由**引擎侧护栏**（§9）决定，故归护栏任务。

### 7.5 `--replay`（省 token 的关键）

对**同一批已保存的模型原始回复**重跑判定层（换断言、换归因逻辑）时，
零 LLM 调用。用途：

- 调试断言器本身
- 用例加断言后回判历史结果
- 分析口径调整

`results/` 里保存了每轮的 `output`（原始回复），`--replay` 直接读它。

---

## 8. Token 效率（用户追加的一级目标）

### 8.1 评测过程本身省 token

| 手段 | 效果 |
|---|---|
| 断言 / 归因 / 聚合 / 报告全为纯 Python | 零 token |
| 迭代轮 `--max-attempts 1` | 省去回喂重试的 token |
| 迭代轮只用 5 模型 | 对比全池省约 80% |
| `--preflight` 剔除坏模型 | 不为坏模型烧 token |
| `--replay` 重判 | 零调用 |
| 结果缓存：`(provider, system_prompt_hash, user_prompt_hash, max_tokens)` 命中即复用 | 重跑同一配置零调用（注意：变体搜索里每个新变体都是 cache miss，对最贵的迭代环节收益有限） |

### 8.2 基线必须用同一 harness 重跑（审计 Critical）

原设计「token/用例相对 2026-09-01 基线下降 ≥ 20%」**不可比且不可达**。四项实测证据：

| 不可比因素 | 实测证据 |
|---|---|
| 提示词体量涨了约 6 倍 | 基线提交 `f1df4bf` **无 `faker_doc.py`**、`manual.py` 仅 **109 行**；现在 329 + 830 行、**407 个函数** |
| 函数目录占提示词绝大部分 | 实测 `build_system_prompt` **15,224 字符**，`function_names_line()` **13,214 字符 = 86%** |
| `max_tokens` 口径变了 | 基线走 `_benchmark_max_tokens=4000`；新 runner 改由配置行提供 |
| `token_in` 口径是「最后一轮」 | 基线 `max_attempts=3` vs 迭代轮 `1`，测的不是提示词大小 |

**改法**：基线用**同一个 harness** 当场重跑（`--variant baseline --max-attempts 1`）；
2026-09-01 那份文件只保留作**质量**历史参考，**不作为 token 基线**。

### 8.3 生产提示词瘦身：函数目录是最大单点

原设计猜「示例与知识条目可能冗余」——**指错了目标**：实测函数目录占 **86%**。
最高价值实验是**函数目录降级**（§7.1 变异算子 2）：全量签名 → 仅命中 → 仅函数名。
这一项就足以让 20% 目标从「不可达」变「可达」。**它必须是第一个消融变体。**

- 度量：逐用例 `token_in` / `token_out` / `cached_tokens` / `effective_input`，按档聚合。
- 注意：`token_in` 必须落进结果结构——原计划的结果字典漏了这两个字段。

### 8.4 前缀缓存已在生效，禁止重排稳定前缀（审计 Critical）

实测基线每轮 usage 都带 `prompt_tokens_details.cached_tokens`
（样例轮 `cached_tokens: 1024 / prompt_tokens: 1781`，即 **57% 输入命中缓存**）。

- 因此 `token_in`（原始 `prompt_tokens`）**不是计费成本**；
  结果必须同时上报 `effective_input = prompt_tokens - cached_tokens`。
- **缓存是前缀匹配的**：重排会击穿前缀缓存，提示词在原始 token 上变短了、
  **实际账单反而更高**。故 §7.1 的变异算子 3 限定为「只在尾部追加或裁剪整段」。

### 8.5 token 预算硬停

迭代过程必须有数字预算：runner 加 `--budget-tokens`，累计超预算即硬停并写部分结果。
粗估一轮 5 模型 × 36 用例 × 约 6,000 输入 token ≈ **108 万输入 token/轮**，多轮即数百万。
（遵循用户常驻约束：累计超预算降级纯机械层。）

### 8.6 本设计自身的 agent token 预算

- 探索阶段用 `grep`/切片读文件，不 Read 全量（已遵循）。
- 迭代轮与终评由 `runner.py` 机械执行，**不消耗 agent token**；
  变异由 §7.1/7.2 **机械枚举**，也不再消耗 agent token——这是本次审计修订的最大收益。
- **参考模板改由最强模型生成候选 + 机械校验**，取代原设计「人写 10 份嵌套参考模板
  再逐条校准」的无界 agent 往返（约 36 次调用 vs 无界人工循环）。
- 分析阶段只读聚合后的 JSON 摘要，不读原始逐轮输出。

---

## 9. 引擎侧护栏（用户选定范围内）

### 9.1 `lint_template` 扩充

按实测归因新增确定性规则（仅新增「永远非法」的形态，避免误伤）：

- 嵌套位置错误：`$if`/`$switch` 出现在非法位置（如作为数组非首元素）
- `$repeat` 未放数组首元素
- `$switch` 值非数组
- 头部键大小写/写法（`request.headers.xxx` 应走 `['X-Xxx']` 形态时给出提示）

每条新规则必须配**变异验证**（记忆：形状守卫断言会跟着实现烂掉）：
构造一个触发样本 + 一个合法样本，确认前者被抓、后者不误伤。

### 9.2 回喂提示按归因精准化

现状：回喂文本是固定话术 + 关键词检索的语法细则。
改进：按 §5.2 的归因码映射到**针对性**细则（如 `assert_fail:*:absent` → 注入「条件分支应移除字段」细则），
减少无关细则注入 → 同时省 token。

### 9.3 知识条目重写

`ai_knowledge.py` 的 `_BUILTIN_ENTRIES` 中 7.4/7.5/7.6（`$if`/`$repeat`/`$switch`）
补充**嵌套组合**要点；条目正文与 `docs/user-manual.md` §7 保持同源。

---

## 10. 产物与归档

| 产物 | 路径 |
|---|---|
| 本 spec | `docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md` |
| 实施计划 | `docs/superpowers/plans/2026-10-15-ai-assist-quality-loop-plan.md` |
| v2 用例 | `backend/benchmark/cases/v2/*.json` |
| 断言层 | `backend/benchmark/asserts.py` |
| runner v2 | `backend/benchmark/runner.py`（原地升级） |
| 提示词段落化 | `backend/benchmark/variants/sections.py` |
| 提示词变体（声明式） | `backend/benchmark/variants/*.json` |
| 机械搜索 | `backend/benchmark/search.py` |
| 反思器 | `backend/benchmark/reflect.py` |
| 逐轮结果 | `backend/benchmark/results/<provider>__<variant>__<stage>.json` |
| 终报 | `docs/superpowers/reports/2026-10-15-ai-assist-benchmark-v2.md` |
| 选型矩阵 | 终报内（全池 × 36 用例） |

---

## 11. 风险与对策

| 风险 | 对策 |
|---|---|
| 7863 代理限流 / 模型波动导致假失败 | 预筛 + 退避重试 + 失败标 `upstream` 不计入语义分母 |
| 断言过严导致「合理实现被判失败」 | 断言只断需求**显式要求**的字段；合理多形态用 `one_of`；每条用例写 `notes` 说明判定理由 |
| 用例作者（我）把需求理解错 | ⚠️ **审计指出原对策不成立**：用作者自己写的参考模板去验证作者的断言，作者若误读需求并写出一致误读的模板，校准照样绿。故 nested 档 10 条另加**双实现校验**（同一需求由第二个独立写法也通过断言）；且参考模板改由最强模型生成候选（§8.6），其误读方向与作者不同，可交叉暴露 |
| 函数目录占 86%，但它是 `lint_template` 白名单的来源 | 消融变体必须保证 lint 白名单**独立于注入内容**（白名单从 `list_functions()` 取，不依赖提示词文本），否则降 token 会同时削弱护栏 |
| `--provider all` 撞到无 Key 行 | `list_providers` 增加 `api_key_enc IS NOT NULL` 过滤（实测启用 38 行里有纯模板行无 Key） |
| `_benchmark_max_tokens` 全局钩子压过 override | 新 runner 不再设该钩子；同进程内若残留会静默改变 `max_tokens` |
| 27 模型全池耗时过长 | 迭代轮只用 5 模型；全池只在收敛后跑一次；并发 + 断点续跑 |
| 提示词改动引入回归 | 每轮改动独立 commit + 复跑对比；简单档作为回归地板 |
| 改动与在途未提交改动冲突 | 落地前 `git status` 复查；AI 相关文件当前干净（已核） |

---

## 12. 测试与验证

| 层 | 测试 | 成本 |
|---|---|---|
| 断言层 `asserts.py` | 单元测试：每个 op 的正/反例；JSONPath 子集解析边界 | 零 token |
| 判定层 | 单元测试：探针全过/部分挂/全挂 → 用例判定的三态 | 零 token |
| 归因 | 单元测试：每类归因码各构造一例 | 零 token |
| runner | mock LLM 响应（假 `_call_llm`）验证管线 | 零 token |
| lint 新规则 | 变异验证（触发样本 + 合法样本） | 零 token |
| 机械搜索 | 单元测试：段落枚举、Hyperband 淘汰、帕累托比较（假判定结果） | 零 token |
| 端到端 | 真实 1 模型 × screen 用例，确认闭环 | 少量 token |

⚠️ **CI 门（审计 I6）**：`backend/pyproject.toml:40` 是 `testpaths = ["tests"]`，
裸跑 `pytest` **不会收集** `benchmark/tests/`——新增的 4 个测试文件永不进 CI。
必须改成 `testpaths = ["tests", "benchmark/tests"]`，或加一条显式 CI 命令。
另外 Global Constraints 里「断言层零依赖」的措辞应改为「**不依赖数据库连接**」——
`asserts.py` 确实零依赖，但 `judge.py` / `providers.py` / `runner.py` 传递依赖 `app.config`，
需要 `backend/.env` 或 `MOCKAPI_*` 环境变量存在。

---

## 13. 评审结论（2026-10-15 用户已确认）

| 确认点 | 结论 |
|---|---|
| §2.2 验收口径 | ~~**聚合口径**~~ → **审计后改为三门制**（G1 强模型质量门 / G2 选型矩阵 / G3 能力地板），原聚合口径自相矛盾且不可达，见 §2.2 |
| §4.4 `nested` 档 | **扩到 10 条**：保留原 6 条，并补 faker 函数、数据银行变量（`vars.global`/`vars.interface`）混入嵌套条件的场景，外加一条多机制叠加的复杂场景（清单见 4.4.1） |
| §4.5 S2 SQL | **纳入首轮**：S1 模板面与 S2 SQL 面同时建用例、同时入闭环 |
| §8.2 提示词结构 | **允许改结构**，但**审计后限定**：只允许在尾部追加/裁剪整段，**禁止重排稳定前缀**（会击穿前缀缓存，见 §8.4） |

用户 2026-10-15 追加的一级目标：**在保质的前提下尽可能减少 token 消耗**（见 §8）。

## 14. 审计修订记录（2026-10-15）

用户要求「先审计再动手」。独立 subagent 审计后的修订，逐条已由本人复核：

| 编号 | 审计发现 | 我的复核 | 修订 |
|---|---|---|---|
| C1 | token 基线不可比 | ✅ 实测：基线无 `faker_doc.py`、`manual.py` 109 行；现提示词 15,224 字符、函数目录占 **86%** | §8.2 改为同 harness 重跑基线 |
| C2 | 「三轮 100%」与聚合口径矛盾且不可达 | ✅ 逻辑成立（130 样本全过 = 每个模型满分） | §2.2 改为三门制 |
| C3 | 「<1pp 即停」低于噪声底约 6 倍 | ✅ 算术成立（1pp=1.3 用例，SE≈5.9pp） | §7.4 改为配对净变化 |
| C4 | 判据 2 在迭代轮测不到，实由护栏决定 | ✅ 读码确认 `assist()` 重试只由 lint/渲染触发 | §2.2 G1' 归护栏任务 |
| C5 | SQL 断言 3/6 恒真 | ✅ 实测 `step_runner.py:1847` `row_count=len(sliced)`，`max_rows=20` | §4.5 改 `rows_eq`/计数查询 + SQL 参考必须真跑 |
| I1 | 函数目录占 86% 未被列为优化目标 | ✅ 同 C1 | §8.3 列为第一个消融变体 |
| I2 | 前缀缓存已在生效，重排会击穿 | 未独立复测（采信） | §8.4 禁止重排稳定前缀 |
| I5 | 校准不防「需求读错」 | ✅ 逻辑成立 | §11 加双实现校验 |
| I6 | benchmark 测试永不进 CI | ✅ 实测 `testpaths = ["tests"]` | §12 加 CI 门 |
| Q1/Q2 | 计划 9:1 偏测量，「自迭代」无载体 | ✅ 逐 Task 归类成立 | §7.1-7.3 新增段落化 + 机械搜索 + 反思器 |

用户对 Q1/Q2 的裁决：**采纳机械搜索层**；对 C2 的裁决：**拆成三个门**。
