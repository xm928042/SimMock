#!/usr/bin/env node
/**
 * 逐段真跑 `npm test` 的每个脚本，解析各自末行的断言数，重写 README 的计数表。
 *
 * 为什么需要它：`scripts/README.md` 里那张「现行基线」表是**手填**的，
 * 2026-10-14 填了 39 段；到 2026-10-30 仓库已有 83 个 .test.mts、`npm test`
 * 串了 81 段。表没跟着长 —— 而它自己写着「对不上/漏掉的计数比没有计数更坏，
 * 它让人以为覆盖范围就是表里那些」。手工维护必然再烂，所以交给脚本。
 *
 * 跑法：cd frontend && node scripts/recount-assertions.mjs [--write]
 *   不带 --write 只打印；带 --write 直接改 README（中间用 <!--- recount:begin/end --> 夹住）。
 * 退出码：0 全部段跑绿且取到数；1 有段红或取不到数（此时不写 README）。
 */
import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)))
const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
/** 每段保留自己的启动参数（7 段带 `--import ./scripts/register-guard-hook.mjs`，
 *  丢掉它会让那 7 段直接崩 —— 我第一版只取了最后一段路径，就是这么错的）。 */
const segments = String(pkg.scripts.test)
  .split('&&')
  .map((s) => s.trim())
  .filter((s) => s.endsWith('.mts'))
  .map((s) => {
    const parts = s.split(/\s+/)
    parts.shift() // node
    return { args: parts, script: parts[parts.length - 1] }
  })

/** 各脚本末行形态不一（见 README 顶部），这里只认数字。 */
function countOf(line) {
  const pats = [
    /(\d+) 条断言/,            // error-text / no-hardcoded-cjk / user-manual-markdown …
    /断言 (\d+) 条/,            // matchOps
    /(\d+) passed, 0 failed/,   // 三个 guard
    /状态机推理：(\d+) 条/,      // log-asset-state-machine
    /(\d+) 条全部通过/,          // 其余
    /(\d+)\s*条/,
  ]
  for (const p of pats) {
    const m = p.exec(line)
    if (m) return Number(m[1])
  }
  return null
}

const rows = []
let bad = 0
for (const { args, script: seg } of segments) {
  let out = ''
  let rc = 0
  try {
    out = execFileSync(process.execPath, args, {
      cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'],
    })
  } catch (e) {
    rc = e.status ?? 1
    out = `${e.stdout ?? ''}${e.stderr ?? ''}`
  }
  const lines = out.trim().split('\n')
  const last = lines[lines.length - 1] ?? ''
  // 多数脚本末行不带数字（只印「全部通过」），此时数 ✓ 行。两者应当等价：
  // ok()/yes()/eq() 每次成功都恰好印一行 ✓。取到数字时用它，取不到才数。
  // 数字不一定在最后一行（datetime-timezone 末行是「全部通过」，倒数第二行才是
  // 「21 条断言：21 通过 / 0 失败」），所以从末尾往前找 5 行。
  let n = null
  for (const l of lines.slice(-5).reverse()) {
    n = countOf(l)
    if (n !== null) break
  }
  if (n === null) n = lines.filter((l) => /^\s*✓/.test(l)).length
  if (rc !== 0 || n === null) {
    bad += 1
    console.error(`✗ ${seg}  rc=${rc}  末行：${lines[lines.length - 1] ?? '(空)'}`)
  }
  rows.push({ name: seg.replace(/^scripts\//, '').replace(/\.test\.mts$/, ''), n, rc })
}

console.log(`\n${rows.length} 段；失败 ${bad} 段；断言合计 ${rows.reduce((a, r) => a + (r.n ?? 0), 0)}`)
if (bad) process.exit(1)

// 两列布局（与旧表一致）
const half = Math.ceil(rows.length / 2)
const md = ['| # | 脚本 | 断言 | # | 脚本 | 断言 |', '|---|---|---|---|---|---|']
for (let i = 0; i < half; i += 1) {
  const a = rows[i]
  const b = rows[i + half]
  md.push(`| ${i + 1} | ${a.name} | ${a.n} | ${b ? i + half + 1 : ''} | ${b ? b.name : ''} | ${b ? b.n : ''} |`)
}
md.push(`| | | | | **合计** | **${rows.reduce((a, r) => a + r.n, 0)}** |`)
const table = md.join('\n')

if (!process.argv.includes('--write')) {
  console.log(table)
  process.exit(0)
}

const readmePath = join(ROOT, 'scripts/README.md')
const readme = readFileSync(readmePath, 'utf8')
const BEGIN = '<!-- recount:begin -->'
const END = '<!-- recount:end -->'
const i = readme.indexOf(BEGIN)
const j = readme.indexOf(END)
if (i < 0 || j < 0) {
  console.error(`✗ README 里找不到 ${BEGIN} / ${END}，不动它`)
  process.exit(1)
}
writeFileSync(readmePath, `${readme.slice(0, i + BEGIN.length)}\n${table}\n${readme.slice(j)}`)
console.log('已写回 scripts/README.md')
