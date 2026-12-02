// 守卫：suggest contribution 必须被加载。
//
// 为什么值得一个文件：2026-10-12 审计 + /tmp Playwright 实测发现，本仓的
// registerCompletionItemProvider（TemplateEditor.vue:282）注册的 provider
// **从来没能被调用过** —— 全库没有一处 import suggest contribution，
// monaco 0.52.2 的 suggest 控制器唯一注册点是
// contrib/suggest/browser/suggestController.js:685，模块不加载 = 控制器不存在
// = 补全弹窗不可能出现。实测三变体对照：仅 editor.api → getContribution
// ('editor.contrib.suggestController') 为 false；+suggestController → true
// 且键入后 .suggest-widget 真弹出。
//
// 本守卫只断「导入语句还在」（真正的弹出效果要浏览器，见计划文档的
// 「人工验收」节）。去掉这行 import 会让所有补全静默失效——正是本次要防的。
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const src = readFileSync(
  join(here, '..', 'src', 'components', 'workbench', 'TemplateEditor.vue'),
  'utf8',
)

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}

// 1) suggest contribution 的动态 import 必须在
eq(
  /contrib\/suggest\/browser\/suggestController(\.js)?['"]/.test(src),
  true,
  'TemplateEditor 必须动态引入 suggestController',
)

// 2) 且必须是「失败不阻断」的降级写法（与 folding 同范式）：
//    包一层 try/catch，加载失败只告警、不让编辑器整体挂掉。
//    ⚠️ 断言必须锚在 suggest import 语句本身，**不能**用「前后 N 字符窗口」：
//    folding 块的 try 只在 683 个 UTF-16 单位之外，中间只隔那段注释；一旦有人
//    精简注释，窗口就会落到 folding 的 try/catch 上，于是「删注释 + unwrap
//    try/catch」会让本守卫恒绿，而它要防的回归（chunk 加载失败就破坏编辑器
//    创建）带着绿灯上线。2026-10-12 review 用变异实证过这条退化路径。
eq(
  /try\s*\{\s*await import\('monaco-editor\/esm\/vs\/editor\/contrib\/suggest\/browser\/suggestController/.test(src),
  true,
  'suggestController 的 import 外层有 try（降级不阻断）',
)

// 2b) catch 体本身：必须是「告警」，不能 rethrow、不能 return。
//     「不阻断编辑器创建」正是靠这一条——throw e 会让 onMounted 变 reject，
//     return 会跳过后面的 registerCompletion()/editor.create()，两种写法都把
//     「补全加载失败」升级成「编辑器整体挂掉」，降级承诺作废。
//     同样不猜窗口：从 try{ await import(suggestController…) } catch (e) {
//     这一整条语句出发，按花括号配对把它的 catch 体完整取出来再查。
const SUGGEST_TRY_CATCH_HEAD =
  /try\s*\{\s*await import\(\s*'monaco-editor\/esm\/vs\/editor\/contrib\/suggest\/browser\/suggestController(?:\.js)?'\s*\)\s*\}\s*catch\s*\(\s*[A-Za-z_$][\w$]*\s*\)\s*\{/
/** 从 text 的 openBrace（须为 '{'）起按花括号配对取出整个块（含两侧花括号）；配不平返回 ''。 */
function braceBlock(text: string, openBrace: number): string {
  let depth = 0
  for (let i = openBrace; i < text.length; i++) {
    if (text[i] === '{') depth++
    else if (text[i] === '}' && --depth === 0) return text.slice(openBrace, i + 1)
  }
  return ''
}
const tryCatchHead = SUGGEST_TRY_CATCH_HEAD.exec(src)
const catchBlock = tryCatchHead
  ? braceBlock(src, tryCatchHead.index + tryCatchHead[0].length - 1)
  : ''
eq(tryCatchHead !== null, true, 'suggestController 的 try 有配对的 catch（与 folding 同范式）')
const catchBody = catchBlock.slice(1, -1)
eq(/\bthrow\b/.test(catchBody), false, 'catch 体不得 rethrow（否则 onMounted reject，编辑器创建被阻断）')
eq(/\breturn\b/.test(catchBody), false, 'catch 体不得 return（否则跳过 registerCompletion/editor.create）')
eq(
  /console\s*\.\s*(?:warn|error|info|debug|log)\s*\(/.test(catchBody),
  true,
  'catch 体是告警（降级为无补全，与 folding 同范式）',
)

// 3) 不得退回静态 import：那会把 suggest 打进首屏 chunk，
//    而本文件的策略是「编辑器相关一律动态 import」
eq(/^import .*suggestController/m.test(src), false, '不得改成静态 import（避免进首屏 chunk）')

if (fails) {
  console.error(`\nsuggest-contrib-loaded：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（suggest-contrib-loaded：${checks} 条断言）`)
