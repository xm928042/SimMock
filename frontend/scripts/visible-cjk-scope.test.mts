/**
 * 用户可见文案不得硬编码中文 —— 但**只查用户看得见的地方**。
 *
 * 2026-10-29 对抗审计提了一条缺口：「no-hardcoded-cjk 不扫 <style> /
 * <i18n> / index.html」。逐条实测后发现这条缺口是**假阳性**，
 * 但「空」这个结论此前没有任何证据，任何人再质疑都得重新量一遍。
 * 所以把测量本身固化成断言：
 *
 *   <style>     —— 45 个 .vue 的 style 块里有中文，剥掉 CSS 行内注释后
 *                  content 属性里的中文是 0。CSS 注释不是用户可见文案。
 *   <i18n>      —— 全仓没有 <i18n> 自定义块；那 9 处是 <i18n-t> 组件，
 *                  它的 keypath 走目录，且 template AST 已被
 *                  no-hardcoded-cjk 的 walkTemplate 扫过。真正该查的是
 *                  它的**插槽直写中文**，实测 0 处。
 *   index.html  —— 唯一一处中文是 <title>易摹 SimMock</title>，
 *                  产品名不该译也不该拦。
 *
 * 所以本守卫不重复 no-hardcoded-cjk 的活，只钉住这三处的「空」：
 * 谁往 <style> 的 content 里写中文、往 <i18n-t> 插槽里写中文，
 * 这里立刻红。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/visible-cjk-scope.test.mts
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join, relative, sep } from 'node:path'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const CJK = /[㐀-䶿一-鿿豈-﫿]/

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    const st = statSync(p)
    if (st.isDirectory()) walk(p, out)
    else out.push(p)
  }
  return out
}

const vueFiles = walk(join(ROOT, 'src')).filter((p) => p.endsWith('.vue'))

/* 1. <style> 块：剥掉 /* *\/ 注释后，content 属性里不得有中文。
      （CSS 行内注释里的中文是给维护者看的，不是用户可见文案 —— 实测 45 个
       .vue 的 style 块带中文注释，全是这种，所以注释必须剥，
       否则这条断言会因为无关的东西永远红，很快就没人看它了。） */
function stripCssComments(s: string): string {
  return s.replace(/\/\*[\s\S]*?\*\//g, '')
}
const styleCjk: string[] = []
for (const abs of vueFiles) {
  const rel = relative(ROOT, abs).split(sep).join('/')
  const src = readFileSync(abs, 'utf8')
  for (const m of src.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) {
    const body = stripCssComments(m[1])
    for (const cm of body.matchAll(/content\s*:\s*([^;}]+)/g)) {
      if (CJK.test(cm[1])) styleCjk.push(`${rel}: content ${cm[1].trim().slice(0, 60)}`)
    }
  }
}
yes(styleCjk.length === 0,
  `style 的 content 无中文（${styleCjk.length} 处）`,
  styleCjk.slice(0, 10).join('\n    '))

/* 2. <i18n-t> 插槽直写中文。keypath 走目录是对的，但插槽里的字是
      绕过目录直接渲染的 —— 那才是真洞。 */
const slotCjk: string[] = []
for (const abs of vueFiles) {
  const rel = relative(ROOT, abs).split(sep).join('/')
  const src = readFileSync(abs, 'utf8')
  for (const m of src.matchAll(/<i18n-t\b[^>]*>([\s\S]*?)<\/i18n-t>/g)) {
    const text = m[1].replace(/<[^>]+>/g, '').trim()
    if (CJK.test(text)) slotCjk.push(`${rel}: ${text.slice(0, 60)}`)
  }
}
yes(slotCjk.length === 0,
  `i18n-t 插槽无直写中文（${slotCjk.length} 处）`,
  slotCjk.slice(0, 10).join('\n    '))

/* 3. <i18n> 自定义块：全仓不该有（用了就意味着这批 key 不在目录里，
      locales-parity 的对账看不见它们）。 */
const i18nBlocks: string[] = []
for (const abs of vueFiles) {
  const rel = relative(ROOT, abs).split(sep).join('/')
  if (/<i18n(?:\s[^>]*)?>/.test(readFileSync(abs, 'utf8'))) i18nBlocks.push(rel)
}
yes(i18nBlocks.length === 0,
  `无 <i18n> 自定义块（${i18nBlocks.length} 处，用了就对不了账）`,
  i18nBlocks.join(', '))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
