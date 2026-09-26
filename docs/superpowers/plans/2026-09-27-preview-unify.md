# 预览区统一形态 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 把平台里 14 处「预览正文」统一成响应模板响应预览那一套形态 —— 行号 + 三角折叠 + JSON/XML/HTML/纯文本自适应，共用一个渲染内核（`JsonTreeView`）与一个共用深底盒子（`BodyPreviewBox`）。

**架构：** 盒子（`BodyPreviewBox`）只负责「深底 + 圆角 + 内距 + max-height + 可选头部」，渲染全部委托 `JsonTreeView`（唯一内核：树解析、行号 counter、`∨/›` 三角、1MB/5000 节点上限、Postman 配色）。盒子样式**逐条照抄**响应模板原 `.preview-box` 声明，不新造配色。本次唯一的新算法是 `splitHighlightedLines`（把整块着色 HTML 切成每行自闭合的行数组，处理 XML 多行注释的跨行 `<span>`），落在 `utils/highlight.ts` 里可脱离 Vue 单测。

**技术栈：** Vue 3 `<script setup>` + TypeScript（`target/lib: ES2022`）、Element Plus、scoped CSS。**前端无单测框架**（无 vitest），纯函数测试用 `node --experimental-strip-types` 跑 `/tmp` 下的 `.mts` 脚本；组件层验证靠 `vue-tsc --noEmit` + 浏览器巡检。

**规格：** `docs/superpowers/specs/2026-09-27-preview-unify-design.md`

---

## 全局约定（三条，违反即返工）

1. **盒子统一视觉，`max-height` 沿用各处现状。** 盒子默认 `320px`，但**只在原处没有高度限制时才用默认**。已有值必须显式传：步骤预览 320、函数库 180、AI 思考/输出 200、AI 模板/样例输出 260、日志原始 JSON 480、审计完整 JSON 360、历史版本 360、试一试 320、响应预览**不传**（现状无上限）。
2. **每换一处，顺手删掉因此死掉的 CSS 与 import**，且必须先 `grep` 确认该类名/符号在文件里再无第二处引用（`aa-gen-node-preview` 在 `AiAssistDrawer.vue` 里有**两条重复规则**，两处都要处理）。
3. **唯一强制命令门槛：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净。** 每个任务收尾前跑一次；不干净不算完成。

### 纯函数测试怎么跑（本计划所有脚本都长这样）

脚本放 `/tmp`（不污染工作区），用环境变量传绝对路径做动态 import：

```bash
cd <worktree>/frontend
HL_SRC="$PWD/src/utils/highlight.ts" node --experimental-strip-types /tmp/xxx.mts
```

`highlight.ts` 不 import 任何东西，`highlightBody` 等导出可直接在 node 里调（已实测通过）。

---

## 文件结构

**新增：**
- `frontend/src/components/common/BodyPreviewBox.vue` —— 预览正文的统一深底盒子。零逻辑：渲染 `JsonTreeView` + 空值占位 + `head` 插槽。盒子样式唯一真源。
- `frontend/src/utils/highlight.ts` 内新增两个导出（见任务 1）—— 纯函数，脱离 Vue 可测。

**修改：**
| 文件 | 职责与本次改动 |
|---|---|
| `components/common/JsonTreeView.vue` | 唯一渲染内核。树逻辑一行不动；**只**给 text 分支加行号 |
| `components/workbench/ExampleEditor.vue` | A1 响应预览三分支换盒子 + B6 text 分支 + B7 历史版本 + B8 覆盖确认改 `el-dialog` |
| `components/workbench/TryRunner.vue` | A2 试一试响应体换盒子 |
| `components/workbench/LogDetailDrawer.vue` | A3 `BodyView` 换盒子 + B11 原始 JSON 换盒子 |
| `components/workbench/ApiStepsPane.vue` | B1 步骤预览换盒子（删 9 条重复配色） |
| `components/workbench/DataBankDrawer.vue` | B2 试运行弹窗接 `stepTestFormat` + B3 样例数据 + B5 生成的 SQL |
| `components/workbench/FunctionLibrary.vue` | B4 运行返回值换盒子 |
| `components/workbench/AiAssistDrawer.vue` | B10 五处草稿预览换盒子（删重复 CSS） |
| `components/AuditDiff.vue` | B9 字段级前后块 + 完整 JSON 换盒子 |
| `docs/user-manual.md` | 新增「预览区统一形态」一节 + 5 处指向 |
| `docs/superpowers/reports/2026-09-27-preview-unify-test-report.md` | 任务 9 的测试报告（命令 / 退出码 / PASS-FAIL / 缺陷分级） |

**14 处落点速查：** A1 响应预览（json/xml/html/text）· A2 试一试 · A3 日志 Body · B1 步骤预览 · B2 数据银行试运行弹窗 · B3 样例数据 · B4 函数库运行结果 · B5 生成的 SQL · B6 响应预览 text 分支 · B7 历史版本正文 · B8 AI 覆盖并排对比 · B9 审计差异 · B10 AI 草稿（5 处）· B11 日志原始 JSON

---

### 任务 1：`splitHighlightedLines` + `textLinesForPreview`（纯函数 + 边界测试）

**文件：**
- 修改：`frontend/src/utils/highlight.ts`（文件末尾追加）
- 测试：`/tmp/preview_split_test.mts`（临时脚本，不进工作区）

