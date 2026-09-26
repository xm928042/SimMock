# 预览区统一形态规格（2026-09-27）

> 目标：把「凡是预览正文的地方」统一成响应模板响应预览那一套形态 —— 行号 + 三角折叠 +
> JSON/XML/HTML/纯文本自适应。不新增渲染器，只有一个渲染内核 + 一个共用深底盒子。
> 范围：14 处预览（裸 pre 的 B1–B11 + 已达标的 A1–A3 的盒子）。
> JsonTreeView 的树渲染逻辑一行不动。

## 1. 背景

平台里预览正文的地方有 14 处，形态却分三派：

- `JsonTreeView` 派（有行号 + `∨/›` 三角）：响应模板实时预览的 json/xml/html 分支、
  试一试抽屉的响应体、调用日志的请求/响应 Body。
- 裸 `<pre>` 派（无行号、无三角）：前后置步骤的步骤预览、数据银行操作试运行结果、
  AI 生成 SQL 的样例数据、函数库运行返回值、生成的 SQL 文本、历史版本正文、
  AI 覆盖前的并排对比、审计差异的前后块、AI 生成的推理/输出/模板草稿、调用日志的原始 JSON。
- 半吊子派：响应模板 Text 格式分支是裸 `<pre>`（text 没有结构可折，但也没有行号）。

深色底也有三套并存：`#1e1e1e`（code 卡 / 试一试 body / 日志 body / 步骤预览面板）、
`#262626`（响应预览内盒）、`#161616`（步骤预览内盒特例）。用户看到的是「同一种预览，
三种长相」。

## 2. 范围

### 2.1 要改（11 处）

| # | 位置 | 现状 | 改法 |
|---|---|---|---|
| B1 | `frontend/src/components/workbench/ApiStepsPane.vue:186` | `<pre class="ad-steps-preview-json" v-html="highlightBody(r.body)">` | `<BodyPreviewBox :text="r.body" :format="r.kind" />`；删 `highlightBody` import、`.ad-steps-preview-json` 整块样式与 9 条 `:deep` 配色；`r.truncated` 提示行保留 |
| B2 | `frontend/src/components/workbench/DataBankDrawer.vue:72-84` | 浅底 `<pre>{{ formatJson(runResult.result) }}</pre>` | 改用 `utils/stepTestFormat.buildStepTestResult()` 取 status/kind/body/truncated；弹窗内补状态摘要行；体部走同一个盒子；捕获变量 tags 不动 |
| B3 | `frontend/src/components/workbench/DataBankDrawer.vue:279` | 浅底 `<pre>` 样例数据 | `format="json"` |
| B4 | `frontend/src/components/workbench/FunctionLibrary.vue:72` | 浅底 `<pre class="expr-out">` | `format="auto"` |
| B5 | `frontend/src/components/workbench/DataBankDrawer.vue:277` | 浅底 `<pre>` 生成的 SQL | `format="text"` |
| B6 | `frontend/src/components/workbench/ExampleEditor.vue:386` | 响应预览 Text 分支 `<pre class="preview-box">` | 接同一个盒子；`.preview-box` 样式删除（搬进盒子） |
| B7 | `frontend/src/components/workbench/ExampleEditor.vue:493` | 历史版本正文 `.ver-body` 浅底 | `format="auto"`、`max-height="360px"`；`.ver-body` 删除 |
| B8 | `frontend/src/components/workbench/ExampleEditor.vue:903-916` | `ElMessageBox.confirm` + `dangerouslyUseHTMLString` 拼两段 `<pre>` | 改 `el-dialog`：左右两栏各一个盒子（`format="auto"`）+ 行数对照 + 1500 字截断 + 确认/取消，Promise 化 |
| B9 | `frontend/src/components/AuditDiff.vue:53-57,74-76` | 浅底 `.ad-pre` 前后块与完整 JSON | 各自一个盒子（`format="auto"`）；`.ad-pre` 删除 |
| B10 | `frontend/src/components/workbench/AiAssistDrawer.vue:112,116,122,124,193` | 浅底 `.aa-pre` / `.aa-gen-node-preview` | 推理 / 流式输出 / 样例输出 `format="text"`；模板草稿 `format="auto"`；流式两处固定 `max-height` |
| B11 | `frontend/src/components/workbench/LogDetailDrawer.vue:85` | 浅底 `.raw-box` 全量 JSON | `format="auto"` |

