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
//   7) `vars.interface.` 的接口级名单有独立通道：provider 按 ns 分派两套种子，
//      TemplateEditor 收 captureVars prop，ExampleEditor 各处都透传
//      （interface 与 global 是两个层级，混一套名单会让用户引错层）
//   9) 接口级名单**只收 scope !== 'global' 的规则**（用户报的 bug：global 规则
//      混进来后，用户照补全写下的 `${vars.interface.x}` 后端渲染成未定义）
//  10) AI 抽屉收的是**全局级**名单（第 8 个消费点，语义与另 7 处相反）——
//      且两个输入区的 `v-if` **各吃各的名单**（2026-10-14 一期返工 P2：原先只钉了
//      `v-for`，把接口区的 `v-if` 变异成 false / captureVars.length 都不红）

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
// 中间组件（把 VarInput 的 prop 再转发一层：漏一个 = 那一处的 hover 来源静默失效）
const kved = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'KvEditor.vue'), 'utf8')
const mcr = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'MatchCondRow.vue'), 'utf8')
// AI 助手抽屉（第 8 个消费点名单位：它的名单是**全局**语义，与另 7 处相反）
const drawer = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'AiAssistDrawer.vue'), 'utf8')
/* 2026-10-29（i18n 迁移后）：两个区块标题的**文案**搬进了目录，模板里只剩
 * `:label="t('aiAssist.xxx')"`。所以「标题写着 vars.global.」这条断言必须拆成
 * 两半：模板取哪个键 + 该键的中文文案确实写着那条路径。只查模板会退化成
 * 「有没有这个人名」，只查目录则换键名也不红。 */
const aiCatalog = readFileSync(join(here, '..', 'src', 'locales', 'zh-CN', 'aiAssist.ts'), 'utf8')
// 变量列表的传输层：抽屉那两条按 scope 的查询要真的到得了后端，靠的是这里的透传。
const bankApi = readFileSync(join(here, '..', 'src', 'api', 'bank.ts'), 'utf8')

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