背景（已实测）：`highlightBody('<!-- a\nb -->')` 产出 `<span class="xk-cmt">&lt;!-- a\nb --&gt;</span>` —— 多行 XML 注释会产出**跨行**的 `<span>`。直接按 `\n` 切 HTML 会切出未闭合标签，所以需要「行首重开 + 行尾补闭」的续接算法。

- [ ] **步骤 1：写失败的测试脚本**

创建 `/tmp/preview_split_test.mts`：

```ts
// 预览切行算法边界测试。跑法：
//   cd <worktree>/frontend
//   HL_SRC="$PWD/src/utils/highlight.ts" node --experimental-strip-types /tmp/preview_split_test.mts
const m: any = await import(process.env.HL_SRC!)

let pass = 0
let fail = 0
function ok(name: string, cond: boolean, extra = '') {
  if (cond) { pass++; console.log(`PASS ${name}`) }
  else { fail++; console.log(`FAIL ${name} ${extra}`) }
}
/** 每行 span 开闭必须配平（这是整个算法存在的理由） */
function balanced(lines: string[]): boolean {
  return lines.every((l) => (l.match(/<span /g) || []).length === (l.match(/<\/span>/g) || []).length)
}
function unescape(s: string): string {
  return s.replace(/<\/?span[^>]*>/g, '')
}

const { splitHighlightedLines, textLinesForPreview } = m

// 1 空串
ok('空串 → empty', textLinesForPreview('')?.kind === 'empty')
// 2 全空白
ok('全空白 → empty', textLinesForPreview('  \n \n ')?.kind === 'empty')
// 3 单行无 span
{
  const r = textLinesForPreview('hello')
  ok('单行无 span', r.kind === 'lines' && r.lines.length === 1 && r.lines[0] === 'hello', JSON.stringify(r))
}
// 4 多行 XML 注释（核心用例：跨行 span）
{
  const html = m.highlightBody('<!-- a\nb -->\n<p>x</p>')
  const lines = splitHighlightedLines(html)
  ok('多行注释：每行配平', balanced(lines), JSON.stringify(lines))
  // 行数对齐「着色后」的 HTML 行数（不是原文行数：formatXml 会重排标签树）
  ok('多行注释：行数 = 着色后 HTML 行数', lines.length === html.split('\n').length, `got ${lines.length}`)
  ok('多行注释：文本内容不丢', unescape(lines.join('\n')) === unescape(html), JSON.stringify(lines))
}
// 5 脏 HTML：span 未闭合（不该抛，且补平）
{
  const lines = splitHighlightedLines('<span class="jk-key">a\nb')
  ok('未闭合 span 不抛且配平', balanced(lines), JSON.stringify(lines))
}
// 6 正文含字面 </span>（escapeHtml 后是 &lt;/span&gt;，不得被当成闭合标签）
{
  const html = m.highlightBody('{"a":"</span>"}')
  const lines = splitHighlightedLines(html)
  ok('字面 </span> 不误判', balanced(lines), JSON.stringify(lines))
}
// 7 超过 5000 行 → too-many
{
  const r = textLinesForPreview(Array.from({ length: 5001 }, (_, i) => `l${i}`).join('\n'))
  ok('5001 行 → too-many', r.kind === 'too-many' && r.count === 5001, JSON.stringify(r).slice(0, 80))
}
// 8 正好 5000 行 → 仍切行
{
  const r = textLinesForPreview(Array.from({ length: 5000 }, (_, i) => `l${i}`).join('\n'))
  ok('5000 行 → lines', r.kind === 'lines' && r.lines.length === 5000, JSON.stringify(r).slice(0, 80))
}
// 9 CRLF：行尾不留 \r
{
  const lines = splitHighlightedLines('a\r\nb')
  ok('CRLF 不留 \\r', !lines.some((l: string) => l.includes('\r')), JSON.stringify(lines))
}
// 10 JSON 文本着色不被破坏（key 仍染色）
{
  const html = m.highlightBody('{\n  "a": 1\n}')
  const lines = splitHighlightedLines(html)
  ok('JSON 文本保留 key 着色', lines.some((l: string) => l.includes('jk-key')), JSON.stringify(lines))
}

console.log(`\n${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
```

- [ ] **步骤 2：跑测试确认失败**

```bash
cd frontend && HL_SRC="$PWD/src/utils/highlight.ts" node --experimental-strip-types /tmp/preview_split_test.mts; echo "exit=$?"
```

预期：退出码非 0，输出 `TypeError: splitHighlightedLines is not a function` 之类（函数还不存在）。

- [ ] **步骤 3：实现最少代码**

在 `frontend/src/utils/highlight.ts` 末尾追加：

```ts
/** text 分支切行的行数上限：200KB 预览上限下，「每行 1 字符」能有 20 万行，
 *  每行 3 个元素就是 60 万节点，主线程会冻结。5000 与既有节点上限同量级。 */
export const PREVIEW_TEXT_LINES_MAX = 5_000

export type TextLinesResult =
  | { kind: 'lines'; lines: string[] }
  | { kind: 'empty' }
  | { kind: 'too-many'; count: number }

/**
 * 把整块着色 HTML 切成「每行自闭合」的行数组。
 *
 * 为什么需要：highlightXml 的注释正则是 (<!--[\s\S]*?-->)，多行 XML 注释会产出
 * 一个**跨行**的 <span>；直接按 \n 切会切出未闭合标签，浏览器吞掉后面的内容。
 * 做法：跨行未闭合的 span 在行尾补闭合、下一行行首重开，每行独立渲染都合法。
 */
export function splitHighlightedLines(html: string): string[] {
  const out: string[] = []
  /** 上一行结束时仍打开的 span class 栈（栈序 = 嵌套序） */
  let carry: string[] = []
  for (const raw of html.split('\n')) {
    // CRLF：\r 归上一行尾，行内不留（否则 pre-wrap 下会渲染出多余空白）
    const seg = raw.endsWith('\r') ? raw.slice(0, -1) : raw
    const stack = [...carry]
    for (const tok of seg.matchAll(/<span class="([^"]*)">|<\/span>/g)) {
      if (tok[1] !== undefined) stack.push(tok[1])
      else stack.pop() // 空栈也 pop：脏 HTML 不抛
    }
    const head = carry.map((c) => `<span class="${c}">`).join('')
    out.push(head + seg + '</span>'.repeat(stack.length))
    carry = stack
  }
  return out
}