### 2.2 已达标的三处（A1–A3）：树渲染不动，盒子统一

`ExampleEditor.vue:371-385` 响应预览的 json/xml/html 三分支、`TryRunner.vue:155` 试一试响应体、
`LogDetailDrawer.vue` 请求/响应 Body —— **`JsonTreeView` 的用法与 props 一行不改**
（它们已通过 §3.1 的内核增强在 text 分支受益）。但**外层盒子统一换成 `BodyPreviewBox`**：

- A1 三个分支：`.preview-box` → 盒子（样式照抄自它，视觉零变化；重复 CSS 删除）。
  html 分支的「源码 + 预览」头部进 `head` 插槽。
- A2 `.sr-body-wrap`（`#1e1e1e`）→ 盒子。
- A3 body wrapper（`#1e1e1e`）→ 盒子。

不改盒子的话，A2/A3 的 `#1e1e1e` 与其余处的 `#262626` 就是两套深色 —— 与「全都改、
照抄响应预览」的裁定冲突。

### 2.3 非目标

- 不给 HTML 结果加「在新窗口预览」按钮（响应模板已有，其余地方不新增 —— 那是新功能不是样式统一）。
- 不改 `JsonTreeView` 的树逻辑、配色 token、toolbar、note、1MB/5000 节点上限。
- 不做浅色主题变体（用户裁定：全部深底，照抄响应预览现状）。
- 不动任何后端接口、数据模型、迁移。

## 3. 架构

```
调用点（B1–B11）
   └─> BodyPreviewBox（新增，薄壳：深底盒子 + max-height + head 插槽）
         └─> JsonTreeView（唯一渲染内核：树 / 行号 / 三角 / 上限 / 配色）
               └─> utils/highlight.ts（着色 + 新增 splitHighlightedLines）
```

### 3.1 `components/common/JsonTreeView.vue`：只补 text 分支的行号

树分支（JSON / XML）已有一切，不动。text 分支（`treeKind === 'text'`）现在是一整块
`<pre class="jtree-fallback" v-html="fallbackHtml">`，没有行号。补法：

1. `fallbackHtml` 照旧由整块 `highlightBody()` 产出 —— **着色结果逐字不变**。
2. 新增 `splitHighlightedLines(html: string): string[]`，把这段 HTML 按 `\n` 切成行数组，
   每行是自闭合合法 HTML。
3. 行数 ≤ `MAX_TEXT_LINES`（5000）时按行渲染，复用树分支同一套行结构
   （`.jt-line` / `.jt-gutter` 行号 counter / `.jt-fold` 空列 / `.jt-code`），
   所以行号列位置、字号、行高与树完全对齐。
4. 行数 > 5000 时退回现在这个单块 `<pre>`，并在 note 里加「行数过多，仅原文展示」。
5. 文本为空或全空白时**不切行**（走原单块 `<pre>`）：否则会出现「只有一个行号、
   没有内容」的怪块。
6. **行数判据取 `fallbackHtml.split('\n').length`（着色后的行数），不能取原文行数**：
   `highlightBody` 嗅探到 `<` 开头会走 `highlightXml` → `formatXml`，而 `formatXml`
   会把标签树**重排成多行**（一个单行 `<a><b>x</b></a>` 能变成 3 行）。按原文判 5000 行，
   着色后可能几万行，上限就漏了。

**为什么不能简单按 `\n` 切 HTML**：`highlightXml` 的注释正则是 `(&lt;!--[\s\S]*?--&gt;)`，
多行 XML 注释会产出一个**跨行**的 `<span class="xk-cmt">`。直接切会切出未闭合标签。
`highlightJson` 的 token 不跨行（字符串里的换行是转义的 `\n`），所以只有 XML 注释这一种情况。

**`splitHighlightedLines` 算法**（跨行 span 续接）：

