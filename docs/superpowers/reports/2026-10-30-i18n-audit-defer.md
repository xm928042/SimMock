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
- ~~`ApiDetailView.vue:1078` `{"code":40001,"message":"参数错误"}`：新建示例的**响应体内容**。~~
  **2026-10-30 晚推翻**（用户实测截图）：示例载荷里的**人类可读文案**要跟界面语言走，
  英文界面新建 Error body 得到中文正文会被当成漏翻。已改为 `utils/stubTemplates.ts`
  按语言取，守卫 `sample-payload-i18n.test.mts`。
- ~~`SnippetMenu.vue` 片段正文：设计 §173「代码示例不翻译」。~~ **同日推翻**：
  键名/指令/占位符仍不翻，但示例载荷文案跟语言走（`snippetEn` + `utils/snippetBody.ts`），
  守卫同上 + 后端 `test_frontend_snippet_menu_english_variants_render`。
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

---

## 第五批：用户截图五问（2026-10-30 傍晚）

用户给了 5 张截图，四条 i18n + 一条遮挡。逐条落地后，本轮还**自查出四个自身缺陷**
（见下），三个是旧守卫的盲区。

### 已关闭

| # | 用户报的 | 落点 | 实测证据 |
|---|---|---|---|
| 1 | 模板联想弹窗的注释没 i18n（faker 说明整段中文） | 后端 408 条 `description_en` + 前端 `fnText.ts` 单一取法；顺带补了 9 条指令/上下文条目的 `name_en` / `signature_en` | 浏览器 en 模式逐分类扫 408 条：`badName=[] badSig=[]`，仅 2 条说明含汉字（`日本語` / `简体中文`，是语言自称，故意保留） |
| 2 | 联想弹窗被「展开/折叠」竖杠遮挡 | 上一轮已修（6c6f02c，抬 monaco 浮层 z-index 并带 `!important`） | 该提交自带 `editor-float-zindex.test.mts` 14 条断言 + 变异验证 |
| 3 | 后端异常信息没 i18n（toast「变量未定义：fak…」） | 新机制 `message_en`：`TemplateRenderError` / `ValidateIssue` / `_err_dict` / IPC 第 5 位帧 / 前端 `diagnosticText` | 71 个 `message_en=` 站点、9 个文件；`pytest tests/test_diagnostic_messages_i18n.py` 22 passed |
| 4 | 变量/数据银行全屏展示的按钮、字符数没 i18n | `common.codeExpand.*` + `common.sep.label`，`CodeExpandDialog.vue` 接 `useI18n` | 浏览器 en 实测弹窗：`Variable value: gv_000 ⏎ 11 characters Close`，无汉字 |
| 5 | 用户手册里部分文案没 i18n | 手册 chrome（`workbench.manual.*`）+ 正文按 `Accept-Language` 下发 `user-manual.en.md`；函数元数据双语 | 浏览器 en 实测：`User Manual / Contents / 1. Terminology…`，`<html lang="en">` |

### 机制：带细节的诊断文案为什么不能进目录键

`/template/validate`、`/template/try`、mock 500 的文案带本次变量名、表达式片段、
超时秒数。按键翻译会把细节丢光，所以英文**随错误一起发**：

```
TemplateRenderError(code, message, ..., message_en="")   # 后端
        ↓ to_dict()/_err_dict()（英文同样过 _scrub_msg）
        ↓ 子进程 IPC 帧 ("err", code, msg, path, message_en)  ← 4 位扩到 5 位，父侧按长度兼容
前端 utils/errorText.ts::diagnosticText
        取法 = 目录键 → message_en（en 且 trim 非空）→ 中文 message
```

同一判据产出双语，避免「第二份解析器」：`errors.py::undefined_hint()` 返回
`UndefinedHint(zh, en)`，旧入口 `friendly_undefined_error()` 保留为薄包装；
sandbox 的规模闸用 `_Reason(zh, en)` / `_BigNum(zh, en)`，分类只判一次。

### 守卫与变异验证（9 条，全部先 grep 确认变异落盘）

| 变异 | 转红的断言 |
|---|---|
| M1 英文丢 `{e.lineno}` | `test_english_keeps_the_same_interpolations` |
| M2 配对体改名（`msg_en`→`msg_other`） | 同上 |
| M3 删掉一条 `message_en` | `test_every_chinese_message_has_english` |
| M4 英文 f-string 里塞汉字 | `test_english_literal_is_real_translation` |
| M5 中文 message 换成英文 | `test_chinese_message_is_retained` |
| M6 撤掉 `friendly_json_error_en` 的导入 | `test_no_function_references_an_unbound_global` |
| B1 删掉 `$raw` 的 `signature_en` | `test_chinese_name_or_signature_has_english` |
| F1 卡片标题改回 `{{ fn.name }}` | `5.10 函数库卡片标题走 fnNameOf` |
| F2 签名改回 `{{ fn.signature }}` | `5.11` 与 `5.13` 两条 |

### 本轮自查出的自身缺陷（都记录了「怎么发现的」）

1. **`friendly_json_error_en` 未导入** → JSON 解析错误路径 `NameError`。跨文件静态
   守卫 `test_no_function_references_an_unbound_global` 抓到；单测全绿是因为没有
   一条用例走到「body 不以 `{` 开头但含指令键」那个分支。
2. **值级守卫只覆盖纯字面量**：`test_english_literal_is_real_translation` /
   `test_chinese_message_is_retained` 用 `_const_str`，把所有 f-string 站点整类跳过。
   变异 M4/M5 首轮**假绿**才暴露。改为 `_static_text()`（拼 f-string 常量段）；
   语料实测：扩展后只多出 1 条例外（`internal_error` 的 `f"{type(e).__name__}: {e}"`，
   静态段 `": "` 无字母），判据加「有字母才要求中文」。
3. **插值一致性判据过严**：中英各用各自对应体（`_syn_zh`/`_syn_en`、`_bomb.zh`/`_bomb.en`、
   枚举分隔符 `、`/`, `）被误判成丢字段。改为归一化后再比（去 `_zh`/`_en` 后缀、
   去 `.zh`/`.en`、join 分隔符归一），并加 5 条自证（3 条放行 + 2 条必须拦住）。
4. **英文里夹中文的启动原因**：`render_isolated` 的英文 message 插的是 `str(e)`，
   而 `_WorkerStartupError` 的文案是中文（实测 `The render subprocess failed to start
   (渲染子进程 30s 内没有 ready…)`）。给异常加 `en` 半，三处 raise 各带英文；
   子进程自己抛的启动异常文本仍原样透传（见 defer）。
5. **英文界面里 9 条条目名/签名仍是中文**：`vars.<自定义>.x`、`$${ 转义`、
   `"$if": "条件表达式"` 等。浏览器 en 模式逐分类扫出来后补 `name_en`/`signature_en`，
   并加后端 4 条 + 前端 20 条断言。补完复扫：408 条 `nameCJK=[] sigCJK=[]`。

### 顺手修的既有文案瑕疵

