# AI 生成基准评测实施计划（2026-08-31）

Spec: docs/superpowers/specs/2026-08-31-ai-benchmark-design.md

## Phase A — 用例工程师（agent）
- [ ] Workflow 产出 20 条用例草案（simple 4 / complex 6 / multidim 4 / adversarial 6）
- [ ] 校验：schema 合规 + 抽样本地试运行可判定 + 无重复
- [ ] 落盘 benchmark/cases/*.json + schema.json

## Phase B — 评测执行器（代码）
- [ ] benchmark/runner.py：进程内直调 assist()；逐轮采集 error/耗时/usage；
      断点续跑；单用例 600s 超时；--stage/--config/--tier 参数
- [ ] mock 自测（假 LLM 响应验证管线，零成本）

## Phase C — 粗筛（后台 40-90 分钟）
- [ ] 5 代表用例 × 12 配置（thinking 2 × max_tokens 3 × prompt 2）
- [ ] Monitor 跟踪进度与异常

## Phase D — 分析（agent）
- [ ] 数据分析师：读粗筛 JSON → 淘汰建议（top2）
- [ ] 鲁棒性工程师：错误分布归因 → enhanced 回喂微调（若需要）

## Phase E — 精评（后台）
- [ ] top2 × 全量 20 用例

## Phase F — 报告与落地
- [ ] 数据分析师终报（指标对比/错误分布/结论）
- [ ] 最优配置写入 ai_assist.py 默认值
- [ ] 报告归档 docs/superpowers/reports/；基准资产保留供回归

## 验收线
3 轮通过率不降；耗时降幅不设下限越高越好；token/用例降 ≥20%；未达标如实报告。