```
carry: string[] = []                 // 上一行结束时仍打开的 span class 栈（栈序 = 嵌套序）
for seg of html.split('\n'):
    head = carry.map(c => `<span class="${c}">`).join('')     // 行首重开遗留 span
    stack = [...carry]
    for token of seg.matchAll(/<span class="([^"]*)">|<\/span>/g):
        if (开) stack.push(token[1])
        else    stack.pop()                                    // 闭合即弹；空栈也弹，不抛
    tail = [...stack].reverse().map(() => '</span>').join('') // 行尾补闭剩余栈
    out.push(head + seg + tail)
    carry = stack
```

行首重开、行尾补闭，因此每行独立渲染都合法；跨行注释在第二行变成
`<span class="xk-cmt">…</span>` 的完整闭合。函数放 `utils/highlight.ts`（不放组件里，
便于脱离 Vue 单测）。

**上限理由**：200KB 预览上限下，若正文是「每行 1 字符」，能有 20 万行 —— 每个行 3 个元素
就是 60 万节点，主线程会冻结。5000 行与既有 `MAX_NODES = 5000` 同量级。

### 3.2 `components/common/BodyPreviewBox.vue`：新增薄壳

盒子样式**逐条照抄响应模板 `.preview-box` 现有声明**（`ExampleEditor.vue:1981-1991`），
不新配色、不做微调：

| 属性 | 值（= 现状照抄） |
|---|---|
| background | `#262626` |
| border | `1px solid #3e3e3e` |
| border-radius | `8px` |
| padding | `10px 12px` |
| color | `#d4d4d4` |
| font-size | `12.5px` |
| overflow | `auto` |
| max-height | `320px`（可由 props 覆盖） |

接口：

```
props:
  text: string                              // 必填，原始文本
  format?: 'auto'|'json'|'xml'|'html'|'text' = 'auto'
  maxHeight?: string = '320px'
  emptyText?: string = '（空）'
slot:
  head                                       // 盒子内顶部附加内容（响应预览 HTML 分支的「源码 + 预览」按钮）
根元素类名：.mp-body-box（固定，供宿主写并排布局）
```

**并排布局怎么写**：盒子要与兄弟元素并排时（B8 的左右两栏、B9 的 `-`/`+` 符号旁、
A3 的请求/响应两栏），宿主在自己的 scoped 样式里写

```css
.mp-body-box { flex: 1; min-width: 0; }
```

即可命中 —— Vue 会把父 scope id 打到子组件根元素上，不需要 `:deep`。
（说明：`flex: 1` 在 B6 响应预览里是**多余**的，因为那两个宿主要么非 flex、要么高度 auto；
但在 B8/B9/A3 这种真并排的容器里是必需的。两种情况都要写清，否则实现时容易照抄错。）

职责边界（避免职责漂移）：

- 盒子**不做**截断、**不做**格式嗅探、**不定义**任何颜色 —— 全部由 `JsonTreeView` 负责
  （它自带 200KB 着色上限、1MB 建树上限、`note` 提示）。
- 空文本走 `emptyText` 占位，不渲染空盒子。
- 存在的理由只有一条：11 处调用要各传 `format`、各给 `max-height`、各自处理空值占位。
  散着写必然漂移（现在就有一个 `#161616` 漂成了特例）。

## 4. 逐处细则

### B1 步骤预览

- `format` 直接传 `r.kind`（`StepTestResult.kind` 已是 `json|xml|html|text`，
  由 `utils/stepTestFormat.detectBodyKind()` 按内容嗅探 + Content-Type 兜底得出）。
- 外层每条结果的头像行（`第 N 步 / 操作名 / 成功失败 / 状态 / 113ms`）与逐条折叠**不动**。
- 删掉 `.ad-steps-preview-json` 的 9 条 `:deep` 配色：那些是给 `highlightBody` 注入的
  span 补的色，配色已归 `JsonTreeView`（它内部是 `scoped + :deep` 跨组件才生效，
  调用方那份副本本来就是重复维护）。
- `r.truncated` 提示行（「响应体过长，预览只显示前 200KB」）保留：截断发生在
  `buildStepTestResult`（200KB），`JsonTreeView` 看到的已是不超限文本，不会重复提示。

### B2 数据银行操作试运行结果弹窗

- `onRunOp` 里已有 `row`（`BankOperation`）与 `runOperation` 返回的 `data`
  （`{op_type, result, capture}`），直接调
  `buildStepTestResult(row, -1, ms, data)`（`stepIdx` 传 -1，此处不按步号展示）。