`幂运算的结果约 {约 10^N} 位数字` 会渲染成「约 约 10^N」（`_fmt_big` 的大数半自带
「约」）。改成空格分隔，两种分支都通顺；英文同时从 `about 10^N` 拿到正确位置。

### 前端中文泄漏基线

14 个文件 / 76 条 → **10 个文件 / 37 条**。清零的四个：
`FunctionLibrary.vue` 18、`ManualDrawer.vue` 8、`WorkbenchHome.vue` 8、
`CodeExpandDialog.vue` 5。

### 新增 defer

| # | 项 | 为什么 |
|---|---|---|
| D9 | `faker.image` 需要 Pillow，但 `pyproject.toml` 没声明 | 本轮在本机 venv 装了 Pillow 让 760 条全绿；项目层面要不要把它列成测试依赖是依赖管理决定，不在 i18n 范围。 |
| D10 | 子进程启动异常文本（`startup` 帧）可能是中文 | 那是被 import 的应用自己抛的异常文本，语言不可控；我们的两句已各带英文半。要彻底无汉字需给异常文本本身做双语，属启动链路改造。 |

### 实测命令与退出码

| 命令 | 结果 |
|---|---|
| `pytest tests/test_diagnostic_messages_i18n.py tests/test_template_functions.py tests/test_errors.py --noconftest -q` | 194 passed, exit 0 |
| `pytest tests/test_function_description_en.py tests/test_manual_consistency.py tests/test_faker_doc.py tests/test_faker_ext.py --noconftest -q` | 884 passed / 1 skipped, exit 0（装 Pillow 后 `test_faker_doc` 单独 760 passed） |
| `pytest tests/test_render_isolated.py tests/test_render_pool_isolation.py --noconftest -q` | 72 passed, exit 0 |
| `pytest tests/test_template_tools.py -q`（带 conftest） | 96 passed, exit 0 |
| `pytest tests/test_mock_template.py -q`（带 conftest） | 144 passed, exit 0 |
| `pytest tests/test_ai_assist.py -q`（带 conftest） | 158 passed, exit 0 |
| `npm test` | TEST_EXIT=0，0 个 ✗ |
| `npm run build` | BUILD_EXIT=0 |
| 浏览器 en：函数库逐分类 408 条 | `nameCJK=[] sigCJK=[]`；说明仅 2 条含语言自称 |
| 浏览器 en：放大弹窗 / 手册 / 空态 | `11 characters Close` / `User Manual Contents…` / `Select an endpoint on the left to start editing` |

---

## 第六批：审计 P0/P1 闭环 + 手册排印（2026-10-30 深夜）

第五批只覆盖了「代码里已有的 message 站点」。审计对**出口形态**做了第二遍扫描，
发现两个未覆盖面：**动态拼出来的 message**（第五批守卫只测纯字面量）和
**不走两个构造器的手拼响应字典**。本批关闭它们，并完成用户点名的
`/impeccable typeset` 手册排印。

### 已关闭

| # | 项 | 落点 | 证据 |
|---|---|---|---|
| 1 | 动态 `message`（`f"{...}"` / 拼接 / `.format()`）没有英文 | `test_every_message_site_has_english` 改为**默认要求** `message_en`，仅「静态段无汉字」放行 | `pytest tests/test_diagnostic_messages_i18n.py --noconftest` 31 passed |
| 2 | mock 500 的两条出口（asset 失败 / 渲染失败）没有英文 | `routers/mock.py`：asset 走 `getattr(e, "en", "")`；渲染失败分清 `render_busy` 与一般失败两句话 | `test_http_shapes_carry_message_en` |
| 3 | `/template/validate` 的 `${` 语法错、asset 预览错、internal_error 三条分支漏英文 | `routers/template_tools.py`：`msg_en = friendly_json_error_en(e)`，首字母大写 + `${...}` 加引号英文后缀 | 同 31 passed |
| 4 | `/template/try` 输出超限、413 `payload_too_large` 是**手拼 dict**，AST 守卫看不到 | `template_tools.py` / `body_limit.py` 各补 `"message_en"` | `test_raw_response_dicts_have_english`（全仓现存 2 处 → 0） |
| 5 | 前端两处裸 `data.error?.message`（`VarInput.vue`、`FunctionLibrary.vue`）绕过真源 | 改走 `templateErrorText()` | `error-text-usage.test.mts` 嵌套 error 分支 |
| 6 | `appErrorText` 的无键回退一律返回中文 `message` | `fallbackMessage()`：en 界面优先 `message_en`（trim 非空），**目录键仍优先** | `error-text.test.mts` 8.20–8.23 |
| 7 | 手册正文行长 / 标题层级 / 表格溢出 | `ManualDrawer.vue` 纯 CSS（见下节实测） | `npm run build` EXIT=0，四档实测 |

### 守卫补的三类盲区

1. **纯字面量假设**：`_static_text()` 只拼 f-string 常量段，于是整类动态 message 被跳过。
   改为「静态段含汉字就必须有 `message_en`」，动态段不参与判据。
2. **构造器中心主义**：只扫 `TemplateRenderError(...)` / `ValidateIssue(...)` 两个 Call，
   `return {"error": ..., "message": f"..."}` 这种手拼字典天然不可见。
   新增 `test_raw_response_dicts_have_english` 按**字典形态**扫，并要求
   `message_en` 或 `message_key` 二者其一。
3. **嵌套 error 形态**：前端守卫只认 `error.message`，`data.error.message` /
   `result.error.message` 漏网。`NESTED_ERR_RE` 加 (data|result|resp|response) 前缀分支。

### 变异验证（8 条，全部先确认变异落盘再跑）

| 变异 | 转红的断言 |
|---|---|
| M1 validate `${` 分支去 `message_en` | `test_every_message_site_has_english` |
| M2 预览 asset 分支去 `message_en` | 同上 |
| M3 sandbox 拼接丢 `_bomb.en` | `test_english_keeps_the_same_interpolations` |
| M4 mock 渲染失败响应体去英文 | `test_http_shapes_carry_message_en` |
| M5 `VarInput.vue` 退回 `data.error?.message` | `error-text-usage.test.mts`（嵌套 error） |
| M6 try 超限 dict 去 `message_en` | `test_raw_response_dicts_have_english` |
| M7 413 dict 去 `message_en` | 同上 |
| M8 `fallbackMessage` 去掉 message_en 分支 | `error-text.test.mts` `8.20`（8.21/8.22/8.23 保持绿） |

每条均在 `finally` 中还原并复跑基线：backend rc=0、frontend rc=0。

### 手册排印（552b437，`ManualDrawer.vue`）

先量后改，Playwright 实测：

| 视口 | 改前 | 改后 |
|---|---|---|
| 1440 | 669px 宽 / 47.8 汉字每行 | 588px / 42 |
| 1920 | 966px（≈69 汉字每行） | 588px |
| 768 / 1024 | 不受闸门影响 | 不变 |

