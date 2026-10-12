// provider 单例 + 项目切换语义的**行为**测试。
//
// 为什么值得一个文件：Task 5 修的两条 Important 都是「改坏了不会立刻红、
// 但功能静默失效」的事，而且都只在浏览器里才看得见——
//   1) `<script setup>` 的顶层绑定是 per-instance 的，注册守卫写在那儿等于
//      没有守卫：放大抽屉（destroy-on-close）每开一次就多注册一个 provider，
//      每条补全项重复一遍；已卸载实例的闭包还会继续报它那个项目的变量名。
//   2) 项目切换只失效 bankVarNames 的缓存、不清 provider 实际读的 bankVars 槽，
//      且无请求序号保护——旧项目的变量名在切换后仍可被联想，快速连切时
//      晚发先至的响应还会把槽长期停在错误项目上。
//
// 两者都能在 node 里直接验：tplCompletionProvider.ts 不静态依赖 @/api/*
// （函数清单由 deps 注入），只 import type monaco，所以能用**假 monaco** 抓到
// 真注册进去的 provider，再用**假 fetcher** 控制请求时序。这比读源码猜结构强：
// 断言直接压在「注册了几次」「此刻 provider 会返回谁」上。
//
// 跑法：cd frontend && node --experimental-strip-types \
//         --import ./scripts/register-guard-hook.mjs \
//         scripts/tpl-completion-provider.test.mts
import {
  registerTplCompletion,
  setCompletionProject,
  refreshCompletionVars,
  disposeTplCompletion,
} from '../src/utils/tplCompletionProvider.ts'
import { setBankVarFetcher, invalidateBankVars } from '../src/utils/bankVarNames.ts'
import type { BankVarMeta } from '../src/utils/tplCompletion.ts'

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  const a = JSON.stringify(actual)
  const b = JSON.stringify(expected)
  if (a !== b) {
    fails++
    console.error(`✗ ${label}\n    期望 ${b}\n    实得 ${a}`)
  }
}

// ---------------------------------------------------------------------------
// 假 monaco：只实现 provider 注册与 Range，够 provider 跑起来
// ---------------------------------------------------------------------------
const KIND = {
  Method: 0, Function: 1, Constructor: 2, Field: 3, Variable: 4, Class: 5,
  Struct: 6, Interface: 7, Module: 8, Property: 9, Event: 10, Operator: 11,
  Unit: 12, Value: 13, Constant: 14, Enum: 15, EnumMember: 16, Keyword: 17,
  Text: 18, Color: 19, File: 20, Reference: 21, Customcolor: 22, Folder: 23,
  TypeParameter: 24, User: 25, Issue: 26, Snippet: 27,
}
class FakeRange {
  startLineNumber: number; startColumn: number; endLineNumber: number; endColumn: number
  constructor(sl: number, sc: number, el: number, ec: number) {
    this.startLineNumber = sl; this.startColumn = sc
    this.endLineNumber = el; this.endColumn = ec
  }
}
function makeMonaco() {
  const completion: { lang: string; provider: any }[] = []
  const hover: { lang: string; provider: any }[] = []
  const monaco: any = {
    languages: {
      CompletionItemKind: KIND,
      CompletionItemInsertTextRule: { InsertAsSnippet: 4 },
      registerCompletionItemProvider(lang: string, provider: any) {
        completion.push({ lang, provider })
        return { dispose() {} }
      },
      registerHoverProvider(lang: string, provider: any) {
        hover.push({ lang, provider })
        return { dispose() {} }
      },
    },
    Range: FakeRange,
  }
  return { monaco, completion, hover }
}

/** 假 model/position：line 即整行文本，光标落在行尾 */
function at(line: string) {
  return {
    model: {
      getLineContent: () => line,
      getWordUntilPosition: () => ({ startColumn: line.length, endColumn: line.length + 1, word: '' }),
      getWordAtPosition: () => null,
    },
    position: { lineNumber: 1, column: line.length + 1 },
  }
}
/** 直接问 provider：这一行文本、光标在行尾时，它会返回什么 */
async function ask(provider: any, line: string) {
  const { model, position } = at(line)
  return provider.provideCompletionItems(model, position)
}
const labels = (r: any) => (r?.suggestions ?? []).map((s: any) => s.label)
/** 让在飞的请求落地（微任务 + 一个宏任务，足够 async fetcher 跑完） */
const settle = () => new Promise((r) => setTimeout(r, 0))