- `ms` 现状没测：`onRunOp` 里用 `performance.now()` 包住 `runOperation` 调用，
  与 `ExampleEditor.onTestStep` 同口径。
- 弹窗结构：标题「试运行结果」→ 捕获变量 tags（现状保留）→ 状态摘要行
  （`操作名 · 成功 · {r.status} · {r.ms}ms`，措辞与步骤预览头一致）→ 盒子。
- 副作用（有意为之）：正文从「全量 `formatJson(result)`」变为「http 操作只显示 body +
  状态摘要，db 操作显示整个 result」，且按 200KB 截断。与步骤预览同口径。
  截断时补一行提示（复用 B1 的措辞）。
- `formatJson()` 辅助函数仍被 B3 使用，保留不删。

### B6 响应模板 Text 分支

- text 分支接同一个盒子（`format="text"`）；`.preview-box` 样式删除（搬进盒子）。
- 布局无损失：`.preview-box` 现有的 `flex: 1` 在两个宿主里都是无效声明 ——
  json/xml/text 三分支的父容器 `.preview-output` 是普通块级 div（无对应 CSS 规则），
  html 分支的父容器 `.preview-html-wrap` 是 `flex-direction: column` 且高度 auto，
  `flex: 1`（主轴=高）取不到剩余空间。盒子不需要 `flex: 1`。
- html 分支保留现状结构：`.preview-html-wrap` 里的「源码 + 预览」头部用
  `BodyPreviewBox` 的 `head` 插槽承载，`openPreviewNewWindow` 逻辑与按钮不动。

### B8 AI 覆盖前并排对比

现状是 `ElMessageBox.confirm` 拼 HTML 字符串，里面没有 Vue 宿主，三角折叠做不到。
改法：

- 新增 `el-dialog`（宽 720px，与现状 `customStyle` 一致），内容两栏等宽，各一个
  `BodyPreviewBox format="auto"`。
- 顶部保留「当前模板 N 行 → AI 生成 M 行，确认覆盖？」。
- 保留现有 1500 字截断（`cut()`），两栏各自截断，追加「……（已截断）」。
- `confirmAiApply()` 改为 Promise 化：打开 dialog 并返回 Promise，确认 `resolve(true)`、
  取消 `resolve(false)`。**必须保证只 resolve 一次** —— 确认/取消按钮与 dialog 的
  `@close`（右上 ✕、ESC、点遮罩）都要走同一个收口函数，未 resolve 时按取消处理。
- **顺带去掉这处 `dangerouslyUseHTMLString`**（安全性净收益，且不再需要 `escapeHtml` 拼串）。

### B9 审计差异

- 两处：字段级前后块（`.ad-pre`，长文本/JSON 走这里）与「完整 JSON」兜底。
- 短值仍走现有内联 `<span class="ad-val">` 路径，不动。
- `prettyValue()` 对 `null/undefined` 返回「未设置」——不是 JSON，`format="auto"`
  会落到 text 分支（有行号、无着色），符合语义。
- `.ad-pre` 样式删除；两栏的 `flex: 1` 等宽由盒子容器承担。

### B10 AI 助手草稿

- `n.reasoning` / `n.output`（流式）与 `m.meta.sample_output` → `format="text"`；
  `m.parsed.template` → `format="auto"`（模板草稿多半是 JSON/XML）。
- 流式两处（112/116 行）传固定 `max-height`（reasoning 240px、output 180px）：
  逐 token 增长时若不限高，面板会一路长高把页面顶下去。
- 流式期间行号会随行数增长重排 —— 草稿通常几十行，成本与现状整块 `v-text` 同量级，可接受。

### B11 调用日志原始 JSON

- 「查看原始 JSON」折叠区内容是完整 `detail` 对象，`format="auto"` 会成树；
  这正是该入口的用途（树比一坨文本好读）。`.raw-box` 样式删除。

## 5. 安全与性能

1. **XSS**：所有文本经 `JsonTreeView` —— 树分支用 vnode 渲染（不产生 `v-html`），
   text 分支先 `escapeHtml` 再 `v-html`。与现状同口径，无新增注入面。
   B8 去掉 `dangerouslyUseHTMLString` 是净减少。