/** 行数判据取「着色后」的行数：formatXml 会把标签树重排成多行，
 *  按原文判上限会漏（单行 <a><b>x</b></a> 能变 3 行）。 */
export function textLinesForPreview(html: string): TextLinesResult {
  if (!html.trim()) return { kind: 'empty' }
  const count = html.split('\n').length
  if (count > PREVIEW_TEXT_LINES_MAX) return { kind: 'too-many', count }
  return { kind: 'lines', lines: splitHighlightedLines(html) }
}
```

- [ ] **步骤 4：跑测试确认通过**

```bash
cd frontend && HL_SRC="$PWD/src/utils/highlight.ts" node --experimental-strip-types /tmp/preview_split_test.mts; echo "exit=$?"
```

预期：`10 passed, 0 failed`，`exit=0`。**特别看用例 4/6**（跨行 span 配平、字面 `</span>` 不误判）。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/utils/highlight.ts
git commit -m "feat(preview): 切行算法 splitHighlightedLines + 行数上限判据"
```

---

### 任务 2：`JsonTreeView` 的 text 分支加行号

**文件：**
- 修改：`frontend/src/components/common/JsonTreeView.vue`（模板 19-44 行、import 51 行、note 505-515 行、样式末尾）

- [ ] **步骤 1：模板插入 text 行分支**

现有结构是 `<div v-if="treeKind !== 'text' && lines" class="jtree-body">…</div>` 紧跟 `<pre v-else class="jtree-fallback" v-html="fallbackHtml">`。在两者之间插入：

```vue
    <!-- 纯文本也走行号版式：行号列与树同宽对齐，着色沿用整块 highlightBody 的结果。
         行内不用 .jt-code（它是 display:flex，v-html 里的文本节点会变成 flex item
         而不按行内流排）；单独一个块级 span 承接，行内换行行为不变。 -->
    <div v-else-if="textLines.kind === 'lines'" class="jtree-body">
      <div v-for="(line, i) in textLines.lines" :key="i" class="jt-line">
        <span class="jt-gutter"><span class="jt-no" /></span>
        <span class="jt-fold" />
        <span class="jt-text-line" v-html="line" />
      </div>
    </div>
```

- [ ] **步骤 2：接数据源与提示**

把 import 改成：

```ts
import { highlightBody, sliceForPreview, textLinesForPreview } from '@/utils/highlight'
```

在 `const fallbackHtml = computed(() => highlightBody(fallbackSlice.value.text))` 下面加：

```ts
/** 纯文本分支的切行结果：lines 走行号版式，empty/too-many 退回单块 <pre> */
const textLines = computed(() => textLinesForPreview(fallbackHtml.value))
```

在 `note` computed 里，`if (treeKind.value !== 'text' && lines.value === null) return '结构过深或解析异常，仅原文展示'` 这一行**之后**插入：

```ts
  if (textLines.value.kind === 'too-many') {
    return `行数过多（${textLines.value.count} 行），仅原文展示`
  }
```

- [ ] **步骤 3：补样式**

`<style scoped>` 末尾追加：

```css
/* 纯文本行：占满剩余宽度，行内流由 .jtree-body 的 pre-wrap + break-all 决定 */
.jt-text-line { flex: 1; min-width: 0; }
```

- [ ] **步骤 4：类型与构建校验**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

预期：`exit=0`，无输出。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/common/JsonTreeView.vue
git commit -m "feat(preview): 纯文本分支加行号，超 5000 行退回原文"
```

---

### 任务 3：新增 `BodyPreviewBox` + 接到 A1/A2/A3

**文件：**
- 创建：`frontend/src/components/common/BodyPreviewBox.vue`
- 修改：`frontend/src/components/workbench/ExampleEditor.vue`（A1 三分支 371-385）
- 修改：`frontend/src/components/workbench/TryRunner.vue`（A2 154-157、样式 927-934）
- 修改：`frontend/src/components/workbench/LogDetailDrawer.vue`（A3 `BodyView` 395-416、样式 507-522）

- [ ] **步骤 1：创建盒子组件**

`frontend/src/components/common/BodyPreviewBox.vue` 全文：

```vue
<!--
  BodyPreviewBox：预览正文的统一深底盒子（响应模板响应预览那一套）。
  - 盒子样式逐条照抄响应模板原 .preview-box 声明，不新造配色、不做微调
  - 盒子不做截断 / 不做格式嗅探 / 不定义任何颜色：全交 JsonTreeView（单源）
  - 根类名固定 .mp-body-box：宿主要并排布局时写 .mp-body-box { flex: 1; min-width: 0 }
    即可命中（Vue 会把父 scope id 打到子组件根元素上，不需要 :deep）
