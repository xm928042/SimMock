/**
 * SimMock 命名守卫（前端薄壳）。
 *
 * 单一真源是仓库根的 scripts/simmock-naming-audit.py —— 本文件不复制扫描逻辑，
 * 只 spawn 它拿 JSON 报告，断言：报告结构有效、逐文件条目数与 git ls-files 对账、
 * FAIL 文件全部来自已知的改名批次（Task 2~5 逐批归零，最终退出码 0）。
 */
import { spawnSync } from 'node:child_process'
import { execSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const repoRoot = resolve(import.meta.dirname, '../..')
const script = join(repoRoot, 'scripts', 'simmock-naming-audit.py')

const tmp = mkdtempSync(join(tmpdir(), 'simmock-audit-'))
const jsonOut = join(tmp, 'report.json')
const mdOut = join(tmp, 'report.md')

const proc = spawnSync('python3', ['-I', script, '--json', jsonOut, '--markdown', mdOut], {
  cwd: repoRoot,
  encoding: 'utf-8',
})
// 守卫脚本「发现命中」时退出码为 1 —— 这是数据，不是 spawn 失败。
if (proc.status !== 0 && proc.status !== 1) {
  console.error(`audit script exited ${proc.status}`)
  console.error(proc.stderr)
  rmSync(tmp, { recursive: true, force: true })
  process.exit(1)
}

const report = JSON.parse(readFileSync(jsonOut, 'utf-8'))

let failures = 0

// 1. 结构有效：数组 + 每条字段齐全 + status 合法
if (!Array.isArray(report)) {
  console.error('报告不是数组')
  failures++
} else {
  for (const r of report) {
    if (typeof r.path !== 'string' || !Array.isArray(r.hits) || typeof r.status !== 'string') {
      console.error(`字段缺失: ${JSON.stringify(r).slice(0, 120)}`)
      failures++
      break
    }
    if (r.status !== 'PASS' && r.status !== 'FAIL') {
      console.error(`非法 status: ${r.status}`)
      failures++
      break
    }
  }
}

// 2. 条目数与 git ls-files 对账（+ backend/.env 一条）
const managed = execSync('git ls-files', { cwd: repoRoot, encoding: 'utf-8' })
  .split('\n')
  .filter((s) => s.length > 0).length
const expected = managed + 1
if (report.length !== expected) {
  console.error(`报告 ${report.length} 条, 期望 ${expected}（git ls-files ${managed} + backend/.env）`)
  failures++
}

// 3. backend/.env 必须在报告里
if (!report.some((r) => r.path === 'backend/.env')) {
  console.error('backend/.env 不在扫描报告里')
  failures++
}

// 4. 任何 FAIL 都是失败。豁免由 Python 单一真源判定（豁免命中在报告里是
//    PASS + reason=allowlisted），薄壳不再维护第二份豁免清单——手写清单
//    曾与真源漂移（缺 3 个目录）且已是死代码（审计 P3-2）。
for (const r of report) {
  if (r.status === 'FAIL') {
    console.error(`FAIL 未归零: ${r.path} — ${r.hits.slice(0, 3).join(', ')} (${r.reason})`)
    failures++
  }
}

// 5. 两份 Monaco LANG_ID 必须同源同值（tplCompletionProvider 与 VarInput 各写一份，
//    历史上漂移过 —— 只改一份会导致另一处补全/高亮静默失效）。
const readSrc = (rel) => readFileSync(join(repoRoot, rel), 'utf-8')
const langIdOf = (text) => text.match(/LANG_ID = '([^']+)'/)?.[1]
const langA = langIdOf(readSrc('frontend/src/utils/tplCompletionProvider.ts'))
const langB = langIdOf(readSrc('frontend/src/components/workbench/VarInput.vue'))
if (langA !== langB || langA !== 'simmock-template') {
  console.error(`LANG_ID 漂移: tplCompletionProvider=${langA}, VarInput=${langB}（期望同值且为 simmock-template）`)
  failures++
}

// 6. 存储键同源：token/lang 两键必须全仓统一为 simmock:*。
//    旧名前缀用拼接构造：本文件也在机械替换的扫描面里，字面量会被换成新名，
//    正则里的「旧名分支」会静默消失（Task 4 实踩）。
//
//    2026-11-13（换号残留修复）拆两个名单：
//    - storageKeyOwners：仍持有 `simmock:*` 字面键的所有者（机制被改坏就红）。
//      aiAssistant.ts 的裸 removeItem token 已改为 logoutSweep.sweepUiStateForLogout()，
//      不再持有键名 —— 留在「必须含新键」名单里等于为一条已经不成立的
//      不变量背书（也逼实现保留无意义字面量）。
//    - legacyKeyScanSources：曾直接操作存储键的文件（+新的清理面），
//      不得残留旧名前缀键。sweep 的默认前缀（含 simmock:）由
//      logout-storage-sweep.test.mts 单独钉住，职责不重叠。
const LEGACY_PREFIX = ['mock', 'api'].join('')
const storageKeyOwners = [
  'frontend/src/stores/auth.ts',
  'frontend/src/api/client.ts',
  'frontend/src/locales/index.ts',
]
const legacyKeyScanSources = [
  ...storageKeyOwners,
  'frontend/src/api/aiAssistant.ts',
  'frontend/src/utils/logoutSweep.ts',
]
const legacyKeyRe = new RegExp(`'(${LEGACY_PREFIX}|simmock):([a-z-]+)'`, 'g')
for (const rel of legacyKeyScanSources) {
  const text = readSrc(rel)
  const keys = [...text.matchAll(legacyKeyRe)].map((m) => m[0])
  const legacyKeys = keys.filter((k) => k.startsWith(`'${LEGACY_PREFIX}:`))
  if (legacyKeys.length > 0) {
    console.error(`${rel} 残留旧存储键: ${legacyKeys.join(', ')}`)
    failures++
  }
}
for (const rel of storageKeyOwners) {
  const text = readSrc(rel)
  const keys = [...text.matchAll(legacyKeyRe)].map((m) => m[0])
  const newKeys = keys.filter((k) => k.startsWith("'simmock:"))
  if (newKeys.length === 0) {
    console.error(`${rel} 找不到 simmock:* 存储键（键名机制可能被改坏）`)
    failures++
  }
}

console.log(`simmock-naming: ${report.length} files, FAIL=${report.filter((r) => r.status === 'FAIL').length}`)

rmSync(tmp, { recursive: true, force: true })
process.exit(failures === 0 ? 0 : 1)
