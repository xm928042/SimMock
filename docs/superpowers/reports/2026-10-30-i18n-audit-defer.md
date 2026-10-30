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
| ~~`GlobalSearch.vue`~~ | ~~6+1~~ | **已关闭（第四批）**：实测是 9 条，不是 7 条 —— 少算的一条是 `aria-label` 模板字符串 |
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

---

## 第二批：设置页与校验错误的收尾（2026-10-30 晚）

### 已关闭

| # | 面 | 证据 |
|---|---|---|
| A | 设置页 `placeholder` 无英文（双语字段族第 4 个漏项） | 后端 5 条 `placeholder_en` + 出口带出；前端 `placeholderOf()`；`test_setting_placeholder_has_en` + 出口断言 + `system-settings-i18n.test.mts` |
| B | `set_setting` 15 处裸 `ValueError`（`AppError(BAD_REQUEST, str(e))` 丢键） | 全部转 `I18nValueError`；4 个路由改走 `app_error_from_value_error`；`test_setting_save_error_carries_key` 端到端验 `message_key` + 英文 `p1` |
| C | `I18nValueError` 的键在目录里不存在**没有任何守卫** | `test_i18n_value_error_keys_exist`（§ 下） |
| D | `I18nValueError` 漏传插值参数无人管 | `test_i18n_value_error_params_cover_placeholders` |

守卫口径说明：`errors_map.json` 不能当口径 —— 4 个 `validate.matchRegex*` 用
`{field}` 具名占位符，`_named()` 会把花括号当语法字符转义，结构上进不了 map。
改用**前端目录**（用户真正看到的那份），并用 `test_catalog_reader_sees_every_map_key`
（map ⊆ 目录）自证行式读取器没漏读。

### 本轮守卫抓到我自己的两处错（记账，免得当成一次就写对）

1. `errors.setting.rateUnit` 的 `|` 被 vue-i18n 当复数分隔符 → 中文渲染成 `minute`。
   根因是我第一版生成脚本**绕过了 `_named()`**（它本来会把 `|` 转成 `{'|'}`）。
   改用模块里的真函数重新生成。
2. `errors.setting.tableUnavailable` 用了直撇号，违反英文目录的弯引号规范。

### 新增 defer（本轮新发现，附精确清单）

| # | 项 | 规模 | 为什么不现在做 |
|---|---|---|---|
| D1 | **AI 连通性探测的 `detail` 全中文**（`app/services/ai_assist.py` 3140–3318） | 16 处返回点 / 14 条不同文案，展示在 `SystemSettingsView.vue:764` 与 `ProjectAiDataTab.vue:617` 的弹窗 | **组合式文案**：`models_note`（「网络错误（…）：请求 … 失败」/「{url} 返回 {status}：{摘要}」）被当成参数嵌进外层消息（L3258 的 `p1`、L3309 的 `\n/models 探测：{p1}`）。只译外层会得到「英文句式 + 中文子句」，比整句中文更像 bug。正确修法要先有**嵌套键渲染约定**（`detail_key` 的某个 param 本身是 `{key, params}`），前端递归解析 —— 这是新机制，风险大于收益，单独一轮做。**不要只挑两条成功的译**：半译的界面比全中文更让人困惑。 |
| D2 | `scripts/i18n_errors.py gen` **会删掉 16 个手写键** | `errors.ai.envNotConfigured/envSourceName/keyInvalid/sourceDisabled/systemRowUnusable`、`bankVar.notFoundShort`、`capture.ruleRegexBacktrack/Rejected`、`mock.pre/postStepFailedGeneric`、`template.json_parse_error/scanTruncatedRefs`、`validate.matchRegexBacktrack/Invalid/TooLong`、`matchTooMany` | 这 16 条在生成区里但不在 `chunks/`。**实测**：跑 `gen --map scripts/i18n/errors_map.json` 后 `zh-CN/errors.ts` −31/+8、`en/errors.ts` −76/+56 行（已 `cp` 还原，`git status` 干净）。修法有两条，都不小：4 个 `validate.matchRegex*` 与 `template.json_parse_error` 含 `{field}`/`{'|'}` 形态，`_named()` 现在会二次转义；其余是 dict 值不是 `AppError` 入参，进 map 后 `check` 看不到但也不冲突。**在修好之前，不要跑 `gen`**（`build_map` 是幂等的，可以跑）。 |
| D3 | `openapi_export.py` 的 `"Mock 响应"` / `"未配置响应模板"` | 2 条 | 导出产物的 description，不是界面渲染；属内容而非错误文案。 |
| D4 | `faker_doc.py` 的描述文案 | **355 条**中文字符串常量（AST 实测；字段级描述以函数名为 key，如 `phone_number`/`email`/`text`） | Faker 辅助面板的文档内容，与 `FunctionMeta.description_en`（407 条）同一类**内容翻译**，不属于「错误信息 i18n」。 |
| D5 | `manual.py` 的内置手册正文 | **92 条**中文字符串常量（AST 实测；其中 `description` 59、`signature` 9）。tab 的 `label`/`label_en` 已是双语（`list_manual_tabs`） | 同上：图文内容翻译，不是错误文案。真正的「用户手册 typeset」是另一条线（`docs/user-manual`，已提交 `72a0504`）。 |
| D6 | `ai_knowledge.py` 的 14 条 `title` | 14 条 | 喂给模型的提示词内容，用户看不到。 |