-->
<template>
  <div class="mp-body-box" :style="{ maxHeight }">
    <div v-if="$slots.head" class="mp-body-box-head"><slot name="head" /></div>
    <json-tree-view v-if="text.trim()" :text="text" :format="format" />
    <p v-else class="mp-body-box-empty">{{ emptyText }}</p>
  </div>
</template>

<script setup lang="ts">
import JsonTreeView from './JsonTreeView.vue'

withDefaults(defineProps<{
  /** 原始文本 */
  text: string
  /** 强制格式；默认 auto 按内容嗅探 */
  format?: 'auto' | 'json' | 'xml' | 'html' | 'text'
  /** 盒子最大高度（超出内部滚动）。各处沿用自己原有高度，不传则 320px */
  maxHeight?: string
  /** 空文本占位 */
  emptyText?: string
}>(), { format: 'auto', maxHeight: '320px', emptyText: '（空）' })
</script>

<style scoped>
.mp-body-box {
  background: #262626;
  border: 1px solid #3e3e3e;
  border-radius: 8px;
  padding: 10px 12px;
  color: #d4d4d4;
  font-size: 12.5px;
  overflow: auto;
}
/* 头部：左标题右动作（照抄响应预览 .preview-html-src-head 的排布） */
.mp-body-box-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.mp-body-box-empty {
  margin: 0;
  font-size: 12px;
  color: #9ca3af;
}
</style>
```

- [ ] **步骤 2：A1 响应预览三个分支换盒子**

`ExampleEditor.vue` 把 371-385 的三个分支改成（**text 分支留到任务 6**，因为它依赖任务 2 的行号；此处 `.preview-box` 样式也暂留）：

```vue
              <div v-if="preview?.ok && responseFormat === 'json'">
                <body-preview-box :text="preview.output || ''" format="json" />
              </div>
              <div v-else-if="preview?.ok && responseFormat === 'xml'">
                <body-preview-box :text="preview.output || ''" format="xml" />
              </div>
              <div v-else-if="preview?.ok && responseFormat === 'html'" class="preview-html-wrap">
                <body-preview-box :text="preview.output || ''" format="xml">
                  <template #head>
                    <span class="preview-html-label">源码</span>
                    <button type="button" class="preview-html-open" @click="openPreviewNewWindow">预览</button>
                  </template>
                </body-preview-box>
              </div>
```

（原 `.preview-html-src-head` 那个 div 被 `head` 插槽取代，`.mp-body-box-head` 复制了它的 `display:flex; justify-content:space-between; align-items:center`。）

补 import：找到 `import KvEditor from './KvEditor.vue'` 一带，加
`import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'`。

- [ ] **步骤 3：A2 试一试换盒子**

`TryRunner.vue` 154-157 改成：

```vue
          <div v-if="sendResult.body" class="sr-body-wrap">
            <body-preview-box :text="sendResult.body" :format="sendResult.format" />
          </div>
          <pre v-else class="sr-body">(空)</pre>
```

`.sr-body-wrap` 只留间距（盒子自带底色/边框/圆角/内距/滚动）：

```css
.sr-body-wrap { margin: 4px 0 0; }
```

补 import `BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'`。

- [ ] **步骤 4：A3 日志 Body 换盒子**

`LogDetailDrawer.vue` 的 `BodyView` 里，把

```ts
        h('div', { class: 'body-wrap' }, [
          h(JsonTreeView, { text: body }),
        ]),
```

换成

```ts
        h(BodyPreviewBox, { text: body, format: 'auto' }),
```

并把 `BodyView` 的文档注释第二行「纯文本退化为高亮 `<pre>`（JsonTreeView 内部兜底）」改为「纯文本走行号版式（内核 text 分支）」。

样式：删 `:deep(.body-wrap)` 整块；`:deep(.body-box)` 先 `grep -n "body-box" frontend/src/components/workbench/LogDetailDrawer.vue` 确认无渲染点，是死规则则删（若无渲染点却保留，浅色字落深底的老 bug 会在别处复发）。

import：把 `import JsonTreeView from '@/components/common/JsonTreeView.vue'` 换成 `import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'`（先 grep 确认 `JsonTreeView` 在本文件再无第二处引用）。

- [ ] **步骤 5：类型校验 + 手工巡检这三处**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

预期 `exit=0`。浏览器（worktree 前端在 `http://localhost:5174`）看三处：接口详情响应预览（JSON/XML/HTML 三态）、试一试抽屉的响应体、调用日志详情的请求/响应 Body。HTML 分支的「源码 / 预览」按钮位置与换盒前一致。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/components/common/BodyPreviewBox.vue frontend/src/components/workbench/ExampleEditor.vue frontend/src/components/workbench/TryRunner.vue frontend/src/components/workbench/LogDetailDrawer.vue
git commit -m "feat(preview): 新增 BodyPreviewBox，响应预览/试一试/日志 Body 统一盒子"
```

---

### 任务 4：B1 步骤预览 + B2 数据银行试运行弹窗

**文件：**
- 修改：`frontend/src/components/workbench/ApiStepsPane.vue`（模板 183-188、import 211、样式 574-599）
- 修改：`frontend/src/components/workbench/DataBankDrawer.vue`（模板 71-84、样式、`onRunOp` 559-571）

- [ ] **步骤 1：B1 换盒子并删重复配色**

模板 183-188 改成：

```vue
        <div v-show="!isFolded(r.stepIdx)" class="ad-steps-preview-itembody">
          <!-- format 直接用 r.kind：stepTestFormat.detectBodyKind 已按内容嗅探 +
               Content-Type 兜底分出 json/xml/html/text -->
          <body-preview-box :text="r.body" :format="r.kind" />
          <p v-if="r.truncated" class="ad-steps-preview-truncated">响应体过长，预览只显示前 200KB</p>
        </div>
