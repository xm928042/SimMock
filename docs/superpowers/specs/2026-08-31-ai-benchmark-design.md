# AI 生成基准评测与调优体系设计（2026-08-31）

## 背景与目标

AI 模板生成当前痛点（实测归因）：

| 现象 | 根因 | 维度 |
|---|---|---|
| `[template_syntax_error] expected name or number` | AI 语法错触发回喂重试，最多 3 轮 × 每轮 30-60s | 效率 / 质量 |
| `AI 返回内容无法解析为 JSON` | 已有三级解析兜底，极端输出仍可能 | 鲁棒性 |
| 单轮 30-60s | ark-code-latest 为思考类模型 | 模型行为 |
| max_tokens=4000 未经验证 | 大输出可能截断、小输出可能不够 | token 效率 |

目标（多维度）：提升**效率**（轮次/耗时）、**质量**（通过率）、**鲁棒性**（错误率与自愈）、
**token 效率**、**可扩展性**（新增功能后可回归验证）。

## 总体方案：两阶段漏斗 + 角色接力编排

### 阶段

- **A 设计**：用例工程师定稿 20 条用例；参数网格师定 12 配置网格
- **B 粗筛**：runner 跑 5 代表用例 × 12 配置（机械执行，零 agent token）
- **C 分析**：数据分析师淘汰差配置；鲁棒性/提示词工程师按错误分布精修 enhanced 回喂
- **D 精评**：top2 配置 × 全量 20 用例（top2 选择标准：粗筛 3 轮通过率优先，
  通过率相同比平均耗时；与当前基线重合则基线自动占一席）
- **E 落地**：最优配置写入 `app/services/ai_assist.py` 默认值 + 报告归档

### 评测配置网格（12 配置）

| 维度 | 取值 |
|---|---|
| thinking | enabled / disabled（ark thinking 参数；上游不支持则该配置记 N/A 并作为结论） |
| max_tokens | 2000 / 4000 / 8000 |
| prompt 变体 | current / enhanced（enhanced：回喂时按错误类型差异化注入——语法错只喂语法速查） |
| temperature | 固定 0.2（本轮不做变量） |

### 指标

- 首轮通过率、3 轮内通过率、平均轮次
- 每轮/总计耗时（P50/P95）、token 用量（上游 usage 字段）
- 错误类型分布：template_syntax_error / json_parse / max_tokens 截断 / 未通过（3 轮耗尽）/ 其它

### 验收线

最优配置对比当前基线（thinking 默认 + max_tokens 4000 + current prompt）：

1. 3 轮通过率不下降
2. 平均耗时：**不设下限，越高越好**——报告如实写明实际降幅
3. token/用例下降 ≥20%

未达标项如实写入报告，不粉饰。

## 基准资产（backend/benchmark/）

```
benchmark/
├── schema.json            # 用例 schema（含 version，向前兼容）
├── cases/
│   ├── simple.json        # 4 条：固定数据/单字段回显/纯函数调用
│   ├── complex.json       # 6 条：repeat+switch+set 组合/条件嵌套循环/深嵌套结构
│   ├── multidim.json      # 4 条：多字段依赖/前置步骤变量/函数混用/深路径访问
│   └── adversarial.json   # 6 条：历史错误模式（$if 包${}、$switch 对象写法、
│                          #   $repeat 位置错、中文标点表达式、大 list 截断、歧义描述）
├── runner.py              # 评测执行器
└── results/               # 逐轮结果 JSON（按 <config>__<stage>.json 命名）
```

用例字段：`id / tier / intent / context(method, path, query, headers, body, path_params) /
sample_vars / validate(mode, must_contain) / notes`。

runner 行为：

- 进程内直调 `app.services.ai_assist.assist()`（跳过 HTTP 层，真实 LLM 调用）
- 逐轮采集：每轮 error / 耗时 / usage、最终 render_ok、token 总量
- 单用例超时 600s 保护；断点续跑支持（已完成用例跳过）
- `--stage screen|full`、`--config <name>`、`--tier` 过滤参数

## 多角色 agent 编排（Workflow 工具）

| 角色 | 职责 | 产出 |
|---|---|---|
| 用例工程师 | 定稿 20 条用例，抽样本地试运行验证可判定 | cases/*.json |
| 参数网格师 | 12 配置网格定义与 runner 参数 | 网格 JSON |
| 数据分析师 | 粗筛/精评结果对比分析、淘汰建议、终报 | 分析报告 |
| 鲁棒性工程师 | 错误分布归因、enhanced 回喂策略与提示词强化 | prompt 变体 |
| 落地执行 | 最优配置写入代码默认值 + 报告归档 | diff + 报告 |

评测执行本身是机械脚本（runner），不消耗 agent token。

## 落地方式

- 最优 thinking/max_tokens 写入 `ai_assist.py` 的 `_call_llm` 默认 payload
- enhanced 回喂策略（若胜出）写入 `assist()` 回喂分支
- 报告归档 `docs/superpowers/reports/2026-08-31-ai-benchmark-report.md`
- 基准资产保留：后续新增功能（新指令/新函数/新知识条目）→ cases/ 加用例 →
  重跑 runner 即回归验证 AI 兼容性

## 可扩展性

- 用例 schema 带 version；runner 按文件自动发现用例
- 新增知识条目：`ai_knowledge.py` 条目加 keywords 即参与检索
- 新增指令/函数：manual.py 元数据 + cases/ 用例 + （可选）知识条目

## 非目标（本轮）

- 多模型协作（草稿+精修）、流式输出——留后续
- SQL 生成助手（generate_sql）的同套基准——复用 runner 框架后续扩展

## 风险与对策

| 风险 | 对策 |
|---|---|
| 思考模型慢，粗筛 60 次生成耗时长 | 后台运行 + Monitor 跟踪；粗筛用例仅 5 条 |
| ark 不支持 thinking 参数 | 400 即记录为该维度结论，配置数减半 |
| 评测期间 token 消耗大 | 两阶段漏斗；usage 逐轮采集可视化 |
| 最优配置与基线差异不显著 | 如实报告，验收线未达标不强行落地 |