四档横向溢出均为 0。闸门写作 `max-width: min(42em, 70ch)` —— 两个单位并列是刻意的：
汉字视作 1em（42em = 42 字），西文按 `ch`（70ch ≈ 舒适上限）。

**顺带修掉一个既有 bug**：单元格原为 `word-break: keep-all`，它按规范**禁止 CJK 换行**，
768 宽下 2 张表比列宽多出 54–66px。改 `normal` + `overflow-wrap: break-word` 后归零。
（先试过 `anywhere`，把 `Directory` 拆成 `Directo/ry`，退回 `break-word`。）

**诚实记录**：`text-wrap: pretty` 对中文无效（26.1% → 26.8%，噪声内），仅为英文手册保留。

### 新增 defer

| # | 项 | 为什么 |
|---|---|---|
| D11 | `/template/validate` 的 `message_en` 不过 `_scrub_msg` | validate 是 500 内部错误分支才带异常文本；要脱敏得先确认该出口会不会透传用户表达式。本轮只保证 mock / preview 两个**对外**出口脱敏。 |
| D12 | `appErrorText` 在**有目录键**时不用 `message_en` | 这是设计取舍不是缺陷：稳定码的措辞由 `zh-CN`/`en` 目录人工校对，`message_en` 只兜无键情形。`error-text.test.mts` 10.8 已把它钉成契约（8.23 再次确认）。若要反转，需先证明后端 `message_en` 与目录键文案永不冲突 —— 目前没有这条保证。 |

### 实测命令与退出码

| 命令 | 结果 |
|---|---|
| `pytest tests/test_diagnostic_messages_i18n.py --noconftest -q` | 31 passed, exit 0 |
| `pytest tests/test_body_limit.py -q` | 10 passed, exit 0 |
| `pytest tests/test_template_tools.py -q` | 96 passed, exit 0 |
| `npm test`（`> log 2>&1; echo $?`） | EXIT=0，0 个 ✗ |
| `npm run build` | EXIT=0 |

## 第七批：0347a45 的对抗审计（2026-10-30 夜 → 10-31 凌晨）

前端审计跑完（401 个文件、独立 AST 扫描 + Playwright 实测）；**后端审计 agent
被 429 打断**（额度 10-31 10:05 UTC+8 才重置），只吐了半句、不算结果。后端那几项
我自己补做了（见本节末尾「后端自测」），并明确记为未完成一次独立对抗审计。

### 已关闭（前端审计 → 修复）

| # | 缺陷 | 修法 |
|---|---|---|
| P1 | `errors.api.notFound` 模板要 `{p1}`，6 个抛出点不给 params → `API  不存在` / `API  does not exist` | 后端补 6 处 params（`6c6f02c` 之后的独立提交）+ 前端 `appErrorText` 缺参数整条回退 |
| P2-5 | 「请求失败：请求失败，请稍后再试」 | VarInput 改为有具体原因才加前缀 |
| P2-6 | `userFacingErrorText(e) || t('x')` 右侧永远不可达，三处操作专用兜底从未生效 | 新增 `specificErrorText`；全仓 7 处改走它 |
| P2-7 | 5.25 断言 `/insertText:\s*f\.signature\.includes/` 可被变异骗过 | 改钉 `${f.name}($0)` 片段 + 反面 + `INSERTABLE` 判据 |
| P2-8 | 7 条展示型条目被补成 `${repeat(n)}($0)`；英文界面插中文占位符 | 只有裸/点分标识符才插 `f.name`，其余插当前语言名 |
| P2-9 | 生成器方法（行首 `*`）被当注释跳过；跨行别名绕过 | `stripComments` 字符级扫描 + 两行别名形态 |
| P2-10 | 行尾 `//` 与 `<!-- -->` 被当违规（误报） | 同上，剥注释后再匹配 |
| P2-11 | 11.3 只认精确 `{{ x.message }}`，`message_en || message` 漏报、脚本字符串误报 | 扫全部 `.vue` 的 `<template>` 段，判据「有 .message 且没经过函数调用」 |
| P2-12 | 6.x 只看第一个 `.table-scroll` 块，`@media` 覆盖成 hidden 仍绿；行内注释可伪造 | 收集所有块 + 剥行内块注释 |

### 守卫补的四类盲区（每条都有变异或植入验证）

1. **注释判定不是词法**：`^\s*(//|\*|/\*)` 把「行首 `*` 的生成器方法」当注释。
   植入 `*gen() { return e?.response?.data?.message }` 实测：旧判据 0 处命中，
   新判据红。
2. **别名不跨行**：`const d =` 换行 `e?.response?.data`，`ALIAS_RE` 不跨行 → 0 处。
   植入两行样本实测：旧判据 0，新判据红。
3. **模板扫描的形态**：字符串里的 `'{{ w.message }}'` 误报、真实变体漏报。
   现在只扫 `<template>` 段；自证 4 条（走真源放行 / `||` 变体抓 / 只读
   `message_en` 抓 / 脚本字符串不抓）。
4. **层叠与行内注释**：CSS 同名块后者胜、行内 `/* overflow-x: auto */` 可伪造。
   变异 M18（`@media` 覆盖 hidden）→ 6.5 红；M19（auto 挪进行内注释）→ 6.6 红。

### 变异验证（M13–M23，每条先 grep 确认落盘再跑，跑完还原并复核）

| 变异 | 变红的断言 |
|---|---|
| M13 `{{ validateIssueText(w) }}` → `{{ w.message }}` | 11.2 / 11.3 |
| M14 删掉 `.table-scroll` 包裹 | 6.2 / 6.3 / 6.8 |
| M15 `.table-scroll` 的 `overflow-x: auto` → `hidden` | 6.6 |
| M16 `${f.name}($0)` → `${fnNameOf(f)}($0)` | 5.25 / 5.26 |
| M17 `INSERTABLE.test` 退回 `signature.includes('(')` | 5.25 / 5.27 / 5.28 |
| M18 追加 `@media (max-width:800px) .table-scroll { overflow-x: hidden }` | 6.5 |
| M19 `overflow-x: auto` 挪进行内注释 | 6.6 |
| M20 植入 `<template>{{ item.message }}</template>` | 11.3 |
| M21 植入生成器方法 / 跨行别名 | usage 主扫描 2 处 |
| M22 删 `appErrorText` 缺参数分支 | 8.27 |
| M23 删后端 `errors.api.notFound` 的 params | `test_app_error_params_match_key_template` |

### 文档记账：README 计数表机械化

手填表 2026-10-14 覆盖 39 段，两周后仓库有 81 段（另 2 段按文档单独跑：
`canonical-fixed-point` 要真后端、`pick-rule-dom-roundtrip` 要真浏览器）。
42 段从未进表。新增 `frontend/scripts/recount-assertions.mjs`：拆 `package.json`
的 test 链、逐段真跑、解析末行（末行没数字的按 ✓ 行数），`--write` 幂等写回。
表从 3396 → **4727** 条。顺手修正三处陈旧：`matchOps` 注释 53→55、
`error-text` 分组 24/14/8/13 → 28/17/14/14。