```

script：删 `import { highlightBody } from '@/utils/highlight'`，加
`import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'`。

样式：删掉 `.ad-steps-preview-json` 整块（含 `max-height: 320px`）与紧随其后的 9 条 `:deep` 配色规则（`.jk-key` / `.jk-str` / `.jk-num` / `.jk-bool` / `.xk-tag` / `.xk-attr` / `.xk-val` / `.xk-cmt` / `.xk-punc`）—— 配色已归内核，调用方那份副本是重复维护。**`.ad-steps-preview-truncated` 保留**。

- [ ] **步骤 2：B2 试运行弹窗接 `stepTestFormat`**

`DataBankDrawer.vue` 模板 71-84 改成：

```vue
        <!-- 试运行结果 -->
        <el-dialog v-model="runResultVisible" title="试运行结果" width="640px" append-to-body :close-on-click-modal="false">
          <template v-if="runResult && runResultView">
            <div class="db-run-capture">
              <strong>捕获的银行变量：</strong>
              <el-tag v-for="(v, k) in runResult.capture" :key="k" size="small" class="db-cap-tag">
                {{ k }} = {{ JSON.stringify(v) }}
              </el-tag>
              <span v-if="!Object.keys(runResult.capture || {}).length" class="db-hint">（无捕获规则或全部未命中）</span>
            </div>
            <!-- 状态摘要：措辞与前后置步骤的步骤预览头一致（成功/失败 + 状态 + 耗时） -->
            <div class="db-run-head">
              <span class="db-run-op">{{ runResultView.opName }}</span>
              <span class="db-run-status is-ok">成功</span>
              <span class="db-run-detail">{{ runResultView.status }}</span>
              <span class="db-run-ms">{{ runResultView.ms }}ms</span>
            </div>
            <body-preview-box :text="runResultView.body" :format="runResultView.kind" />
            <p v-if="runResultView.truncated" class="db-run-truncated">响应体过长，预览只显示前 200KB</p>
          </template>
        </el-dialog>
```

script 改动：

```ts
import { buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
```

```ts
const runResult = ref<{ result: unknown; capture: Record<string, unknown> } | null>(null)
/** 展示用视图模型：kind/status/body/truncated 由 stepTestFormat 统一判定
 *  （与前后置步骤的步骤预览同一条代码路径，不各写一遍分形逻辑） */
const runResultView = ref<StepTestResult | null>(null)
```

```ts
async function onRunOp(row: BankOperation) {
  if (row.op_type === 'db_query' && row.is_write) {
    if (!(await confirmWriteRun(props.projectId, row))) return
  }
  runningId.value = row.id
  const t0 = performance.now()
  try {
    const { data } = await runOperation(props.projectId, row.id)
    const ms = Math.round(performance.now() - t0)
    runResult.value = data
    runResultView.value = buildStepTestResult(row, -1, ms, data)
    runResultVisible.value = true
  } finally {
    runningId.value = null
  }
}
```

样式（在 `.db-run-capture` 附近追加）：

```css
/* 状态摘要行：与步骤预览头同款措辞与配色 */
.db-run-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0 6px;
  font-size: 12px;
}
.db-run-op { color: #303133; font-weight: 600; }
.db-run-status.is-ok { color: #67c23a; }
.db-run-detail, .db-run-ms { color: #909399; }
.db-run-ms { margin-left: auto; }
.db-run-truncated { margin: 4px 0 0; font-size: 11px; color: #e6a23c; }
```

`.db-pre` 样式**本任务先不删**（B3/B5 还在用，任务 5 删）。

- [ ] **步骤 3：类型校验 + 巡检**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

浏览器验四点：① 步骤预览 JSON 结果有行号 + 三角折叠；② 拿一个 `接口请求` 类型操作试运行，正文是 HTML 时按标签树出行号；③ 数据银行抽屉里对同一个操作点「试运行」，弹窗出现状态摘要行 + 同样形态的树；④ 捕获变量 tags 仍在。

- [ ] **步骤 4：Commit**

```bash
git add frontend/src/components/workbench/ApiStepsPane.vue frontend/src/components/workbench/DataBankDrawer.vue
git commit -m "feat(preview): 步骤预览与数据银行试运行统一到行号树"
```

---

### 任务 5：B3 样例数据 + B4 函数库运行结果 + B5 生成的 SQL

**文件：**
- 修改：`frontend/src/components/workbench/DataBankDrawer.vue`（277、279；样式删 `.db-pre`）
- 修改：`frontend/src/components/workbench/FunctionLibrary.vue`（72、样式删 `.expr-out`）

- [ ] **步骤 1：B5 / B3 换盒子**

```vue
          <div class="db-section-title">生成的 SQL</div>
          <body-preview-box :text="aiSqlResult.sql" format="text" max-height="180px" />
          <div v-if="aiSqlResult.sample_rows.length" class="db-section-title">样例数据</div>
          <body-preview-box v-if="aiSqlResult.sample_rows.length"
            :text="formatJson(aiSqlResult.sample_rows)" format="json" max-height="260px" />
```

（SQL 原文用 180px、样例数据 260px，是照搬同区域旧 `.db-pre` 的观感；实现者可按观感微调，但必须显式传值、不吃 320 默认。）

- [ ] **步骤 2：删死 CSS 并确认 `formatJson` 仍在用**

