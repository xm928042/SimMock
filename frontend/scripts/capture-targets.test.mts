// captureTargets：拖选目标判定 + 整段正文求值 + 「应用」测试闸（规格 §5.1/§5.2/§5.4）
//
// 这三条都是**纯函数**：组件只做编排，判定与求值全在这里，所以
// 「只填正则」这条新路的每一条分支都能在 node 上钉住（CI 挂不了真组件，
// 见规格 §9 第 ④ 条 —— 组件层另有一道 vite SSR 的真组件差分测试）。
import {
  dragTarget, canonicalTextFromSource, matchDocument, applyGateOpen,
  type DragTargetKind,
} from '../src/utils/captureTargets.ts'
import { synthRegexFromSelection } from '../src/utils/pickRule.ts'

let fails = 0
let checks = 0
function ok(label: string) { checks++; console.log(`✓ ${label}`) }
function bad(label: string, detail = '') { checks++; fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) bad(label, `实际 ${a}\n    期望 ${e}`)
  else ok(label)
}
function kindOf(r: Parameters<typeof dragTarget>[0], opts?: Parameters<typeof dragTarget>[1]): DragTargetKind {
  return dragTarget(r, opts).kind
}

// ============================================================================
// dragTarget：框选范围由「本行有没有 path」决定（规格 §5.1）
//
//   有 path            → 正则跑在**那个值**上 → 只能框在值内（既有约束，一个字不改）
//   无 path、有 regex  → 正则跑在**整段 T** 上 → 任意范围（含跨行）
//   两者都空           → 还不构成「只填正则的行」→ 沿用既有值内推导
// ============================================================================
eq(kindOf({ path: '$.rows[0].token', regex: '' }), 'value', '有 path → 目标是对值，范围限值内')
eq(kindOf({ path: '', regex: 'x' }), 'document', '无 path 有 regex → 目标是整段 T，范围不限')
eq(kindOf({ path: '', regex: '' }), 'none', '两者都空 → 不是只填正则的行')
// 空白串与 null 都算「没填」（后端判据是 strip() 后非空，前端必须同口径，
// 否则界面上看着像只填正则、落库却是带空 path 的规则）
eq(kindOf({ path: '   ', regex: 'x' }), 'document', 'path 是空白串 → 仍算无 path')
eq(kindOf({ path: null, regex: 'x' }), 'document', 'path 是 null（后端只填正则的存量形态）→ 算无 path')
eq(kindOf({ path: undefined, regex: undefined }), 'none', '两个字段都没有 → none')
eq(kindOf(null), 'none', 'null 规则 → none（不炸）')
eq(kindOf(undefined), 'none', 'undefined 规则 → none（不炸）')
// 有 path 时 regex 有没有都不影响目标 —— path 才是决定性的那个
eq(kindOf({ path: '$.a', regex: 'Bearer\\s+(\\S+)' }), 'value', 'path + 正则（有值的既有模式）→ 仍是 value')
eq(kindOf({ path: '$.body', regex: '' }), 'value', 'path=$.body（纯文本虚拟叶子）→ value')
// 点过「＋正则」= 这一行被声明成「只填正则的行」：空 path + 正则框已露出
eq(kindOf({ path: '', regex: '' }, { regexRevealed: true }), 'document',
   '空 path + 正则框已露出 → document（意图在行里看得见，规格 §5.1）')
eq(kindOf({ path: '$.a' }, { regexRevealed: true }), 'value', '有 path 时点开正则框不改变目标')
// 返回值就是 {kind} 这一个键（判据写死在一处，别在调用方各判各的）
eq(Object.keys(dragTarget({ path: '', regex: 'x' })).sort(), ['kind'], '返回值只有 kind 一个键')

// ============================================================================
// canonicalTextFromSource：预览那段文字的零缩进规范文本 T（规格 §3.1）
//
// 界面上给的是 2 空格缩进的 JSON（stepTestFormat.buildStepTestResult），
// 而正则将来跑的是零缩进的 T —— 直接拿缩进版去校验会**假阴性**
// （跨行选区在缩进版上必然匹配不上）。JSON.stringify(v, null, 0) 的版式
// 逐字等于后端 canonical_text（每项一行、`": "`、行尾 `,`、无前导缩进、
// 空容器写作 {} / []），数字与字符串转义由 JS 自己保证。
// ============================================================================
{
  const doc = { rows: [{ user_id: 19 }], meta: {}, arr: [], row_count: 1 }
  const T = canonicalTextFromSource(JSON.stringify(doc, null, 2))
  eq(T, '{\n"rows": [\n{\n"user_id": 19\n}\n],\n"meta": {},\n"arr": [],\n"row_count": 1\n}',
     '2 空格缩进版 → 零缩进规范文本 T')
  eq(canonicalTextFromSource(JSON.stringify(doc, null, 0)), T, '零缩进输入是 T 的不动点（幂等）')
  eq(canonicalTextFromSource('{\n"a": 1\n}\n'), '{\n"a": 1\n}', '输入本来就带尾换行 → T 不带')
  // 数字必须是 JS 的 String(v) 语义（后端为此专门实现了 ECMA-262 格式化）
  eq(canonicalTextFromSource('{"a":1.0,"b":-0.0,"c":1e-7,"d":1e16,"e":1e-5}'),
     '{\n"a": 1,\n"b": 0,\n"c": 1e-7,\n"d": 10000000000000000,\n"e": 0.00001\n}',
     '6 类数字分歧里前端这一侧逐字对齐 JS（1.0→1 / -0.0→0 / 1e-7 / 1e16 / 1e-5）')
  // 非 JSON（纯文本正文 / 退化 pre）→ null：宁可不给，也不给一个对不上的 T
  eq(canonicalTextFromSource('Bearer eyJabc'), null, '非 JSON 正文 → null（不给推导入口）')
  eq(canonicalTextFromSource('{not json'), null, '非法 JSON → null')
  eq(canonicalTextFromSource(''), null, '空正文 → null')
  eq(canonicalTextFromSource('   '), null, '纯空白 → null')
  // 非 ASCII 不转义（与后端 ensure_ascii=False 一致）
  eq(canonicalTextFromSource('{"k":"中文🙂"}'), '{\n"k": "中文🙂"\n}', '中文/emoji 不转义')
  // 非有限值：树与后端都刻意渲染 `1e400`（规格 §9 第 ① 条），前端必须同口径 ——
  // 渲染成 `null` 会让含它的选区在 T 上匹配不上，明明是同一段文字
  eq(canonicalTextFromSource('{"a":1e400,"b":-1e400}'), '{\n"a": 1e400,\n"b": -1e400\n}',
     '非有限值渲染成 1e400（与树、后端逐字一致，不是 null）')
  eq(canonicalTextFromSource('{"a":1e400}').includes('1e400'), true, '含非有限值的选区仍是 T 的子串')
}

