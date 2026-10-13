// 接线守卫。provider 的真实弹出要浏览器（见计划「人工验收」），这里守的是
// 六件「改坏了不会立刻红、但功能静默失效」的事：
//   1) vars. 分支真的接进了 provideCompletionItems
//   2) 分支用的区间是 typedReplaceRange 算的（不是 getWordUntilPosition——
//      默认 wordPattern 不含点，vars.global.au 会被切成 au）
//   3) 变量数据走 bankVarNames 通道（不是模块级硬编码）
//   4) provider 注册点在**真模块作用域**且全局唯一（写在 <script setup> 里会
//      退化成 per-instance：放大抽屉开几次就多几个 provider，补全项重复几份）
//   5) 项目切换既清 bankVarNames 缓存、也清 provider 读的 bankVars 槽，且有
//      请求序号保护（否则旧项目变量名在切换后仍被联想，连切时槽会停在错误项目）
//   6) ExampleEditor 两处 template-editor 都透传了 projectId（漏一处 =
//      放大编辑器里补全不到变量）
//   7) `vars.bank.` 的接口级名单有独立通道：provider 按 ns 分派两套种子，
//      TemplateEditor 收 captureVars prop，ExampleEditor 两处都透传
//      （bank 与 global 是两个层级，混一套名单会让用户引错层）
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const tpl = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'TemplateEditor.vue'), 'utf8')
const prov = readFileSync(join(here, '..', 'src', 'utils', 'tplCompletionProvider.ts'), 'utf8')
const ee = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'ExampleEditor.vue'), 'utf8')
// F2：变量 CRUD 的另外两个入口（终审发现全仓原先只有 ExampleEditor 一处接了失效）
const pvv = readFileSync(join(here, '..', 'src', 'views', 'ProjectVarsView.vue'), 'utf8')
const wbv = readFileSync(join(here, '..', 'src', 'views', 'WorkbenchView.vue'), 'utf8')

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}
/** 数一数某个正则在文本里出现几次 */
function count(re: RegExp, s: string): number {
  return (s.match(re) ?? []).length
}

