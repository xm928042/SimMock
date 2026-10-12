// vars. 家族补全的纯逻辑。判据全是字符串运算，抽出来才能在没有 jsdom /
// 没有 monaco 的 node 里守住（本仓 scripts/*.test.mts 的既有打法）。
//
// 跑法：cd frontend && node --experimental-strip-types scripts/tpl-completion.test.mts
// 预期末行「全部通过（tpl-completion：N 条断言）」，退出码 0。
//
// ============================ 断言清单 ============================
//   matchVarsPrefix         18 条（root / namespace / members / 让路）
//   buildVarsNamespaceSeeds 10 条（5 次 one()，每次含一条「只提示一项」；
//                              含 token==='vars' 必须补点的陷阱）
//   buildGlobalVarSeeds     16 条（过滤 / 说明回退 / sortText 分组 / value 不出现）
//   typedReplaceRange        5 条（区间算术，含 1-based 列边界）
//   合计 49 条（brief 里写的 48 是修订前的旧数，以末行实测为准）
// =================================================================
import {
  matchVarsPrefix,
  buildVarsNamespaceSeeds,
  buildGlobalVarSeeds,
  typedReplaceRange,
  GLOBAL_VAR_PREFIX,
  type BankVarMeta,
} from '../src/utils/tplCompletion.ts'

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

// ---- matchVarsPrefix：分支判定 ----
{
  const m = (s: string) => matchVarsPrefix(s)
  // root / namespace 级：还在打命名空间
  eq(m('vars'), { level: 'namespace', typed: '' }, "'vars' → namespace")
  eq(m('vars.'), { level: 'namespace', typed: '' }, "'vars.' → namespace")
  eq(m('vars.g'), { level: 'namespace', typed: 'g' }, "'vars.g' → namespace typed=g")
  eq(m('vars.gl'), { level: 'namespace', typed: 'gl' }, "'vars.gl' → namespace")
  eq(m('vars.global'), { level: 'namespace', typed: 'global' }, "'vars.global'（无点）→ 仍是 namespace")
  eq(m('vars.globalX'), { level: 'namespace', typed: 'globalX' }, "'vars.globalX' → namespace")
  // members 级：该列变量名了
  eq(m('vars.global.'), { level: 'members', typed: '' }, "'vars.global.' → members 空 typed")
  eq(m('vars.global.a'), { level: 'members', typed: 'a' }, "'vars.global.a' → members typed=a")
  eq(m('vars.global.auth_to'), { level: 'members', typed: 'auth_to' }, "部分变量名 → members")
  // 让路：不是 vars 家族 / 标识符已断
  eq(m('myvars.global.'), null, "'myvars.' 不是 vars 家族")
  eq(m('varsx.global.'), null, "'varsx' 不是 vars 家族")
  eq(m('request.vars'), null, "表达式中间的不算")
  eq(m('vars.global.au '), null, "typed 含空格 → 表达式已往下走，让路")
  eq(m('vars.global.au + 1'), null, "含运算符 → 让路")
  eq(m('vars.global.au"'), null, "含引号 → 让路")
  eq(m(''), null, "空串 → null")
  // 末尾 token 语义：与既有 request. 分支一致（TemplateEditor.vue:297 取末尾词）
  eq(m('x + vars.global.au'), { level: 'members', typed: 'au' }, "表达式末尾的 vars.global.au 仍命中")
  eq(m('json_parse(b).vars'), null, "函数调用链尾部的 vars 不是命名空间")
}

// ---- buildVarsNamespaceSeeds：含「token==='vars' 必须补点」的陷阱 ----
{
  const one = (token: string) => {
    const s = buildVarsNamespaceSeeds(token)
    eq(s.length, 1, `token=${token} 只提示一项`)
    return s[0]
  }
  // 陷阱：token 正好是 'vars'（还没打点）时，插进去必须自带点，
  // 否则会得到 'varsglobal' 这种坏串
  eq(one('vars').insertText, '.global', "token='vars' → insertText 必须补点")
  eq(one('vars.').insertText, 'global', "token='vars.' → 不补点")
  eq(one('vars.g').insertText, 'global', "token='vars.g' → 不补点（g 会被区间替换掉）")
  eq(one('vars.').label, 'global', "label 是 global")
  eq(one('vars.g').filterText, 'global', "filterText 锚在全名上")
}