```bash
cd frontend && grep -n "db-pre" src/components/workbench/DataBankDrawer.vue
```

预期：只剩样式定义那一处（三个使用点已换掉）→ 删 `.db-pre` 整块。`formatJson` 仍被 279 与 538 行使用，**不要删**。

- [ ] **步骤 3：B4 函数库换盒子**

```vue
            <body-preview-box :text="formatResult(result.value)" format="auto" max-height="180px" />
```

删 `.expr-out` 整块（`grep -n "expr-out" src/components/workbench/FunctionLibrary.vue` 确认只有这一处使用），补 `import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'`。

- [ ] **步骤 4：类型校验 + 巡检**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

浏览器：数据银行抽屉 → AI 生成 SQL 的结果区（SQL 有行号无着色、样例数据成树带三角）；工作台函数库抽屉 → 跑一个返回对象的函数和一个返回字符串的函数，前者成树、后者有行号。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/workbench/DataBankDrawer.vue frontend/src/components/workbench/FunctionLibrary.vue
git commit -m "feat(preview): 样例数据/函数库结果/生成 SQL 统一到行号树"
```

---

### 任务 6：B6 响应预览 text 分支 + B7 历史版本正文

**文件：**
- 修改：`frontend/src/components/workbench/ExampleEditor.vue`（386 行 text 分支、493 行历史版本、样式删 `.preview-box` 与 `.ver-body`）

- [ ] **步骤 1：B6 text 分支换盒子**

```vue
              <body-preview-box v-else-if="preview?.ok" :text="preview.output || ''" format="text" />
```

- [ ] **步骤 2：删 `.preview-box` 样式并清理 import**

```bash
cd frontend && grep -n "preview-box" src/components/workbench/ExampleEditor.vue
```

预期：只剩样式定义（4 个使用点在任务 3 与本步骤已全换掉）→ 删 `.preview-box` 整块。随后逐个确认 import 是否还有人用：

```bash
cd frontend && grep -n "formatPreview(\|formatXml(\|escapeHtml(" src/components/workbench/ExampleEditor.vue
```

- `formatXml`：`onFormatBody` 在用 → 保留。
- `formatPreview`：若只剩 import 那一行 → 从 import 里删掉。
- `escapeHtml`：本任务不动（任务 7 才会不再需要它）。

- [ ] **步骤 3：B7 历史版本正文换盒子**

```vue
        <body-preview-box :text="prettyBody(versionDetail.snapshot.response_body)"
          format="auto" max-height="360px" />
```

删 `.ver-body` 整块（`grep -n "ver-body"` 确认无第二处）。

- [ ] **步骤 4：类型校验 + 巡检**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

浏览器：响应模板切到 **Text** 格式 → 预览有行号；打开历史版本任一版 → 正文成树（JSON 模板）或带行号（纯文本模板）。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/workbench/ExampleEditor.vue
git commit -m "feat(preview): 响应预览 Text 分支与历史版本正文统一到行号树"
```

---

### 任务 7：B8 AI 覆盖前并排对比改 `el-dialog`

**文件：**
- 修改：`frontend/src/components/workbench/ExampleEditor.vue`（模板加 dialog、`confirmAiApply` 897-921 重写、样式）

- [ ] **步骤 1：加 dialog 模板**

放在 `ai-assist-drawer` 之前：

```vue
    <!-- AI 覆盖落库前的并排预览：原用 ElMessageBox 拼 HTML 字符串，里面没有 Vue
         宿主，三角折叠做不到；改 el-dialog 后与响应预览同一套行号树。 -->
    <el-dialog
      v-model="aiCompareVisible"
      title="应用前确认"
      width="720px"
      append-to-body
      @close="resolveAiCompare(false)"
    >
      <template v-if="aiCompare">
        <p class="ai-compare-hint">
          当前模板 {{ countLines(aiCompare.old) }} 行 → AI 生成 {{ countLines(aiCompare.gen) }} 行，确认覆盖？
        </p>
        <div class="ai-compare-pair">
          <div class="ai-compare-col">
            <div class="ai-compare-label">当前模板</div>
            <body-preview-box :text="cutForCompare(aiCompare.old)" format="auto" max-height="320px" />
          </div>
          <div class="ai-compare-col">
            <div class="ai-compare-label">AI 生成</div>
            <body-preview-box :text="cutForCompare(aiCompare.gen)" format="auto" max-height="320px" />
          </div>
        </div>
      </template>
      <template #footer>
        <el-button @click="resolveAiCompare(false)">取消</el-button>
        <el-button type="primary" @click="resolveAiCompare(true)">确认覆盖</el-button>
      </template>
    </el-dialog>
```

- [ ] **步骤 2：重写 `confirmAiApply`**

替换 897-921 整个函数，并新增状态与两个小工具：

```ts
/** AI 覆盖前并排预览：状态 + 单一收口的 Promise 化确认 */
const aiCompareVisible = ref(false)
const aiCompare = ref<{ old: string; gen: string } | null>(null)
let aiCompareResolve: ((v: boolean) => void) | null = null

/** 只 resolve 一次：确认 / 取消 / 右上 ✕ / ESC / 点遮罩（@close）全走这里。
 *  确认时先置 null 再关弹窗，@close 二次触发是空操作。 */
function resolveAiCompare(v: boolean) {
  aiCompareVisible.value = false
  const r = aiCompareResolve
  aiCompareResolve = null
  aiCompare.value = null
  r?.(v)
}

/** 沿用原口径：单侧超 1500 字截断，避免超长模板把弹窗撑爆 */
const COMPARE_LIMIT = 1500
function cutForCompare(t: string): string {
  return t.length > COMPARE_LIMIT ? t.slice(0, COMPARE_LIMIT) + '\n……（已截断）' : t
}
function countLines(t: string): number {
  return t.split('\n').length
}

/** REQ-052：AI 覆盖落库前并排预览（当前 vs AI 生成），空模板直接过 */
async function confirmAiApply(template: string): Promise<boolean> {
  const old = (editorRef.value?.getValue?.() ?? form.response_body ?? '') as string
  if (!old.trim()) return true
  aiCompare.value = { old, gen: template }
  aiCompareVisible.value = true
  return new Promise<boolean>((resolve) => { aiCompareResolve = resolve })
}
```

