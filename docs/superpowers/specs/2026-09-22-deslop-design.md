# 全站去 AI 味设计（2026-09-22，2026-09-25 恢复执行）

- 状态：方案一已批准（沉淀项目内 skill，分批铺开；终局覆盖 B 全部：AI→数据源→工作台→手册→后端报错）
- 背景：用户投诉 AI 区 hint 冗长说教（如 37 字版本段提示）；采样规模：前端约 98 placeholder、后端 240 处 AppError，手册 1447 行。
- 研究输入：unslop（分面+Prevent/De-slop+banlist 机械检查，抄架子）/ remove-ai-flavor（中文模板壳+审计脚本，217 星）/ anti-vibe-writing（中文场景预设）。不拉外部仓库，规则自研。
- 说明：2026-09-24 曾完整落地后按用户要求全量回滚；本次按原设计、原分批路线重做。

## §1 skill 落点

`.opencode/skills/deslop/`：`SKILL.md`（路由：新文案走 Prevent，旧文案走 De-slop）+ `references/ui-copy.md` + `references/error.md` + `references/docs.md` + `banlist.md` + `scripts/audit_deslop.py`。

## §2 三原则与红线

准确、简短（hint ≤20 字、placeholder ≤15 字、报错首句说结论）、可操作（只说做什么，不解释原理）。红线：括号套括号、三分句以上、讲义腔（请注意/总的来说/值得注意的是）、实现原理进用户面。

## §3 审计脚本

扫前端 hint/placeholder/ElMessage + 后端 AppError + 手册增量，报超长/禁用词/括号嵌套，退出码门禁；只查可枚举项，不替代人审。

## §4 分批与验收

① skill 落地 + AI 区试点（约 30 处，浏览器 before/after 肉眼验收）；② 数据源；③ 工作台；④ 手册；⑤ 后端报错。每批独立 commit，审计脚本回归 + vue-tsc（前端批）。英文/注释/视觉风格为非目标。

## §5 成功标准

AI 试点批：hint 无超 20 字、无红线句式、用户肉眼验收通过；审计脚本在 CI 位可重复执行（本次先本地跑，CI 接入另议）。