const DEPS = { loadFunctions: async () => [] }

// ===========================================================================
// Important 1：provider 必须全局只有一个，且数据只来自「当前项目」
// ===========================================================================
{
  disposeTplCompletion()
  invalidateBankVars()
  const { monaco, completion, hover } = makeMonaco()

  // 模拟：卡内编辑器挂载 + 放大抽屉开 3 次（每次都是新实例 → 各调一次注册）
  for (let i = 0; i < 4; i++) registerTplCompletion(monaco, DEPS)
  eq(completion.length, 1, '注册 4 次只落地 1 个 completion provider（per-instance 守卫下这里是 4）')
  eq(hover.length, 1, 'hover provider 同样只有一个')

  // 数据只认当前项目：先给 93 喂一份，切到 81 后不得再报 93 的名字
  setBankVarFetcher(async (pid: number) => [
    { name: `var_of_${pid}`, description: null, source: '手动' },
  ])
  setCompletionProject(93)
  await settle()
  eq(labels(await ask(completion[0].provider, '${vars.global.')), ['var_of_93'], '项目 93：列出 93 的变量')

  setCompletionProject(81)
  // 同步读：81 的请求还没 resolve，但 93 的名字必须已经不见了（Important 2 的前半）
  eq(labels(await ask(completion[0].provider, '${vars.global.')), [], '切到 81 后、新请求 resolve 前：不报 93 的变量名')
  await settle()
  eq(labels(await ask(completion[0].provider, '${vars.global.')), ['var_of_81'], '81 的响应落地后：列 81 的变量')
  setBankVarFetcher(null)
}

// ===========================================================================
// Important 2：过期响应必须被序号丢弃（晚发先至不能把槽停在错误项目上）
// ===========================================================================
{
  disposeTplCompletion()
  invalidateBankVars()
  const { monaco, completion } = makeMonaco()
  registerTplCompletion(monaco, DEPS)

  // 两个项目的响应都由我们手动放行，用来造「晚发先至」
  const release: Record<number, (v: BankVarMeta[]) => void> = {}
  setBankVarFetcher(
    (pid: number) =>
      new Promise((resolve) => {
        release[pid] = resolve as (v: BankVarMeta[]) => void
      }),
  )
  const p = completion[0].provider

  // --- 情形 A：连切三地，只有最后一次切换的响应能落地 ---
  setCompletionProject(93) // 请求在飞（seq=1）
  setCompletionProject(81) // 请求在飞（seq=2）
  setCompletionProject(77) // 请求在飞（seq=3）
  release[81]([{ name: 'v81', description: null, source: '手动' }])
  await settle()
  eq(labels(await ask(p, '${vars.global.')), [], '中间那次切换（81）的响应迟到 → 丢弃，列表仍空')
  release[93]([{ name: 'v93', description: null, source: '手动' }])
  await settle()
  eq(labels(await ask(p, '${vars.global.')), [], '最早那次切换（93）的响应更迟到 → 同样丢弃')
  release[77]([{ name: 'v77', description: null, source: '手动' }])
  await settle()
  eq(labels(await ask(p, '${vars.global.')), ['v77'], '最后一次切换（77）的响应 → 落地')

  // --- 情形 B：新响应已落地后，旧响应才到 ---
  release[93] = release[81] = undefined as any
  setCompletionProject(93) // seq=4，在飞
  setCompletionProject(81) // seq=5，在飞
  release[81]([{ name: 'v81b', description: null, source: '手动' }])
  await settle()
  eq(labels(await ask(p, '${vars.global.')), ['v81b'], '较新的一次（81）先落地 → 生效')
  release[93]([{ name: 'v93b', description: null, source: '手动' }]) // 迟到的 93
  await settle()
  eq(labels(await ask(p, '${vars.global.')), ['v81b'], '迟到的 93 被序号丢弃：不会把槽改回 93')

  setBankVarFetcher(null)
}