- [ ] **步骤 3：样式 + 清理 `escapeHtml`**

```css
.ai-compare-hint { margin: 0 0 8px; font-size: 13px; color: #303133; }
.ai-compare-pair { display: flex; gap: 8px; }
.ai-compare-col { flex: 1; min-width: 0; }
.ai-compare-label { margin-bottom: 4px; font-size: 12px; font-weight: 600; color: #606266; }
```

```bash
cd frontend && grep -n "escapeHtml" src/components/workbench/ExampleEditor.vue
```

若只剩 import 那一行 → 从 `import { escapeHtml, formatPreview, formatXml } from '@/utils/highlight'`（形态以实际文件为准）里删掉 `escapeHtml`。

- [ ] **步骤 4：类型校验 + 巡检四种关闭路径**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

浏览器（AI 助手 → 生成 → 应用，选一个非空模板触发覆盖确认）分别验：① 确认覆盖 → 模板被替换；② 取消 → 模板不变；③ 右上 ✕ → 模板不变（**这是新路径，旧 ElMessageBox 也有，重点看 Promise 有没有卡住**）；④ ESC → 模板不变。四种都要观察后续流程（是否继续应用）都正常，不出现「点了没反应」。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/workbench/ExampleEditor.vue
git commit -m "feat(preview): AI 覆盖并排对比改 el-dialog，去掉 dangerouslyUseHTMLString"
```

---

### 任务 8：B9 审计差异 + B10 AI 草稿 + B11 日志原始 JSON

**文件：**
- 修改：`frontend/src/components/AuditDiff.vue`（53、57、74、76；样式删 `.ad-pre`、`.ad-raw-col .ad-pre`）
- 修改：`frontend/src/components/workbench/AiAssistDrawer.vue`（112、116、122、124、193；样式删 `.aa-pre`/`.aa-out` 与**两条** `.aa-gen-node-preview`）
- 修改：`frontend/src/components/workbench/LogDetailDrawer.vue`（85；样式删 `.raw-box`）

- [ ] **步骤 1：B9 四处换盒子**

```vue
            <div v-if="d.kind !== 'added'" class="ad-block-row ad-block-before">
              <span class="ad-block-sign">-</span>
              <body-preview-box :text="prettyValue(d.before)" format="auto" max-height="360px" />
            </div>
            <div v-if="d.kind !== 'removed'" class="ad-block-row ad-block-after">
              <span class="ad-block-sign">+</span>
              <body-preview-box :text="prettyValue(d.after)" format="auto" max-height="360px" />
            </div>
```

「完整 JSON」兜底两处：

```vue
          <div v-if="before" class="ad-raw-col">
            <div class="ad-raw-label">变更前</div>
            <body-preview-box :text="prettyValue(before)" format="auto" max-height="360px" />
          </div>
          <div v-if="after" class="ad-raw-col">
            <div class="ad-raw-label">变更后</div>
            <body-preview-box :text="prettyValue(after)" format="auto" max-height="360px" />
          </div>
```

样式：删 `.ad-pre` 整块与 `.ad-raw-col .ad-pre` 整块；`.ad-block-row` 是 `display:flex`，补一条让盒子吃满剩余宽度：

```css
/* 盒子要与 -/+ 符号并排，需自己吃满剩余宽度（Vue 会把父 scope id 打到子组件根元素） */
.ad-block-row .mp-body-box { flex: 1; min-width: 0; }
```

- [ ] **步骤 2：B10 五处换盒子**

```vue
                        <body-preview-box :text="n.reasoning" format="text" max-height="200px" />
                        <body-preview-box :text="n.output" format="text" max-height="200px" />
                <body-preview-box v-if="m.parsed?.template" :text="m.parsed.template" format="auto" max-height="260px" />
                <body-preview-box v-if="m.meta?.sample_output" :text="formatOutput(m.meta.sample_output)" format="text" max-height="260px" />
              <body-preview-box v-if="n.preview" :text="n.preview" format="text" max-height="200px" />
```

（前三处标签「思考」「输出」「模板」「本地试运行输出」由既有 `.aa-think-label` / `.aa-section-title` 提供，去掉 `.aa-out` 的虚线边不丢信息。）

样式：

```bash
cd frontend && grep -n "aa-pre\|aa-out\|aa-gen-node-preview" src/components/workbench/AiAssistDrawer.vue
```

预期：使用点已全换掉，剩 4 条 CSS（`.aa-pre`、`.aa-out`、`.aa-gen-node-preview` × **两条重复**）→ 全部删除。

- [ ] **步骤 3：B11 日志原始 JSON 换盒子**

```vue
          <body-preview-box :text="JSON.stringify(detail, null, 2)" format="auto" max-height="480px" />
