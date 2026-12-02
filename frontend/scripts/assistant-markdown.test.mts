/**
 * 助手回答 markdown 渲染守卫（2026-11-04）。
 *
 * 钉三件事：
 *   1. 常见 markdown（标题/列表/粗体/代码块/表格）确实渲染成 HTML ——
 *      否则用户看到的是 `## 结论`、`**粗体**` 这种原文。
 *   2. 模型输出是**不可信**的：原始 HTML 必须转义成可见文本，链接协议
 *      只放行 http(s)/mailto，图片不自动加载（防 XSS / 远程请求追踪）。
 *   3. AssistantMessage 只对 assistant 角色启用 markdown；用户自己的消息
 *      保持纯文本。
 */
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { renderAssistantMarkdown, renderInlineMarkdown } from '../src/utils/markdown.ts'
import { auditAssistantVhtml } from './assistant-v-html-audit.mts'
import { stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

console.log('\n== 常规 markdown 排版 ==')
const basic = renderAssistantMarkdown('## 结论\n\n- **粗体** 与 `code`\n- 第二项')
yes(basic.includes('<h2>结论</h2>'), '标题渲染为 h2')
yes(basic.includes('<strong>粗体</strong>') && basic.includes('<code>code</code>'), '粗体/行内代码渲染')
yes(basic.includes('<ul>') && basic.includes('<li>'), '列表渲染')

const fenced = renderAssistantMarkdown('```html\n<b>hi</b>\n```')
yes(fenced.includes('<pre><code class="hljs language-html">'), '代码块渲染并带语言标记')
yes(fenced.includes('hljs-tag'), 'HTML 代码块带语法高亮')
yes(!fenced.includes('<b>'), '高亮的 HTML 代码内容不产生真实标签')

const jsonFence = renderAssistantMarkdown('```json\n{"name":"demo","count":1,"ok":true}\n```')
yes(jsonFence.includes('hljs-attr') && jsonFence.includes('hljs-string'), 'JSON 代码块高亮键/字符串')
yes(jsonFence.includes('hljs-number') && jsonFence.includes('hljs-literal'), 'JSON 代码块高亮数字/布尔')

const xmlFence = renderAssistantMarkdown('```xml\n<root id="1">text</root>\n```')
yes(xmlFence.includes('hljs-name') || xmlFence.includes('hljs-tag'), 'XML 代码块带语法高亮')

const unknownFence = renderAssistantMarkdown('```foobar\n<script>alert(1)</script>\n```')
yes(!unknownFence.includes('<script') && unknownFence.includes('&lt;script'), '未知语言代码块按纯文本转义')
yes(!unknownFence.includes('language-foobar'), '未知语言标签不写入 class')

const evilLangFence = renderAssistantMarkdown('```x"onmouseover="alert(1)\nhi\n```')
yes(!/onmouseover="/.test(evilLangFence), '语言标签不能注入 HTML 属性')

const plainFence = renderAssistantMarkdown('```\n<script>alert(1)</script>\n```')
yes(!plainFence.includes('<script') && plainFence.includes('&lt;script'), '无语言代码块仍转义')

const table = renderAssistantMarkdown('| a | b |\n| - | - |\n| 1 | 2 |')
yes(table.includes('<table>') && table.includes('<td>1</td>'), '表格渲染')

console.log('\n== Task 11 单换行与安全边界 ==')
const brHtml = renderAssistantMarkdown('第一行\n第二行\n<img src=x onerror=alert(1)>')
yes(/第一行<br>第二行/.test(brHtml), '助手 markdown 单换行渲染为 <br>')
yes(!brHtml.includes('<img') && brHtml.includes('&lt;img'), '单换行用例中的原始 <img> 仍被转义')
yes(!renderInlineMarkdown('a\nb').includes('<br>'), 'breaks 只作用于助手块级实例，renderInlineMarkdown 不受影响')

const taskCard = read('src/components/assistant/TaskStepCard.vue')
// Task 3 起 summary 只在当前任务卡渲染（折叠卡保持单行），v-if 多了一层
// `isCurrent !== false &&` 门；本断言只关心「div + 安全 v-html、不嵌套 <p>」，
// 故只允许该既有前缀，不让任意条件混进来。
const summaryDiv = /<div\s+v-if="(?:isCurrent !== false && )?task\?\.summary"\s+class="tsc-summary"\s+v-html="renderPlanSummaryDoc\(task\.summary, summaryLabels\)"><\/div>/.test(taskCard)
const previewDiv = /<div\s+class="tsc-step-preview"\s+v-html="renderAssistantMarkdown\(stepPreview\(step\)\)"><\/div>/.test(taskCard)
yes(summaryDiv && previewDiv, 'TaskStepCard summary/preview 用 <div> + 安全 v-html，不与外层 <p> 嵌套')
yes(/import \{ renderAssistantMarkdown \} from '@\/utils\/markdown'/.test(taskCard)
  && /import \{ renderPlanSummaryDoc \} from '@\/components\/assistant\/planSummary'/.test(taskCard),
  'TaskStepCard 从 @/utils/markdown 导入唯一安全渲染实例，摘要另走 planSummary 安全包装')
yes(/\.tsc-summary :deep\(p\), \.tsc-step-preview :deep\(p\) \{ margin:0; \}/.test(taskCard),
  'v-html 生成的 <p> 有 :deep(p) 等价排版')
yes(auditAssistantVhtml(taskCard).length === 0,
  'TaskStepCard 共享 v-html/innerHTML 总入口零问题（动态注入/重复/修饰符必红）')

// 2026-11-16 用户实拍：只读面板的多行描述也要按正文 markdown 展示。
const stepForm = read('src/components/assistant/StepInputForm.vue')
yes(/<div\s+v-if="viewText\(field\)"\s+class="sif-view-md"\s+v-html="renderAssistantMarkdown\(viewText\(field\)\)"\s*><\/div>/.test(stepForm),
  'StepInputForm 多行描述用 <div> + 安全 v-html（不把 markdown 当纯文本）')
yes(/import \{ renderAssistantMarkdown \} from '@\/utils\/markdown'/.test(stepForm),
  'StepInputForm 从 @/utils/markdown 导入唯一安全渲染实例')
yes(/\.sif-view-md :deep\(p \+ p\) \{ margin-top:6px; \}/.test(stepForm),
  '面板 markdown 段落间距与卡片正文同口径')
yes(auditAssistantVhtml(stepForm, 'StepInputForm.vue', { expectedHtmlSites: 1 }).length === 0,
  'StepInputForm 共享 v-html/innerHTML 总入口零问题（白名单外注入必红）')

// 二轮审计 P2：总入口只审模板 AST，新建组件/脚本侧 innerHTML 不会自动纳入。
// 枚举助手组件目录，任何新注入面都必须显式进入白名单，否则这组断言变红。
console.log('\n== 助手组件注入面枚举 ==')
const assistantDir = `${root}src/components/assistant`
const auditedHtmlOwners = new Set(['TaskStepCard.vue', 'StepInputForm.vue', 'AssistantMessage.vue'])
for (const name of readdirSync(assistantDir).filter((file) => file.endsWith('.vue'))) {
  const source = stripComments(readFileSync(`${assistantDir}/${name}`, 'utf8'))
  yes(!/\binnerHTML\b/.test(source), `${name} 的脚本/模板不直接写 innerHTML`)
  if (!auditedHtmlOwners.has(name)) {
    yes(!/\bv-html\b/.test(source), `${name} 无未审计的 v-html 站点`)
  }
}
// AssistantMessage 的已知注入面由下方「AssistantMessage 接线」三断言覆盖。

console.log('\n== 中文正文排版：单项有序列表 ==')
const singleOl = renderAssistantMarkdown('1. 新增全局变量 time，作用域为项目级。')
yes(singleOl === '<p>新增全局变量 time，作用域为项目级。</p>', '单项有序列表渲染为普通段落（序号 1. 不展示）')
yes(!singleOl.includes('<ol>'), '单项有序列表不残留 <ol>')

const multiOl = renderAssistantMarkdown('1. 甲\n2. 乙')
yes(/<ol>[\s\S]*<li>甲<\/li>[\s\S]*<li>乙<\/li>/.test(multiOl), '多项有序列表保留序号')

const startOl = renderAssistantMarkdown('5. 第五步')
yes(startOl.includes('<ol start="5">'), 'start≠1 的单项列表保留序号（序号有语义）')

const nestedSingle = renderAssistantMarkdown('- 父项\n  1. 子项\n- 另一项')
yes(/<ul>[\s\S]*<li>子项<\/li>/.test(nestedSingle) && !/<p>子项<\/p>/.test(nestedSingle),
  '嵌套的单条有序列表不被压平（不丢列表语义）')

const looseSingle = renderAssistantMarkdown('1. 第一段\n\n   第二段')
yes(/<p>第一段<\/p>[\s\S]*<p>第二段<\/p>/.test(looseSingle) && !looseSingle.includes('<ol>'),
  '单条多段列表按多个段落渲染，不显示序号')

const singleUnsafe = renderAssistantMarkdown('1. <img src=x onerror=alert(1)>')
yes(!singleUnsafe.includes('<img') && singleUnsafe.includes('&lt;img'),
  '单项列表转段落仍走安全转义')

yes(/<div v-if="task\.steps\.length > 1" class="tsc-plan-card-nav">/.test(taskCard),
  '单步任务隐藏翻页控件（含 1/1 计数与左右箭头）')
yes(/<span v-if="task\.steps\.length > 1" class="tsc-step-no">/.test(taskCard),
  '单步任务隐藏步骤序号徽标')

console.log('\n== 不可信内容收口 ==')
const rawHtml = renderAssistantMarkdown('<img src=x onerror=alert(1)>')
yes(!rawHtml.includes('<img'), '原始 <img> 不进入 DOM（不执行 onerror）')
yes(rawHtml.includes('&lt;img'), '原始 HTML 转义为可见文本')

// page-style 防护面的两类载体：<script> 与内联 style。模型输出的原文
// 只能作为可见文本，不能成为可执行/可改样式的节点。
const scriptBlock = renderAssistantMarkdown('<script>alert(1)</script>')
yes(!scriptBlock.includes('<script'), '原始 <script> 不进入 DOM')
yes(scriptBlock.includes('&lt;script'), '原始 <script> 转义为可见文本')

const styledHtml = renderAssistantMarkdown('<span style="position:fixed">x</span>')
yes(!styledHtml.includes('<span'), '原始内联 style 元素不进入 DOM')

const jsLink = renderAssistantMarkdown('[点我](javascript:alert)')
yes(!/javascript:/i.test(jsLink), 'javascript: 链接协议被丢弃')
yes(jsLink.includes('点我'), '不安全链接保留可见文本')

const dataLink = renderAssistantMarkdown('[x](data:text/html;base64,PHNjcmlwdD4=)')
yes(!/data:/i.test(dataLink), 'data: 链接协议被丢弃')

const okLink = renderAssistantMarkdown('[文档](https://example.test/a?x=1&y=2)')
yes(okLink.includes('<a href="https://example.test/a?x=1&amp;y=2"'), 'http(s) 链接保留并转义 &')
yes(okLink.includes('rel="noopener noreferrer"') && okLink.includes('target="_blank"'), '外链带 rel/target')

const img = renderAssistantMarkdown('![追踪图](https://example.test/pixel.png)')
yes(!img.includes('<img'), 'markdown 图片不自动加载（降级为外链文本）')
yes(img.includes('追踪图'), '图片 alt 文本保留')

yes(renderAssistantMarkdown(null) === '' && renderAssistantMarkdown(undefined) === '', 'null/undefined 容错为空串')

console.log('\n== AssistantMessage 接线 ==')
const message = read('src/components/assistant/AssistantMessage.vue')
yes(/message\.role !== 'assistant'/.test(message), '用户消息不进入 markdown 分支')
yes(/renderAssistantMarkdown\(props\.message\.content\)/.test(message), '助手消息调用安全渲染器')
yes(/class="ai-text markdown-body" v-html="renderedContent"/.test(message), '渲染结果进 markdown-body')
const stripCssComments = (src: string) => src.replace(/\/\*[\s\S]*?\*\//g, '')
yes(!/list-style-position:\s*inside/.test(stripCssComments(message)), 'AssistantMessage 有序列表不得用 inside（否则松散列表序号会与正文折成两行）')
yes(/list-style-position:\s*outside/.test(stripCssComments(message)), 'AssistantMessage 列表使用标准悬挂缩进（outside）')
yes(!/list-style-position:\s*inside/.test(stripCssComments(taskCard)), 'TaskStepCard 有序列表不得用 inside（避免序号单独换行）')
yes(/list-style-position:\s*outside/.test(stripCssComments(taskCard)), 'TaskStepCard 列表使用标准悬挂缩进（outside）')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