### 后端自测（补 429 未跑完的那份）

| 检查 | 结果 |
|---|---|
| `en_of` 六种边界（KeyError repr / 纯中文 / 空串 / 中英混 / 纯英文 / 纯空白） | 只有纯英文与非中文 repr 通过；其余回落 fallback。**注意** `KeyError('fak')` 的 `str()` 是 `"'fak'"`（带引号），英文界面会显示引号 —— 不是中文，符合契约，但文案偏硬 |
| `message_en` 里裸插 `{e}` / `{exc}` / `{err}` | 0 处（`grep -c`） |
| `AppError` handler 的 `message_en` 出口 | `if exc.message_en:` —— 空串不输出，前端按「空 = 未提供」处理，一致 |
| 新增守卫：key 模板占位符 vs params 双向 | 首跑当场抓到 `step_runner` 的**假阳性**（字面 JSON 被当占位符），收窄判据后 45 passed |

### 未完成 / defer（诚实记录）

| # | 项 | 为什么 |
|---|---|---|
| D15 | **后端双语机制没有独立的对抗审计** | agent 被 429 打断（10-31 10:05 才重置）。我只补了 A/C 两项与「params vs 模板」这一面；`FuncError` 覆盖完整性（是否还有裸 `ValueError` 被拼进英文）**没有独立复核** |
| D16 | `git archive HEAD` 的干净检出 `npm run build` / `npm test` 会失败 | `src/api/client.ts`、`ProjectListView.vue` 的修复与整个 `src/composables/` 都在并行会话的未提交改动里（`git log --all -- frontend/src/composables` 为空 = 从未入库）。不该由我代为提交；那边落库后需重跑干净检出 |
| D17 | `.table-scroll` 没有 `tabindex`/`role` | 审计实测 `tabIndex=-1`，键盘 Tab 到不了这个滚动容器。是否要加取决于该抽屉的键盘可达性口径，本轮没定 |
| D18 | `upstream.api[12].body.x` 没有 `name_en` | 7 条展示型条目里唯一无法本地化的一条（后端数据缺英文字段），英文界面仍插中文占位 |
| D19 | `KeyError('fak')` 这类 repr 进英文位 | 不违反「英文位无中文」，但 `'fak'` 的引号是 Python repr 的痕迹；要改得在 `en_of` 里剥引号，属文案口径而非缺陷 |

### 实测命令与退出码

| 命令 | 结果 |
|---|---|
| `npm test`（`> log; rc=$?`） | **EXIT=0**，`grep -c '^✗'` = 0（81 段） |
| `npm run build` | **EXIT=0**，`✓ built in 13.77s` |
| `node scripts/recount-assertions.mjs --write` | 81 段全绿，合计 4727，两次写回 diff 为空 |
| `pytest tests/test_diagnostic_messages_i18n.py --noconftest -q` | 45 passed |
| `pytest tests/test_diagnostic_messages_i18n.py tests/test_error_params_language.py --noconftest -q` | 49 passed |
| `error-text.test.mts` / `error-text-usage` / `function-description-i18n` / `user-manual-markdown` | 166 / 10 / 52 / 25 条全过 |
| Playwright 手册实测（英文 1024×768） | 语言表 `clientWidth=401 / scrollWidth=640`，右列滚动前 `+239px`、滚到最右 `0`；另一张 Aspect 表 438>401 同样可滚 |
| ★视觉复测（修复后，两语言 × 两视口） | 英文 1024×768：2 张表溢出、`overflow-x=auto`、右列 `+239→0`；英文 768×1024：1 张 `+144→-1`；中文两视口：47 张全 0 溢出（无新增横滚）。`.table-scroll` 无 `tabindex`（D17 不变） |

---

# 2026-10-30 晚：示例载荷 i18n（用户截图）+ 两轮独立审计

**触发**：英文界面点「+ → Error body」新建响应模板，正文是
`{ "code": 40001, "message": "参数错误" }`；「Insert snippet → Error response」插入
`"message": "缺少必填参数"`；「HTML page」片段整页中文。

**本轮已修**（推翻旧裁定「代码示例不翻译」，见上文删除线）：

| 注入点 | 修法 | 守卫 |
|---|---|---|
| 新建响应模板三选一 | 中文示例值移出 `ApiDetailView.vue` → `utils/stubTemplates.ts`，按 `locale.value === 'en'` 取 | `scripts/sample-payload-i18n.test.mts`（行为 + TS AST 接线） |
| 一键插入片段（error / html_page） | `Snippet` 加 `snippetEn?`；`onPick` 走 `utils/snippetBody.ts`，**点击时**取语言 | 同上 + 后端 `test_frontend_snippet_menu_english_variants_render` 真渲染 |
| AI 助手语言源 | `AiAssistDrawer.vue` 的 `ui_lang` 从 `navigator.language` 改为 `locale.value === 'en' ? 'en' : 'zh'` | 同上（第 5 组断言） |

**守卫加固**（两轮独立审计发现的两条假绿路径，均已变异验证）：

- **M1 正向不变量**：中文正文含汉字的片段**必须**有 `snippetEn`。原先只遍历「已有英文
  变体的那几条」，新加中文片段却忘写英文时前后端守卫全绿。变异：给 `echo` 加
  `"message": "回显成功"` → 前端 rc=1、后端 `AssertionError: ['echo']`。
- **M2 注释假绿**：正则抽取器不剥注释，把 `snippetEn` 整块 `/* */` 注释掉仍能抽出渲染。
  改为前端用 `@vue/compiler-sfc` + TypeScript AST 读**活的** `SNIPPETS`（注释天然排除），
  接线断言也从 `includes` 换成 AST 调用检查。变异：注释掉 error 的 `snippetEn` →
  前端 rc=1（后端仍绿，边界已写进后端测试 docstring）。

### 本轮 defer（诚实记录，未做）

| # | 项 | 为什么 / 下一步 |
|---|---|---|
| D20 | **英文模式的 AI 提示词仍含中文示例载荷** | ① `_protocol_section` 的"可运行示例"：`欢迎贵宾`/`欢迎新客` 在 `backend/app/services/ai_assist.py:1029`；② `_mode_note_section('text')` 的登录页示例（`:1063-1071`：`欢迎回来`/`用户名`/`请输入账号密码`）。实测 `ui_lang='en'` 的 system prompt 仍含 200+ 个连续 CJK 片段（审计口径：空 `knowledge_text`，json 模式 225 / text 模式 235）。修法：按 `ui_lang` 分支提供英文示例载荷；**必须同步更新 `backend/benchmark/tests/golden_prompts.json` 的 en 条目并复跑 `backend/benchmark/tests/test_variants.py`**（`ai_assist.py:1118-1120` 与 `:1127` 的注释写明 few-shot 的文本与位置是基准实测锁定的，`:1166` 附近是组装顺序，不是 few-shot 注释）。本轮未做：属独立工作流且需基准重跑，避免与并行会话的 AI 助手主线冲突 |
| D21 | 导入路径的默认示例名写死中文 | `backend/app/routers/port.py:902` 是硬编码字面量 `name=ex_validated.name or "默认响应"`，`:1104` 是 `default_example_name("zh-CN")` 调用（该函数定义在 `models/example.py:59-60`）；`schemas/example.py:95` 同源默认值。英文界面 OpenAPI 导入后示例名仍是「默认响应」。修法：按 `Accept-Language` 或前端 locale 传入 |
| D22 | 新项目 `faker_locale` 默认 `zh_CN` | `backend/app/models/project.py:78`、`backend/app/template/faker_locales.py:62`。英文界面新建项目后 `faker.name()` 仍产中文姓名。现有守卫把 faker 生成值当**数据**不判（`test_manual_consistency.py` 已注明），是否随 UI 语言默认需产品裁决 |
| D23 | 英文 `html_page` 片段渲染出中文人名 | 同上：`faker.name()` 是数据不是文案。若产品要求"英文界面不出现中文数据"，需给 `faker.name()` 加语言参数（影响引擎契约，非本轮范围） |