```

删 `.raw-box` 整块。

- [ ] **步骤 4：类型校验 + 巡检**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

浏览器：审计日志里挑一条 JSON 字段变更的记录（看前后块的三角与行号，以及「查看完整 JSON」）；AI 助手看思考过程与模板草稿（流式生成时面板高度不一路长高）；调用日志详情展开「原始 JSON」。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/AuditDiff.vue frontend/src/components/workbench/AiAssistDrawer.vue frontend/src/components/workbench/LogDetailDrawer.vue
git commit -m "feat(preview): 审计差异/AI 草稿/日志原始 JSON 统一到行号树"
```

---

### 任务 9：手册同步 + 三关验收 + 测试报告

**文件：**
- 修改：`docs/user-manual.md`
- 创建：`docs/superpowers/reports/2026-09-27-preview-unify-test-report.md`

- [ ] **步骤 1：手册新增「预览区统一形态」一节**

放在「数据银行」章节之后、「前置步骤」之前（它是被后面多处引用的通用说明）。内容要点：

```markdown
**预览区（行号 + 折叠）**

平台里所有「看正文」的地方都是同一套形态：深底代码盒 + 左侧行号 + 折叠三角。

- 行号随折叠自动重排；点三角（或行内的 `{...}` / `[...]`）逐层收放
- 自动认格式：JSON、XML、HTML 折叠成标签树；其余按纯文本逐行显示（纯文本也有行号）
- 超过 1500 个节点默认只展开前两层；超过 5000 个节点全部收起，顶部提示可逐层展开
- 超过 1MB 或纯文本超过 5000 行时不建树，顶部提示「仅原文展示」
- 内容超过 200KB 只显示前 200KB，并在下方标出「响应体过长，预览只显示前 200KB」
```

并在这些章节各加一句指向（`>` 引用块）：数据银行（操作试运行）、前置步骤、后置步骤、调用日志详情、历史版本、审计日志、AI 助手。

- [ ] **步骤 2：跑纯函数边界测试（证据 1）**

```bash
cd frontend && HL_SRC="$PWD/src/utils/highlight.ts" node --experimental-strip-types /tmp/preview_split_test.mts; echo "exit=$?"
```

- [ ] **步骤 3：类型门槛（证据 2）**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
```

- [ ] **步骤 4：脏数据浏览器验收（证据 3）**

用一个返回「非 JSON 的纯文本」的操作试运行（`format="text"` 路径）、一个返回 HTML 的操作试运行、一个 `Content-Type: text/html` 但正文是 JSON 的接口试运行（**必须按内容嗅探出 JSON，不能按 Content-Type 判成 HTML** —— 这是 `detectBodyKind` 的核心不变量）。逐条记录结果。

- [ ] **步骤 5：14 处巡检清单（证据 4）**

按「14 处落点速查」逐处打开确认：行号连续、三角可点、JSON/XML/HTML/纯文本四形态正确、超长与空结果不炸。**特别看 A2/A3 的底色是否已与响应预览一致**（原为 `#1e1e1e`，现应为 `#262626`），以及步骤预览内框是否不再是 `#161616` 特例。

- [ ] **步骤 6：写测试报告**

`docs/superpowers/reports/2026-09-27-preview-unify-test-report.md` 必须含：命令原文、退出码、PASS/FAIL 结论、14 处巡检结果、缺陷按阻塞/严重/一般分级。`/tmp/preview_split_test.mts` 的 10 个用例逐条列 PASS。

- [ ] **步骤 7：Commit**

```bash
git add docs/user-manual.md docs/superpowers/reports/2026-09-27-preview-unify-test-report.md
git commit -m "docs: 手册补预览区统一形态 + 预览统一测试报告"
```

---

## 自检对照

**规格覆盖度：** §3.1 内核 text 行号 → 任务 1+2；§3.2 盒子 → 任务 3 步骤 1；§2.2 A1–A3 → 任务 3 步骤 2-4；§4 B1 → 任务 4；§4 B2 → 任务 4；B3/B4/B5 → 任务 5；B6/B7 → 任务 6；B8 → 任务 7；B9/B10/B11 → 任务 8；§5 安全与性能 → 任务 1 步骤 3 的上限 + 任务 9 步骤 4 的嗅探不变量；§6 四关验收 → 任务 9。**无遗漏。**

**类型一致性：** `splitHighlightedLines(html: string): string[]` 与 `textLinesForPreview(html: string): TextLinesResult` 在任务 1 定义，任务 2 与测试脚本使用一致；`TextLinesResult` 的三个 `kind` 分支在任务 2 模板与 note 里都被穷举；`BodyPreviewBox` 的 props 名（`text`/`format`/`maxHeight`/`emptyText`/slot `head`）在任务 3 定义，任务 3-8 共 14 处调用全部按此名书写；`StepTestResult` 的字段（`opName`/`status`/`ms`/`body`/`kind`/`truncated`）在任务 4 的模板与 `buildStepTestResult` 调用一致（沿用现有 `utils/stepTestFormat.ts` 的定义，未改动）。

**已知取舍（实现时不要自行"优化"）：**
- 响应预览不传 `maxHeight`（现状无上限，保持不变）。
- A2/A3 底色 `#1e1e1e → #262626`、圆角 `12px → 8px`、A3 新增 320px 内部滚动：都是为了统一，属于有意的视觉变更。
- B2 试运行弹窗从「全量 result JSON」变为「http 只显示 body + 状态摘要，db 显示整个 result」，并按 200KB 截断。
- B9 短值仍走内联 `<span class="ad-val">`，只有长文本/JSON 走盒子。
