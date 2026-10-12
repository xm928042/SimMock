// 接线守卫。provider 的真实弹出要浏览器（见计划「人工验收」），这里守的是
// 四件「改坏了不会立刻红、但功能静默失效」的事：
//   1) vars. 分支真的接进了 provideCompletionItems
//   2) 分支用的区间是 typedReplaceRange 算的（不是按光标处单词切——
//      默认 wordPattern 不含点，vars.global.au 会被切成 au）
//   3) 变量数据走 bankVarNames 通道（不是模块级硬编码）
//   4) ExampleEditor 两处 template-editor 都透传了 projectId（漏一处 =
//      放大编辑器里补全不到变量）
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const tpl = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'TemplateEditor.vue'), 'utf8')
const ee = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'ExampleEditor.vue'), 'utf8')

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}

// 1) vars. 分支接入
eq(/matchVarsPrefix\(/.test(tpl), true, 'provideCompletionItems 里调用了 matchVarsPrefix')
eq(/buildGlobalVarSeeds\(/.test(tpl), true, 'members 级走 buildGlobalVarSeeds')
eq(/buildVarsNamespaceSeeds\(/.test(tpl), true, 'namespace 级走 buildVarsNamespaceSeeds')
eq(
  /from '@\/utils\/tplCompletion'/.test(tpl),
  true,
  '从 utils/tplCompletion 引入纯逻辑（不重复实现判据）',
)

// 2) 区间算法
eq(/typedReplaceRange\(/.test(tpl), true, '用 typedReplaceRange 算替换区间')
// 分支内部不得退回「按光标处单词」切区间（那条路会把 vars.global.au 切成 au）
// 锚调用点（带 inner 实参）而不是 import 行：import 里是 `matchVarsPrefix,`
const branchStart = tpl.search(/matchVarsPrefix\(inner\)/)
const branch = tpl.slice(branchStart, branchStart + 900)
eq(/getWordUntilPosition/.test(branch), false, 'vars. 分支内不用 getWordUntilPosition')

// 3) 数据通道
eq(/from '@\/utils\/bankVarNames'/.test(tpl), true, '变量数据走 bankVarNames 通道')
eq(/loadBankVars\(/.test(tpl), true, '调 loadBankVars')

// 4) projectId 透传（两处 template-editor）
const editorTags = ee.match(/<template-editor\b[^>]*>/g) ?? []
eq(editorTags.length, 2, 'ExampleEditor 里有两个 template-editor')
for (const [i, tag] of editorTags.entries()) {
  eq(/:project-id=/.test(tag), true, `第 ${i + 1} 个 template-editor 透传了 project-id`)
}
// props 声明
eq(/projectId\?: number/.test(tpl), true, 'TemplateEditor 声明了 projectId prop')

if (fails) {
  console.error(`\ntpl-vars-completion-wiring：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-vars-completion-wiring：${checks} 条断言）`)
