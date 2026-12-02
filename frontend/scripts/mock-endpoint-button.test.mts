/**
 * 侧栏 Mock 端点按钮守卫（2026-10-28，页面审核第 4 项）
 *
 * 缺陷：这个平台的产物就是 Mock 地址，但原先只有进「项目设置」才看得到。
 * 用户拿到一个项目后第一件事是找调用地址，得点三层才看到。
 *
 * 修法：AppShell 项目卡下方常驻一个按钮，显示地址 + 一键复制。
 *
 * 本文件钉住三件事，防止下一个人改回去：
 *   ① 按钮必须在 el-tooltip **外面**。塞进 tooltip 会成为第二个 child ——
 *      Element Plus 的 ElOnlyChild 要求 tooltip 只有一个子元素，塞进去的按钮
 *      **根本不渲染**（实测踩过，控制台同时报 ElOnlyChild 告警）。
 *   ② 按钮要能被 v-if 隐藏（收起态没有地方展示），但不能是 v-show 之外的
 *      硬编码 display:none —— is-collapsed 那条规则只该影响收起态。
 *   ③ 复制走 copyToClipboard（有 execCommand 回退），不能裸 navigator.clipboard。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const src = readFileSync(
  fileURLToPath(new URL('../src/components/AppShell.vue', import.meta.url)), 'utf8'
)
const [tpl = '', rest = ''] = src.split('<script setup lang="ts">')
const style = /(<style[^>]*>[\s\S]*?<\/style>)/.exec(rest)?.[1] ?? ''

console.log('\n== 1) 按钮存在且渲染条件正确 ==')
{
  yes(/class="proj-endpoint"/.test(tpl), '项目卡下方有 .proj-endpoint 按钮')
  /* v-if 不能省：收起态侧栏只有图标宽，塞一条 URL 会撑破 rail */
  yes(/<button[\s\S]{0,200}class="proj-endpoint"/.test(tpl), '按钮带 v-if（收起态隐藏）')
  yes(/v-if="project && mockEndpoint"/.test(tpl), 'v-if 同时校验 project 与 mockEndpoint 都就绪')
  yes(/<span class="pe-url">\{\{ mockEndpoint \}\}<\/span>/.test(tpl), '按钮内显示完整 Mock 地址')
}

console.log('\n== 2) 按钮不在 el-tooltip 内部（否则不渲染）==')
{
  /* 做法：把模板按 el-tooltip 开标签切成若干段，逐段看有没有闭合到按钮之前。
     更简单的等价判据 —— 按钮标签与其后第一个 </el-tooltip> 的相对位置：
     如果按钮出现在某个 tooltip 的开标签之后、且那个 tooltip 的闭标签在按钮之后，
     说明按钮被包在 tooltip 里了。 */
  const tooltipOpens = [...tpl.matchAll(/<el-tooltip\b/g)].map((m) => m.index!)
  const tooltipCloses = [...tpl.matchAll(/<\/el-tooltip>/g)].map((m) => m.index!)
  const btnAt = tpl.indexOf('class="proj-endpoint"')
  yes(btnAt > 0, '找到了 proj-endpoint 按钮（上面没报错时恒真）')
  let nested = false
  for (const open of tooltipOpens) {
    if (open < btnAt) {
      const close = tooltipCloses.find((c) => c > open)
      if (close !== undefined && close > btnAt) nested = true
    }
  }
  yes(!nested, '按钮不在任何 el-tooltip 内部（ElOnlyChild 会让它不渲染）')
}

console.log('\n== 3) 复制走带回退的 copyToClipboard ==')
{
  yes(/copyToClipboard/.test(rest), '调用了 copyToClipboard 而不是裸 navigator.clipboard')
  yes(!/navigator\.clipboard\.writeText/.test(rest),
     '没有绕过工具直接写 navigator.clipboard（非安全上下文会静默失败）')
  yes(/import \{ copyToClipboard \} from '@\/utils\/clipboard'/.test(rest), '从 @/utils/clipboard 引入')
}

console.log('\n== 4) 样式与收起态 ==')
{
  yes(/\.proj-endpoint\s*\{/.test(style), '定义了 .proj-endpoint 样式')
  yes(/\.app-shell\.is-collapsed \.proj-endpoint\s*\{\s*display:\s*none/.test(style),
     '收起态隐藏按钮（is-collapsed 才生效，不影响展开态）')
  /* calc(100% - 24px) 属于外层 .proj-box（含左右 margin），端点按钮在盒内
     必须 width:100%。把父盒的约束错误检查到子按钮上，会让守卫与真实布局契约相反。 */
  /* 规则体与注释分开：注释里出现 `width:` 字样（说明文字）时，按原始
     文本取第一条 width 会读到注释而不是声明，断言就变成随机看注释措辞。 */
  const stripCssComments = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '')
  const boxBody = stripCssComments((/\.proj-box\s*\{([\s\S]*?)\}/.exec(style))?.[1] ?? '')
  const endpointBody = stripCssComments((/\.proj-endpoint\s*\{([\s\S]*?)\}/.exec(style))?.[1] ?? '')
  yes(boxBody.length > 0, '切出了 .proj-box 规则体')
  const boxWidth = /width:\s*([^;}]+)/.exec(boxBody)?.[1]?.trim() ?? ''
  yes(/calc\(100%\s*-\s*24px\)/.test(boxWidth),
     `.proj-box 宽度扣除两侧 margin（实得 "${boxWidth}"）`)
  yes(endpointBody.length > 0, '切出了 .proj-endpoint 规则体')
  const endpointWidth = /width:\s*([^;}]+)/.exec(endpointBody)?.[1]?.trim() ?? ''
  yes(endpointWidth === '100%', `.proj-endpoint 填满外框（实得 "${endpointWidth}"）`)
  yes(!/^\d+px$/.test(endpointWidth), '按钮宽度不写死 px，窄栏不会溢出')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
