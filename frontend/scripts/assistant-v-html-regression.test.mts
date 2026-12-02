#!/usr/bin/env node
import { readFileSync } from 'node:fs'
import { compileStyle } from '@vue/compiler-sfc'
import { chromium } from 'playwright'
import { renderAssistantMarkdown } from '../src/utils/markdown.ts'
import { auditAssistantVhtml } from './assistant-v-html-audit.mts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const base = read('src/components/assistant/TaskStepCard.vue')
let pass = 0
let fails = 0
function yes(cond: boolean, label: string, extra = '') {
  if (cond) { pass++; console.log(`✓ ${label}${extra ? ` — ${extra}` : ''}`) }
  else { fails++; console.error(`✗ ${label}${extra ? ` — ${extra}` : ''}`) }
}

const propsAnchor = 'const props = defineProps<{ taskId?: number | null; initialTask?: V2Task | null }>()'
const articleAnchor = '<article class="tsc">\n    <div class="tsc-head">'
// Task 3 起 summary 只在当前任务卡渲染（折叠卡保持单行），v-if 多了一层
// `isCurrent !== false &&` 门；变异锚点必须跟着真实模板走，否则 base.replace
// 静默不命中、变异没应用，helper 返回 [] 却被当成「漏报」（2026-11-14 Task 7）。
const summary = '<div v-if="isCurrent !== false && task?.summary" class="tsc-summary" v-html="renderPlanSummaryDoc(task.summary, summaryLabels)"></div>'
// replace 不命中时变异体等于 BASELINE，helper 返回 [] 会被读成「漏报」；
// 自证锚点仍在，锚点腐烂时必须先红在这里。
yes(base.includes(summary), '变异锚点仍在模板中')
function dynamic(html: string) {
  return base.replace(propsAnchor, `${propsAnchor}\nconst htmlKey = 'innerHTML'`)
    .replace(articleAnchor, `<article class="tsc">\n    ${html}\n    <div class="tsc-head">`)
}

const mutants = {
  BASELINE: base,
  'M-DYN :[htmlKey]': dynamic('<i :[htmlKey]="task.summary"></i>'),
  'M-DYN-LITERAL :[`innerHTML`]': base.replace(articleAnchor, '<article class="tsc">\n    <i :[`innerHTML`]="task.summary"></i>\n    <div class="tsc-head">'),
  'M-STATIC :innerHTML': base.replace(articleAnchor, '<article class="tsc">\n    <i :innerHTML="task.summary"></i>\n    <div class="tsc-head">'),
  'M-BIND-OBJECT': base.replace(summary, summary.replace('></div>', ' v-bind="{ innerHTML: task.summary }"></div>')),
  'M-BIND-NO-ARG': base.replace(summary, summary.replace('></div>', ' v-bind="attrs"></div>')),
  'M-DUP duplicate v-html': base.replace(summary, summary.replace('></div>', ' v-html="task.summary"></div>')),
  'M-PROP v-html.prop': base.replace(summary, summary.replace('v-html=', 'v-html.prop=')),
  'M-NEST third v-html': base.replace(articleAnchor, '<article class="tsc">\n    <template v-if="task?.summary"><i v-html="task.summary"></i></template>\n    <div class="tsc-head">'),
  'M5 legal + bind injection': base.replace(summary, summary.replace('></div>', ' v-bind="{ innerHTML: task.summary }"></div>')),
  'M-IF-BRANCH dynamic bind': base.replace(articleAnchor, '<article class="tsc">\n    <template v-if="task"><i :[htmlKey]="task.summary"></i></template>\n    <div class="tsc-head">'),
  'M-SQL-PRE remove interpolation': base.replace('<pre>{{ sqlDisplayText(step) }}</pre>', '<pre></pre>'),
}
for (const [name, source] of Object.entries(mutants)) {
  const problems = auditAssistantVhtml(source)
  const expectGreen = name === 'BASELINE'
  const ok = expectGreen ? problems.length === 0 : problems.length > 0
  yes(ok, `${name}: ${expectGreen ? 'problems=[]' : 'helper 必须报红'}`, JSON.stringify(problems.slice(0, 3)))
}