### 本轮实测

| 命令 | 结果 |
|---|---|
| `npm test` | EXIT=0，0 个 ✗ |
| `npm run build` | EXIT=0 |
| `pytest tests/test_manual_consistency.py -q --noconftest` | 49 passed |
| `node scripts/sample-payload-i18n.test.mts` | 43/43（AST 版，原 23 条） |
| 变异 6 条（M1 / M2 / S1 结构漂移 / S2 注释伪装 / S5 空白变体 / A1 语言源） | 全部按预期红，还原 cmp 一致 |
| Playwright 英文界面 | 新建 Error body → `"Invalid parameters"`；插入 error 片段 → `"Missing required parameter"` |
| Playwright 中文界面 | 插入 error 片段 → `"缺少必填参数"`（英文变体没有顶掉中文） |

---

## 2026-10-31 收尾：D20 / D21 / D22 / D23 状态

> 上表是 10-30 的原始记录，**不改写**；本节只记「后来做了什么、证据在哪」。

| # | 状态 | 落点与判据 |
|---|---|---|
| D20 | **已完成**（`5f6e825`） | `ai_assist.py` 的 `_SWITCH_SAMPLE_COPY` / `_LOGIN_PAGE_EXAMPLE_EN` 按 `ui_lang` 取示例载荷；新增 `normalize_ui_lang()`，路由层与 `build_system_prompt()` 各归一化一次（`'zh-CN'` 不再被判成英文）。`golden_prompts.json` 增加 en+text 条目并重生成。守卫 `backend/benchmark/tests/test_prompt_payload_language.py`（17 条）：英文提示词不含 `ZH_PAYLOAD_TOKENS`、中文提示词**仍有**这些词（正样本）、两语言登录示例结构一致且都能过 `lint_template` |
| D21 | **已完成** | `port.py`：`ImportRequest` / `OpenApiImportRequest` 新增 `locale: 'zh'\|'en'`（默认 zh，老客户端不变），透传到 `_execute_import(..., locale)` 与 `openapi_to_native(spec, locale)`；`ApiExample(name=…)`、`where=` 的中文兜底名全部改为 `default_stub_name = default_example_name(locale)`。前端 `api/port.ts` 两个导入入口发 `uiLangFor(currentLocaleTag())`（界面语言，不是 navigator.language）。**另修一处死代码**：`ExampleImportBase` 继承了 `ExampleBase.name` 的中文默认值，Pydantic 在校验阶段就填上「默认响应」，导入内核的 `or default_stub_name` 永远不生效 —— 改为 `name: str | None = Field(default=None, …)`（创建入口的基类默认值不动）。两个端点用**关键字** `locale=body.locale` 传（审计 P2：位置传参时与 strategy 互换，守卫仍绿）。守卫 `backend/tests/test_import_locale.py`（15 条，表达式从源码 AST 取出后求值；另钉「`default_stub_name` 只赋值一次」「`stub_name = ex.name`」）+ `tests/test_port.py` 三条 API 级测试（locale / OpenAPI locale / 显式名保留，真实 MySQL）+ 前端 `sample-payload-i18n.test.mts` 第 6 节 |
| D21 附带修复 | **已修** | HEAD 的 `badStub` p3 条件写反（`str(stub_name) if is_zh_default else "untitled example"`）：**自动名**「默认响应」反而被塞进英文模板，用户起的名字被替换成 `untitled example`。改为 `str("untitled example" if is_default_stub else stub_name)`；同时 p3/p4 补 `str(...)` 包裹，修掉 `test_error_contract.py::test_params_values_are_always_str_or_repr_wrapped` 里 port.py 的两处存量违规（该测试另 6 处违规在 `routers/ai_assistant.py`，属并行会话脏文件，未动） |
| D22 | **已完成（新建入口）** | 前端 `createProject()` 发 `faker_locale: payload.faker_locale \|\| defaultFakerLocale()`（英文 `'en'`、中文 `'zh_CN'`；兜底在 spread **之后**，显式 `undefined` 不打掉默认值 —— 审计 P2；第二轮审计后由 `??` 改 `\|\|`，让表单空串也回落默认）。**后端补接收**：审计 P1 发现 `ProjectCreate` 原本没有该字段，Pydantic `extra=ignore` 把前端值静默丢掉（纯前端守卫只验证载荷形状，看不见）—— 已加 `faker_locale: str \| None`，创建时走 `_require_supported_faker_locale`（与更新同口径，非法 400），落库 `body.faker_locale or DEFAULT_LOCALE`。删项目还原也带回该字段（`recycle.py`；否则英文项目删了再还原变中文）。⚠️ 英文用 `en` 不是 `en_US`（`faker_locales.py` 裁定 `${faker_en}` 取中性英语）。存量项目不改（用户数据） |
| D23 | **随 D22 收敛，不另改引擎** | 新建项目按界面语言生成 faker 数据；存量项目仍是项目设置里的 `faker_locale`（用户数据，需用户自行切换）。给 `faker.name()` 加语言参数会动引擎契约，不做 |
| D22 已知缺口 | **defer** | ① AI 助手「新建项目」动作（`app/services/ai_assistant/write_actions.py` 建 `Project` 时不带 `faker_locale`）—— 该文件是并行会话脏文件，未动；② 第三方客户端发 `locale: "zh-CN"` 会 422（字段 pattern 只收 `zh\|en`；旧版无此字段、会被忽略）—— 前端已归一化，影响面小，记此备查 |
| D21 已知文案退化 | **接受（记录）** | zh 导入自动名（「默认响应」）且模板非法时，`badStub` 的 p3 现在显示中性英文 `untitled example`（旧版显示「默认响应」）。这是 params 必须语言中立的代价：旧客户端不传 locale 时，locale 与渲染语言可能不一致。守卫已钉住该行为；要两全需 params 按语言分两套（`params_en`），非本轮范围 |

### 本轮实测（2026-10-31）