// ---- buildGlobalVarSeeds ----
{
  // ⚠️ user_id 的 description 必须是 null：下面那条断言「无 description + 自动写入
  // → 标注来源」的**前提就是它没有 description**。若照 brief 初稿写成
  // '当前用户'，这条与 auth_token 那条（有 description → 用作 detail）就互相矛盾：
  // 任何「description 优先」的实现都不可能同时满足两者。（实现侧的口径见
  // buildGlobalVarSeeds 的注释：detail 回退链 description → source。）
  //
  // (b) 类型必须是 `BankVarMeta & { value?: string }` 且 auth_token 真带 value：
  //     「种子里不出现 value」那条（下面 :117）要承重，夹具里就得**有** value
  //     可漏。纯 BankVarMeta 时任何回归写出的 `value: v.value` 都是 undefined，
  //     而 JSON.stringify 会丢掉 undefined 属性 —— 那条断言会恒绿，等于没守。
  const VARS: (BankVarMeta & { value?: string })[] = [
    { name: 'auth_token', description: '登录态 token', source: '手动', value: 'sk-live-abc' },
    { name: 'auth_expired', description: null, source: '手动' },
    { name: 'user_id', description: null, source: '自动写入' },
  ]
  const labels = (typed: string) => buildGlobalVarSeeds(VARS, typed).map((s) => s.label)

  eq(labels(''), ['auth_expired', 'auth_token', 'user_id'], "空 typed → 全量（排序后）")
  eq(labels('auth'), ['auth_expired', 'auth_token'], "前缀过滤")
  eq(labels('auth_t'), ['auth_token'], "更短前缀")
  eq(labels('nope'), [], "无匹配 → 空列表（不是崩）")

  // 排序：手动维护的排在接口写回的前面（写回项是运行时副产品）
  const sorted = buildGlobalVarSeeds(VARS, '')
  eq(sorted[0].sortText?.startsWith('0_'), true, "首位是手动的（sortText 0_ 前缀）")
  eq(sorted[sorted.length - 1].sortText?.startsWith('1_'), true, "末位是自动写入的（1_ 前缀）")

  // detail 回退链：有 description 用它；没有则按 source 给一句话
  const byName = Object.fromEntries(buildGlobalVarSeeds(VARS, '').map((s) => [s.label, s]))
  eq(byName['auth_token'].detail, '登录态 token', "有 description → 用作 detail")
  eq(byName['auth_expired'].detail, '全局变量', "无 description + 手动 → 回退「全局变量」")
  eq(byName['user_id'].detail, '全局变量（来自接口写回）', "无 description + 自动写入 → 标注来源")
  eq(byName['auth_token'].documentation, '登录态 token', "documentation 同步给（hover 也吃它）")
  eq(byName['auth_expired'].documentation, undefined, "无 description 时 documentation 为 undefined")

  // filterText 必须是全名：monaco 默认按光标处单词过滤，而区间只覆盖 typed
  eq(byName['auth_token'].filterText, 'auth_token', "filterText 锚全名，规避前缀过滤空集")
  eq(byName['auth_token'].insertText, 'auth_token', "insertText 是全名（区间只替换 typed 那段）")
  eq(byName['auth_token'].kind, 'Variable', "kind=Variable")

  // 安全：value 永不进种子。夹具刻意带 value: 'sk-live-abc'（见上文 (b)），
  // 这样将来真有人写出 `value: v.value` 这条会红 —— 而不是被 JSON.stringify
  // 丢掉 undefined 后恒绿。（BankVarMeta 本身仍无 value 字段，这是结构性保证；
  // 本断言守的是「有人把 value 接进种子对象」那条路。）
  eq(JSON.stringify(buildGlobalVarSeeds(VARS, '')).includes('sk-'), false, "种子里不出现 value")

  // 常量
  eq(GLOBAL_VAR_PREFIX, 'vars.global.', "前缀常量")
}

// ---- typedReplaceRange：区间算术 ----
{
  // monaco 列是 1-based；光标在第 10 列时，前 3 个字符占 7/8/9 列
  eq(typedReplaceRange(3, 10, 'abc'), { startLineNumber: 3, startColumn: 7, endLineNumber: 3, endColumn: 10 }, "typed='abc' → 替换 7..10")
  eq(typedReplaceRange(3, 10, ''), { startLineNumber: 3, startColumn: 10, endLineNumber: 3, endColumn: 10 }, "空 typed → 零宽区间")
  eq(typedReplaceRange(1, 1, ''), { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 1 }, "行首零宽")
  eq(typedReplaceRange(1, 2, 'a'), { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 2 }, "单字符 → 起点不低于 1")
  // 防御：typed 比列还长（理论上不该发生）时不允许算出 0 或负列
  eq(typedReplaceRange(1, 1, 'abc').startColumn, 1, "越界时起点钳到 1")
}

if (fails) {
  console.error(`\ntpl-completion：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-completion：${checks} 条断言）`)
