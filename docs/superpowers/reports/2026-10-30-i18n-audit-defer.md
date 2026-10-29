# i18n 审计 defer 清单（2026-10-30）

## 不属于本轮 i18n 的红色守卫（并行会话未提交的 WIP，刻意不动）
| 守卫 | 红 | 归属 | 原因 |
|---|---|---|---|
| `mp-ops.test.mts` | 9 | 并行会话 layout WIP | 断言的是「交付方式拆列」「资源类型收起」「请求趋势/状态码分布/未命中路径」图表等**未提交的改造**，与 i18n 无关。改这些断言等于替别人定验收标准。 |
| `heading-hierarchy.test.mts` | 2 | 并行会话 LogDetailDrawer 改造 | 「基本信息/上游快照 是 h2」等的是抽屉标题层级改造。 |
| `page-style.test.mts` | 1 | 并行会话 AuditLogsView | 等的是查询栏「重置」按钮（另一分支的功能）。 |
| `token-drift.test.mts` | 1（54 vs 55） | 并行会话 | 计数 +1 属于别人未提交的 .mp-* 用法；改数字会把真实漂移掩盖掉。 |

## 确认修完的（本轮）
- diagnostics-key-coverage：zh 漂移（`${'{'}` 编译失败回退 → 正确写法 `{'{'}`）
- no-hardcoded-cjk：哨兵常量进 allowlist + 基线 91→86
- asset-library-edit：中文锚点改键名锚点，另补 2 处恒真洞（双表匹配）

---

## 前端审计结果（subagent，2026-10-30）

**权威口径**：`no-hardcoded-cjk.test.mts`（TS AST + Vue SFC 模板 AST）当前
基线 85 条 / 15 文件全绿。subagent 另写独立扫描器交叉核对，并实测了守卫的
盲区（el-option 静态 label / window.confirm / setCustomValidity / .d.ts /
CSS content / index.html / document.title）—— 全部 0 处，无漏扫形态。

### 确认漏翻但**被并行会话阻塞**（这 8 个文件全都有未提交改动，按纪律不碰）

| 文件 | 条数 | 最高频暴露面 |
|---|---|---|
| `WorkbenchHome.vue` | 8 | 工作台空态页**完全没用 useI18n**，新用户第一屏整屏中文 |
| `GlobalSearch.vue` | 6+1 | 全站常驻左侧搜索，每次搜索都见中文 |
| `KvEditor.vue` | 6 | 被 ExampleEditor/TryRequestCard/BodyKvRows/VarInput 四处复用 |
| `FunctionLibrary.vue` | 15 | 函数库抽屉整页中文，含试运行器长说明与错误提示 |
| `ImagePreviewCard.vue` | 7 | 图片预览四种常见态全中文（117 行可直接复用已有 `logs.previewUnavailable`） |
| `CodeExpandDialog.vue` | 5 | 代码放大弹窗，四处共用 |
| `ManualDrawer.vue` | 7 | 手册抽屉（含 2 条 markdown 错误串直接渲染进 DOM） |
| `FallbackKvList.vue` | 4 | 变量回退列表 |

**放行条件**：等对应并行会话提交后，按上表行号逐文件改；每条都要配
「模板断言键名 + locale 断言中文值」两层（照 project-vars / asset-library-edit）。

**联动项**：`FunctionLibrary.vue` / `ProjectSettingsView` 还需要
**locale-change refetch** —— 否则后端元数据（分类 label_en 等）切语言不刷新，
改了也白改。

### 明确不翻译（有意为之）
- `LoginView.vue:32` 「易摹」：`v-if="isZh"` 已做语言分支，产品名只在中文界面出现。
- `ApiDetailView.vue:1078` `{"code":40001,"message":"参数错误"}`：新建示例的**响应体内容**。
- `SnippetMenu.vue` 片段正文：设计 §173「代码示例不翻译」，label/description 已走 i18n。
- `TemplateEditor.vue` `console.warn`、`client.ts` `console.warn`、`LoginBg3D.vue` shader 注释、`harness.ts` dev 夹具：均不进界面。

---

# 2026-10-30 下午：审计报告 P2 项处置记录

承接 `2026-10-30-i18n-full-audit.md` 第四节 P2 清单（第 7-14 项）。

## 已修完并提交

| 提交 | 项 | 内容 |
|---|---|---|
| `7afd48a` | 7、8 | mock.py 前后置失败体加 `message_key`；bank.py 批量删除失败加 `reason_key` |
| `8550806` | 9、10、11、12、14 | AI 停止路径 `error_key`；输出上限引用常量；探测 detail 去中文协议前缀；引用扫描截断带键；OpenAPI 导入默认名走单一真源 |

三条新增 locale 键与后端中文原文的比对方式：**按渲染结果比**，不是源码字符串比
（目录里 `${` 必须写成 `${'{'}`，源码比对会把转义算成漂移）。

## 审计报告第 13 项作废（结论反转）

报告写「`datasource_presets.py:100,131` except 后丢掉上游已有的 key，应直接转发」。
**实测不成立**：`normalize_db_type` 抛的是 `AppError`（`app/services/step_runner.py:187`），
而 `AppError` 的 MRO 是 `['AppError', 'Exception', 'BaseException', 'object']`——
**不是 `ValueError` 子类**。所以那两处 `except ValueError as e:` 根本捕获不到它，
`AppError` 原样穿透到全局 handler，`key` 与 `params` 都完整保留。

实测证据：
```
$ python3 -c "from app.errors import AppError; print(issubclass(AppError, ValueError))"
是 ValueError 子类: False
$ python3 -c "...normalize_db_type('oracle')..."   # try: except ValueError
穿透 except ValueError，是 AppError
```

那两处 `except ValueError` 现在是死分支（`normalize_db_type` 只抛 `AppError`）。
**不删**：留着对未来若换成 ValueError 型哨兵仍有兜底，且删它要连带改测试；
已在代码注释与本文档记明，避免下一位读者误以为它真在兜底。

## 仍 defer（附原因）

| 项 | 原因 |
|---|---|
| `/impeccable typeset` 的**渲染侧**排版（`.markdown-body` 的 max-width / 段落节奏） | 落点在 `ManualDrawer.vue:443-467`，该文件正被并行会话做**主题色令牌化**（硬编码色 → `--mp-color-*`，+18/-16 行），两处改造在同一区块相邻行。现在动会把我的排版改动并进他们的 diff，且违反「脏文件可能是写到一半中间态」的纪律。**Markdown 源侧排版已完成**（`72a0504`：3 处 blockquote 拆行 + 2 个代码块补语言标注）。 |
| `template_tools.py:1516` 的 `output_too_large` 建 i18n 键 | 诊断码清单把它标为 **dynamic**（3 处站点文案各异：engine.py 两处带 `{_MAX_OUTPUT_CHARS}`、template_tools 一处写死数字），`diagnostics-key-coverage` 守卫的口径是「dynamic 不许建键」（建了会用泛泛英文盖掉带细节的中文）。本轮只修了「写死数字与常量双真相」这一半。 |