| 命令 | 结果 |
|---|---|
| `pytest tests/test_import_locale.py --noconftest` | 15 passed |
| `pytest tests/test_import_locale.py tests/test_error_params_language.py tests/test_diagnostic_messages_i18n.py --noconftest` | 66 passed |
| `pytest tests/test_error_contract.py --noconftest` | 1 failed —— `test_params_values_are_always_str_or_repr_wrapped` 仅剩 `routers/ai_assistant.py` 6 处（HEAD 即红，并行会话脏文件，未动） |
| `pytest tests/test_port.py tests/test_upstream_snapshots.py tests/test_projects.py tests/test_recycle.py`（真实 MySQL） | 154 passed（含 locale / OpenAPI locale / 显式名 / 创建 faker_locale / 还原 faker_locale 共 5 条 API 级测试） |
| `npm run build` | EXIT=0 |
| `npm test` | EXIT=0，67 组「全部通过」，0 个 ✗ |
| `node scripts/sample-payload-i18n.test.mts` | 63/63 |
| `node scripts/recount-assertions.mjs --write` | 83 段全绿，断言合计 4816 → 4818 |
| 后端变异 17 条（p3 反转 / 默认名写死 / 漏传 locale / 位置传参 ×2 / ApiExample 写死 / stub_name 来源 / 二次赋值 / 导入 schema name 回退 / p4 未包裹 / p4 不走 helper / p3 不走 helper / 创建字段缺失 ×3 / 还原不带 locale） | 全部按预期红，还原 cmp 一致 |
| 前端变异 13 条（导入 locale 接线 F1-F4；faker_locale 默认值 / 显式覆盖 / 无兜底 / 兜底写死 / `undefined` 兜底 / spread 顺序 G1-G7；早期 2 条结构变体） | 全部按预期红，还原 cmp 一致 |

### 第二轮审计修复（守卫盲区 + 历史快照）

第二轮审计确认 D21/D22 的修复真实生效，但指出若干**守卫盲区**与低危边界。逐条修掉并做变异验证：

| # | 问题 | 修法 |
|---|---|---|
| P2-1 | 前端守卫只断言 `faker_locale`，删掉 `...payload` 仍绿（createProject 只发一个字段 → 422） | 增加 `make(...).code === 'c1'` 断言 |
| P3-1 | `_assignments` 只认 `ast.Assign` + `Name` 目标，`AnnAssign` / 多目标 / `for` 可绕过「只赋一次」 | 改为按 `Store` 上下文收集全部绑定形态（Assign / AnnAssign / AugAssign / for / 海象 / 推导式）；`x[var] = 1` 属读，不计数 |
| P3-2 | `is_default_stub` 没有「只绑定一次」守卫 | 新增同名守卫 |
| P3-3 | `??` 会把表单空串原样发后端 → 422 | 改 `\|\|`（合法 locale 必为非空串），守卫加空串用例 |
| P3-4 | `defaultFakerLocale` 守卫缺 `en-US`，去掉 `uiLangFor` 仍绿 | 加 `en-US → en` 用例 |
| P3-5 | 还原快照的 `faker_locale` 不校验：非字符串 TypeError 500、超长 MySQL 1406 500 | 新增 `_restored_faker_locale()`，非法 / 缺失收敛为默认 |
| P3-6 | 老快照（无该键）还原无测试 | `test_restore_old_snapshot_without_faker_locale_falls_back`：缺键 / null / 已下线 / 超长 / 非字符串 5 种快照均落 zh_CN |
| P3-7 | 新增字段校验排在 code 冲突前，同时非法时 409 变 400 | 校验移到冲突检查之后；测试断言 409 |

实测：

| 命令 | 结果 |
|---|---|
| `pytest tests/test_import_locale.py --noconftest` | 16 passed |
| `pytest tests/test_port.py tests/test_projects.py tests/test_recycle.py`（真实 MySQL） | 56 passed |
| `npm run build` | EXIT=0 |
| `npm test` | EXIT=0 |
| `node scripts/recount-assertions.mjs --write` | 83 段全绿，断言 4818 → 4821 |
| 变异 8 条 | B1 AnnAssign 二次绑定 → `test_default_stub_name_assigned_once` 红（被赋值 2 次）；B2 is_default_stub 二次绑定 → 同名守卫红；B3 负向控制（`x[var] = 1`）→ 16 passed 保持绿；B4 还原不校验 → `'xx_YY' == 'zh_CN'` 红；B5 校验顺序回退 → `400 == 409` 红；F1 删 `...payload` → spread 断言红；F2 `\|\|`→`??` → 空串断言红；F3 去掉 `uiLangFor` → en-US 断言红。8/8 符合预期，还原 cmp 一致 |

### 第三轮审计修复（守卫绕过 + 验收口径）

第三轮审计未发现当前生产路径的 P0/P1，但确认 4 个 P2（3 个守卫绕过 + 1 个验收不可复现）与若干 P3。逐条修掉：

| # | 问题 | 修法 |
|---|---|---|
| P2-1 | `_assignments` 漏掉 with / except / match / import / def / class / type / del 等绑定形态，`with ... as default_stub_name` 可绕过「只赋一次」 | 换成作用域感知的 `_binding_nodes()`：按 AST 节点穷举绑定形态；不进嵌套函数 / 类体，推导式目标不算（海象仍算） |
| P2-2 | `_func` 取第一个同名函数，前置诱饵可让全部静态守卫盯着假函数 | 同名定义必须唯一，否则判据失效（红） |
| P2-3 | 前端守卫只传 `defaultFakerLocale=()=>'en'`，调用点写死 `'en'` 全绿 | 增加 zh 默认用例；另加 `createProject` / `defaultFakerLocale` 顶层定义唯一断言 |
| P2-4 | 干净检出（`git archive`）不可构建：已提交源码 import 未跟踪的 `@/composables/*`，7 个守卫脚本也未跟踪 | **非本 diff 引入**（`b436d03` 同样失败，属并行会话未提交文件）。按约束不提交他人文件；验收数字注明「来自工作树」 |
| P3 | 收集器误伤：仅注解、嵌套函数局部、类体、推导式目标 | 已随 P2-1 的作用域感知修掉；新增 23 条参数化自证（该抓的抓、该放的放） |
| P3 | `default_stub_name` 改成手写三元，两条求值守卫仍绿 | 新增结构断言：必须是 `default_example_name(locale)` 调用 |
| P3 | 还原测试缺 dict / list 用例，去掉 `isinstance` 仍绿；缺正样本 | 增加 dict / list / keep-en 用例，断言用字面量 `zh_CN` / `en` |
| P3 | 未来 Faker 新增 >String(10) 的 locale，还原仍 500 | `_restored_faker_locale` 的长度上限从列定义取（不抄字面量） |
| P3 | `'  '` 纯空白透传（`\|\|` 只兜 falsy） | 前端 `.trim()`；后端创建 / 更新都 strip 后再校验与落库 |
| P3 | 409 注释过宽（schema 级非法先 422） | 注释 / 测试限定为「路由级非法」 |
| P3 | create 把 null 当缺省、update 把 null 当非法 | 记录为有意差异（当前无入口发 null），在更新处注释说明 |