// ===========================================================================
// 回归：分支判定 / 区间 / 守卫 / request. 分支不受重构影响
// ===========================================================================
{
  disposeTplCompletion()
  invalidateBankVars()
  const { monaco, completion } = makeMonaco()
  registerTplCompletion(monaco, DEPS)
  const p = completion[0].provider
  // ⚠️ auth_token 刻意带 value：下面「种子里不出现 value」那条要承重，
  //    夹具里就得**有** value 可漏（否则该断言恒绿，等于没守）。
  setBankVarFetcher(async () => [
    { name: 't5_alpha_token', description: '验收用主 token', source: '手动', value: 'sk-live-abc' } as BankVarMeta,
    { name: 't5_beta_id', description: null, source: '自动写入' },
  ])
  setCompletionProject(93)
  await settle()

  // namespace 级
  eq(labels(await ask(p, '${vars')), ['global'], '${vars → global')
  eq(labels(await ask(p, '${vars.')), ['global'], '${vars. → global')
  eq(labels(await ask(p, '${vars.g')), ['global'], '${vars.g → global')
  eq(labels(await ask(p, '${vars.global')), ['global'], '${vars.global → global')

  // members 级：全量 + 排序（手动的排前面）
  const all = await ask(p, '${vars.global.')
  eq(labels(all), ['t5_alpha_token', 't5_beta_id'], '${vars.global. → 全部变量，手动在前')
  eq(all.suggestions[0].detail, '验收用主 token', '有 description → 用作 detail')
  eq(all.suggestions[1].detail, '全局变量（来自接口写回）', '无 description + 自动写入 → 标注来源')
  eq(all.suggestions.every((s: any) => s.kind === KIND.Variable), true, 'kind 映射成 monaco 的 Variable')
  eq(
    JSON.stringify(all.suggestions).includes('sk-live'),
    false,
    '种子里不出现 value（夹具带 sk-live-abc，这条真承重）',
  )

  // 前缀收窄
  eq(labels(await ask(p, '${vars.global.t5_a')), ['t5_alpha_token'], '前缀收窄')
  eq(labels(await ask(p, '${vars.global.beta')), [], '非前缀子串 → 空（startsWith 口径）')

  // 区间：只覆盖 typed 那段（默认取词口径按点断词，会把 vars.global.au 切成 au）
  // `${vars.global.t5_a` 共 18 字符，光标在第 19 列，typed='t5_a' 占 15..19 列
  const narrowed = await ask(p, '${vars.global.t5_a')
  eq(
    narrowed.suggestions[0].range,
    { startLineNumber: 1, startColumn: 15, endLineNumber: 1, endColumn: 19 },
    "typed='t5_a' → 区间覆盖 15..19（${vars.global. 之后那 4 个字符）",
  )
  const nsRange = (await ask(p, '${vars.')).suggestions[0].range
  eq(
    nsRange,
    { startLineNumber: 1, startColumn: 8, endLineNumber: 1, endColumn: 8 },
    "typed='' → 零宽区间（纯插入）",
  )
  const rootInsert = (await ask(p, '${vars')).suggestions[0]
  eq(rootInsert.insertText, '.global', "token='vars' → insertText 必须自带点（否则插成 varsglobal）")

  // ${...} 守卫：不在占位符内不补
  eq((await ask(p, 'plain text')).suggestions, [], '非占位符 → 空')
  eq((await ask(p, '${vars.global.} x')).suggestions, [], '占位符已闭合 → 空')

  // request. 分支回归
  const req = await ask(p, '${request.')
  eq(labels(req).sort().join(','), 'body,client_ip,headers,method,path,path_params,query', '${request. 仍给 7 个属性')
  eq(req.incomplete, true, 'request 分支也标 incomplete（monaco 才会重新问 provider）')

  setBankVarFetcher(null)
}

// ===========================================================================
// projectId 为 0：不发请求，槽清空
// ===========================================================================
{
  disposeTplCompletion()
  invalidateBankVars()
  const { monaco, completion } = makeMonaco()
  registerTplCompletion(monaco, DEPS)
  let called = false
  setBankVarFetcher(async () => {
    called = true
    return [{ name: 'should_not_appear', description: null, source: '手动' }]
  })
  setCompletionProject(93)
  await settle()
  eq(called, true, '有项目 id 时会发请求')
  setCompletionProject(0)
  await settle()
  eq(labels(await ask(completion[0].provider, '${vars.global.')), [], 'projectId=0 → 不联想任何变量名')
  setBankVarFetcher(null)
  disposeTplCompletion()
}

if (fails) {
  console.error(`\ntpl-completion-provider：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-completion-provider：${checks} 条断言）`)
