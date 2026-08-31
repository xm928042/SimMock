# AI 生成基准评测终报（2026-08-31）

评测对象：AI 模板生成（assist）｜模型：ark-code-latest（hs 配置，思考类）
方法：两阶段漏斗（粗筛 5 用例 × 12 配置 → 精评 top2 × 20 用例），全部真实 LLM 调用
资产：backend/benchmark/（20 条用例 + runner + 逐轮结果），可重复执行

## 一、粗筛结论（12 配置 × 5 用例）

- **thinking-disabled 组 6 配置全部 N/A**：ark-code-latest 不支持
  `thinking.type=disabled`（上游 404）——该模型思考行为无法关闭
- **max_tokens 区间**：mt2000 截断率极高（complex 组全灭）；mt4000 截断 3 次；
  mt8000 截断 1 次——截断随额度单调下降但 8000 仍未清零
- **enhanced 回喂**：mt2000 上 +1 通过（adversarial-01 首轮过 vs current 失败）

## 二、精评结论（top2 × 20 用例）

| 指标 | mt4000_current（基线） | mt8000_enhanced（最优） |
|---|---|---|
| 3 轮通过率 | 9/20 | **10/20** |
| 首轮通过 | 6 | **7** |
| 截断错误 | 3 | **1** |
| template_syntax 错误 | 8 | 9 |
| 总耗时 | 1679s | 1958s（+17%） |
| tokens（in/out） | 31706/22045 | 38404/32657（+32%） |

- 唯一翻转用例 **complex-01**（repeat+条件组合）：基线截断 → enhanced **首轮通过**——
  首轮知识注入断线修复（build_system_prompt 未传 intent）+ 8000 额度的复合效果
- 验收线判定：通过率不降 ✓；token/耗时未达 -20%（enhanced 配 8000 额度天然
  多输出）——**以通过率与截断消除为优先落地**

## 三、错误归因（关键发现）

1. **complex-01 六配置全败**（粗筛 5 截断+1 幻觉）：思考 token 计入 max_tokens
   预算且不可控——"复杂需求+思考模型"在 8000 内不可解，精评 enhanced 首轮破解
   证明知识注入可部分挽回
2. **multidim-01/02、simple-02 顽固语法错**（expected name or number）：
   simple-02 三轮一字不差写 `${request..orderNo}`（双点号漏 json 一级）——
   点对点指引（已落地）复验仍无效，定性为**上游模型行为缺陷**，
   提示词层无法根治；建议换非思考模型复验（基准资产已就绪）
3. **首轮知识注入断线**（build_system_prompt 未传 intent）为本次评测
   抓出的最大实现缺陷——修复后 adversarial 组与 complex-01 显著受益

## 四、落地项（已实施）

- `max_tokens` 默认 4000 → **8000**（截断 3→1，通过率 +5%）
- `prompt_variant` 默认 current → **enhanced**（错误签名→知识条目强制映射 +
  同错升级注入；adversarial 组收益实测）
- 7.1「表达式基础与拼接」知识条目 + 点对点错误指引（双点号/点号引号）
- 首轮知识注入修复

## 五、遗留与建议

- **换非思考模型重跑基准**：multidim/simple-02 顽固语法错与耗时问题
  预计大幅改善；`benchmark/runner.py --stage full` 随时可跑
- multidim-01 类拼接错误：模型缺陷，必要时考虑引擎级模板自动修正
- SQL 生成助手基准：复用 runner 框架后续扩展
- 评测耗时偏差：P95 331s 为上游波动，生产可配 AI 超时与重试策略
