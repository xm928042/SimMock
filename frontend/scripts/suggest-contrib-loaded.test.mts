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
//    包一层 try/catch，加载失败只告警、不让编辑器整体挂掉
const suggestImportIdx = src.search(/contrib\/suggest\/browser\/suggestController/)
const around = src.slice(Math.max(0, suggestImportIdx - 400), suggestImportIdx + 200)
eq(/try\s*\{/.test(around), true, 'suggestController 的 import 外层有 try（降级不阻断）')
eq(/catch/.test(around), true, '且有对应 catch（与 folding 同范式）')

// 3) 不得退回静态 import：那会把 suggest 打进首屏 chunk，
//    而本文件的策略是「编辑器相关一律动态 import」
eq(/^import .*suggestController/m.test(src), false, '不得改成静态 import（避免进首屏 chunk）')

if (fails) {
  console.error(`\nsuggest-contrib-loaded：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（suggest-contrib-loaded：${checks} 条断言）`)