// ---- 1) vars. 分支接入（分支本体在 tplCompletionProvider.ts，SFC 只做薄适配）----
eq(/matchVarsPrefix\(/.test(prov), true, 'provideCompletionItems 里调用了 matchVarsPrefix')
eq(/buildGlobalVarSeeds\(/.test(prov), true, 'members 级走 buildGlobalVarSeeds')
eq(/buildVarsNamespaceSeeds\(/.test(prov), true, 'namespace 级走 buildVarsNamespaceSeeds')
eq(
  /from '@\/utils\/tplCompletion'/.test(prov),
  true,
  '从 utils/tplCompletion 引入纯逻辑（不重复实现判据）',
)
eq(
  /from '@\/utils\/tplCompletionProvider'/.test(tpl),
  true,
  'TemplateEditor 从 utils/tplCompletionProvider 引入注册入口',
)

// ---- 2) 区间算法 ----
eq(/typedReplaceRange\(/.test(prov), true, '用 typedReplaceRange 算替换区间')
// 分支内部不得退回 getWordUntilPosition（那条路会把 vars.global.au 切成 au）。
// 先断言锚点在，再做负向断言：锚点缺失时 search 返回 -1，slice(-1, 900) 只剩
// 文件末尾几个字符，负向断言会退化成永真（Task 5 review 的 Minor 4）。
eq(
  /matchVarsPrefix\(inner\)/.test(prov),
  true,
  '锚点在：provider 里以 matchVarsPrefix(inner) 取分支判据',
)
const branchStart = prov.search(/matchVarsPrefix\(inner\)/)
const branch = prov.slice(branchStart, branchStart + 900)
eq(/getWordUntilPosition/.test(branch), false, 'vars. 分支内不用 getWordUntilPosition')

// ---- 3) 数据通道 ----
eq(/from '@\/utils\/bankVarNames'/.test(prov), true, '变量数据走 bankVarNames 通道')
eq(/loadBankVars\(/.test(prov), true, '调 loadBankVars')

// ---- 4) provider 注册点在真模块作用域、且全局唯一 ----
// 4a) 注册点只有一个。<script setup> 的顶层绑定是 per-instance 的（@vue/compiler-sfc
//     实编可证：let _completionRegistered / let bankVars 全落在 setup() 之后），
//     守卫写在那儿等于没有守卫——放大抽屉（destroy-on-close）每开一次就多注册一个，
//     registerCompletionItemProvider 的返回值又被丢弃，provider 只增不销。
eq(
  count(/languages\.registerCompletionItemProvider\(/g, prov),
  1,
  'completion provider 只注册一次（幂等守卫 + 唯一调用点）',
)
eq(
  count(/languages\.registerHoverProvider\(/g, prov),
  1,
  'hover provider 同样只注册一次',
)
eq(
  /if \(_completionRegistered\) return false/.test(prov),
  true,
  'registerTplCompletion 有幂等守卫（重复调用不重复注册）',
)
// 4b) 注册代码不能回到 SFC 里（回到 per-instance 作用域，上面的守卫就废了）
eq(
  count(/languages\.registerCompletionItemProvider\(/g, tpl),
  0,
  'TemplateEditor.vue 自己不注册 provider（只调 util 的注册入口）',
)
// 4c) 承接注册的那个文件必须是真模块作用域：不是 SFC，且守卫/数据槽都声明在
//     列 0（.ts 里列 0 的 let 就是模块作用域；写在函数/块里会缩进）
eq(/^<script/m.test(prov), false, 'tplCompletionProvider.ts 不是 SFC，无 per-instance 作用域')
eq(
  /^let _completionRegistered = false$/m.test(prov),
  true,
  '注册守卫声明在模块作用域（列 0 的 let）',
)
eq(
  /^let bankVars: BankVarMeta\[\] = \[\]$/m.test(prov),
  true,
  'provider 读的 bankVars 槽同样在模块作用域',
)

// ---- 5) 项目切换：清缓存 + 清槽 + 序号保护 ----
// 只 invalidateBankVars() 不清 bankVars，从切换那一刻到新请求 resolve 之前，
// 上一个项目的变量名仍然会被联想出来（provider 读的就是 bankVars）。
const setProject = prov.slice(
  prov.indexOf('export function setCompletionProject'),
  prov.indexOf('export async function refreshCompletionVars'),
)
eq(/bankVars = \[\]/.test(setProject), true, 'setCompletionProject 里把 provider 读的 bankVars 槽清空')
eq(/invalidateBankVars\(\)/.test(setProject), true, '同时失效 bankVarNames 缓存（省略参数 = 全清）')
// 无序号保护时，快速连切 93→81→77，93 的响应若最后落地会把槽长期停在错误项目上
eq(/const seq = \+\+bankVarsSeq/.test(prov), true, 'refreshCompletionVars 用自增序号标记每次请求')
eq(
  /if \(seq !== bankVarsSeq\) return/.test(prov),
  true,
  '过期响应被序号丢弃（晚发先至不能覆盖新项目的名单）',
)
eq(
  /watch\(\s*\(\) => props\.projectId/.test(tpl) && /setCompletionProject\(/.test(tpl),
  true,
  'TemplateEditor 的 projectId watch 走到 setCompletionProject',
)

// ---- 6) projectId 透传（两处 template-editor）----
const editorTags = ee.match(/<template-editor\b[^>]*>/g) ?? []
eq(editorTags.length, 2, 'ExampleEditor 里有两个 template-editor')
for (const [i, tag] of editorTags.entries()) {
  eq(/:project-id=/.test(tag), true, `第 ${i + 1} 个 template-editor 透传了 project-id`)
}
// props 声明
eq(/projectId\?: number/.test(tpl), true, 'TemplateEditor 声明了 projectId prop')

// ---- 7) F2：变量 CRUD 的每个入口都要失效名册缓存 ----
// 全仓 invalidateBankVars 的调用方原先只有 ExampleEditor.onBankChanged 一处，
// 另外两个入口（「全局变量」页的增/删/批量删、工作台级的 data-bank-drawer）
// 都没接：用户在那儿改完变量回工作台，补全列出的还是旧名单，且没有任何报错。
eq(
  /from '@\/utils\/bankVarNames'/.test(pvv),
  true,
  'ProjectVarsView 引入 invalidateBankVars',
)
eq(
  count(/invalidateBankVars\(\)/g, pvv) >= 3,
  true,
  'ProjectVarsView 的增/删/批量删三处 CRUD 都失效名册缓存',
)
eq(
  /@changed="invalidateBankVars"/.test(wbv),
  true,
  'WorkbenchView 的 data-bank-drawer 绑了 @changed → invalidateBankVars',
)

// ---- 8) F1/F3：刷新判据与空种子口径 ----
// 判据必须是「缓存有没有」而不是「槽空不空」：只看槽会让「CRUD 失效缓存 →
// 同项目重新挂载」拿不到新名单（F2），且无谓刷新会顶掉在飞的 force（F1）。
eq(
  /getCachedBankVars\(pid\) === null/.test(prov),
  true,
  '同项目刷新判据用缓存（getCachedBankVars），不是槽是否为空',
)
eq(
  /if \(!seeds\.length\) return \{ incomplete: true, suggestions: \[\] \}/.test(prov),
  true,
  'F3：空种子分支也带 incomplete:true（否则控件收起且同词内不再重新询问）',
)

// ---- 7) vars.bank：接口级捕获变量的联想有独立通道 ---------------------------
// bank 与 global 是两个层级（接口级请求期捕获 vs 项目级落库变量），数据源不同：
// global 读 bank_variables 表，bank 来自当前接口前后置步骤的 capture_rules。
// 混一套名单会让用户把捕获名当项目变量引用，或反之。
eq(
  /buildBankVarSeeds\(/.test(prov),
  true,
  'provider 里调用 buildBankVarSeeds（bank 的种子不是 global 那套）',
)
eq(
  /varsMatch\.ns === 'bank'[\s\S]{0,120}buildBankVarSeeds\(bankCaps/.test(prov),
  true,
  '按 matchVarsPrefix 给出的 ns 分派：bank 走 bankCaps',
)
eq(
  /varsMatch\.ns === 'bank'[\s\S]{0,220}buildGlobalVarSeeds\(bankVars/.test(prov),
  true,
  '另一支 global 走 bankVars（两套名单没被并成一套）',
)
eq(
  /let bankCaps: string\[\] = \[\]/.test(prov),
  true,
  'bankCaps 是模块级槽（provider 闭包是模块级的，抓的槽也必须是）',
)
eq(
  /export function setCompletionCaptureVars\(caps: string\[\]\): void/.test(prov),
  true,
  '有 setCompletionCaptureVars setter（父组件经它喂名单）',
)
// 切项目必须清 caps：捕获名是接口级的，换项目就是换一套接口
eq(
  /if \(changed\) \{[\s\S]{0,200}bankCaps = \[\]/.test(prov),
  true,
  '项目切换时清 bankCaps（否则残留上一个项目某接口的捕获名）',
)
// TemplateEditor 侧
eq(
  /captureVars\?: string\[\]/.test(tpl),
  true,
  'TemplateEditor 声明了 captureVars prop',
)
eq(
  /setCompletionCaptureVars\(props\.captureVars \|\| \[\]\)/.test(tpl),
  true,
  '挂载时喂一次 captureVars（否则首次输入 ${vars.bank. 名单是空的）',
)
eq(
  /\(\) => props\.captureVars,\n\s+\(caps\) => setCompletionCaptureVars\(caps \|\| \[\]\)/.test(tpl),
  true,
  'watch captureVars：前后置步骤变更后名单跟着换',
)
// ExampleEditor 两处都要透传（漏一处 = 放大编辑器里联想不到捕获名）
{
  const tags = ee.match(/<template-editor\b[^>]*>/g) ?? []
  eq(tags.length, 2, 'ExampleEditor 里有两个 template-editor')
  for (const [i, tag] of tags.entries()) {
    eq(/:capture-vars=/.test(tag), true, `第 ${i + 1} 个 template-editor 透传了 capture-vars`)
  }
}

if (fails) {
  console.error(`\ntpl-vars-completion-wiring：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-vars-completion-wiring：${checks} 条断言）`)
