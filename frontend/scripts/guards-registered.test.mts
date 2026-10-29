/**
 * 守卫注册守卫：scripts/ 下每个 .test.mts 都必须出现在 package.json 的 test 脚本里。
 *
 * 2026-10-28 发现 scripts/asset-id-filter.test.mts 写了 41 条断言、单独跑全过，
 * 却从没进 npm test —— 守卫写好了却不在门禁上跑，等于没写。
 * 这是唯一一个漏网的，但没有任何机制防止第二次发生，于是有了本文件。
 */
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const pkg = JSON.parse(readFileSync(`${root}package.json`, 'utf8'))
/* 判据要扫**所有** script，不只是 test：canonical-fixed-point 与
   pick-rule-dom-roundtrip 有独立的 test:canonical-gate / test:dom-roundtrip
   （刻意分开跑，可能更慢或有特殊依赖），只扫 test 会把它们误报成漏网。 */
const allScripts: string = Object.values(pkg.scripts ?? {}).join(' && ')
const files = readdirSync(`${root}scripts`).filter((f) => f.endsWith('.test.mts')).sort()

console.log(`\n== ${files.length} 个守卫文件是否都注册进某个 npm script ==`)
const missing = files.filter((f) => !allScripts.includes(`scripts/${f}`))
yes(missing.length === 0, missing.length === 0
  ? `${files.length} 个守卫全部已注册`
  : `有 ${missing.length} 个守卫没注册：${missing.join(', ')}`)

/* ★ 注册 ≠ 能跑（2026-10-29 对抗审计，上面那条只查字符串，抓不到这类）。
 *
 * 实测漏洞：tpl-completion / tpl-completion-provider 两段**明明在 test 链
 * 字符串里**，却漏了 `--import ./scripts/register-guard-hook.mjs`，而它们
 * import 的 src/utils/tplCompletion.ts 用了 `@/locales` 别名 —— 没有那个
 * loader 就 ERR_MODULE_NOT_FOUND。这两个守卫在 CI 里从来没通过过，
 * 而"已注册"这条断言对它们全绿。
 *
 * 所以这里把链上每一段**真的跑一遍**，只认一种失败是注册缺陷：
 * 模块解析失败（ERR_MODULE_NOT_FOUND / Cannot find package|module）。
 * 断言红不算 —— 那是该守卫自己的事（并行会话改一半的守卫就会红，
 * 不能因此连坐"注册表有问题"）。
 *
 * 耗时：实测 71 段逐个 spawn 共约 12 秒，最慢一段 923ms，全部有界。
 * ⚠️ 第一版我把结果接进 `| tail -8`，管道缓冲让输出迟迟不落地，
 *   被当成超时挂起 —— 不是死循环，是管道。现在直接收进变量。
 */
import { spawnSync } from 'node:child_process'
const segments = (pkg.scripts?.test ?? '').split(' && ')
const unloadable: string[] = []
/* ★ 排除自己，否则指数级自 spawn（2026-10-29 第三轮审计 P2-2 连带发现）。
 *
 * 本守卫在链上，而它 spawn 链上每一段 —— 于是它 spawn 自己、自己里
 * 再 spawn 自己…… 每一层都受 30s timeout 兜住，所以以前"能跑完"，
 * 但代价是层数 × 段数。实测 HEAD 版 65 秒（我 commit message 里写
 * "约 12 秒"，那个数字我没测准，实际差 5 倍），且并行会话的红守卫
 * 越多、层内越慢，逼近 timeout 时会出现"某层没跑完就被杀"的不稳定。
 *
 * 排除自己不影响覆盖：本文件是否注册，由上面第一条断言（扫 package.json
 * 字符串）与 npm 实际调用保证；它不需要通过"spawn 自己"来证明。 */
const SELF = 'guards-registered.test.mts'
const redSegments: string[] = []
for (const seg of segments) {
  const m = /scripts\/([a-z0-9.-]+\.test\.mts)/.exec(seg)
  if (!m) continue
  if (m[1] === SELF) continue
  const r = spawnSync(seg, { shell: true, cwd: root, encoding: 'utf8', timeout: 30_000 })
  const out = `${r.stdout ?? ''}${r.stderr ?? ''}`
  if (r.status !== 0 && /ERR_MODULE_NOT_FOUND|Cannot find (?:package|module)/.test(out)) {
    unloadable.push(`${m[1]}：模块解析失败（多半漏 --import ./scripts/register-guard-hook.mjs）`)
  } else if (r.status !== 0) {
    /* 双保险：正常路径下 SELF 已被上面的 continue 跳过，这里再挡一次。
     * 第五轮审计实测：把上面那行 continue 删掉，redSegments 里会残留
     * `guards-registered.test.mts（? 条断言红）` —— 那是它 spawn 的
     * 子进程（自己）的输出被当成了第 N 段的输出。`?` 是 fallback，
     * 读者会以为本守卫自己红了。注释整段论证"如实报告不误伤"，
     * 却漏了这一条路径。 */
    if (m[1] === SELF) continue
    redSegments.push(`${m[1]}（${(out.match(/(\d+) 条断言[，：](\d+) 通过 \/ (\d+) 失败/) || [])[3] ?? '?'} 条断言红）`)
  }
}
yes(unloadable.length === 0, unloadable.length === 0
  ? `${segments.length} 段链都能加载（0 段解析失败）`
  : `链上有 ${unloadable.length} 段注册了却加载不了：\n    ${unloadable.join('\n    ')}`)

/* ★ 把「断言红」的段也如实报出来（2026-10-29 第三轮审计 P2-2）。
 *
 * 上面那条只说"能加载"，读起来像"链是绿的"。实测 `npm test` 是
 * `&&` 链：第 17 段 asset-library-edit 有 55 条红，npm 立刻退出，
 * 第 18–72 段**一次都没跑**。我在 commit message 里写"glossary-bans
 * 6/6 通过（EXIT=0）"—— 单独跑确实如此，但读者会以为 `npm test` 绿。
 *
 * 这里不修那些红（是并行会话改一半的守卫，不归我），但把
 * **"注册 ≠ 能跑绿"** 变成这条守卫自己输出的事实：它逐个跑完 72 段，
 * 于是这份红名单比 `npm test` 给出的更完整（npm 只让你看到第一段红）。
 * 上面那条照旧只判"加载失败"—— 断言红不算注册缺陷，不能连坐。 */
console.log(`\n== 链上断言为红的段（不由本守卫判红，仅如实报告）==`)
console.log(redSegments.length === 0
  ? '✓ 0 段红'
  : `✗ ${redSegments.length} 段断言红：\n    ${redSegments.join('\n    ')}`
    + `\n    → npm test 是 && 链，遇到第一段红就退出，其后各段不会被执行。`
    + `\n    → 所以「某守卫单独跑绿」不等于「npm test 覆盖到它」，两者要分开说。`)

console.log('\n== 注册表里是否指向不存在的文件（反向）==')
const referenced = [...allScripts.matchAll(/scripts\/([a-z0-9.-]+\.test\.mts)/g)].map((m) => m[1])
const ghost = referenced.filter((f) => !files.includes(f))
yes(ghost.length === 0, ghost.length === 0
  ? `注册表 ${referenced.length} 项全部有对应文件`
  : `注册表指向不存在的文件：${ghost.join(', ')}`)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