实测：

| 命令 | 结果 |
|---|---|
| `pytest tests/test_import_locale.py --noconftest` | 40 passed（含 23 条绑定形态自证） |
| `pytest tests/test_port.py tests/test_projects.py tests/test_recycle.py`（真实 MySQL） | 57 passed |
| `npm run build` | EXIT=0 |
| `npm test` | EXIT=0 |
| `node scripts/recount-assertions.mjs --write` | 83 段全绿，断言 4821 → 4825 |
| 变异 12 条 | C1 with-as 二次绑定→只赋一次红；C2 收集器丢 with 分支→自证红；C3 仅注解误算→自证红；C4 同名诱饵→`定义了 2 次` 红；C5 手写三元→helper 结构断言红；C6 去列宽→`'xxxxxxxxxxx' == 'zh_CN'` 红；C7 创建不 strip→`400 == 201` 红；C8 更新不 strip→`400 == 200` 红；F4 写死 en→zh 默认红；F5 去 trim→空白红；F6 同名诱饵→唯一性红；F7 只挑两字段→spread 红。12/12 符合预期，还原 cmp 一致 |

> 干净检出说明：上述 `npm run build` / `npm test` 数字来自当前工作树（含并行会话的未跟踪 `frontend/src/composables/` 与守卫脚本）。`git archive f5ec0e9` 的干净检出构建失败早于本 diff（`b436d03` 同样失败），按「不提交并行会话文件」约束未处理。

### 第四轮审计修复（守卫完整性）

第四轮审计未发现生产 P0/P1，确认 5 个 P2（均为守卫完整性）与若干 P3：

| # | 问题 | 修法 |
|---|---|---|
| P2-1 | `_binding_nodes` 跳过嵌套作用域，漏掉 `nonlocal var` 重绑 | 嵌套 def/class 声明 `nonlocal var` 时进入其 body 收集；`global` 不算（指向模块作用域） |
| P2-2 | `is_default_stub` 只查两侧不查运算符，`==`→`!=` 全绿 | 断言 `ops == [ast.Eq]` |
| P2-3 | 前端只取第一个 return，`if (true) return 'en'` 短路全绿 | 递归收集全部 return，要求恰好 1 个；createProject 的 return 必须是 `api.post(...)` |
| P2-4 | `_func` 唯一性断言自身无测试；模块级 `_execute_import = _v2` 可重绑 | 新增 dup-def 自证 + `_binding_nodes(TREE, "_execute_import") == 1` |
| P2-5 | 23 条自证漏掉 async / match 捕获 / 默认参数 / 装饰器等分支 | 自证扩到 37 条（28 正 + 9 负），含 nonlocal、async for/with、MatchStar/MatchMapping、默认参数/装饰器/基类、lambda 作用域 |
| P3 | 推导式内 lambda 的海象被误计 | `scope_walruses` 跳过 lambda / 嵌套 def / 类体 |
| P3 | `_func` 把嵌套同名函数误判为重名 | 只看模块级 `tree.body` |
| P3 | `_badstub_p3` 取第一个，第二处 badStub 逃检 | 要求恰好一处 |
| P3 | locale 白名单测试不钉 `ja` | 加 `ja` 拒绝用例 |
| P3 | 端点守卫不查其它关键字参数 | 关键字集合必须恰好 `{locale}` |
| P3 | 签名守卫不认 kwonly / posonly | 默认值合并 posonly / args / kwonly |
| P3 | 快照值 `" en "` 不 strip 被丢 | 先 strip 再判定；加 old-space 正样本 |
| P3 | 更新侧空白 400、创建侧落默认 | 更新侧空白也重置默认，两侧同口径 |
| P3 | 前端 `.trim()` 对非字符串抛 TypeError | `String(x ?? '').trim()`，交给后端 422 |

实测：

| 命令 | 结果 |
|---|---|
| `pytest tests/test_import_locale.py --noconftest` | 56 passed（37 条绑定形态自证 + 2 条守卫自证） |
| `pytest tests/test_port.py tests/test_projects.py tests/test_recycle.py`（真实 MySQL） | 57 passed |
| `npm run build` | EXIT=0（工作树） |
| `npm test` | EXIT=0（工作树） |
| `node scripts/recount-assertions.mjs --write` | 83 段全绿，断言 4825 → 4828 |
| 变异 14 条 | D1 nonlocal 重绑→只赋一次红；D2 `==`→`!=`→Eq 断言红；D3 削弱 `_func`→自证红；D4 模块级重绑→`2 == 1` 红；D5 第二处 badStub→`2 处` 红；D6 多传 strategy→关键字集合红；D8 还原不 strip→`old-space` 红；D9 更新空白→`400 == 200` 红；D10 放宽 ja→`DID NOT RAISE` 红；D11/D12 前端提前 return→唯一 return 红；D14 丢 MatchStar→自证红；D15 不处理 nonlocal→自证红；D16 推导式 lambda 误计→负向用例红。14/14 符合预期，还原 cmp 一致 |

**已知残留（记录，不再加守卫）**：`sys._getframe().f_locals` 可改写快速局部（Python 3.13 实测），静态守卫看不见；`exec` / `eval` / `locals().update` 实测**不能**改写快速局部。这类反射写法属于「故意绕过」，应在 review 拦，而不是把守卫堆成解释器。

### 第五轮审计修复（收尾：只修已确认的洞，不新增守卫类别）

第五轮审计确认生产路径无 P0/P1，但发现 1 个**真 bug**（前端收集器）与 5 项守卫完整性 / 覆盖缺口（4 个 P3 + 模块级单绑推广）。按元结论「停止新增守卫类别」，本轮只做收尾：

| # | 问题 | 修法 |
|---|---|---|
| 真 bug | `collectReturns` 的回调 `(c) => collectReturns(c, out)` 返回数组（真值），`ts.forEachChild` 把真值当「提前结束」→ 每个节点只走第一个子节点，`try { return A } finally { return B }` 只数到 1，`=== 1` 断言假绿 | 回调加花括号返回 `undefined`；新增收集器自证（喂合成 try/finally，必须数到 2） |
| P3-2 | `scope_walruses` 遇 Lambda 整体 return，连**默认参数**也跳过；`[(lambda x=(target := 1): x) for _ in ...]` 实测绑外层（`f()` 返回 1），收集器返回 0 | Lambda 只扫默认参数（defaults + kw_defaults），不扫 body；新增正向样本 |
| P3-6 | `String(...)` 无自证：回退成 `(payload.faker_locale \|\| '')` 时 73/73 仍绿 | 加 `faker_locale: 42 → '42'` 用例 |
| P3-7 | nonlocal 自证样本不可编译（外层无绑定，`compile` 报 `no binding for nonlocal`），守卫在测一段不存在的代码 | 样本前置 `target = 0`（期望 2）；参数化测试对**每个**样本执行 `compile`，让「不可编译样本」本身变红 |
| P3-8 | `where=f"导入响应「{ex_validated.name or default_stub_name}」"` 无守卫：改回写死中文时全部静态守卫仍绿 | `test_port.py` 新增错误路径行为测试：非法正则触发 400，en 消息含 `Untitled`、zh 含 `默认响应` |
| 推广 | 模块级单绑只查 `_execute_import` | 参数化覆盖 `openapi_to_native` / `default_example_name`（后者在 port.py 是 import 绑定） |