// ============================================================================
// matchDocument：只填正则 → 在 T 上 finditer 全取（与后端 apply_capture_regex_document 同语义）
// ============================================================================
{
  const T = '{\n"rows": [\n{\n"username": "viewer1"\n},\n{\n"username": "viewer2"\n}\n],\n"row_count": 2\n}'
  const r = synthRegexFromSelection('"username": "viewer1"')
  const hit = matchDocument(T, r.regex)
  eq(hit.ok, true, '锚键正则在 T 上求值成功')
  eq(hit.ok && hit.values, ['viewer1', 'viewer2'], '多命中 → 全取（列表语义，与后端一致）')
  // 0 命中：不是错误，是「这条正则抓不到东西」
  const zero = matchDocument(T, '"nope"\\s*:\\s*"([^"]*)"')
  eq(zero.ok && zero.values, [], '0 命中 → 空数组（ok 仍为 true，后端也是 0 命中不是报错）')
  // 无捕获组 → 取整个匹配（后端 m.group(1) if groups else group(0)）
  const noGroup = matchDocument('{\n"a": 1\n}', '1')
  eq(noGroup.ok && noGroup.values, ['1'], '无捕获组 → 取 group(0)')
  // 语法错：给中文话术，绝不把 JS 引擎原文抛给界面
  const bad1 = matchDocument(T, '([未闭合')
  eq(bad1.ok, false, '语法错 → ok=false')
  eq(bad1.ok === false && /正则/.test(bad1.reason), true, '语法错文案点名「正则」')
  eq(bad1.ok === false && /括号|量词/.test(bad1.reason), true, '语法错文案给可执行的下一步')
  eq(bad1.ok === false && /SyntaxError|Invalid regular expression/.test(bad1.reason), false,
     '文案里不出现引擎原文 / 英文异常类名（规格 §11）')
  // 空模式 / 空文本：不炸，且语义说清
  eq(matchDocument(T, '').ok, false, '空模式 → ok=false（而不是匹配一切的 ()）')
  eq(matchDocument('', '1').ok && matchDocument('', '1').values, [], '空文本 → 0 命中')
  // 跨行选区合成出的字面量必须能在 T 上命中（整条链的闭环）
  const sel = '"row_count": 2'
  eq(matchDocument(T, synthRegexFromSelection(sel).regex).ok
     && matchDocument(T, synthRegexFromSelection(sel).regex).values, ['2'], '单行键值选区 → 命中 1 个')
  const T2 = '{\n"a": 1,\n"b": 2\n}'
  eq(matchDocument(T2, synthRegexFromSelection('"a": 1,\n"b": 2').regex).ok
     && matchDocument(T2, synthRegexFromSelection('"a": 1,\n"b": 2').regex).values, ['"a": 1,\n"b": 2'],
     '跨行选区 → 在 T 上命中整段（零缩进恒等映射的收益）')
  // 缩进版上匹配不上 → 这正是必须先归一到 T 的原因
  eq(matchDocument(JSON.stringify(JSON.parse(T2), null, 2), synthRegexFromSelection('"a": 1,\n"b": 2').regex).values, [],
     '缩进版上跨行选区零命中（所以测试必须跑在 T 上，不是界面上那段缩进文本）')
}

// ============================================================================
// applyGateOpen：「应用」在测试跑过之前禁用（规格 §5.4，不可绕过的闸）
// ============================================================================
eq(applyGateOpen({ tested: false, ok: false }), false, '没测过 → 不许应用')
eq(applyGateOpen({ tested: false, ok: true }), false, '没测过就算 ok=true 也不许应用（ok 不能顶替 tested）')
eq(applyGateOpen({ tested: true, ok: false }), false, '测过但没命中 → 不许应用')
eq(applyGateOpen({ tested: true, ok: true }), true, '测过且命中 → 放行')
// 判据必须**同时**看两个字段：任一被去掉都放行 = 闸门失效
{
  const g = { tested: true, ok: true }
  eq(applyGateOpen(g), applyGateOpen({ tested: true, ok: true }), '判据可复算（纯函数）')
  eq(Object.keys(g).sort(), ['ok', 'tested'], '闸门状态就两个字段，别加第三个来稀释判据')
}

if (fails) { console.error(`\ncapture-targets：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（capture-targets：${checks} 条断言）`)