// 发布闸门恒真计数与 SQL <pre> 仍是各自守卫原有主体判据；此处只校验它们不被 helper 接管成假绿。
const cardGuard = read('scripts/ai-assistant-card.test.mts')
const prefillGuard = read('scripts/ai-assistant-prefill.test.mts')
const markdownGuard = read('scripts/assistant-markdown.test.mts')
yes(/assert\.equal\(dynamicHtml\.length, 2,/.test(prefillGuard), '发布闸门保留精确 2 次主体判据')
yes(/sqlDisplayText\(step\)/.test(prefillGuard) && /SQL 只读块仍是 <pre> 纯文本插值/.test(cardGuard), '发布闸门与卡片守卫保留 SQL <pre> 主体判据')
for (const [name, source] of Object.entries({ card: cardGuard, prefill: prefillGuard, markdown: markdownGuard })) {
  yes(/from '\.\/assistant-v-html-audit\.mts'/.test(source), `${name} 守卫 import 单一总入口 helper`)
}
const helperSource = read('scripts/assistant-v-html-audit.mts')
yes([...helperSource.matchAll(/^export\s+(?:async\s+)?function\s+\w+/gm)].length === 1,
  'helper 对外只暴露一个总入口函数（SSR 证据不得成为第二个导出）')

// F-01 运行时证据：动态属性名确实把未转义 HTML 变成 DOM 内容。
const injected = await proveDynamicHtmlInjectionSsr()
yes(injected.includes('<img src=x onerror=alert(1)>'), 'M-DYN Vue SSR 实证注入 innerHTML', injected)

// F-01 复现只属于回归脚本；helper 不对外暴露第二个函数。
async function proveDynamicHtmlInjectionSsr(): Promise<string> {
  const { compileTemplate } = await import('@vue/compiler-sfc')
  const vue = await import('vue')
  const { renderToString } = await import('@vue/server-renderer')
  const source = '<i :[htmlKey]="task.summary"></i>'
  let code = compileTemplate({ source, id: 'dynamic-html-ssr' }).code
  code = code.replace(/^import \{([^}]+)\} from "vue"\n/, (_, list: string) =>
    `${list.split(',').map((item) => {
      const [real, alias] = item.trim().split(/\s+as\s+/)
      return `const ${alias ?? real}=vue.${real};`
    }).join('\n')}\n`,
  ).replace('export function render', 'function render')
  const setup = { htmlKey: 'innerHTML', task: { summary: '<img src=x onerror=alert(1)>' } }
  const render = new Function('vue', '_ctx', '_cache', `${code};return render`)(vue, setup, {})
  return renderToString(vue.createSSRApp({ setup: () => setup, render: () => render(setup, {}) }))
}

// F-02：360px 卡片中代码块/表格不得把容器撑出横向滚动，普通排版不回归。
const css = compileStyle({
  source: base.match(/<style scoped>([\s\S]*?)<\/style>/)![1],
  filename: 'card.vue', id: 'data-v-t11', scoped: true,
}).code
const browser = await chromium.launch({ headless: true })
const page = await browser.newPage()
const samples = [
  ['paragraph', '第一行\n第二行'],
  ['list', '- a\n- b'],
  ['fence', '```js\nconst x = "' + 'y'.repeat(300) + '"\n```'],
  ['table', '| a | b |\n| - | - |\n| ' + 'x'.repeat(120) + ' | y |'],
  ['quote', '> 引用\n> 第二行'],
] as const
for (const [name, source] of samples) {
  const html = renderAssistantMarkdown(source)
  await page.setContent(`<style>body{width:360px;margin:0} .tsc{display:flex;flex-direction:column;gap:9px;margin-bottom:12px;padding:12px;border:1px solid #dbeafe;border-radius:12px;background:#fff;box-sizing:border-box} .tsc-summary{color:#64748b;font-size:12px} ${css}</style><article class="tsc" data-v-t11><div class="tsc-summary" data-v-t11>${html}</div></article>`)
  const metrics = await page.locator('.tsc-summary').evaluate((el) => ({
    clientWidth: el.clientWidth,
    scrollWidth: el.scrollWidth,
    overflow: el.scrollWidth > el.clientWidth,
    pMargin: el.querySelector('p') ? getComputedStyle(el.querySelector('p')!).margin : 'n/a',
    preWhite: el.querySelector('pre') ? getComputedStyle(el.querySelector('pre')!).whiteSpace : 'n/a',
    preOverflow: el.querySelector('pre') ? el.querySelector('pre')!.scrollWidth > el.querySelector('pre')!.clientWidth : false,
  }))
  yes(!metrics.overflow, `360px ${name} 容器无横向溢出`, JSON.stringify(metrics))
}
await browser.close()

console.log(`\n${pass + fails} 条双向回归：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
console.log('全部通过')

function fileURLToPath(url: URL) { return decodeURIComponent(url.pathname) }