// ---- 7) vars.interface：接口级变量的联想有独立通道 ---------------------------
// interface 与 global 是两个层级（接口级：本接口持久值 + 本次捕获 vs 项目级落库
// 变量），数据源不同：global 读 bank_variables 表的项目级行，interface 来自当前
// 接口前后置步骤的 capture_rules。混一套名单会让用户把接口级名当项目变量引用，或反之。
eq(
  /buildInterfaceVarSeeds\(/.test(prov),
  true,
  'provider 里调用 buildInterfaceVarSeeds（接口级的种子不是 global 那套）',
)
eq(
  /varsMatch\.ns === 'interface'[\s\S]{0,120}buildInterfaceVarSeeds\(interfaceCaps/.test(prov),
  true,
  '按 matchVarsPrefix 给出的 ns 分派：interface 走 interfaceCaps',
)
eq(
  /varsMatch\.ns === 'interface'[\s\S]{0,220}buildGlobalVarSeeds\(bankVars/.test(prov),
  true,
  '另一支 global 走 bankVars（两套名单没被并成一套）',
)
eq(
  /let interfaceCaps: string\[\] = \[\]/.test(prov),
  true,
  'interfaceCaps 是模块级槽（provider 闭包是模块级的，抓的槽也必须是）',
)
eq(
  /export function setCompletionCaptureVars\(caps: string\[\]\): void/.test(prov),
  true,
  '有 setCompletionCaptureVars setter（父组件经它喂名单）',
)
// 切项目必须清 caps：接口级变量挂在接口上，换项目就是换一套接口
eq(
  /if \(changed\) \{[\s\S]{0,200}interfaceCaps = \[\]/.test(prov),
  true,
  '项目切换时清 interfaceCaps（否则残留上一个项目某接口的接口级变量名）',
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
  '挂载时喂一次 captureVars（否则首次输入 ${vars.interface. 名单是空的）',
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

// ---- 9) 接口级名单按 scope 拆（2026-10-14，用户报的 bug + controller 指定验收）----
// 现象：`${vars.interface.` 的补全/着色/hover 名字里混进了 `scope === 'global'` 的
// 捕获规则。后果不是"多几个候选"，而是用户照补全写下的模板在后端渲染成**接口级
// 未定义** —— 因为那条名字的正主是 `${vars.global.x}`。
//
// 名字怎么算只活在 ExampleEditor 的 computed 里，不加组件测试就只能在浏览器手测
// （本仓没有 jsdom / @vue/test-utils），所以这里是**接线守卫**：先钉锚点再把切出来的
// 那一段当断言对象。锚点断言不是装饰 —— 名字改了/函数挪走了，切片会变成一段无关
// 文本，下面的正向断言就成了对它永真的断言（Task 5 review 的 Minor 4 就是这么烂掉的）。
{
  const capStart = ee.indexOf('const captureVarNames')
  const capEnd = ee.indexOf('const globalCaptureVarNames')
  eq(capStart >= 0 && capEnd > capStart, true, '锚点在：captureVarNames 段可切出')
  const capBlock = ee.slice(capStart, capEnd)
  eq(/const captureVarNames = computed\(\(\) => \{/.test(capBlock), true, '切出来的正是 captureVarNames 本体')
  eq(
    /scope !== 'global'/.test(capBlock),
    true,
    '★ captureVarNames 只收 scope !== global 的规则（缺省即 interface）',
  )
  // 收集点只有一处：上面那条正向断言的"过滤器在不在"才有意义（两处收集时
  // 守着一个漏一个，测试照样绿）
  eq(count(/names\.push\(/g, capBlock), 1, 'captureVarNames 只有一处收集点')

  // 与它**平行**的那一份：抽屉「全局变量示例值」要的正是这一份（scope === global）。
  // 少了它不是"少一个功能"，而是**只**捕获 global 变量的操作在抽屉里整块不渲染
  // （2026-10-14 复审 Critical）。
  const gcapStart = ee.indexOf('const globalCaptureVarNames')
  const gcapEnd = ee.indexOf('const interfaceVarSources')
  eq(gcapStart >= 0 && gcapEnd > gcapStart, true, '锚点在：globalCaptureVarNames 段可切出')
  const gcapBlock = ee.slice(gcapStart, gcapEnd)
  eq(
    /const globalCaptureVarNames = computed\(\(\) => \{/.test(gcapBlock),
    true,
    '切出来的正是 globalCaptureVarNames 本体',
  )
  eq(
    /scope === 'global'/.test(gcapBlock),
    true,
    '★ globalCaptureVarNames 只收 scope === global（与接口级那份互补，不是同一份）',
  )
  eq(count(/names\.push\(/g, gcapBlock), 1, 'globalCaptureVarNames 只有一处收集点')

  const srcStart = ee.indexOf('const interfaceVarSources')
  const srcEnd = ee.indexOf('const globalVarSources')
  eq(srcStart >= 0 && srcEnd > srcStart, true, '锚点在：interfaceVarSources 段可切出')
  const srcBlock = ee.slice(srcStart, srcEnd)
  eq(
    /\.filter\(\(r\) => r\.scope !== 'global'\)/.test(srcBlock),
    true,
    '★ interfaceVarSources 只收 interface scope（同名跨 scope 不互相覆盖来源）',
  )
  // global 分支的 hover 来源不能一起被砍掉（那是既有行为，砍了就是静默回归）。
  // 末锚点用**下一个代码锚**（`let bankOpsSeq`）而不是 `gStart + 900` 这种字符数魔数：
  // 魔数窗上方补几行注释就会"越窗"，表现是守卫莫名变红（2026-10-14 复审 Minor-3）。
  const gStart = ee.indexOf('const globalVarSources')
  const gEnd = ee.indexOf('let bankOpsSeq')
  eq(gStart >= 0 && gEnd > gStart, true, '锚点在：globalVarSources 段可切出')
  const gBlock = ee.slice(gStart, gEnd)
  eq(count(/const globalVarSources/g, gBlock), 1, '切出来的正是 globalVarSources 本体')
  eq(
    /\.filter\(\(r\) => r\.scope === 'global'\)/.test(gBlock),
    true,
    '★ globalVarSources 只收 global scope（`${vars.global.*}` 的 hover 来源不丢）',
  )

  // 透传：ExampleEditor 五处（四张 VarInput + 一张 KvEditor）一处都不能漏
  eq(count(/:interface-vars="captureVarNames"/g, ee), 5, 'ExampleEditor 五处都透传 interface-vars')
  eq(count(/:interface-var-sources="interfaceVarSources"/g, ee), 5, '五处都透传 interface-var-sources')
  eq(count(/:global-var-sources="globalVarSources"/g, ee), 5, '五处都透传 global-var-sources')

  // 旧 prop 名不得留一半（半改名 = 变量着色的名单永远拿不到，且没有任何报错）
  eq(count(/bank-var-sources|:bank-vars/g, ee), 0, 'ExampleEditor 无旧 prop 名残留')
  eq(count(/bankVarSources/g, ee), 0, 'ExampleEditor 无旧变量名残留')
  const vinput = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'VarInput.vue'), 'utf8')
  eq(count(/bankVars|bankVarSources/g, vinput), 0, 'VarInput 无旧 prop 名残留')
  eq(/globalVarSources\?: Record<string, string>/.test(vinput), true, 'VarInput 声明了 globalVarSources prop')
  // hover 的接口级分支：缺了它接口级变量会掉进 unknown 支（着色认、hover 说不认）
  eq(/k === 'interface'/.test(vinput), true, 'VarInput hover 有 interface 分支')

  // 中间组件也必须把两张来源表转发给 VarInput。漏一个 = 那一处的 hover 来源显示
  // 静默失效 —— 着色照常、只是「来源：<op 名>」没了，肉眼很难注意到
  // （2026-10-14 复审 M11/M12 用变异证明这里原先没人守）。
  eq(count(/:interface-var-sources="interfaceVarSources"/g, kved), 2, '★ KvEditor 两张 VarInput 都透传 interface-var-sources')
  eq(count(/:global-var-sources="globalVarSources"/g, kved), 2, '★ KvEditor 两张 VarInput 都透传 global-var-sources')
  eq(count(/:interface-var-sources="interfaceVarSources"/g, mcr), 1, '★ MatchCondRow 透传 interface-var-sources')
  eq(count(/:global-var-sources="globalVarSources"/g, mcr), 1, '★ MatchCondRow 透传 global-var-sources')

  // ★ 两个 hover 分支**各查各表**：拆两张表的唯一理由就是防同名跨 scope 互相指错
  //   （复审 M10：把 global 分支改成读 interfaceVarSources 时，当时 59 条守卫全绿；
  //    M13：interface 分支的查表被置空，同样全绿）。
  const gbStart = vinput.indexOf("k === 'global'")
  const ibStart = vinput.indexOf("k === 'interface'")
  const ibEnd = vinput.indexOf("} else if (k === 'request'")
  eq(gbStart >= 0 && ibStart > gbStart && ibEnd > ibStart, true, '锚点在：VarInput 的 global / interface 分支可切出')
  const gb = vinput.slice(gbStart, ibStart)
  const ib = vinput.slice(ibStart, ibEnd)
  eq(
    /const src = \(props\.globalVarSources \|\| \{\}\)\[varName\]/.test(gb),
    true,
    '★ global 分支的来源查表是 props.globalVarSources（换表/置空都会红）',
  )
  eq(/props\.interfaceVarSources/.test(gb), false, '★ global 分支不查 interfaceVarSources（M10）')
  eq(
    /const src = \(props\.interfaceVarSources \|\| \{\}\)\[varName\]/.test(ib),
    true,
    '★ interface 分支的来源查表是 props.interfaceVarSources（M13：置空/换表都会红）',
  )
  eq(/props\.globalVarSources/.test(ib), false, '★ interface 分支不查 globalVarSources（同名跨 scope 不互相指错）')
}

// ---- 10) AI 抽屉的两份名单（第 8 个消费点，语义与另 7 处**相反**）------------
// 抽屉有**两个**变量输入区，各自绑一个命名空间：全局区（`capture-vars` ←
// `scope === 'global'` 的规则名）与接口区（`interface-capture-vars` ← 其余规则名）。
// Task 7（2026-10-14）起 payload 是**双键** `sample_vars: { interface, global }`——
// 只发 global 一键时，正确的 `${vars.interface.x}` 在 AI 的本地试运行里恒为
// 「变量未定义」，AI 于是把模板"修"成 global（本 task 要修的那个 P0）。
//
// 2026-10-14 复审 Critical：ExampleEditor 曾把**接口级**名单喂进 `capture-vars` ——
// 只捕获 global 变量的操作（典型：登录 op 把 token 写回全局）于是 `captureVars.length === 0`，
// 整个区块 `v-if` 不渲染，用户根本没法提供样例值。
{
  // 判据锚在**抽屉自己的开标签**上（`:capture-vars="captureVarNames"` 在
  // template-editor 上也合法 —— 那两处要的正是接口级名单，全文件计数会误伤）
  const dStart = ee.indexOf('<ai-assist-drawer')
  const dEnd = ee.indexOf('>', dStart)
  eq(dStart >= 0 && dEnd > dStart, true, '锚点在：ExampleEditor 的 <ai-assist-drawer> 开标签可切出')
  const dTag = dEnd > dStart ? ee.slice(dStart, dEnd) : ''
  eq(/:capture-vars="globalCaptureVarNames"/.test(dTag), true, '★ 抽屉的 capture-vars 收的是 globalCaptureVarNames（全局级）')
  eq(/:capture-vars="captureVarNames"/.test(dTag), false, '★ 抽屉不再收接口级名单（那会让 global 名单为空/错位）')
  eq(/:interface-capture-vars="captureVarNames"/.test(dTag), true, '★ 抽屉同时收接口级名单（Task 7 的 sample_vars.interface 用）')

  // 锚在**行首缩进**上，不能只测 `interfaceCaptureVars?: string[]` 这个子串：
  // 把整行注释掉（`// interfaceCaptureVars?: string[]`）时子串仍在，断言会恒真
  // —— 这正是"形状守卫跟着实现烂掉"的经典形态，2026-10-14 变异 M18 实测抓到过。
  eq(
    /^  interfaceCaptureVars\?: string\[\]$/m.test(drawer),
    true,
    '★ AiAssistDrawer 声明了 interfaceCaptureVars prop（Task 7 契约，注释掉/删掉都会红）',
  )
  // 名单语义必须与 payload / 文案同口径：任一处漂了，用户填的值就发到另一个命名空间。
  // 下面几条要一起看：双键发出去了、两份状态是分开的、两个输入区各吃自己的名单。
  eq(
    /sample_vars: \{ interface: ifaceSampleVars\.value, global: globalSampleVars\.value \}/.test(drawer),
    true,
    '★ 抽屉发 sample_vars 双键（interface + global 各一份）',
  )
  eq(/const sampleVars = ref</.test(drawer), false, '★ 不再有扁平单份 sampleVars（同名跨 scope 会共用一个键）')
  eq(
    /v-for="v in interfaceCaptureVars" :key="v" v-model="ifaceSampleVars\[v\]"/.test(drawer),
    true,
    '★ 接口区输入框吃 interfaceCaptureVars 名单、写 ifaceSampleVars',
  )
  eq(
    /if \(item\.scope !== query\.scope\) continue/.test(drawer),
    true,
    '★ 预填只收本命名空间的行（同名跨 scope 不许互相串味——服务端已按 scope 过滤，这是第二道）',
  )
  eq(/t\('aiAssist\.globalVarsLabel'\)/.test(drawer), true, '★ 全局区块标题取目录键 aiAssist.globalVarsLabel')
  eq(/globalVarsLabel:[^\n]*vars\.global\.变量名/.test(aiCatalog), true, '★ 该文案写着 vars.global.变量名，与 payload 同口径')
  eq(/t\('aiAssist\.ifaceVarsLabel'\)/.test(drawer), true, '★ 接口区块标题取目录键 aiAssist.ifaceVarsLabel')
  eq(/ifaceVarsLabel:[^\n]*vars\.interface\.变量名/.test(aiCatalog), true, '★ 该文案写着 vars.interface.变量名，与 payload 同口径')
  // apiId：接口级样例值要按「当前接口」取 —— 契约位与父组件绑定都得在
  eq(/^  apiId\?: number \| null$/m.test(drawer), true, '★ AiAssistDrawer 声明了 apiId prop（接口级样例值的取数维度）')
  eq(/:api-id="props\.modelValue\?\.api_id"/.test(dTag), true, '★ ExampleEditor 把当前接口 id 透传给抽屉')

  // ---- 接口区的 v-if 门控（2026-10-14 复审 P2：原先无人守）------------------
  // 原先只钉了 `v-for` 那一行。把 `v-if` 变异成 `false`（整块永不渲染）或
  // `captureVars.length`（吃**全局**名单当门控：一个只捕获接口级变量的操作
  // captureVars 为空 → 接口区整块不渲染，用户根本没法填接口级样例值）都不红。
  // 判据必须**同时**锚住 `v-if` 的取值与它所在的 el-form-item（锚在 `v-for`
  // 那一行上会恒真——那一行的名单本来就是 interfaceCaptureVars）。
  eq(
    /v-if="interfaceCaptureVars\.length"[^>]*:label="t\('aiAssist\.ifaceVarsLabel'\)"/.test(drawer),
    true,
    '★ 接口区 el-form-item 的 v-if 吃 interfaceCaptureVars.length（变 false / 换 captureVars 都红）',
  )
  eq(
    /v-if="captureVars\.length"[^>]*:label="t\('aiAssist\.globalVarsLabel'\)"/.test(drawer),
    true,
    '★ 全局区 el-form-item 的 v-if 吃 captureVars.length（同理，按命名空间各吃各的名单）',
  )

  // ---- 预填的两条取数（2026-10-14 一期返工：接口组不再留空）-----------------
  // 只发一次 global 请求时，正确的 `${vars.interface.x}` 在 AI 的本地试运行里
  // 恒为「变量未定义」，AI 于是把它"修"成 global —— 这是本 task 修的 P0 的前端半边。
  eq(
    /\{ scope: 'global' \}, seq\)/.test(drawer),
    true,
    '★ 预填的全局组带 scope=global（缺了它后端按 global 处理，但守卫要钉住它显式声明）',
  )
  eq(
    /\{ scope: 'interface', apiId: props\.apiId \}/.test(drawer),
    true,
    '★ 预填的接口组带 scope=interface + 当前 apiId（按当前接口取数，不当全局硬匹配）',
  )

  // ---- 传输层：`api/bank.ts::listVariables` 真的把 scope / api_id 发出去了吗 ----
  // 抽屉那两条查询只是**声明**；不落到 params 上就是一次普通的全量拉取，用户
  // 会看到"接口级样例值怎么填都不对"，而请求里一个 400/空列表都不出现。
  // 三条一起看：类型收得下、scope 透传、api_id **只在 interface 时**发
  //（后端对「非 interface 却带 api_id」是 400，发了就是把筛选栏用坏）。
  eq(
    /scope\?: 'global' \| 'interface'/.test(bankApi),
    true,
    '★ VariableListQuery 声明了 scope（只有 global/interface 两个值）',
  )
  eq(
    /apiId\?: number/.test(bankApi),
    true,
    '★ VariableListQuery 声明了 apiId',
  )
  eq(
    /scope: scope \|\| undefined,/.test(bankApi),
    true,
    '★ listVariables 把 scope 透传进 params（漏了 = 后端按 global 返回，接口组永远预填不到）',
  )
  eq(
    /api_id: scope === 'interface' \? \(apiId \?\? undefined\) : undefined,/.test(bankApi),
    true,
    '★ listVariables 只在 scope=interface 时发 api_id（无条件发会被后端 400）',
  )
}

if (fails) {
  console.error(`\ntpl-vars-completion-wiring：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-vars-completion-wiring：${checks} 条断言）`)