2. **性能**：树沿用既有 1MB 文本 / 5000 节点 / 100 层深度上限；text 新增 5000 行上限。
   盒子 `overflow: auto` + `max-height` 保证 10 条结果不会把页面对话框撑到失控。
3. **折叠状态**：每条结果是独立的 `JsonTreeView` 实例，折叠状态互不干扰；
   同一 `stepIdx` 重跑时 `v-for :key` 不变 → 实例复用，`watch(text)` 触发重置折叠态
   （正文变了就重置，与响应预览同行为）。
4. **配色对比度**：深底 `#262626` 上沿用现有 token（正文 `#d4d4d4` ≈ 10:1，
   行号 `#858585` ≈ 4.6:1），均 ≥ 3:1，不新增颜色。

## 6. 验收（DoD 三关）

### 6.1 质疑者审计（逐项写「已核查」/「已修」）

- 协议与语义：B2 的展示口径从「全量 result」变为「http 只看 body」，是否会让用户
  看不到 headers/status？—— 摘要行补齐（`httpSummary` 已含状态码与 Content-Type）。
- 安全：11 处输入是否全部经 `escapeHtml`/vnode？逐处核对，禁止任何新增 `v-html`。
- 存量兼容：纯前端渲染层，无接口/DB/迁移，`pre_steps/post_steps` 契约零变化。
- 前后端契约：本次不改任何 `src/api/*.ts` 类型，`StepTestResult` 结构不变。
- 错误文案：新增的「行数过多，仅原文展示」「……（已截断）」为纯展示文案，
  vendor-neutral，不整页倾倒，不含 500 逃逸。

### 6.2 实际验证

- `cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净（本次唯一的强制命令门槛）。
- `splitHighlightedLines` 边界测试（临时脚本放 `/tmp`，不进工作区）：
  1. 空串 → `[]` 或 `['']`，不抛
  2. 单行无 span
  3. 多行 XML 注释（跨行 span，核心用例）
  4. 标签未闭合（`stack.pop()` 空栈不抛）
  5. 正文含字面量 `</span>`（已 escape 成 `&lt;/span&gt;`，不应被当成闭合标签）
  6. 超 5000 行 → 走单块 `<pre>` 分支
  7. 缩进/空行/CRLF
- 浏览器逐点验收 11 处 + 3 处既有：行号连续、三角可点、JSON/XML/HTML/纯文本四形态
  各自正确、超长与空结果不炸。

### 6.3 测试工程师测试（≥5 个边界用例，等价类/边界值法）

覆盖矩阵之外至少补：脏数据（正文含 `<script>` 与 `&`）、空值（空串/全空白）、
截断（200KB 边界、100 万字符）、超深嵌套（100 层）、宽包（5000 节点）、
跨协议串扰（服务端 Content-Type 说 html 但正文是 JSON —— 嗅探必须以内容为准）、
流式文本持续增长（行号重排不崩）。

### 6.4 手册同步（`docs/user-manual.md`）

- 新增一节「预览区统一形态」：行号 + 三角折叠 + JSON/XML/HTML/纯文本自适应、
  超长自动折叠/退化规则、text 也有行号。
- 数据银行、前后置步骤、调用日志、历史版本、审计日志、AI 助手各章指向该节。
- 现有描述「直接看到结果 JSON」类措辞按新形态校正。

## 7. 改动文件清单

新增：
- `frontend/src/components/common/BodyPreviewBox.vue`
- `docs/superpowers/specs/2026-09-27-preview-unify-design.md`（本文件）

修改：
- `frontend/src/components/common/JsonTreeView.vue`（text 分支行号 + 5000 行上限）
- `frontend/src/utils/highlight.ts`（新增 `splitHighlightedLines`）
- `frontend/src/components/workbench/ApiStepsPane.vue`
- `frontend/src/components/workbench/DataBankDrawer.vue`
- `frontend/src/components/workbench/FunctionLibrary.vue`
- `frontend/src/components/workbench/TryRunner.vue`（A2 盒子统一）
- `frontend/src/components/workbench/ExampleEditor.vue`
- `frontend/src/components/workbench/AiAssistDrawer.vue`
- `frontend/src/components/workbench/LogDetailDrawer.vue`（A3 盒子 + B11）
- `frontend/src/components/AuditDiff.vue`
- `docs/user-manual.md`