实测（工作树，2026-10-31）：

| 命令 | 结果 |
|---|---|
| `pytest tests/test_import_locale.py --noconftest` | 59 passed（含 38 条绑定形态自证、每条样本的 `compile` 自证、3 条模块级单绑；其余为既有守卫） |
| `pytest tests/test_port.py tests/test_projects.py tests/test_recycle.py`（真实 MySQL） | 58 passed |
| `node scripts/sample-payload-i18n.test.mts` | 75/75（新增收集器自证 + `String` 自证） |
| `npm test` | EXIT=0，83 段全绿 |
| `node scripts/recount-assertions.mjs --write` | 83 段全绿，断言 4828 → 4830 |

变异（7 条，逐条「变异 → 哪个断言红」，脚本备份 / grep 确认落盘 / `finally` 还原 / `cmp` 字节一致）：

| 变异 | 红的断言 |
|---|---|
| B1 `where=` 去掉 `or default_stub_name` | `test_import_bad_regex_where_uses_locale_default_name`：`assert 'Untitled' in ...「None」` |
| B2 恢复旧版「Lambda 一律跳过」 | `test_binding_collector_covers_python_binding_forms[[(lambda x=(target := 1): x) for _ in range(1)]-1]`：`assert 0 == 1` |
| B3 nonlocal 样本去掉 `target = 0` | 同名参数化测试：`SyntaxError: no binding for nonlocal 'target' found` |
| B4a port.py 末尾重绑 `openapi_to_native = None` | `test_module_level_bindings_are_unique[openapi_to_native]`（另两条行为测试也红） |
| B4b port.py 末尾重绑 `default_example_name = None` | `test_module_level_bindings_are_unique[default_example_name]`（另两条行为测试也红） |
| F1 收集器回调去掉花括号 | 自证断言 `✗ ★collectReturns 能数到 try/finally 里的两个 return`；**其余 74 条全绿** —— 真实源码没有双 return，证明这条自证不可省 |
| F2 去掉 `String(...)` 包装 | 脚本非零退出：`TypeError: (payload.faker_locale ?? "").trim is not a function`（未捕获异常，不是干净断言，但门禁确实变红） |

**元结论：停止新增守卫类别。** 剩余可攻破点全是「故意写怪代码 / 反射 / 结构不可判定」，继续加守卫的边际收益已低于维护成本。后续若再审计，只修**生产可达**的缺陷。

**已知残留（记录，不再加守卫）**：

| # | 残留 | 原因 / 影响 |
|---|---|---|
| D24 | 深链 nonlocal：`f` 里 `g` 里 `h` 声明 `nonlocal target`（`g` 不声明）时，收集器不下探 `h` | Python 允许跳过中间层；守卫会漏计，但属于罕见写法 |
| D25 | 合法重构误伤：守卫钉了 AST 形状（如 `default_example_name(locale)` 必须无关键字） | 加 `lang=` 等合法参数会让守卫红，需人工同步；这是「守卫看实现」的固有代价 |
| D26 | 装饰器包装：`@wrap` 改变函数行为但 AST 仍是被装饰的原函数 | 静态守卫看不见运行时替换；review 兜底 |
| D27 | 反射改写：`sys._getframe().f_locals` 可改写快速局部（Python 3.13 实测） | 同第四轮记录，属故意绕过 |
| D28 | astral 区汉字（U+20000+）不在 CJK 正则范围内 | 英文文案里混入扩展 B 区汉字可逃过「无汉字」断言 |
| D29 | 导入端点 `locale: " "` 被 schema pattern 拒绝（422），不是归一化成 zh | 前端始终发归一化值；第三方客户端需自行归一化 |
| D30 | D16：干净检出（`git archive`）构建仍红 | 并行会话未跟踪的 `frontend/src/composables/` 与 7 个守卫脚本；非本 diff 引入，按约束不提交他人文件 |

### 第六轮：`5ea3b53` 的对抗审计（2026-10-31）

对 `5ea3b53` 的独立对抗审计（含 A-F 六项实测与变异）结论：**无 P0/P1/P2**，仅 4 条 P3。逐条处理：

| # | 问题 | 处理 |
|---|---|---|
| P3-1 | `where=` 错误路径测试只验 en 含 `Untitled`，同时混入「默认响应」仍绿 | 补 `assert "默认响应" not in r_en.text`；变异「en 里塞入两个名字」由绿转红 |
| P3-3 | 两处注释写 `'42'` 会被后端 **422**，实际是路由级 **400**（`min_length=2` 放行 '42'） | 注释更正为 400 |
| P3-7 | 本文档两处措辞不精确（「5 个 P3」实为 4 个 P3 + 推广；59 passed 的组成相加不等于 59） | 已改 |
| P3-2/4/5/6 | 见下方 D31-D34 | 按元结论**记录不修** |

新增残留：

| # | 残留 | 原因 / 影响 |
|---|---|---|
| D31 | 模块级单绑守卫对「同对象重复 import」误报，对「函数内 `global` 重绑并在模块级调用」漏报 | 前者是合法写法却红，后者属故意绕过；区分「同一对象」需做导入语义解析，收益低 |
| D32 | `collectReturns` 会计入嵌套函数的 return，合法 IIFE 重构会假红「createProject 只有一个 return」 | 收集器未区分函数作用域；真实源码无嵌套 return，保留现状并记录 |
| D33 | zh 错误模板混入英文 params：`badExampleField` 的 p1/p2（`port.py:890`）、`badStub` 的 p3（`port.py:966`）/ p4（`port.py:974`）+ `zh-CN/errors.ts:235,240` | **既有裁定**：params 必须语言中立；p3 仅在自动名时固定 `untitled example`（用户命名保留原名），p4 固定 `import_error_reason_en`；代码处已有注释说明 |
| D34 | 项目 `faker_locale` 单空格（`" "`/`"\t"`）先被 schema `min_length=2` 拒成 422，双空格才进路由 strip 成默认 | schema 先于路由；新建走 `createProject` 的 `.trim()`，更新页是固定选项 `el-select`（无 allow-create），实际不会发空白；仅第三方客户端边界 |

> `094d14a` 的复核审计（2026-10-31）：负向断言经变异实测有效（只有它红）；400 注释与实际一致；D31-D34 属实（D33 行号 / D34 措辞已按复核意见修正）；提交只含测试 / 注释 / 文档，**未引入生产可达缺陷**。至此本线收口：不再新增守卫，只处理生产可达缺陷。
