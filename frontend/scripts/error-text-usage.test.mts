/**
 * 错误文案链路守卫（P3 收口之后新增，2026-10-29）。
 *
 * 要拦的是什么：`utils/errorText.ts` 是错误文案的**唯一真源**（message_key →
 * message → detail → 传输层 → 兜底）。任何人新写一处
 * `e?.response?.data?.message || t(...)`，就等于把 `message_key` 这条链绕过去：
 * 英文界面会显示中文 message，而 `error-key-coverage` / `locales-parity` 全绿
 * —— 它们只检查目录与生成物，看不见调用点。
 *
 * 本轮实测过这个洞有多大：P3 修完 `userFacingErrorText` 之后，
 * `src/` 里仍有 21 处直接读 `data.message`，其中 10 处是文案渲染。
 *
 * 判据（按**语义**分两类，不是一刀切）：
 *   1. 出现在 `catch` / 错误处理路径上的 `response?.data?.message` → 必须走真源；
 *   2. 布尔判定（如 `data.detail.includes('key_id')`）与非 axios 的 `data`
 *      （如登录响应的 body）不算违规，但必须显式登记在 ALLOW 里。
 * ALLOW 条目按 `文件:行号` 钉死：行号会漂，所以每条都写「这里为什么可以」；
 * 指向的代码消失时守卫变红，逼人回来删条目（而不是留着腐烂）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/error-text-usage.test.mts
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
const SRC = join(ROOT, 'src')

/** 有意不改的少数几处：每条写清理由。键 = `文件:行号`（行号会参与匹配）。 */
const ALLOW: Record<string, string> = {
  // 登录页：data 来自**登录响应体**（不是 axios error.response），且这一行是
  // `userFacingErrorText(err) || data?.message` 的兜底尾 —— 真源已经先跑过了。
  'src/views/LoginView.vue:249': '真源之后的二次兜底，非绕过',
  // 这两个是「读错误体里的字段做布尔判定」，不渲染给用户：
  'src/api/assetImage.ts:24': '注释里解释 data.message 恒为 undefined',
  'src/utils/assetLibrary.ts:1126': 'docstring 说明取值链',
  // 并行会话正在改的文件（2026-10-29）：本条守卫不认领，等人落地后自行摘掉。
  'src/components/workbench/ExampleEditor.vue:1367': '并行会话修改中',
  'src/components/workbench/ExampleEditor.vue:2616': '并行会话修改中',
  'src/components/workbench/FunctionLibrary.vue:339': '并行会话修改中',
  'src/components/workbench/DirectoryTree.vue:879': '并行会话修改中',
}

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) walk(p, out)
    else if (/\.(ts|vue|mts)$/.test(name) && !name.endsWith('.d.ts')) out.push(p)
  }
  return out
}

/* 形态：`response?.data?.message` / `response.data.message` / `data?.message` / `data.message`。
   故意**不**匹配 `data.messages`（那是正常业务字段）。 */
const RAW_RE = /(?:response\??\.data\??\.message|(?:^|[^\w.])data\??\.message)(?!\w)/g

const hits: string[] = []
for (const abs of walk(SRC).sort()) {
  const file = relative(ROOT, abs).split(sep).join('/')
  if (file === 'src/utils/errorText.ts') continue      // 真源本体
  if (file.startsWith('src/locales/')) continue        // 目录是数据不是代码
  readFileSync(abs, 'utf8').split('\n').forEach((line, i) => {
    if (!RAW_RE.test(line)) return
    RAW_RE.lastIndex = 0
    const key = `${file}:${i + 1}`
    // 注释行/docstring 不算调用点（但它们若在 ALLOW 里也照样校验存在性）
    if (/^\s*(\/\/|\*|\/\*)/.test(line)) return
    if (!(key in ALLOW)) hits.push(`${key}  ${line.trim().slice(0, 80)}`)
  })
}

yes(hits.length === 0, `没有绕过真源的错误文案取值（${hits.length} 处）`,
  hits.join('\n    '))

/* ALLOW 里的条目必须真的还在文件里：否则就是腐烂的豁免。 */
const stale: string[] = []
for (const [key, why] of Object.entries(ALLOW)) {
  const [file, lineNo] = key.split(':')
  const abs = join(ROOT, file)
  let ok = false
  try {
    const line = readFileSync(abs, 'utf8').split('\n')[Number(lineNo) - 1] ?? ''
    ok = RAW_RE.test(line); RAW_RE.lastIndex = 0
  } catch { /* 文件没了 */ }
  if (!ok) stale.push(`${key}（${why}）`)
}
yes(stale.length === 0, `allowlist ${Object.keys(ALLOW).length} 条都还有效（${stale.length} 条腐烂）`,
  stale.join('\n    '))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
