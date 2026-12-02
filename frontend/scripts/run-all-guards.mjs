#!/usr/bin/env node
/**
 * 逐段跑完 test 链上的每个守卫，汇总红绿 —— 不因某一段红而停止。
 *
 * 为什么需要（2026-10-29 第四轮审计 P2-2）：
 * `npm test` 是 `&&` 链，**第一段红就退出**。实测并行会话的
 * `asset-library-edit` 有 55 条红（第 17 段），于是第 18–72 段
 * 一次都没跑过 —— 包括第 65 段的 `glossary-bans`。也就是说
 * 「某守卫单独跑绿」与「npm test 覆盖到它」是两件事，而 npm 的
 * 默认输出只让你看到**第一段**红，后面 6 段红的看不见。
 *
 * 本脚本回答一个问题：**现在到底哪些守卫是红的？** 逐个跑完 72 段，
 * 全部有界（每段独立 timeout），最后打一张表。它不修任何红，
 * 也不替代 npm test —— 它是一张比 npm 更完整的体检表。
 *
 * 用法：cd frontend && node scripts/run-all-guards.mjs [--only 名字片段]
 *   退出码：0 = 全绿；1 = 有红（红名单已打印）；2 = 用法错误
 */
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'))
const only = process.argv.includes('--only')
  ? process.argv[process.argv.indexOf('--only') + 1]
  : null

const segments = (pkg.scripts?.test ?? '').split(' && ')
  .map((seg, i) => ({ seg, n: i + 1 }))
  .filter(({ seg }) => /scripts\/[a-z0-9.-]+\.test\.mts/.test(seg))
  .filter(({ seg }) => !only || seg.includes(only))

if (segments.length === 0) {
  console.error(`--only ${only} 没匹配到任何段`)
  process.exit(2)
}

const green = []
const red = []
const crashed = []   // 加载失败 / 超时：不是断言红，是根本没跑起来
const t0 = Date.now()

for (const { seg, n } of segments) {
  const name = /scripts\/([a-z0-9.-]+\.test\.mts)/.exec(seg)?.[1] ?? `段${n}`
  const r = spawnSync(seg, { shell: true, cwd: root, encoding: 'utf8', timeout: 60_000 })
  const out = `${r.stdout ?? ''}${r.stderr ?? ''}`
  const stat = /(\d+)\s*条断言[，：:]\s*(\d+)\s*通过(?:\s*\/\s*(\d+)\s*失败)?/.exec(out)
  const label = stat ? `${stat[1]} 断言 / ${stat[3] ?? 0} 红` : '无断言统计行'
  if (r.error?.code === 'ETIMEDOUT' || r.signal) {
    crashed.push(`#${n} ${name}：超时或被杀（${label}）`)
  } else if (r.status === 0) {
    green.push(`#${n} ${name}（${label}）`)
  } else if (/ERR_MODULE_NOT_FOUND|Cannot find (?:package|module)/.test(out)) {
    crashed.push(`#${n} ${name}：模块解析失败 —— 多半漏 --import ./scripts/register-guard-hook.mjs`)
  } else {
    red.push(`#${n} ${name}（${label}）`)
  }
}

const secs = ((Date.now() - t0) / 1000).toFixed(1)
console.log(`\n===== 体检结果（${segments.length} 段，${secs}s）=====`)
console.log(`绿 ${green.length} / 红 ${red.length} / 跑不起来 ${crashed.length}`)
if (red.length) console.log(`\n--- 断言红（各段独立，需各修各的）---\n  ${red.join('\n  ')}`)
if (crashed.length) console.log(`\n--- 跑不起来（注册/依赖问题，比断言红更严重）---\n  ${crashed.join('\n  ')}`)
console.log(`\n注：npm test 是 && 链，遇到第一个红就退出，所以上面这些红里`
  + `\n    只有排在最前的那个会出现在 npm test 的输出里。`)
process.exit(red.length + crashed.length === 0 ? 0 : 1)