---

## 第三批：AI 思考面板 note + 手册排印（2026-10-30 夜）

### 已关闭

| # | 面 | 证据 |
|---|---|---|
| E | AI 思考节点的 `note`（`_set_progress` 的 note 参数） | `note_key`/`note_params` + 前端 `noteText()`；两个渲染面都改（折叠思考区 L126、实时进度区 L207） |
| F | 用户手册中文正文排印 | 34 对直引号 → 弯引号、3 处半角/间距例外、英文版补 2 处围栏语言（提交 `42da74d`） |

### 不是缺陷（已核实，不要重复排查）

| 面 | 结论 |
|---|---|
| `mock_router.suggest_apis` 的 `hint`（`method 相同，路径最接近`） | 它进的是 **mock 404 响应体**（给调用方开发者），不是平台 UI 渲染 —— `frontend/src` 里没有任何 `.hint` 消费者。 |
| AI 助手 SSE 的 `turn.error` | 它是**错误码**（`ai_not_configured` / `llm_failed`），前端 `AssistantMessage.vue` 已有 code → i18n 映射表。 |
| SSE 帧载荷 | `grep` 扫描 `ai_assist/ai_assistant/logs/audit` 四个流式模块，`yield`/`data:`/`event:` 行内无中文字面量。 |
| WebSocket | 全仓无 WebSocket 实现。 |
| `path_guard` / `errors.py` 的 400/500 | 早已带 `message_key`（`errors.path.controlChars` / `errors.internal.unexpected`）。 |
| `SETTING_DEFS` 的 `label`/`description`/`group` | 早已双语；本轮补的是漏掉的第 4 个字段 `placeholder`。 |
| 文档中部的 `# 项目配置示例` | 在 ```bash 围栏内，是 shell 注释不是标题；全文中英各只有 1 个 H1。 |

### 前端中文泄漏基线（`i18n-cjk-baseline.json`，真实 TS AST 扫描）

**当前 14 个文件 / 76 条**（原 15 / 85；`GlobalSearch.vue` 已在第四批清零并从基线消失）：
`FunctionLibrary.vue` 18、`KvEditor.vue` 10、`ImagePreviewCard.vue` 8、`ManualDrawer.vue` 8、
`WorkbenchHome.vue` 8、`CodeExpandDialog.vue` 5、`FallbackKvList.vue` 4、`SnippetMenu.vue` 4、
`api/client.ts` 3、`TemplateEditor.vue` 3、`LoginBg3D.vue` 2、`harness.ts` 1、
`ApiDetailView.vue` 1、`LoginView.vue` 1。
其中 **8 个**是并行会话正在改的未提交文件（`git status` 实测：`client.ts`、`CodeExpandDialog.vue`、`ImagePreviewCard.vue`、`FallbackKvList.vue`、`FunctionLibrary.vue`、`KvEditor.vue`、`ManualDrawer.vue`、`WorkbenchHome.vue`），按约束不碰；其余 6 个见 D7。

### 新增 defer

| # | 项 | 为什么不现在做 |
|---|---|---|
| D7 | 6 个**非脏**文件的 12 条中文泄漏（`SnippetMenu.vue` 4、`TemplateEditor.vue` 3、`LoginBg3D.vue` 2、`harness.ts` 1、`ApiDetailView.vue` 1、`LoginView.vue` 1） | 其余 9 个文件（含 `api/client.ts` 3 条）都在并行会话的未提交改动里，按约束不碰。两组是同一批**前端兜底文案**，要逐条判断有没有后端键可回落；`harness.ts` 那条还是测试桩不是用户文案。分开两轮改同一类东西不划算，等脏文件落盘后一次做完。 |
| D8 | 手册渲染器版式（`.markdown-body` 的 measure / 段距 / 行高） | `ManualDrawer.vue` 与 `theme.css` 带并行会话未提交改动，按约束不碰。文档侧排印已完成。 |

---

## 第四批：全局搜索（2026-10-30 深夜）

用户截图报「左上角搜索 i18n 还是没做好」。复核确认：组件**完全没接** `useI18n`，
9 条中文字面量全裸写在模板里（上文审计表记的「6+1」少算了一条，见下）。

### 已关闭

| # | 面 | 证据 |
|---|---|---|
| G1 | 占位符 / 四组分组标题 / 空态 / 模板兜底副标题 | 浏览器实测（en）：`Search projects / APIs / templates…`、`Projects`/`APIs`/`Call Logs`、`No matches` |
| G2 | `aria-label` 模板字符串 `` `搜索结果，${n} 条` `` | **少算的那一条**：不进视觉回归、不影响布局，只有读屏用户会遇到；实测渲染 `Search results: 8 items` |
| G3 | `ariaResults` 单复数 | 浏览器实测 n=1 时原先渲染 `1 items`；改 `{n} item \| {n} items` 后为 `1 item` / `8 items` / `0 items` |

落点：新增 `shell.search` 域（8 键 × 2 语言）、`GlobalSearch.vue` 接 `useI18n`、
新增 `scripts/global-search-i18n.test.mts`（10 条断言，npm test 第 26 段）、
CJK 棘轮基线 85 → 76（本文件 9 → 0 并从基线消失）、
`chip-contrast.test.mts` 的「模板行判项目名」形状断言随字面量更换锚点。

### 变异验证的记账（两条值得记住的）

1. **M4 首轮假绿**：`ariaResults` 漏传 `{n}` 时守卫全绿 —— 「8 个消费点都走
   `t(...)`」只匹配 `t('shell.search.ariaResults'` 这个**前缀**，漏参数的写法
   照样命中；渲染层的参数又是测试自己传的，与调用点无关。补「带参键在调用点
   必须传参」断言后复测红。仍是「自证样本比实现窄就成了洞的掩盖」那个坑。
2. **写死的英文是 CJK 棘轮的盲区**：`{{ t('shell.search.groupLogs') }}` 换成
   写死的 `Call Logs` 后棘轮**绿**（不是中文），新守卫红。所以这一层不能只靠棘轮。

### 未覆盖（诚实记录）

`Templates` 分组与 `Template #id` 兜底在本地种子数据里实测不到：examples 只被
空格查询命中，而前端会 trim 掉空格。分别由渲染层逐字断言与源码接线断言覆盖 ——
没跑过的就不写「已验证」。
